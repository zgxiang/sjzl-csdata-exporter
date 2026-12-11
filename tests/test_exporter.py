"""采集数据导出工具核心逻辑单元测试。"""

from __future__ import annotations

import datetime
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sjzl_csdata_exporter.config import (
    DEFAULT_STATIONS,
    normalize_old_orders,
    normalize_stations,
    normalize_tasks,
)
from sjzl_csdata_exporter.exporter import (
    export_tasks,
    parse_tg_inputs,
    query_tg_summaries_batch,
    redact_error,
    safe_folder_name,
    write_encrypted_archive,
)
from sjzl_csdata_exporter.old_order_exporter import (
    OLD_ORDER_QUERIES,
    clean_old_order_tables,
    export_old_orders,
    query_old_order_summaries,
    to_camel_case,
    write_zipcrypto_archive,
)
from sjzl_csdata_exporter.ui import _infer_log_level


class ExporterHelpersTest(unittest.TestCase):
    def test_safe_folder_name_sanitizes_invalid_and_reserved(self) -> None:
        self.assertEqual(safe_folder_name('测试/台区:1*?"<>|'), "测试_台区_1______")
        self.assertEqual(safe_folder_name("   ...  "), "未知台区")
        self.assertEqual(safe_folder_name("CON"), "_CON")
        self.assertEqual(safe_folder_name("com1"), "_com1")
        self.assertEqual(len(safe_folder_name("A" * 200)), 120)

    def test_redact_error_masks_secrets(self) -> None:
        msg = redact_error("connect failed with pw=my_secret and zip=zip_pw", ["my_secret", "zip_pw", ""])
        self.assertNotIn("my_secret", msg)
        self.assertNotIn("zip_pw", msg)
        self.assertEqual(msg, "connect failed with pw=****** and zip=******")

    def test_parse_tg_inputs_supports_single_and_batch(self) -> None:
        self.assertEqual(parse_tg_inputs(" 0100342207 "), ["0100342207"])
        self.assertEqual(
            parse_tg_inputs("0100342207, 0100593662，0100309922;0100342207\n0100278273"),
            ["0100342207", "0100593662", "0100309922", "0100278273"],
        )
        self.assertEqual(parse_tg_inputs("   "), [])

    def test_normalize_stations_and_tasks(self) -> None:
        stations = normalize_stations([("001", "A站"), ("001", "重复编号"), ("002", "A站"), ("003", "B站")])
        self.assertEqual(stations, [("001", "A站"), ("003", "B站")])
        self.assertEqual(normalize_stations("invalid"), DEFAULT_STATIONS)

        tasks = normalize_tasks(
            [
                ("001", "01001"),
                {"org": "003", "tg": "01002", "tg_name": "待查询", "user_count": "待查询"},
                {"org": "003", "org_name": "B站", "tg": "01003", "tg_name": "示例台区", "user_count": 42},
            ],
            {"001": "A站", "003": "B站"},
        )
        self.assertEqual(len(tasks), 3)
        self.assertEqual(tasks[0]["org_name"], "A站")
        self.assertEqual(tasks[0]["tg_name"], "待刷新")
        self.assertEqual(tasks[1]["tg_name"], "待刷新")
        self.assertEqual(tasks[1]["user_count"], "-")
        self.assertEqual(tasks[2]["tg_name"], "示例台区")
        self.assertEqual(tasks[2]["user_count"], "42")

    def test_write_encrypted_archive_aes256(self) -> None:
        import pyzipper

        with tempfile.TemporaryDirectory() as tmp:
            payload = {"yhxx": [{"consNo": "1001"}], "tqxx": [{"tgNo": "01001", "tgNm": "测试台区"}]}
            archive = write_encrypted_archive(tmp, "测试台区-采集数据", payload, "secret123")
            self.assertTrue(archive.exists())
            with pyzipper.AESZipFile(archive, "r") as zf:
                zf.setpassword(b"secret123")
                self.assertEqual(zf.namelist(), ["测试台区-采集数据/tqxx.json"])
                data = json.loads(zf.read("测试台区-采集数据/tqxx.json").decode("utf-8"))
                self.assertEqual(data, payload)

    def test_query_tg_summaries_batch_empty_does_not_connect(self) -> None:
        with mock.patch("sjzl_csdata_exporter.exporter.psycopg2.connect") as connect_mock:
            self.assertEqual(query_tg_summaries_batch({}, []), {})
            connect_mock.assert_not_called()

    def test_export_tasks_reports_per_task_updates(self) -> None:
        fake_cursor = mock.MagicMock()
        fake_cursor.fetchall.side_effect = [
            [{"tgNo": "01001", "tgNm": "测试台区"}],
            [{"consNo": "U1"}, {"consNo": "U2"}],
        ]
        fake_conn = mock.MagicMock()
        fake_conn.cursor.return_value.__enter__.return_value = fake_cursor

        updates: list[tuple[str, str, str | None, int | None]] = []
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "sjzl_csdata_exporter.exporter.psycopg2.connect", return_value=fake_conn
            ):
                summary = export_tasks(
                    {"host": "localhost", "password": "pw"},
                    "zip_pw",
                    [{"org": "001", "org_name": "A站", "tg": "01001", "tg_name": "旧名称"}],
                    tmp,
                    on_task_update=lambda task, state, tg_name, user_count: updates.append(
                        (task["tg"], state, tg_name, user_count)
                    ),
                )
        self.assertEqual(summary.succeeded, 1)
        self.assertEqual(summary.failed, 0)
        self.assertEqual(
            updates,
            [
                ("01001", "running", None, None),
                ("01001", "success", "测试台区", 2),
            ],
        )

    def test_infer_log_level(self) -> None:
        self.assertEqual(_infer_log_level("导出失败（01001）：timeout"), "error")
        self.assertEqual(_infer_log_level("数据库中未查到台区 01001"), "warn")
        self.assertEqual(_infer_log_level("导出成功：测试.zip"), "success")
        self.assertEqual(_infer_log_level("已载入 3 个台区任务。"), "info")

    def test_to_camel_case_and_normalize_old_orders(self) -> None:
        self.assertEqual(to_camel_case("INNER_TRANS_NAME"), "innerTransName")
        self.assertEqual(to_camel_case("ORDERID"), "orderid")
        self.assertEqual(to_camel_case("innerTransId"), "innerTransId")

        orders = normalize_old_orders(
            [
                " 9170202612101122230410 ",
                "9170202612101122230410",
                {
                    "order_id": "9074202509040903030100",
                    "order_name": "低压工单1",
                    "inner_trans_id": "01001",
                    "inner_trans_name": "示例台区",
                    "depart_name": "某供电所",
                },
            ]
        )
        self.assertEqual(len(orders), 2)
        self.assertEqual(orders[0]["order_id"], "9170202612101122230410")
        self.assertEqual(orders[0]["inner_trans_name"], "待刷新")
        self.assertEqual(orders[1]["inner_trans_name"], "示例台区")

    def test_clean_old_order_tables_rules(self) -> None:
        raw = {
            "pd_dc_orders": [
                {
                    "order_id": "9170",
                    "inner_trans_id": "0100407923",
                    "dept_id": 434010905,
                    "create_time": datetime.datetime(2026, 12, 10, 11, 22, 28),
                    "geojson": '{"type":"Feature"}',
                    "is_upload": "0",
                    "unused_nullable": None,
                }
            ],
            "pd_dc_orders_photo": [
                {
                    "id": "p1",
                    "dept_id": "434010905",
                    "part_id": "434010905",
                    "photo_name": "a.jpg",
                }
            ],
            "pd_app_point": [
                {
                    "id": "pt1",
                    "latitude": "28.20426713",
                    "longitude": Decimal("112.84743562"),
                    "sfglfg": "0",
                    "mark": "",
                    "unused_col": None,
                }
            ],
            "pd_app_serial": [
                {
                    "id": "s1",
                    "serial_number": "12",
                    "user_id": Decimal("1706212890161799170"),
                }
            ],
            "net_df_breaker": [{"id": "b1", "dev_name": "断路器"}],
            "net_df_trans": [{"id": "t1", "xlfzhl": "0", "dev_model": None}],
            "net_lf_branch_usertable": [{"id": "u1", "dhhm": None}],
        }
        cleaned = clean_old_order_tables(raw, "0100407923")

        order_row = cleaned["pd_dc_orders"][0]
        self.assertEqual(order_row["deptId"], "434010905")
        self.assertEqual(order_row["createTime"], "2026-12-10 11:22:28")
        self.assertIs(order_row["isCheck"], False)
        self.assertEqual(order_row["cjDataType"], "0")
        self.assertNotIn("geojson", order_row)
        self.assertNotIn("isUpload", order_row)
        self.assertNotIn("unusedNullable", order_row)

        photo_row = cleaned["pd_dc_orders_photo"][0]
        self.assertEqual(photo_row["dept_id"], "434010905")
        self.assertEqual(photo_row["part_id"], "434010905")
        self.assertNotIn("deptId", photo_row)

        pt_row = cleaned["pd_app_point"][0]
        self.assertIsInstance(pt_row["latitude"], float)
        self.assertIsInstance(pt_row["longitude"], float)
        self.assertEqual(pt_row["lastPointDist"], 0.0)
        self.assertEqual(pt_row["wcj"], 0)
        self.assertEqual(pt_row["ycj"], 0)
        self.assertEqual(pt_row["transId"], "0100407923")
        self.assertEqual(pt_row["sfglfg"], "0")
        self.assertEqual(pt_row["mark"], "")
        self.assertNotIn("unusedCol", pt_row)

        ser_row = cleaned["pd_app_serial"][0]
        self.assertIs(type(ser_row["serialNumber"]), int)
        self.assertEqual(ser_row["serialNumber"], 12)
        self.assertEqual(ser_row["userId"], 1706212890161799170)

        self.assertEqual(cleaned["net_df_breaker"][0]["transId"], "0100407923")
        self.assertNotIn("xlfzhl", cleaned["net_df_trans"][0])
        self.assertNotIn("devModel", cleaned["net_df_trans"][0])
        self.assertEqual(cleaned["net_lf_branch_usertable"][0]["dhhm"], "***")

    def test_write_zipcrypto_archive_and_7z_compat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = {
                "pd_dc_orders": [
                    {
                        "orderId": "9170202612101122230410",
                        "innerTransName": "雷锋村X7236",
                        "isCheck": False,
                    }
                ]
            }
            pw = "Ztzn#9170202612101122230410"
            archive = write_zipcrypto_archive(
                tmp,
                "雷锋村X7236-9170202612101122230410",
                "9170202612101122230410.json",
                payload,
                pw,
            )
            self.assertTrue(archive.exists())
            with zipfile.ZipFile(archive, "r") as zf:
                zf.setpassword(pw.encode("utf-8"))
                self.assertEqual(zf.namelist(), ["9170202612101122230410.json"])
                loaded = json.loads(zf.read("9170202612101122230410.json").decode("utf-8"))
                self.assertEqual(loaded, payload)

            seven_zip = Path(r"D:\7-Zip\7z.exe")
            if seven_zip.exists():
                proc = subprocess.run(
                    [str(seven_zip), "t", f"-p{pw}", str(archive)],
                    capture_output=True,
                )
                self.assertEqual(proc.returncode, 0)

    def test_export_old_orders_handles_1146_and_cancellation(self) -> None:
        import pymysql

        fake_cursor = mock.MagicMock()

        def execute_side_effect(sql: str, params: tuple[str, ...]) -> None:
            self.assertIn("%s", sql)
            self.assertEqual(len(params), 1)
            if "g_gadgets_tc2_df_339" in sql:
                raise pymysql.err.ProgrammingError(1146, "Table doesn't exist")

        fake_cursor.execute.side_effect = execute_side_effect

        def fetchall_side_effect() -> list[dict[str, object]]:
            last_sql = fake_cursor.execute.call_args[0][0]
            if "FROM pd_dc_orders " in last_sql:
                return [
                    {
                        "order_id": "9170202612101122230410",
                        "order_name": "低压工单",
                        "inner_trans_id": "0100407923",
                        "inner_trans_name": "雷锋村X7236",
                        "depart_name": "雷锋供电所",
                    }
                ]
            return []

        fake_cursor.fetchall.side_effect = fetchall_side_effect
        fake_conn = mock.MagicMock()
        fake_conn.cursor.return_value.__enter__.return_value = fake_cursor

        updates: list[tuple[str, str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("sjzl_csdata_exporter.old_order_exporter.pymysql.connect", return_value=fake_conn):
                summary = export_old_orders(
                    {"host": "127.0.0.1", "port": 3306, "user": "u", "password": "pw", "database": "db"},
                    [{"order_id": "9170202612101122230410", "inner_trans_name": "雷锋村X7236"}],
                    tmp,
                    on_task_update=lambda order, state, _meta: updates.append((order["order_id"], state)),
                )
                self.assertEqual(summary.succeeded, 1)
                self.assertEqual(summary.failed, 0)
                self.assertFalse(summary.cancelled)
                self.assertEqual(len(OLD_ORDER_QUERIES), 28)
                self.assertTrue((Path(tmp) / "雷锋村X7236-9170202612101122230410.zip").exists())
                self.assertEqual(
                    updates,
                    [
                        ("9170202612101122230410", "running"),
                        ("9170202612101122230410", "success"),
                    ],
                )

                # Cancellation check
                cancel_event = threading.Event()
                cancel_event.set()
                cancel_updates: list[str] = []
                cancel_summary = export_old_orders(
                    {"host": "127.0.0.1", "port": 3306, "user": "u", "password": "pw", "database": "db"},
                    [{"order_id": "9170202612101122230410", "inner_trans_name": "雷锋村X7236"}],
                    tmp,
                    on_task_update=lambda _o, state, _m: cancel_updates.append(state),
                    cancel_event=cancel_event,
                )
                self.assertTrue(cancel_summary.cancelled)
                self.assertEqual(cancel_updates, ["cancelled"])

        with mock.patch("sjzl_csdata_exporter.old_order_exporter.pymysql.connect") as conn_mock:
            self.assertEqual(query_old_order_summaries({}, []), {})
            conn_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()

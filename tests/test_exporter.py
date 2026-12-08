"""采集数据导出工具核心逻辑单元测试。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sjzl_csdata_exporter.config import DEFAULT_STATIONS, normalize_stations, normalize_tasks
from sjzl_csdata_exporter.exporter import (
    export_tasks,
    parse_tg_inputs,
    query_tg_summaries_batch,
    redact_error,
    safe_folder_name,
    write_encrypted_archive,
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
        self.assertEqual(tasks[0]["tg_name"], "请重新添加")
        self.assertEqual(tasks[1]["tg_name"], "请重新添加")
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


if __name__ == "__main__":
    unittest.main()

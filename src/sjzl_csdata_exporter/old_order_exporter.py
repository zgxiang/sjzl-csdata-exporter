"""旧工单 MySQL 数据导出与标准 ZipCrypto 加密打包逻辑（与 UI 解耦）。"""

from __future__ import annotations

import datetime
import json
import os
import struct
import tempfile
import threading
import time
import zlib
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import pymysql
from pymysql.cursors import DictCursor

from .config import DEFAULT_OLD_ORDER_ZIP_PREFIX
from .exporter import ExportSummary, OperationCancelled, redact_error, safe_folder_name

# 服务端冗余字段或不参与移动端 JSON 的带默认值字段
GLOBAL_EXCLUDED_CAMEL_KEYS = frozenset({"geojson", "isUpload"})
TABLE_EXCLUDED_CAMEL_KEYS: dict[str, frozenset[str]] = {
    "net_df_poletower_port": frozenset({"xlfzhl"}),
    "net_df_trans": frozenset({"xlfzhl"}),
    "net_lf_branch_bracket": frozenset({"xlfzhl"}),
    "net_lf_segment": frozenset({"xlfzhl"}),
    "net_lf_tohouse": frozenset({"xlfzhl"}),
}

# 严格保持数字/布尔类型的表字段（其余非空字段统一转为字符串）
STRICT_FLOAT_KEYS_BY_TABLE: dict[str, frozenset[str]] = {
    "pd_app_point": frozenset({"latitude", "longitude", "lastPointDist"}),
}
STRICT_INT_KEYS_BY_TABLE: dict[str, frozenset[str]] = {
    "pd_app_point": frozenset({"wcj", "ycj"}),
    "pd_app_serial": frozenset({"serialNumber", "userId"}),
}
STRICT_BOOL_KEYS_BY_TABLE: dict[str, frozenset[str]] = {
    "pd_dc_orders": frozenset({"isCheck"}),
}

OLD_ORDER_QUERIES: list[tuple[str, str]] = [
    ("pd_dc_orders", "SELECT * FROM pd_dc_orders WHERE order_id = %s"),
    ("pd_dc_orders_photo", "SELECT * FROM pd_dc_orders_photo WHERE order_id = %s"),
    ("pd_app_line", "SELECT * FROM pd_app_line WHERE orders_id = %s"),
    ("pd_app_point", "SELECT * FROM pd_app_point WHERE orders_id = %s"),
    ("pd_app_serial", "SELECT * FROM pd_app_serial WHERE order_id = %s"),
    ("net_lf_segment", "SELECT * FROM net_lf_segment WHERE order_id = %s"),
    ("net_lf_cable", "SELECT * FROM net_lf_cable WHERE order_id = %s"),
    ("net_lf_cable_point", "SELECT * FROM net_lf_cable_point WHERE order_id = %s"),
    ("net_lf_tohouse", "SELECT * FROM net_lf_tohouse WHERE order_id = %s"),
    ("net_lf_tohouse_port", "SELECT * FROM net_lf_tohouse_port WHERE order_id = %s"),
    ("net_lf_branch_tank", "SELECT * FROM net_lf_branch_tank WHERE order_id = %s"),
    ("net_lf_branch_tank_port", "SELECT * FROM net_lf_branch_tank_port WHERE order_id = %s"),
    ("net_lf_branch_embox", "SELECT * FROM net_lf_branch_embox WHERE order_id = %s"),
    ("net_lf_branch_embox_port", "SELECT * FROM net_lf_branch_embox_port WHERE order_id = %s"),
    ("net_lf_branch_usertable", "SELECT * FROM net_lf_branch_usertable WHERE order_id = %s"),
    ("net_lf_branch_bracket", "SELECT * FROM net_lf_branch_bracket WHERE order_id = %s"),
    ("net_lf_branch_cablepit", "SELECT * FROM net_lf_branch_cablepit WHERE order_id = %s"),
    ("net_lf_cable_branch_tank", "SELECT * FROM net_lf_cable_branch_tank WHERE order_id = %s"),
    (
        "net_lf_cable_branch_tank_port",
        "SELECT * FROM net_lf_cable_branch_tank_port WHERE order_id = %s",
    ),
    ("net_lf_builds", "SELECT * FROM net_lf_builds WHERE order_id = %s"),
    ("net_df_trans", "SELECT * FROM net_df_trans WHERE order_id = %s"),
    ("net_df_trans_port", "SELECT * FROM net_df_trans_port WHERE order_id = %s"),
    ("net_df_poletower_port", "SELECT * FROM net_df_poletower_port WHERE order_id = %s"),
    ("net_df_breaker", "SELECT * FROM net_df_breaker WHERE order_id = %s"),
    (
        "g_gadgets_tc2_lf_540",
        "SELECT DISTINCT a.* FROM g_gadgets_tc2_lf_540 a "
        "INNER JOIN g_ports_tc2_lf_541 b ON a.gadget_id = b.gadget_id "
        "INNER JOIN net_lf_branch_embox c ON a.dev_id = c.dev_id "
        "WHERE a.flags != '0' AND a.order_id = %s "
        "AND b.flags != '0' AND c.flags != '0' AND c.builds_devid IS NOT NULL",
    ),
    (
        "g_ports_tc2_lf_541",
        "SELECT DISTINCT b.* FROM g_gadgets_tc2_lf_540 a "
        "INNER JOIN g_ports_tc2_lf_541 b ON a.gadget_id = b.gadget_id "
        "INNER JOIN net_lf_branch_embox c ON a.dev_id = c.dev_id "
        "WHERE a.flags != '0' AND a.order_id = %s "
        "AND b.flags != '0' AND c.flags != '0' AND c.builds_devid IS NOT NULL",
    ),
    ("g_gadgets_tc2_lf_542", "SELECT * FROM g_gadgets_tc2_lf_542 WHERE order_id = %s"),
    ("g_gadgets_tc2_df_339", "SELECT * FROM g_gadgets_tc2_df_339 WHERE order_id = %s"),
]


def _make_crc32_table() -> list[int]:
    table: list[int] = []
    for idx in range(256):
        c = idx
        for _ in range(8):
            if c & 1:
                c = 0xEDB88320 ^ (c >> 1)
            else:
                c >>= 1
        table.append(c)
    return table


_CRC32_TABLE = _make_crc32_table()


def _zipcrypto_encrypt(data: bytes, crc32_val: int, password: str) -> bytes:
    """使用标准 PKWARE ZipCrypto 算法加密压缩字节流。"""
    key0 = 0x12345678
    key1 = 0x23456789
    key2 = 0x34567890
    crc_table = _CRC32_TABLE

    def update_keys(byte_val: int) -> None:
        nonlocal key0, key1, key2
        key0 = ((key0 >> 8) ^ crc_table[(key0 ^ byte_val) & 0xFF]) & 0xFFFFFFFF
        key1 = (((key1 + (key0 & 0xFF)) * 134775813) + 1) & 0xFFFFFFFF
        key2 = ((key2 >> 8) ^ crc_table[(key2 ^ ((key1 >> 24) & 0xFF)) & 0xFF]) & 0xFFFFFFFF

    for pb in password.encode("utf-8"):
        update_keys(pb)

    header = bytearray(os.urandom(11))
    header.append((crc32_val >> 24) & 0xFF)

    out = bytearray(len(header) + len(data))
    pos = 0
    for source in (header, data):
        for byte_val in source:
            temp = (key2 | 2) & 0xFFFF
            keystream = ((temp * (temp ^ 1)) >> 8) & 0xFF
            out[pos] = byte_val ^ keystream
            pos += 1
            update_keys(byte_val)
    return bytes(out)


def write_zipcrypto_archive(
    output_dir: str | Path,
    archive_stem: str,
    inner_filename: str,
    payload: dict[str, Any],
    password: str,
) -> Path:
    """将 JSON 序列化并打包为传统 ZipCrypto 加密 .zip（文件直接位于压缩包根目录），原子写入目标目录。"""
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    raw_bytes = json.dumps(payload, ensure_ascii=False, indent=4).encode("utf-8")
    crc32_val = zlib.crc32(raw_bytes) & 0xFFFFFFFF

    compressor = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
    compressed_bytes = compressor.compress(raw_bytes) + compressor.flush()
    encrypted_bytes = _zipcrypto_encrypt(compressed_bytes, crc32_val, password)

    now = time.localtime()
    dos_time = ((now.tm_hour & 0x1F) << 11) | ((now.tm_min & 0x3F) << 5) | ((now.tm_sec // 2) & 0x1F)
    dos_year = max(1980, now.tm_year) - 1980
    dos_date = ((dos_year & 0x7F) << 9) | ((now.tm_mon & 0x0F) << 5) | (now.tm_mday & 0x1F)

    name_bytes = inner_filename.encode("utf-8")
    flags = 0x0801  # Bit 0: ZipCrypto 加密；Bit 11: UTF-8 文件名
    comp_method = 8  # DEFLATED
    comp_size = len(encrypted_bytes)
    uncomp_size = len(raw_bytes)

    local_header = struct.pack(
        "<IHHHHHIIIHH",
        0x04034B50,
        20,
        flags,
        comp_method,
        dos_time,
        dos_date,
        crc32_val,
        comp_size,
        uncomp_size,
        len(name_bytes),
        0,
    )
    cd_offset = len(local_header) + len(name_bytes) + comp_size
    central_header = struct.pack(
        "<IHHHHHHIIIHHHHHII",
        0x02014B50,
        20,
        20,
        flags,
        comp_method,
        dos_time,
        dos_date,
        crc32_val,
        comp_size,
        uncomp_size,
        len(name_bytes),
        0,
        0,
        0,
        0,
        0,
        0,
    )
    cd_record = central_header + name_bytes
    eocd = struct.pack(
        "<IHHHHIIH",
        0x06054B50,
        0,
        0,
        1,
        1,
        len(cd_record),
        cd_offset,
        0,
    )

    with tempfile.TemporaryDirectory(prefix=".old_order_", dir=str(output_path)) as temp_dir:
        tmp_zip = Path(temp_dir) / "result.zip"
        with tmp_zip.open("wb") as handle:
            handle.write(local_header)
            handle.write(name_bytes)
            handle.write(encrypted_bytes)
            handle.write(cd_record)
            handle.write(eocd)
        target_path = output_path / f"{archive_stem}.zip"
        os.replace(tmp_zip, target_path)
        return target_path


def to_camel_case(snake_str: str) -> str:
    """将数据库下划线列名转换为移动端小驼峰字段名。"""
    if not snake_str:
        return snake_str
    text = str(snake_str).strip()
    if "_" not in text:
        return text.lower() if text.isupper() else text
    parts = [part for part in text.lower().split("_") if part]
    if not parts:
        return text
    return parts[0] + "".join(part.title() for part in parts[1:])


def _format_value(table_name: str, key: str, value: Any) -> Any:
    if value is None:
        return None
    if key in STRICT_BOOL_KEYS_BY_TABLE.get(table_name, ()):
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes")
    if key in STRICT_FLOAT_KEYS_BY_TABLE.get(table_name, ()):
        if isinstance(value, bool):
            return 0.0
        try:
            return float(value)
        except (TypeError, ValueError):
            return value
    if key in STRICT_INT_KEYS_BY_TABLE.get(table_name, ()):
        if isinstance(value, bool):
            return 0
        try:
            return int(Decimal(str(value)))
        except Exception:
            return value

    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return str(int(value)) if value % 1 == 0 else str(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, datetime.date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def clean_old_order_tables(
    raw_tables: dict[str, list[dict[str, Any]]],
    inner_trans_id: str,
) -> dict[str, list[dict[str, Any]]]:
    """按参考包规范清洗旧工单各表数据：省略 NULL、过滤服务端冗余字段、对齐类型与虚拟字段。"""
    result: dict[str, list[dict[str, Any]]] = {}
    resolved_trans_id = str(inner_trans_id or "").strip()

    for table_name, rows in raw_tables.items():
        excluded = GLOBAL_EXCLUDED_CAMEL_KEYS | TABLE_EXCLUDED_CAMEL_KEYS.get(table_name, frozenset())
        cleaned_rows: list[dict[str, Any]] = []

        for row in rows:
            cleaned: dict[str, Any] = {}
            for raw_key, raw_val in row.items():
                if table_name == "pd_dc_orders_photo" and str(raw_key).lower() in ("dept_id", "part_id"):
                    target_key = str(raw_key).lower()
                else:
                    target_key = to_camel_case(str(raw_key))

                if target_key in excluded or raw_val is None:
                    continue

                formatted = _format_value(table_name, target_key, raw_val)
                if formatted is not None:
                    cleaned[target_key] = formatted

            # 客户端虚拟字段与缺失默认值补全
            if table_name == "pd_dc_orders":
                cleaned["isCheck"] = bool(cleaned.get("isCheck", False))
                if not cleaned.get("cjDataType"):
                    cleaned["cjDataType"] = "0"
            elif table_name == "pd_app_point":
                if resolved_trans_id:
                    cleaned["transId"] = resolved_trans_id
                cleaned.setdefault("lastPointDist", 0.0)
                cleaned.setdefault("wcj", 0)
                cleaned.setdefault("ycj", 0)
                if not cleaned.get("cjDataType"):
                    cleaned["cjDataType"] = "0"
            elif table_name == "net_df_breaker":
                if resolved_trans_id:
                    cleaned["transId"] = resolved_trans_id
            elif table_name == "net_lf_branch_usertable":
                if not cleaned.get("dhhm"):
                    cleaned["dhhm"] = "***"

            cleaned_rows.append(dict(sorted(cleaned.items())))

        result[table_name] = cleaned_rows

    return result


def _row_get_ci(row: dict[str, Any], *keys: str) -> str:
    lower_map = {str(k).lower(): v for k, v in row.items()}
    for key in keys:
        val = lower_map.get(key.lower())
        if val is not None:
            if isinstance(val, datetime.datetime):
                return val.strftime("%Y-%m-%d %H:%M:%S")
            if isinstance(val, datetime.date):
                return val.strftime("%Y-%m-%d")
            return str(val).strip()
    return ""


def _connect_mysql(
    mysql_db: dict[str, Any],
    timeout: int,
    *,
    read_timeout: int | None = 30,
    write_timeout: int | None = 30,
) -> pymysql.connections.Connection:
    return pymysql.connect(
        host=str(mysql_db["host"]).strip(),
        port=int(mysql_db.get("port", 3306)),
        user=str(mysql_db["user"]).strip(),
        password=str(mysql_db["password"]),
        database=str(mysql_db["database"]).strip(),
        charset="utf8mb4",
        connect_timeout=timeout,
        read_timeout=read_timeout,
        write_timeout=write_timeout,
        cursorclass=DictCursor,
    )


def _close_mysql_conn(conn: Any) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception:
        pass


def _is_mysql_connection_error(exc: Exception) -> bool:
    if isinstance(exc, (pymysql.err.InterfaceError, ConnectionError, TimeoutError, OSError)):
        return True
    if isinstance(exc, pymysql.err.OperationalError) and exc.args:
        return exc.args[0] in (2003, 2006, 2013)
    return False


def _format_old_order_error(exc: Exception, secrets: list[str], read_timeout: int) -> str:
    detail = redact_error(exc, secrets)
    exc_name = type(exc).__name__
    hint = ""
    if isinstance(exc, pymysql.err.OperationalError) and exc.args:
        code = exc.args[0]
        if code == 2013:
            if "timed out" in detail.lower():
                hint = f"（单表查询超过 {read_timeout} 秒超时，可能是表数据量大或缺少索引）"
            else:
                hint = "（查询过程中数据库连接被中断）"
        elif code == 2006:
            hint = "（MySQL 连接已断开）"
    elif isinstance(exc, pymysql.err.InterfaceError) and exc.args == (0, ""):
        hint = "（MySQL 连接已关闭）"
    return f"[{exc_name}] {detail}{hint}" if detail else f"[{exc_name}]{hint}"


def test_mysql_connection(mysql_db: dict[str, Any], timeout: int = 10) -> None:
    """测试 MySQL 数据库连接。"""
    conn = None
    try:
        conn = _connect_mysql(mysql_db, timeout=timeout)
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    finally:
        _close_mysql_conn(conn)


def query_old_order_summaries(
    mysql_db: dict[str, Any],
    order_ids: list[str],
    connect_timeout: int = 8,
    *,
    on_log: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    register_cancel: Callable[[Callable[[], None] | None], None] | None = None,
) -> dict[str, dict[str, str] | None]:
    """复用单次 MySQL 连接批量查询主工单摘要信息，返回 {order_id: summary_dict | None}。"""
    results: dict[str, dict[str, str] | None] = {}
    if not order_ids:
        return results

    def _log(msg: str) -> None:
        if on_log:
            on_log(msg)

    def _status(msg: str) -> None:
        if on_status:
            on_status(msg)

    def _check_cancel() -> None:
        if cancel_event and cancel_event.is_set():
            raise OperationCancelled("旧工单查询已取消")

    total = len(order_ids)
    host = str(mysql_db.get("host", "")).strip()
    port = mysql_db.get("port", "")
    database = str(mysql_db.get("database", "")).strip()

    conn: pymysql.connections.Connection | None = None
    current_stage = "连接 MySQL"
    stage_started = time.monotonic()
    try:
        _check_cancel()
        _log(f"正在连接 MySQL（{host}:{port}/{database}，连接超时 {connect_timeout}s）…")
        conn = _connect_mysql(mysql_db, timeout=connect_timeout)
        if register_cancel:
            register_cancel(lambda: _close_mysql_conn(conn))
        conn_elapsed = time.monotonic() - stage_started
        _log(f"MySQL 已连接（耗时 {conn_elapsed:.2f}s），开始验证 {total} 个旧工单…")

        with conn.cursor() as cursor:
            for idx, order_id in enumerate(order_ids, start=1):
                _check_cancel()
                current_stage = f"查询旧工单 {order_id} ({idx}/{total})"
                stage_started = time.monotonic()
                _status(f"正在验证旧工单 {idx}/{total}：{order_id}…")
                cursor.execute("SELECT * FROM pd_dc_orders WHERE order_id = %s", (order_id,))
                rows = cursor.fetchall()
                elapsed = time.monotonic() - stage_started
                if total <= 5 or elapsed >= 2.0:
                    _log(f"  · 旧工单 {order_id} 查询完成（耗时 {elapsed:.2f}s，命中 {len(rows)} 条）")
                if not rows:
                    results[order_id] = None
                    continue
                row = rows[0]
                results[order_id] = {
                    "order_id": _row_get_ci(row, "order_id") or order_id,
                    "order_name": _row_get_ci(row, "order_name") or "-",
                    "inner_trans_id": _row_get_ci(row, "inner_trans_id") or "-",
                    "inner_trans_name": _row_get_ci(row, "inner_trans_name") or "未知台区",
                    "depart_name": _row_get_ci(row, "depart_name") or "-",
                    "create_time": _row_get_ci(row, "create_time"),
                }
    except OperationCancelled:
        raise
    except Exception as exc:
        if cancel_event and cancel_event.is_set():
            raise OperationCancelled("旧工单查询已取消") from exc
        elapsed = time.monotonic() - stage_started
        detail = redact_error(exc, [str(mysql_db.get("password", ""))])
        raise RuntimeError(
            f"[{current_stage}，耗时 {elapsed:.1f}s] [{type(exc).__name__}] {detail}"
        ) from exc
    finally:
        if register_cancel:
            register_cancel(None)
        _close_mysql_conn(conn)
    return results


def export_old_orders(
    mysql_db: dict[str, Any],
    orders: list[dict[str, str]],
    output_dir: str | Path,
    *,
    zip_prefix: str = DEFAULT_OLD_ORDER_ZIP_PREFIX,
    read_timeout: int = 180,
    on_status: Callable[[str], None] | None = None,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int], None] | None = None,
    on_task_update: Callable[[dict[str, str], str, dict[str, str] | None], None] | None = None,
    cancel_event: threading.Event | None = None,
    register_cancel: Callable[[Callable[[], None] | None], None] | None = None,
) -> ExportSummary:
    """按旧工单清单逐个从 MySQL 导出并打包为 ZipCrypto 加密 ZIP，支持断线重连、取消、逐表诊断日志与错误脱敏。"""
    db_password = str(mysql_db.get("password", ""))
    total = len(orders)
    total_tables = len(OLD_ORDER_QUERIES)
    succeeded = 0
    failed = 0
    cancelled = False
    conn: pymysql.connections.Connection | None = None

    class _OrderCancelled(Exception):
        pass

    def _log(msg: str) -> None:
        if on_log:
            on_log(msg)

    def _status(msg: str) -> None:
        if on_status:
            on_status(msg)

    def _progress(value: int) -> None:
        if on_progress:
            on_progress(value)

    def _task_update(order: dict[str, str], state: str, meta: dict[str, str] | None = None) -> None:
        if on_task_update:
            on_task_update(order, state, meta)

    def _ensure_conn() -> pymysql.connections.Connection:
        nonlocal conn
        if conn is not None and getattr(conn, "open", True):
            try:
                conn.ping(reconnect=True)
                return conn
            except Exception:
                _close_mysql_conn(conn)
                conn = None
        else:
            _close_mysql_conn(conn)
            conn = None
        conn = _connect_mysql(
            mysql_db, timeout=15, read_timeout=read_timeout, write_timeout=60
        )
        if register_cancel:
            register_cancel(lambda: _close_mysql_conn(conn))
        return conn

    processed = 0
    try:
        conn = _connect_mysql(
            mysql_db, timeout=15, read_timeout=read_timeout, write_timeout=60
        )
        if register_cancel:
            register_cancel(lambda: _close_mysql_conn(conn))
        for index, order in enumerate(orders, start=1):
            if cancel_event and cancel_event.is_set():
                cancelled = True
                for remaining in orders[index - 1 :]:
                    _task_update(remaining, "cancelled")
                _log(f"已取消后续导出（已完成 {index - 1}/{total}）。")
                break

            order_id = order["order_id"]
            zip_password = f"{zip_prefix}{order_id}"
            secrets = [db_password, zip_password]
            display_name = order.get("inner_trans_name") or order_id
            _status(f"正在导出 {index}/{total}：{display_name}")
            _task_update(order, "running")
            _log(f"[{index}/{total}] 正在提取旧工单 {order_id}（{display_name}）")

            order_started = time.monotonic()
            current_stage = "连接数据库"
            stage_started = order_started
            try:
                active_conn = _ensure_conn()
                raw_tables: dict[str, list[dict[str, Any]]] = {}
                with active_conn.cursor() as cursor:
                    for tbl_idx, (table_name, sql) in enumerate(OLD_ORDER_QUERIES, start=1):
                        if cancel_event and cancel_event.is_set():
                            raise _OrderCancelled()
                        current_stage = f"查询表 {table_name} ({tbl_idx}/{total_tables})"
                        stage_started = time.monotonic()
                        _status(
                            f"正在导出 {index}/{total}：{display_name}（{tbl_idx}/{total_tables} {table_name}）"
                        )
                        try:
                            cursor.execute(sql, (order_id,))
                            rows = list(cursor.fetchall() or [])
                            raw_tables[table_name] = rows
                            tbl_elapsed = time.monotonic() - stage_started
                            if tbl_elapsed >= 3.0:
                                _log(
                                    f"  · 表 {table_name} [{tbl_idx}/{total_tables}] 查询较慢：耗时 {tbl_elapsed:.1f}s，返回 {len(rows)} 行"
                                )
                        except pymysql.MySQLError as sql_exc:
                            if (
                                table_name != "pd_dc_orders"
                                and sql_exc.args
                                and sql_exc.args[0] == 1146
                            ):
                                raw_tables[table_name] = []
                                _log(f"提示：表 {table_name} 不存在，已按空表跳过。")
                                continue
                            raise

                order_rows = raw_tables.get("pd_dc_orders", [])
                if not order_rows:
                    raise ValueError(f"数据库中未查到主工单 {order_id}")

                current_stage = "数据清洗与加密打包"
                stage_started = time.monotonic()
                _status(f"正在打包 {index}/{total}：{display_name}")

                head = order_rows[0]
                resolved_order_id = _row_get_ci(head, "order_id") or order_id
                inner_trans_id = _row_get_ci(head, "inner_trans_id")
                inner_trans_name = _row_get_ci(head, "inner_trans_name") or "未知台区"
                order_name = _row_get_ci(head, "order_name") or "-"
                depart_name = _row_get_ci(head, "depart_name") or "-"
                create_time = _row_get_ci(head, "create_time")

                cleaned_payload = clean_old_order_tables(raw_tables, inner_trans_id)
                archive_stem = safe_folder_name(f"{inner_trans_name}-{resolved_order_id}")
                archive_path = write_zipcrypto_archive(
                    output_dir,
                    archive_stem,
                    f"{resolved_order_id}.json",
                    cleaned_payload,
                    zip_password,
                )

                meta = {
                    "order_id": resolved_order_id,
                    "order_name": order_name,
                    "inner_trans_id": inner_trans_id or "-",
                    "inner_trans_name": inner_trans_name,
                    "depart_name": depart_name,
                    "create_time": create_time,
                }
                succeeded += 1
                _task_update(order, "success", meta)
                point_cnt = len(cleaned_payload.get("pd_app_point", []))
                line_cnt = len(cleaned_payload.get("pd_app_line", []))
                order_elapsed = time.monotonic() - order_started
                _log(
                    f"导出成功：{archive_path.name}（点设备 {point_cnt}，线段 {line_cnt}，耗时 {order_elapsed:.1f}s，解压密码：{zip_password}）"
                )
            except _OrderCancelled:
                cancelled = True
                for remaining in orders[index - 1 :]:
                    _task_update(remaining, "cancelled")
                _log(f"已取消导出（已完成 {index - 1}/{total}）。")
                break
            except Exception as exc:
                failed += 1
                stage_elapsed = time.monotonic() - stage_started
                conn_broken = _is_mysql_connection_error(exc) or (
                    conn is not None and not getattr(conn, "open", True)
                )
                if conn_broken:
                    _close_mysql_conn(conn)
                    conn = None
                elif conn is not None:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                _task_update(order, "failed")
                _log(
                    f"导出失败（{order_id}）[{current_stage}，耗时 {stage_elapsed:.1f}s]：{_format_old_order_error(exc, secrets, read_timeout)}"
                )
                if conn_broken and index < total:
                    _log("提示：MySQL 连接已中断，下一工单将自动重连。")

            processed = index
            _progress(index)
    except Exception as exc:
        for remaining in orders[processed:]:
            _task_update(remaining, "failed")
        failed += total - (succeeded + failed)
        _log(f"旧工单导出未能完成：{_format_old_order_error(exc, [db_password], read_timeout)}")
    finally:
        if register_cancel:
            register_cancel(None)
        _close_mysql_conn(conn)

    return ExportSummary(
        total=total,
        succeeded=succeeded,
        failed=failed,
        cancelled=cancelled,
    )

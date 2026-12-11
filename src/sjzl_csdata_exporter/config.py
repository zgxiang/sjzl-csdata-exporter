"""应用常量、SQL 语句以及 Windows DPAPI 加密配置读写。"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

# 保持与原版一致，确保可无缝读取已保存的 %APPDATA%\采集数据导出工具\settings.bin
APP_NAME = "采集数据导出工具"

DEFAULT_OLD_ORDER_ZIP_PREFIX = "Ztzn#"

DEFAULT_STATIONS: list[tuple[str, str]] = [
    ("434010902", "麓山供电服务站"),
    ("434010510", "湘龙供电服务站"),
    ("434010506", "黄花供电所"),
    ("434010502", "榔梨供电所"),
    ("434010910", "滨江供电服务站"),
]

DEFAULT_TASKS: list[tuple[str, str]] = [
    ("434010506", "0100342207"),
    ("434010506", "0100593662"),
    ("434010506", "0100309922"),
    ("434010506", "0100278273"),
    ("434010506", "0100334719"),
    ("434010506", "0199964028"),
    ("434010506", "0100428807"),
    ("434010506", "0100336984"),
    ("434010506", "0100350741"),
    ("434010506", "0199964029"),
    ("434010506", "0100338183"),
    ("434010506", "0100424499"),
]

SQL_TQ = """
SELECT
    tg_no AS "tgNo",
    tg_nm AS "tgNm",
    pub_priv_dsc AS "pubPrivDsc",
    tg_org_no AS "tgOrgNo",
    tg_org_nm AS "tgOrgNm",
    line_id AS "lineId",
    line_nm AS "lineNm",
    substation_id AS "substationId",
    substation_nm AS "substationNm",
    nmplate_cap AS "nmplateCap",
    pms_eqp_no AS "pmsEqpNo",
    cons_no AS "consNo",
    meter_asst_no AS "meterAsstNo",
    meter_id AS "meterId"
FROM tqyzt.ads_cst_tqyzt_tqxx_wf
WHERE tg_org_no = %s AND tg_no = %s
ORDER BY tg_no
"""

SQL_YH = """
SELECT
    cons_no AS "consNo",
    cons_nm AS "consNm",
    elec_addr AS "elecAddr",
    feed_volt_dsc AS "feedVoltDsc",
    box_asset_no AS "boxAssetNo",
    mr_sect_no AS "mrSectNo",
    mr_sect_nm AS "mrSectNm",
    meter_asst_no AS "meterAsstNo",
    meter_bar_code AS "meterBarCode",
    tg_no AS "tgNo",
    tg_nm AS "tgNm",
    tg_org_nm AS "tgOrgNm",
    '***' AS "fstTel",
    building_no AS "buildingNo",
    room_no AS "roomNo",
    is_charging AS "isCharging"
FROM tqyzt.ads_cst_tqyzt_yhxx_wf
WHERE tg_org_no = %s AND tg_no = %s AND main_purpose = '01'
ORDER BY tg_no
"""

SQL_YH_COUNT = """
SELECT COUNT(*) AS "userCount"
FROM tqyzt.ads_cst_tqyzt_yhxx_wf
WHERE tg_org_no = %s AND tg_no = %s AND main_purpose = '01'
"""


def settings_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    folder = Path(base) / APP_NAME
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "settings.bin"


def log_dir_path() -> Path:
    folder = settings_path().parent / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def log_file_path() -> Path:
    return log_dir_path() / "app.log"


_LOG_LOCK = threading.Lock()


def append_diagnostic_log(
    channel: str,
    level: str,
    message: str,
    *,
    max_bytes: int = 2 * 1024 * 1024,
    backup_count: int = 3,
) -> None:
    """线程安全地追加写入本地诊断日志，超过阈值后按 app.log.1..N 轮转。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    clean_msg = str(message).replace("\r", " ").replace("\n", " | ")
    line = f"{stamp} [{channel}][{level.upper()}] {clean_msg}\n"
    try:
        with _LOG_LOCK:
            path = log_file_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            if max_bytes > 0 and path.exists() and path.stat().st_size >= max_bytes:
                for idx in range(backup_count, 0, -1):
                    src = path.with_name(f"{path.name}.{idx}" if idx > 0 else path.name)
                    if idx == backup_count:
                        if src.exists():
                            src.unlink(missing_ok=True)
                    else:
                        dst = path.with_name(f"{path.name}.{idx + 1}")
                        if src.exists():
                            src.replace(dst)
                if backup_count >= 1 and path.exists():
                    path.replace(path.with_name(f"{path.name}.1"))
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
    except OSError:
        pass


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _make_blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data)
    blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    return blob, buffer


def protect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("本工具的设置加密目前仅支持 Windows。")
    source, _source_buffer = _make_blob(data)
    destination = _DataBlob()
    crypt = ctypes.windll.crypt32.CryptProtectData
    crypt.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt.restype = wintypes.BOOL
    if not crypt(ctypes.byref(source), APP_NAME, None, None, None, 1, ctypes.byref(destination)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(destination.pbData, destination.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(destination.pbData)


def unprotect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("本工具的设置加密目前仅支持 Windows。")
    source, _source_buffer = _make_blob(data)
    destination = _DataBlob()
    crypt = ctypes.windll.crypt32.CryptUnprotectData
    crypt.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt.restype = wintypes.BOOL
    if not crypt(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(destination)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(destination.pbData, destination.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(destination.pbData)


def load_settings() -> dict[str, Any]:
    path = settings_path()
    if not path.exists():
        return {}
    try:
        return json.loads(unprotect(path.read_bytes()).decode("utf-8"))
    except Exception:
        return {}


def save_settings(settings: dict[str, Any]) -> None:
    payload = json.dumps(settings, ensure_ascii=False).encode("utf-8")
    encrypted = protect(payload)
    target = settings_path()
    tmp_path = target.with_suffix(".bin.tmp")
    tmp_path.write_bytes(encrypted)
    os.replace(tmp_path, target)


def normalize_stations(raw_rows: Any) -> list[tuple[str, str]]:
    """清洗并去重供电单位配置，若为空则回退至默认列表。"""
    if not isinstance(raw_rows, list):
        return DEFAULT_STATIONS.copy()
    result: list[tuple[str, str]] = []
    seen_codes: set[str] = set()
    seen_names: set[str] = set()
    for row in raw_rows:
        if isinstance(row, (list, tuple)) and len(row) == 2:
            code, name = str(row[0]).strip(), str(row[1]).strip()
            if code and name and code not in seen_codes and name not in seen_names:
                result.append((code, name))
                seen_codes.add(code)
                seen_names.add(name)
    return result or DEFAULT_STATIONS.copy()


def normalize_tasks(
    raw_tasks: Any,
    station_name_by_code: dict[str, str],
) -> list[dict[str, str]]:
    """兼容旧版列表格式与新版字典格式的任务配置。"""
    source = raw_tasks if isinstance(raw_tasks, list) else DEFAULT_TASKS
    result: list[dict[str, str]] = []
    for task in source:
        if isinstance(task, dict):
            code = str(task.get("org", "")).strip()
            name = str(task.get("org_name") or station_name_by_code.get(code, code)).strip()
            tg = str(task.get("tg", "")).strip()
            tg_name = str(task.get("tg_name") or "待刷新")
            user_count = str(task.get("user_count", "-"))
            if tg_name in ("待查询", "请重新添加"):
                tg_name = "待刷新"
            if user_count == "待查询":
                user_count = "-"
        elif isinstance(task, (list, tuple)) and len(task) >= 2:
            code, tg = str(task[0]).strip(), str(task[1]).strip()
            name = station_name_by_code.get(code, code)
            tg_name, user_count = "待刷新", "-"
        else:
            continue
        if code and tg:
            result.append(
                {
                    "org": code,
                    "org_name": name,
                    "tg": tg,
                    "tg_name": tg_name,
                    "user_count": user_count,
                }
            )
    return result


def normalize_old_orders(raw_orders: Any) -> list[dict[str, str]]:
    """清洗并去重已保存的旧工单任务列表。"""
    if not isinstance(raw_orders, list):
        return []
    result: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for item in raw_orders:
        if isinstance(item, dict):
            order_id = str(item.get("order_id", "")).strip()
            if not order_id or order_id in seen_ids:
                continue
            seen_ids.add(order_id)
            result.append(
                {
                    "order_id": order_id,
                    "order_name": str(item.get("order_name") or "-").strip() or "-",
                    "inner_trans_id": str(item.get("inner_trans_id") or "-").strip() or "-",
                    "inner_trans_name": str(item.get("inner_trans_name") or "待刷新").strip() or "待刷新",
                    "depart_name": str(item.get("depart_name") or "-").strip() or "-",
                    "create_time": str(item.get("create_time") or "").strip(),
                }
            )
        elif isinstance(item, str):
            order_id = item.strip()
            if not order_id or order_id in seen_ids:
                continue
            seen_ids.add(order_id)
            result.append(
                {
                    "order_id": order_id,
                    "order_name": "-",
                    "inner_trans_id": "-",
                    "inner_trans_name": "待刷新",
                    "depart_name": "-",
                    "create_time": "",
                }
            )
    return result

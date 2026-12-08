"""数据库查询与 AES-256 加密压缩包导出核心逻辑（与 UI 解耦）。"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

import psycopg2
from psycopg2.extras import RealDictCursor
import pyzipper

from .config import SQL_TQ, SQL_YH, SQL_YH_COUNT

_RESERVED_WIN_NAMES = {"CON", "PRN", "AUX", "NUL"}


@dataclass(frozen=True)
class ExportSummary:
    total: int
    succeeded: int
    failed: int
    cancelled: bool = False


def safe_folder_name(name: str) -> str:
    """将台区名称清洗为合法的 Windows 目录/文件名。"""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if not cleaned:
        cleaned = "未知台区"
    upper = cleaned.upper()
    if upper in _RESERVED_WIN_NAMES or re.fullmatch(r"COM[1-9]|LPT[1-9]", upper):
        cleaned = "_" + cleaned
    return cleaned[:120]


def redact_error(error: Any, secrets: Iterable[str]) -> str:
    """对错误信息中的敏感密码脱敏。"""
    text = str(error)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "******")
    return text


def parse_tg_inputs(raw_text: str) -> list[str]:
    """解析单个或批量粘贴的台区编号（支持逗号、分号、空格、换行分隔），保持顺序并去重。"""
    tokens = [part.strip() for part in re.split(r"[\s,，;；]+", raw_text.strip()) if part.strip()]
    seen: set[str] = set()
    ordered: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            ordered.append(token)
    return ordered


def test_db_connection(db: dict[str, Any], timeout: int = 10) -> None:
    """测试 PostgreSQL 数据库连接。"""
    conn = None
    try:
        conn = psycopg2.connect(**db, connect_timeout=timeout)
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    finally:
        if conn:
            conn.close()


def query_tg_summaries_batch(
    db: dict[str, Any],
    org_tg_pairs: list[tuple[str, str]],
    connect_timeout: int = 8,
    statement_timeout_ms: int = 10000,
) -> dict[tuple[str, str], tuple[str, int] | None]:
    """复用单次连接按 (org, tg) 批量查询台区名称与用户数。"""
    results: dict[tuple[str, str], tuple[str, int] | None] = {}
    if not org_tg_pairs:
        return results
    conn = None
    try:
        conn = psycopg2.connect(
            **db,
            connect_timeout=connect_timeout,
            options=f"-c statement_timeout={statement_timeout_ms}",
        )
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            for org, tg in org_tg_pairs:
                cursor.execute(SQL_TQ, (org, tg))
                tq_rows = cursor.fetchall()
                if not tq_rows:
                    results[(org, tg)] = None
                    continue
                cursor.execute(SQL_YH_COUNT, (org, tg))
                user_count = int(cursor.fetchone()["userCount"])
                tg_name = str(tq_rows[0].get("tgNm") or "未知台区").strip()
                results[(org, tg)] = (tg_name, user_count)
    finally:
        if conn:
            conn.close()
    return results


def query_tg_summaries(
    db: dict[str, Any],
    org: str,
    tg_codes: list[str],
    connect_timeout: int = 8,
    statement_timeout_ms: int = 10000,
) -> dict[str, tuple[str, int] | None]:
    """复用单次连接批量校验同一供电单位下的台区编号，返回 {tg_code: (tg_name, user_count) | None}。"""
    batch = query_tg_summaries_batch(
        db,
        [(org, tg) for tg in tg_codes],
        connect_timeout=connect_timeout,
        statement_timeout_ms=statement_timeout_ms,
    )
    return {tg: batch.get((org, tg)) for tg in tg_codes}


def write_encrypted_archive(
    output_dir: str | Path,
    folder_name: str,
    payload: dict[str, Any],
    zip_password: str,
) -> Path:
    """将查询结果序列化为 tqxx.json 并打包为 AES-256 加密 ZIP，原子替换目标文件。"""
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".tq_export_", dir=str(output_path)) as temp_dir:
        source_dir = Path(temp_dir) / folder_name
        source_dir.mkdir()
        json_path = source_dir / "tqxx.json"
        with json_path.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=4, default=str)

        archive_tmp = Path(temp_dir) / "result.zip"
        with pyzipper.AESZipFile(
            archive_tmp, "w", compression=pyzipper.ZIP_DEFLATED
        ) as archive:
            archive.setpassword(zip_password.encode("utf-8"))
            archive.setencryption(pyzipper.WZ_AES, nbits=256)
            archive.write(json_path, arcname=f"{folder_name}/tqxx.json")

        archive_path = output_path / f"{folder_name}.zip"
        os.replace(archive_tmp, archive_path)
        return archive_path


def export_tasks(
    db: dict[str, Any],
    zip_password: str,
    tasks: list[dict[str, str]],
    output_dir: str | Path,
    *,
    on_status: Callable[[str], None] | None = None,
    on_log: Callable[[str], None] | None = None,
    on_progress: Callable[[int], None] | None = None,
    on_task_update: Callable[[dict[str, str], str, str | None, int | None], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> ExportSummary:
    """按任务清单逐个导出台区数据压缩包，支持安全取消、逐项状态回调与错误脱敏。"""
    secrets = [str(db.get("password", "")), zip_password]
    total = len(tasks)
    succeeded = 0
    failed = 0
    cancelled = False
    conn = None

    def _log(msg: str) -> None:
        if on_log:
            on_log(msg)

    def _status(msg: str) -> None:
        if on_status:
            on_status(msg)

    def _progress(value: int) -> None:
        if on_progress:
            on_progress(value)

    def _task_update(
        task: dict[str, str],
        state: str,
        tg_name: str | None = None,
        user_count: int | None = None,
    ) -> None:
        if on_task_update:
            on_task_update(task, state, tg_name, user_count)

    processed = 0
    try:
        conn = psycopg2.connect(**db, connect_timeout=15)
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            for index, task in enumerate(tasks, start=1):
                if cancel_event and cancel_event.is_set():
                    cancelled = True
                    for remaining in tasks[index - 1 :]:
                        _task_update(remaining, "cancelled")
                    _log(f"已取消后续导出（已完成 {index - 1}/{total}）。")
                    break

                org, tg = task["org"], task["tg"]
                org_name = task["org_name"]
                _status(f"正在处理 {index}/{total}：{task.get('tg_name') or tg}")
                _task_update(task, "running")
                _log(f"[{index}/{total}] 正在处理台区 {tg}（{org_name}，单位 {org}）")
                try:
                    cursor.execute(SQL_TQ, (org, tg))
                    tq_list = cursor.fetchall()
                    tg_name = (
                        str(tq_list[0].get("tgNm") or "未知台区").strip()
                        if tq_list
                        else "未知台区"
                    )
                    folder_name = safe_folder_name(f"{tg_name}-采集数据")

                    cursor.execute(SQL_YH, (org, tg))
                    yh_list = cursor.fetchall()
                    payload = {"yhxx": yh_list or [], "tqxx": tq_list or []}

                    archive_path = write_encrypted_archive(
                        output_dir, folder_name, payload, zip_password
                    )
                    succeeded += 1
                    _task_update(task, "success", tg_name, len(yh_list))
                    _log(f"导出成功：{archive_path.name}（用户数 {len(yh_list)}）")
                except Exception as exc:
                    failed += 1
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    detail = redact_error(exc, secrets)
                    _task_update(task, "failed")
                    _log(f"导出失败（{tg}）：{detail}")
                processed = index
                _progress(index)
    except Exception as exc:
        for remaining in tasks[processed:]:
            _task_update(remaining, "failed")
        failed += total - (succeeded + failed)
        _log(f"任务未能完成：{redact_error(exc, secrets)}")
    finally:
        if conn:
            conn.close()

    return ExportSummary(
        total=total,
        succeeded=succeeded,
        failed=failed,
        cancelled=cancelled,
    )

"""采集数据导出工具 Tkinter 图形界面。"""

from __future__ import annotations

import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from .config import (
    APP_NAME,
    load_settings,
    normalize_stations,
    normalize_tasks,
    save_settings,
)
from .exporter import (
    ExportSummary,
    export_tasks,
    parse_tg_inputs,
    query_tg_summaries,
    redact_error,
    test_db_connection,
)


def center_window(window: tk.Toplevel, parent: tk.Misc) -> None:
    window.transient(parent)
    window.update_idletasks()
    width, height = window.winfo_width(), window.winfo_height()
    x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
    y = parent.winfo_rooty() + (parent.winfo_height() - height) // 2
    x = max(0, min(x, window.winfo_screenwidth() - width))
    y = max(0, min(y, window.winfo_screenheight() - height))
    window.geometry(f"+{x}+{y}")


class ExportApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("820x660")
        self.root.minsize(700, 540)

        self.settings: dict[str, Any] = load_settings()
        self.busy = False
        self.cancel_event = threading.Event()
        self.ui_queue: queue.Queue[tuple[Any, tuple[Any, ...]]] = queue.Queue()

        default_out = str(Path.home() / "Documents" / "采集数据导出")
        self.station_options = normalize_stations(self.settings.get("stations"))
        self.station_name_by_code = {code: name for code, name in self.station_options}

        selected_code = str(self.settings.get("selected_station_code", ""))
        if selected_code not in self.station_name_by_code:
            selected_code = self.station_options[0][0]
        self.selected_station_code = selected_code

        self.station_var = tk.StringVar(value=self.station_name_by_code.get(selected_code, ""))
        self.tg_var = tk.StringVar()
        self.output_var = tk.StringVar(value=self.settings.get("output_dir", default_out))
        self.status_var = tk.StringVar(value="就绪")

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(50, self.process_ui_queue)

        initial_tasks = normalize_tasks(self.settings.get("tasks"), self.station_name_by_code)
        for task in initial_tasks:
            self.tasks.insert(
                "",
                "end",
                values=(
                    task["org"],
                    task["org_name"],
                    task["tg"],
                    task["tg_name"],
                    task["user_count"],
                ),
            )
        self.update_count()
        self.log(f"已载入 {len(initial_tasks)} 个台区任务。")
        if not self.settings.get("db", {}).get("host"):
            self.status_var.set("首次使用：请先完成配置")
            self.root.after(400, self.open_settings)

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        style.configure("Treeview", rowheight=27)
        style.configure("Accent.TButton", padding=(14, 8))

        outer = ttk.Frame(self.root, padding=14)
        outer.pack(fill="both", expand=True)

        # 添加台区栏
        add_row = ttk.LabelFrame(outer, text="添加台区（支持回车添加，或多个编号用逗号/空格分隔）", padding=(10, 8))
        add_row.pack(fill="x", pady=(0, 10))
        ttk.Label(add_row, text="供电单位").pack(side="left")
        self.station_combo = ttk.Combobox(
            add_row,
            textvariable=self.station_var,
            values=[name for _code, name in self.station_options],
            state="readonly",
            width=24,
        )
        self.station_combo.pack(side="left", padx=(8, 14))
        self.station_combo.bind("<<ComboboxSelected>>", self.on_station_selected)

        ttk.Label(add_row, text="台区编号").pack(side="left")
        self.tg_entry = ttk.Entry(add_row, textvariable=self.tg_var, width=24)
        self.tg_entry.pack(side="left", padx=(8, 10))
        self.tg_entry.bind("<Return>", lambda _e: self.add_task())

        self.add_button = ttk.Button(add_row, text="添加", command=self.add_task)
        self.add_button.pack(side="left")
        self.station_manage_button = ttk.Button(
            add_row,
            text="管理供电单位",
            command=self.manage_stations,
        )
        self.station_manage_button.pack(side="right")

        # 导出任务标题栏
        task_header = ttk.Frame(outer)
        task_header.pack(fill="x")
        ttk.Label(task_header, text="导出任务", font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
        self.count_label = ttk.Label(task_header, text="0 个台区")
        self.count_label.pack(side="left", padx=(10, 0))
        self.settings_button = ttk.Button(task_header, text="配置", command=self.open_settings)
        self.settings_button.pack(side="right")
        self.delete_button = ttk.Button(task_header, text="删除所选", command=self.delete_task)
        self.delete_button.pack(side="right", padx=(0, 8))

        # 任务表格
        table_frame = ttk.Frame(outer)
        table_frame.pack(fill="both", expand=True, pady=(8, 12))
        columns = ("org", "org_name", "tg", "tg_name", "user_count")
        self.tasks = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="extended")
        headings = {
            "org": ("供电单位编号", 120),
            "org_name": ("供电单位名称", 150),
            "tg": ("台区编号", 120),
            "tg_name": ("台区名称", 190),
            "user_count": ("用户数", 75),
        }
        for column, (label, width) in headings.items():
            self.tasks.heading(column, text=label)
            self.tasks.column(
                column,
                width=width,
                anchor="center",
                stretch=column in ("org_name", "tg_name"),
            )
        self.tasks.bind("<Delete>", lambda _e: self.delete_task())

        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tasks.yview)
        self.tasks.configure(yscrollcommand=scrollbar.set)
        self.tasks.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # 操作与进度条
        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(0, 10))
        self.start_button = ttk.Button(
            actions, text="开始导出", style="Accent.TButton", command=self.start_export
        )
        self.start_button.pack(side="left")
        self.cancel_button = ttk.Button(
            actions, text="取消导出", command=self.cancel_export, state="disabled"
        )
        self.cancel_button.pack(side="left", padx=(8, 0))
        self.open_folder_button = ttk.Button(
            actions, text="打开导出文件夹", command=self.open_output_folder
        )
        self.open_folder_button.pack(side="left", padx=(8, 0))
        self.progress = ttk.Progressbar(actions, mode="determinate")
        self.progress.pack(side="left", fill="x", expand=True, padx=(14, 10))
        ttk.Label(actions, textvariable=self.status_var, width=22, anchor="e").pack(side="right")

        # 运行记录
        log_frame = ttk.LabelFrame(outer, text="运行记录", padding=8)
        log_frame.pack(fill="both", expand=True)
        log_top = ttk.Frame(log_frame)
        log_top.pack(fill="x", pady=(0, 4))
        ttk.Button(log_top, text="清空记录", command=self.clear_log).pack(side="right")

        log_body = ttk.Frame(log_frame)
        log_body.pack(fill="both", expand=True)
        self.log_text = tk.Text(
            log_body, height=8, wrap="word", state="disabled", font=("Consolas", 9)
        )
        log_scroll = ttk.Scrollbar(log_body, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

    def log(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] {message}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def post_ui(self, callback: Any, *args: Any) -> None:
        self.ui_queue.put((callback, args))

    def process_ui_queue(self) -> None:
        while True:
            try:
                callback, args = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            callback(*args)
        self.root.after(50, self.process_ui_queue)

    def tasks_list(self) -> list[dict[str, str]]:
        return [
            {
                "org": str(values[0]),
                "org_name": str(values[1]),
                "tg": str(values[2]),
                "tg_name": str(values[3]),
                "user_count": str(values[4]),
            }
            for values in (self.tasks.item(item, "values") for item in self.tasks.get_children())
        ]

    def update_count(self) -> None:
        count = len(self.tasks.get_children())
        self.count_label.configure(text=f"{count} 个台区")

    def persist_tasks(self) -> None:
        self.settings["tasks"] = self.tasks_list()
        self.settings["stations"] = self.station_options
        self.settings["selected_station_code"] = self.selected_station_code
        try:
            save_settings(self.settings)
        except Exception as exc:
            self.log(f"任务列表无法保存：{exc}")

    def on_station_selected(self, _event: Any = None) -> None:
        selected_name = self.station_var.get()
        self.selected_station_code = next(
            (code for code, name in self.station_options if name == selected_name), ""
        )
        self.settings["selected_station_code"] = self.selected_station_code
        try:
            save_settings(self.settings)
        except Exception as exc:
            self.log(f"供电单位选择无法保存：{exc}")

    def set_busy(self, busy: bool, status: str, *, allow_cancel: bool = False) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.start_button.configure(state=state)
        self.settings_button.configure(state=state)
        self.add_button.configure(state=state)
        self.delete_button.configure(state=state)
        self.station_manage_button.configure(state=state)
        self.station_combo.configure(state="disabled" if busy else "readonly")
        self.tg_entry.configure(state=state)
        self.cancel_button.configure(state="normal" if (busy and allow_cancel) else "disabled")
        self.status_var.set(status)

    def add_task(self) -> None:
        if self.busy:
            return
        if not self.settings.get("db", {}).get("host"):
            self.status_var.set("请先在“配置”中填写数据库连接信息")
            self.log("未查询台区：尚未设置数据库连接。")
            return
        org_name = self.station_var.get().strip()
        org = next((code for code, name in self.station_options if name == org_name), None)
        if not org:
            self.status_var.set("请先选择供电单位")
            self.station_combo.focus_set()
            return

        tg_codes = parse_tg_inputs(self.tg_var.get())
        if not tg_codes:
            self.status_var.set("请输入台区编号")
            self.tg_entry.focus_set()
            return

        existing = {
            (str(values[0]), str(values[2]))
            for values in (self.tasks.item(item, "values") for item in self.tasks.get_children())
        }
        to_query: list[str] = []
        skipped_dup = 0
        for tg in tg_codes:
            if (org, tg) in existing:
                skipped_dup += 1
                self.log(f"台区 {tg} 已存在，未重复添加。")
            else:
                to_query.append(tg)

        if not to_query:
            self.status_var.set("输入的台区均已在导出任务列表中")
            return

        self.set_busy(True, f"正在验证台区（{len(to_query)} 个）")

        def worker() -> None:
            error = None
            records: dict[str, tuple[str, int] | None] = {}
            try:
                records = query_tg_summaries(self.settings["db"], org, to_query)
            except Exception as exc:
                error = redact_error(
                    exc,
                    [
                        str(self.settings["db"].get("password", "")),
                        str(self.settings.get("zip_password", "")),
                    ],
                )
            self.post_ui(finish_add, org, org_name, to_query, records, error, skipped_dup)

        def finish_add(
            code: str,
            name: str,
            queried: list[str],
            records: dict[str, tuple[str, int] | None],
            error: str | None,
            dup_count: int,
        ) -> None:
            self.set_busy(False, "就绪")
            if error:
                self.status_var.set("查询失败，未添加；详情见运行记录")
                self.log(f"台区查询失败，未添加：{error}")
                return

            added = 0
            not_found: list[str] = []
            last_added: tuple[str, int] | None = None
            for tg_code in queried:
                rec = records.get(tg_code)
                if not rec:
                    not_found.append(tg_code)
                    self.log(f"数据库中未查到台区 {tg_code}（{name}），未添加。")
                    continue
                tg_name, user_count = rec
                self.tasks.insert("", "end", values=(code, name, tg_code, tg_name, user_count))
                added += 1
                last_added = (tg_name, user_count)
                self.log(f"已添加有效台区：{tg_name}（{tg_code}），用户数 {user_count}。")

            if added:
                self.update_count()
                self.persist_tasks()
                self.tg_var.set("")
                self.tg_entry.focus_set()

            if len(queried) == 1 and added == 1 and last_added:
                self.status_var.set(f"已添加：{last_added[0]}，用户数 {last_added[1]}")
            elif len(queried) == 1 and not_found:
                self.status_var.set(f"未查到台区 {not_found[0]}，未添加")
            else:
                parts = [f"新增 {added}"]
                if not_found:
                    parts.append(f"未查到 {len(not_found)}")
                if dup_count:
                    parts.append(f"跳过重复 {dup_count}")
                self.status_var.set("，".join(parts))

        threading.Thread(target=worker, daemon=True).start()

    def manage_stations(self) -> None:
        if self.busy:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("供电单位选项")
        dialog.transient(self.root)
        dialog.geometry("560x480")
        dialog.minsize(540, 460)

        frame = ttk.Frame(dialog, padding=14)
        frame.pack(fill="both", expand=True)
        table_frame = ttk.Frame(frame)
        table_frame.pack(fill="both", expand=True)

        tree = ttk.Treeview(table_frame, columns=("code", "name"), show="headings", height=9)
        tree.heading("code", text="供电单位编号")
        tree.heading("name", text="供电单位名称")
        tree.column("code", width=150, anchor="center")
        tree.column("name", width=280, anchor="w")
        tree.pack(fill="both", expand=True)

        def reload_rows() -> None:
            tree.delete(*tree.get_children())
            for code, name in self.station_options:
                tree.insert("", "end", values=(code, name))

        reload_rows()

        form = ttk.LabelFrame(frame, text="添加供电单位", padding=10)
        form.pack(fill="x", pady=(10, 0))
        code_var, name_var = tk.StringVar(), tk.StringVar()
        ttk.Label(form, text="编号").grid(row=0, column=0, sticky="w")
        ttk.Entry(form, textvariable=code_var, width=18).grid(row=0, column=1, padx=(6, 12))
        ttk.Label(form, text="名称").grid(row=0, column=2, sticky="w")
        ttk.Entry(form, textvariable=name_var, width=24).grid(row=0, column=3, padx=(6, 0))

        def add_station() -> None:
            code, name = code_var.get().strip(), name_var.get().strip()
            if not code or not name:
                messagebox.showwarning("信息不完整", "请填写供电单位编号和名称。", parent=dialog)
                return
            if any(
                existing_code == code or existing_name == name
                for existing_code, existing_name in self.station_options
            ):
                messagebox.showwarning("选项重复", "编号或名称已存在，请检查后再添加。", parent=dialog)
                return
            self.station_options.append((code, name))
            self.station_name_by_code[code] = name
            self.station_combo.configure(
                values=[station_name for _code, station_name in self.station_options]
            )
            if not self.selected_station_code:
                self.selected_station_code = code
                self.station_var.set(name)
            reload_rows()
            self.persist_tasks()
            code_var.set("")
            name_var.set("")

        def delete_station() -> None:
            selected = tree.selection()
            if not selected:
                messagebox.showinfo("删除供电单位", "请先选择要删除的单位选项。", parent=dialog)
                return
            selected_codes = {str(tree.item(item, "values")[0]) for item in selected}
            self.station_options = [
                (code, name) for code, name in self.station_options if code not in selected_codes
            ]
            self.station_name_by_code = {code: name for code, name in self.station_options}
            self.station_combo.configure(
                values=[station_name for _code, station_name in self.station_options]
            )
            if self.selected_station_code in selected_codes:
                self.selected_station_code = self.station_options[0][0] if self.station_options else ""
                self.station_var.set(self.station_name_by_code.get(self.selected_station_code, ""))
            reload_rows()
            self.persist_tasks()

        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(10, 0))
        ttk.Button(controls, text="删除所选单位", command=delete_station).pack(side="left")
        ttk.Button(controls, text="添加单位", command=add_station).pack(side="left", padx=(8, 0))
        ttk.Button(controls, text="完成", command=dialog.destroy).pack(side="right")

        center_window(dialog, self.root)
        dialog.grab_set()

    def delete_task(self) -> None:
        if self.busy:
            return
        selected = self.tasks.selection()
        if not selected:
            messagebox.showinfo("删除台区", "请先选择要删除的台区。", parent=self.root)
            return
        for item in selected:
            self.tasks.delete(item)
        self.update_count()
        self.persist_tasks()

    def open_output_folder(self) -> None:
        output = self.output_var.get().strip()
        if not output:
            self.status_var.set("请先在“配置”中选择导出文件夹")
            return
        try:
            Path(output).mkdir(parents=True, exist_ok=True)
            os.startfile(output)
        except Exception as exc:
            messagebox.showerror("无法打开导出文件夹", str(exc), parent=self.root)

    def open_settings(self) -> None:
        if self.busy:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("配置")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill="both", expand=True)

        current = self.settings.get("db", {})
        fields = [
            ("数据库地址", "host", current.get("host", ""), False),
            ("端口", "port", str(current.get("port", "5432")), False),
            ("数据库名称", "database", current.get("database", ""), False),
            ("用户名", "user", current.get("user", ""), False),
            ("数据库密码", "password", current.get("password", ""), True),
        ]
        vars_by_key: dict[str, tk.StringVar] = {}
        for row, (label, key, value, secret) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=5)
            var = tk.StringVar(value=value)
            vars_by_key[key] = var
            ttk.Entry(frame, textvariable=var, width=36, show="*" if secret else "").grid(
                row=row, column=1, padx=(12, 0), pady=5
            )

        ttk.Label(frame, text="压缩包密码").grid(row=5, column=0, sticky="w", pady=5)
        zip_var = tk.StringVar(value=self.settings.get("zip_password", ""))
        ttk.Entry(frame, textvariable=zip_var, width=36, show="*").grid(
            row=5, column=1, padx=(12, 0), pady=5
        )

        ttk.Label(frame, text="导出文件夹").grid(row=6, column=0, sticky="w", pady=5)
        output_var = tk.StringVar(value=self.output_var.get())
        output_row = ttk.Frame(frame)
        output_row.grid(row=6, column=1, sticky="ew", padx=(12, 0), pady=5)
        ttk.Entry(output_row, textvariable=output_var, width=28).pack(
            side="left", fill="x", expand=True
        )

        def browse_output() -> None:
            chosen = filedialog.askdirectory(
                parent=dialog,
                initialdir=output_var.get() or str(Path.home()),
            )
            if chosen:
                output_var.set(chosen)

        ttk.Button(output_row, text="浏览…", command=browse_output).pack(side="left", padx=(8, 0))
        ttk.Label(
            frame,
            text="连接信息保存在当前 Windows 用户下，并由系统加密。",
            foreground="#555555",
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(8, 0))

        buttons = ttk.Frame(frame)
        buttons.grid(row=8, column=0, columnspan=2, sticky="e", pady=(16, 0))
        test_button = ttk.Button(buttons, text="测试连接")
        test_button.pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="取消", command=dialog.destroy).pack(side="left", padx=(0, 8))
        save_button = ttk.Button(buttons, text="保存")
        save_button.pack(side="left")

        def collect() -> dict[str, Any]:
            result: dict[str, Any] = {key: var.get().strip() for key, var in vars_by_key.items()}
            result["password"] = vars_by_key["password"].get()
            try:
                result["port"] = int(result["port"])
            except ValueError:
                raise ValueError("端口必须是数字。")
            if not all(result.get(key) for key in ("host", "database", "user", "password")):
                raise ValueError("请填写完整的数据库连接信息。")
            if not zip_var.get():
                raise ValueError("请填写压缩包密码。")
            if not output_var.get().strip():
                raise ValueError("请选择导出文件夹。")
            return result

        def test_connection() -> None:
            try:
                db = collect()
            except ValueError as exc:
                messagebox.showwarning("设置不完整", str(exc), parent=dialog)
                return
            test_button.configure(state="disabled")

            def worker() -> None:
                error = None
                try:
                    test_db_connection(db, timeout=10)
                except Exception as exc:
                    error = redact_error(exc, [str(db["password"]), zip_var.get()])

                def finish() -> None:
                    if not dialog.winfo_exists():
                        return
                    test_button.configure(state="normal")
                    if error:
                        messagebox.showerror("连接失败", error, parent=dialog)
                    else:
                        messagebox.showinfo("连接成功", "数据库连接正常。", parent=dialog)

                self.post_ui(finish)

            threading.Thread(target=worker, daemon=True).start()

        def save() -> None:
            try:
                db = collect()
                self.settings["db"] = db
                self.settings["zip_password"] = zip_var.get()
                self.output_var.set(output_var.get().strip())
                self.settings["output_dir"] = self.output_var.get()
                self.settings["tasks"] = self.tasks_list()
                self.settings["stations"] = self.station_options
                self.settings["selected_station_code"] = self.selected_station_code
                save_settings(self.settings)
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror("保存失败", str(exc), parent=dialog)
                return
            self.status_var.set("配置已保存")
            self.log("配置已保存到本机。")
            dialog.destroy()

        test_button.configure(command=test_connection)
        save_button.configure(command=save)
        center_window(dialog, self.root)
        dialog.grab_set()

    def start_export(self) -> None:
        if self.busy:
            return
        tasks = self.tasks_list()
        if not tasks:
            messagebox.showwarning("没有任务", "请至少添加一个台区。", parent=self.root)
            return
        if not self.settings.get("db", {}).get("host") or not self.settings.get("zip_password"):
            messagebox.showinfo("需要配置", "请先填写数据库连接和压缩包密码。", parent=self.root)
            self.open_settings()
            return
        output = self.output_var.get().strip()
        if not output:
            messagebox.showwarning("请选择文件夹", "请先选择导出文件夹。", parent=self.root)
            return
        try:
            Path(output).mkdir(parents=True, exist_ok=True)
            self.settings["output_dir"] = output
            self.settings["stations"] = self.station_options
            save_settings(self.settings)
        except Exception as exc:
            messagebox.showerror("无法使用此文件夹", str(exc), parent=self.root)
            return

        self.cancel_event.clear()
        self.set_busy(True, "正在连接数据库", allow_cancel=True)
        self.progress.configure(maximum=len(tasks), value=0)
        self.log(f"开始处理 {len(tasks)} 个台区，导出位置：{output}")

        db_copy = self.settings["db"].copy()
        zip_password = str(self.settings["zip_password"])

        def worker() -> None:
            summary = export_tasks(
                db_copy,
                zip_password,
                tasks,
                output,
                on_status=lambda text: self.post_ui(self.status_var.set, text),
                on_log=lambda text: self.post_ui(self.log, text),
                on_progress=lambda val: self.post_ui(self.progress.configure, {"value": val}),
                cancel_event=self.cancel_event,
            )
            self.post_ui(self.finish_export, summary)

        threading.Thread(target=worker, daemon=True).start()

    def cancel_export(self) -> None:
        if self.busy and not self.cancel_event.is_set():
            self.cancel_event.set()
            self.cancel_button.configure(state="disabled")
            self.status_var.set("正在取消…")
            self.log("已请求取消导出，等待当前台区处理完成…")

    def finish_export(self, summary: ExportSummary) -> None:
        if summary.cancelled:
            status = f"已取消：成功 {summary.succeeded}，失败 {summary.failed}"
        else:
            status = f"完成：成功 {summary.succeeded}，失败 {summary.failed}"
        self.set_busy(False, status)
        self.log(f"本次任务结束：成功 {summary.succeeded}，失败 {summary.failed}。")

        if summary.cancelled:
            messagebox.showinfo(
                "已取消导出",
                f"已完成导出 {summary.succeeded} 个，失败 {summary.failed} 个。",
                parent=self.root,
            )
        elif summary.failed:
            messagebox.showwarning(
                "导出完成",
                f"成功 {summary.succeeded} 个，失败 {summary.failed} 个。请查看运行记录。",
                parent=self.root,
            )
        else:
            messagebox.showinfo(
                "导出完成",
                f"已成功导出 {summary.succeeded} 个台区。",
                parent=self.root,
            )

    def close(self) -> None:
        if self.busy:
            messagebox.showinfo("任务进行中", "请等当前数据库操作完成后再关闭工具。", parent=self.root)
            return
        self.root.destroy()

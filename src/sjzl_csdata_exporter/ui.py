"""采集数据导出工具 Tkinter 图形界面（Fluent 浅色卡片风格）。"""

from __future__ import annotations

import os
import queue
import sys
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
    query_tg_summaries_batch,
    redact_error,
    test_db_connection,
)

# 配色方案（与 CS 导出图标青蓝主色协调的 Fluent 浅色主题）
PALETTE = {
    "bg": "#F3F5F9",           # 窗口底色
    "surface": "#FFFFFF",      # 卡片/栏位白底
    "surface_alt": "#F8FAFC",  # 表头/次级区域
    "border": "#DCE3EC",       # 细边框
    "border_strong": "#CBD5E1",
    "text": "#0F172A",         # 主文字
    "text_muted": "#64748B",   # 次级提示文字
    "primary": "#0F6CBD",      # 主按钮蓝
    "primary_hover": "#115EA3",
    "primary_active": "#0C4A82",
    "primary_soft": "#E6F2FB", # 浅蓝高亮/选中底色
    "btn_hover": "#EEF2F7",
    "btn_active": "#E2E8F0",
    "disabled_bg": "#E2E8F0",
    "disabled_fg": "#94A3B8",
    "success": "#15803D",
    "success_bg": "#DCFCE7",
    "warn": "#B45309",
    "error": "#DC2626",
    "error_bg": "#FEE2E2",
    "running": "#0F6CBD",
}

STATUS_LABELS: dict[str, str] = {
    "pending": "待导出",
    "running": "导出中…",
    "success": "已导出",
    "failed": "失败",
    "cancelled": "已取消",
}


def center_on_screen(window: tk.Tk, width: int, height: int) -> None:
    window.update_idletasks()
    sw, sh = window.winfo_screenwidth(), window.winfo_screenheight()
    w = min(width, max(760, sw - 80))
    h = min(height, max(580, sh - 100))
    x = max(0, (sw - w) // 2)
    y = max(0, (sh - h) // 2)
    window.geometry(f"{w}x{h}+{x}+{y}")


def center_window(window: tk.Toplevel, parent: tk.Misc) -> None:
    window.transient(parent)
    window.update_idletasks()
    width, height = window.winfo_width(), window.winfo_height()
    x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
    y = parent.winfo_rooty() + (parent.winfo_height() - height) // 2
    x = max(0, min(x, window.winfo_screenwidth() - width))
    y = max(0, min(y, window.winfo_screenheight() - height))
    window.geometry(f"+{x}+{y}")


def _infer_log_level(message: str) -> str:
    if any(token in message for token in ("失败", "错误", "未能完成", "无法保存", "异常")):
        return "error"
    if any(token in message for token in ("未查到", "已存在", "取消", "尚未设置", "未找到")):
        return "warn"
    if any(token in message for token in ("导出成功", "已添加有效台区", "配置已保存", "已刷新")):
        return "success"
    return "info"


def _resolve_icon_path() -> Path | None:
    """定位应用图标（兼容 PyInstaller 打包运行与源码运行）。"""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "app.ico")
    candidates.append(Path(__file__).resolve().parents[2] / "assets" / "app.ico")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _apply_app_icon(root: tk.Tk) -> None:
    icon_path = _resolve_icon_path()
    if not icon_path:
        return
    try:
        root.iconbitmap(default=str(icon_path))
    except tk.TclError:
        try:
            root.iconbitmap(str(icon_path))
        except tk.TclError:
            pass


def _configure_styles(root: tk.Tk) -> None:
    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")

    root.configure(background=PALETTE["bg"])

    # Frame 样式
    style.configure("App.TFrame", background=PALETTE["bg"])
    style.configure("Card.TFrame", background=PALETTE["surface"])
    style.configure("Header.TFrame", background=PALETTE["surface"])
    style.configure("StatusBar.TFrame", background=PALETTE["surface"])
    style.configure("App.TPanedwindow", background=PALETTE["bg"])
    style.configure("Sash", sashthickness=8, gripcount=0)

    # Label 样式
    style.configure(
        "TLabel",
        background=PALETTE["surface"],
        foreground=PALETTE["text"],
        font=("Microsoft YaHei UI", 9),
    )
    style.configure(
        "Muted.TLabel",
        background=PALETTE["surface"],
        foreground=PALETTE["text_muted"],
        font=("Microsoft YaHei UI", 9),
    )
    style.configure(
        "SectionTitle.TLabel",
        background=PALETTE["surface"],
        foreground=PALETTE["text"],
        font=("Microsoft YaHei UI", 10, "bold"),
    )
    style.configure(
        "AppTitle.TLabel",
        background=PALETTE["surface"],
        foreground=PALETTE["text"],
        font=("Microsoft YaHei UI", 12, "bold"),
    )
    style.configure(
        "Badge.TLabel",
        background=PALETTE["primary_soft"],
        foreground=PALETTE["primary"],
        font=("Microsoft YaHei UI", 8, "bold"),
        padding=(7, 2),
    )
    style.configure(
        "StatusText.TLabel",
        background=PALETTE["surface"],
        foreground=PALETTE["text"],
        font=("Microsoft YaHei UI", 9),
    )
    style.configure(
        "Dialog.TFrame",
        background=PALETTE["bg"],
    )
    style.configure(
        "Dialog.TLabel",
        background=PALETTE["bg"],
        foreground=PALETTE["text"],
        font=("Microsoft YaHei UI", 9),
    )
    style.configure(
        "DialogMuted.TLabel",
        background=PALETTE["bg"],
        foreground=PALETTE["text_muted"],
        font=("Microsoft YaHei UI", 9),
    )
    style.configure(
        "Dialog.TCheckbutton",
        background=PALETTE["bg"],
        foreground=PALETTE["text"],
        font=("Microsoft YaHei UI", 9),
    )
    style.map("Dialog.TCheckbutton", background=[("active", PALETTE["bg"])])

    # 主按钮（蓝色强调）
    style.configure(
        "Primary.TButton",
        background=PALETTE["primary"],
        foreground="#FFFFFF",
        bordercolor=PALETTE["primary"],
        lightcolor=PALETTE["primary"],
        darkcolor=PALETTE["primary"],
        borderwidth=1,
        focuscolor=PALETTE["primary_hover"],
        font=("Microsoft YaHei UI", 9, "bold"),
        padding=(16, 6),
        relief="flat",
    )
    style.map(
        "Primary.TButton",
        background=[
            ("disabled", PALETTE["disabled_bg"]),
            ("pressed", PALETTE["primary_active"]),
            ("active", PALETTE["primary_hover"]),
        ],
        foreground=[("disabled", PALETTE["disabled_fg"])],
        bordercolor=[
            ("disabled", PALETTE["disabled_bg"]),
            ("pressed", PALETTE["primary_active"]),
            ("active", PALETTE["primary_hover"]),
        ],
    )

    # 次级按钮（白底细边框）
    style.configure(
        "Secondary.TButton",
        background=PALETTE["surface"],
        foreground=PALETTE["text"],
        bordercolor=PALETTE["border_strong"],
        lightcolor=PALETTE["surface"],
        darkcolor=PALETTE["surface"],
        borderwidth=1,
        focuscolor=PALETTE["border_strong"],
        font=("Microsoft YaHei UI", 9),
        padding=(12, 6),
        relief="flat",
    )
    style.map(
        "Secondary.TButton",
        background=[
            ("disabled", PALETTE["surface_alt"]),
            ("pressed", PALETTE["btn_active"]),
            ("active", PALETTE["btn_hover"]),
        ],
        foreground=[("disabled", PALETTE["disabled_fg"])],
        bordercolor=[
            ("disabled", PALETTE["border"]),
            ("active", "#94A3B8"),
        ],
    )

    # 紧凑工具栏按钮
    style.configure(
        "Tool.TButton",
        background=PALETTE["surface_alt"],
        foreground=PALETTE["text"],
        bordercolor=PALETTE["border"],
        lightcolor=PALETTE["surface_alt"],
        darkcolor=PALETTE["surface_alt"],
        borderwidth=1,
        focuscolor=PALETTE["border"],
        font=("Microsoft YaHei UI", 9),
        padding=(10, 4),
        relief="flat",
    )
    style.map(
        "Tool.TButton",
        background=[
            ("disabled", PALETTE["surface_alt"]),
            ("pressed", PALETTE["btn_active"]),
            ("active", PALETTE["btn_hover"]),
        ],
        foreground=[("disabled", PALETTE["disabled_fg"])],
    )

    # 输入框与下拉框
    style.configure(
        "TEntry",
        fieldbackground="#FFFFFF",
        foreground=PALETTE["text"],
        bordercolor=PALETTE["border_strong"],
        lightcolor=PALETTE["border_strong"],
        darkcolor=PALETTE["border_strong"],
        insertcolor=PALETTE["text"],
        padding=(8, 5),
        font=("Microsoft YaHei UI", 9),
    )
    style.map(
        "TEntry",
        bordercolor=[("focus", PALETTE["primary"]), ("disabled", PALETTE["border"])],
        fieldbackground=[("readonly", PALETTE["surface_alt"]), ("disabled", PALETTE["surface_alt"])],
    )

    style.configure(
        "TCombobox",
        fieldbackground="#FFFFFF",
        background=PALETTE["surface_alt"],
        foreground=PALETTE["text"],
        bordercolor=PALETTE["border_strong"],
        arrowcolor=PALETTE["text_muted"],
        padding=(8, 5),
        font=("Microsoft YaHei UI", 9),
    )
    style.map(
        "TCombobox",
        bordercolor=[("focus", PALETTE["primary"])],
        fieldbackground=[("readonly", "#FFFFFF"), ("disabled", PALETTE["surface_alt"])],
    )

    # 表格 Treeview
    style.configure(
        "Modern.Treeview",
        background="#FFFFFF",
        fieldbackground="#FFFFFF",
        foreground=PALETTE["text"],
        bordercolor=PALETTE["border"],
        borderwidth=0,
        rowheight=30,
        font=("Microsoft YaHei UI", 9),
    )
    style.map(
        "Modern.Treeview",
        background=[("selected", PALETTE["primary_soft"])],
        foreground=[("selected", PALETTE["text"])],
    )
    style.configure(
        "Modern.Treeview.Heading",
        background=PALETTE["surface_alt"],
        foreground="#334155",
        bordercolor=PALETTE["border"],
        relief="flat",
        padding=(8, 7),
        font=("Microsoft YaHei UI", 9, "bold"),
    )
    style.map(
        "Modern.Treeview.Heading",
        background=[("active", PALETTE["btn_hover"])],
    )

    # 进度条
    style.configure(
        "Modern.Horizontal.TProgressbar",
        troughcolor="#E2E8F0",
        background=PALETTE["primary"],
        bordercolor="#E2E8F0",
        lightcolor=PALETTE["primary"],
        darkcolor=PALETTE["primary"],
        thickness=10,
    )

    # 滚动条
    style.configure(
        "Vertical.TScrollbar",
        background="#CBD5E1",
        troughcolor=PALETTE["surface_alt"],
        bordercolor=PALETTE["surface_alt"],
        arrowcolor=PALETTE["text_muted"],
        relief="flat",
    )
    style.map("Vertical.TScrollbar", background=[("active", "#94A3B8")])

    # 分隔线
    style.configure("TSeparator", background=PALETTE["border"])


def _make_card(parent: tk.Misc, *, padding: tuple[int, int] | int = (12, 10)) -> tuple[tk.Frame, ttk.Frame]:
    """创建带 1px 柔和边框的白色卡片容器。"""
    border_frame = tk.Frame(
        parent,
        background=PALETTE["surface"],
        highlightbackground=PALETTE["border"],
        highlightthickness=1,
        bd=0,
    )
    inner = ttk.Frame(border_frame, style="Card.TFrame", padding=padding)
    inner.pack(fill="both", expand=True)
    return border_frame, inner


class ExportApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.minsize(840, 620)
        _apply_app_icon(self.root)
        _configure_styles(self.root)

        self.settings: dict[str, Any] = load_settings()
        self.busy = False
        self.cancel_event = threading.Event()
        self.ui_queue: queue.Queue[tuple[Any, tuple[Any, ...]]] = queue.Queue()
        self.sort_state: tuple[str | None, bool] = (None, False)
        self.row_status: dict[str, str] = {}
        self._active_export_total = 0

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
        self.progress_text_var = tk.StringVar(value="0 / 0")

        self._build_ui()
        center_on_screen(self.root, 1020, 760)

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(50, self.process_ui_queue)

        initial_tasks = normalize_tasks(self.settings.get("tasks"), self.station_name_by_code)
        for task in initial_tasks:
            self._insert_task_row(
                task["org"],
                task["org_name"],
                task["tg"],
                task["tg_name"],
                task["user_count"],
                "pending",
            )
        self._reapply_row_tags()
        self.update_count()
        self.update_db_indicator()
        self._sync_action_states()
        self.log(f"已载入 {len(initial_tasks)} 个台区任务。")
        if not self.settings.get("db", {}).get("host"):
            self.status_var.set("首次使用：请先点击右上角“系统配置”完成数据库连接设置")
            self.root.after(400, self.open_settings)

    def _build_ui(self) -> None:
        # ==============================================================
        # 1. 顶部固定应用标题栏（白色栏 + 底部细分割线）
        # ==============================================================
        header_wrap = tk.Frame(self.root, background=PALETTE["surface"])
        header_wrap.pack(side="top", fill="x")
        header = ttk.Frame(header_wrap, style="Header.TFrame", padding=(16, 10))
        header.pack(fill="x")

        ttk.Label(header, text=APP_NAME, style="AppTitle.TLabel").pack(side="left")
        ttk.Label(header, text="CS 专用 · AES-256 加密导出", style="Badge.TLabel").pack(
            side="left", padx=(10, 0)
        )

        self.settings_button = ttk.Button(
            header, text="系统配置…", style="Secondary.TButton", command=self.open_settings
        )
        self.settings_button.pack(side="right")

        self.db_status_label = tk.Label(
            header,
            text="",
            font=("Microsoft YaHei UI", 9),
            padx=10,
            pady=4,
            cursor="hand2",
        )
        self.db_status_label.pack(side="right", padx=(0, 10))
        self.db_status_label.bind("<Button-1>", lambda _e: self.open_settings())

        tk.Frame(header_wrap, height=1, background=PALETTE["border"]).pack(fill="x")

        # ==============================================================
        # 2. 底部固定状态栏（最先 side="bottom" pack，绝不被挤压消失）
        # ==============================================================
        status_wrap = tk.Frame(self.root, background=PALETTE["surface"])
        status_wrap.pack(side="bottom", fill="x")
        tk.Frame(status_wrap, height=1, background=PALETTE["border"]).pack(fill="x")
        status_bar = ttk.Frame(status_wrap, style="StatusBar.TFrame", padding=(16, 6))
        status_bar.pack(fill="x")

        ttk.Label(
            status_bar, textvariable=self.status_var, style="StatusText.TLabel", anchor="w"
        ).pack(side="left", fill="x", expand=True)
        ttk.Label(
            status_bar,
            text="快捷键：Ctrl+A 全选 · Ctrl+C 复制编号 · F5 刷新 · Del 删除",
            style="Muted.TLabel",
            anchor="e",
        ).pack(side="right", padx=(12, 0))

        # ==============================================================
        # 3. 中部主内容区（添加台区 + 可拖动分栏：上方[任务表格 + 导出操作区]，下方[运行记录]）
        # ==============================================================
        body = ttk.Frame(self.root, style="App.TFrame", padding=(14, 10, 14, 10))
        body.pack(side="top", fill="both", expand=True)

        # 添加台区卡片
        add_border, add_card = _make_card(body, padding=(14, 10))
        add_border.pack(side="top", fill="x", pady=(0, 10))

        add_title_row = ttk.Frame(add_card, style="Card.TFrame")
        add_title_row.pack(fill="x", pady=(0, 8))
        ttk.Label(add_title_row, text="添加台区", style="SectionTitle.TLabel").pack(side="left")
        ttk.Label(
            add_title_row,
            text="回车添加；支持逗号/空格分隔，或直接粘贴 Excel 多行编号",
            style="Muted.TLabel",
        ).pack(side="left", padx=(10, 0))

        add_row = ttk.Frame(add_card, style="Card.TFrame")
        add_row.pack(fill="x")
        ttk.Label(add_row, text="供电单位").pack(side="left")
        self.station_combo = ttk.Combobox(
            add_row,
            textvariable=self.station_var,
            values=[name for _code, name in self.station_options],
            state="readonly",
            width=19,
        )
        self.station_combo.pack(side="left", padx=(6, 6))
        self.station_combo.bind("<<ComboboxSelected>>", self.on_station_selected)

        self.station_manage_button = ttk.Button(
            add_row,
            text="管理…",
            style="Tool.TButton",
            command=self.manage_stations,
        )
        self.station_manage_button.pack(side="left", padx=(0, 16))

        ttk.Label(add_row, text="台区编号").pack(side="left")
        self.tg_entry = ttk.Entry(add_row, textvariable=self.tg_var)
        self.tg_entry.pack(side="left", fill="x", expand=True, padx=(6, 8))
        self.tg_entry.bind("<Return>", lambda _e: self.add_task())
        self.tg_entry.bind("<<Paste>>", self._on_tg_entry_paste)

        self.add_button = ttk.Button(
            add_row, text="添加", style="Primary.TButton", command=self.add_task
        )
        self.add_button.pack(side="left")

        self.batch_button = ttk.Button(
            add_row,
            text="批量导入…",
            style="Secondary.TButton",
            command=self.open_batch_import,
        )
        self.batch_button.pack(side="left", padx=(8, 0))

        # 中部可拖动分栏（上方：任务表格 + 固定底部的导出操作卡片；下方：运行记录卡片）
        paned = ttk.PanedWindow(body, orient="vertical", style="App.TPanedwindow")
        paned.pack(side="top", fill="both", expand=True)

        top_pane = ttk.Frame(paned, style="App.TFrame")
        paned.add(top_pane, weight=3)

        # 先 side="bottom" pack 导出操作卡片，确保无论表格多高都永不被挤压裁切
        dock_border, dock = _make_card(top_pane, padding=(14, 10))
        dock_border.pack(side="bottom", fill="x", pady=(10, 0))

        output_bar = ttk.Frame(dock, style="Card.TFrame")
        output_bar.pack(fill="x", pady=(0, 8))
        ttk.Label(output_bar, text="导出目录").pack(side="left")
        self.output_entry = ttk.Entry(
            output_bar, textvariable=self.output_var, state="readonly"
        )
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(8, 8))
        self.change_folder_button = ttk.Button(
            output_bar, text="更改…", style="Tool.TButton", command=self.choose_output_folder
        )
        self.change_folder_button.pack(side="left")
        self.open_folder_button = ttk.Button(
            output_bar, text="打开文件夹", style="Tool.TButton", command=self.open_output_folder
        )
        self.open_folder_button.pack(side="left", padx=(6, 0))

        actions = ttk.Frame(dock, style="Card.TFrame")
        actions.pack(fill="x")
        self.start_button = ttk.Button(
            actions, text="开始导出", style="Primary.TButton", command=self.start_export
        )
        self.start_button.pack(side="left")
        self.export_selected_button = ttk.Button(
            actions,
            text="仅导出所选",
            style="Secondary.TButton",
            command=self.start_export_selected,
            state="disabled",
        )
        self.export_selected_button.pack(side="left", padx=(8, 0))
        self.retry_failed_button = ttk.Button(
            actions,
            text="重试失败项",
            style="Secondary.TButton",
            command=self.retry_failed_tasks,
            state="disabled",
        )
        self.retry_failed_button.pack(side="left", padx=(8, 0))
        self.cancel_button = ttk.Button(
            actions,
            text="取消导出",
            style="Secondary.TButton",
            command=self.cancel_export,
            state="disabled",
        )
        self.cancel_button.pack(side="left", padx=(8, 0))

        self.progress = ttk.Progressbar(
            actions, mode="determinate", style="Modern.Horizontal.TProgressbar"
        )
        self.progress.pack(side="left", fill="x", expand=True, padx=(16, 10))
        ttk.Label(
            actions, textvariable=self.progress_text_var, style="Muted.TLabel", width=8, anchor="e"
        ).pack(side="right")

        # --- 任务表格卡片（占满 top_pane 剩余空间） ---
        task_border, task_card = _make_card(top_pane, padding=(12, 10))
        task_border.pack(side="top", fill="both", expand=True)

        task_header = ttk.Frame(task_card, style="Card.TFrame")
        task_header.pack(fill="x", pady=(0, 8))
        ttk.Label(task_header, text="导出任务", style="SectionTitle.TLabel").pack(side="left")
        self.count_label = ttk.Label(task_header, text="共 0 个台区", style="Muted.TLabel")
        self.count_label.pack(side="left", padx=(10, 0))

        self.clear_tasks_button = ttk.Button(
            task_header, text="清空列表", style="Tool.TButton", command=self.clear_all_tasks
        )
        self.clear_tasks_button.pack(side="right")
        self.delete_button = ttk.Button(
            task_header, text="删除所选", style="Tool.TButton", command=self.delete_task
        )
        self.delete_button.pack(side="right", padx=(0, 6))
        self.refresh_button = ttk.Button(
            task_header, text="刷新信息", style="Tool.TButton", command=self.refresh_tasks
        )
        self.refresh_button.pack(side="right", padx=(0, 6))

        table_wrap = tk.Frame(
            task_card,
            background="#FFFFFF",
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            bd=0,
        )
        table_wrap.pack(fill="both", expand=True)

        columns = ("org", "org_name", "tg", "tg_name", "user_count", "status")
        self.column_headings: dict[str, tuple[str, int, str]] = {
            "org": ("供电单位编号", 116, "center"),
            "org_name": ("供电单位名称", 150, "w"),
            "tg": ("台区编号", 122, "center"),
            "tg_name": ("台区名称", 230, "w"),
            "user_count": ("用户数", 80, "center"),
            "status": ("状态", 86, "center"),
        }
        self.tasks = ttk.Treeview(
            table_wrap,
            columns=columns,
            show="headings",
            selectmode="extended",
            style="Modern.Treeview",
            height=5,
        )
        for column, (label, width, anchor) in self.column_headings.items():
            self.tasks.heading(
                column,
                text=label,
                anchor=anchor,
                command=lambda col=column: self.sort_by_column(col),
            )
            self.tasks.column(
                column,
                width=width,
                minwidth=68,
                anchor=anchor,
                stretch=column in ("org_name", "tg_name"),
            )

        self.tasks.tag_configure("even", background="#FFFFFF")
        self.tasks.tag_configure("odd", background="#F8FAFC")
        self.tasks.tag_configure("status_pending", foreground=PALETTE["text"])
        self.tasks.tag_configure("status_running", foreground=PALETTE["running"])
        self.tasks.tag_configure("status_success", foreground=PALETTE["success"])
        self.tasks.tag_configure("status_failed", foreground=PALETTE["error"])
        self.tasks.tag_configure("status_cancelled", foreground=PALETTE["text_muted"])

        self.tasks.bind("<Delete>", lambda _e: self.delete_task())
        self.tasks.bind("<Control-a>", self._select_all_tasks)
        self.tasks.bind("<Control-A>", self._select_all_tasks)
        self.tasks.bind("<Control-c>", self._copy_selected_tg_codes)
        self.tasks.bind("<Control-C>", self._copy_selected_tg_codes)
        self.tasks.bind("<F5>", lambda _e: self.refresh_tasks())
        self.tasks.bind("<<TreeviewSelect>>", self._on_selection_changed)
        self.tasks.bind("<Button-3>", self._show_context_menu)

        scrollbar = ttk.Scrollbar(table_wrap, orient="vertical", command=self.tasks.yview)
        self.tasks.configure(yscrollcommand=scrollbar.set)
        self.tasks.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # 右键菜单
        self.context_menu = tk.Menu(self.root, tearoff=0)
        self.context_menu.add_command(label="仅导出所选台区", command=self.start_export_selected)
        self.context_menu.add_command(label="刷新所选台区信息", command=self.refresh_tasks)
        self.context_menu.add_separator()
        self.context_menu.add_command(
            label="复制台区编号 (Ctrl+C)",
            command=lambda: self._copy_selected_column(2, "台区编号"),
        )
        self.context_menu.add_command(
            label="复制台区名称",
            command=lambda: self._copy_selected_column(3, "台区名称"),
        )
        self.context_menu.add_separator()
        self.context_menu.add_command(label="删除所选 (Del)", command=self.delete_task)
        self.context_menu.add_command(label="全选 (Ctrl+A)", command=self._select_all_tasks)

        # --- 运行记录卡片（紧凑单行标题栏，不再浪费空间） ---
        log_border, log_card = _make_card(paned, padding=(12, 8))
        paned.add(log_border, weight=1)

        log_header = ttk.Frame(log_card, style="Card.TFrame")
        log_header.pack(fill="x", pady=(0, 6))
        ttk.Label(log_header, text="运行记录", style="SectionTitle.TLabel").pack(side="left")
        ttk.Button(
            log_header, text="清空", style="Tool.TButton", command=self.clear_log
        ).pack(side="right")
        ttk.Button(
            log_header, text="复制日志", style="Tool.TButton", command=self.copy_log
        ).pack(side="right", padx=(0, 6))

        log_wrap = tk.Frame(
            log_card,
            background=PALETTE["surface_alt"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            bd=0,
        )
        log_wrap.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            log_wrap,
            height=3,
            wrap="word",
            state="disabled",
            font=("Consolas", 9),
            background=PALETTE["surface_alt"],
            foreground=PALETTE["text"],
            relief="flat",
            borderwidth=0,
            padx=8,
            pady=6,
        )
        self.log_text.tag_configure("timestamp", foreground=PALETTE["text_muted"])
        self.log_text.tag_configure("info", foreground=PALETTE["text"])
        self.log_text.tag_configure("success", foreground=PALETTE["success"])
        self.log_text.tag_configure("warn", foreground=PALETTE["warn"])
        self.log_text.tag_configure("error", foreground=PALETTE["error"])

        log_scroll = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

    # ------------------------------------------------------------------
    # 日志与线程安全 UI 调度
    # ------------------------------------------------------------------
    def log(self, message: str, level: str | None = None) -> None:
        resolved_level = level or _infer_log_level(message)
        stamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] ", "timestamp")
        self.log_text.insert("end", f"{message}\n", resolved_level)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def copy_log(self) -> None:
        content = self.log_text.get("1.0", "end-1c").strip()
        if not content:
            self.status_var.set("当前没有可复制的运行记录")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.status_var.set("已复制运行记录到剪贴板")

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

    # ------------------------------------------------------------------
    # 任务表格辅助方法
    # ------------------------------------------------------------------
    def _insert_task_row(
        self,
        org: str,
        org_name: str,
        tg: str,
        tg_name: str,
        user_count: Any,
        status_code: str = "pending",
    ) -> str:
        item = self.tasks.insert(
            "",
            "end",
            values=(org, org_name, tg, tg_name, str(user_count), STATUS_LABELS[status_code]),
        )
        self.row_status[item] = status_code
        return item

    def _set_row_status(
        self,
        item: str,
        status_code: str,
        *,
        tg_name: str | None = None,
        user_count: int | None = None,
    ) -> None:
        if not self.tasks.exists(item):
            return
        values = list(self.tasks.item(item, "values"))
        if tg_name is not None:
            values[3] = tg_name
        if user_count is not None:
            values[4] = str(user_count)
        values[5] = STATUS_LABELS.get(status_code, status_code)
        self.tasks.item(item, values=tuple(values))
        self.row_status[item] = status_code
        index = self.tasks.index(item)
        stripe = "even" if index % 2 == 0 else "odd"
        self.tasks.item(item, tags=(stripe, f"status_{status_code}"))

    def _reapply_row_tags(self) -> None:
        for index, item in enumerate(self.tasks.get_children()):
            stripe = "even" if index % 2 == 0 else "odd"
            status_code = self.row_status.get(item, "pending")
            self.tasks.item(item, tags=(stripe, f"status_{status_code}"))

    def _find_item_by_key(self, org: str, tg: str) -> str | None:
        for item in self.tasks.get_children():
            values = self.tasks.item(item, "values")
            if str(values[0]) == org and str(values[2]) == tg:
                return item
        return None

    def _items_to_tasks(self, items: tuple[str, ...] | list[str]) -> list[dict[str, str]]:
        return [
            {
                "org": str(values[0]),
                "org_name": str(values[1]),
                "tg": str(values[2]),
                "tg_name": str(values[3]),
                "user_count": str(values[4]),
            }
            for values in (self.tasks.item(item, "values") for item in items)
        ]

    def tasks_list(self) -> list[dict[str, str]]:
        return self._items_to_tasks(self.tasks.get_children())

    def update_count(self) -> None:
        children = self.tasks.get_children()
        count = len(children)
        total_users = 0
        known_users = 0
        for item in children:
            raw_count = str(self.tasks.item(item, "values")[4]).strip()
            if raw_count.isdigit():
                total_users += int(raw_count)
                known_users += 1
        selected_count = len(self.tasks.selection())

        parts = [f"共 {count} 个台区"]
        if known_users:
            parts.append(f"约 {total_users:,} 户")
        text = " · ".join(parts)
        if selected_count:
            text += f"（已选 {selected_count} 个）"
        self.count_label.configure(text=text)

    def update_db_indicator(self) -> None:
        db = self.settings.get("db", {})
        host = str(db.get("host", "")).strip()
        port = str(db.get("port", "")).strip()
        if host:
            addr = f"{host}:{port}" if port else host
            self.db_status_label.configure(
                text=f"● 数据库：{addr}",
                foreground=PALETTE["success"],
                background=PALETTE["success_bg"],
            )
        else:
            self.db_status_label.configure(
                text="● 未配置数据库（点击配置）",
                foreground=PALETTE["error"],
                background=PALETTE["error_bg"],
            )

    def _sync_action_states(self) -> None:
        if self.busy:
            return
        has_tasks = bool(self.tasks.get_children())
        has_selection = bool(self.tasks.selection())
        has_failed = any(
            self.row_status.get(item) == "failed" for item in self.tasks.get_children()
        )
        self.start_button.configure(state="normal" if has_tasks else "disabled")
        self.export_selected_button.configure(state="normal" if has_selection else "disabled")
        self.retry_failed_button.configure(state="normal" if has_failed else "disabled")
        self.delete_button.configure(state="normal" if has_selection else "disabled")
        self.clear_tasks_button.configure(state="normal" if has_tasks else "disabled")
        self.refresh_button.configure(state="normal" if has_tasks else "disabled")

    def _on_selection_changed(self, _event: Any = None) -> None:
        self.update_count()
        self._sync_action_states()

    def _select_all_tasks(self, _event: Any = None) -> str:
        children = self.tasks.get_children()
        if children:
            self.tasks.selection_set(children)
            self.update_count()
            self._sync_action_states()
        return "break"

    def _copy_selected_column(self, col_index: int, label: str) -> None:
        selected = self.tasks.selection()
        if not selected:
            self.status_var.set("请先选择要复制的台区")
            return
        lines = [str(self.tasks.item(item, "values")[col_index]) for item in selected]
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(lines))
        self.status_var.set(f"已复制 {len(lines)} 条{label}到剪贴板")

    def _copy_selected_tg_codes(self, _event: Any = None) -> str:
        self._copy_selected_column(2, "台区编号")
        return "break"

    def _show_context_menu(self, event: Any) -> None:
        if self.busy:
            return
        row_id = self.tasks.identify_row(event.y)
        if row_id:
            if row_id not in self.tasks.selection():
                self.tasks.selection_set(row_id)
                self.tasks.focus(row_id)
        has_selection = bool(self.tasks.selection())
        state = "normal" if has_selection else "disabled"
        for idx in (0, 1, 3, 4, 6):
            self.context_menu.entryconfigure(idx, state=state)
        self.context_menu.entryconfigure(
            7, state="normal" if self.tasks.get_children() else "disabled"
        )
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()

    def sort_by_column(self, column: str) -> None:
        if self.busy:
            return
        prev_col, prev_desc = self.sort_state
        descending = not prev_desc if prev_col == column else False
        self.sort_state = (column, descending)

        items = list(self.tasks.get_children())

        def sort_key(item: str) -> tuple[int, Any]:
            val = str(self.tasks.set(item, column)).strip()
            if column == "user_count":
                if val.isdigit():
                    return (0, int(val))
                return (1, val)
            return (0, val.lower())

        items.sort(key=sort_key, reverse=descending)
        for index, item in enumerate(items):
            self.tasks.move(item, "", index)
        self._reapply_row_tags()

        for col, (label, _width, anchor) in self.column_headings.items():
            suffix = (" ▼" if descending else " ▲") if col == column else ""
            self.tasks.heading(col, text=label + suffix, anchor=anchor)

    def persist_tasks(self) -> None:
        self.settings["tasks"] = self.tasks_list()
        self.settings["stations"] = self.station_options
        self.settings["selected_station_code"] = self.selected_station_code
        try:
            save_settings(self.settings)
        except Exception as exc:
            self.log(f"任务列表无法保存：{exc}", level="error")

    def on_station_selected(self, _event: Any = None) -> None:
        selected_name = self.station_var.get()
        self.selected_station_code = next(
            (code for code, name in self.station_options if name == selected_name), ""
        )
        self.settings["selected_station_code"] = self.selected_station_code
        try:
            save_settings(self.settings)
        except Exception as exc:
            self.log(f"供电单位选择无法保存：{exc}", level="error")

    def set_busy(self, busy: bool, status: str, *, allow_cancel: bool = False) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.start_button.configure(state=state)
        self.export_selected_button.configure(state=state)
        self.retry_failed_button.configure(state=state)
        self.settings_button.configure(state=state)
        self.add_button.configure(state=state)
        self.batch_button.configure(state=state)
        self.delete_button.configure(state=state)
        self.clear_tasks_button.configure(state=state)
        self.refresh_button.configure(state=state)
        self.change_folder_button.configure(state=state)
        self.station_manage_button.configure(state=state)
        self.station_combo.configure(state="disabled" if busy else "readonly")
        self.tg_entry.configure(state=state)
        self.cancel_button.configure(state="normal" if (busy and allow_cancel) else "disabled")
        self.status_var.set(status)
        if not busy:
            self._sync_action_states()

    # ------------------------------------------------------------------
    # 添加台区（单行支持多行粘贴 + 批量导入弹窗）
    # ------------------------------------------------------------------
    def _on_tg_entry_paste(self, _event: Any = None) -> str | None:
        try:
            clip = self.root.clipboard_get()
        except tk.TclError:
            return None
        if "\n" not in clip and "\r" not in clip:
            return None
        codes = parse_tg_inputs(clip)
        if not codes:
            return "break"
        joined = ", ".join(codes)
        if self.tg_entry.selection_present():
            self.tg_entry.delete("sel.first", "sel.last")
        self.tg_entry.insert("insert", joined)
        self.status_var.set(f"已粘贴 {len(codes)} 个台区编号，按回车或点击“添加”进行验证")
        return "break"

    def add_task(self) -> None:
        org_name = self.station_var.get().strip()
        raw_text = self.tg_var.get()
        self._add_tg_codes(org_name, raw_text, clear_entry=True)

    def _add_tg_codes(
        self,
        org_name: str,
        raw_text: str,
        *,
        clear_entry: bool = False,
    ) -> None:
        if self.busy:
            return
        if not self.settings.get("db", {}).get("host"):
            self.status_var.set("请先在“系统配置”中填写数据库连接信息")
            self.log("未查询台区：尚未设置数据库连接。", level="warn")
            return
        org = next((code for code, name in self.station_options if name == org_name), None)
        if not org:
            self.status_var.set("请先选择供电单位")
            self.station_combo.focus_set()
            return

        tg_codes = parse_tg_inputs(raw_text)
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
                self.log(f"台区 {tg} 已存在，未重复添加。", level="warn")
            else:
                to_query.append(tg)

        if not to_query:
            self.status_var.set("输入的台区均已在导出任务列表中")
            return

        self.set_busy(True, f"正在验证台区（共 {len(to_query)} 个）…")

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
                self.log(f"台区查询失败，未添加：{error}", level="error")
                return

            added = 0
            not_found: list[str] = []
            last_added: tuple[str, int] | None = None
            last_item: str | None = None
            for tg_code in queried:
                rec = records.get(tg_code)
                if not rec:
                    not_found.append(tg_code)
                    self.log(f"数据库中未查到台区 {tg_code}（{name}），未添加。", level="warn")
                    continue
                tg_name, user_count = rec
                last_item = self._insert_task_row(
                    code, name, tg_code, tg_name, user_count, "pending"
                )
                added += 1
                last_added = (tg_name, user_count)
                self.log(
                    f"已添加有效台区：{tg_name}（{tg_code}），用户数 {user_count}。",
                    level="success",
                )

            if added:
                self._reapply_row_tags()
                if last_item:
                    self.tasks.see(last_item)
                self.update_count()
                self.persist_tasks()
                if clear_entry:
                    self.tg_var.set("")
                    self.tg_entry.focus_set()

            if len(queried) == 1 and added == 1 and last_added:
                self.status_var.set(f"已添加：{last_added[0]}，用户数 {last_added[1]}")
            elif len(queried) == 1 and not_found:
                self.status_var.set(f"未查到台区 {not_found[0]}，未添加")
            else:
                parts = [f"新增 {added} 个"]
                if not_found:
                    parts.append(f"未查到 {len(not_found)} 个")
                if dup_count:
                    parts.append(f"跳过重复 {dup_count} 个")
                self.status_var.set("批量添加完成：" + "，".join(parts))

        threading.Thread(target=worker, daemon=True).start()

    def open_batch_import(self) -> None:
        if self.busy:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("批量导入台区编号")
        dialog.configure(background=PALETTE["bg"])
        dialog.transient(self.root)
        dialog.geometry("520x440")
        dialog.minsize(460, 380)

        frame = ttk.Frame(dialog, style="Dialog.TFrame", padding=16)
        frame.pack(fill="both", expand=True)

        top = ttk.Frame(frame, style="Dialog.TFrame")
        top.pack(fill="x", pady=(0, 8))
        ttk.Label(top, text="所属供电单位", style="Dialog.TLabel").pack(side="left")
        station_var = tk.StringVar(value=self.station_var.get())
        combo = ttk.Combobox(
            top,
            textvariable=station_var,
            values=[name for _code, name in self.station_options],
            state="readonly",
            width=24,
        )
        combo.pack(side="left", padx=(8, 0))

        ttk.Label(
            frame,
            text="可直接从 Excel 粘贴一列台区编号（支持换行、逗号、分号、空格分隔）：",
            style="DialogMuted.TLabel",
        ).pack(anchor="w", pady=(0, 6))

        text_wrap = tk.Frame(
            frame,
            background="#FFFFFF",
            highlightbackground=PALETTE["border_strong"],
            highlightthickness=1,
            bd=0,
        )
        text_wrap.pack(fill="both", expand=True)
        text_box = tk.Text(
            text_wrap,
            wrap="word",
            font=("Consolas", 10),
            background="#FFFFFF",
            foreground=PALETTE["text"],
            relief="flat",
            borderwidth=0,
            padx=8,
            pady=6,
        )
        scroll = ttk.Scrollbar(text_wrap, orient="vertical", command=text_box.yview)
        text_box.configure(yscrollcommand=scroll.set)
        text_box.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        count_var = tk.StringVar(value="已识别 0 个不重复编号")

        def update_parsed_count(_event: Any = None) -> None:
            codes = parse_tg_inputs(text_box.get("1.0", "end"))
            count_var.set(f"已识别 {len(codes)} 个不重复编号")

        text_box.bind("<KeyRelease>", update_parsed_count)
        text_box.bind("<<Paste>>", lambda _e: dialog.after(10, update_parsed_count))

        def load_from_file() -> None:
            file_path = filedialog.askopenfilename(
                parent=dialog,
                title="选择包含台区编号的文本或 CSV 文件",
                filetypes=[("文本 / CSV 文件", "*.txt *.csv"), ("所有文件", "*.*")],
            )
            if not file_path:
                return
            content = None
            for encoding in ("utf-8-sig", "gbk", "utf-8"):
                try:
                    content = Path(file_path).read_text(encoding=encoding)
                    break
                except UnicodeDecodeError:
                    continue
            if content is None:
                messagebox.showerror("读取失败", "无法识别该文件的字符编码。", parent=dialog)
                return
            if text_box.get("1.0", "end-1c").strip():
                text_box.insert("end", "\n")
            text_box.insert("end", content)
            update_parsed_count()

        def submit() -> None:
            raw = text_box.get("1.0", "end")
            if not parse_tg_inputs(raw):
                messagebox.showwarning("没有有效编号", "请粘贴或导入至少一个台区编号。", parent=dialog)
                return
            chosen_station = station_var.get().strip()
            dialog.destroy()
            if chosen_station and chosen_station != self.station_var.get():
                self.station_var.set(chosen_station)
                self.on_station_selected()
            self._add_tg_codes(chosen_station, raw, clear_entry=False)

        footer = ttk.Frame(frame, style="Dialog.TFrame")
        footer.pack(fill="x", pady=(10, 0))
        ttk.Label(footer, textvariable=count_var, style="DialogMuted.TLabel").pack(side="left")

        btns = ttk.Frame(frame, style="Dialog.TFrame")
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="从文件导入…", style="Secondary.TButton", command=load_from_file).pack(
            side="left"
        )
        ttk.Button(
            btns,
            text="清空",
            style="Secondary.TButton",
            command=lambda: (text_box.delete("1.0", "end"), update_parsed_count()),
        ).pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="验证并添加", style="Primary.TButton", command=submit).pack(
            side="right"
        )
        ttk.Button(btns, text="取消", style="Secondary.TButton", command=dialog.destroy).pack(
            side="right", padx=(0, 8)
        )

        dialog.bind("<Escape>", lambda _e: dialog.destroy())
        center_window(dialog, self.root)
        dialog.grab_set()
        text_box.focus_set()

    # ------------------------------------------------------------------
    # 刷新台区信息
    # ------------------------------------------------------------------
    def refresh_tasks(self) -> None:
        if self.busy:
            return
        if not self.settings.get("db", {}).get("host"):
            self.status_var.set("请先在“系统配置”中填写数据库连接信息")
            self.log("未刷新台区信息：尚未设置数据库连接。", level="warn")
            return
        target_items = list(self.tasks.selection()) or list(self.tasks.get_children())
        if not target_items:
            return

        pairs: list[tuple[str, str]] = []
        item_by_pair: dict[tuple[str, str], str] = {}
        for item in target_items:
            values = self.tasks.item(item, "values")
            pair = (str(values[0]), str(values[2]))
            pairs.append(pair)
            item_by_pair[pair] = item

        scope_text = "所选" if self.tasks.selection() else "全部"
        self.set_busy(True, f"正在刷新{scope_text}台区信息（{len(pairs)} 个）…")
        db_copy = self.settings["db"].copy()

        def worker() -> None:
            error = None
            records: dict[tuple[str, str], tuple[str, int] | None] = {}
            try:
                records = query_tg_summaries_batch(db_copy, pairs)
            except Exception as exc:
                error = redact_error(
                    exc,
                    [
                        str(db_copy.get("password", "")),
                        str(self.settings.get("zip_password", "")),
                    ],
                )
            self.post_ui(finish_refresh, pairs, records, error)

        def finish_refresh(
            queried_pairs: list[tuple[str, str]],
            records: dict[tuple[str, str], tuple[str, int] | None],
            error: str | None,
        ) -> None:
            self.set_busy(False, "就绪")
            if error:
                self.status_var.set("刷新失败；详情见运行记录")
                self.log(f"刷新台区信息失败：{error}", level="error")
                return

            updated = 0
            missing = 0
            for pair in queried_pairs:
                item = item_by_pair.get(pair)
                if not item or not self.tasks.exists(item):
                    continue
                rec = records.get(pair)
                if rec:
                    tg_name, user_count = rec
                    current_status = self.row_status.get(item, "pending")
                    self._set_row_status(
                        item, current_status, tg_name=tg_name, user_count=user_count
                    )
                    updated += 1
                else:
                    missing += 1
                    self.log(f"刷新时未查到台区 {pair[1]}（单位 {pair[0]}）。", level="warn")

            self.update_count()
            self.persist_tasks()
            msg = f"已刷新 {updated} 个台区信息"
            if missing:
                msg += f"，未查到 {missing} 个"
            self.status_var.set(msg)
            self.log(msg + "。", level="success" if updated else "warn")

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # 供电单位管理
    # ------------------------------------------------------------------
    def manage_stations(self) -> None:
        if self.busy:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("供电单位管理")
        dialog.configure(background=PALETTE["bg"])
        dialog.transient(self.root)
        dialog.geometry("600x520")
        dialog.minsize(560, 480)

        frame = ttk.Frame(dialog, style="Dialog.TFrame", padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text="提示：双击列表中的供电单位可直接编辑名称或编号。",
            style="DialogMuted.TLabel",
        ).pack(anchor="w", pady=(0, 8))

        table_wrap = tk.Frame(
            frame,
            background="#FFFFFF",
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            bd=0,
        )
        table_wrap.pack(fill="both", expand=True)

        tree = ttk.Treeview(
            table_wrap,
            columns=("code", "name"),
            show="headings",
            height=9,
            style="Modern.Treeview",
        )
        tree.heading("code", text="供电单位编号", anchor="center")
        tree.heading("name", text="供电单位名称", anchor="w")
        tree.column("code", width=155, anchor="center")
        tree.column("name", width=310, anchor="w")
        tree_scroll = ttk.Scrollbar(table_wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=tree_scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")

        editing_original_code: list[str | None] = [None]

        def reload_rows() -> None:
            tree.delete(*tree.get_children())
            for code, name in self.station_options:
                tree.insert("", "end", values=(code, name))

        reload_rows()

        form_border, form = _make_card(frame, padding=(12, 10))
        form_border.pack(fill="x", pady=(12, 0))

        form_title = ttk.Label(form, text="添加供电单位", style="SectionTitle.TLabel")
        form_title.grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))

        code_var, name_var = tk.StringVar(), tk.StringVar()
        ttk.Label(form, text="编号").grid(row=1, column=0, sticky="w")
        code_entry = ttk.Entry(form, textvariable=code_var, width=18)
        code_entry.grid(row=1, column=1, padx=(6, 14))
        ttk.Label(form, text="名称").grid(row=1, column=2, sticky="w")
        name_entry = ttk.Entry(form, textvariable=name_var, width=24)
        name_entry.grid(row=1, column=3, padx=(6, 0), sticky="ew")
        form.columnconfigure(3, weight=1)

        def reset_form() -> None:
            editing_original_code[0] = None
            form_title.configure(text="添加供电单位")
            submit_btn.configure(text="添加单位")
            cancel_edit_btn.pack_forget()
            code_var.set("")
            name_var.set("")

        def start_edit(_event: Any = None) -> None:
            selected = tree.selection()
            if not selected:
                messagebox.showinfo("编辑供电单位", "请先选择要编辑的供电单位。", parent=dialog)
                return
            code, name = tree.item(selected[0], "values")
            editing_original_code[0] = str(code)
            code_var.set(str(code))
            name_var.set(str(name))
            form_title.configure(text=f"编辑供电单位（原编号：{code}）")
            submit_btn.configure(text="保存修改")
            cancel_edit_btn.pack(side="left", padx=(6, 0))
            name_entry.focus_set()
            name_entry.select_range(0, "end")

        def sync_station_changes(
            old_code: str | None = None, new_code: str = "", new_name: str = ""
        ) -> None:
            self.station_name_by_code = {code: name for code, name in self.station_options}
            self.station_combo.configure(
                values=[station_name for _code, station_name in self.station_options]
            )
            if old_code is not None:
                if self.selected_station_code == old_code:
                    self.selected_station_code = new_code
                for item in self.tasks.get_children():
                    values = list(self.tasks.item(item, "values"))
                    if str(values[0]) == old_code:
                        values[0] = new_code
                        values[1] = new_name
                        self.tasks.item(item, values=tuple(values))
            if self.selected_station_code not in self.station_name_by_code:
                self.selected_station_code = self.station_options[0][0] if self.station_options else ""
            self.station_var.set(self.station_name_by_code.get(self.selected_station_code, ""))
            reload_rows()
            self.persist_tasks()

        def save_or_add_station() -> None:
            code, name = code_var.get().strip(), name_var.get().strip()
            if not code or not name:
                messagebox.showwarning("信息不完整", "请填写供电单位编号和名称。", parent=dialog)
                return

            original = editing_original_code[0]
            if original is None:
                if any(
                    existing_code == code or existing_name == name
                    for existing_code, existing_name in self.station_options
                ):
                    messagebox.showwarning("选项重复", "编号或名称已存在，请检查后再添加。", parent=dialog)
                    return
                self.station_options.append((code, name))
                sync_station_changes()
                reset_form()
                code_entry.focus_set()
            else:
                if any(
                    (existing_code == code or existing_name == name) and existing_code != original
                    for existing_code, existing_name in self.station_options
                ):
                    messagebox.showwarning("选项重复", "编号或名称与其他供电单位冲突。", parent=dialog)
                    return
                self.station_options = [
                    (code, name) if existing_code == original else (existing_code, existing_name)
                    for existing_code, existing_name in self.station_options
                ]
                sync_station_changes(old_code=original, new_code=code, new_name=name)
                reset_form()

        def delete_station() -> None:
            selected = tree.selection()
            if not selected:
                messagebox.showinfo("删除供电单位", "请先选择要删除的单位选项。", parent=dialog)
                return
            selected_codes = {str(tree.item(item, "values")[0]) for item in selected}
            if len(selected_codes) >= len(self.station_options):
                messagebox.showwarning("无法删除", "至少需要保留一个供电单位选项。", parent=dialog)
                return
            if not messagebox.askyesno(
                "确认删除",
                f"确定要删除选中的 {len(selected_codes)} 个供电单位吗？",
                parent=dialog,
            ):
                return
            self.station_options = [
                (code, name) for code, name in self.station_options if code not in selected_codes
            ]
            if editing_original_code[0] in selected_codes:
                reset_form()
            sync_station_changes()

        controls = ttk.Frame(frame, style="Dialog.TFrame")
        controls.pack(fill="x", pady=(12, 0))
        ttk.Button(controls, text="编辑所选", style="Secondary.TButton", command=start_edit).pack(
            side="left"
        )
        ttk.Button(
            controls, text="删除所选", style="Secondary.TButton", command=delete_station
        ).pack(side="left", padx=(6, 0))
        submit_btn = ttk.Button(
            controls, text="添加单位", style="Primary.TButton", command=save_or_add_station
        )
        submit_btn.pack(side="left", padx=(14, 0))
        cancel_edit_btn = ttk.Button(
            controls, text="取消编辑", style="Secondary.TButton", command=reset_form
        )
        ttk.Button(controls, text="完成", style="Secondary.TButton", command=dialog.destroy).pack(
            side="right"
        )

        tree.bind("<Double-1>", start_edit)
        tree.bind("<Delete>", lambda _e: delete_station())
        code_entry.bind("<Return>", lambda _e: name_entry.focus_set())
        name_entry.bind("<Return>", lambda _e: save_or_add_station())
        dialog.bind("<Escape>", lambda _e: dialog.destroy())

        center_window(dialog, self.root)
        dialog.grab_set()

    # ------------------------------------------------------------------
    # 删除与清空任务
    # ------------------------------------------------------------------
    def delete_task(self) -> None:
        if self.busy:
            return
        selected = self.tasks.selection()
        if not selected:
            messagebox.showinfo("删除台区", "请先选择要删除的台区。", parent=self.root)
            return
        for item in selected:
            self.row_status.pop(item, None)
            self.tasks.delete(item)
        self._reapply_row_tags()
        self.update_count()
        self._sync_action_states()
        self.persist_tasks()
        self.status_var.set(f"已删除 {len(selected)} 个台区任务")

    def clear_all_tasks(self) -> None:
        if self.busy:
            return
        children = self.tasks.get_children()
        if not children:
            return
        if not messagebox.askyesno(
            "清空任务列表",
            f"确定要清空全部 {len(children)} 个台区任务吗？",
            parent=self.root,
        ):
            return
        for item in children:
            self.row_status.pop(item, None)
            self.tasks.delete(item)
        self.update_count()
        self._sync_action_states()
        self.persist_tasks()
        self.status_var.set("已清空任务列表")
        self.log("已清空任务列表。")

    # ------------------------------------------------------------------
    # 导出目录快捷操作
    # ------------------------------------------------------------------
    def choose_output_folder(self) -> None:
        if self.busy:
            return
        chosen = filedialog.askdirectory(
            parent=self.root,
            title="选择导出文件夹",
            initialdir=self.output_var.get() or str(Path.home()),
        )
        if not chosen:
            return
        self.output_var.set(chosen)
        self.settings["output_dir"] = chosen
        try:
            save_settings(self.settings)
        except Exception as exc:
            self.log(f"导出目录无法保存：{exc}", level="error")
        self.status_var.set(f"已更改导出目录：{chosen}")
        self.log(f"导出目录已更改为：{chosen}")

    def open_output_folder(self) -> None:
        output = self.output_var.get().strip()
        if not output:
            self.status_var.set("请先选择导出文件夹")
            return
        try:
            Path(output).mkdir(parents=True, exist_ok=True)
            os.startfile(output)
        except Exception as exc:
            messagebox.showerror("无法打开导出文件夹", str(exc), parent=self.root)

    # ------------------------------------------------------------------
    # 系统配置弹窗
    # ------------------------------------------------------------------
    def open_settings(self) -> None:
        if self.busy:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("系统配置")
        dialog.configure(background=PALETTE["bg"])
        dialog.transient(self.root)
        dialog.resizable(False, False)

        outer = ttk.Frame(dialog, style="Dialog.TFrame", padding=16)
        outer.pack(fill="both", expand=True)

        card_border, frame = _make_card(outer, padding=(16, 14))
        card_border.pack(fill="both", expand=True)

        current = self.settings.get("db", {})
        fields = [
            ("数据库地址", "host", current.get("host", ""), False),
            ("端口", "port", str(current.get("port", "5432")), False),
            ("数据库名称", "database", current.get("database", ""), False),
            ("用户名", "user", current.get("user", ""), False),
            ("数据库密码", "password", current.get("password", ""), True),
        ]
        vars_by_key: dict[str, tk.StringVar] = {}
        entries_by_key: dict[str, ttk.Entry] = {}
        secret_entries: list[ttk.Entry] = []

        for row, (label, key, value, secret) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=5)
            var = tk.StringVar(value=value)
            vars_by_key[key] = var
            entry = ttk.Entry(frame, textvariable=var, width=36, show="*" if secret else "")
            entry.grid(row=row, column=1, padx=(12, 0), pady=5, sticky="ew")
            entries_by_key[key] = entry
            if secret:
                secret_entries.append(entry)

        ttk.Label(frame, text="压缩包密码").grid(row=5, column=0, sticky="w", pady=5)
        zip_var = tk.StringVar(value=self.settings.get("zip_password", ""))
        zip_entry = ttk.Entry(frame, textvariable=zip_var, width=36, show="*")
        zip_entry.grid(row=5, column=1, padx=(12, 0), pady=5, sticky="ew")
        secret_entries.append(zip_entry)

        show_pw_var = tk.BooleanVar(value=False)

        def toggle_password_visibility() -> None:
            mask = "" if show_pw_var.get() else "*"
            for widget in secret_entries:
                widget.configure(show=mask)

        pw_check = ttk.Checkbutton(
            frame,
            text="显示数据库密码与压缩包密码",
            variable=show_pw_var,
            command=toggle_password_visibility,
        )
        pw_check.grid(row=6, column=1, sticky="w", padx=(12, 0), pady=(2, 6))

        ttk.Label(frame, text="导出文件夹").grid(row=7, column=0, sticky="w", pady=5)
        output_var = tk.StringVar(value=self.output_var.get())
        output_row = ttk.Frame(frame, style="Card.TFrame")
        output_row.grid(row=7, column=1, sticky="ew", padx=(12, 0), pady=5)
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

        ttk.Button(output_row, text="浏览…", style="Tool.TButton", command=browse_output).pack(
            side="left", padx=(8, 0)
        )
        ttk.Label(
            frame,
            text="连接信息保存在当前 Windows 用户下，并由系统 DPAPI 加密。",
            style="Muted.TLabel",
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(8, 0))

        buttons = ttk.Frame(outer, style="Dialog.TFrame")
        buttons.pack(fill="x", pady=(14, 0))
        test_button = ttk.Button(buttons, text="测试连接", style="Secondary.TButton")
        test_button.pack(side="left")
        save_button = ttk.Button(buttons, text="保存配置", style="Primary.TButton")
        save_button.pack(side="right")
        ttk.Button(buttons, text="取消", style="Secondary.TButton", command=dialog.destroy).pack(
            side="right", padx=(0, 8)
        )

        def collect_db() -> dict[str, Any]:
            result: dict[str, Any] = {key: var.get().strip() for key, var in vars_by_key.items()}
            result["password"] = vars_by_key["password"].get()
            try:
                result["port"] = int(result["port"])
            except ValueError:
                raise ValueError("端口必须是数字。")
            if not all(result.get(key) for key in ("host", "database", "user", "password")):
                raise ValueError("请填写完整的数据库连接信息。")
            return result

        def collect_all() -> dict[str, Any]:
            db = collect_db()
            if not zip_var.get():
                raise ValueError("请填写压缩包密码。")
            if not output_var.get().strip():
                raise ValueError("请选择导出文件夹。")
            return db

        def test_connection() -> None:
            try:
                db = collect_db()
            except ValueError as exc:
                messagebox.showwarning("数据库信息不完整", str(exc), parent=dialog)
                return
            test_button.configure(state="disabled", text="测试中…")

            def worker() -> None:
                error = None
                try:
                    test_db_connection(db, timeout=10)
                except Exception as exc:
                    error = redact_error(exc, [str(db["password"]), zip_var.get()])

                def finish() -> None:
                    if not dialog.winfo_exists():
                        return
                    test_button.configure(state="normal", text="测试连接")
                    if error:
                        messagebox.showerror("连接失败", error, parent=dialog)
                    else:
                        messagebox.showinfo("连接成功", "数据库连接正常。", parent=dialog)

                self.post_ui(finish)

            threading.Thread(target=worker, daemon=True).start()

        def save() -> None:
            try:
                db = collect_all()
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
            self.update_db_indicator()
            self.status_var.set("配置已保存")
            self.log("配置已保存到本机。", level="success")
            dialog.destroy()

        test_button.configure(command=test_connection)
        save_button.configure(command=save)
        dialog.bind("<Escape>", lambda _e: dialog.destroy())
        dialog.bind("<Return>", lambda _e: save())

        center_window(dialog, self.root)
        dialog.grab_set()

        for key in ("host", "port", "database", "user", "password"):
            if not vars_by_key[key].get().strip():
                entries_by_key[key].focus_set()
                break
        else:
            if not zip_var.get():
                zip_entry.focus_set()
            else:
                entries_by_key["host"].focus_set()

    # ------------------------------------------------------------------
    # 导出执行（全部 / 所选 / 重试失败项）
    # ------------------------------------------------------------------
    def start_export(self) -> None:
        self._run_export(list(self.tasks.get_children()))

    def start_export_selected(self) -> None:
        selected = list(self.tasks.selection())
        if not selected:
            messagebox.showinfo("仅导出所选", "请先在列表中选择要导出的台区。", parent=self.root)
            return
        self._run_export(selected)

    def retry_failed_tasks(self) -> None:
        failed_items = [
            item
            for item in self.tasks.get_children()
            if self.row_status.get(item) == "failed"
        ]
        if not failed_items:
            self.status_var.set("当前没有失败项需要重试")
            return
        self._run_export(failed_items)

    def _run_export(self, target_items: list[str]) -> None:
        if self.busy:
            return
        if not target_items:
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

        for item in target_items:
            self._set_row_status(item, "pending")
        tasks = self._items_to_tasks(target_items)
        self._active_export_total = len(tasks)

        self.cancel_event.clear()
        self.set_busy(True, "正在连接数据库…", allow_cancel=True)
        self.progress.configure(maximum=len(tasks), value=0)
        self.progress_text_var.set(f"0 / {len(tasks)}")
        self.log(f"开始处理 {len(tasks)} 个台区，导出位置：{output}")

        db_copy = self.settings["db"].copy()
        zip_password = str(self.settings["zip_password"])

        def handle_progress(val: int) -> None:
            self.progress.configure(value=val)
            self.progress_text_var.set(f"{val} / {self._active_export_total}")

        def handle_task_update(
            task: dict[str, str],
            state: str,
            tg_name: str | None,
            user_count: int | None,
        ) -> None:
            item = self._find_item_by_key(task["org"], task["tg"])
            if not item:
                return
            self._set_row_status(item, state, tg_name=tg_name, user_count=user_count)
            if state == "running":
                self.tasks.see(item)
            if state == "success" and (tg_name is not None or user_count is not None):
                self.update_count()

        def worker() -> None:
            summary = export_tasks(
                db_copy,
                zip_password,
                tasks,
                output,
                on_status=lambda text: self.post_ui(self.status_var.set, text),
                on_log=lambda text: self.post_ui(self.log, text),
                on_progress=lambda val: self.post_ui(handle_progress, val),
                on_task_update=lambda task, state, tg_name, user_count: self.post_ui(
                    handle_task_update, task, state, tg_name, user_count
                ),
                cancel_event=self.cancel_event,
            )
            self.post_ui(self.finish_export, summary)

        threading.Thread(target=worker, daemon=True).start()

    def cancel_export(self) -> None:
        if self.busy and not self.cancel_event.is_set():
            self.cancel_event.set()
            self.cancel_button.configure(state="disabled")
            self.status_var.set("正在取消…")
            self.log("已请求取消导出，等待当前台区处理完成…", level="warn")

    def finish_export(self, summary: ExportSummary) -> None:
        if summary.cancelled:
            status = f"已取消：成功 {summary.succeeded}，失败 {summary.failed}"
        else:
            status = f"完成：成功 {summary.succeeded}，失败 {summary.failed}"
        self.set_busy(False, status)
        self.persist_tasks()
        level = "warn" if (summary.cancelled or summary.failed) else "success"
        self.log(f"本次任务结束：成功 {summary.succeeded}，失败 {summary.failed}。", level=level)

        if summary.cancelled:
            if summary.succeeded > 0:
                if messagebox.askyesno(
                    "已取消导出",
                    f"已完成导出 {summary.succeeded} 个，失败 {summary.failed} 个。\n\n是否打开导出文件夹？",
                    parent=self.root,
                ):
                    self.open_output_folder()
            else:
                messagebox.showinfo(
                    "已取消导出",
                    f"已完成导出 {summary.succeeded} 个，失败 {summary.failed} 个。",
                    parent=self.root,
                )
        elif summary.failed:
            if summary.succeeded > 0:
                if messagebox.askyesno(
                    "导出完成（含失败项）",
                    f"成功 {summary.succeeded} 个，失败 {summary.failed} 个。\n"
                    f"可在主界面点击“重试失败项”重新导出。\n\n是否打开导出文件夹？",
                    parent=self.root,
                ):
                    self.open_output_folder()
            else:
                messagebox.showwarning(
                    "导出失败",
                    f"全部 {summary.failed} 个台区导出失败，请查看运行记录。",
                    parent=self.root,
                )
        else:
            if messagebox.askyesno(
                "导出完成",
                f"已成功导出 {summary.succeeded} 个台区。\n\n是否立即打开导出文件夹？",
                parent=self.root,
            ):
                self.open_output_folder()

    def close(self) -> None:
        if self.busy:
            messagebox.showinfo("任务进行中", "请等当前数据库操作完成后再关闭工具。", parent=self.root)
            return
        if not messagebox.askyesno(
            "确认退出",
            f"确定要退出{APP_NAME}吗？",
            parent=self.root,
        ):
            return
        self.root.destroy()

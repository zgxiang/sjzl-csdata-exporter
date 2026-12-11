"""采集数据导出工具 Tkinter 图形界面（Fluent 浅色卡片双标签页风格）。"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from .config import (
    APP_NAME,
    DEFAULT_OLD_ORDER_ZIP_PREFIX,
    append_diagnostic_log,
    load_settings,
    log_dir_path,
    log_file_path,
    normalize_old_orders,
    normalize_stations,
    normalize_tasks,
    save_settings,
)
from .exporter import (
    ExportSummary,
    OperationCancelled,
    export_tasks,
    parse_tg_inputs,
    query_tg_summaries,
    query_tg_summaries_batch,
    redact_error,
    test_db_connection,
)
from .old_order_exporter import (
    export_old_orders,
    query_old_order_summaries,
    test_mysql_connection,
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
    if any(
        token in message
        for token in ("未查到", "已存在", "取消", "尚未设置", "未找到", "跳过", "较慢", "已中断")
    ):
        return "warn"
    if any(token in message for token in ("导出成功", "已添加有效", "配置已保存", "已刷新")):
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
        "StatusText.TLabel",
        background=PALETTE["surface"],
        foreground=PALETTE["text"],
        font=("Microsoft YaHei UI", 9),
    )
    style.configure("Dialog.TFrame", background=PALETTE["bg"])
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
        "Card.TCheckbutton",
        background=PALETTE["surface"],
        foreground=PALETTE["text"],
        font=("Microsoft YaHei UI", 9),
    )
    style.map("Card.TCheckbutton", background=[("active", PALETTE["surface"])])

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
    style.map("Modern.Treeview.Heading", background=[("active", PALETTE["btn_hover"])])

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

    style.configure("TSeparator", background=PALETTE["border"])


def _make_card(
    parent: tk.Misc, *, padding: tuple[int, int] | int = (12, 10)
) -> tuple[tk.Frame, ttk.Frame]:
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
        self.root.minsize(860, 640)
        _apply_app_icon(self.root)
        _configure_styles(self.root)

        self.settings: dict[str, Any] = load_settings()
        self.busy = False
        self.cancel_event = threading.Event()
        self._cancel_lock = threading.Lock()
        self._active_cancel_hook: Callable[[], None] | None = None
        self._active_op_id = 0
        self._active_op_kind = "export"
        self._active_op_tab = 0
        self.ui_queue: queue.Queue[tuple[Any, tuple[Any, ...]]] = queue.Queue()
        append_diagnostic_log("SYS", "INFO", f"启动 {APP_NAME}，日志文件：{log_file_path()}")

        # 台区采集（PostgreSQL）状态
        self.sort_state: tuple[str | None, bool] = (None, False)
        self.row_status: dict[str, str] = {}
        self._active_export_total = 0

        # 旧工单导出（MySQL）状态
        self.old_sort_state: tuple[str | None, bool] = (None, False)
        self.old_row_status: dict[str, str] = {}
        self._active_old_export_total = 0

        default_tg_out = str(Path.home() / "Documents" / "采集数据导出")
        default_old_out = str(Path.home() / "Documents" / "旧工单数据导出")

        self.station_options = normalize_stations(self.settings.get("stations"))
        self.station_name_by_code = {code: name for code, name in self.station_options}

        selected_code = str(self.settings.get("selected_station_code", ""))
        if selected_code not in self.station_name_by_code:
            selected_code = self.station_options[0][0]
        self.selected_station_code = selected_code

        self.station_var = tk.StringVar(value=self.station_name_by_code.get(selected_code, ""))
        self.tg_var = tk.StringVar()
        self.output_var = tk.StringVar(value=self.settings.get("output_dir", default_tg_out))
        self.progress_text_var = tk.StringVar(value="0 / 0")

        self.old_order_var = tk.StringVar()
        self.old_output_var = tk.StringVar(
            value=self.settings.get("old_order_output_dir", default_old_out)
        )
        self.old_progress_text_var = tk.StringVar(value="0 / 0")

        self.status_var = tk.StringVar(value="就绪")

        self._build_ui()
        center_on_screen(self.root, 1020, 760)

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(50, self.process_ui_queue)

        # 载入台区采集任务
        initial_tasks = normalize_tasks(self.settings.get("tasks"), self.station_name_by_code)
        for task in initial_tasks:
            self._insert_tree_row(
                self.tasks,
                self.row_status,
                (
                    task["org"],
                    task["org_name"],
                    task["tg"],
                    task["tg_name"],
                    task["user_count"],
                ),
                "pending",
            )
        self._reapply_tree_tags(self.tasks, self.row_status)
        self.update_count()

        # 载入旧工单任务
        initial_old_orders = normalize_old_orders(self.settings.get("old_orders"))
        for order in initial_old_orders:
            self._insert_tree_row(
                self.old_orders,
                self.old_row_status,
                (
                    order["order_id"],
                    order["inner_trans_name"],
                    order["inner_trans_id"],
                    order["depart_name"],
                    order["order_name"],
                ),
                "pending",
            )
        self._reapply_tree_tags(self.old_orders, self.old_row_status)
        self.update_old_count()

        self.update_db_indicator()
        self._sync_action_states()
        self.log(f"已载入 {len(initial_tasks)} 个台区任务。")
        self.old_log(f"已载入 {len(initial_old_orders)} 个旧工单任务。")

        if not self.settings.get("db", {}).get("host"):
            self.status_var.set("首次使用：请先点击右上角“系统配置”完成数据库连接设置")
            self.root.after(400, lambda: self.open_settings(0))

    def _build_ui(self) -> None:
        # ==============================================================
        # 1. 顶部一体化导航栏（左侧标签切换 + 右侧未配置提示与系统配置）
        # ==============================================================
        topbar_wrap = tk.Frame(self.root, background=PALETTE["surface"])
        topbar_wrap.pack(side="top", fill="x")
        topbar = tk.Frame(topbar_wrap, background=PALETTE["surface"])
        topbar.pack(fill="x", padx=14)

        tabs_frame = tk.Frame(topbar, background=PALETTE["surface"])
        tabs_frame.pack(side="left", fill="y")

        self._active_tab_index = 0
        self._tab_disabled: set[int] = set()
        self._tab_items: dict[int, tuple[tk.Frame, tk.Label, tk.Frame]] = {}
        self._tab_frames: dict[int, ttk.Frame] = {}

        for idx, title in ((0, "台区采集导出"), (1, "旧工单导出")):
            tab_wrap = tk.Frame(tabs_frame, background=PALETTE["surface"], cursor="hand2")
            tab_wrap.pack(side="left", padx=(0, 4), fill="y")

            indicator = tk.Frame(tab_wrap, height=3, background=PALETTE["surface"])
            indicator.pack(side="bottom", fill="x")

            tab_label = tk.Label(
                tab_wrap,
                text=title,
                font=("Microsoft YaHei UI", 10, "bold"),
                background=PALETTE["surface"],
                foreground=PALETTE["text_muted"],
                padx=16,
                pady=10,
                cursor="hand2",
            )
            tab_label.pack(side="top", fill="both", expand=True)

            self._tab_items[idx] = (tab_wrap, tab_label, indicator)

            for widget in (tab_wrap, tab_label, indicator):
                widget.bind("<Button-1>", lambda _e, i=idx: self._select_tab(i))
            for widget in (tab_wrap, tab_label):
                widget.bind("<Enter>", lambda _e, i=idx: self._on_tab_hover(i, True))
                widget.bind("<Leave>", lambda _e, i=idx: self._on_tab_hover(i, False))

        right_controls = tk.Frame(topbar, background=PALETTE["surface"])
        right_controls.pack(side="right", fill="y")

        self.settings_button = ttk.Button(
            right_controls,
            text="系统配置…",
            style="Secondary.TButton",
            command=lambda: self.open_settings(),
        )
        self.settings_button.pack(side="right", pady=6)

        self.db_status_label = tk.Label(
            right_controls,
            text="",
            font=("Microsoft YaHei UI", 9),
            padx=10,
            pady=4,
            cursor="hand2",
        )
        self.db_status_label.bind("<Button-1>", lambda _e: self.open_settings())

        tk.Frame(topbar_wrap, height=1, background=PALETTE["border"]).pack(fill="x")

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
        # 3. 中部双标签页主体
        # ==============================================================
        body = ttk.Frame(self.root, style="App.TFrame", padding=(14, 10, 14, 10))
        body.pack(side="top", fill="both", expand=True)

        self.tg_tab = ttk.Frame(body, style="App.TFrame")
        self.old_tab = ttk.Frame(body, style="App.TFrame")
        self._tab_frames = {0: self.tg_tab, 1: self.old_tab}

        self._build_tg_tab(self.tg_tab)
        self._build_old_order_tab(self.old_tab)
        self._select_tab(0, force=True)

    def _build_export_dock(
        self,
        parent: tk.Misc,
        *,
        output_var: tk.StringVar,
        progress_text_var: tk.StringVar,
        on_choose_folder: Callable[[], None],
        on_open_folder: Callable[[], None],
        on_start: Callable[[], None],
        on_start_selected: Callable[[], None],
        on_retry_failed: Callable[[], None],
        on_cancel: Callable[[], None],
    ) -> dict[str, Any]:
        """构建固定在任务区底部的导出目录与操作进度卡片。"""
        dock_border, dock = _make_card(parent, padding=(14, 10))
        dock_border.pack(side="bottom", fill="x", pady=(10, 0))

        output_bar = ttk.Frame(dock, style="Card.TFrame")
        output_bar.pack(fill="x", pady=(0, 8))
        ttk.Label(output_bar, text="导出目录").pack(side="left")
        output_entry = ttk.Entry(output_bar, textvariable=output_var, state="readonly")
        output_entry.pack(side="left", fill="x", expand=True, padx=(8, 8))
        change_btn = ttk.Button(
            output_bar, text="更改…", style="Tool.TButton", command=on_choose_folder
        )
        change_btn.pack(side="left")
        open_btn = ttk.Button(
            output_bar, text="打开文件夹", style="Tool.TButton", command=on_open_folder
        )
        open_btn.pack(side="left", padx=(6, 0))

        actions = ttk.Frame(dock, style="Card.TFrame")
        actions.pack(fill="x")
        start_btn = ttk.Button(
            actions, text="开始导出", style="Primary.TButton", command=on_start
        )
        start_btn.pack(side="left")
        export_sel_btn = ttk.Button(
            actions,
            text="仅导出所选",
            style="Secondary.TButton",
            command=on_start_selected,
            state="disabled",
        )
        export_sel_btn.pack(side="left", padx=(8, 0))
        retry_btn = ttk.Button(
            actions,
            text="重试失败项",
            style="Secondary.TButton",
            command=on_retry_failed,
            state="disabled",
        )
        retry_btn.pack(side="left", padx=(8, 0))
        cancel_btn = ttk.Button(
            actions,
            text="取消导出",
            style="Secondary.TButton",
            command=on_cancel,
            state="disabled",
        )
        cancel_btn.pack(side="left", padx=(8, 0))

        progress = ttk.Progressbar(
            actions, mode="determinate", style="Modern.Horizontal.TProgressbar"
        )
        progress.pack(side="left", fill="x", expand=True, padx=(16, 10))
        ttk.Label(
            actions, textvariable=progress_text_var, style="Muted.TLabel", width=8, anchor="e"
        ).pack(side="right")

        return {
            "output_entry": output_entry,
            "change_btn": change_btn,
            "open_btn": open_btn,
            "start_btn": start_btn,
            "export_selected_btn": export_sel_btn,
            "retry_failed_btn": retry_btn,
            "cancel_btn": cancel_btn,
            "progress": progress,
        }

    def _build_log_card(self, paned: ttk.PanedWindow) -> tk.Text:
        """构建置于底部的运行记录卡片并返回 Text 控件。"""
        log_border, log_card = _make_card(paned, padding=(12, 8))
        paned.add(log_border, weight=1)

        log_header = ttk.Frame(log_card, style="Card.TFrame")
        log_header.pack(fill="x", pady=(0, 6))
        ttk.Label(log_header, text="运行记录", style="SectionTitle.TLabel").pack(side="left")

        log_wrap = tk.Frame(
            log_card,
            background=PALETTE["surface_alt"],
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            bd=0,
        )
        log_wrap.pack(fill="both", expand=True)

        text_widget = tk.Text(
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
        text_widget.tag_configure("timestamp", foreground=PALETTE["text_muted"])
        text_widget.tag_configure("info", foreground=PALETTE["text"])
        text_widget.tag_configure("success", foreground=PALETTE["success"])
        text_widget.tag_configure("warn", foreground=PALETTE["warn"])
        text_widget.tag_configure("error", foreground=PALETTE["error"])

        log_scroll = ttk.Scrollbar(log_wrap, orient="vertical", command=text_widget.yview)
        text_widget.configure(yscrollcommand=log_scroll.set)
        text_widget.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

        ttk.Button(
            log_header,
            text="清空",
            style="Tool.TButton",
            command=lambda: self._clear_log_widget(text_widget),
        ).pack(side="right")
        ttk.Button(
            log_header,
            text="复制日志",
            style="Tool.TButton",
            command=lambda: self._copy_log_widget(text_widget),
        ).pack(side="right", padx=(0, 6))
        ttk.Button(
            log_header,
            text="打开日志目录",
            style="Tool.TButton",
            command=self._open_log_folder,
        ).pack(side="right", padx=(0, 6))

        return text_widget

    def _build_tg_tab(self, tab: ttk.Frame) -> None:
        # 添加台区卡片
        add_border, add_card = _make_card(tab, padding=(14, 10))
        add_border.pack(side="top", fill="x", pady=(0, 10))

        add_title_row = ttk.Frame(add_card, style="Card.TFrame")
        add_title_row.pack(fill="x", pady=(0, 8))
        ttk.Label(add_title_row, text="添加台区", style="SectionTitle.TLabel").pack(side="left")
        ttk.Label(
            add_title_row,
            text="回车添加；支持逗号/空格分隔，或直接粘贴 Excel 多行编号（AES-256 加密压缩包）",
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
            add_row, text="管理…", style="Tool.TButton", command=self.manage_stations
        )
        self.station_manage_button.pack(side="left", padx=(0, 16))

        ttk.Label(add_row, text="台区编号").pack(side="left")
        self.tg_entry = ttk.Entry(add_row, textvariable=self.tg_var)
        self.tg_entry.pack(side="left", fill="x", expand=True, padx=(6, 8))
        self.tg_entry.bind("<Return>", lambda _e: self.add_task())
        self.tg_entry.bind(
            "<<Paste>>",
            lambda _e: self._handle_multiline_paste(self.tg_entry, "台区编号"),
        )

        self.add_button = ttk.Button(
            add_row, text="添加", style="Primary.TButton", command=self.add_task
        )
        self.add_button.pack(side="left")

        self.batch_button = ttk.Button(
            add_row, text="批量导入…", style="Secondary.TButton", command=self.open_batch_import
        )
        self.batch_button.pack(side="left", padx=(8, 0))

        # 中部可拖动分栏（上方：任务表格 + 固定导出操作卡片；下方：运行记录卡片）
        paned = ttk.PanedWindow(tab, orient="vertical", style="App.TPanedwindow")
        paned.pack(side="top", fill="both", expand=True)

        top_pane = ttk.Frame(paned, style="App.TFrame")
        paned.add(top_pane, weight=3)

        dock_widgets = self._build_export_dock(
            top_pane,
            output_var=self.output_var,
            progress_text_var=self.progress_text_var,
            on_choose_folder=lambda: self._choose_folder(
                self.output_var, "output_dir", self.log, "台区采集导出目录"
            ),
            on_open_folder=lambda: self.open_output_folder(self.output_var),
            on_start=self.start_export,
            on_start_selected=self.start_export_selected,
            on_retry_failed=self.retry_failed_tasks,
            on_cancel=self.cancel_export,
        )
        self.output_entry = dock_widgets["output_entry"]
        self.change_folder_button = dock_widgets["change_btn"]
        self.open_folder_button = dock_widgets["open_btn"]
        self.start_button = dock_widgets["start_btn"]
        self.export_selected_button = dock_widgets["export_selected_btn"]
        self.retry_failed_button = dock_widgets["retry_failed_btn"]
        self.cancel_button = dock_widgets["cancel_btn"]
        self.progress = dock_widgets["progress"]

        # 任务表格卡片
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
        self._init_tree_columns(
            self.tasks,
            self.column_headings,
            stretch_cols={"org_name", "tg_name"},
            on_sort=self.sort_by_column,
        )
        self._configure_tree_tags(self.tasks)

        self.tasks.bind("<Delete>", lambda _e: self.delete_task())
        self.tasks.bind("<Control-a>", lambda _e: self._select_all_in_tree(self.tasks, self.update_count))
        self.tasks.bind("<Control-A>", lambda _e: self._select_all_in_tree(self.tasks, self.update_count))
        self.tasks.bind(
            "<Control-c>",
            lambda _e: self._copy_tree_column(self.tasks, 2, "台区编号"),
        )
        self.tasks.bind(
            "<Control-C>",
            lambda _e: self._copy_tree_column(self.tasks, 2, "台区编号"),
        )
        self.tasks.bind("<F5>", lambda _e: self.refresh_tasks())
        self.tasks.bind("<<TreeviewSelect>>", lambda _e: self._on_tree_selection_changed())
        self.tasks.bind("<Button-3>", self._show_context_menu)

        scrollbar = ttk.Scrollbar(table_wrap, orient="vertical", command=self.tasks.yview)
        self.tasks.configure(yscrollcommand=scrollbar.set)
        self.tasks.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.context_menu = tk.Menu(self.root, tearoff=0)
        self.context_menu.add_command(label="仅导出所选台区", command=self.start_export_selected)
        self.context_menu.add_command(label="刷新所选台区信息", command=self.refresh_tasks)
        self.context_menu.add_separator()
        self.context_menu.add_command(
            label="复制台区编号 (Ctrl+C)",
            command=lambda: self._copy_tree_column(self.tasks, 2, "台区编号"),
        )
        self.context_menu.add_command(
            label="复制台区名称",
            command=lambda: self._copy_tree_column(self.tasks, 3, "台区名称"),
        )
        self.context_menu.add_separator()
        self.context_menu.add_command(label="删除所选 (Del)", command=self.delete_task)
        self.context_menu.add_command(
            label="全选 (Ctrl+A)",
            command=lambda: self._select_all_in_tree(self.tasks, self.update_count),
        )

        self.log_text = self._build_log_card(paned)

    def _build_old_order_tab(self, tab: ttk.Frame) -> None:
        # 添加工单卡片
        add_border, add_card = _make_card(tab, padding=(14, 10))
        add_border.pack(side="top", fill="x", pady=(0, 10))

        add_title_row = ttk.Frame(add_card, style="Card.TFrame")
        add_title_row.pack(fill="x", pady=(0, 8))
        ttk.Label(add_title_row, text="添加旧工单", style="SectionTitle.TLabel").pack(side="left")
        ttk.Label(
            add_title_row,
            text="回车添加；支持逗号/空格分隔，或直接粘贴 Excel 多行工单编号（ZipCrypto 加密，解压密码 = 前缀 + 工单号）",
            style="Muted.TLabel",
        ).pack(side="left", padx=(10, 0))

        add_row = ttk.Frame(add_card, style="Card.TFrame")
        add_row.pack(fill="x")
        ttk.Label(add_row, text="工单编号").pack(side="left")
        self.old_order_entry = ttk.Entry(add_row, textvariable=self.old_order_var)
        self.old_order_entry.pack(side="left", fill="x", expand=True, padx=(8, 8))
        self.old_order_entry.bind("<Return>", lambda _e: self.add_old_order())
        self.old_order_entry.bind(
            "<<Paste>>",
            lambda _e: self._handle_multiline_paste(self.old_order_entry, "工单编号"),
        )

        self.old_add_button = ttk.Button(
            add_row, text="添加", style="Primary.TButton", command=self.add_old_order
        )
        self.old_add_button.pack(side="left")

        self.old_batch_button = ttk.Button(
            add_row,
            text="批量导入…",
            style="Secondary.TButton",
            command=self.open_old_order_batch_import,
        )
        self.old_batch_button.pack(side="left", padx=(8, 0))

        # 中部可拖动分栏（上方：旧工单表格 + 固定导出操作卡片；下方：运行记录卡片）
        paned = ttk.PanedWindow(tab, orient="vertical", style="App.TPanedwindow")
        paned.pack(side="top", fill="both", expand=True)

        top_pane = ttk.Frame(paned, style="App.TFrame")
        paned.add(top_pane, weight=3)

        dock_widgets = self._build_export_dock(
            top_pane,
            output_var=self.old_output_var,
            progress_text_var=self.old_progress_text_var,
            on_choose_folder=lambda: self._choose_folder(
                self.old_output_var, "old_order_output_dir", self.old_log, "旧工单导出目录"
            ),
            on_open_folder=lambda: self.open_output_folder(self.old_output_var),
            on_start=self.start_old_export,
            on_start_selected=self.start_old_export_selected,
            on_retry_failed=self.retry_failed_old_orders,
            on_cancel=self.cancel_export,
        )
        self.old_output_entry = dock_widgets["output_entry"]
        self.old_change_folder_button = dock_widgets["change_btn"]
        self.old_open_folder_button = dock_widgets["open_btn"]
        self.old_start_button = dock_widgets["start_btn"]
        self.old_export_selected_button = dock_widgets["export_selected_btn"]
        self.old_retry_failed_button = dock_widgets["retry_failed_btn"]
        self.old_cancel_button = dock_widgets["cancel_btn"]
        self.old_progress = dock_widgets["progress"]

        # 旧工单表格卡片
        task_border, task_card = _make_card(top_pane, padding=(12, 10))
        task_border.pack(side="top", fill="both", expand=True)

        task_header = ttk.Frame(task_card, style="Card.TFrame")
        task_header.pack(fill="x", pady=(0, 8))
        ttk.Label(task_header, text="旧工单任务", style="SectionTitle.TLabel").pack(side="left")
        self.old_count_label = ttk.Label(task_header, text="共 0 个工单", style="Muted.TLabel")
        self.old_count_label.pack(side="left", padx=(10, 0))

        self.old_clear_button = ttk.Button(
            task_header, text="清空列表", style="Tool.TButton", command=self.clear_all_old_orders
        )
        self.old_clear_button.pack(side="right")
        self.old_delete_button = ttk.Button(
            task_header, text="删除所选", style="Tool.TButton", command=self.delete_old_order
        )
        self.old_delete_button.pack(side="right", padx=(0, 6))
        self.old_refresh_button = ttk.Button(
            task_header, text="刷新信息", style="Tool.TButton", command=self.refresh_old_orders
        )
        self.old_refresh_button.pack(side="right", padx=(0, 6))

        table_wrap = tk.Frame(
            task_card,
            background="#FFFFFF",
            highlightbackground=PALETTE["border"],
            highlightthickness=1,
            bd=0,
        )
        table_wrap.pack(fill="both", expand=True)

        old_columns = (
            "order_id",
            "inner_trans_name",
            "inner_trans_id",
            "depart_name",
            "order_name",
            "status",
        )
        self.old_column_headings: dict[str, tuple[str, int, str]] = {
            "order_id": ("工单编号", 172, "center"),
            "inner_trans_name": ("台区名称", 160, "w"),
            "inner_trans_id": ("台区编号", 104, "center"),
            "depart_name": ("维护单位", 136, "w"),
            "order_name": ("工单名称", 164, "w"),
            "status": ("状态", 82, "center"),
        }
        self.old_orders = ttk.Treeview(
            table_wrap,
            columns=old_columns,
            show="headings",
            selectmode="extended",
            style="Modern.Treeview",
            height=5,
        )
        self._init_tree_columns(
            self.old_orders,
            self.old_column_headings,
            stretch_cols={"inner_trans_name", "depart_name", "order_name"},
            on_sort=self.sort_old_by_column,
        )
        self._configure_tree_tags(self.old_orders)

        self.old_orders.bind("<Delete>", lambda _e: self.delete_old_order())
        self.old_orders.bind(
            "<Control-a>",
            lambda _e: self._select_all_in_tree(self.old_orders, self.update_old_count),
        )
        self.old_orders.bind(
            "<Control-A>",
            lambda _e: self._select_all_in_tree(self.old_orders, self.update_old_count),
        )
        self.old_orders.bind(
            "<Control-c>",
            lambda _e: self._copy_tree_column(self.old_orders, 0, "工单编号"),
        )
        self.old_orders.bind(
            "<Control-C>",
            lambda _e: self._copy_tree_column(self.old_orders, 0, "工单编号"),
        )
        self.old_orders.bind("<F5>", lambda _e: self.refresh_old_orders())
        self.old_orders.bind("<<TreeviewSelect>>", lambda _e: self._on_tree_selection_changed())
        self.old_orders.bind("<Button-3>", self._show_old_context_menu)

        old_scroll = ttk.Scrollbar(table_wrap, orient="vertical", command=self.old_orders.yview)
        self.old_orders.configure(yscrollcommand=old_scroll.set)
        self.old_orders.pack(side="left", fill="both", expand=True)
        old_scroll.pack(side="right", fill="y")

        self.old_context_menu = tk.Menu(self.root, tearoff=0)
        self.old_context_menu.add_command(
            label="仅导出所选工单", command=self.start_old_export_selected
        )
        self.old_context_menu.add_command(
            label="刷新所选工单信息", command=self.refresh_old_orders
        )
        self.old_context_menu.add_separator()
        self.old_context_menu.add_command(
            label="复制工单编号 (Ctrl+C)",
            command=lambda: self._copy_tree_column(self.old_orders, 0, "工单编号"),
        )
        self.old_context_menu.add_command(
            label="复制解压密码", command=self._copy_selected_old_passwords
        )
        self.old_context_menu.add_separator()
        self.old_context_menu.add_command(label="删除所选 (Del)", command=self.delete_old_order)
        self.old_context_menu.add_command(
            label="全选 (Ctrl+A)",
            command=lambda: self._select_all_in_tree(self.old_orders, self.update_old_count),
        )

        self.old_log_text = self._build_log_card(paned)

    # ------------------------------------------------------------------
    # 通用表格 / 日志 / 剪贴板辅助方法
    # ------------------------------------------------------------------
    @staticmethod
    def _init_tree_columns(
        tree: ttk.Treeview,
        headings: dict[str, tuple[str, int, str]],
        *,
        stretch_cols: set[str],
        on_sort: Callable[[str], None],
    ) -> None:
        for column, (label, width, anchor) in headings.items():
            tree.heading(
                column,
                text=label,
                anchor=anchor,
                command=lambda col=column: on_sort(col),
            )
            tree.column(
                column,
                width=width,
                minwidth=68,
                anchor=anchor,
                stretch=column in stretch_cols,
            )

    @staticmethod
    def _configure_tree_tags(tree: ttk.Treeview) -> None:
        tree.tag_configure("even", background="#FFFFFF")
        tree.tag_configure("odd", background="#F8FAFC")
        tree.tag_configure("status_pending", foreground=PALETTE["text"])
        tree.tag_configure("status_running", foreground=PALETTE["running"])
        tree.tag_configure("status_success", foreground=PALETTE["success"])
        tree.tag_configure("status_failed", foreground=PALETTE["error"])
        tree.tag_configure("status_cancelled", foreground=PALETTE["text_muted"])

    @staticmethod
    def _insert_tree_row(
        tree: ttk.Treeview,
        status_map: dict[str, str],
        leading_values: tuple[Any, ...],
        status_code: str = "pending",
    ) -> str:
        item = tree.insert(
            "",
            "end",
            values=(*leading_values, STATUS_LABELS[status_code]),
        )
        status_map[item] = status_code
        return item

    @staticmethod
    def _reapply_tree_tags(tree: ttk.Treeview, status_map: dict[str, str]) -> None:
        for index, item in enumerate(tree.get_children()):
            stripe = "even" if index % 2 == 0 else "odd"
            status_code = status_map.get(item, "pending")
            tree.item(item, tags=(stripe, f"status_{status_code}"))

    @staticmethod
    def _set_tree_row_status(
        tree: ttk.Treeview,
        status_map: dict[str, str],
        item: str,
        status_code: str,
        updates: dict[int, str] | None = None,
    ) -> None:
        if not tree.exists(item):
            return
        values = list(tree.item(item, "values"))
        if updates:
            for col_idx, val in updates.items():
                values[col_idx] = val
        values[-1] = STATUS_LABELS.get(status_code, status_code)
        tree.item(item, values=tuple(values))
        status_map[item] = status_code
        index = tree.index(item)
        stripe = "even" if index % 2 == 0 else "odd"
        tree.item(item, tags=(stripe, f"status_{status_code}"))

    def _sort_tree(
        self,
        tree: ttk.Treeview,
        status_map: dict[str, str],
        headings: dict[str, tuple[str, int, str]],
        sort_state: tuple[str | None, bool],
        column: str,
        *,
        numeric_cols: set[str] | None = None,
    ) -> tuple[str | None, bool]:
        prev_col, prev_desc = sort_state
        descending = not prev_desc if prev_col == column else False
        new_state = (column, descending)

        items = list(tree.get_children())
        num_cols = numeric_cols or set()

        def sort_key(item: str) -> tuple[int, Any]:
            val = str(tree.set(item, column)).strip()
            if column in num_cols:
                if val.isdigit():
                    return (0, int(val))
                return (1, val)
            return (0, val.lower())

        items.sort(key=sort_key, reverse=descending)
        for index, item in enumerate(items):
            tree.move(item, "", index)
        self._reapply_tree_tags(tree, status_map)

        for col, (label, _width, anchor) in headings.items():
            suffix = (" ▼" if descending else " ▲") if col == column else ""
            tree.heading(col, text=label + suffix, anchor=anchor)
        return new_state

    def _append_log(
        self,
        widget: tk.Text,
        message: str,
        level: str | None = None,
        *,
        channel: str = "UI",
    ) -> None:
        resolved_level = level or _infer_log_level(message)
        stamp = time.strftime("%H:%M:%S")
        widget.configure(state="normal")
        widget.insert("end", f"[{stamp}] ", "timestamp")
        widget.insert("end", f"{message}\n", resolved_level)
        widget.see("end")
        widget.configure(state="disabled")
        append_diagnostic_log(channel, resolved_level, message)

    def log(self, message: str, level: str | None = None) -> None:
        self._append_log(self.log_text, message, level=level, channel="TG")

    def old_log(self, message: str, level: str | None = None) -> None:
        self._append_log(self.old_log_text, message, level=level, channel="OLD")

    def _set_cancel_hook(self, hook: Callable[[], None] | None) -> None:
        with self._cancel_lock:
            self._active_cancel_hook = hook

    def _trigger_cancel_hook(self) -> None:
        with self._cancel_lock:
            hook = self._active_cancel_hook
        if hook is not None:
            def _run_hook() -> None:
                try:
                    hook()
                except Exception:
                    pass

            threading.Thread(target=_run_hook, daemon=True).start()

    def _open_log_folder(self) -> None:
        try:
            folder = log_dir_path()
            try:
                os.startfile(str(folder))
            except AttributeError:
                subprocess.Popen(["explorer", str(folder)])
        except Exception as exc:
            messagebox.showerror("无法打开日志目录", str(exc), parent=self.root)

    @staticmethod
    def _clear_log_widget(widget: tk.Text) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.configure(state="disabled")

    def _copy_log_widget(self, widget: tk.Text) -> None:
        content = widget.get("1.0", "end-1c").strip()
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

    def _handle_multiline_paste(self, entry: ttk.Entry, label: str) -> str | None:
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
        if entry.selection_present():
            entry.delete("sel.first", "sel.last")
        entry.insert("insert", joined)
        self.status_var.set(f"已粘贴 {len(codes)} 个{label}，按回车或点击“添加”进行验证")
        return "break"

    def _select_all_in_tree(
        self, tree: ttk.Treeview, count_updater: Callable[[], None]
    ) -> str:
        children = tree.get_children()
        if children:
            tree.selection_set(children)
            count_updater()
            self._sync_action_states()
        return "break"

    def _copy_tree_column(self, tree: ttk.Treeview, col_index: int, label: str) -> str:
        selected = tree.selection()
        if not selected:
            self.status_var.set(f"请先选择要复制的{label}")
            return "break"
        lines = [str(tree.item(item, "values")[col_index]) for item in selected]
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(lines))
        self.status_var.set(f"已复制 {len(lines)} 条{label}到剪贴板")
        return "break"

    def _on_tree_selection_changed(self) -> None:
        self.update_count()
        self.update_old_count()
        self._sync_action_states()

    # ------------------------------------------------------------------
    # 状态指示器与全局忙闲控制
    # ------------------------------------------------------------------
    def _select_tab(self, index: int, *, force: bool = False) -> None:
        if index not in self._tab_frames:
            return
        if not force and (
            index == self._active_tab_index
            or index in self._tab_disabled
            or self.busy
        ):
            return
        for idx, frame in self._tab_frames.items():
            if idx != index and frame.winfo_manager():
                frame.pack_forget()
        target_frame = self._tab_frames[index]
        if not target_frame.winfo_manager():
            target_frame.pack(fill="both", expand=True)
        self._active_tab_index = index
        self._refresh_tab_styles()
        self.update_db_indicator()

    def _refresh_tab_styles(self) -> None:
        for idx, (wrap, lbl, ind) in self._tab_items.items():
            if idx == self._active_tab_index:
                bg = PALETTE["surface"]
                fg = PALETTE["primary"]
                ind_bg = PALETTE["primary"]
                cursor = "hand2"
            elif idx in self._tab_disabled:
                bg = PALETTE["surface"]
                fg = PALETTE["disabled_fg"]
                ind_bg = PALETTE["surface"]
                cursor = ""
            else:
                bg = PALETTE["surface"]
                fg = PALETTE["text_muted"]
                ind_bg = PALETTE["surface"]
                cursor = "hand2"
            wrap.configure(background=bg, cursor=cursor)
            lbl.configure(background=bg, foreground=fg, cursor=cursor)
            ind.configure(background=ind_bg, cursor=cursor)

    def _on_tab_hover(self, index: int, entering: bool) -> None:
        if (
            index == self._active_tab_index
            or index in self._tab_disabled
            or self.busy
        ):
            return
        if entering:
            wrap, lbl, ind = self._tab_items[index]
            wrap.configure(background=PALETTE["surface_alt"])
            lbl.configure(background=PALETTE["surface_alt"], foreground=PALETTE["text"])
            ind.configure(background=PALETTE["surface_alt"])
        else:
            self._refresh_tab_styles()

    def _current_tab_index(self) -> int:
        return self._active_tab_index

    def update_db_indicator(self) -> None:
        section = "mysql_db" if self._current_tab_index() == 1 else "db"
        host = str(self.settings.get(section, {}).get("host", "")).strip()

        if host:
            if self.db_status_label.winfo_manager():
                self.db_status_label.pack_forget()
            return

        self.db_status_label.configure(
            text="未配置连接库",
            foreground=PALETTE["error"],
            background=PALETTE["error_bg"],
        )
        if not self.db_status_label.winfo_manager():
            self.db_status_label.pack(side="right", padx=(0, 10), pady=6)

    def _sync_action_states(self) -> None:
        if self.busy:
            return
        has_tasks = bool(self.tasks.get_children())
        has_sel = bool(self.tasks.selection())
        has_failed = any(
            self.row_status.get(item) == "failed" for item in self.tasks.get_children()
        )
        self.start_button.configure(state="normal" if has_tasks else "disabled")
        self.export_selected_button.configure(state="normal" if has_sel else "disabled")
        self.retry_failed_button.configure(state="normal" if has_failed else "disabled")
        self.delete_button.configure(state="normal" if has_sel else "disabled")
        self.clear_tasks_button.configure(state="normal" if has_tasks else "disabled")
        self.refresh_button.configure(state="normal" if has_tasks else "disabled")

        has_old = bool(self.old_orders.get_children())
        has_old_sel = bool(self.old_orders.selection())
        has_old_failed = any(
            self.old_row_status.get(item) == "failed"
            for item in self.old_orders.get_children()
        )
        self.old_start_button.configure(state="normal" if has_old else "disabled")
        self.old_export_selected_button.configure(state="normal" if has_old_sel else "disabled")
        self.old_retry_failed_button.configure(state="normal" if has_old_failed else "disabled")
        self.old_delete_button.configure(state="normal" if has_old_sel else "disabled")
        self.old_clear_button.configure(state="normal" if has_old else "disabled")
        self.old_refresh_button.configure(state="normal" if has_old else "disabled")

    def set_busy(
        self,
        busy: bool,
        status: str,
        *,
        allow_cancel: bool = False,
        active_tab: int | None = None,
        cancel_label: str = "取消导出",
    ) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        tab_idx = self._current_tab_index() if active_tab is None else active_tab
        if not busy:
            self._set_cancel_hook(None)

        # 锁定非活动标签页切换，防止并发修改或状态混乱
        if busy:
            self._tab_disabled = {idx for idx in self._tab_frames if idx != tab_idx}
        else:
            self._tab_disabled.clear()
        self._refresh_tab_styles()
        self.db_status_label.configure(cursor="" if busy else "hand2")

        self.settings_button.configure(state=state)

        # Tab 1 控件
        for widget in (
            self.start_button,
            self.export_selected_button,
            self.retry_failed_button,
            self.add_button,
            self.batch_button,
            self.delete_button,
            self.clear_tasks_button,
            self.refresh_button,
            self.change_folder_button,
            self.station_manage_button,
            self.tg_entry,
        ):
            widget.configure(state=state)
        self.station_combo.configure(state="disabled" if busy else "readonly")
        if busy and allow_cancel and tab_idx == 0:
            self.cancel_button.configure(text=cancel_label, state="normal")
        else:
            self.cancel_button.configure(text="取消导出", state="disabled")

        # Tab 2 控件
        for widget in (
            self.old_start_button,
            self.old_export_selected_button,
            self.old_retry_failed_button,
            self.old_add_button,
            self.old_batch_button,
            self.old_delete_button,
            self.old_clear_button,
            self.old_refresh_button,
            self.old_change_folder_button,
            self.old_order_entry,
        ):
            widget.configure(state=state)
        if busy and allow_cancel and tab_idx == 1:
            self.old_cancel_button.configure(text=cancel_label, state="normal")
        else:
            self.old_cancel_button.configure(text="取消导出", state="disabled")

        self.status_var.set(status)
        if not busy:
            self._sync_action_states()

    # ------------------------------------------------------------------
    # 台区采集（Tab 1）辅助与操作
    # ------------------------------------------------------------------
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

    def sort_by_column(self, column: str) -> None:
        if self.busy:
            return
        self.sort_state = self._sort_tree(
            self.tasks,
            self.row_status,
            self.column_headings,
            self.sort_state,
            column,
            numeric_cols={"user_count"},
        )

    def _show_context_menu(self, event: Any) -> None:
        if self.busy:
            return
        row_id = self.tasks.identify_row(event.y)
        if row_id and row_id not in self.tasks.selection():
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

    def persist_tasks(self) -> None:
        self.settings["tasks"] = self.tasks_list()
        self.settings["stations"] = self.station_options
        self.settings["selected_station_code"] = self.selected_station_code
        self.settings["old_orders"] = self.old_orders_list()
        try:
            save_settings(self.settings)
        except Exception as exc:
            self.log(f"配置无法保存：{exc}", level="error")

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

    def add_task(self) -> None:
        self._add_tg_codes(self.station_var.get().strip(), self.tg_var.get(), clear_entry=True)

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
            self.status_var.set("请先在“系统配置”中填写 PostgreSQL 数据库连接信息")
            self.log("未查询台区：尚未设置数据库连接。", level="warn")
            self.open_settings(0)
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

        self.cancel_event.clear()
        self._active_op_id += 1
        op_id = self._active_op_id
        self._active_op_kind = "query"
        self._active_op_tab = 0
        self.set_busy(
            True,
            f"正在验证台区（共 {len(to_query)} 个）…",
            allow_cancel=True,
            active_tab=0,
            cancel_label="取消查询",
        )
        self.log(
            f"开始验证 {len(to_query)} 个台区（{org_name}，单位 {org}）：{', '.join(to_query[:10])}{'…' if len(to_query) > 10 else ''}"
        )
        db_copy = self.settings["db"].copy()

        def worker() -> None:
            error = None
            cancelled = False
            records: dict[str, tuple[str, int] | None] = {}
            try:
                records = query_tg_summaries(
                    db_copy,
                    org,
                    to_query,
                    on_log=lambda text: self.post_ui(self.log, text),
                    on_status=lambda text: self.post_ui(self.status_var.set, text),
                    cancel_event=self.cancel_event,
                    register_cancel=self._set_cancel_hook,
                )
            except OperationCancelled:
                cancelled = True
            except Exception as exc:
                error = redact_error(
                    exc,
                    [
                        str(db_copy.get("password", "")),
                        str(self.settings.get("zip_password", "")),
                    ],
                )
            self.post_ui(
                finish_add, org, org_name, to_query, records, error, cancelled, skipped_dup
            )

        def finish_add(
            code: str,
            name: str,
            queried: list[str],
            records: dict[str, tuple[str, int] | None],
            error: str | None,
            cancelled: bool,
            dup_count: int,
        ) -> None:
            if op_id != self._active_op_id:
                return
            self.set_busy(False, "就绪", active_tab=0)
            if cancelled:
                self.status_var.set("查询已取消")
                self.log("台区查询已取消。", level="warn")
                return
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
                last_item = self._insert_tree_row(
                    self.tasks,
                    self.row_status,
                    (code, name, tg_code, tg_name, str(user_count)),
                    "pending",
                )
                added += 1
                last_added = (tg_name, user_count)
                self.log(
                    f"已添加有效台区：{tg_name}（{tg_code}），用户数 {user_count}。",
                    level="success",
                )

            if added:
                self._reapply_tree_tags(self.tasks, self.row_status)
                if last_item:
                    self.tasks.see(last_item)
                self.update_count()
                self._sync_action_states()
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

    def _open_multiline_import_dialog(
        self,
        *,
        title: str,
        hint_text: str,
        item_label: str,
        include_station: bool,
        on_submit: Callable[[str, str], None],
    ) -> None:
        if self.busy:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.configure(background=PALETTE["bg"])
        dialog.transient(self.root)
        dialog.geometry("520x440")
        dialog.minsize(460, 380)

        frame = ttk.Frame(dialog, style="Dialog.TFrame", padding=16)
        frame.pack(fill="both", expand=True)

        station_var = tk.StringVar(value=self.station_var.get())
        if include_station:
            top = ttk.Frame(frame, style="Dialog.TFrame")
            top.pack(fill="x", pady=(0, 8))
            ttk.Label(top, text="所属供电单位", style="Dialog.TLabel").pack(side="left")
            combo = ttk.Combobox(
                top,
                textvariable=station_var,
                values=[name for _code, name in self.station_options],
                state="readonly",
                width=24,
            )
            combo.pack(side="left", padx=(8, 0))

        ttk.Label(frame, text=hint_text, style="DialogMuted.TLabel").pack(
            anchor="w", pady=(0, 6)
        )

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

        count_var = tk.StringVar(value=f"已识别 0 个不重复{item_label}")

        def update_parsed_count(_event: Any = None) -> None:
            codes = parse_tg_inputs(text_box.get("1.0", "end"))
            count_var.set(f"已识别 {len(codes)} 个不重复{item_label}")

        text_box.bind("<KeyRelease>", update_parsed_count)
        text_box.bind("<<Paste>>", lambda _e: dialog.after(10, update_parsed_count))

        def load_from_file() -> None:
            file_path = filedialog.askopenfilename(
                parent=dialog,
                title=f"选择包含{item_label}的文本或 CSV 文件",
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
                messagebox.showwarning(
                    "没有有效编号", f"请粘贴或导入至少一个{item_label}。", parent=dialog
                )
                return
            chosen_station = station_var.get().strip()
            dialog.destroy()
            on_submit(chosen_station, raw)

        footer = ttk.Frame(frame, style="Dialog.TFrame")
        footer.pack(fill="x", pady=(10, 0))
        ttk.Label(footer, textvariable=count_var, style="DialogMuted.TLabel").pack(side="left")

        btns = ttk.Frame(frame, style="Dialog.TFrame")
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(
            btns, text="从文件导入…", style="Secondary.TButton", command=load_from_file
        ).pack(side="left")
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

    def open_batch_import(self) -> None:
        def _submit(chosen_station: str, raw: str) -> None:
            if chosen_station and chosen_station != self.station_var.get():
                self.station_var.set(chosen_station)
                self.on_station_selected()
            self._add_tg_codes(chosen_station, raw, clear_entry=False)

        self._open_multiline_import_dialog(
            title="批量导入台区编号",
            hint_text="可直接从 Excel 粘贴一列台区编号（支持换行、逗号、分号、空格分隔）：",
            item_label="台区编号",
            include_station=True,
            on_submit=_submit,
        )

    def refresh_tasks(self) -> None:
        if self.busy:
            return
        if not self.settings.get("db", {}).get("host"):
            self.status_var.set("请先在“系统配置”中填写 PostgreSQL 数据库连接信息")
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
        self.cancel_event.clear()
        self._active_op_id += 1
        op_id = self._active_op_id
        self._active_op_kind = "query"
        self._active_op_tab = 0
        self.set_busy(
            True,
            f"正在刷新{scope_text}台区信息（{len(pairs)} 个）…",
            allow_cancel=True,
            active_tab=0,
            cancel_label="取消查询",
        )
        self.log(f"开始刷新{scope_text} {len(pairs)} 个台区信息…")
        db_copy = self.settings["db"].copy()

        def worker() -> None:
            error = None
            cancelled = False
            records: dict[tuple[str, str], tuple[str, int] | None] = {}
            try:
                records = query_tg_summaries_batch(
                    db_copy,
                    pairs,
                    on_log=lambda text: self.post_ui(self.log, text),
                    on_status=lambda text: self.post_ui(self.status_var.set, text),
                    cancel_event=self.cancel_event,
                    register_cancel=self._set_cancel_hook,
                )
            except OperationCancelled:
                cancelled = True
            except Exception as exc:
                error = redact_error(
                    exc,
                    [
                        str(db_copy.get("password", "")),
                        str(self.settings.get("zip_password", "")),
                    ],
                )
            self.post_ui(finish_refresh, pairs, records, error, cancelled)

        def finish_refresh(
            queried_pairs: list[tuple[str, str]],
            records: dict[tuple[str, str], tuple[str, int] | None],
            error: str | None,
            cancelled: bool,
        ) -> None:
            if op_id != self._active_op_id:
                return
            self.set_busy(False, "就绪", active_tab=0)
            if cancelled:
                self.status_var.set("查询已取消")
                self.log("台区刷新查询已取消。", level="warn")
                return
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
                    self._set_tree_row_status(
                        self.tasks,
                        self.row_status,
                        item,
                        current_status,
                        updates={3: tg_name, 4: str(user_count)},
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
        self._reapply_tree_tags(self.tasks, self.row_status)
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
        self.status_var.set("已清空台区任务列表")
        self.log("已清空台区任务列表。")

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
            item for item in self.tasks.get_children() if self.row_status.get(item) == "failed"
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
            messagebox.showinfo(
                "需要配置", "请先填写 PostgreSQL 数据库连接和压缩包密码。", parent=self.root
            )
            self.open_settings(0)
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
            self._set_tree_row_status(self.tasks, self.row_status, item, "pending")
        tasks = self._items_to_tasks(target_items)
        self._active_export_total = len(tasks)

        self.cancel_event.clear()
        self._active_op_id += 1
        self._active_op_kind = "export"
        self._active_op_tab = 0
        self.set_busy(True, "正在连接 PostgreSQL 数据库…", allow_cancel=True, active_tab=0)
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
            updates: dict[int, str] = {}
            if tg_name is not None:
                updates[3] = tg_name
            if user_count is not None:
                updates[4] = str(user_count)
            self._set_tree_row_status(
                self.tasks, self.row_status, item, state, updates=updates or None
            )
            if state == "running":
                self.tasks.see(item)
            if state == "success" and updates:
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
                register_cancel=self._set_cancel_hook,
            )
            self.post_ui(self._finish_export_common, summary, 0, self.log, self.output_var)

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # 旧工单导出（Tab 2）辅助与操作
    # ------------------------------------------------------------------
    def _find_old_item_by_id(self, order_id: str) -> str | None:
        for item in self.old_orders.get_children():
            values = self.old_orders.item(item, "values")
            if str(values[0]) == order_id:
                return item
        return None

    def _items_to_old_orders(self, items: tuple[str, ...] | list[str]) -> list[dict[str, str]]:
        return [
            {
                "order_id": str(values[0]),
                "inner_trans_name": str(values[1]),
                "inner_trans_id": str(values[2]),
                "depart_name": str(values[3]),
                "order_name": str(values[4]),
            }
            for values in (self.old_orders.item(item, "values") for item in items)
        ]

    def old_orders_list(self) -> list[dict[str, str]]:
        return self._items_to_old_orders(self.old_orders.get_children())

    def update_old_count(self) -> None:
        count = len(self.old_orders.get_children())
        selected = len(self.old_orders.selection())
        text = f"共 {count} 个工单"
        if selected:
            text += f"（已选 {selected} 个）"
        self.old_count_label.configure(text=text)

    def sort_old_by_column(self, column: str) -> None:
        if self.busy:
            return
        self.old_sort_state = self._sort_tree(
            self.old_orders,
            self.old_row_status,
            self.old_column_headings,
            self.old_sort_state,
            column,
        )

    def _show_old_context_menu(self, event: Any) -> None:
        if self.busy:
            return
        row_id = self.old_orders.identify_row(event.y)
        if row_id and row_id not in self.old_orders.selection():
            self.old_orders.selection_set(row_id)
            self.old_orders.focus(row_id)
        has_selection = bool(self.old_orders.selection())
        state = "normal" if has_selection else "disabled"
        for idx in (0, 1, 3, 4, 6):
            self.old_context_menu.entryconfigure(idx, state=state)
        self.old_context_menu.entryconfigure(
            7, state="normal" if self.old_orders.get_children() else "disabled"
        )
        try:
            self.old_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.old_context_menu.grab_release()

    def _copy_selected_old_passwords(self) -> None:
        selected = self.old_orders.selection()
        if not selected:
            self.status_var.set("请先选择要复制解压密码的工单")
            return
        prefix = str(self.settings.get("old_order_zip_prefix", DEFAULT_OLD_ORDER_ZIP_PREFIX))
        lines = [f"{prefix}{self.old_orders.item(item, 'values')[0]}" for item in selected]
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(lines))
        self.status_var.set(f"已复制 {len(lines)} 条解压密码到剪贴板")

    def add_old_order(self) -> None:
        self._add_old_order_ids(self.old_order_var.get(), clear_entry=True)

    def _add_old_order_ids(self, raw_text: str, *, clear_entry: bool = False) -> None:
        if self.busy:
            return
        mysql_db = self.settings.get("mysql_db", {})
        if not mysql_db.get("host"):
            self.status_var.set("请先在“系统配置”中填写 MySQL 数据库连接信息")
            self.old_log("未查询旧工单：尚未设置 MySQL 数据库连接。", level="warn")
            self.open_settings(1)
            return

        order_ids = parse_tg_inputs(raw_text)
        if not order_ids:
            self.status_var.set("请输入工单编号")
            self.old_order_entry.focus_set()
            return

        existing = {
            str(self.old_orders.item(item, "values")[0])
            for item in self.old_orders.get_children()
        }
        to_query: list[str] = []
        skipped_dup = 0
        for order_id in order_ids:
            if order_id in existing:
                skipped_dup += 1
                self.old_log(f"工单 {order_id} 已存在，未重复添加。", level="warn")
            else:
                to_query.append(order_id)

        if not to_query:
            self.status_var.set("输入的工单均已在导出任务列表中")
            return

        self.cancel_event.clear()
        self._active_op_id += 1
        op_id = self._active_op_id
        self._active_op_kind = "query"
        self._active_op_tab = 1
        self.set_busy(
            True,
            f"正在验证旧工单（共 {len(to_query)} 个）…",
            allow_cancel=True,
            active_tab=1,
            cancel_label="取消查询",
        )
        self.old_log(
            f"开始验证 {len(to_query)} 个旧工单：{', '.join(to_query[:10])}{'…' if len(to_query) > 10 else ''}"
        )
        mysql_copy = mysql_db.copy()

        def worker() -> None:
            error = None
            cancelled = False
            records: dict[str, dict[str, str] | None] = {}
            try:
                records = query_old_order_summaries(
                    mysql_copy,
                    to_query,
                    on_log=lambda text: self.post_ui(self.old_log, text),
                    on_status=lambda text: self.post_ui(self.status_var.set, text),
                    cancel_event=self.cancel_event,
                    register_cancel=self._set_cancel_hook,
                )
            except OperationCancelled:
                cancelled = True
            except Exception as exc:
                error = redact_error(exc, [str(mysql_copy.get("password", ""))])
            self.post_ui(finish_add, to_query, records, error, cancelled, skipped_dup)

        def finish_add(
            queried: list[str],
            records: dict[str, dict[str, str] | None],
            error: str | None,
            cancelled: bool,
            dup_count: int,
        ) -> None:
            if op_id != self._active_op_id:
                return
            self.set_busy(False, "就绪", active_tab=1)
            if cancelled:
                self.status_var.set("查询已取消")
                self.old_log("旧工单查询已取消。", level="warn")
                return
            if error:
                self.status_var.set("旧工单查询失败，未添加；详情见运行记录")
                self.old_log(f"旧工单查询失败，未添加：{error}", level="error")
                return

            added = 0
            not_found: list[str] = []
            last_added_name = ""
            last_item: str | None = None
            for order_id in queried:
                rec = records.get(order_id)
                if not rec:
                    not_found.append(order_id)
                    self.old_log(f"数据库中未查到工单 {order_id}，未添加。", level="warn")
                    continue
                last_item = self._insert_tree_row(
                    self.old_orders,
                    self.old_row_status,
                    (
                        rec["order_id"],
                        rec["inner_trans_name"],
                        rec["inner_trans_id"],
                        rec["depart_name"],
                        rec["order_name"],
                    ),
                    "pending",
                )
                added += 1
                last_added_name = f"{rec['inner_trans_name']}（{rec['order_id']}）"
                self.old_log(
                    f"已添加有效工单：{rec['inner_trans_name']}（{rec['order_id']}，{rec['depart_name']}）。",
                    level="success",
                )

            if added:
                self._reapply_tree_tags(self.old_orders, self.old_row_status)
                if last_item:
                    self.old_orders.see(last_item)
                self.update_old_count()
                self._sync_action_states()
                self.persist_tasks()
                if clear_entry:
                    self.old_order_var.set("")
                    self.old_order_entry.focus_set()

            if len(queried) == 1 and added == 1:
                self.status_var.set(f"已添加工单：{last_added_name}")
            elif len(queried) == 1 and not_found:
                self.status_var.set(f"未查到工单 {not_found[0]}，未添加")
            else:
                parts = [f"新增 {added} 个"]
                if not_found:
                    parts.append(f"未查到 {len(not_found)} 个")
                if dup_count:
                    parts.append(f"跳过重复 {dup_count} 个")
                self.status_var.set("批量添加完成：" + "，".join(parts))

        threading.Thread(target=worker, daemon=True).start()

    def open_old_order_batch_import(self) -> None:
        self._open_multiline_import_dialog(
            title="批量导入旧工单编号",
            hint_text="可直接从 Excel 粘贴一列工单编号（支持换行、逗号、分号、空格分隔）：",
            item_label="工单编号",
            include_station=False,
            on_submit=lambda _station, raw: self._add_old_order_ids(raw, clear_entry=False),
        )

    def refresh_old_orders(self) -> None:
        if self.busy:
            return
        mysql_db = self.settings.get("mysql_db", {})
        if not mysql_db.get("host"):
            self.status_var.set("请先在“系统配置”中填写 MySQL 数据库连接信息")
            self.old_log("未刷新旧工单信息：尚未设置 MySQL 数据库连接。", level="warn")
            return
        target_items = list(self.old_orders.selection()) or list(self.old_orders.get_children())
        if not target_items:
            return

        order_ids = [str(self.old_orders.item(item, "values")[0]) for item in target_items]
        item_by_id = dict(zip(order_ids, target_items))

        scope_text = "所选" if self.old_orders.selection() else "全部"
        self.cancel_event.clear()
        self._active_op_id += 1
        op_id = self._active_op_id
        self._active_op_kind = "query"
        self._active_op_tab = 1
        self.set_busy(
            True,
            f"正在刷新{scope_text}旧工单信息（{len(order_ids)} 个）…",
            allow_cancel=True,
            active_tab=1,
            cancel_label="取消查询",
        )
        self.old_log(f"开始刷新{scope_text} {len(order_ids)} 个旧工单信息…")
        mysql_copy = mysql_db.copy()

        def worker() -> None:
            error = None
            cancelled = False
            records: dict[str, dict[str, str] | None] = {}
            try:
                records = query_old_order_summaries(
                    mysql_copy,
                    order_ids,
                    on_log=lambda text: self.post_ui(self.old_log, text),
                    on_status=lambda text: self.post_ui(self.status_var.set, text),
                    cancel_event=self.cancel_event,
                    register_cancel=self._set_cancel_hook,
                )
            except OperationCancelled:
                cancelled = True
            except Exception as exc:
                error = redact_error(exc, [str(mysql_copy.get("password", ""))])
            self.post_ui(finish_refresh, order_ids, records, error, cancelled)

        def finish_refresh(
            queried_ids: list[str],
            records: dict[str, dict[str, str] | None],
            error: str | None,
            cancelled: bool,
        ) -> None:
            if op_id != self._active_op_id:
                return
            self.set_busy(False, "就绪", active_tab=1)
            if cancelled:
                self.status_var.set("查询已取消")
                self.old_log("旧工单刷新查询已取消。", level="warn")
                return
            if error:
                self.status_var.set("刷新旧工单失败；详情见运行记录")
                self.old_log(f"刷新旧工单信息失败：{error}", level="error")
                return

            updated = 0
            missing = 0
            for order_id in queried_ids:
                item = item_by_id.get(order_id)
                if not item or not self.old_orders.exists(item):
                    continue
                rec = records.get(order_id)
                if rec:
                    current_status = self.old_row_status.get(item, "pending")
                    self._set_tree_row_status(
                        self.old_orders,
                        self.old_row_status,
                        item,
                        current_status,
                        updates={
                            1: rec["inner_trans_name"],
                            2: rec["inner_trans_id"],
                            3: rec["depart_name"],
                            4: rec["order_name"],
                        },
                    )
                    updated += 1
                else:
                    missing += 1
                    self.old_log(f"刷新时未查到工单 {order_id}。", level="warn")

            self.update_old_count()
            self.persist_tasks()
            msg = f"已刷新 {updated} 个旧工单信息"
            if missing:
                msg += f"，未查到 {missing} 个"
            self.status_var.set(msg)
            self.old_log(msg + "。", level="success" if updated else "warn")

        threading.Thread(target=worker, daemon=True).start()

    def delete_old_order(self) -> None:
        if self.busy:
            return
        selected = self.old_orders.selection()
        if not selected:
            messagebox.showinfo("删除工单", "请先选择要删除的旧工单。", parent=self.root)
            return
        for item in selected:
            self.old_row_status.pop(item, None)
            self.old_orders.delete(item)
        self._reapply_tree_tags(self.old_orders, self.old_row_status)
        self.update_old_count()
        self._sync_action_states()
        self.persist_tasks()
        self.status_var.set(f"已删除 {len(selected)} 个旧工单任务")

    def clear_all_old_orders(self) -> None:
        if self.busy:
            return
        children = self.old_orders.get_children()
        if not children:
            return
        if not messagebox.askyesno(
            "清空旧工单列表",
            f"确定要清空全部 {len(children)} 个旧工单任务吗？",
            parent=self.root,
        ):
            return
        for item in children:
            self.old_row_status.pop(item, None)
            self.old_orders.delete(item)
        self.update_old_count()
        self._sync_action_states()
        self.persist_tasks()
        self.status_var.set("已清空旧工单任务列表")
        self.old_log("已清空旧工单任务列表。")

    def start_old_export(self) -> None:
        self._run_old_export(list(self.old_orders.get_children()))

    def start_old_export_selected(self) -> None:
        selected = list(self.old_orders.selection())
        if not selected:
            messagebox.showinfo("仅导出所选", "请先在列表中选择要导出的旧工单。", parent=self.root)
            return
        self._run_old_export(selected)

    def retry_failed_old_orders(self) -> None:
        failed_items = [
            item
            for item in self.old_orders.get_children()
            if self.old_row_status.get(item) == "failed"
        ]
        if not failed_items:
            self.status_var.set("当前没有失败的旧工单需要重试")
            return
        self._run_old_export(failed_items)

    def _run_old_export(self, target_items: list[str]) -> None:
        if self.busy:
            return
        if not target_items:
            messagebox.showwarning("没有任务", "请至少添加一个旧工单。", parent=self.root)
            return
        mysql_db = self.settings.get("mysql_db", {})
        if not mysql_db.get("host"):
            messagebox.showinfo("需要配置", "请先填写 MySQL 数据库连接信息。", parent=self.root)
            self.open_settings(1)
            return
        output = self.old_output_var.get().strip()
        if not output:
            messagebox.showwarning("请选择文件夹", "请先选择旧工单导出文件夹。", parent=self.root)
            return
        try:
            Path(output).mkdir(parents=True, exist_ok=True)
            self.settings["old_order_output_dir"] = output
            save_settings(self.settings)
        except Exception as exc:
            messagebox.showerror("无法使用此文件夹", str(exc), parent=self.root)
            return

        for item in target_items:
            self._set_tree_row_status(self.old_orders, self.old_row_status, item, "pending")
        orders = self._items_to_old_orders(target_items)
        self._active_old_export_total = len(orders)

        self.cancel_event.clear()
        self._active_op_id += 1
        self._active_op_kind = "export"
        self._active_op_tab = 1
        self.set_busy(True, "正在连接 MySQL 数据库…", allow_cancel=True, active_tab=1)
        self.old_progress.configure(maximum=len(orders), value=0)
        self.old_progress_text_var.set(f"0 / {len(orders)}")
        self.old_log(f"开始处理 {len(orders)} 个旧工单，导出位置：{output}")

        mysql_copy = mysql_db.copy()
        zip_prefix = str(self.settings.get("old_order_zip_prefix", DEFAULT_OLD_ORDER_ZIP_PREFIX))

        def handle_progress(val: int) -> None:
            self.old_progress.configure(value=val)
            self.old_progress_text_var.set(f"{val} / {self._active_old_export_total}")

        def handle_task_update(
            order: dict[str, str],
            state: str,
            meta: dict[str, str] | None,
        ) -> None:
            item = self._find_old_item_by_id(order["order_id"])
            if not item:
                return
            updates: dict[int, str] | None = None
            if meta:
                updates = {
                    1: meta["inner_trans_name"],
                    2: meta["inner_trans_id"],
                    3: meta["depart_name"],
                    4: meta["order_name"],
                }
            self._set_tree_row_status(
                self.old_orders, self.old_row_status, item, state, updates=updates
            )
            if state == "running":
                self.old_orders.see(item)

        def worker() -> None:
            summary = export_old_orders(
                mysql_copy,
                orders,
                output,
                zip_prefix=zip_prefix,
                on_status=lambda text: self.post_ui(self.status_var.set, text),
                on_log=lambda text: self.post_ui(self.old_log, text),
                on_progress=lambda val: self.post_ui(handle_progress, val),
                on_task_update=lambda order, state, meta: self.post_ui(
                    handle_task_update, order, state, meta
                ),
                cancel_event=self.cancel_event,
                register_cancel=self._set_cancel_hook,
            )
            self.post_ui(
                self._finish_export_common, summary, 1, self.old_log, self.old_output_var
            )

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # 共用导出取消 / 结束 / 目录选择与打开
    # ------------------------------------------------------------------
    def cancel_export(self) -> None:
        if self.busy and not self.cancel_event.is_set():
            self.cancel_event.set()
            self.cancel_button.configure(state="disabled")
            self.old_cancel_button.configure(state="disabled")
            self._trigger_cancel_hook()
            if self._active_op_kind == "query":
                self.status_var.set("正在取消查询…")
                msg = "已请求取消查询，正在中止数据库请求…"
                target_tab = self._active_op_tab
                if target_tab == 1:
                    self.old_log(msg, level="warn")
                else:
                    self.log(msg, level="warn")

                cancel_op_id = self._active_op_id

                def _force_unlock() -> None:
                    if self.busy and self._active_op_id == cancel_op_id:
                        self._active_op_id += 1
                        self.set_busy(
                            False,
                            "已强制取消（后台连接超时未响应）",
                            active_tab=target_tab,
                        )
                        warn_msg = (
                            f"后台数据库连接超过 3 秒仍未响应，已强制解除界面锁定；排查日志见：{log_file_path()}"
                        )
                        if target_tab == 1:
                            self.old_log(warn_msg, level="warn")
                        else:
                            self.log(warn_msg, level="warn")

                self.root.after(3000, _force_unlock)
            else:
                self.status_var.set("正在取消…")
                msg = "已请求取消导出，等待当前任务处理完成…"
                if self._current_tab_index() == 1:
                    self.old_log(msg, level="warn")
                else:
                    self.log(msg, level="warn")

    def _finish_export_common(
        self,
        summary: ExportSummary,
        active_tab: int,
        log_fn: Callable[..., None],
        output_var: tk.StringVar,
    ) -> None:
        if summary.cancelled:
            status = f"已取消：成功 {summary.succeeded}，失败 {summary.failed}"
        else:
            status = f"完成：成功 {summary.succeeded}，失败 {summary.failed}"
        self.set_busy(False, status, active_tab=active_tab)
        self.persist_tasks()
        level = "warn" if (summary.cancelled or summary.failed) else "success"
        log_fn(f"本次任务结束：成功 {summary.succeeded}，失败 {summary.failed}。", level=level)

        if summary.cancelled:
            if summary.succeeded > 0:
                if messagebox.askyesno(
                    "已取消导出",
                    f"已完成导出 {summary.succeeded} 个，失败 {summary.failed} 个。\n\n是否打开导出文件夹？",
                    parent=self.root,
                ):
                    self.open_output_folder(output_var)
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
                    self.open_output_folder(output_var)
            else:
                messagebox.showwarning(
                    "导出失败",
                    f"全部 {summary.failed} 个导出失败，请查看运行记录。",
                    parent=self.root,
                )
        else:
            if messagebox.askyesno(
                "导出完成",
                f"已成功导出 {summary.succeeded} 个。\n\n是否立即打开导出文件夹？",
                parent=self.root,
            ):
                self.open_output_folder(output_var)

    def _choose_folder(
        self,
        target_var: tk.StringVar,
        settings_key: str,
        log_fn: Callable[..., None],
        label: str,
    ) -> None:
        if self.busy:
            return
        chosen = filedialog.askdirectory(
            parent=self.root,
            title=f"选择{label}",
            initialdir=target_var.get() or str(Path.home()),
        )
        if not chosen:
            return
        target_var.set(chosen)
        self.settings[settings_key] = chosen
        try:
            save_settings(self.settings)
        except Exception as exc:
            log_fn(f"{label}无法保存：{exc}", level="error")
        self.status_var.set(f"已更改{label}：{chosen}")
        log_fn(f"{label}已更改为：{chosen}")

    def open_output_folder(self, target_var: tk.StringVar | None = None) -> None:
        var = target_var or self.output_var
        output = var.get().strip()
        if not output:
            self.status_var.set("请先选择导出文件夹")
            return
        try:
            Path(output).mkdir(parents=True, exist_ok=True)
            os.startfile(output)
        except Exception as exc:
            messagebox.showerror("无法打开导出文件夹", str(exc), parent=self.root)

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
                self.selected_station_code = (
                    self.station_options[0][0] if self.station_options else ""
                )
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
    # 双标签页系统配置弹窗
    # ------------------------------------------------------------------
    def open_settings(self, initial_tab: int | None = None) -> None:
        if self.busy:
            return
        target_tab = self._current_tab_index() if initial_tab is None else initial_tab

        dialog = tk.Toplevel(self.root)
        dialog.title("系统配置")
        dialog.configure(background=PALETTE["bg"])
        dialog.transient(self.root)
        dialog.resizable(False, False)

        cfg_topbar_wrap = tk.Frame(dialog, background=PALETTE["surface"])
        cfg_topbar_wrap.pack(side="top", fill="x")
        cfg_tabs = tk.Frame(cfg_topbar_wrap, background=PALETTE["surface"])
        cfg_tabs.pack(fill="x", padx=16)

        cfg_active_tab = [0]
        cfg_tab_items: dict[int, tuple[tk.Frame, tk.Label, tk.Frame]] = {}

        for idx, title in ((0, "台区采集 · PostgreSQL"), (1, "旧工单 · MySQL")):
            tab_wrap = tk.Frame(cfg_tabs, background=PALETTE["surface"], cursor="hand2")
            tab_wrap.pack(side="left", padx=(0, 4), fill="y")

            indicator = tk.Frame(tab_wrap, height=3, background=PALETTE["surface"])
            indicator.pack(side="bottom", fill="x")

            tab_label = tk.Label(
                tab_wrap,
                text=title,
                font=("Microsoft YaHei UI", 10, "bold"),
                background=PALETTE["surface"],
                foreground=PALETTE["text_muted"],
                padx=14,
                pady=10,
                cursor="hand2",
            )
            tab_label.pack(side="top", fill="both", expand=True)

            cfg_tab_items[idx] = (tab_wrap, tab_label, indicator)

        tk.Frame(cfg_topbar_wrap, height=1, background=PALETTE["border"]).pack(fill="x")

        outer = ttk.Frame(dialog, style="Dialog.TFrame", padding=16)
        outer.pack(side="top", fill="both", expand=True)

        cfg_body = ttk.Frame(outer, style="Dialog.TFrame")
        cfg_body.pack(fill="both", expand=True)
        cfg_body.columnconfigure(0, weight=1)
        cfg_body.rowconfigure(0, weight=1)

        # --- Tab 1: PostgreSQL ---
        pg_border, pg_card = _make_card(cfg_body, padding=(16, 14))
        pg_border.grid(row=0, column=0, sticky="nsew")
        pg_card.columnconfigure(1, weight=1)

        current_pg = self.settings.get("db", {})
        pg_fields = [
            ("数据库地址", "host", current_pg.get("host", ""), False),
            ("端口", "port", str(current_pg.get("port", "5432")), False),
            ("数据库名称", "database", current_pg.get("database", ""), False),
            ("用户名", "user", current_pg.get("user", ""), False),
            ("数据库密码", "password", current_pg.get("password", ""), True),
        ]
        pg_vars: dict[str, tk.StringVar] = {}
        pg_entries: dict[str, ttk.Entry] = {}
        pg_secrets: list[ttk.Entry] = []

        for row, (label, key, value, secret) in enumerate(pg_fields):
            ttk.Label(pg_card, text=label).grid(row=row, column=0, sticky="w", pady=5)
            var = tk.StringVar(value=value)
            pg_vars[key] = var
            entry = ttk.Entry(pg_card, textvariable=var, width=36, show="*" if secret else "")
            entry.grid(row=row, column=1, padx=(12, 0), pady=5, sticky="ew")
            pg_entries[key] = entry
            if secret:
                pg_secrets.append(entry)

        ttk.Label(pg_card, text="压缩包密码").grid(row=5, column=0, sticky="w", pady=5)
        zip_var = tk.StringVar(value=self.settings.get("zip_password", ""))
        zip_entry = ttk.Entry(pg_card, textvariable=zip_var, width=36, show="*")
        zip_entry.grid(row=5, column=1, padx=(12, 0), pady=5, sticky="ew")
        pg_secrets.append(zip_entry)

        show_pg_pw = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            pg_card,
            text="显示数据库密码与压缩包密码",
            variable=show_pg_pw,
            style="Card.TCheckbutton",
            command=lambda: [
                w.configure(show="" if show_pg_pw.get() else "*") for w in pg_secrets
            ],
        ).grid(row=6, column=1, sticky="w", padx=(12, 0), pady=(2, 6))

        ttk.Label(pg_card, text="导出文件夹").grid(row=7, column=0, sticky="w", pady=5)
        pg_out_var = tk.StringVar(value=self.output_var.get())
        pg_out_row = ttk.Frame(pg_card, style="Card.TFrame")
        pg_out_row.grid(row=7, column=1, sticky="ew", padx=(12, 0), pady=5)
        ttk.Entry(pg_out_row, textvariable=pg_out_var, width=28).pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(
            pg_out_row,
            text="浏览…",
            style="Tool.TButton",
            command=lambda: self._browse_into(dialog, pg_out_var),
        ).pack(side="left", padx=(8, 0))

        pg_test_btn = ttk.Button(pg_card, text="测试 PostgreSQL 连接", style="Secondary.TButton")
        pg_test_btn.grid(row=8, column=1, sticky="e", padx=(12, 0), pady=(10, 0))

        # --- Tab 2: MySQL ---
        my_border, my_card = _make_card(cfg_body, padding=(16, 14))
        my_border.grid(row=0, column=0, sticky="nsew")
        my_card.columnconfigure(1, weight=1)

        current_my = self.settings.get("mysql_db", {})
        my_fields = [
            ("MySQL 地址", "host", current_my.get("host", ""), False),
            ("端口", "port", str(current_my.get("port", "3306")), False),
            ("数据库名称", "database", current_my.get("database", ""), False),
            ("用户名", "user", current_my.get("user", ""), False),
            ("数据库密码", "password", current_my.get("password", ""), True),
        ]
        my_vars: dict[str, tk.StringVar] = {}
        my_entries: dict[str, ttk.Entry] = {}
        my_secrets: list[ttk.Entry] = []

        for row, (label, key, value, secret) in enumerate(my_fields):
            ttk.Label(my_card, text=label).grid(row=row, column=0, sticky="w", pady=5)
            var = tk.StringVar(value=value)
            my_vars[key] = var
            entry = ttk.Entry(my_card, textvariable=var, width=36, show="*" if secret else "")
            entry.grid(row=row, column=1, padx=(12, 0), pady=5, sticky="ew")
            my_entries[key] = entry
            if secret:
                my_secrets.append(entry)

        ttk.Label(my_card, text="解压密码前缀").grid(row=5, column=0, sticky="w", pady=5)
        prefix_var = tk.StringVar(
            value=self.settings.get("old_order_zip_prefix", DEFAULT_OLD_ORDER_ZIP_PREFIX)
        )
        prefix_row = ttk.Frame(my_card, style="Card.TFrame")
        prefix_row.grid(row=5, column=1, sticky="ew", padx=(12, 0), pady=5)
        ttk.Entry(prefix_row, textvariable=prefix_var, width=14).pack(side="left")
        ttk.Label(prefix_row, text="最终密码 = 前缀 + 工单号", style="Muted.TLabel").pack(
            side="left", padx=(8, 0)
        )

        show_my_pw = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            my_card,
            text="显示 MySQL 密码",
            variable=show_my_pw,
            style="Card.TCheckbutton",
            command=lambda: [
                w.configure(show="" if show_my_pw.get() else "*") for w in my_secrets
            ],
        ).grid(row=6, column=1, sticky="w", padx=(12, 0), pady=(2, 6))

        ttk.Label(my_card, text="导出文件夹").grid(row=7, column=0, sticky="w", pady=5)
        my_out_var = tk.StringVar(value=self.old_output_var.get())
        my_out_row = ttk.Frame(my_card, style="Card.TFrame")
        my_out_row.grid(row=7, column=1, sticky="ew", padx=(12, 0), pady=5)
        ttk.Entry(my_out_row, textvariable=my_out_var, width=28).pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(
            my_out_row,
            text="浏览…",
            style="Tool.TButton",
            command=lambda: self._browse_into(dialog, my_out_var),
        ).pack(side="left", padx=(8, 0))

        my_test_btn = ttk.Button(my_card, text="测试 MySQL 连接", style="Secondary.TButton")
        my_test_btn.grid(row=8, column=1, sticky="e", padx=(12, 0), pady=(10, 0))

        ttk.Label(
            outer,
            text="所有连接信息与密码均保存在当前 Windows 用户下，并由系统 DPAPI 加密。",
            style="DialogMuted.TLabel",
        ).pack(anchor="w", pady=(10, 0))

        buttons = ttk.Frame(outer, style="Dialog.TFrame")
        buttons.pack(fill="x", pady=(12, 0))
        save_button = ttk.Button(buttons, text="保存配置", style="Primary.TButton")
        save_button.pack(side="right")
        ttk.Button(buttons, text="取消", style="Secondary.TButton", command=dialog.destroy).pack(
            side="right", padx=(0, 8)
        )

        cfg_pages = {0: pg_border, 1: my_border}

        def refresh_cfg_tab_styles() -> None:
            for idx, (wrap, lbl, ind) in cfg_tab_items.items():
                if idx == cfg_active_tab[0]:
                    fg = PALETTE["primary"]
                    ind_bg = PALETTE["primary"]
                else:
                    fg = PALETTE["text_muted"]
                    ind_bg = PALETTE["surface"]
                wrap.configure(background=PALETTE["surface"])
                lbl.configure(background=PALETTE["surface"], foreground=fg)
                ind.configure(background=ind_bg)

        def select_cfg_tab(index: int) -> None:
            if index not in cfg_pages:
                return
            cfg_active_tab[0] = index
            cfg_pages[index].tkraise()
            refresh_cfg_tab_styles()

        def on_cfg_tab_hover(index: int, entering: bool) -> None:
            if index == cfg_active_tab[0]:
                return
            if entering:
                wrap, lbl, ind = cfg_tab_items[index]
                wrap.configure(background=PALETTE["surface_alt"])
                lbl.configure(background=PALETTE["surface_alt"], foreground=PALETTE["text"])
                ind.configure(background=PALETTE["surface_alt"])
            else:
                refresh_cfg_tab_styles()

        for idx, (wrap, lbl, ind) in cfg_tab_items.items():
            for widget in (wrap, lbl, ind):
                widget.bind("<Button-1>", lambda _e, i=idx: select_cfg_tab(i))
            for widget in (wrap, lbl):
                widget.bind("<Enter>", lambda _e, i=idx: on_cfg_tab_hover(i, True))
                widget.bind("<Leave>", lambda _e, i=idx: on_cfg_tab_hover(i, False))

        def _collect_db_section(
            vars_map: dict[str, tk.StringVar],
            label: str,
            *,
            allow_blank: bool,
            default_port: str,
        ) -> dict[str, Any] | None:
            host = vars_map["host"].get().strip()
            database = vars_map["database"].get().strip()
            user = vars_map["user"].get().strip()
            password = vars_map["password"].get()
            port_str = vars_map["port"].get().strip()

            if allow_blank and not any((host, database, user, password)):
                return None

            try:
                port = int(port_str or default_port)
            except ValueError:
                raise ValueError(f"{label}端口必须是数字。")
            if not all((host, database, user, password)):
                raise ValueError(f"请填写完整的 {label} 数据库连接信息。")
            return {
                "host": host,
                "port": port,
                "database": database,
                "user": user,
                "password": password,
            }

        def _test_db_worker(
            btn: ttk.Button,
            idle_text: str,
            db_data: dict[str, Any],
            test_fn: Callable[..., None],
        ) -> None:
            btn.configure(state="disabled", text="测试中…")

            def worker() -> None:
                error = None
                try:
                    test_fn(db_data, timeout=10)
                except Exception as exc:
                    error = redact_error(
                        exc,
                        [
                            str(db_data.get("password", "")),
                            zip_var.get(),
                        ],
                    )

                def finish() -> None:
                    if not dialog.winfo_exists():
                        return
                    btn.configure(state="normal", text=idle_text)
                    if error:
                        messagebox.showerror("连接失败", error, parent=dialog)
                    else:
                        messagebox.showinfo("连接成功", "数据库连接正常。", parent=dialog)

                self.post_ui(finish)

            threading.Thread(target=worker, daemon=True).start()

        def test_pg() -> None:
            try:
                db = _collect_db_section(
                    pg_vars, "PostgreSQL", allow_blank=False, default_port="5432"
                )
            except ValueError as exc:
                select_cfg_tab(0)
                messagebox.showwarning("PostgreSQL 信息不完整", str(exc), parent=dialog)
                return
            assert db is not None
            _test_db_worker(pg_test_btn, "测试 PostgreSQL 连接", db, test_db_connection)

        def test_mysql() -> None:
            try:
                db = _collect_db_section(
                    my_vars, "MySQL", allow_blank=False, default_port="3306"
                )
            except ValueError as exc:
                select_cfg_tab(1)
                messagebox.showwarning("MySQL 信息不完整", str(exc), parent=dialog)
                return
            assert db is not None
            _test_db_worker(my_test_btn, "测试 MySQL 连接", db, test_mysql_connection)

        def save() -> None:
            try:
                pg_db = _collect_db_section(
                    pg_vars, "PostgreSQL", allow_blank=True, default_port="5432"
                )
            except ValueError as exc:
                select_cfg_tab(0)
                messagebox.showerror("配置有误", str(exc), parent=dialog)
                return

            try:
                my_db = _collect_db_section(
                    my_vars, "MySQL", allow_blank=True, default_port="3306"
                )
            except ValueError as exc:
                select_cfg_tab(1)
                messagebox.showerror("配置有误", str(exc), parent=dialog)
                return

            if pg_db is None and my_db is None:
                messagebox.showwarning(
                    "请先填写配置",
                    "请至少完整填写 PostgreSQL 或 MySQL 其中一项数据库连接信息。",
                    parent=dialog,
                )
                return

            if pg_db is not None and not zip_var.get():
                select_cfg_tab(0)
                messagebox.showwarning("配置不完整", "请填写台区采集的压缩包密码。", parent=dialog)
                return
            if not pg_out_var.get().strip():
                select_cfg_tab(0)
                messagebox.showwarning("配置不完整", "请选择台区采集导出文件夹。", parent=dialog)
                return
            if not my_out_var.get().strip():
                select_cfg_tab(1)
                messagebox.showwarning("配置不完整", "请选择旧工单导出文件夹。", parent=dialog)
                return

            try:
                if pg_db is not None:
                    self.settings["db"] = pg_db
                else:
                    self.settings.pop("db", None)
                self.settings["zip_password"] = zip_var.get()
                self.output_var.set(pg_out_var.get().strip())
                self.settings["output_dir"] = self.output_var.get()

                if my_db is not None:
                    self.settings["mysql_db"] = my_db
                else:
                    self.settings.pop("mysql_db", None)
                self.settings["old_order_zip_prefix"] = (
                    prefix_var.get() or DEFAULT_OLD_ORDER_ZIP_PREFIX
                )
                self.old_output_var.set(my_out_var.get().strip())
                self.settings["old_order_output_dir"] = self.old_output_var.get()

                self.settings["tasks"] = self.tasks_list()
                self.settings["stations"] = self.station_options
                self.settings["selected_station_code"] = self.selected_station_code
                self.settings["old_orders"] = self.old_orders_list()
                save_settings(self.settings)
            except (OSError, RuntimeError) as exc:
                messagebox.showerror("保存失败", str(exc), parent=dialog)
                return

            self.update_db_indicator()
            self.status_var.set("系统配置已保存")
            self.log("系统配置已保存到本机。", level="success")
            self.old_log("系统配置已保存到本机。", level="success")
            dialog.destroy()

        pg_test_btn.configure(command=test_pg)
        my_test_btn.configure(command=test_mysql)
        save_button.configure(command=save)
        dialog.bind("<Escape>", lambda _e: dialog.destroy())
        dialog.bind("<Return>", lambda _e: save())

        select_cfg_tab(1 if target_tab == 1 else 0)
        center_window(dialog, self.root)
        dialog.grab_set()

        focus_vars, focus_entries = (
            (my_vars, my_entries) if target_tab == 1 else (pg_vars, pg_entries)
        )
        for key in ("host", "port", "database", "user", "password"):
            if not focus_vars[key].get().strip():
                focus_entries[key].focus_set()
                break
        else:
            focus_entries["host"].focus_set()

    @staticmethod
    def _browse_into(parent: tk.Misc, target_var: tk.StringVar) -> None:
        chosen = filedialog.askdirectory(
            parent=parent,
            initialdir=target_var.get() or str(Path.home()),
        )
        if chosen:
            target_var.set(chosen)

    def close(self) -> None:
        if self.busy:
            if not messagebox.askyesno(
                "任务进行中",
                "当前仍有数据库操作正在进行，强制退出将立即中止当前操作。\n\n确定要强制退出吗？",
                icon="warning",
                parent=self.root,
            ):
                return
            self.cancel_event.set()
            self._trigger_cancel_hook()
            append_diagnostic_log("SYS", "WARN", "用户在数据库操作进行中强制退出工具")
            self.root.destroy()
            return
        if not messagebox.askyesno(
            "确认退出",
            f"确定要退出{APP_NAME}吗？",
            parent=self.root,
        ):
            return
        self.root.destroy()

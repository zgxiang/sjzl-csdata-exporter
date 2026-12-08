"""应用启动入口与 Windows HiDPI 适配。"""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from tkinter import messagebox


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main() -> None:
    _enable_dpi_awareness()
    try:
        from .ui import ExportApp
    except ImportError as exc:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "缺少依赖",
            f"运行环境缺少必要依赖，请使用打包版或安装 requirements.txt。\n\n详情：{exc}",
        )
        root.destroy()
        raise SystemExit(1) from exc

    root = tk.Tk()
    ExportApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()

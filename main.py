"""项目根入口（供直接运行 `python main.py` 及 PyInstaller 打包使用）。"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from sjzl_csdata_exporter.app import main  # noqa: E402


if __name__ == "__main__":
    main()

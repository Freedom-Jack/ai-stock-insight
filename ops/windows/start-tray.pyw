"""Windows Startup shortcut target. Runs under the base pythonw.exe with -I."""

import ctypes
import site
import sys
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[2]
    # The uv pythonw shim can open a console. Load this checkout's packages
    # directly, including the pywin32 bootstrap in its .pth file.
    packages = root / ".venv" / "Lib" / "site-packages"
    if not packages.is_dir():
        raise FileNotFoundError("Missing virtual environment")
    site.addsitedir(str(packages))
    sys.path.insert(0, str(root))
    from ops.windows.tray import run
    run()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(
            None, f"托盘启动失败或监控意外停止（{type(exc).__name__}）。\n"
            "请在项目目录运行 Start-StockInsight.cmd 查看具体错误。",
            "Stock Insight", 0x10,
        )
        raise SystemExit(1)

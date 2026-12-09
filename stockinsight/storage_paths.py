"""Locate the per-user desktop data independently of the source checkout."""

import os
from pathlib import Path


def configured_project_root():
    shared = os.environ.get("DEV_DATA_ROOT")
    if shared is None and os.name == "nt":
        # Desktop applications already running when the setting was saved may
        # still launch plugin processes with their old environment.
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                shared, _ = winreg.QueryValueEx(key, "DEV_DATA_ROOT")
        except FileNotFoundError:
            pass
    if not shared:
        return None

    root = Path(shared)
    if not root.is_absolute():
        raise ValueError("DEV_DATA_ROOT must be an absolute directory.")
    from .backup import _local_path

    return _local_path(root / "projects" / "ai-stock-insight")


def desktop_root():
    return configured_project_root() or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "StockInsight"

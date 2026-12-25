"""Run unittest with isolated temporary files and a disposable default service workspace."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from stockinsight import config


def main():
    base = os.environ.get("DEV_DATA_ROOT")
    parent = None
    if base:
        root = Path(base).expanduser()
        if not root.is_absolute() or not root.is_dir():
            raise SystemExit("DEV_DATA_ROOT is unavailable")
        parent = config.ensure_workspace(root / "cache/ai-stock-insight/tests")
    elif os.name == "nt":
        raise SystemExit("Set DEV_DATA_ROOT to an available drive before running isolated Windows tests.")
    with tempfile.TemporaryDirectory(dir=parent, prefix="stockinsight-") as tmp:
        env = dict(os.environ, TEMP=tmp, TMP=tmp, TMPDIR=tmp,
                   STOCKINSIGHT_DATA_DIR=str(Path(tmp) / "workspace"), PYTHONDONTWRITEBYTECODE="1")
        args = sys.argv[1:] or ["discover", "-s", "tests", "-q"]
        return subprocess.call([sys.executable, "-B", "-m", "unittest", *args], env=env,
                               cwd=Path(__file__).resolve().parents[1])


if __name__ == "__main__":
    raise SystemExit(main())

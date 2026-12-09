"""Identify the application loaded by a desktop process, independently of research data."""

import hashlib
import json
import threading
import time
import tomllib
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


def installed_build(root=PROJECT):
    marker = root / "desktop-release.json"
    if marker.is_file():
        version = json.loads(marker.read_text(encoding="utf-8"))["version"]
        return {"version": version, "build": "msix-" + version, "channel": "Windows App Installer"}
    files = [root / "pyproject.toml", root / "uv.lock"]
    for package in ("stockinsight", "stockwatch"):
        base = root / package
        files.extend(base.glob("**/*.py"))
        if package == "stockinsight":
            files.extend((base / "templates").glob("**/*.*"))
            files.append(base / "stock-insight.ico")
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    return {
        "version": version,
        "build": digest.hexdigest(),
        "channel": "Local development",
        "dependencies": hashlib.sha256((root / "uv.lock").read_bytes()).hexdigest(),
    }


class Updates:
    def __init__(self, read_build=installed_build):
        self.read_build = read_build
        self.running = read_build()
        self.installed = self.running
        self.checked = time.monotonic()
        self.lock = threading.Lock()

    def status(self, *, force=False):
        with self.lock:
            if force or time.monotonic() - self.checked >= 15:
                try:
                    self.installed = self.read_build()
                except (OSError, KeyError, ValueError):
                    # Editors and installers can briefly leave an incomplete set of files.
                    self.checked = time.monotonic()
                    return {"running": self.running, "available": False, "checking": True}
                self.checked = time.monotonic()
            return {
                "running": self.running,
                "installed": self.installed,
                "available": self.installed != self.running,
            }


def check_startup():
    from importlib import import_module

    from jinja2 import Environment

    for module in ("stockinsight.desktop_host", "stockinsight.web"):
        import_module(module)

    for base in (PROJECT / "stockinsight", PROJECT / "stockwatch"):
        for source in base.rglob("*.py"):
            compile(source.read_bytes(), str(source), "exec")
    for template in (PROJECT / "stockinsight" / "templates").glob("*.html"):
        Environment().parse(template.read_text(encoding="utf-8"))
    installed_build()


if __name__ == "__main__":
    check_startup()

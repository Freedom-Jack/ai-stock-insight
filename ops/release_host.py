"""A fixed, external launcher for one active service or an update-only standby."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime, timedelta

if __package__:
    from . import release_source
else:  # python -I /path/to/release_host.py
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import release_source

CONTRACT = 1
SLOT = re.compile(r"stock-insight-[0-9]+-[0-9a-f]{12}-[a-z0-9_]{8}")
HIDDEN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def lock_root(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (root / "host.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise RuntimeError("Another host owns the release directory.") from None
    return lock


def interpreter(app):
    return str(app / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))


class Host:
    def __init__(self, args):
        self.args = args
        self.root = args.root
        self.file = self.root / "state.json"
        self.state = json.loads(self.file.read_text("utf-8")) if self.file.exists() else {}
        self.child = None
        self.done = threading.Event()
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
            ("UV_", "PYTHON", "VIRTUAL_ENV", "STOCKINSIGHT_RELEASE_", "GITHUB_", "GH_"))}
        self.build_env = {k: v for k, v in self.env.items() if not k.upper().startswith(
            ("STOCKINSIGHT_", "WEALTHFOLIO_", "ALPACA_", "APCA_", "DEV_DATA_ROOT"))}
        if args.role == "active":
            self.env.update(STOCKINSIGHT_DATA_DIR=str(args.workspace),
                            STOCKINSIGHT_RELEASE_STATE=str(self.file))
            if args.tray:
                self.env.setdefault("STOCKINSIGHT_TUNNEL_CLIENT", str(self.root / "tunnel-client.exe"))
        else:
            self.env = self.build_env

    def save(self, phase, **fields):
        state = {**self.state, "phase": phase, "role": self.args.role, "error": None, **fields}
        temp = self.file.with_suffix(".tmp")
        temp.write_text(json.dumps(state), encoding="utf-8")
        temp.replace(self.file)
        self.state = state

    def slot(self, name):
        if not SLOT.fullmatch(name) or (self.root / name).resolve() != self.root / name:
            raise ValueError("Invalid release slot.")
        return self.root / name / "app"

    def check(self, app):
        subprocess.run([interpreter(app), "-EsB", "-m", "stockinsight.release_status",
                        self.args.role, "tray" if self.args.tray else "server"],
                       cwd=app, env=self.env, check=True, timeout=90, **HIDDEN)

    def stage(self, release):
        slot = Path(tempfile.mkdtemp(prefix=release["tag"] + "-", dir=self.root))
        (slot / ".managed").touch()
        app = self.slot(slot.name)
        release_source.extract(release, app)
        # Never synchronize the running environment or a developer checkout.
        command = ["uv", "sync", "--locked", "--no-dev", "--python", "3.14", "--no-config"]
        for extra in self.args.extra:
            command.extend(["--extra", extra])
        env = self.build_env.copy()
        if "UV_PYTHON_INSTALL_DIR" in os.environ:
            env["UV_PYTHON_INSTALL_DIR"] = os.environ["UV_PYTHON_INSTALL_DIR"]
        env.update(UV_PROJECT_ENVIRONMENT=str(app / ".venv"), UV_CACHE_DIR=str(self.root / "cache"),
                   UV_PYTHON_DOWNLOADS="never")
        subprocess.run(command, cwd=app, env=env, check=True, timeout=600, **HIDDEN)
        self.check(app)
        return slot.name

    def prune(self):
        keep = {self.state.get(k) for k in ("current", "previous", "staged")}
        for entry in self.root.iterdir():
            if SLOT.fullmatch(entry.name) and entry.name not in keep and (entry / ".managed").is_file():
                shutil.rmtree(self.slot(entry.name).parent)

    def start(self, name):
        app = self.slot(name)
        command = [interpreter(app), "-EsB"]
        if self.args.tray:
            command.extend(["-c", "from ops.windows.tray import run; run()"])
        else:
            command.extend(["-m", "stockinsight", "serve", "--port",
                            self.env.get("STOCKINSIGHT_DESK_PORT", "8765")])
        with tempfile.TemporaryDirectory(dir=self.root) as control:
            ready = Path(control) / "ready"
            self.child = subprocess.Popen(command, cwd=app, stdin=subprocess.PIPE,
                env=dict(self.env, STOCKINSIGHT_RELEASE_READY=str(ready)), **HIDDEN)
            for _ in range(360):
                if self.child.poll() is not None or self.done.wait(0.25):
                    break
                if ready.is_file() and self.child.poll() is None:
                    return
        raise RuntimeError("Service did not become ready.")

    def stop(self):
        if self.child is not None:
            self.child.stdin.close()
            # Never start another scheduler if the old process has not exited.
            self.child.wait(timeout=90)
            self.child = None

    def activate(self, name):
        old = self.state.get("current")
        if self.done.is_set() or self.child is not None and self.child.poll() is not None:
            # The supervisor propagates the exit code, including a normal tray exit.
            return
        # SQLite's online backup keeps the current scheduler available even on
        # slow disks. A failed backup must not interrupt an otherwise healthy app.
        app = self.slot(name if self.args.once else old or name)
        subprocess.run([interpreter(app), "-EsB", "-m", "stockinsight", "checkpoint"],
                       cwd=app, env=self.env, check=True, timeout=1800, **HIDDEN)
        if self.args.once:
            # Prepare while an existing unmanaged service still owns the workspace.
            self.save("prepared", staged=name, workspace=str(self.args.workspace),
                      prepared=datetime.now(UTC).isoformat())
            return
        if self.done.is_set() or self.child is not None and self.child.poll() is not None:
            return
        self.stop()
        try:
            self.start(name)
            self.save("current", current=name, previous=old, staged=None, blocked=None)
        except Exception:
            self.stop()
            if self.done.is_set():
                return
            if not old:
                raise
            self.start(old)
            self.save("rollback", blocked=self.state["latest"], staged=None)

    def update(self):
        release = release_source.latest()
        meta = release["manifest"]
        sequence, commit = meta["sequence"], meta["commit"]
        last = self.state.get("sequence", 0)
        if sequence < last or (sequence == last and commit != self.state["latest"]):
            raise ValueError("Refusing a release downgrade or conflicting sequence.")
        self.save("checking", sequence=sequence, latest=commit, checked=datetime.now(UTC).isoformat())
        current = self.state.get("current")
        if meta["contract"] != CONTRACT:
            return self.save("manual")
        if current:
            installed = json.loads((self.slot(current) / "release.json").read_text("utf-8"))
            if installed["schema"] != meta["schema"]:
                return self.save("manual")
            if current.startswith(release["tag"] + "-"):
                return self.save("current")
        if self.state.get("blocked") == commit:
            return self.save("blocked")
        self.save("staging")
        name = self.state.get("staged")
        if name and name.startswith(release["tag"] + "-"):
            self.check(self.slot(name))
        else:
            name = self.stage(release)
            self.save("staging", staged=name)
        if self.args.role == "active":
            self.activate(name)
        else:
            self.save("staged")

    def run(self):
        current = self.state.get("current")
        if self.args.role == "active" and not self.args.once:
            if self.state.get("phase") == "prepared":
                age = datetime.now(UTC) - datetime.fromisoformat(self.state["prepared"])
                if (self.state["workspace"] != str(self.args.workspace)
                        or not timedelta() <= age < timedelta(hours=1)):
                    raise RuntimeError("Run --once again with the intended workspace before handover.")
                name = self.state["staged"]
                self.check(self.slot(name))
                self.start(name)
                self.save("current", current=name, previous=current, staged=None, blocked=None,
                          prepared=None, workspace=None)
            elif current:
                self.check(self.slot(current))
                self.start(current)  # offline cold start
        while not self.done.is_set():
            try:
                self.prune()
                self.update()
            except Exception as exc:
                self.save("failed", error=type(exc).__name__)
                if self.child is not None and self.child.stdin.closed:
                    raise
                if (self.child is None and self.args.role == "active") or self.args.once:
                    raise
            if self.args.once:
                return 0 if self.state["phase"] in ("current", "staged", "prepared") else 1
            if self.child is None and self.args.role == "active":
                raise RuntimeError("No compatible initial release.")
            for _ in range(900):
                if self.done.wait(1):
                    break
                if self.child is not None and self.child.poll() is not None:
                    return self.child.returncode
        return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Dedicated private installation directory")
    parser.add_argument("--role", required=True, choices=("active", "standby"))
    parser.add_argument("--workspace", type=Path, help="Existing private v1 workspace, only for active")
    parser.add_argument("--extra", action="append", default=[], choices=("filings", "fiscal", "history", "semantic"))
    parser.add_argument("--tray", action="store_true", help="Windows active with the tray and optional Dot tunnel")
    parser.add_argument("--once", action="store_true", help="Stage only. Active also checkpoints before handover.")
    args = parser.parse_args()
    if args.tray and (os.name != "nt" or args.role != "active"):
        parser.error("--tray requires a Windows active host.")
    if args.role == "active" and not args.workspace:
        parser.error("An active host needs --workspace.")
    if args.role == "standby" and args.workspace:
        parser.error("Do not give the standby access to a workspace.")
    args.root = args.root.resolve()
    if args.workspace:
        args.workspace = args.workspace.absolute()
        data = args.workspace.resolve()
        if args.root.is_relative_to(data) or data.is_relative_to(args.root):
            parser.error("Keep release and data directories separate.")
    with lock_root(args.root):
        host = Host(args)
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: host.done.set())
        try:
            return host.run()
        finally:
            host.stop()


if __name__ == "__main__":
    sys.exit(main())

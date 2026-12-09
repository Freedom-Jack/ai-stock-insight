"""User-owned private MCP tunnel for the running Windows Personal desk."""

import http.client
import json
import os
import sqlite3
import subprocess
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from . import assistant, assistant_events, assistant_mcp, backup, db
from .storage_paths import desktop_root


class ConfigurationError(ValueError):
    """A setup diagnostic safe to show on the local form."""


def for_workspace(path, port):
    if os.name == "nt" and Path(path).absolute() == desktop_root() / "personal" / "research.sqlite3":
        return DotConnection(Path(path).absolute(), port)
    return None


@contextmanager
def owned_client(process):
    """Also close the tunnel if its Windows desktop process exits unexpectedly."""
    job = None
    try:
        if os.name == "nt":
            import pywintypes
            import win32api
            import win32con
            import win32job

            try:
                job = win32job.CreateJobObject(None, "StockInsight.DOT." + uuid4().hex)
                kind = win32job.JobObjectExtendedLimitInformation
                limits = win32job.QueryInformationJobObject(job, kind)
                limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                win32job.SetInformationJobObject(job, kind, limits)
                access = win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE
                with closing(win32api.OpenProcess(access, False, process.pid)) as handle:
                    win32job.AssignProcessToJobObject(job, handle)
            except pywintypes.error as exc:
                raise OSError("Cannot attach the private connection to this desktop.") from exc
        yield
    finally:
        if job is not None:
            job.Close()
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class DotConnection:
    def __init__(self, path, port):
        self.path = path
        self.port = port
        self.settings = path.with_name("dot-tunnel.dpapi")
        self.condition = threading.Condition()
        self.revision = 0
        self.stopping = False
        self.phase = "starting" if self.settings.is_file() else "unconfigured"
        self.probe = None
        self.process = None

    def _eligible(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            profile = assistant.profile(conn)
            if not profile["enabled"] or profile["replay_clock"] or db.is_fixture(conn) or backup.inspecting(conn):
                raise ConfigurationError("Set up the connection in the Personal desk with research enabled.")

    def _read(self):
        try:
            sealed = backup._local_path(self.settings).read_bytes()
        except FileNotFoundError:
            return None
        return json.loads(assistant_events._protect(sealed, decrypt=True))

    def configure(self, tunnel_id, key):
        self._eligible()
        if not assistant_mcp.valid_tunnel_id(tunnel_id):
            raise ConfigurationError("Copy the full tunnel_ ID from the OpenAI tunnel settings.")
        if not key or len(key) > 2048 or any(not 33 <= ord(c) <= 126 for c in key):
            raise ConfigurationError("Enter the tunnel’s runtime key in this local form.")
        settings = backup._local_path(self.settings)
        sealed = assistant_events._protect(json.dumps({"id": tunnel_id, "key": key}).encode())
        with self.condition:
            try:
                previous = self._read()
            except ValueError:
                previous = {}  # An unreadable configuration can be replaced by its owner.
            staging = None
            try:
                with tempfile.NamedTemporaryFile(dir=settings.parent, delete=False) as output:
                    staging = Path(output.name)
                    output.write(sealed)
                if previous is not None and previous.get("id") != tunnel_id:
                    self._stop_client()
                    self._retire_subscriptions()
                staging.replace(settings)
            finally:
                if staging is not None:
                    staging.unlink(missing_ok=True)
            self._changed("starting")

    def _stop_client(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)

    def _retire_subscriptions(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, isolation_level=None)) as conn:
            assistant_events.revoke_all(conn)

    def disconnect(self):
        with self.condition:
            settings = backup._local_path(self.settings)
            if settings.exists():
                self._stop_client()
                self._retire_subscriptions()
                settings.unlink()
                self._changed("unconfigured")

    def _changed(self, phase):
        self.revision += 1
        self.phase = phase
        self.probe = None
        self.condition.notify_all()

    def _wait(self, revision, seconds=None):
        with self.condition:
            return self.condition.wait_for(lambda: self.stopping or self.revision != revision, timeout=seconds)

    def status(self):
        with self.condition:
            revision, phase, probe = self.revision, self.phase, self.probe
        if probe:
            program, health_file, pid = probe
            try:
                if health_file.is_file() and subprocess.run(
                    [program, "health", "--url-file", str(health_file), "--pid", str(pid), "--require-control-plane-poll"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=3,
                ).returncode == 0:
                    phase = "ready"
            except (OSError, subprocess.TimeoutExpired):
                pass
        with self.condition:
            current = self.revision == revision and self.probe is probe
            return {"configured": self.settings.is_file(), "phase": phase if current else self.phase}

    @contextmanager
    def running(self):
        with self.condition:
            self.stopping = False
        thread = threading.Thread(target=self._supervise, name="Stock Insight DOT tunnel", daemon=True)
        thread.start()
        try:
            yield
        finally:
            with self.condition:
                self.stopping = True
                self.condition.notify_all()
            thread.join()

    def _supervise(self):
        delay = 2
        while True:
            with self.condition:
                if self.stopping:
                    return
                revision = self.revision
            try:
                settings = self._read()
                if settings is None:
                    self._wait(revision)
                    continue
                self._eligible()
                with tempfile.TemporaryDirectory(dir=self.settings.parent, prefix="dot-health-") as scratch:
                    health_file = Path(scratch) / "url"
                    with self.condition:
                        if self.stopping or self.revision != revision:
                            continue
                        process = assistant_mcp.tunnel_process(self.path, self.port, settings["id"], settings["key"], health_file=health_file)
                        self.process = process
                    with owned_client(process):
                        with self.condition:
                            if revision == self.revision and not self.stopping:
                                self.phase = "connecting"
                                self.probe = (process.args[0], health_file, process.pid)
                        while process.poll() is None and not self._wait(revision, 2):
                            pass
            except (ValueError, KeyError, OSError, sqlite3.Error, http.client.HTTPException):
                pass
            with self.condition:
                self.process = None
                if self.revision == revision:
                    self.probe = None
                    self.phase = "retrying"
            if self._wait(revision, delay):
                delay = 2
            else:
                delay = min(60, delay * 2)

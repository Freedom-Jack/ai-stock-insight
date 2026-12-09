"""One Windows tray host per user session, with a separate listener and scheduler for each desk."""

import hashlib
import json
import mmap
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack, closing, contextmanager, suppress
from pathlib import Path

import win32api
import win32con
import win32event
import win32gui
import win32process

from . import app_updates, launcher, windows_tray
from .assistant_events import _protect
from .storage_paths import desktop_root

SIZE = 65536


def identity():
    return (
        "StockInsight.Desktop."
        + hashlib.sha256(os.path.normcase(os.environ["LOCALAPPDATA"]).encode()).hexdigest()[:24]
    )


ATTACH = win32gui.RegisterWindowMessage("StockInsight.Desktop.OpenWorkspace.v1")


def host_window():
    try:
        return win32gui.FindWindow(windows_tray.WINDOW_CLASS, identity())
    except win32gui.error:
        return 0


class Handoff:
    """A bounded, user-protected request with a kernel acknowledgement. Both expire with their handles."""

    def __init__(self, ticket):
        name = f"Local\\{identity()}.{ticket}"
        self.data = mmap.mmap(-1, SIZE, tagname=name)
        self.done = win32event.CreateEvent(None, True, False, name + ".ready")

    def send(self, value):
        raw = _protect(json.dumps(value).encode())
        if len(raw) > SIZE - 4:
            raise ValueError("The workspace handoff is too large.")
        self.data[:4] = len(raw).to_bytes(4, "little")
        self.data[4 : 4 + len(raw)] = raw

    def read(self):
        length = int.from_bytes(self.data[:4], "little")
        if not 0 < length <= SIZE - 4:
            raise ValueError("Expired workspace request.")
        return json.loads(_protect(self.data[4 : 4 + length], decrypt=True))

    def finish(self, **reply):
        self.send(reply)
        win32event.SetEvent(self.done)

    def close(self):
        self.data.close()
        self.done.Close()


def launch(folder, port, *, fixture=False, password=None, csrf=None):
    folder = Path(folder).resolve()
    with ExitStack() as stack:
        gate = win32event.CreateMutex(None, False, "Local\\" + identity() + ".launch")
        stack.callback(gate.Close)
        if win32event.WaitForSingleObject(gate, 90000) not in (0, 128):
            raise OSError("Another desktop launch is still in progress.")
        stack.callback(win32event.ReleaseMutex, gate)
        existing = launcher.existing_session(folder)
        if existing:
            return existing
        for _ in range(2):
            ticket = secrets.randbelow(2**30 - 1) + 1
            channel = stack.enter_context(closing(Handoff(ticket)))
            channel.send(
                {"folder": str(folder), "port": port, "fixture": fixture, "password": password, "csrf": csrf}
            )
            hwnd = host_window()
            if hwnd:
                try:
                    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                    process = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
                    stack.callback(process.Close)
                    win32gui.PostMessage(hwnd, ATTACH, ticket, 0)
                except win32api.error as exc:
                    if exc.winerror in (87, 1400):
                        continue
                    raise
            else:
                process = launcher.spawn_desktop(["--tray-host", str(ticket)])
                stack.callback(process.Close)
            result = win32event.WaitForMultipleObjects([channel.done, process], False, 90000)
            if hwnd and result == win32event.WAIT_OBJECT_0 + 1:
                continue
            if result != win32event.WAIT_OBJECT_0:
                raise OSError("The desktop did not finish opening the workspace.")
            reply = channel.read()
            if reply.get("closing"):
                win32event.WaitForSingleObject(process, 90000)
                continue
            if error := reply.get("error"):
                raise OSError(error)
            existing = launcher.existing_session(folder)
            if existing:
                return existing
        raise OSError("The desktop stopped while opening the requested workspace.")


class Desk:
    def __init__(self, host, request, channel):
        self.host = host
        self.folder = Path(request["folder"]).resolve()
        self.port = request["port"]
        self.fixture = request["fixture"]
        self.password, self.csrf = launcher.browser_login(self.folder, request.get("password"), request.get("csrf"))
        self.channel = channel
        self.stop_server = None
        self.thread = threading.Thread(target=self.serve, name=f"Stock Insight {self.port}")

    @property
    def label(self):
        if self.folder == desktop_root() / "personal" and not self.fixture:
            return f"Personal desk · {self.port}"
        if self.folder.parent.name == "research-trial":
            return f"Research trial · {self.port}"
        return f"{self.folder.parent.name} / {self.folder.name} · {self.port}"

    def acknowledge(self, **reply):
        if self.channel:
            try:
                self.channel.finish(**reply)
            finally:
                self.channel.close()
                self.channel = None

    def serve(self):
        @contextmanager
        def started(stop):
            self.stop_server = stop
            with launcher.background_session(
                self.folder, self.port, self.password, build=self.host.updates.running
            ):
                if self.host.closing:
                    stop()
                self.acknowledge(ok=True)
                yield

        try:
            launcher.prepare_workspace(self.folder, self.fixture)
            launcher.cli.serve_desk(
                self.folder / "research.sqlite3",
                self.port,
                self.password,
                terminal=False,
                desktop=self.host,
                started=started,
                csrf=self.csrf,
            )
        except Exception as exc:
            self.acknowledge(error=f"Could not open {self.label}. {str(exc)[:350]}")
        finally:
            self.acknowledge(error="The workspace stopped during startup.")
            with suppress(win32gui.error):
                win32gui.PostMessage(self.host.hwnd, windows_tray.ENDED, self.port, 0)


class Desktop:
    def __init__(self):
        self.instance = secrets.token_hex(12)
        self.desks = {}
        self.closing = False
        self.hwnd = None
        self.updates = app_updates.Updates()
        self.checking_restart = False
        self.restart_error = ""

    def attach(self, ticket):
        channel = Handoff(ticket)
        try:
            request = channel.read()
            if self.closing:
                channel.finish(closing=True)
                channel.close()
                return
            desk = Desk(self, request, channel)
            if not isinstance(desk.port, int) or not 1 <= desk.port <= 65535:
                raise ValueError("Choose a valid loopback port.")
            for running in self.desks.values():
                if running.folder == desk.folder:
                    channel.finish(ok=True)
                    channel.close()
                    return
            if desk.port in self.desks:
                raise ValueError("Another workspace is already using this port.")
            self.desks[desk.port] = desk
            desk.thread.start()
        except Exception as exc:
            try:
                channel.finish(error=str(exc)[:350])
            finally:
                channel.close()

    def stop(self):
        self.closing = True
        for desk in self.desks.values():
            if desk.stop_server:
                desk.stop_server()

    def request_restart(self):
        win32gui.PostMessage(self.hwnd, windows_tray.RESTART, 0, 0)

    def restart(self):
        if self.closing or self.checking_restart:
            return
        self.checking_restart = True
        self.restart_error = ""

        def check():
            try:
                installed = self.updates.status(force=True).get("installed", {})
                if self.updates.running.get("dependencies") != installed.get("dependencies"):
                    command = shutil.which("uv")
                    if not command:
                        raise OSError("uv is unavailable")
                    subprocess.run(
                        [command, "sync", "--locked", "--check", "--inexact", "--no-default-groups"],
                        cwd=app_updates.PROJECT,
                        check=True,
                        timeout=30,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                verify_update()
                win32gui.PostMessage(self.hwnd, windows_tray.APPLY, 0, 0)
            except (OSError, subprocess.SubprocessError):
                self.restart_error = "The update could not start. Check the edited code and run uv sync --locked if dependencies changed, then retry."
                self.checking_restart = False

        threading.Thread(target=check, name="Check Stock Insight update", daemon=True).start()

    def apply(self):
        if self.closing:
            return
        desks = [
            {
                "folder": str(d.folder),
                "port": d.port,
                "fixture": d.fixture,
                "password": d.password,
                "csrf": d.csrf,
            }
            for d in self.desks.values()
        ]
        parent = desktop_root() / "desktop"
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(
            dir=parent, prefix="restart-", suffix=".dpapi", delete=False
        ) as stream:
            file = Path(stream.name)
            stream.write(_protect(json.dumps({"pid": os.getpid(), "desks": desks}).encode()))
        try:
            launcher.spawn_desktop(["--resume-tray", str(file)]).Close()
        except BaseException:
            file.unlink(missing_ok=True)
            raise
        self.stop()


def verify_update():
    subprocess.run(
        [str(Path(sys.executable).with_name("python.exe")), "-B", "-m", "stockinsight.app_updates"],
        cwd=app_updates.PROJECT,
        check=True,
        timeout=40,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def resume(file):
    parent = (desktop_root() / "desktop").resolve()
    if file.resolve().parent != parent or not file.match("restart-*.dpapi"):
        raise ValueError("Unknown desktop restart.")
    data = json.loads(_protect(file.read_bytes(), decrypt=True))
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, data["pid"])
    except win32api.error as exc:
        if exc.winerror != 87:
            raise
    else:
        with closing(handle):
            win32event.WaitForSingleObject(handle, win32event.INFINITE)
    for desk in data["desks"]:
        launch(**desk)
    file.unlink(missing_ok=True)


def run(ticket):
    with closing(win32event.CreateMutex(None, False, "Local\\" + identity() + ".owner")) as owner:
        if win32event.WaitForSingleObject(owner, 0) not in (0, 128):
            hwnd = host_window()
            if hwnd:
                win32gui.PostMessage(hwnd, ATTACH, ticket, 0)
            return
        try:
            windows_tray.run(Desktop(), ticket)
        finally:
            win32event.ReleaseMutex(owner)

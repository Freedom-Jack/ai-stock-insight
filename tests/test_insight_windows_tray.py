"""Opt-in integration test on a signed-in Windows desktop with Explorer running."""

import ctypes
import http.client
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from base64 import b64encode
from contextlib import closing
from ctypes import wintypes
from pathlib import Path
from unittest.mock import patch

from stockinsight import launcher


def icon_rect(hwnd, icon_id):
    class Identifier(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("hwnd", wintypes.HWND),
                    ("id", wintypes.UINT), ("guid", ctypes.c_byte * 16)]

    ident = Identifier(ctypes.sizeof(Identifier), hwnd, icon_id)
    bounds = wintypes.RECT()
    query = ctypes.windll.shell32.Shell_NotifyIconGetRect
    query.argtypes = [ctypes.POINTER(Identifier), ctypes.POINTER(wintypes.RECT)]
    query.restype = ctypes.c_long
    if query(ctypes.byref(ident), ctypes.byref(bounds)) >= 0:
        return (bounds.left, bounds.top, bounds.right, bounds.bottom)
    return None


@unittest.skipUnless(os.name == "nt" and os.getenv("STOCKINSIGHT_TEST_TRAY") == "1",
                     "requires a signed-in Windows desktop and STOCKINSIGHT_TEST_TRAY=1")
class WindowsTrayTest(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.dict(os.environ,{"LOCALAPPDATA":directory.name, "DEV_DATA_ROOT":""}))

    def assert_no_console(self, pid):
        # A detached probe can distinguish a windowless process from a hidden console.
        probe = (
            "import ctypes,sys; k=ctypes.WinDLL('kernel32',use_last_error=True); "
            "assert not k.GetConsoleWindow(); "
            "attached=k.AttachConsole(int(sys.argv[1])); "
            "sys.exit(0 if not attached and ctypes.get_last_error()==6 else 1)"
        )
        result = subprocess.run([str(Path(sys.base_prefix) / "python.exe"), "-I", "-c", probe, str(pid)],
                                creationflags=subprocess.DETACHED_PROCESS, timeout=10)
        self.assertEqual(result.returncode, 0, "tray worker is attached to a console")

    def test_concurrent_launch_two_workspaces_and_restart(self):
        from stockinsight import desktop_host, windows_tray as tray
        import win32con
        import win32gui
        import win32process

        with tempfile.TemporaryDirectory() as scratch:
            personal=Path(scratch)/"one"/"personal"
            trial=Path(scratch)/"research-trial"/"personal"
            with closing(socket.socket()) as first,closing(socket.socket()) as second:
                first.bind(("127.0.0.1",0))
                second.bind(("127.0.0.1",0))
                p,t=first.getsockname()[1],second.getsockname()[1]
            try:
                with ThreadPoolExecutor(3) as pool:
                    sessions=list(pool.map(lambda pair:launcher.start_tray_desk(*pair),
                                           [(personal,p),(personal,p),(trial,t)]))
                old=sessions[0]["pid"]
                self.assertEqual({s["pid"] for s in sessions},{old})
                self.assertEqual(launcher.start_tray_desk(personal,t)["port"],p)
                self.assertNotEqual(sessions[0]["password"],sessions[2]["password"])
                hwnd=desktop_host.host_window()
                self.assertEqual(win32process.GetWindowThreadProcessId(hwnd)[1],old)
                self.assertIsNotNone(icon_rect(hwnd,tray.ICON_ID))
                win32gui.PostMessage(hwnd,tray.RESTART,0,0)
                until=time.monotonic()+65
                while time.monotonic()<until:
                    a,b=launcher.existing_session(personal,p),launcher.existing_session(trial,t)
                    if a and b and a["pid"]!=old and a["pid"]==b["pid"]:
                        break
                    time.sleep(.2)
                else:
                    self.fail("Both workspaces did not resume under the new host.")
                self.assertEqual(a["password"],sessions[0]["password"])
                self.assertEqual(b["password"],sessions[2]["password"])
                for port,session in ((p,a),(t,b)):
                    with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=5)) as client:
                        auth=b64encode(("research:"+session["password"]).encode()).decode()
                        client.request("GET","/desktop/update",headers={"Authorization":"Basic "+auth})
                        self.assertEqual(client.getresponse().status,200)
            finally:
                hwnd=desktop_host.host_window()
                if hwnd:
                    win32gui.PostMessage(hwnd,win32con.WM_COMMAND,tray.EXIT,0)
                    for _ in range(150):
                        if not win32gui.IsWindow(hwnd):
                            break
                        time.sleep(.1)

    def test_signin_shortcut_survives_closing_its_invoking_terminal(self):
        import win32con
        import win32gui
        import win32process
        from win32com.client import Dispatch
        from stockinsight import windows_tray as tray

        project = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="stock insight ") as scratch:
            root = Path(scratch)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            link = Dispatch("WScript.Shell").CreateShortcut(str(root / "Stock Insight.lnk"))
            link.TargetPath = str(Path(sys.base_prefix) / "pythonw.exe")
            link.Arguments = subprocess.list2cmdline(["-I", "-B", str(project / "ops/windows/start-tray.pyw"),
                                                       "--root", scratch, "--port", str(port)])
            link.WorkingDirectory = str(project)
            link.Save()
            # Allocate a private console for this test. Only close the handle after
            # its sole attached process identifies itself as the helper we spawned.
            helper = """
import ctypes, os, sys, time
kernel = ctypes.windll.kernel32
kernel.GetConsoleWindow.restype = ctypes.c_void_p
pids = (ctypes.c_ulong * 8)()
assert kernel.GetConsoleProcessList(pids, len(pids)) == 1 and pids[0] == os.getpid()
print(kernel.GetConsoleWindow(), flush=True)
os.startfile(sys.argv[1])
time.sleep(100)
"""
            startup = subprocess.STARTUPINFO()
            startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 0
            with subprocess.Popen([str(Path(sys.base_prefix) / "python.exe"), "-I", "-c", helper,
                                   str(root / "Stock Insight.lnk")], creationflags=subprocess.CREATE_NEW_CONSOLE,
                                  startupinfo=startup, stdout=subprocess.PIPE, text=True) as terminal:
                hwnd = None
                try:
                    console = int(terminal.stdout.readline())
                    for _ in range(200):
                        session = launcher.existing_session(root / "personal", port)
                        if session:
                            break
                        time.sleep(.1)
                    self.assertIsNotNone(session, "sign-in shortcut did not start a desk")
                    from stockinsight.desktop_host import host_window
                    hwnd = host_window()
                    self.assertEqual(win32process.GetWindowThreadProcessId(hwnd)[1], session["pid"])
                    self.assert_no_console(session["pid"])
                    win32gui.PostMessage(console, win32con.WM_CLOSE, 0, 0)
                    terminal.wait(timeout=15)
                    self.assertEqual(launcher.existing_session(root / "personal", port)["pid"], session["pid"])
                    self.assertTrue(icon_rect(hwnd, tray.ICON_ID))
                    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as client:
                        client.request("GET", "/today")
                        self.assertEqual(client.getresponse().status, 401)
                finally:
                    if terminal.poll() is None:
                        terminal.terminate()
                    if hwnd and win32gui.IsWindow(hwnd):
                        win32gui.PostMessage(hwnd, win32con.WM_COMMAND, tray.EXIT, 0)
                        for _ in range(150):
                            if not win32gui.IsWindow(hwnd):
                                break
                            time.sleep(.1)

    def test_icon_owned_by_listener_duplicate_launch_and_graceful_menu_exit(self):
        import win32api
        import win32con
        import win32event
        import win32gui
        import win32process
        from stockinsight import windows_tray as tray

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            folder = root / "personal"
            session = launcher.start_tray_desk(folder, port)
            from stockinsight.desktop_host import host_window
            hwnd = host_window()
            self.assertEqual(win32process.GetWindowThreadProcessId(hwnd)[1], session["pid"])
            with closing(win32api.OpenProcess(win32con.SYNCHRONIZE, False, session["pid"])) as process:
                try:
                    self.assert_no_console(session["pid"])
                    for attempt in range(30):
                        bounds = icon_rect(hwnd, tray.ICON_ID)
                        if bounds and bounds[2] > bounds[0] and bounds[3] > bounds[1]:
                            break
                        time.sleep(.1)
                    else:
                        self.fail(f"Explorer did not report a tray icon rectangle: {bounds}")
                    self.assertEqual(launcher.main(["--root", scratch, "--port", str(port), "--background"]), 0)
                    self.assertEqual(launcher.existing_session(folder, port)["pid"], session["pid"])
                    auth = b64encode(("research:" + session["password"]).encode()).decode()
                    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=8)) as client:
                        client.request("GET", "/status", headers={"Authorization": "Basic " + auth})
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertNotIn(b"/actions/delivery-test", response.read())
                finally:
                    win32gui.PostMessage(hwnd, win32con.WM_COMMAND, tray.EXIT, 0)
                    self.assertEqual(win32event.WaitForSingleObject(process, 30000), win32event.WAIT_OBJECT_0)
            self.assertIsNone(launcher.existing_session(folder, port))
            self.assertFalse(win32gui.IsWindow(hwnd))
            with socket.socket() as other:
                self.assertNotEqual(other.connect_ex(("127.0.0.1", port)), 0)

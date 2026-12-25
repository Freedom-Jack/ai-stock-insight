"""Windows notification area controls for the regular Stock Insight service."""

import os
import sqlite3
import threading
import time
import webbrowser
from contextlib import contextmanager, suppress
from pathlib import Path

import win32api
import win32clipboard
import win32con as con
import win32event
import win32gui as gui
import winerror

from stockinsight import config, continuity
from stockinsight.__main__ import create_server
from .dot import companion
from .notifications import Watchdog


WINDOW_CLASS = "StockInsight.Tray"
CALLBACK = con.WM_APP + 1
STOPPED = con.WM_APP + 2
ICON_ID = 1
OPEN, STATUS, COPY, EXIT = range(1, 5)


def _tip(hwnd, message):
    tip = "Stock Insight · " + message
    gui.Shell_NotifyIcon(gui.NIM_MODIFY, (hwnd, ICON_ID, gui.NIF_TIP, 0, 0, tip))


@contextmanager
def watchdog(hwnd, folder, state, port):
    """Check the workspace independently of HTTP and callbacks, without naming stocks on screen."""
    stop = threading.Event()

    def check():
        notices = Watchdog(folder, port)
        while not stop.wait(60):
            try:
                result = continuity.inspect(folder / "research.sqlite3", include_sources=True)
            except (OSError, sqlite3.Error, ValueError):
                result = dict(issues=["unavailable"], unfetched_urgent=None)
            if getattr(state, "dot_phase", None) in ("offline", "uncertain") and "connection" not in result["issues"]:
                result["issues"].append("connection")
            try:
                message = notices.update(result, time.time())
            except (ImportError, OSError, RuntimeError, TypeError, ValueError):
                message = "本地通知异常，请检查运行状态和 Windows 通知设置"
            with suppress(gui.error):
                _tip(hwnd, message)

    thread = threading.Thread(target=check, name="local-status")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def copy_login(hwnd, folder):
    password = config.secret(folder, "web")
    if not password:
        raise ValueError("Missing workbench password.")
    win32clipboard.OpenClipboard(hwnd)
    try:
        win32clipboard.EmptyClipboard()
        exclude = win32clipboard.RegisterClipboardFormat("ExcludeClipboardContentFromMonitorProcessing")
        win32clipboard.SetClipboardData(exclude, b"\x01")
        win32clipboard.SetClipboardText(password, con.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()


def menu(hwnd):
    popup = gui.CreatePopupMenu()
    try:
        for action, label in ((OPEN, "打开工作台"), (STATUS, "运行状态"), (COPY, "复制登录密码（用户名 research）")):
            gui.AppendMenu(popup, con.MF_STRING, action, label)
        gui.AppendMenu(popup, con.MF_SEPARATOR, 0, "")
        gui.AppendMenu(popup, con.MF_STRING, EXIT, "退出并停止本机监控")
        gui.SetForegroundWindow(hwnd)
        x, y = gui.GetCursorPos()
        return gui.TrackPopupMenu(popup, con.TPM_RIGHTBUTTON | con.TPM_RETURNCMD, x, y, 0, hwnd, None)
    finally:
        gui.DestroyMenu(popup)
        gui.PostMessage(hwnd, con.WM_NULL, 0, 0)


def host(folder, port):
    server = create_server(folder, port)
    instance = win32api.GetModuleHandle(None)
    title = f"Stock Insight · {port}"

    def show_icon(window, *args):
        flags = gui.NIF_ICON | gui.NIF_MESSAGE | gui.NIF_TIP
        for attempt in range(30):
            try:
                gui.Shell_NotifyIcon(gui.NIM_ADD, (window, ICON_ID, flags, CALLBACK, icon, title))
                return 0
            except gui.error:
                if attempt == 29:
                    raise
                time.sleep(1)

    def click(window, message, ident, event):
        if event == con.WM_LBUTTONUP:
            action = OPEN
        elif event in (con.WM_RBUTTONUP, con.WM_CONTEXTMENU):
            action = menu(window)
        else:
            return 0
        if action in (OPEN, STATUS):
            page = "monitor" if action == OPEN else "status"
            webbrowser.open(f"http://127.0.0.1:{port}/{page}")
        elif action == COPY:
            try:
                copy_login(window, folder)
            except (win32clipboard.error, OSError, ValueError):
                gui.MessageBox(window, "无法复制登录密码，请稍后重试。", title, con.MB_OK)
        elif action == EXIT:
            gui.PostMessage(window, con.WM_CLOSE, 0, 0)
        return 0

    def stop(window, message, wparam, lparam):
        if message == con.WM_CLOSE:
            server.should_exit = True
        gui.PostQuitMessage(0)
        return 0

    def serve():
        try:
            server.run()
        finally:
            gui.PostMessage(hwnd, STOPPED, 0, 0)

    wc = gui.WNDCLASS()
    wc.hInstance = instance
    wc.lpszClassName = WINDOW_CLASS
    wc.lpfnWndProc = {CALLBACK: click, con.WM_CLOSE: stop, STOPPED: stop,
                      gui.RegisterWindowMessage("TaskbarCreated"): show_icon}
    gui.RegisterClass(wc)
    hwnd = icon = None
    worker = threading.Thread(target=serve, name="stockinsight-http")
    try:
        hwnd = gui.CreateWindow(WINDOW_CLASS, title, 0, 0, 0, 0, 0, 0, 0, instance, None)
        icon = gui.LoadImage(0, str(Path(__file__).with_name("stock-insight.ico")), con.IMAGE_ICON,
                             win32api.GetSystemMetrics(con.SM_CXSMICON), win32api.GetSystemMetrics(con.SM_CYSMICON),
                             con.LR_LOADFROMFILE)
        worker.start()
        while worker.is_alive() and not server.started:
            worker.join(0.1)
        if not server.started:
            raise RuntimeError("The local service could not start.")
        show_icon(hwnd)
        with companion(folder, port, server.config.app.state), watchdog(hwnd, folder, server.config.app.state, port):
            gui.PumpMessages()
        if not server.should_exit:
            raise RuntimeError("The local service stopped unexpectedly.")
    finally:
        server.should_exit = True
        if hwnd:
            with suppress(gui.error):
                gui.Shell_NotifyIcon(gui.NIM_DELETE, (hwnd, ICON_ID))
        if worker.is_alive():
            worker.join()
        if hwnd:
            gui.DestroyWindow(hwnd)
        if icon:
            gui.DestroyIcon(icon)
        gui.UnregisterClass(WINDOW_CLASS, instance)


def run():
    port = int(os.environ.get("STOCKINSIGHT_DESK_PORT", "8765"))
    guard = win32event.CreateMutex(None, False, f"Local\\{WINDOW_CLASS}.{port}")
    try:
        if win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS:
            folder = config.local_path(config.data_dir())
            for attempt in range(3):
                try:
                    host(folder, port)
                    break
                except RuntimeError:
                    if attempt==2:
                        raise
                    time.sleep(5 * (attempt+1))
    finally:
        guard.Close()

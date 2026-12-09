"""The Windows notification-area menu for all desks open in this desktop session."""

import time
import webbrowser
from contextlib import suppress
from pathlib import Path

import win32api
import win32clipboard
import win32con as con
import win32gui as gui

WINDOW_CLASS = "StockInsight.Tray"
ICON_ID = 1
CALLBACK = con.WM_APP + 1
ENDED = con.WM_APP + 2
RESTART = con.WM_APP + 3
APPLY = con.WM_APP + 4
OPEN, LOGIN, EXIT = 1, 2, 3
COPY_PASSWORD = 5


def copy_password(hwnd, password):
    win32clipboard.OpenClipboard(hwnd)
    try:
        win32clipboard.EmptyClipboard()
        exclude = win32clipboard.RegisterClipboardFormat("ExcludeClipboardContentFromMonitorProcessing")
        win32clipboard.SetClipboardData(exclude, b"\x01")
        win32clipboard.SetClipboardText(password, con.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()


def run(host, ticket):
    from .desktop_host import ATTACH, identity

    instance = win32api.GetModuleHandle(None)
    icon = hwnd = None

    def add_icon():
        flags = gui.NIF_ICON | gui.NIF_MESSAGE | gui.NIF_TIP
        for attempt in range(30):
            try:
                gui.Shell_NotifyIcon(gui.NIM_ADD, (hwnd, ICON_ID, flags, CALLBACK, icon, "Stock Insight"))
                return
            except gui.error:
                if attempt == 29:
                    raise
                time.sleep(1)

    def attach(window, message, ticket, unused):
        host.attach(ticket)
        if not host.desks:
            gui.PostMessage(window, con.WM_CLOSE, 0, 0)
        return 0

    def ended(window, message, port, unused):
        desk = host.desks.pop(port, None)
        if desk:
            desk.thread.join()
        if not host.desks:
            gui.DestroyWindow(window)
        return 0

    def show(desk, choice):
        if choice == OPEN:
            webbrowser.open(f"http://127.0.0.1:{desk.port}/today")
        elif choice == LOGIN:
            gui.MessageBox(
                hwnd,
                f"{desk.label}\n用户名  research\n密码  {desk.password}",
                "Stock Insight · 工作台登录信息",
                con.MB_OK,
            )
        elif choice == COPY_PASSWORD:
            try:
                copy_password(hwnd, desk.password)
            except win32clipboard.error:
                gui.MessageBox(hwnd, "请再选一次「复制登录密码」。", "剪贴板暂时不可用", con.MB_OK)

    def restart(window, message, wparam, lparam):
        try:
            if message == APPLY:
                host.apply()
            else:
                host.restart()
        except (OSError, ValueError):
            host.restart_error = "Could not restart Stock Insight. Reopen the launcher and retry."
            host.checking_restart = False
        return 0

    def command(window, message, wparam, lparam):
        choice = win32api.LOWORD(wparam)
        if choice == EXIT:
            host.stop()
        elif host.desks and choice in (OPEN, LOGIN, COPY_PASSWORD):
            show(next(iter(host.desks.values())), choice)
        return 0

    def click(window, message, wparam, event):
        desks = list(host.desks.values())
        if not desks or host.closing:
            return 0
        if event == con.WM_LBUTTONUP:
            show(desks[0], OPEN)
        elif event in (con.WM_RBUTTONUP, con.WM_CONTEXTMENU):
            menu = gui.CreatePopupMenu()
            actions = {}
            try:
                for desk in desks:
                    target = menu
                    if len(desks) > 1:
                        target = gui.CreatePopupMenu()
                        gui.AppendMenu(menu, con.MF_POPUP, target, desk.label)
                    for action, label in ((OPEN, "打开工作台"), (LOGIN, "查看登录信息"), (COPY_PASSWORD, "复制登录密码")):
                        key = 10 + len(actions)
                        gui.AppendMenu(target, con.MF_STRING, key, label)
                        actions[key] = (desk, action)
                gui.AppendMenu(menu, con.MF_SEPARATOR, 0, "")
                status = host.updates.status(force=True)
                gui.AppendMenu(
                    menu,
                    con.MF_STRING,
                    4,
                    "重启以应用更新 · Restart to update"
                    if status["available"]
                    else "重新启动 · Restart Stock Insight",
                )
                gui.AppendMenu(menu, con.MF_STRING, EXIT, "退出 Stock Insight")
                gui.SetForegroundWindow(window)
                x, y = gui.GetCursorPos()
                choice = gui.TrackPopupMenu(
                    menu, con.TPM_RIGHTBUTTON | con.TPM_RETURNCMD, x, y, 0, window, None
                )
                if choice in actions:
                    show(*actions[choice])
                elif choice == 4:
                    restart(window, 0, 0, 0)
                elif choice == EXIT:
                    host.stop()
                gui.PostMessage(window, con.WM_NULL, 0, 0)
            finally:
                gui.DestroyMenu(menu)
        return 0

    def closing_window(window, message, wparam, lparam):
        host.stop()
        if not host.desks:
            gui.DestroyWindow(window)
        return 0

    def destroyed(window, message, wparam, lparam):
        with suppress(gui.error):
            gui.Shell_NotifyIcon(gui.NIM_DELETE, (window, ICON_ID))
        gui.PostQuitMessage(0)
        return 0

    def explorer_restarted(window, message, wparam, lparam):
        add_icon()
        return 0

    wc = gui.WNDCLASS()
    wc.hInstance = instance
    wc.lpszClassName = WINDOW_CLASS
    wc.lpfnWndProc = {
        gui.RegisterWindowMessage("TaskbarCreated"): explorer_restarted,
        ATTACH: attach,
        CALLBACK: click,
        ENDED: ended,
        RESTART: restart,
        APPLY: restart,
        con.WM_COMMAND: command,
        con.WM_CLOSE: closing_window,
        con.WM_DESTROY: destroyed,
    }
    gui.RegisterClass(wc)
    try:
        hwnd = gui.CreateWindow(WINDOW_CLASS, identity(), 0, 0, 0, 0, 0, 0, 0, instance, None)
        host.hwnd = hwnd
        icon = gui.LoadImage(
            0,
            str(Path(__file__).with_name("stock-insight.ico")),
            con.IMAGE_ICON,
            win32api.GetSystemMetrics(con.SM_CXSMICON),
            win32api.GetSystemMetrics(con.SM_CYSMICON),
            con.LR_LOADFROMFILE,
        )
        add_icon()
        attach(hwnd, 0, ticket, 0)
        gui.PumpMessages()
    finally:
        host.stop()
        for desk in host.desks.values():
            desk.thread.join()
        if hwnd and gui.IsWindow(hwnd):
            gui.DestroyWindow(hwnd)
        if icon:
            gui.DestroyIcon(icon)
        gui.UnregisterClass(WINDOW_CLASS, instance)

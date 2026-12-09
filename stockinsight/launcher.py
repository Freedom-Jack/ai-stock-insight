"""Start the Windows personal desk from any working directory."""

import argparse
import base64
import getpass
import http.client
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import webbrowser
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlencode

from . import __main__ as cli
from . import backup, db
from .storage_paths import desktop_root


def save_browser_password(folder, password):
    from .assistant_events import _protect

    if not password or not password.isascii() or not password.isprintable() or len(password) > 256:
        raise ValueError("Enter a browser password of 1 to 256 printable ASCII characters.")
    sealed = _protect(password.encode("ascii"))
    destination = backup._local_path(Path(folder) / "desk-password.dpapi")
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    staging = tempfile.NamedTemporaryFile(dir=destination.parent, delete=False)
    try:
        with staging:
            staging.write(sealed)
        Path(staging.name).replace(destination)
    finally:
        Path(staging.name).unlink(missing_ok=True)


def browser_login(folder, previous_password=None, previous_csrf=None):
    if os.name == "nt":
        from .assistant_events import _protect

        try:
            sealed = (Path(folder) / "desk-password.dpapi").read_bytes()
        except FileNotFoundError:
            pass
        else:
            password = _protect(sealed, decrypt=True).decode("ascii")
            csrf = previous_csrf if password == previous_password else None
            return password, csrf or secrets.token_urlsafe(32)
    return previous_password or secrets.token_urlsafe(24), previous_csrf


@contextmanager
def background_session(folder, port, code, *, build=None):
    from .assistant_events import _protect

    session = folder / "desk-session.dpapi"
    payload = _protect(
        json.dumps(
            {"port": port, "pid": os.getpid(), "password": code, "build": build, "desktop_protocol": 1}
        ).encode()
    )
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as staging:
        staging.write(payload)
    temp = Path(staging.name)
    try:
        temp.replace(session)
        yield
    finally:
        temp.unlink(missing_ok=True)
        if session.exists() and session.read_bytes() == payload:
            session.unlink()


def existing_session(folder, port=None):
    from .assistant_events import _protect

    session = folder / "desk-session.dpapi"
    try:
        payload = session.read_bytes()
    except FileNotFoundError:
        return None
    data = json.loads(_protect(payload, decrypt=True))
    if port is None or data["port"] == port:
        netstat = Path(os.environ["SystemRoot"]) / "System32" / "netstat.exe"
        rows = subprocess.check_output(
            [str(netstat), "-ano", "-p", "TCP"], timeout=10, creationflags=subprocess.CREATE_NO_WINDOW
        )
        endpoint = f"127.0.0.1:{data['port']}".encode()
        owner = str(data["pid"]).encode()
        for line in rows.splitlines():
            fields = line.split()
            if len(fields) == 5 and fields[1:3] == [endpoint, b"0.0.0.0:0"] and fields[-1] == owner:
                return data
    return None


def spawn_desktop(arguments):
    import win32process

    # Match the sign-in entry: use the real GUI executable and keep this venv.
    pythonw = Path(sys.base_prefix) / "pythonw.exe"
    env = {**os.environ, "__PYVENV_LAUNCHER__": str(Path(sys.executable).with_name("pythonw.exe"))}
    args = [str(pythonw), "-B", "-m", "stockinsight.launcher", *arguments]
    process, thread, _, _ = win32process.CreateProcess(
        str(pythonw),
        subprocess.list2cmdline(args),
        None,
        None,
        False,
        subprocess.DETACHED_PROCESS,
        env,
        str(Path(__file__).resolve().parents[1]),
        win32process.STARTUPINFO(),
    )
    thread.Close()
    return process


def start_tray_desk(folder, port, *, fixture=False, password=None, csrf=None):
    from .desktop_host import launch

    return launch(folder, port, fixture=fixture, password=password, csrf=csrf)


def prepare_workspace(folder, fixture):
    path = folder / "research.sqlite3"
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            version = conn.execute("SELECT max(version) FROM migrations").fetchone()[0]
        if version < len(db.migrations()):
            destination = folder.parent / "backups" / (folder.name + "-" + db.uid(f"v{version}"))
            destination.parent.mkdir(exist_ok=True)
            backup.create(path, destination)
    elif fixture and cli.main(["--data-dir", str(folder), "--fixture", "demo"]):
        raise ValueError("Could not prepare the demo workspace.")
    with closing(db.connect(path, fixture=fixture)):
        pass


def update_desktop(folder, fixture=False):
    """Explicit upgrade from the earlier one-icon-per-process Windows desk."""
    import win32con
    import win32gui
    import win32process

    from . import desktop_host, windows_tray

    paths = {folder: fixture}
    paths.setdefault(desktop_root() / "personal", False)
    paths.setdefault(
        Path(__file__).resolve().parents[1] / ".stockinsight" / "research-trial" / "personal", False
    )
    live = [(path, mode, entry) for path, mode in paths.items() if (entry := existing_session(path))]
    legacy = [desk for desk in live if not desk[2].get("desktop_protocol")]
    if not legacy:
        hwnd = desktop_host.host_window()
        if hwnd:
            win32gui.PostMessage(hwnd, windows_tray.RESTART, 0, 0)
        return
    desktop_host.verify_update()
    for path, mode, entry in legacy:
        port = entry["port"]
        origin = f"http://127.0.0.1:{port}"
        auth = base64.b64encode(("research:" + entry["password"]).encode()).decode()
        headers = {"Authorization": "Basic " + auth}
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=15)) as client:
            client.request("GET", "/status", headers=headers)
            response = client.getresponse()
            markup = response.read().decode()
            match = re.search(
                r'action="/actions/stop"[^>]*>\s*<input[^>]*name="csrf" value="([^"]+)"', markup
            )
            csrf = None
            if response.status == 200 and match:
                csrf = match[1]
                client.request(
                    "POST",
                    "/actions/stop",
                    urlencode({"csrf": csrf, "confirm": "yes"}),
                    headers | {"Origin": origin, "Content-Type": "application/x-www-form-urlencoded"},
                )
                response = client.getresponse()
                response.read()
                if response.status != 200:
                    raise ValueError(f"The previous desk on port {port} could not finish its shutdown.")
            else:
                # Older servers can no longer render forms after another tool upgrades their schema.
                # Match both the old tray window and the verified listener before using its Exit command.
                hwnd = win32gui.FindWindow(windows_tray.WINDOW_CLASS, f"Stock Insight · {port}")
                if not hwnd or win32process.GetWindowThreadProcessId(hwnd)[1] != entry["pid"]:
                    raise ValueError(f"Could not verify the previous desk on port {port}.")
                win32gui.PostMessage(hwnd, win32con.WM_COMMAND, windows_tray.EXIT, 0)
        until = time.monotonic() + 100
        while existing_session(path, port):
            if time.monotonic() > until:
                raise OSError(f"The previous desk is still finishing work on port {port}.")
            time.sleep(0.25)
        start_tray_desk(path, port, fixture=mode, password=entry["password"], csrf=csrf)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tray-host", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--resume-tray", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--background", action="store_true", help="Run with a Windows taskbar icon")
    parser.add_argument("--demo", action="store_true", help="Open the separate synthetic demo")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the address without opening a tab",
    )
    parser.add_argument("--port", type=int, help="Loopback port (personal 8765, demo 8766)")
    parser.add_argument(
        "--root",
        type=Path,
        help="Parent directory containing separate personal and demo folders",
    )
    copies = parser.add_mutually_exclusive_group()
    copies.add_argument("--set-password", action="store_true", help="Choose this Windows workspace's browser password")
    copies.add_argument(
        "--update", action="store_true", help="Apply local app changes and reopen running Windows desks"
    )
    copies.add_argument(
        "--backup",
        type=Path,
        help="Save the chosen workspace to a new destination and exit",
    )
    copies.add_argument(
        "--restore",
        type=Path,
        help="Restore a verified backup into a new workspace and exit",
    )
    args = parser.parse_args(argv)
    if args.background or args.tray_host or args.resume_tray:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w")
    try:
        root = args.root or desktop_root()
        folder = root.resolve() / ("demo" if args.demo else "personal")
        path = folder / "research.sqlite3"
        if args.tray_host or args.resume_tray:
            from . import desktop_host

            # A launcher already open when the user saved this setting has an older environment.
            if "STOCKINSIGHT_SEC_CONTACT" not in os.environ and os.name == "nt":
                import winreg

                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                        contact, _ = winreg.QueryValueEx(key, "STOCKINSIGHT_SEC_CONTACT")
                except FileNotFoundError:
                    pass
                else:
                    if isinstance(contact, str):
                        os.environ["STOCKINSIGHT_SEC_CONTACT"] = contact
            if args.resume_tray:
                desktop_host.resume(args.resume_tray)
            else:
                desktop_host.run(args.tray_host)
            return 0
        if args.set_password:
            if os.name != "nt":
                raise ValueError("Saved browser passwords require a Windows user session.")
            save_browser_password(folder, getpass.getpass("New local browser password: "))
            print("Password saved for this workspace. It takes effect on its next start.")
            return 0
        if args.backup:
            saved=backup.create(path,args.backup)
            receipt=backup.verify(saved)
            print("Verified workspace backup",saved)
            print(json.dumps(receipt,ensure_ascii=False))
            try:
                backup.remember(folder,"backup-create",saved,receipt)
            except OSError:
                print("The source workspace could not save a shortcut to this verified backup.",file=sys.stderr)
            return 0
        if args.restore:
            original = (args.restore / "research.sqlite3").resolve()
            with closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True)) as conn:
                if db.is_fixture(conn) != args.demo:
                    raise ValueError("Choose the workspace type matching the saved backup.")
            root.mkdir(parents=True, exist_ok=True)
            print("Restored workspace for inspection", backup.create(original, folder,restoring=True))
            print("Open this workspace and choose Backup & recovery to take over scheduling.")
            return 0
        if args.update:
            if os.name != "nt":
                raise ValueError("Desktop updates require Windows.")
            update_desktop(folder, args.demo)
            return 0
        port = args.port if args.port is not None else 8766 if args.demo else 8765
        entry = existing_session(folder)
        if entry is None and os.name == "nt" and (args.background or not (args.no_browser or args.demo)):
            entry = start_tray_desk(folder, port, fixture=args.demo)
        if entry:
            if not args.background:
                if not entry.get("desktop_protocol"):
                    print(
                        "An earlier desktop is running. Use the launcher with --update to apply the new application."
                    )
                url = f"http://127.0.0.1:{entry['port']}/today"
                print(f"Open {url}\nUsername: research\nTerminal password: {entry['password']}", flush=True)
                if not args.no_browser:
                    webbrowser.open(url)
            return 0
        prepare_workspace(folder, args.demo)
        options = ["--data-dir", str(folder)]
        if args.demo:
            options.append("--fixture")
        print("Workspace", folder, flush=True)
        return cli.main(
            [
                *options,
                "serve",
                "--port",
                str(port),
                *(["--background"] if args.background else [] if args.no_browser else ["--open"]),
            ]
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        print("Stock Insight could not open the workspace:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

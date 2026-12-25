"""Optional tray companion for the owner's existing OpenAI Secure MCP Tunnel."""

import hashlib
import http.client
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

import pywintypes
import win32api
import win32con
import win32crypt
import win32job

from stockinsight import config, continuity, db


CLIENT = Path(__file__).resolve().parents[2] / ".stockinsight/tools/tunnel-client-v0.0.21/tunnel-client.exe"
# Official Windows x64 executable in the verified v0.0.21 release archive.
CLIENT_SHA256 = "e0b2f25d08f24a4ddb7a04f3d43b62f88d4b18a5b20f2e478295cd8f353f21e5"
SETTINGS = "dot-tunnel.dpapi"
HIDDEN = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              creationflags=subprocess.CREATE_NO_WINDOW)


def _decode(sealed):
    try:
        settings = json.loads(win32crypt.CryptUnprotectData(sealed, None, None, None, 1)[1])
        ident, key = settings["id"], settings["key"]
        if (isinstance(ident, str) and re.fullmatch(r"tunnel_[A-Za-z0-9_-]{8,128}", ident)
                and isinstance(key, str) and re.fullmatch(r"[!-~]{1,2048}", key)):
            return ident, key
    except (ValueError, TypeError, KeyError, pywintypes.error):
        pass
    raise ValueError("Cannot open the personal tunnel configuration under this Windows account.")


def _client():
    client = config.local_path(os.environ.get("STOCKINSIGHT_TUNNEL_CLIENT") or CLIENT)
    with client.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != CLIENT_SHA256:
            raise ValueError("Unexpected tunnel client build.")
    return str(client)


def import_connection(source, folder, *, expected=None):
    """Import only the sealed tunnel setting. No old DB, subscription or webhook authority."""
    _client()
    with config.local_path(source).open("rb") as f:
        sealed = f.read(8193)
    if len(sealed) > 8192:
        raise ValueError("Invalid tunnel configuration.")
    ident, _ = _decode(sealed)
    if expected and hashlib.sha256(ident.encode()).hexdigest() != expected:
        raise ValueError("The tunnel does not match the selected connection.")
    db.credential_workspace(folder / "research.sqlite3")
    config.secret(folder, "mcp", create=True)
    target = folder / "secrets" / SETTINGS
    if target.exists():
        if config._read(target) != sealed:
            raise ValueError("Another tunnel is already configured.")
    else:
        config._publish(target.parent, target.name, sealed)


def _command(client, port, ident, key, auth, probe):
    # Keep the service's data providers, portfolio and other credentials out of the child.
    env = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP",
           "USERPROFILE", "LOCALAPPDATA", "APPDATA") if name in os.environ}
    env.update(CONTROL_PLANE_API_KEY=key, STOCKINSIGHT_TUNNEL_AUTH=auth,
               MCP_EXTRA_HEADERS="X-StockInsight-Key: env:STOCKINSIGHT_TUNNEL_AUTH",
               MCP_DISCOVERY_EXTRA_HEADERS="X-StockInsight-Key: env:STOCKINSIGHT_TUNNEL_AUTH")
    args = [client, "run", "--control-plane.tunnel-id", ident,
            "--mcp.server-url", f"http://127.0.0.1:{port}/mcp", "--mcp.oauth-discovery=disabled",
            "--health.listen-addr", "127.0.0.1:0", "--health.url-file", str(probe)]
    return args, env


@contextmanager
def _owned(args, env):
    # A server crash must not leave a client forwarding to a future listener on this port.
    job = win32job.CreateJobObject(None, "StockInsight.Dot." + uuid4().hex)
    process = None
    try:
        kind = win32job.JobObjectExtendedLimitInformation
        limits = win32job.QueryInformationJobObject(job, kind)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, kind, limits)
        process = subprocess.Popen(args, env=env, **HIDDEN)
        handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid)
        try:
            win32job.AssignProcessToJobObject(job, handle)
        finally:
            handle.Close()
        yield process
    finally:
        job.Close()
        if process is not None:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def _snapshot(probe):
    # Read only the local admin socket selected for this owned process. Never follow redirects.
    with probe.open("r",encoding="ascii") as f:
        base = f.read(128).strip()
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/?",base)
    if not match or int(match[1])>65535:
        raise ValueError("Invalid local health endpoint.")
    conn = http.client.HTTPConnection("127.0.0.1",int(match[1]),timeout=3)
    try:
        conn.request("GET","/health?details=true")
        response = conn.getresponse()
        raw = response.read(262145)
        if response.status!=200 or len(raw)>262144:
            raise ValueError("Unavailable client status.")
        data = json.loads(raw)
        if data.get("schema_version")!=1 or data.get("live") is not True:
            raise ValueError("Unknown tunnel health contract.")
        return data
    finally:
        conn.close()


def _check(client,probe,process,instance):
    if not probe.is_file():
        return False,instance
    status = _snapshot(probe)
    name = status["runtime"]["instance_id"]
    if not name or (instance and instance!=name) or process.poll() is not None:
        raise ValueError("Unexpected client instance.")
    if status.get("ready") is not True:
        return False,instance
    if not instance:
        # Establish the PID and the first completed poll once. Spawning a new executable
        # on every check is expensive on a busy desktop.
        checked = subprocess.run([client,"health","--url-file",str(probe),"--pid",str(process.pid),
                                  "--require-control-plane-poll"],timeout=15,**HIDDEN)
        if checked.returncode!=0:
            return False,instance
        return True,name
    poll = status["components"]["control-plane"]
    return poll.get("status")=="ok",instance


def _record(folder,state):
    if folder is None:
        return
    try:
        with closing(sqlite3.connect((folder/"research.sqlite3").as_uri()+"?mode=rw",uri=True,timeout=1)) as conn:
            with db.write(conn):
                continuity.channel(conn,state.dot_phase,db.now())
    except (sqlite3.Error,OSError,ValueError):
        pass  # An unavailable telemetry store must not terminate the companion.


def _monitor(stop,state,process,client,probe,folder=None):
    instance = None
    ready_before = False
    unhealthy = None
    pause = 2
    while process.poll() is None and not stop.wait(pause):
        try:
            ready,instance = _check(client,probe,process,instance)
            error = None
        except (subprocess.TimeoutExpired,OSError,http.client.HTTPException,ValueError,KeyError,
                TypeError,AttributeError) as exc:
            ready,error = False,type(exc).__name__
        state.dot_checked_at = db.now()
        state.dot_error = error
        if ready:
            ready_before = True
            state.dot_last_ok = state.dot_checked_at
            state.dot_phase = "ready"
            unhealthy,pause = None,30
        else:
            moment = time.monotonic()
            if unhealthy is None:
                unhealthy = moment
            state.dot_phase = "uncertain" if ready_before or error else "connecting"
            pause = 10 if ready_before or error else 3
            # A probe timeout alone must not tear down an otherwise healthy connection.
            if moment-unhealthy>=180:
                break
        _record(folder,state)
    return ready_before


def _supervise(stop, state, folder, port):
    delay = 5
    while not stop.is_set():
        state.dot_phase = "connecting"
        _record(folder,state)
        try:
            client = _client()
            auth = config.secret(folder, "mcp")
            if not auth or auth == os.getenv("STOCKINSIGHT_WORKER_KEY"):
                raise ValueError("Main credential not ready.")
            ident, key = _decode(config._read(folder / "secrets" / SETTINGS))
            with tempfile.TemporaryDirectory(dir=folder, prefix="connection-") as root:
                probe = Path(root) / "url"
                with _owned(*_command(client, port, ident, key, auth, probe)) as process:
                    if _monitor(stop,state,process,client,probe,folder):
                        delay = 5
        except Exception as exc:
            # Report the failure class only. Never log the command, headers or client stderr.
            state.dot_error = type(exc).__name__
        state.dot_phase = "stopped" if stop.is_set() else "offline"
        _record(folder,state)
        stop.wait(delay)
        delay = min(60, delay * 2)


@contextmanager
def companion(folder, port, state):
    """Called only after the same tray's loopback HTTP server has bound successfully."""
    if not (folder / "secrets" / SETTINGS).is_file():
        yield
        return
    stop = threading.Event()
    thread = threading.Thread(target=_supervise, args=(stop, state, folder, port), name="dot-connection")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sealed_file", type=Path, help="The personal desk's dot-tunnel.dpapi")
    args = parser.parse_args()
    import_connection(args.sealed_file, config.local_path(config.data_dir()))
    print("Installed encrypted connection. Restart the tray to connect.")

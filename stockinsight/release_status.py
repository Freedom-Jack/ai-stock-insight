"""Report the running build and successful report reads, never infer device delivery."""
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .db import now

CONTRACT = 1
_STARTED = now()
_MANIFEST = Path(__file__).resolve().parents[1] / "release.json"
BUILD = json.loads(_MANIFEST.read_text(encoding="utf-8")) if _MANIFEST.is_file() else {}


def record_client(db, operation, view):
    if operation in ("get_alert", "read_report_page") and view in ("brief", "full"):
        db.execute("INSERT OR REPLACE INTO assistant_activity VALUES(?,?,NULL)",
                   ("report_view:" + view, now()))


def status(db):
    result = {"contract": CONTRACT, "commit": BUILD.get("commit"), "phase": "unmanaged"}
    for op, stamp in db.execute("SELECT operation,last_at FROM assistant_activity WHERE last_at >= ?", (_STARTED,)):
        if op in ("report_view:brief", "report_view:full"):
            result[op.split(":")[1]] = stamp
    path = os.getenv("STOCKINSIGHT_RELEASE_STATE")
    if path:
        result["phase"] = "unknown"
        try:
            state = json.loads(Path(path).read_text(encoding="utf-8"))
            checked = state.get("checked")
            result.update(latest=state.get("latest"), checked=checked)
            phase = state["phase"]
            if phase == "current":
                age = datetime.now(UTC) - datetime.fromisoformat(checked)
                if not timedelta() <= age < timedelta(minutes=35) or result["commit"] != result["latest"]:
                    return result
            result["phase"] = phase
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return result


def check_workspace(path):
    """Only an already initialized, exactly compatible workspace may auto-switch."""
    import sqlite3
    from contextlib import closing
    from . import config, db

    path = config.local_path(path)
    if not path.is_file():
        raise ValueError("Initialize the intended v1 workspace before managed startup.")
    db.credential_workspace(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        if db.schema_version(conn) != len(db.migrations()):
            raise ValueError("Migrate the workspace explicitly before managed startup.")


def preflight():
    import sys
    from contextlib import closing
    from . import assistant_mcp, config, db, web

    if BUILD["contract"] != CONTRACT or BUILD["schema"] != len(db.migrations()):
        raise ValueError("Release metadata mismatch.")
    with closing(db.connect(":memory:")) as conn:
        tools = assistant_mcp.rpc(conn, "tools/list", {}, role="main")["tools"]
        if not {"get_alert", "list_reports", "read_report_page"} <= {t["name"] for t in tools}:
            raise ValueError("Missing Main delivery tools.")
        web.application(Path.cwd() / "offline-test" / "research.sqlite3", 8765, "offline-test")
    if "active" in sys.argv:
        folder = config.local_path(config.data_dir())
        check_workspace(folder / "research.sqlite3")
        if "tray" in sys.argv:
            from ops.windows import dot, tray
            if (folder / "secrets" / dot.SETTINGS).is_file():
                dot._client()


def _mcp_ready(port, directory):
    """Probe a real thread-pool request when Main is configured, without fetching a report."""
    import http.client
    from contextlib import closing
    from . import config

    key = config.secret(directory, "mcp")
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as client:
        if not key:
            client.request("GET", "/mcp")
            return client.getresponse().status == 405
        client.request("POST", "/mcp", json.dumps({"jsonrpc":"2.0", "id":1, "method":"tools/list"}),
                       {"Content-Type":"application/json", "X-StockInsight-Key":key})
        response = client.getresponse()
        return response.status == 200 and any(t["name"] == "get_alert"
            for t in json.loads(response.read())["result"]["tools"])


def supervise(server, path):
    """The parent owns stdin. Signal readiness only after this boot's local checks."""
    import http.client
    import sqlite3
    import threading
    import time
    from contextlib import closing

    marker = os.getenv("STOCKINSIGHT_RELEASE_READY")
    if not marker:
        return

    def shutdown():
        try:
            # A blocking CRT read on Windows can hold the stdin descriptor lock
            # while native extensions initialize, preventing new threads from starting.
            os.set_blocking(0, False)
            while not server.should_exit:
                try:
                    os.read(0, 1)  # EOF on parent exit, including an interrupted upgrade.
                    break
                except BlockingIOError:
                    time.sleep(0.5)
        finally:
            server.should_exit = True

    def ready():
        while not server.should_exit:
            time.sleep(0.5)
            if not server.started or not server.config.app.state.worker.is_alive():
                continue
            try:
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
                    count = conn.execute("""SELECT count(*) FROM scheduler_lanes
                        WHERE lane IN ('router','sender') AND started_at>=? AND last_ok IS NOT NULL""",
                        (_STARTED,)).fetchone()[0]
                if count != 2:
                    continue
                if _mcp_ready(server.config.port, path.parent):
                    Path(marker).touch(exist_ok=False)
                    return
            except (OSError, sqlite3.Error, http.client.HTTPException, ValueError, KeyError, TypeError):
                continue

    threading.Thread(target=shutdown, daemon=True).start()
    threading.Thread(target=ready, daemon=True).start()


if __name__ == "__main__":
    preflight()

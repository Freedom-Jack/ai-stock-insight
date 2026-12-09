"""Read public feeds once, then exercise the monitoring worker and private desk offline.

Run from the repository root with either "capture <new-dir>" or "verify <capture-dir>".
The capture retains publisher metadata and parsed items. Verification uses a temporary DB.
"""

import argparse
from base64 import b64encode
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
from html import unescape
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
from time import monotonic, perf_counter, sleep
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from stockinsight import db, delivery, monitor_feeds, monitor_market, monitor_stream, providers

SOURCE_IDS = ("bea_calendar", "issuer_news", "register")


def capture(directory):
    directory.mkdir(parents=True, exist_ok=False)
    for key in SOURCE_IDS:
        source = monitor_feeds.SOURCES[key]
        meta = {"url": source.url, "start": db.now()}
        origin = providers._fetch_origin

        def observed(*args, **kwargs):
            status, headers, body = origin(*args, **kwargs)
            meta.update(http=status, body_at=db.now(), size=len(body),
                        sha256=hashlib.sha256(body).hexdigest())
            return status, headers, body

        with patch.object(providers, "_fetch_origin", side_effect=observed):
            packet = monitor_feeds.fetch(source, {})
        meta["parsed_at"] = db.now()
        (directory / (key + ".json")).write_text(
            json.dumps({"meta": meta, "packet": packet}, ensure_ascii=False), encoding="utf-8")
        print(json.dumps({**meta, "source": key, "parsed_items": len(packet["items"])}), flush=True)


def cli(directory, *args):
    result = subprocess.run([sys.executable, "-m", "stockinsight", "--fixture", "--data-dir",
                             str(directory), *args], check=True, capture_output=True, cwd=ROOT)
    return json.loads(result.stdout)


def replay(conn, key, captured):
    packet = captured["packet"]
    scope = monitor_market.scope(conn)
    sources = monitor_stream._sources(conn, scope)
    assert key in sources, f"{key} was not selected for this scope"
    rows = packet["items"]
    stamp = captured["meta"]["parsed_at"]
    expected = "candidate" if key == "register" else "alert"
    target = next((item for item in rows if monitor_stream._rule(item, scope, stamp)[0] == expected
                   and (key != "bea_calendar" or (item.get("event_at") or "")[:10] > stamp[:10])), None)
    if target is None and key == "issuer_news":
        target = rows[0]
        expected, reason = monitor_stream._rule(target, scope, stamp)
        assert expected == "silent" and "Late discovery" in reason
    if not target:
        raise ValueError(f"No current publisher item matches the {expected} rule for {key}.")
    runs = []
    for items in ([item for item in rows if item is not target], rows, rows):
        # The wire is never called during replay. Make only this local schedule due;
        # hold the event clock at capture plus 0/1/2 seconds, leaving publisher timestamps intact.
        conn.execute("UPDATE feed_state SET next_due=last_success WHERE source_id=?", (key,))
        before = perf_counter()
        at = (datetime.fromisoformat(stamp) + timedelta(seconds=len(runs))).isoformat()
        monitor_stream.tick(conn, sources={key: sources[key]}, at=at,
                            fetch=lambda *a, **kw: {**packet, "items": items})
        elapsed = perf_counter() - before
        check = conn.execute("SELECT * FROM feed_checks WHERE source_id=? ORDER BY id DESC LIMIT 1",
                             (key,)).fetchone()
        assert check["result"] == "200", dict(check)
        notices = conn.execute("""SELECT count(*) FROM feed_editions e JOIN feed_observations o
                                ON o.id=e.observation_id WHERE o.source_id=? AND e.notice_id IS NOT NULL""",
                               (key,)).fetchone()[0]
        runs.append({"observations": check["item_count"], "changed": check["changed"], "notices": notices,
                     "worker_ms": round(elapsed * 1000, 2)})
    assert [r["notices"] for r in runs] == [0, int(expected == "alert"), int(expected == "alert")]
    assert runs[1]["changed"] == 1 and runs[2]["changed"] == 0
    event = conn.execute("""SELECT e.event_id,e.version,e.attention,o.received_at,e.created_at,
                          n.created_at AS queued_at,n.accepted_at,n.report_path
                          FROM feed_observations o JOIN feed_editions e ON o.id=e.observation_id
                          LEFT JOIN delivery_notices n ON n.id=e.notice_id WHERE o.source_id=? AND o.external_id=?""",
                         (key, target["external_id"])).fetchone()
    assert event["attention"] == expected and event["version"] == 1
    out = dict(event)
    body_at = captured["meta"]["body_at"]
    publication = target.get("published_at")
    age = (datetime.fromisoformat(body_at) - datetime.fromisoformat(publication)).total_seconds() if publication else None
    out.update(title=target["title"], published_at=publication, event_at=target.get("event_at"),
               body_at=body_at, published_to_capture_sec=age, replay=runs)
    return out


def check_pages(path, events):
    # Launch the normal CLI and application lifespan. Fixture mode isolates the
    # private desktop and suppresses any real source or notification dispatch.
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    log = path.parent / "temporary-serve.log"
    cmd = [sys.executable, "-m", "stockinsight", "--fixture", "--data-dir", str(path.parent),
           "serve", "--port", str(port)]
    with log.open("wb") as stream, subprocess.Popen(cmd, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            limit = monotonic() + 20
            while monotonic() < limit:
                match = re.search(rb"Terminal password: ([^\r\n]+)", log.read_bytes())
                if match and proc.poll() is None:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=.5):
                            break
                    except OSError:
                        pass
                sleep(.1)
            else:
                raise ValueError("Isolated desk did not start on loopback.")
            token = b64encode(b"research:" + match[1]).decode("ascii")
            client = HTTPConnection("127.0.0.1", port, timeout=8)
            pages = {}
            for key, route, needle in [
                ("monitor", "/monitor", events["register"]["title"]),
                ("inbox", "/status", events["bea_calendar"]["title"]),
                *((key, value["report_path"] or f"/monitor/events/{value['event_id']}/1", value["title"])
                  for key, value in events.items()),
            ]:
                client.request("GET", route, headers={"Authorization": "Basic " + token})
                response = client.getresponse()
                body = unescape(response.read().decode("utf-8"))
                assert response.status == 200 and needle in body, (key, response.status, needle)
                pages[key] = response.status
                if key == "inbox":
                    csrf = re.search(r'name="csrf" value="([^"]+)"', body)[1]
            client.request("POST", "/actions/stop", urlencode({"csrf": csrf, "confirm": "yes"}), headers={
                "Authorization": "Basic " + token, "Origin": f"http://127.0.0.1:{port}",
                "Content-Type": "application/x-www-form-urlencoded"})
            with client.getresponse() as response:
                assert response.status == 200
                response.read()
            client.close()
            assert proc.wait(timeout=20) == 0
            return pages
        finally:
            if proc.poll() is None:
                proc.terminate()


def verify(directory):
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        folder = Path(tmp)
        listing = folder / "public-test-list.csv"
        listing.write_text("ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD\n")
        result = cli(folder, "import-list", str(listing), "--source", "acceptance", "--complete")
        assert result["state"] == "complete"
        doctor = cli(folder, "doctor")
        assert doctor["integrity"] == "ok" and doctor["profile"] == "fixture"
        path = folder / "research.sqlite3"
        with closing(db.connect(path)) as conn:
            events = {key: replay(conn, key, json.loads((directory / (key + ".json")).read_text(encoding="utf-8")))
                      for key in SOURCE_IDS}
        with closing(db.connect(path)) as reopened:
            assert len(delivery.dashboard(reopened)["notices"]) == sum(v["attention"] == "alert" for v in events.values())
            assert not reopened.execute("SELECT 1 FROM delivery_attempts").fetchone()
            assert not reopened.execute("SELECT 1 FROM assistant_jobs").fetchone()
            assert not reopened.execute("PRAGMA foreign_key_check").fetchall()
            assert reopened.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        pages = check_pages(path, events)
        print(json.dumps({"events": events, "desk_http": pages, "end": db.now()}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("capture", "verify"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.operation == "capture":
        capture(args.directory)
    else:
        with patch.dict(os.environ, STOCKINSIGHT_NOTIFICATION_CHANNEL="", STOCKINSIGHT_OPENAI_API_KEY=""):
            verify(args.directory.resolve())

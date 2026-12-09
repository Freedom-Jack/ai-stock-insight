"""Process-level recovery of a private local desk. All publisher and notification I/O is isolated."""
import base64
import hashlib
import json
import os
import runpy
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib import error, parse, request
from unittest.mock import patch

from stockinsight import backup, db, delivery, evidence, goals, monitor, priorities, providers, selection_reviews


def serve(path, port):
    from stockinsight.__main__ import serve_desk

    def offline(event, args):
        if event == "socket.getaddrinfo" and args[0] not in ("127.0.0.1", "localhost", "::1"):
            raise OSError("Offline recovery exercise")
        if event == "socket.connect" and args[1][0] not in ("127.0.0.1", "::1"):
            raise OSError("Offline recovery exercise")

    sys.addaudithook(offline)
    with patch.object(providers, "_fetch", side_effect=providers.SourceError("unavailable", "Offline publisher")), \
         patch.object(providers, "sec_contact", return_value="recovery@example.invalid"), \
         patch.object(delivery, "_channel", return_value="unconfigured"):
        serve_desk(path, port, "recovery-test", csrf="test", terminal=False)


def eventually(callback, timeout=22):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := callback():
            return result
        time.sleep(.13)
    raise AssertionError("Local host did not reach the expected state in time")


@contextmanager
def host(path):
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    credential = base64.b64encode(b"research:recovery-test").decode()
    opener = request.build_opener(request.ProxyHandler({}))

    def visit(route, **form):
        data = parse.urlencode({"csrf": "test", **form}).encode() if form else None
        req = request.Request(origin + route, data=data, headers={"Origin": origin, "Authorization": "Basic " + credential})
        with opener.open(req, timeout=5) as response:
            return response.read()

    with subprocess.Popen([sys.executable, "-B", "-m", "tests.test_insight_recovery_host", str(path), str(port)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        def ready():
            if process.poll() is not None:
                raise AssertionError("Isolated desk failed to start")
            try:
                return visit("/recovery")
            except error.URLError:
                return False
        try:
            eventually(ready)
            yield visit
        finally:
            if process.poll() is None:
                try:
                    visit("/actions/stop", confirm="yes")
                    process.wait(timeout=8)
                finally:
                    if process.poll() is None:
                        process.terminate()


def states(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        def scalar(query):
            return conn.execute(query).fetchone()[0]
        return {
            "reviews": scalar("SELECT count(*) FROM selection_period_reviews WHERE state='met'"),
            "source_checks": scalar("SELECT count(*) FROM source_checks"),
            "dispatches": scalar("SELECT count(*) FROM goal_dispatch"),
            "attempts": scalar("SELECT count(*) FROM delivery_attempts"),
            "notice": conn.execute("SELECT state,active_attempt FROM delivery_notices WHERE notice_key='interrupted'").fetchone(),
            "due": conn.execute("SELECT due_at,state FROM goal_deadlines ORDER BY due_at LIMIT 1").fetchone(),
            "postponed": conn.execute("SELECT edition,until_at FROM today_postponements").fetchone(),
        }


class RecoveryHostTests(unittest.TestCase):
    def test_inspect_while_old_host_runs_then_take_over_offline_and_restart_twice(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            original, archive, restored = (root / name / "research.sqlite3" for name in ("original", "archive", "restored"))
            seed = runpy.run_path(str(Path(__file__).resolve().parents[1] / "examples/peer-research/replay.py"))["replay"]
            comparison = seed(original.parent)
            row = comparison["rows"][0]
            stamp = datetime.now(timezone.utc)
            yesterday = db.instant((stamp - timedelta(days=1)).isoformat())
            with closing(db.connect(original)) as conn:
                watch = selection_reviews.adopt(conn, {"key":"watch", "selection":comparison["id"], "listing":row["instrument_id"],
                    "threshold":"15", "reason":"Private recovery exercise"})
                w = selection_reviews.list_reviews(conn)[0]
                priorities.preference(conn, "postpone-reading", {"edition":w["edition"], "question":w["question"],
                    "timezone":"UTC", "until":(stamp + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M")})
                facts = []
                public = db.now()
                for metric, value in (("revenue","100"), ("operating_income","16")):
                    fact = evidence.revenue("CIK"+row["cik"], "Three months ended July", "2024-05-01", "2024-07-31", value, "USD million")
                    fact.update(metric=metric, scope="consolidated")
                    facts.append((metric, value, public, fact))
                with db.write(conn) as seq:
                    blob = evidence._stage(conn, "full", b"Controlled later-quarter filing")
                    document = evidence._save(conn, seq, row["instrument_id"], "historical_filing",
                        "https://recovery.example.invalid/quarter", "Controlled later quarter", blob, facts, public,
                        published=public, precision="instant", retention="full")
                monitor.configure(conn, row["instrument_id"], "sec", 60, True, at=public)
                goals.save(conn, {"key":"old-due", "scope":"listing:"+row["instrument_id"], "objective":"Review the standing research",
                    "intent":"report_by", "cadence":"daily", "clock":"23:59", "timezone":"UTC"},
                    at=db.instant((stamp - timedelta(days=2)).isoformat()))
                delivery.enqueue(conn, key="interrupted", title="Review", message="Controlled notice", report_path="/today", at=yesterday)
                with patch.object(delivery, "_available", return_value=True):
                    attempt, _ = delivery._claim(conn, yesterday, "ntfy")
            before = states(original)
            started = time.monotonic()
            backup.create(original, archive.parent)
            copied = time.monotonic()
            backup.create(archive, restored.parent, restoring=True)
            sealed = backup.verify(archive.parent)
            with host(restored) as copy:
                self.assertIn(b"Inspection copy", copy("/recovery"))
                with host(original):
                    eventually(lambda: states(original)["reviews"] == 1 and states(original)["source_checks"] > before["source_checks"])
                    self.assertEqual(states(restored), before)
                original.parent.rename(root / "offline-original")
                self.assertEqual(copy("/sources/"+row["instrument_id"]+"/"+document), b"Controlled later-quarter filing")
                self.assertIn(b"Private recovery exercise", copy("/selection/"+comparison["id"]+"?selected="+row["instrument_id"]))
                read = time.monotonic()
                self.assertIn(b"Active research host", copy("/actions/takeover", confirm="yes"))
                eventually(lambda: states(restored)["reviews"] == 1)
                active = time.monotonic()
                self.assertIn(b"meeting the 15% review condition", copy("/research/inbox"))
            for _ in range(2):
                with host(restored) as reopened:
                    self.assertIn(b"meeting the 15% review condition", reopened("/research/inbox"))
                    self.assertEqual(states(restored)["reviews"], 1)
            after = states(restored)
            self.assertEqual(after["due"], (before["due"][0], "missed"))
            self.assertEqual(after["postponed"], before["postponed"])
            self.assertEqual(after["attempts"], 1)
            self.assertEqual(after["notice"], ("uncertain", attempt))
            self.assertEqual(backup.verify(archive.parent), sealed)
            with closing(db.connect(restored)) as conn:
                self.assertEqual([w["id"] for w in selection_reviews.list_reviews(conn, due=True)], [watch])
            print(json.dumps({"backup_seconds":round(copied-started,3), "backup_to_read_seconds":round(read-copied,3),
                "backup_to_work_seconds":round(active-copied,3), "receipt":sealed, "before":before, "after":after,
                "original_sha256":hashlib.sha256(b"Controlled later-quarter filing").hexdigest()}, ensure_ascii=False))


if __name__ == "__main__":
    serve(Path(sys.argv[1]), int(sys.argv[2]))

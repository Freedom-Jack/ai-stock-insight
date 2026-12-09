"""Exercise the desktop entry point, version choices, and first-read impact evidence."""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import db, impact_research, monitor_stream, universe, web


class MonitorWorkbenchTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "research.sqlite3"
        self.conn = self.enterContext(closing(db.connect(path, fixture=True)))
        origin = "http://127.0.0.1:8765"
        self.client = TestClient(web.application(path, 8765, "test", csrf="token"), base_url=origin)
        self.addCleanup(self.client.close)
        self.client.auth = ("research", "test")
        self.client.headers["Origin"] = origin

    def report(self, source, title, summary, stamp, attention="alert", url="https://example.org/report"):
        with db.write(self.conn):
            monitor_stream.record(self.conn, source, dict(kind="news", external_id=source, title=title,
                summary=summary, url=url), received_at=stamp, created_at=stamp,
                reason="Check the publisher's report.", attention=attention)
        return self.conn.execute("SELECT event_id FROM feed_observations WHERE source_id=?", (source,)).fetchone()[0]

    def test_tracking_resurfaces_silent_revision_and_dismisses_only_selected_edition(self):
        event = self.report("publisher", "Initial edition", "Original observation", "2025-01-01T00:00:00Z")
        self.assertIn("Initial edition", self.client.get("/").text)
        form = dict(csrf="token", event_id=event, version=1, tab="signals")
        for action in ["follow", "follow", "dismiss"]:
            self.assertEqual(200, self.client.post("/actions/event-preference", data=dict(form, choice=action)).status_code)
        self.assertIn("No signals to review", self.client.get("/today").text)
        self.assertIn("Original observation", self.client.get("/today?tab=archive").text)
        self.report("publisher", "A later correction", "Newly reported observation", "2025-01-02T00:00:00Z", "silent")
        for tab in ["tracking","signals"]:
            page = self.client.get("/today", params={"tab":tab})
            self.assertIn("New revision", page.text)
            self.assertIn("Newly reported observation", page.text)
        old = self.client.get("/today",params={"tab":"archive","event":event,"version":1})
        self.assertIn("Original observation", old.text)
        self.assertNotIn("Newly reported observation", old.text)
        self.assertEqual(200, self.client.post("/actions/event-preference", data=dict(form, choice="restore")).status_code)
        self.assertIn("No dismissed editions", self.client.get("/today?tab=archive").text)
        self.report("publisher", "A later correction", "Newly reported observation", "2025-01-03T00:00:00Z", "silent")
        notices = list(self.conn.execute("SELECT state,report_path FROM delivery_notices ORDER BY created_at"))
        self.assertEqual([tuple(r) for r in notices], [
            ("expired", f"/monitor/events/{event}/1"), ("pending", f"/monitor/events/{event}/2")])
        self.client.post("/actions/event-preference", data=dict(form, choice="unfollow"))
        self.report("publisher", "Final correction", "Updated facts", "2025-01-04T00:00:00Z", "silent")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 2)

    def test_next_page_preserves_the_event_and_list_on_return(self):
        for i in range(42):
            self.report(f"event-{i}", f"Edition {i}", "Observation", "2025-01-01T00:00:00Z",
                        url=f"https://example.org/event-{i}")
        page = self.client.get("/today?tab=signals&page_index=1")
        self.assertEqual(page.status_code,200)
        self.assertEqual(page.text.count('class="signal-row '),2)
        self.assertIn('pane=list#row-',page.text)
        self.assertIn('page_index=1',page.text)
        self.assertNotIn('Edition 41',page.text)

    def test_shipping_first_read_uses_dated_local_evidence_and_current_list_membership(self):
        # Published examples, paraphrases and modeled receipts from the project's frozen replay.
        root = Path(__file__).resolve().parents[1]
        corpus = json.loads((root/"docs/acceptance/event-impact-inputs.json").read_text(encoding="utf8"))
        directory = [dict(ticker=t, name=n, cik=str(c).zfill(10)) for t,n,c in corpus["directory"]]
        data = corpus["documents"]
        day, title, excerpt, url = data["sh0"]
        event = self.report("sh0",title,excerpt,"2024-03-14T23:59:59Z",url=url)
        with patch.object(impact_research,"_directory",return_value=directory):
            def read():
                return self.client.get("/today",params={"event":event,"version":1}).text
            self.assertIn("No issuer-specific impact established", read())
            for key in ["sh1","sh2","sh3","sh4"]:
                day,title,excerpt,url = data[key]
                self.report(key,title,excerpt,day+"T23:59:59Z","silent",url)
            self.assertIn("Watchlist membership unassessed", read())
            universe.import_snapshot(self.conn,b"ticker\nMSFT", complete=True, source_id="another-list")
            outside = read()
            self.assertIn("Outside current watchlists", outside)
            self.assertIn("four listed vessels", outside)
            self.assertIn(data["sh2"][3], outside)
            self.assertNotIn(data["sh4"][1], outside)
            self.assertIn("earnings and price effects are unverified", outside)
            universe.import_snapshot(self.conn,b"ticker,listing_exchange,security_type,currency\nZIM,NYSE,STK,USD",complete=True)
            self.assertIn("In current watchlist", read())
            self.assertEqual(self.conn.execute("SELECT count(*) FROM question_editions").fetchone()[0],0)

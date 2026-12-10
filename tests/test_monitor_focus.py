import json
import os
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

from stockinsight import agent_tasks, assistant_mcp, db
from stockinsight import monitor_feeds as feeds, monitor_stream as engine, preferences, research_harness, routing, universe


class FocusMonitoring(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(":memory:")))
        self.enterContext(patch.dict(os.environ, {"STOCKINSIGHT_SEC_CONTACT": "", "APCA_API_KEY_ID": "",
                                                  "FINNHUB_API_KEY": "", "STOCKINSIGHT_WATCHLIST_FILE": "",
                                                  "STOCKINSIGHT_IBKR_WATCHLIST_IDS": ""}))
        self.start = db.instant("2026-12-09T01:30:30Z")

    def focus(self, **changes):
        result = assistant_mcp.rpc(self.conn, "tools/call", {"name": "update_focus", "arguments": {"changes": changes}},
                                   role="main")
        self.assertFalse(result["isError"], result)

    def health(self):
        return engine.coverage(self.conn)

    def test_old_profile_defaults_and_pack_gaps(self):
        self.conn.execute("INSERT INTO focus_profile VALUES(1,?)", (json.dumps({"topics": ["半导体"]}),))
        plan, _ = engine.source_plan(self.conn)
        self.assertTrue({"nasdaq_halts", "bls_calendar", "ecb_press", "nbs_releases", "federal_register"} <= plan.sources.keys())
        self.assertNotIn("edgar_8k", plan.sources)
        self.assertNotIn("fed_calendar", plan.sources)
        self.assertIn("primary_disclosure", research_harness.capability("fed_calendar")["guarantees"])
        self.assertIn("edgar_8k", {g["source_id"] for g in plan.gaps})
        self.assertIn("关注 半导体", next(p for p in plan.packs if p["id"] == "trade_policy")["reasons"])
        self.focus(regions=["加拿大"], risks=["出口管制"], topics=["医药"])
        plan, _ = engine.source_plan(self.conn)
        self.assertEqual(set(plan.sources), {"federal_register", "bbc_world"})
        self.assertTrue({"region:CA", "topic:医药"} <= {g["source_id"] for g in plan.gaps})
        with db.write(self.conn):
            item = dict(external_id="risk", title="出台新的出口管制措施", text="发布原文")
            engine.record(self.conn, feeds.SOURCES["bbc_world"], item, b"wire", self.start, [])
        self.assertEqual(self.conn.execute("SELECT lane FROM event_versions").fetchone()[0], "batch")

    def test_accepted_watchlists_reconcile_sources_and_keep_evidence(self):
        self.focus(regions=[], topics=[])
        raw = b"ticker,listing_exchange,security_type,currency\n00700,SEHK,STK,HKD"
        def imported(source, data, complete=True):
            return universe.import_snapshot(self.conn, data, source_id=source, complete=complete)
        candidate = imported("one", raw, False)
        self.assertEqual(candidate["state"], "candidate")
        self.assertNotIn("hkma_releases", engine.source_plan(self.conn)[0].sources)
        for name in ("one", "two"):
            imported(name, raw)
        def poll(stamp):
            engine.tick(self.conn, at=stamp, fetch=lambda s, _: dict(
                status=200, raw=b"original", received_at=stamp,
                items=[dict(external_id=s.id,title="Release",text="Official text",published_at=self.start)]))
        for _ in range(2):
            poll(self.start)
        active = lambda: {r[0] for r in self.conn.execute("SELECT source_id FROM feed_state WHERE active")}
        self.assertEqual(active(), {"bbc_world", "hkma_releases"})
        for name in ("one", "two"):
            replacement = imported(name, b"")
            self.assertEqual(replacement["state"], "candidate")
            universe.accept_candidate(self.conn, replacement["id"])
            poll(agent_tasks.shift(self.start, 60))
            self.assertEqual("hkma_releases" in active(), name == "one")
        self.assertGreater(self.conn.execute("SELECT count(*) FROM event_versions").fetchone()[0], 0)
        imported("one", raw)
        poll(agent_tasks.shift(self.start, 120))
        self.assertIn("hkma_releases", active())

    def test_issuer_and_us_wires_require_verified_scope(self):
        self.focus(regions=[], topics=[])
        with patch.dict(os.environ, STOCKINSIGHT_SEC_CONTACT="qa@example.org", FINNHUB_API_KEY="stub"):
            self.conn.execute("INSERT INTO listing_directory VALUES('sec','ABC','NYSE','Example',NULL,'0000000001','2026-01-01')")
            universe.import_snapshot(self.conn, b"ticker,listing_exchange,security_type,currency\nABC,NYSE,STK,USD\nXYZ,TSX,STK,USD",
                                     complete=True)
            plan, _ = engine.source_plan(self.conn)
            self.assertTrue({"sec:0000000001","edgar_8k","finnhub_company:ABC"} <= plan.sources.keys())
            self.assertNotIn("finnhub_company:XYZ", plan.sources)
            self.assertIn("region:CA", {g["source_id"] for g in plan.gaps})

    def test_publisher_times_lookback_and_malformed_packets(self):
        source = feeds.SOURCES["nbs_releases"]
        xml = b"<rss><channel><title>Statistics</title><item><title>R&amp;D</title><link>https://www.stats.gov.cn/doc</link><pubDate>2026-12-09 09:30:00</pubDate></item></channel></rss>"
        item, = feeds.parse(source, xml)
        self.assertEqual(item["published_at"], db.instant("2026-12-09T01:30:00Z"))
        self.assertEqual(item["title"], "R&D")
        self.assertTrue(feeds._rolling_window(source, [item], self.start)["window_verified"])
        self.assertIn("gap", feeds._rolling_window(source, [item], agent_tasks.shift(self.start, -86400)))
        hk = feeds.SOURCES["hkma_releases"]
        body = {"header":{"success":True}, "result":{"datasize":1, "records":[
            {"link":"https://www.hkma.gov.hk/release", "date":"2026-12-09", "title":"Adjustment of Base Rate"}]}}
        row, = feeds.parse(hk, json.dumps(body).encode())
        self.assertEqual(row["publication_date"], "2026-12-09")
        self.assertNotIn("published_at", row)
        self.assertIn("gap", feeds._rolling_window(hk, [row], self.start))
        body["result"]["datasize"] = 2
        with self.assertRaises(ValueError):
            feeds.parse(hk, json.dumps(body).encode())

    def test_interruption_and_review_only_timeout(self):
        self.focus(regions=["EU"], topics=[])
        source = feeds.SOURCES["ecb_press"]
        def poll(seconds, body):
            stamp = agent_tasks.shift(self.start, seconds)
            response = Mock(status=200)
            response.read.return_value = body
            response.getheader.return_value = None
            with patch.object(feeds.http.client, "HTTPSConnection") as http, patch.object(feeds, "now", return_value=stamp):
                http.return_value.getresponse.return_value = response
                self.assertEqual(engine.tick(self.conn, at=stamp), source.id)
        xml = b"<rss><channel><title>ECB</title><item><guid>1</guid><title>Press briefing</title><pubDate>Wed, 09 Dec 2026 02:30:00 +0100</pubDate></item></channel></rss>"
        poll(0, xml)
        routing.maintain(self.conn, agent_tasks.shift(self.start, 301))
        routing.maintain(self.conn, agent_tasks.shift(self.start, 8000))
        self.assertEqual(self.conn.execute("SELECT lane, tier FROM event_versions").fetchone()[:], ("batch", None))
        self.assertFalse(routing.inbox(self.conn)["items"])
        poll(8100, b"<html/>")
        self.assertEqual(self.health()["sources"][0]["last_success"], self.start)
        poll(8190, xml.replace(b"02:30:00", b"03:30:00"))
        self.assertEqual(self.health()["sources"][0]["coverage"], "ok")
        gap, = [g for g in self.health()["gaps"] if g.get("start_at") == self.start]
        self.assertIn("retained release page", gap["detail"])

    def test_digest_preference_preserves_existing_due_dates(self):
        with patch.dict(os.environ, STOCKINSIGHT_DIGEST_INTERVAL_MINUTES="60"):
            for minutes in (15, None):
                self.focus(digest_interval_minutes=minutes)
                with db.write(self.conn):
                    routing._save(self.conn, {"headline":"Scheduled"}, "analysis", 2, self.start)
        self.assertEqual([r[0] for r in self.conn.execute("SELECT due_at FROM analysis_reports ORDER BY rowid")],
                         [db.instant("2026-12-09T01:45:00Z"), db.instant("2026-12-09T02:00:00Z")])
        with self.assertRaises(ValueError):
            preferences.update_profile(self.conn, {"digest_interval_minutes":0})

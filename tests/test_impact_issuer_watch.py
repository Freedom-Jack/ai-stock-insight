import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import (
    db, impact_issuer_watch as issuers, impact_research, impact_watch, monitor, monitor_feeds,
    monitor_stream, providers, universe,
)


def clock(hour):
    return db.instant(f"2026-02-01T{hour:02}:00:00Z")


class ImpactIssuerWatchTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "desk.db"
        self.conn = self.enterContext(closing(db.connect(self.path, fixture=True)))
        self.enterContext(patch.object(providers, "sec_contact", return_value="fixture@example.org"))
        with patch.object(universe, "now", return_value=clock(0)), patch.object(db, "now", return_value=clock(0)):
            universe.import_snapshot(self.conn, b"ticker\nOTHER", complete=True)
        with db.write(self.conn):
            monitor_stream.record(self.conn, "test", {
                "kind": "news", "title": "Harbor machinery transition", "external_id": "harbor",
                "summary": "Harbor Motors Corporation manufactures harbor machinery. Main Shipping attended the event.",
                "url": "https://example.org/transition"}, received_at=clock(0), reason="Replay", attention="silent")
        event = self.conn.execute("SELECT event_id FROM feed_editions").fetchone()[0]
        directory = [dict(name=name, ticker=symbol, cik=cik, identity_source="SEC filing cover page") for name, symbol, cik in (
            ("Harbor Motors Corporation", "HARB", "0000000123"), ("Main Shipping", "MAIN", "0000000456"))]
        with (patch.object(impact_research, "now", return_value=clock(1)),
              patch.object(impact_research, "_directory", return_value=directory)):
            self.report = impact_research.run(self.conn, event, 1, public=False)
        self.edition = self.report["edition"]
        self.source_id = "sec:0000000123"

    def test_ordinary_local_watch_and_stopping_never_enable_external_sources(self):
        self.assertEqual([r["ticker"] for r in issuers.status(self.conn, self.edition)["issuers"]], ["HARB"])
        with self.assertRaises(ValueError):
            issuers.configure(self.conn, self.edition, enabled=True, at=clock(2))
        impact_watch.configure(self.conn, self.edition, at=clock(2))
        self.assertNotIn(self.source_id, monitor_stream._sources(self.conn, []))
        issuers.configure(self.conn, self.edition, enabled=True, at=clock(2))
        with closing(db.connect(self.path)) as reopened:
            self.assertTrue(issuers.status(reopened, self.edition)["enabled"])
            sources = monitor_stream._sources(reopened, [])
            self.assertEqual(sources[self.source_id].interval_seconds, 6 * 3600)
            self.assertNotIn("sec:0000000456", sources)
            with patch.object(providers, "sec_contact", return_value=None):
                self.assertNotIn(self.source_id, monitor_stream._sources(reopened, []))
            with patch.dict("os.environ", STOCKINSIGHT_MONITOR_DISABLED_SOURCES=self.source_id):
                self.assertNotIn(self.source_id, monitor_stream._sources(reopened, []))
            self.assertEqual([i["ticker"] for i in universe.active_instruments(reopened)], ["OTHER"])
            impact_watch.configure(reopened, self.edition, enabled=False, at=clock(3))
            self.assertNotIn(self.source_id, monitor_stream._sources(reopened, []))
            impact_watch.configure(reopened, self.edition, enabled=True, at=clock(4))
            self.assertFalse(issuers.status(reopened, self.edition)["enabled"])

    def test_newest_post_baseline_accession_is_a_review_point_only(self):
        impact_watch.configure(self.conn, self.edition, at=clock(2))
        issuers.configure(self.conn, self.edition, enabled=True, at=clock(2))
        source = monitor_stream._sources(self.conn, [])[self.source_id]
        def poll(stamp, filings):
            body = json.dumps(dict(cik=123, filings=dict(recent=dict(
                form=["10-Q"] * len(filings), filingDate=["2026-02-01"] * len(filings),
                acceptanceDateTime=[clock(h) for h in filings],
                accessionNumber=[f"0000000123-26-{h:06}" for h in filings],
                primaryDocument=["report.htm"] * len(filings))))).encode()
            with patch.object(providers, "_fetch_response", return_value=(200, {}, body)):
                monitor_stream.tick(self.conn, at=clock(stamp), sources={source.id: source}, scope=[], fetch=monitor_feeds.fetch)
        poll(3, [1, 2])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 0)
        poll(10, [1, 2, 5, 8])
        notice, = self.conn.execute("SELECT * FROM delivery_notices").fetchall()
        self.assertIn("Harbor Motors Corporation", notice["message"])
        self.assertIn("filing index establishes submission only", notice["message"])
        self.assertIn("0000000123-26-000008", notice["title"])
        impact_watch.tick(self.conn, at=clock(11))
        self.assertEqual(impact_watch.status(self.conn, self.edition)["edition"], self.edition)
        poll(17, [1, 2, 5, 8])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT coverage FROM feed_state WHERE source_id=?", (source.id,)).fetchone()[0], "ok")

    def test_unverified_or_name_only_candidates_do_not_schedule_and_manual_opt_out_wins(self):
        rows = self.report["candidates"]
        candidate = next(row for row in rows if row["ticker"] == "HARB")
        variants = [dict(candidate, identity_source="Wikidata listing claim"), dict(candidate, cik=None),
                    dict(candidate, scope="watchlist"), dict(candidate, scope="unassessed"),
                    dict(candidate, evidence_checks=[dict(kind="operating detail", source_id="unlinked")])]
        self.assertEqual(issuers._eligible(dict(candidates=variants), set()), [])
        self.assertEqual(issuers._eligible(self.report, None), [])
        self.assertEqual(issuers._eligible(self.report, {"HARB"}), [])
        more = [dict(candidate, cik=str(n).zfill(10)) for n in range(1, 10)]
        self.assertEqual(len(issuers._eligible(dict(candidates=[more[0], *more]), set())), 8)
        impact_watch.configure(self.conn, self.edition, at=clock(2))
        issuers.configure(self.conn, self.edition, enabled=True, at=clock(2))
        active = issuers.active(self.conn)
        with patch.object(issuers, "active", return_value={**active, "0001045810": dict(candidate, cik="0001045810")}):
            with patch.object(providers, "sec_contact", return_value=None):
                self.assertIn("issuer_news", monitor_stream._sources(self.conn, []))
            universe.import_snapshot(self.conn, b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD",
                                     source_id="other-list", complete=True)
            instrument = next(i["id"] for i in universe.active_instruments(self.conn) if i["ticker"] == "NVDA")
            monitor.configure(self.conn, instrument, "issuer_news", 240, False)
            monitor.configure(self.conn, instrument, "sec_index", 240, False)
            sources = monitor_stream._sources(self.conn, [])
            self.assertNotIn("issuer_news", sources)
            self.assertNotIn("sec:0001045810", sources)

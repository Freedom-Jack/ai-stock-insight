"""Issuer-level relevance, distinct listing roles and point-in-time freshness."""

from contextlib import closing
import json
import unittest
from unittest.mock import patch

from stockinsight import db, monitor, monitor_feeds as feeds, monitor_market, monitor_stream as stream, universe


STAMP = db.instant("2026-12-05T03:35:00Z")
CIK = "0001045810"


def listing(symbol, *roles, **fields):
    return {"symbol": symbol, "cik": CIK, "listing_exchange": "NYSE", "security_type": "STK",
            "currency": "USD", "verified_listing": True, "roles": roles, **fields}


class MonitorRelevanceTest(unittest.TestCase):
    def test_shared_issuer_respects_all_current_listing_preferences(self):
        with closing(db.connect(":memory:", fixture=True)) as conn:
            universe.import_snapshot(conn, b"ticker,listing_exchange,security_type,currency\n"
                                     b"NVDA,NASDAQ,STK,USD\nCLASS.B,NYSE,STK,USD\n", complete=True)
            with db.write(conn):
                conn.execute("""UPDATE instruments SET company_id=(SELECT company_id FROM instruments WHERE ticker='NVDA'),
                              resolution_status='resolved' WHERE ticker='CLASS.B'""")
            scope = monitor_market.scope(conn)
            ids = {r["symbol"]: r["id"] for r in scope}
            key = "sec:" + CIK
            monitor.configure(conn, ids["NVDA"], "sec_index", 60, False, at=STAMP)
            self.assertEqual(stream._sources(conn, scope)[key].interval_seconds, 300)
            monitor.configure(conn, ids["CLASS.B"], "sec_index", 240, True, at=STAMP)
            self.assertEqual(stream._sources(conn, scope)[key].interval_seconds, 14400)
            monitor.configure(conn, ids["NVDA"], "sec_index", 60, True, at=STAMP)
            self.assertEqual(stream._sources(conn, scope)[key].interval_seconds, 3600)
            for instrument in ids.values():
                monitor.configure(conn, instrument, "sec_index", 60, False, at=STAMP)
            self.assertNotIn(key, stream._sources(conn, scope))
            # A newly held share class has no manual disable and restores the baseline.
            self.assertEqual(stream._sources(conn, scope + [listing("CLASS.C", "holding", id="new")])
                             [key].interval_seconds, 300)

    def test_disclosure_includes_each_verified_security_and_its_role(self):
        held = listing("CLASS.A", "holding")
        watched = listing("CLASS.B", "watchlist")
        scope = [watched, listing("CLASS.B", "holding", cik="0000000001"), held]
        with closing(db.connect(":memory:", fixture=True)) as conn:
            first = stream._sources(conn, [watched])["sec:" + CIK]
            after = stream._sources(conn, scope)["sec:" + CIK]
            self.assertEqual(first, after)
            self.assertIsNone(first.symbol)
        item = {"title": "8-K", "kind": "disclosure", "cik": CIK, "symbol": "CLASS.B"}
        self.assertEqual(stream._rule(item, scope, STAMP),
                         ("alert", "CLASS.A NYSE STK USD (holding) · CLASS.B NYSE STK USD (watchlist)."))
        for invalid in (listing("CLASS.B", "holding", identity_conflict=True),
                        listing("CLASS.B", "holding", resolution_status="issuer_unverified"),
                        listing("CLASS.B", "holding", verified_listing=False)):
            self.assertEqual(stream._rule(item, [invalid], STAMP)[0], "silent")
        self.assertEqual(stream._rule({**item, "cik": None}, scope, STAMP)[0], "silent")

    def test_source_issuer_survives_calendar_parsing_collection_and_reminder(self):
        source = feeds.SOURCES["nvda_events"]
        item = feeds._item(source, "one", "Issuer call", event_at=stream._shift(STAMP, 86400))
        self.assertEqual(item["cik"], CIK)
        source_role = listing("CLASS.B", "watchlist")
        current_role = listing("CLASS.A", "holding")
        with closing(db.connect(":memory:", fixture=True)) as conn:
            # Previously captured publisher items may lack a CIK.
            del item["cik"]
            stream.tick(conn, at=STAMP, sources={source.id: source}, scope=[source_role],
                        fetch=lambda *a, **kw: {"status": 200, "items": [item]})
            saved = conn.execute("SELECT payload FROM feed_observations").fetchone()
            self.assertEqual(json.loads(saved[0])["cik"], CIK)
            with patch.object(monitor_market, "scope", return_value=[current_role]):
                stream.reminders(conn, at=STAMP)
            notice = conn.execute("SELECT message FROM delivery_notices").fetchone()
            self.assertIn("CLASS.A NYSE STK USD (holding)", notice[0])
            self.assertNotIn("CLASS.B", notice[0])

    def test_legacy_issuer_identity_enrichment_does_not_realert(self):
        old = {"title": "8-K", "kind": "disclosure", "external_id": "one", "symbol": "CLASS.B"}
        with closing(db.connect(":memory:", fixture=True)) as conn, db.write(conn):
            for source, kind, symbol in (("sec:" + CIK, "disclosure", None), ("issuer_news", "issuer", "CLASS.B")):
                old_item = {**old, "kind": kind}
                stream.record(conn, source, old_item, received_at=STAMP, reason="Old baseline", baseline=True)
                updated = {**old_item, "symbol": symbol, "cik": CIK}
                self.assertFalse(stream.record(conn, source, updated, received_at=STAMP, reason="Same facts"))
                self.assertTrue(stream.record(conn, source, {**updated, "title": "Corrected 8-K"},
                                              received_at=STAMP, reason="Publisher correction"))
            self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 2)

    def test_freshness_at_48_hours_with_offset_and_date_precision(self):
        item = {"title": "Official release", "kind": "macro"}
        for published, expected in (("2026-12-03T00:01:00Z", "silent"),
                                    ("2026-12-02T22:34:59.999999-05:00", "silent"),
                                    ("2026-12-02T22:35:00-05:00", "alert"),
                                    ("2026-12-05T03:35:00.000001Z", "silent"),
                                    ("2026-12-03", "alert"), ("2026-12-02", "silent")):
            with self.subTest(published=published):
                self.assertEqual(stream._rule({**item, "published_at": published}, [], STAMP)[0], expected)
        self.assertEqual(stream._rule({**item, "published_at": "2026-12-01T10:00:00Z"},
                                      [], STAMP, previous=True)[0], "alert")

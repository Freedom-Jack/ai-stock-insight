"""Acceptance of the personal desk's deterministic phase-one monitoring path."""

from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from stockinsight import db, delivery, monitor_feeds as feeds, monitor_stream as stream, providers


START = db.instant("2026-12-01T12:00:00Z")
SCOPE = [{"symbol": "NVDA", "cik": "0001045810", "roles": ["watchlist"], "verified_listing": True,
          "company_name": "NVIDIA Corporation"}]


def story(key, title, **fields):
    return {"external_id": key, "title": title, "kind": "news", "status": "published",
            "url": "https://example.org/article/" + key, **fields}


class MonitorStreamTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "research.sqlite3"
        self.conn = self.enterContext(closing(db.connect(self.path, fixture=True)))
        self.source = feeds.SOURCES["bls_latest"]

    def poll(self, seconds, items=(), *, status=200, error=None, **metadata):
        def fetch(*args, **kwargs):
            if error:
                raise error
            return {"status": status, "items": items, **metadata}
        return stream.tick(self.conn, at=stream._shift(START, seconds), sources={self.source.id: self.source},
                           fetch=fetch, scope=SCOPE)

    def count(self, table):
        return self.conn.execute("SELECT count(*) FROM " + table).fetchone()[0]

    def state(self):
        return dict(self.conn.execute("SELECT * FROM feed_state WHERE source_id=?", (self.source.id,)).fetchone())

    def test_thousand_filings_silent_baseline_then_one_disclosure_even_after_restart(self):
        self.source = feeds.source_for_issuer("0001045810", "NVDA")
        rows = [story(str(i), f"10-Q · {i}", kind="disclosure", symbol="NVDA") for i in range(1002)]
        self.poll(0, rows, cursor="first")
        self.assertEqual((self.count("feed_observations"), self.count("delivery_notices")), (1002, 0))
        rows.insert(0, story("next", "8-K · next", kind="disclosure", symbol="NVDA"))
        self.conn.close()
        self.conn = self.enterContext(closing(db.connect(self.path)))
        self.poll(301, rows, cursor="second")
        self.poll(603, list(reversed(rows)), cursor="second")
        self.assertEqual((self.count("feed_editions"), self.count("delivery_notices")), (1003, 1))
        self.assertEqual(self.state()["cursor"], "second")

    def test_stable_bls_identity_reversion_and_304(self):
        item = story("indicator", "Latest indicators", kind="macro", summary="Initial value")
        self.poll(0, [item], etag='"one"')
        self.poll(601, [dict(item, summary="Revised value")], etag='"two"')
        changed = self.state()["last_change"]
        self.poll(1202, status=304)
        self.assertEqual(self.state()["etag"], '"two"')
        self.assertEqual(self.state()["last_change"], changed)
        self.assertNotEqual(self.state()["last_success"], changed)
        self.poll(1803, [item])
        editions = self.conn.execute("SELECT event_id,version FROM feed_editions ORDER BY version").fetchall()
        self.assertEqual(len({r["event_id"] for r in editions}), 1)
        self.assertEqual([r["version"] for r in editions], [1, 2, 3])
        first = stream.edition(self.conn, editions[0][0], 1)
        self.assertEqual(first["item"]["summary"], "Initial value")
        self.assertEqual(len(first["witnesses"]), 1)
        self.assertEqual(stream.history(self.conn, stream._shift(START, -1)), [])
        historic = stream.history(self.conn, stream._shift(START, 605))
        self.assertEqual([(r["version"], r["payload"]["summary"]) for r in historic], [(2, "Revised value")])

    def test_failure_keeps_last_success_retry_after_and_partial_transaction_rolls_back(self):
        self.poll(0, [], etag="confirmed", cursor="old")
        self.assertEqual(self.state()["coverage"], "empty")
        self.poll(601, [story("first","NVDA first"), {"external_id": "broken"}], cursor="wrong")
        self.assertEqual((self.state()["last_success"], self.state()["cursor"], self.state()["etag"]), (START,"old","confirmed"))
        self.assertEqual(self.count("feed_editions"), 1)  # source health only
        delayed = stream._shift(START, 10000)
        self.poll(5000, error=providers.SourceError("rate_limited", "HTTP 429", delayed))
        self.assertGreaterEqual(self.state()["next_due"], delayed)
        self.assertIsNone(self.poll(5001))
        self.assertEqual(self.count("delivery_notices"), 1)
        self.poll(20000, [], status=304)
        self.assertEqual(self.state()["coverage"], "empty")
        self.assertEqual(self.state()["failures"], 0)
        self.assertIsNotNone(self.state()["gap_at"])
        self.assertEqual(self.count("delivery_notices"), 2)

    def test_atomic_enqueue_failure_does_not_advance_source_checkpoint(self):
        self.poll(0, [], cursor="original")
        real = delivery.enqueue_monitor
        def fail_once(*args, **kw):
            if kw["title"] == "NVDA new":
                raise ValueError("Injected outbox failure")
            return real(*args, **kw)
        with patch.object(delivery, "enqueue_monitor", side_effect=fail_once):
            self.poll(610, [story("a", "NVDA new")], cursor="next")
        self.assertEqual(self.state()["cursor"], "original")
        self.assertIsNone(self.conn.execute("SELECT id FROM feed_observations WHERE external_id='a'").fetchone())
        self.poll(5000, [story("a", "NVDA new")], cursor="next")
        self.assertEqual(self.state()["cursor"], "next")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices WHERE title='NVDA new'").fetchone()[0], 1)

    def test_304_reuses_publisher_ttl_after_restart(self):
        self.poll(0, [], ttl_seconds=3600, etag="original")
        self.conn.close()
        self.conn = self.enterContext(closing(db.connect(self.path)))
        self.poll(3601, [], status=304)
        self.assertIsNone(self.poll(4300))
        self.assertEqual(self.state()["next_due"], stream._shift(START, 7201))

    def test_saving_sec_contact_releases_only_configuration_backoff(self):
        conn = self.enterContext(closing(db.connect(":memory:", fixture=False)))
        waiting = feeds.source_for_issuer("0001045810", "NVDA")
        throttled = feeds.source_for_issuer("0000789019", "MSFT")
        resume = stream._shift(START, 3600)
        for source, failure in ((waiting, providers.SourceError("unavailable", feeds.SEC_CONTACT_REQUIRED)),
                                (throttled, providers.SourceError("rate_limited", "HTTP 429", resume))):
            def fail(*args, **kwargs):
                raise failure

            stream.tick(conn, at=START, sources={source.id: source}, fetch=fail, scope=SCOPE)

        at = stream._shift(START, 2)
        sources = {source.id: source for source in (waiting, throttled)}
        with patch.object(providers, "sec_contact", return_value="sec-contact@example.org"), \
                patch.object(feeds, "fetch", return_value={"status": 200, "items": []}) as fetch:
            self.assertEqual(stream.tick(conn, at=at, sources=sources, scope=SCOPE), waiting.id)
            self.assertIsNone(stream.tick(conn, at=at, sources=sources, scope=SCOPE))
            fetch.assert_called_once()
        self.assertGreaterEqual(conn.execute("SELECT next_due FROM feed_state WHERE source_id=?",
                                             (throttled.id,)).fetchone()[0], resume)

    def test_reprints_unknown_leads_and_semantic_query_parameters(self):
        a = story("a", "NVIDIA statement", url="https://example.org/news?id=1")
        self.poll(0, [])
        self.poll(601, [a, story("old", "NVIDIA old story", published_at="2022-01-01"),
                        story("first", "New battery chemistry")])
        self.source = feeds.SOURCES["register"]
        self.poll(700, [story("b", "Syndicated heading", url=a["url"] + "&utm_medium=RSS")])
        self.poll(2600, [story("b", "Retitled syndication", url=a["url"] + "&utm_medium=RSS"),
                         story("c", "NVIDIA second statement", url="https://example.org/news?id=2")])
        self.assertEqual(self.count("feed_editions"), 4)
        self.assertEqual(self.count("delivery_notices"), 2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM feed_editions WHERE attention='candidate'").fetchone()[0], 1)

    def test_calendar_reschedule_cancel_and_lower_sequence_with_llm_off(self):
        self.source = feeds.SOURCES["bea_calendar"]
        event = story("uid", "GDP", kind="calendar", event_at=stream._shift(START, 83000), sequence=1,
                      precision="instant", status="confirmed")
        self.poll(0, [event])
        stream.reminders(self.conn, at=START)
        stream.reminders(self.conn, at=START)
        self.assertEqual(self.count("delivery_notices"), 1)
        self.poll(21601, [dict(event, sequence=2, event_at=stream._shift(START, 200000))])
        self.assertEqual(self.conn.execute("SELECT state FROM delivery_notices ORDER BY rowid").fetchone()[0], "expired")
        self.poll(43202, [dict(event, sequence=3, event_at=None, status="cancelled")])
        self.poll(64803, [event])
        self.assertIsNone(stream.reminders(self.conn, at=stream._shift(START, 160000)))
        self.assertEqual(self.count("feed_editions"), 3)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices WHERE state='pending'").fetchone()[0], 1)

    def test_halt_baseline_and_dated_trading_resumption(self):
        self.source = feeds.SOURCES["nasdaq_halts"]
        halt = story("halt", "NVDA halted", symbol="NVDA", kind="halt", halt_at=START, event_at=START,
                     status="halted")
        self.poll(0, [halt])
        self.assertTrue(stream.halted(self.conn, "NVDA", at=START))
        self.poll(61, [dict(halt, trade_at=stream._shift(START, 120), status="resumption_scheduled")])
        self.assertTrue(stream.halted(self.conn, "NVDA", at=stream._shift(START, 100)))
        self.assertFalse(stream.halted(self.conn, "NVDA", at=stream._shift(START, 130)))
        self.assertEqual(self.count("delivery_notices"), 1)

    def test_new_calendar_date_inside_window_gets_one_notice(self):
        self.source = feeds.SOURCES["bea_calendar"]
        self.poll(0, [])
        event = story("gdp", "GDP", kind="calendar", event_at=stream._shift(START, 24000),
                      precision="instant", status="confirmed")
        self.poll(21601, [event])
        stream.reminders(self.conn, at=stream._shift(START, 21602))
        self.assertEqual(self.count("delivery_notices"), 1)

    def test_busy_source_and_failed_source_do_not_block_another(self):
        second = feeds.SOURCES["fed_monetary"]
        claim = stream._claim(self.conn, {self.source.id: self.source}, START)
        self.assertIsNotNone(claim)
        self.assertIsNone(stream._claim(self.conn, {self.source.id: self.source}, START))
        self.assertEqual(stream._claim(self.conn, {self.source.id: self.source, second.id: second}, START)[0], second)
        self.assertTrue(stream._claim(self.conn, {self.source.id: self.source}, stream._shift(START, 241)))
        stream._finish(self.conn, *claim, START, SCOPE, result={"status": 200, "items": []})
        self.assertIsNone(self.state()["last_success"])

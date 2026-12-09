import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import db, delivery, impact_research, impact_watch, monitor_stream, universe


def at(hour):
    return f"2026-02-01T{hour:02}:00:00Z"


class ImpactWatchTest(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.folder) / "desk.db"
        self.conn = self.enterContext(closing(db.connect(self.path, fixture=True)))
        self.feed("trigger", 0, "River basin flood gates", "Forecast for the river basin.", status="confirmed")
        self.event = self.conn.execute("SELECT event_id FROM feed_editions").fetchone()[0]

    def feed(self, key, hour, title, text="", *, baseline=False, created_at=None, **fields):
        item = dict(kind="news", title=title, summary=text, external_id=key,
                    url="https://example.org/" + key, **fields)
        with db.write(self.conn):
            monitor_stream.record(self.conn, "replay", item, received_at=at(hour), reason="Replay", attention="silent",
                                  baseline=baseline, created_at=created_at)

    def start(self, budget=4):
        report = impact_research.run(self.conn, self.event, 1, cutoff=at(1), budget=budget)
        impact_watch.configure(self.conn, report["edition"], at=at(2))
        return report

    def report(self):
        watch, = impact_watch.tracked(self.conn)
        return impact_research.read(self.conn, watch["edition"])

    def test_silent_context_can_connect_an_older_issuer_after_enrollment(self):
        self.start()
        self.feed("supplier", 3, "Hydraulic pistons", "A manufacturer supplies hydraulic pistons.")
        impact_watch.tick(self.conn, at=at(4))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 0)
        self.feed("bridge", 5, "River basin flood gates", "The flood gates depend on hydraulic pistons.")
        impact_watch.tick(self.conn, at=at(5))
        report = self.report()
        change, = report["watch_changes"]
        self.assertEqual(change["url"], "https://example.org/supplier")
        bridge = next(d for d in report["findings"] if d["url"].endswith("/bridge"))
        self.assertEqual(change["via"], bridge["id"])
        self.assertEqual(change["received_at"], db.instant(at(3)))

    def test_publisher_correction_without_old_keywords_and_no_false_withdrawal(self):
        self.feed("company", 1, "River basin pump orders", "The supplier reports river basin pump sales.")
        old = self.start(budget=1)
        self.feed("context", 3, "River basin flood gates", "River basin flood gates in the January bulletin.")
        impact_watch.tick(self.conn, at=at(3))
        self.assertEqual(self.report()["edition"], old["edition"])
        self.feed("company", 4, "Withdrawal", "This document was released in error.")
        impact_watch.tick(self.conn, at=at(4))
        updated = self.report()
        self.assertEqual([c["kind"] for c in updated["watch_changes"]], ["source revision"])
        self.assertEqual(updated["findings"][0]["supersedes"], old["findings"][0]["id"])
        self.assertEqual(updated["previous_edition"], old["edition"])
        self.assertEqual(impact_research.read(self.conn, old["edition"]), old)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_unrelated_boilerplate_disclaimer_is_not_counterevidence(self):
        old = self.start()
        self.feed("bulletin", 3, "River basin flood gates",
                  "River basin records are available online. We do not provide investment advice.")
        impact_watch.tick(self.conn, at=at(4))
        self.assertEqual(self.report()["edition"], old["edition"])
        self.assertFalse(self.conn.execute("SELECT id FROM delivery_notices").fetchall())

    def test_corrects_a_cited_source_after_it_falls_outside_the_finding_budget(self):
        self.feed("company", 1, "River basin pump orders", "The supplier reports river basin pump sales.")
        old = self.start(budget=1)
        self.feed("interim", 3, "River basin flood gates", "River basin flood gates generated $12 million in sales.")
        impact_watch.tick(self.conn, at=at(4))
        trimmed = self.report()
        self.assertEqual([d["url"] for d in trimmed["findings"]], ["https://example.org/interim"])
        self.feed("company", 5, "Withdrawal", "This document was released in error.")
        impact_watch.tick(self.conn, at=at(6))
        corrected = self.report()
        self.assertEqual(corrected["previous_edition"], trimmed["edition"])
        self.assertEqual(corrected["watch_changes"][0]["superseded_edition"], old["edition"])
        self.assertEqual(corrected["findings"][0]["supersedes"], old["findings"][0]["id"])

    def test_reopening_an_older_edition_remembers_already_notified_facts(self):
        self.feed("company", 1, "River basin pumps", "The river basin supplier reports 15 pump sales.")
        old = self.start()
        self.feed("company", 3, "River basin pumps", "The river basin supplier reports 20 pump sales.")
        impact_watch.tick(self.conn, at=at(4))
        impact_watch.configure(self.conn, old["edition"], enabled=False, at=at(5))
        impact_watch.configure(self.conn, old["edition"], at=at(6))
        self.feed("company", 7, "River basin pumps", "The river basin supplier reports 20 pump sales. ")
        impact_watch.tick(self.conn, at=at(8))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 1)

    def test_future_version_is_deferred_and_cannot_supersede_a_newer_correction(self):
        original = self.start()
        self.feed("supplier", 3, "River basin contract", "The river basin supplier reports a $1 million contract.",
                  published_at=at(7))
        self.assertTrue(impact_watch.tick(self.conn, at=at(3)))
        self.assertFalse(impact_watch.tick(self.conn, at=at(4)))
        self.assertEqual(self.report()["edition"], original["edition"])
        self.feed("supplier", 5, "River basin contract", "The river basin supplier reports a $2 million contract.",
                  published_at=at(5))
        impact_watch.tick(self.conn, at=at(6))
        second = self.report()
        self.assertIn("$2 million", second["findings"][0]["text"])
        impact_watch.tick(self.conn, at=at(8))
        self.assertEqual(self.report()["edition"], second["edition"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 1)

    def test_restart_atomic_retry_and_concurrent_poll(self):
        old = self.start()
        self.feed("supplier", 3, "River basin pump sales", "The river basin supplier reports 20 pump sales.")
        with patch.object(delivery, "enqueue_monitor", side_effect=ValueError("simulated failure")):
            with self.assertRaisesRegex(ValueError, "simulated"):
                impact_watch.tick(self.conn, at=at(4))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM question_editions").fetchone()[0], 1)
        self.assertEqual(self.report()["edition"], old["edition"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM impact_watch_pending").fetchone()[0], 1)

        def tick(_):
            with closing(db.connect(self.path)) as other:
                return impact_watch.tick(other, at=at(5))

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(tick, range(2))), [False, True])
        notices = self.conn.execute("SELECT report_path FROM delivery_notices").fetchall()
        self.assertEqual([r[0] for r in notices], ["/monitor/impact/" + self.report()["edition"]])
        # A second URL, source title or transport check adds no independent business fact.
        self.feed("reprint", 6, "River basin reprint", "The river basin supplier reports 20 pump sales.")
        impact_watch.tick(self.conn, at=at(7))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 1)

    def test_disable_skips_backlog_reenable_only_future_receipts_and_structured_seed_change(self):
        original = self.start()
        self.feed("supplier", 3, "River basin pump sales", "The river basin supplier reports 20 pump sales.")
        impact_watch.configure(self.conn, original["edition"], enabled=False, at=at(4))
        self.assertEqual(impact_watch.tracked(self.conn), [])
        self.feed("supplier", 5, "River basin pump sales", "The river basin supplier reports 30 pump sales.")
        impact_watch.configure(self.conn, original["edition"], at=at(6))
        self.assertFalse(impact_watch.tick(self.conn, at=at(7)))
        self.feed("trigger", 8, "River basin flood gates", "Forecast for the river basin.", status="cancelled")
        impact_watch.tick(self.conn, at=at(9))
        report = self.report()
        self.assertEqual(report["version"], 2)
        self.assertEqual(report["seed"]["event_facts"]["status"], "cancelled")
        self.assertEqual([c["kind"] for c in report["watch_changes"]], ["trigger revision"])
        active = impact_watch.configure(self.conn, original["edition"], at=at(10))
        self.assertEqual(active["edition"], report["edition"])

    def test_first_feed_baseline_silent_and_commit_time_controls_linkage(self):
        old = self.start()
        self.feed("archived", 3, "River basin flood gates", "The river basin supplier builds hydraulic pistons.", baseline=True)
        self.assertFalse(impact_watch.tick(self.conn, at=at(3)))
        self.assertEqual(self.report()["edition"], old["edition"])
        self.feed("future-bridge", 3, "River basin flood gates", "These flood gates depend on steel lattice.", created_at=at(9))
        self.feed("producer", 4, "Steel lattice", "A supplier of steel lattice receives new orders.")
        impact_watch.tick(self.conn, at=at(5))
        self.assertEqual(self.report()["edition"], old["edition"])
        impact_watch.tick(self.conn, at=at(9))
        self.assertEqual(len(self.report()["watch_changes"]), 1)

    def test_as_of_membership_ignores_later_accepted_list(self):
        header = b"ticker,listing_exchange,security_type,currency\n"
        for hour, rows in [(1, b"EX,NASDAQ,STK,USD\n"), (8, b"EX,NASDAQ,STK,USD\nADDED,NASDAQ,STK,USD\n")]:
            with patch.object(db, "now", return_value=db.instant(at(hour))), \
                    patch.object(universe, "now", return_value=db.instant(at(hour))):
                self.assertEqual(universe.import_snapshot(self.conn, header + rows, complete=True)["state"], "complete")
        self.start()
        self.feed("supplier", 3, "River basin equipment",
                  "Example Industries Inc. supplies river basin pumps. Later Additions Inc. supplies river basin valves.")
        directory = [dict(name="Example Industries Inc.", ticker="EX", cik="0000000011"),
                     dict(name="Later Additions Inc.", ticker="ADDED", cik="0000000022")]
        with patch.object(impact_research, "_directory", return_value=directory):
            impact_watch.tick(self.conn, at=at(5))
        self.assertEqual({c["ticker"]: c["scope"] for c in self.report()["candidates"]},
                         {"EX": "watchlist", "ADDED": "outside_watchlist"})

    def test_schema_32_backup_upgrades_without_reclassifying_old_feed_receipts(self):
        path = Path(self.folder) / "before.db"
        restored = Path(self.folder) / "restored.db"
        with patch.object(db, "migrations", return_value=db.migrations()[:32]), closing(db.connect(path, fixture=True)) as c:
            self.assertEqual(c.execute("SELECT max(version) FROM migrations").fetchone()[0], 32)
            with db.write(c):
                c.execute("INSERT INTO feed_observations VALUES(1,'replay','old','original',?,'hash',?)",
                          (at(0), '{"title":"old", "kind":"news"}'))
                c.execute("""INSERT INTO feed_editions(event_id,version,observation_id,attention,reason)
                          VALUES('original',1,1,'silent','previously processed')""")
            with closing(sqlite3.connect(restored)) as copy:
                c.backup(copy)
        with closing(db.connect(restored)) as c:
            self.assertEqual(c.execute("SELECT max(version) FROM migrations").fetchone()[0], len(db.migrations()))
            self.assertEqual(tuple(c.execute("SELECT event_id,version,attention FROM feed_editions").fetchone()),
                             ("original", 1, "silent"))
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(c.execute("SELECT count(*) FROM impact_watch_pending").fetchone()[0], 0)

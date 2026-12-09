"""Accepted watchlists drive collection across restarts, independent of research goals."""

import json
import tempfile
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from stockinsight import db, evidence, goals, monitor, proactive, providers, sec_directory, supplier, universe
from tests.test_insight_evidence import sec_packet

HEADER = b"ticker,listing_exchange,security_type,currency\n"
NVDA = HEADER + b"NVDA,NASDAQ,STK,USD"
APPLE = HEADER + b"AAPL,NASDAQ,STK,USD"
START = db.instant("2026-11-24T12:00:00Z")


def schedules(conn):
    return {
        (s["instrument_id"], s["provider"]): (s["id"], s["enabled"], s["interval_minutes"], s["automatic"])
        for s in monitor.dashboard(conn)["schedules"]
    }


def directory(*rows):
    return json.dumps({"fields": ["cik", "name", "ticker", "exchange"], "data": rows}).encode()


class WatchlistMonitoringTests(unittest.TestCase):
    def test_foreground_upgrades_and_backfills_saved_membership_without_a_goal(self):
        class OneCycle:
            stopped = False

            def is_set(self):
                return self.stopped

            def wait(self, seconds):
                self.stopped = True

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "desk.sqlite"
            scripts = db.migrations()
            with (patch.object(db, "migrations", return_value=scripts[:scripts.index(sec_directory.SCHEMA)]),
                  closing(db.connect(path)) as old):
                universe.import_snapshot(old, NVDA, complete=True)
                item = universe.active_instruments(old)[0]["id"]
                off = monitor.configure(old, item, "cma_news", 1440, False)
                custom = monitor.configure(old, item, "fed_calendar", 10080, True)
            with (patch.object(providers, "sec_contact", return_value=None),
                  patch.object(monitor, "_capture", return_value={"status": "ok"}),
                  patch.object(supplier, "tick", return_value=None)):
                monitor.run_foreground(path, OneCycle())
                with closing(db.connect(path)) as conn:
                    current = schedules(conn)
                    self.assertFalse(goals.active(conn))
                    self.assertEqual(current[item, "issuer_news"][1:], (1, 240, True))
                    self.assertEqual(current[item, "cma_news"], (off, 0, 1440, False))
                    self.assertEqual(current[item, "fed_calendar"], (custom, 1, 10080, False))
                    proactive.tick(conn)
                    self.assertEqual(schedules(conn), current)
                    self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_candidates_shared_membership_removal_and_readdition(self):
        with closing(db.connect(":memory:")) as conn, patch.object(providers, "sec_contact", return_value=None):
            for source in ("alpha", "beta"):
                universe.import_snapshot(conn, NVDA, source_id=source, complete=True)
            item = universe.active_instruments(conn)[0]["id"]
            manual = monitor.configure(conn, item, "issuer", 720, True, at=START)
            proactive.tick(conn, at=START)
            first = schedules(conn)
            self.assertEqual(len(first), 7)
            for source in ("cisa_news", "openai_news"):
                self.assertEqual(first[universe.MARKET_SUBJECT, source][1:], (1, 15, True))
            self.assertEqual(first[item, "cma_cases"][1:], (1, 240, True))
            universe.import_snapshot(conn, HEADER + b"MSFT,NASDAQ,STK,USD", source_id="alpha", complete=False)
            universe.import_snapshot(conn, b"ticker,password\nFAKE,private", source_id="alpha", complete=True)
            for source in ("alpha", "beta"):
                removal = universe.import_snapshot(conn, HEADER, source_id=source, complete=True)
                self.assertTrue(removal["confirmable"])
                proactive.tick(conn, at=START)
                self.assertEqual(schedules(conn), first)
                universe.accept_candidate(conn, removal["id"])
                if source == "alpha":
                    proactive.tick(conn, at=START)
                    self.assertEqual(schedules(conn), first)
            with patch.object(monitor, "_capture", return_value={"status": "ok"}) as capture:
                self.assertEqual(monitor.tick(conn, at=START), "completed")
                self.assertEqual(capture.call_args.args[1]["id"], universe.MARKET_SUBJECT)
            self.assertEqual({row["instrument_id"] for row in monitor.dashboard(conn)["next_checks"]},
                             {universe.MARKET_SUBJECT})
            self.assertIsNotNone(proactive.operational_receipts(conn)["local_schedule"]["next_source_due"])
            proactive.tick(conn, at=START)
            self.assertEqual(schedules(conn)[item, "issuer_news"][1], 0)
            self.assertFalse(conn.execute(
                "SELECT 1 FROM monitor_occurrences WHERE schedule_id=? AND status='pending'",
                (first[item, "issuer_news"][0],),
            ).fetchone())
            universe.import_snapshot(conn, NVDA, source_id="beta", complete=True)
            proactive.tick(conn, at=START)
            resumed = schedules(conn)
            self.assertEqual(resumed[item, "issuer"], (manual, 1, 720, False))
            self.assertEqual(resumed[item, "issuer_news"][1:], (1, 240, True))
            self.assertNotEqual(resumed[item, "issuer_news"][0], first[item, "issuer_news"][0])

    def test_directory_match_drives_a_real_sec_adapter_and_new_members_reuse_the_directory(self):
        self.stamp = START
        payload = directory([320193, "Apple Inc.", "AAPL", "Nasdaq"], [723125, "Micron", "MU", "Nasdaq"])
        with (closing(db.connect(":memory:")) as conn, patch.object(providers, "sec_contact", return_value="test@example.org"),
              patch.object(evidence, "now", side_effect=lambda: self.stamp),
              patch.object(sec_directory, "now", side_effect=lambda: self.stamp)):
            universe.import_snapshot(conn, APPLE, complete=True)
            with patch.object(providers, "_fetch", return_value=payload) as fetch:
                self.assertTrue(sec_directory.tick(conn))
                fetch.assert_called_once_with("www.sec.gov", "/files/company_tickers_exchange.json",
                                              headers={"User-Agent": "StockInsight/1.0 test@example.org"})
            apple = universe.active_instruments(conn)[0]
            self.assertEqual((apple["cik"], apple["identity_source"]), ("0000320193", sec_directory.URL))
            proactive.tick(conn, at=START)
            self.assertEqual({p for _, p in schedules(conn)}, {"fed_calendar", "sec_filing", "sec_index", "sec",
                                                              "sec_operating", "cma_cases", "cisa_news", "openai_news"})
            self.assertEqual(schedules(conn)[apple["id"], "sec_index"][2], 60)
            for provider in ("fed_calendar", "sec_filing", "sec_index", "cma_cases", "sec_operating", "cisa_news", "openai_news"):
                target = universe.MARKET_SUBJECT if provider in ("cisa_news", "openai_news") else apple["id"]
                monitor.configure(conn, target, provider, 1440, False, at=START)
            self.stamp = monitor._stamp(START, timedelta(seconds=2))
            facts = sec_packet()
            facts["cik"] = 320193
            for fact in facts["units"]["USD"]:
                fact["accn"] = "0000320193-24-000001"
            with patch.object(providers, "_fetch", return_value=json.dumps(facts).encode()) as fetch:
                run = monitor.tick(conn, at=self.stamp, detail=True)
                self.assertEqual((run["provider"], run["status"]), ("sec", "completed"))
                self.assertIn("/CIK0000320193/", fetch.call_args.args[1])
            receipt = conn.execute("SELECT * FROM source_checks WHERE id=?", (run["source_check_id"],)).fetchone()
            self.assertEqual((receipt["status"], receipt["instrument_id"]), ("ok", apple["id"]))
            self.assertEqual(monitor.dashboard(conn)["events"][0]["instrument_id"], apple["id"])
            universe.import_snapshot(conn, APPLE + b"\nMU,NASDAQ,STK,USD", complete=True)
            with patch.object(providers, "_fetch") as fetch:
                self.assertTrue(sec_directory.tick(conn))
                self.assertIsNone(sec_directory.tick(conn))
                fetch.assert_not_called()
            apple_again, micron = universe.active_instruments(conn)
            self.assertEqual(apple_again["company_id"], apple["company_id"])
            self.assertEqual(micron["cik"], "0000723125")

    def test_retry_keeps_verified_identity_and_later_conflict_withdraws_routes(self):
        self.stamp = START
        with (closing(db.connect(":memory:")) as conn, patch.object(providers, "sec_contact", return_value="test@example.org"),
              patch.object(evidence, "now", side_effect=lambda: self.stamp),
              patch.object(sec_directory, "now", side_effect=lambda: self.stamp)):
            universe.import_snapshot(conn, APPLE, complete=True)
            original = directory([320193, "Apple", "AAPL", "Nasdaq"])
            with patch.object(providers, "_fetch", return_value=original):
                sec_directory.tick(conn)
            listing = universe.active_instruments(conn)[0]
            proactive.tick(conn, at=self.stamp)
            self.stamp = monitor._stamp(START, timedelta(days=1))
            retry_at = monitor._stamp(self.stamp, timedelta(hours=2))
            with patch.object(providers, "_fetch", side_effect=providers.SourceError("rate_limited", "Busy", retry_at)) as wire:
                sec_directory.tick(conn)
                self.stamp = monitor._stamp(self.stamp, timedelta(hours=1))
                sec_directory.tick(conn)
                wire.assert_called_once()
            self.assertEqual(universe.instrument(conn, listing["id"])["cik"], listing["cik"])
            self.stamp = retry_at
            with patch.object(providers, "_fetch", return_value=b'{"fields":[],"data":[]}'):
                sec_directory.tick(conn)
            self.assertEqual(sec_directory.last_check(conn)["status"], "error")
            self.assertEqual(universe.instrument(conn, listing["id"])["cik"], listing["cik"])
            self.stamp = monitor._stamp(self.stamp, timedelta(minutes=15))
            conflict = directory([1, "Other issuer", "AAPL", "Nasdaq"], [2, "Another issuer", "AAPL", "Nasdaq"])
            with patch.object(providers, "_fetch", return_value=conflict):
                sec_directory.tick(conn)
            updated = universe.instrument(conn, listing["id"])
            self.assertEqual((updated["cik"], updated["company_id"]), (None, listing["company_id"]))
            proactive.tick(conn, at=self.stamp)
            self.assertEqual(schedules(conn)[listing["id"], "sec"][1], 0)
            self.assertIn("no longer confirms", monitor.dashboard(conn)["issuer_gaps"][0]["reason"])
            self.stamp = monitor._stamp(self.stamp, timedelta(days=1))
            with patch.object(providers, "_fetch", return_value=original):
                sec_directory.tick(conn)
            self.assertEqual(universe.instrument(conn, listing["id"])["cik"], listing["cik"])
            proactive.tick(conn, at=self.stamp)
            self.assertEqual(schedules(conn)[listing["id"], "sec"][1], 1)

    def test_directory_in_flight_binds_only_current_membership_and_other_worker_reuses_request(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(providers, "sec_contact", return_value="test@example.org"):
            path = Path(folder) / "desk.sqlite"
            with closing(db.connect(path)) as first, closing(db.connect(path)) as second:
                universe.import_snapshot(first, APPLE, complete=True)
                apple = universe.active_instruments(first)[0]["id"]

                def respond(*args, **kwargs):
                    self.assertFalse(first.in_transaction)
                    self.assertIsNone(sec_directory.tick(second))
                    proposal = universe.import_snapshot(second, HEADER + b"MU,NASDAQ,STK,USD", complete=True)
                    universe.accept_candidate(second, proposal["id"])
                    return directory([320193, "Apple", "AAPL", "Nasdaq"], [723125, "Micron", "MU", "Nasdaq"])

                with patch.object(providers, "_fetch", side_effect=respond) as fetch:
                    self.assertTrue(sec_directory.tick(first))
                    fetch.assert_called_once()
                self.assertIsNone(universe.instrument(second, apple, active=False)["company_id"])
                self.assertEqual(universe.active_instruments(second)[0]["cik"], "0000723125")

    def test_partial_identities_other_markets_and_missing_contact_show_gaps(self):
        entries = APPLE + b"\nAAPL,NYSE,STK,USD\nBND,NASDAQ,ETF,USD\nSHOP,TSX,STK,CAD\nTSLA,,,"
        with closing(db.connect(":memory:")) as conn, patch.object(providers, "_fetch") as fetch:
            universe.import_snapshot(conn, entries, complete=True)
            with patch.object(providers, "sec_contact", return_value=None):
                sec_directory.tick(conn)
                proactive.tick(conn, at=START)
                gaps = monitor.dashboard(conn)["issuer_gaps"]
                self.assertEqual(len(gaps), 5)
                self.assertTrue(any("SEC_CONTACT" in g["reason"] for g in gaps))
                self.assertTrue(any("complete watchlist snapshot" in g["reason"] for g in gaps))
                fetch.assert_not_called()
            fetch.return_value = directory([320193, "Apple", "AAPL", "Nasdaq"], [42, "ETF", "BND", "Nasdaq"])
            with patch.object(providers, "sec_contact", return_value="test@example.org"):
                sec_directory.tick(conn)
                identified = [(i["ticker"], i["listing_exchange"]) for i in universe.active_instruments(conn) if i["cik"]]
                self.assertEqual(identified, [("AAPL", "NASDAQ")])
                self.assertEqual(len(monitor.dashboard(conn)["issuer_gaps"]), 4)
                with closing(db.connect(":memory:", fixture=True)) as fixture:
                    universe.import_snapshot(fixture, APPLE, complete=True)
                    sec_directory.tick(fixture)
                fetch.assert_called_once()

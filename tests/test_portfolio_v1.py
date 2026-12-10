import json
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stockinsight import db, portfolio, universe
from stockinsight.portfolio_market import freeze_watchlist, named_model


DAYS = ["2024-01-02", "2024-01-03", "2024-01-04"]
CUTOFF = "2024-01-04T22:00:00Z"


def packet():
    prices = {"AAA": [100, 90, 90], "BBB": [100, 80, 80], "SPY": [100, 95, 100]}
    return {"version": 1, "kind": "private holdings", "position_source": "user ledger", "currency": "USD",
            "as_of": CUTOFF, "calendar": DAYS, "return_basis": "price",
            "positions": {"AAA": 50, "CASH": 50}, "series": {s: dict(zip(DAYS, v)) for s, v in prices.items()}}


class PortfolioTests(unittest.TestCase):
    def test_private_snapshot_two_funding_choices_and_missing_prices(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = packet()
            ref = portfolio.register(root, original)
            options, gaps = portfolio.funding_alternatives(original, "BBB", "AAA", 20)
            self.assertFalse(gaps)
            scenario = {"kind": "historical_worst", "benchmark": "SPY", "count": 1}
            result = portfolio.compare(root, ref, options, scenario, CUTOFF)
            self.assertAlmostEqual(result["baseline"]["loss"], 5)
            for row, expected in zip(result["alternatives"], [9, 7], strict=True):
                self.assertAlmostEqual(row["after"]["loss"], expected)
            self.assertEqual(result, portfolio.read_report(root, result["report_ref"]))
            self.assertEqual(portfolio.load_snapshot(root, ref), original)
            original["series"]["BBB"].pop(DAYS[1])
            missing = portfolio.analyze(original, options, scenario, CUTOFF)
            self.assertEqual(missing["status"], "partial")
            self.assertIsNone(missing["alternatives"][0]["after"]["loss"])
            funding = {"buy": "BBB", "sell": "CCC", "amount": 45}
            partial = portfolio.compare(root, ref, [], scenario, CUTOFF, funding=funding)
            self.assertEqual(partial["status"], "partial")
            self.assertEqual(partial["funding"], dict(funding, unavailable=["Insufficient CCC balance."]))
            self.assertEqual(partial, portfolio.read_report(root, partial["report_ref"]))
            different = portfolio.compare(root, ref, [], scenario, CUTOFF, funding={**funding, "sell": "DDD"})
            self.assertNotEqual(different["report_ref"], partial["report_ref"])
            with self.assertRaisesRegex(ValueError, "Insufficient CASH balance.*Insufficient AAA balance"):
                portfolio.compare(root, ref, [], scenario, CUTOFF, funding={"buy": "BBB", "sell": "AAA", "amount": 70})
            with self.assertRaises(ValueError):
                portfolio.compare(root, ref, options, scenario, "2024-01-05T22:00:00Z")
            (root / "snapshots" / (ref + ".json")).write_text(json.dumps(original))
            with self.assertRaisesRegex(ValueError, "checksum"):
                portfolio.load_snapshot(root, ref)

    def test_named_list_model_uses_frozen_local_archive_and_preserves_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def save(name, payload):
                (root / name).write_text(json.dumps(payload), encoding="utf-8")
            save("listing-directory.json", {"symbols": {"BBB": ["BBB", "B Corp", "NASDAQ", False]}, "editions": {}})
            save("splits.json", {})
            save("manifest.json", {"provider": "local", "revision": "test", "retrieved_at": CUTOFF,
                "data_url": "local", "requested_days": DAYS, "days": DAYS, "split_file": "splits.json"})
            for n, day in enumerate(DAYS):
                save(day + ".json", {"BBB": 100 + n})
            with patch("stockinsight.portfolio_market.sessions", return_value=DAYS):
                model = freeze_watchlist([{"ticker": "BBB", "listing_exchange": "NASDAQ"}, {"ticker": "AAA"}],
                    as_of=CUTOFF, window=2, capital=100, benchmarks=[], archive=root / "manifest.json", membership_as_of=CUTOFF)
            self.assertEqual(list(model["positions"].items()), [("BBB", 50), ("AAA", 50)])
            self.assertEqual(model["kind"], "equal_weight_watchlist")
            self.assertIn("gap", model["sources"]["AAA"])
            with self.assertRaisesRegex(ValueError, "membership"):
                portfolio.validate(dict(model, membership_as_of="2024-02-01T00:00:00Z"))
            model["acquisition"]["market_archive"]["retrieved_at"] = "2024-02-01T00:00:00Z"
            with self.assertRaisesRegex(ValueError, "price archive"):
                portfolio.validate(model)

    def test_cutoff_uses_latest_already_accepted_snapshot_and_its_original_identity(self):
        with closing(db.connect(":memory:")) as conn:
            accepted = "2024-01-03T22:00:00.000000Z"
            with patch.object(universe, "now", return_value=accepted):
                first = universe.import_snapshot(conn, b"ticker\nBBB\nAAA", source_id="list", complete=True)
            with patch.object(universe, "now", return_value="2024-02-01T22:00:00.000000Z"):
                universe.import_snapshot(conn, b"ticker\nAAA\nBBB\nCCC", source_id="list", complete=True)
            conn.execute("UPDATE instruments SET listing_exchange='NYSE' WHERE ticker='BBB'")
            params = {"window": 2, "capital": 100, "benchmarks": [], "archive": None}
            frozen = named_model(conn, "list", as_of=CUTOFF, **params)
            self.assertEqual(frozen["watchlist_snapshot"], first["id"])
            self.assertEqual(frozen["membership_as_of"], accepted)
            self.assertEqual(list(frozen["positions"]), ["BBB", "AAA"])
            self.assertIsNone(frozen["model_members"][0]["listing_exchange"])
            with self.assertRaises(ValueError):
                named_model(conn, "list", as_of="2024-01-02T00:00:00Z", **params)

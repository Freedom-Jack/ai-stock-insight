import asyncio
import base64
import json
import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

from stockinsight import assistant_mcp, db, portfolio
from stockinsight.portfolio_market import sessions
from stockinsight.portfolio_bulk import from_bulk
from stockinsight.portfolio_upstream import wallet_packet


DAYS = ["2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06"]
CUTOFF = "2026-10-06T22:00:00Z"
SCENARIO = {"kind": "historical_worst", "benchmark": "NVDA", "window": 3, "count": 2,
            "focus": ["NVDA", "LITE", "COHR"]}
TRADES = [{"name": "cash", "changes": {"CASH": -5000, "LITE": 5000}},
          {"name": "swap", "changes": {"COHR": -5000, "LITE": 5000}}]


def price_series(daily):
    prices = [100]
    for r in daily:
        prices.append(prices[-1] * (1 + r))
    return dict(zip(DAYS, prices))


def packet():
    return {"version": 1, "kind": "ledger_holdings", "position_source": "test ledger", "return_basis": "price",
            "as_of": CUTOFF, "currency": "USD", "calendar": DAYS, "positions": {"NVDA": 20000, "COHR": 10000, "CASH": 70000},
            "series": {s: price_series(r) for s, r in {"NVDA": [-.10, -.06, .04], "COHR": [-.09, -.08, -.18],
                                                       "LITE": [-.07, -.04, -.30]}.items()}}


class PortfolioCalculation(unittest.TestCase):
    def test_bulk_split_exdate_and_reused_symbol(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def save(name, obj):
                (root / name).write_text(json.dumps(obj), encoding="utf-8")
            save("listing-directory.json", {"symbols": {"AB": ["AB", "A company", "NASDAQ", False]}, "editions": {}})
            save("actions.json", {DAYS[2]: [["AB", 2, 1]]})
            save("manifest.json", {"provider": "test", "data_url": "local", "revision": "frozen", "retrieved_at": CUTOFF,
                                   "days": DAYS, "requested_days": DAYS, "split_file": "actions.json"})
            for day, price in zip(DAYS, [12, 100, 51, 52]):
                save(day + ".json", {"AB": price})
            series, sources, _ = from_bulk(root / "manifest.json", [{"ticker": "AB"}], DAYS, [], {
                "AB": {"symbol": "AB", "first_session": DAYS[1], "source": "issuer listing notice"}})
            self.assertEqual(series["AB"], {DAYS[1]: 50, DAYS[2]: 51, DAYS[3]: 52})
            self.assertEqual(sources["AB"]["exchange_mic"], "XNAS")

    def test_browser_import_funded_trade_download_and_csrf(self):
        from fastapi.testclient import TestClient
        from stockinsight.web import application
        with tempfile.TemporaryDirectory() as temp:
            location = Path(temp) / "research.sqlite3"
            origin = "http://127.0.0.1:8765"
            key = base64.b64encode(b"research:local").decode()
            client = TestClient(application(location, 8765, "local"), base_url=origin,
                                headers={"Authorization": "Basic " + key})
            initial = client.get("/portfolio")
            csrf = re.search(r'name="csrf" value="([^"]+)"', initial.text)[1]
            self.assertEqual(client.post("/portfolio/import", data={"csrf": csrf, "packet": "{}"}).status_code, 403)
            imported = client.post("/portfolio/import", headers={"Origin": origin},
                                    data={"csrf": csrf, "packet": json.dumps(packet())})
            self.assertEqual(imported.status_code, 200)
            ref = re.search(r'<option value="([0-9a-f]{64})"', imported.text)[1]
            compared = client.post("/portfolio/analyze", headers={"Origin": origin}, data={"csrf": csrf,
                  "snapshot_ref": ref, "benchmark": "NVDA", "count": 2, "sell": "COHR", "buy": "LITE", "amount": 5000})
            self.assertIn("-150.00", compared.text)
            export = re.search(r'href="(/portfolio/reports/[0-9a-f]{64})"', compared.text)[1]
            self.assertIn("2,450.00", client.get(export).text)
            self.assertEqual(client.get(export).headers["cache-control"], "no-store")
            client.close()

    def test_design_example_same_dates_sign_and_contributions(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("unexpected upstream read")):
            result = portfolio.analyze(packet(), TRADES, SCENARIO, CUTOFF)
        self.assertEqual(result["selected_dates"], DAYS[1:3])
        self.assertAlmostEqual(result["baseline"]["loss"], 2450)
        self.assertAlmostEqual(result["baseline"]["daily_loss"][DAYS[1]], 2900)
        for row, loss, delta in zip(result["alternatives"], [2725, 2300], [275, -150]):
            self.assertAlmostEqual(row["after"]["loss"], loss)
            self.assertAlmostEqual(row["incremental"]["loss"], delta)
            self.assertAlmostEqual(sum(row["incremental"]["contributions"].values()), delta)

    def test_missing_candidate_missing_unchanged_position_and_benchmark(self):
        data = packet()
        del data["series"]["LITE"][DAYS[1]]
        result = portfolio.analyze(data, TRADES, SCENARIO, CUTOFF)
        self.assertAlmostEqual(result["baseline"]["loss"], 2450)
        self.assertIsNone(result["alternatives"][0]["after"]["loss"])
        self.assertEqual(result["alternatives"][0]["after"]["missing"]["LITE"], DAYS[1:3])
        data = packet()
        data["positions"]["UNKNOWN"] = 10000
        result = portfolio.analyze(data, TRADES, SCENARIO, CUTOFF)
        self.assertIsNone(result["baseline"]["loss"])
        self.assertAlmostEqual(result["risk"][0]["covered_fraction"], 100000 / 110000)
        self.assertAlmostEqual(result["alternatives"][1]["incremental"]["loss"], -150)
        del data["series"]["NVDA"][DAYS[0]]
        result = portfolio.analyze(data, TRADES, SCENARIO, CUTOFF)
        self.assertEqual(result["status"], "benchmark_gap")
        self.assertFalse(result["selected_dates"])

    def test_self_funding_cutoff_weights_and_tie_break(self):
        data = packet()
        for changes in ({"CASH": -71000, "LITE": 71000}, {"COHR": -1000, "LITE": 500}):
            with self.assertRaises(ValueError):
                portfolio.analyze(data, [{"name": "bad", "changes": changes}], SCENARIO, CUTOFF)
        with self.assertRaises(ValueError):
            portfolio.analyze(data, [], SCENARIO, "2026-10-05T22:00:00Z")
        data["series"]["NVDA"] = dict.fromkeys(DAYS, 10)
        data["unit"] = "weight"
        data["positions"] = {"NVDA": .5, "CASH": .5}
        result = portfolio.analyze(data, [], SCENARIO, CUTOFF)
        self.assertEqual(result["selected_dates"], DAYS[1:3])
        self.assertEqual(result["risk"][0]["annualized_volatility"], 0)
        self.assertIsNone(result["risk"][0]["focus_pairs"][0]["pearson"])

    def test_shock_interval_and_missing_assumption(self):
        scenario = {"kind": "shock", "shocks": {"COHR": [-.20, -.10], "LITE": [-.1, .05]},
                    "assumption": "illustrative equity returns", "horizon": "one day"}
        result = portfolio.analyze(packet(), TRADES, scenario, CUTOFF)
        self.assertIsNone(result["baseline"]["loss_range"])
        self.assertEqual(result["alternatives"][1]["incremental"]["loss_range"], [-1250, 0])
        self.assertEqual(result["baseline"]["missing"], ["NVDA"])

    def test_disclosure_note_preserves_source_and_cutoff(self):
        data = packet()
        note = {"symbols": ["NVDA", "LITE"], "url": "https://issuer.example/disclosure", "published": DAYS[0],
                "observation": "An issuer announced a purchase commitment."}
        data["source_notes"] = [note]
        result = portfolio.analyze(data, [], SCENARIO, CUTOFF)
        self.assertEqual(result["source_notes"], [note])
        self.assertEqual(result["relationships"], [])
        note["published"] = "2026-10-07"
        with self.assertRaisesRegex(ValueError, "publication date"):
            portfolio.analyze(data, [], SCENARIO, CUTOFF)

    def test_calendar_includes_previous_close_and_observes_early_close(self):
        self.assertEqual(sessions("2025-11-28T17:59:00Z", 1)[-1], "2025-11-26")
        self.assertEqual(sessions("2025-11-28T18:00:00Z", 1)[-1], "2025-11-28")

    def test_cold_replay_uses_the_registered_exchange_calendar(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = {**packet(), "calendar_name": "XNYS"}
            ref = portfolio.register(root, data)
            with patch("stockinsight.portfolio_market.sessions", side_effect=AssertionError("calendar rebuilt in MCP")):
                output = portfolio.compare(root, ref, TRADES, SCENARIO, CUTOFF)
            self.assertAlmostEqual(output["baseline"]["loss"], 2450)
            data["calendar"] = DAYS[:-1]
            data["series"] = {}
            with self.assertRaisesRegex(ValueError, "completed exchange"):
                portfolio.register(root, data)

    def test_private_store_mcp_permissions_and_stable_receipt(self):
        with tempfile.TemporaryDirectory() as temp, closing(db.connect(Path(temp) / "research.sqlite3")) as conn:
            root = portfolio.store_root(conn)
            ref = portfolio.register(root, packet())
            args = dict(snapshot_ref=ref, as_of=CUTOFF, scenario=SCENARIO, alternatives=TRADES)
            call = {"name": "analyze_portfolio_change", "arguments": args}
            with patch("stockinsight.assistant.profile", return_value={"enabled": True, "replay_clock": None}):
                self.assertNotIn(call["name"], [t["name"] for t in assistant_mcp.rpc(conn, "tools/list", {})["tools"]])
                with self.assertRaises(ValueError):
                    assistant_mcp.rpc(conn, "tools/call", call)
                self.assertIn(call["name"], [t["name"] for t in assistant_mcp.rpc(conn, "tools/list", {}, portfolio_access=True)["tools"]])
                returned = assistant_mcp.rpc(conn, "tools/call", call, portfolio_access=True)
                self.assertFalse(returned["isError"])
            self.assertEqual(json.loads(returned["content"][0]["text"]), portfolio.compare(root, **args))
            self.assertEqual(conn.execute("SELECT count(*) FROM receipts").fetchone()[0], 0)
            with self.assertRaises(ValueError):
                portfolio.load_snapshot(root, "../research.sqlite3")
            portfolio.snapshot_path(root, ref).write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checksum"):
                portfolio.compare(root, **args)

    def test_recheck_keeps_original_funding_and_tracks_changed_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = packet()
            before = portfolio.compare(root, portfolio.register(root, data), TRADES, SCENARIO, CUTOFF)
            data["as_of"] = "2026-10-07T22:00:00Z"
            data["positions"].update(CASH=69000, NVDA=21000)
            data["relationships"] = [{"symbol": "NVDA", "relation": "customer", "entity": "X", "version": "v1"}]
            result = portfolio.recheck(root, before["report_ref"], portfolio.register(root, data))
            self.assertEqual(result["positions_changed"], ["CASH", "NVDA"])
            self.assertEqual(result["new_or_revised_evidence"][0][-1], "v1")
            new = portfolio.read_report(root, result["current_report"])
            self.assertEqual(new["requested_alternatives"], TRADES)
            self.assertEqual(new["selected_dates"], before["selected_dates"])

    def test_wealthfolio_reads_exact_assets_cash_fx_and_candidates(self):
        async def upstream(tool, args):
            if tool == "get_holdings":
                return {"currency": "USD", "totalValue": 500, "holdings": [{"symbol": "AB", "assetId": "a1",
                    "currency": "USD", "marketValueBase": 500, "holdingType": "Security"}]}
            if tool == "get_cash_balances":
                return {"baseCurrency": "USD", "grandTotalBase": "100", "accounts": [{"totalBaseCurrency": 100,
                        "status": "ready", "balances": [{"amount": 100, "currency": "USD"}]}]}
            if tool == "get_asset":
                return {"asset": {"assetId": "a2", "symbol": "CD"}}
            if tool == "get_exchange_rates":
                return {"rates": [{"from": "EUR", "to": "USD", "date": d, "rate": str(v)}
                                   for d, v in zip(DAYS, [1.1, 1.15, 1.2, 1.25])]}
            self.assertEqual(tool, "get_quote_history")
            return {"assetId": args["assetId"], "quoteCurrency": "EUR", "quotes": [
                {"date": d, "close": 100, "currency": "EUR", "source": "P"} for d in DAYS]}
        reader = AsyncMock(side_effect=upstream)
        data = asyncio.run(wallet_packet(reader, days=DAYS, as_of=CUTOFF, quote_source="P", basis="split-adjusted-price",
                                         candidates=["CD"]))
        portfolio.validate(data)
        self.assertEqual(data["positions"], {"AB": 500, "CASH": 100})
        self.assertEqual(data["series"]["CD"][DAYS[-1]], 125)
        self.assertEqual(reader.await_count, 6)

import json
import os
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from stockinsight import db, monitor_market as market, monitor_market_scope as broker, universe
from stockinsight.providers import SourceError


HEADER = b"ticker,listing_exchange,security_type,currency\n"
ENV = {"APCA_API_KEY_ID": "fixture", "APCA_API_SECRET_KEY": "fixture",
       "STOCKINSIGHT_IBKR_WATCHLIST_IDS": "", "STOCKINSIGHT_IBKR_POSITIONS_ACCOUNT": ""}
START = db.instant("2026-12-04T15:00:00Z")
RULES = {"price_pct": 3, "gap_pct": 5, "cooldown_seconds": 1800, "volume_ratio": 5}


def shift(stamp, seconds):
    return db.instant((datetime.fromisoformat(stamp) + timedelta(seconds=seconds)).isoformat())


def bar(stamp, close, volume=50):
    return {"t": shift(stamp, -60), "o": close, "c": close, "v": volume}


class MonitorMarketTests(unittest.TestCase):
    def test_regular_calendar_and_quality_blocks(self):
        self.assertIsNone(market.session("2026-11-26T15:30:00Z"))  # Thanksgiving.
        self.assertEqual(market.session("2026-11-27T15:00:00Z")[1].hour, 18)
        self.assertEqual(market.session("2026-07-06T15:00:00Z")[0].hour, 13)
        with closing(db.connect(":memory:")) as conn:
            universe.import_snapshot(conn, HEADER + b"NVDA,NASDAQ,STK,USD", complete=True)
            r = market.scope(conn)[0]
            def arrive(b, t=START):
                with db.write(conn):
                    return market.observe(conn, r, b, t, thresholds=RULES)
            self.assertEqual(arrive(None), "no_bar")
            self.assertEqual(arrive({"p": 1, "t": START}), "invalid_trade_bar")
            self.assertEqual(arrive(dict(bar(START, 10), t=shift(START, -600))), "stale_or_frozen")
            self.assertEqual(arrive(bar(shift(START, 120), 50)), "invalid_exchange_time")
            self.assertEqual(arrive(bar(START, 100)), "fresh")
            self.assertEqual(arrive(bar(START, 1)), "no_new_bar")
            self.assertEqual(arrive(bar(shift(START, -60), 1)), "out_of_order")
            after = "2026-11-27T19:00:00Z"
            self.assertEqual(arrive(bar(after, 1), after), "outside_regular_session")
            self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 0)

    def test_replay_volume_price_cooldown_and_source_receipt(self):
        with closing(db.connect(":memory:")) as conn, patch.dict(os.environ, ENV):
            universe.import_snapshot(conn, HEADER + b"NVDA,NASDAQ,STK,USD", complete=True)
            for index in range(13):
                stamp = shift(START, index * 60)
                close = 100 if index < 10 else 106 if index == 10 else 113
                item = bar(stamp, close, 300 if index >= 10 else 50)
                def fetch(path, headers):
                    self.assertEqual(parse_qs(urlsplit(path).query)["feed"], ["iex"])
                    return {"bars": {"NVDA": item, "SPY": bar(stamp, 200 if index < 10 else 201)}}
                market.tick(conn, at=stamp, api=fetch)
            records = [json.loads(r[0]) for r in conn.execute(
                "SELECT payload FROM feed_observations WHERE source_id='alpaca-iex'")]
            self.assertEqual(len(records), 1)
            self.assertEqual({s["rule"] for s in records[0]["market"]["signals"]}, {"short move", "volume"})
            self.assertAlmostEqual(records[0]["market"]["signals"][0]["benchmark_change_pct"], 0.5)
            self.assertEqual({r["market"]["feed"] for r in records}, {"iex"})
            self.assertEqual({r["roles"][0] for r in records}, {"watchlist"})
            self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 1)
            self.assertEqual(records[0]["market"]["delay_seconds_from_bar_start"], 60)

    def test_opening_gap_only_verified_adjusted_previous_close(self):
        with closing(db.connect(":memory:")) as conn, patch.dict(os.environ, ENV):
            universe.import_snapshot(conn, HEADER + b"NVDA,NASDAQ,STK,USD\nMSFT,NASDAQ,STK,USD", complete=True)
            start = "2026-12-04T14:31:00Z"
            def fetch(path, headers):
                query = parse_qs(urlsplit(path).query)
                if "adjustment" in query:
                    self.assertEqual(query["adjustment"], ["all"])
                    self.assertEqual(query["start"], [db.instant("2026-12-03T20:59:00Z")])
                    return {"bars": {"NVDA": [{"t": query["start"][0], "c": 99}],
                                     "MSFT": [{"t": query["start"][0], "c": 50}]}}
                return {"bars": {"NVDA": bar(start, 110), "MSFT": bar(start, 50)}}
            market.tick(conn, at=start, api=fetch)
            titles = [json.loads(r[0])["title"] for r in conn.execute("SELECT payload FROM feed_observations")]
            self.assertEqual(len(titles), 1)
            self.assertIn("NVDA opening gap", titles[0])

    def test_batch_scope_more_than_stream_limit_and_no_key(self):
        with closing(db.connect(":memory:")) as conn, patch.dict(os.environ, ENV):
            rows = [f"A{i},NASDAQ,STK,USD" for i in range(106)]
            universe.import_snapshot(conn, HEADER + "\n".join(rows).encode(), complete=True)
            universe.import_snapshot(conn, b"UNKNOWN", source_id="unresolved", complete=True)
            fetched = []
            def fetch(path, headers):
                symbols = parse_qs(urlsplit(path).query)["symbols"][0].split(",")
                fetched.append(symbols)
                return {"bars": {s: bar(START, 10) for s in symbols}}
            market.tick(conn, at=START, api=fetch)
            self.assertEqual([len(group) for group in fetched], [100, 7])
            self.assertEqual(market.status(conn)["unresolved"], ["UNKNOWN"])
            with patch.dict(os.environ, {"APCA_API_SECRET_KEY": ""}):
                market.tick(conn, at=shift(START, 60), api=lambda *args: self.fail("uncredentialed call"))
                self.assertEqual(market.status(conn)["sources"][0]["state"], "unconfigured")

    def test_partial_batch_and_scope_changed_during_read(self):
        with closing(db.connect(":memory:")) as conn, patch.dict(os.environ, ENV):
            rows = [f"A{i},NASDAQ,STK,USD" for i in range(101)]
            universe.import_snapshot(conn, HEADER + "\n".join(rows).encode(), complete=True)
            removed = None
            def fetch(path, headers):
                nonlocal removed
                symbols = parse_qs(urlsplit(path).query)["symbols"][0].split(",")
                if "SPY" not in symbols:
                    raise SourceError("unavailable", "Batch unavailable.")
                removed = symbols[0]
                remaining = [r for r in rows if r.split(",")[0] != removed]
                universe.import_snapshot(conn, HEADER + "\n".join(remaining).encode(), complete=True)
                return {"bars": {s: bar(START, 5) for s in symbols}}
            market.tick(conn, at=START, api=fetch)
            rows = market.status(conn)["quality"]
            self.assertNotIn(removed, {r["symbol"] for r in rows})
            self.assertEqual([r["status"] for r in rows].count("fresh"), 98)
            self.assertEqual([r["status"] for r in rows].count("unavailable"), 2)
            self.assertEqual(conn.execute("SELECT state FROM monitor_market_sources").fetchone()[0], "partial_coverage")

    def test_halt_unknown_issuer_and_conflicting_broker_contract(self):
        with closing(db.connect(":memory:")) as conn, patch.dict(os.environ, ENV):
            universe.import_snapshot(conn, b"ticker,listing_exchange,security_type,currency,conid\nNVDA,NASDAQ,STK,USD,101",
                                     complete=True)
            listing = market.scope(conn)[0]
            from stockinsight import monitor_stream
            with db.write(conn):
                monitor_stream.record(conn, "nasdaq_halts", {"external_id":"halt", "kind":"halt", "symbol":"NVDA",
                    "title":"Halt", "halt_at":shift(START, -120)}, received_at=shift(START, -90), reason="halt", baseline=True)
                self.assertEqual(market.observe(conn, listing, bar(START, 40), START, thresholds=RULES), "halted")
            conn.execute("UPDATE instruments SET resolution_status='issuer_unverified'")
            self.assertIsNone(market.scope(conn)[0]["cik"])
            with patch.dict(os.environ, {"STOCKINSIGHT_IBKR_POSITIONS_ACCOUNT":"DEMO"}):
                conn.execute("INSERT INTO monitor_position_snapshot VALUES(1,?,?)", (broker._ref("DEMO"), START))
                conn.execute("INSERT INTO monitor_held_contracts VALUES('101','MSFT','NASDAQ','STK','USD')")
                row = market.scope(conn)[0]
                self.assertFalse(row["verified_listing"])
                self.assertIsNone(row["cik"])

    def test_scope_survives_expired_session_partial_positions_and_true_empty(self):
        settings = {**ENV, "STOCKINSIGHT_IBKR_WATCHLIST_IDS": "123", "STOCKINSIGHT_IBKR_POSITIONS_ACCOUNT": "DEMO"}
        row = {"ticker": "NVDA", "conid": 101, "assetClass": "STK", "listingExchange": "NASDAQ",
               "currency": "USD", "position": 1}
        other = dict(row, ticker="MSFT", conid=102, position=-1)
        class Gateway:
            mode = "ok"
            def __call__(self, path):
                if self.mode == "expired":
                    raise SourceError("reauth_required", "HTTP 401")
                if path == "/portfolio/accounts":
                    return [{"id": "DEMO"}]
                if path.startswith("/iserver/watchlist?"):
                    rows = [] if self.mode == "empty" else [row]
                    return {"id": "123", "instruments": rows}
                if self.mode == "partial":
                    if path.endswith("/0"):
                        return [dict(other, conid=i+1) for i in range(100)]
                    raise ValueError("truncated")
                return [] if self.mode == "empty" else [row, other]

        with closing(db.connect(":memory:")) as conn, patch.dict(os.environ, settings):
            get = Gateway()
            broker.sync(conn, START, get=get)
            self.assertEqual({r["symbol"]: r["roles"] for r in market.scope(conn)},
                             {"NVDA": ["watchlist", "holding"], "MSFT": ["holding"]})
            with patch.dict(os.environ, {"STOCKINSIGHT_IBKR_POSITIONS_ACCOUNT": "OTHER"}):
                self.assertEqual([r["roles"] for r in market.scope(conn)], [["watchlist"]])
            for idx, mode in enumerate(("expired", "expired", "partial"), 1):
                get.mode = mode
                broker.sync(conn, shift(START, idx*7200), get=get)
                self.assertEqual(len(market.scope(conn)), 2)
            expired_notices = [json.loads(row[0]) for row in conn.execute("SELECT payload FROM feed_observations")
                               if json.loads(row[0]).get("status") == "reauth_required"]
            self.assertEqual(len(expired_notices), 2)  # One per configured source across both failures.
            get.mode = "empty"
            broker.sync(conn, shift(START, 4*7200), get=get)
            self.assertEqual([r["roles"] for r in market.scope(conn)], [["watchlist"]])
            candidate = conn.execute("SELECT last_observation_id FROM watchlist_sources").fetchone()[0]
            universe.accept_candidate(conn, candidate)
            self.assertFalse(market.scope(conn))
            self.assertEqual(conn.execute("SELECT count(*) FROM monitor_held_contracts").fetchone()[0], 0)

    def test_contract_only_watchlist_enriches_via_exact_read_only_contract(self):
        settings = {**ENV, "STOCKINSIGHT_IBKR_WATCHLIST_IDS": "21"}
        with closing(db.connect(":memory:")) as conn, patch.dict(os.environ, settings):
            calls = []
            def get(path):
                calls.append(path)
                if "watchlist" in path:
                    return {"id": "21", "instruments": [{"conid": 123}]}
                self.assertEqual(path, "/iserver/contract/123/info")
                return {"con_id": 123, "symbol": "MSFT", "exchange": "NASDAQ",
                        "currency": "USD", "instrument_type": "STK"}
            broker.sync(conn, START, get=get)
            self.assertTrue(market.scope(conn)[0]["verified_listing"])
            broker.sync(conn, shift(START, 900), get=get)
            self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()

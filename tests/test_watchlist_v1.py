import unittest
from unittest.mock import patch

from stockinsight import db, universe, watch_sources


class Watchlists(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)

    def load(self, data, **kwargs):
        return universe.import_snapshot(
            self.conn, data.encode(), complete=kwargs.pop("complete", True), **kwargs
        )

    def test_membership_order_replacement_and_private_input(self):
        original = self.load("ticker\nBBB\nAAA", name="Following")
        self.assertEqual(original["state"], "active")
        self.assertEqual(original["id"], self.load("ticker\nBBB\nAAA")["id"])
        self.load("ticker\nCCC", source_id="outside")
        partial = self.load("ticker\nAAA", complete=False)
        with self.assertRaises(ValueError):
            universe.accept_candidate(self.conn, partial["id"])
        private = self.load("ticker,quantity\nABC,9835479")
        self.assertEqual(private["state"], "rejected")
        self.assertNotIn("9835479", "\n".join(self.conn.iterdump()))
        self.assertEqual(self.load("ticker\nDU957612")["state"], "rejected")
        removal = self.load("ticker\nAAA")
        self.assertEqual(removal["state"], "candidate")
        groups = universe.watchlist(self.conn)["watchlists"]
        self.assertEqual([(m["ticker"], m["position"]) for m in groups[0]["members"]], [("BBB", 1), ("AAA", 2)])
        empty = self.load("ticker")
        with self.assertRaises(ValueError):
            universe.accept_candidate(self.conn, removal["id"])
        universe.accept_candidate(self.conn, empty["id"])
        self.assertEqual([row["ticker"] for row in universe.active_instruments(self.conn)], ["CCC"])

    def test_directory_resolves_unique_listing_and_conflict_stops_routing(self):
        first = self.load("ticker\nABC")
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn, [("ABC", "NYSE", "STK", "ABC Inc")], "nasdaq")
            watch_sources._apply_directory(self.conn, [("NYSE", "ABC", "0000000001", "ABC Inc")], "sec")
        item = universe.active_instruments(self.conn)[0]
        self.assertEqual((item["ticker"], item["listing_exchange"], item["cik"]), ("ABC", "NYSE", "0000000001"))
        resolved = universe.accepted_watchlist(self.conn, "personal", db.now())
        self.assertEqual(resolved["members"][0]["cik"], "0000000001")
        self.assertNotEqual(first["id"], resolved["snapshot_id"])
        self.assertIsNone(
            universe.accepted_watchlist(self.conn, "personal", first["accepted_at"])["members"][0]["cik"]
        )
        with self.assertRaisesRegex(ValueError, "at this cutoff"):
            universe.accepted_watchlist(self.conn, "personal", "2000-01-01T00:00:00Z")
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn, [("NYSE", "ABC", "0000000002", "Other Inc")], "sec")
        updated = universe.active_instruments(self.conn)[0]
        self.assertEqual(
            universe.accepted_watchlist(self.conn, "personal", resolved["accepted_at"])["members"][0]["cik"],
            "0000000001",
        )
        self.assertEqual(
            (item["id"], "issuer_unverified", None),
            (updated["id"], updated["resolution_status"], updated["cik"]),
        )

    def test_bare_symbol_needs_confirmation_and_keeps_original_membership(self):
        original = self.load("ticker\nACMEB")
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn,[("ACME.B","NYSE","STK","Acme Class B")],"nasdaq")
            watch_sources._apply_directory(self.conn,[("NYSE","ACME-B","0000000012","ACME Inc")],"sec")
        row, = universe.active_instruments(self.conn)
        self.assertEqual(row["resolution_status"],"provisional")
        args = (self.conn,row["id"],original["id"])
        choice, = universe.listing_choices(*args)
        self.assertEqual(choice["ticker"],"ACME.B")
        self.assertEqual(choice["cik"],"0000000012")
        self.assertEqual(universe.listing_choices(*args,"Acme"),[choice])
        with self.assertRaises(ValueError):
            universe.confirm_listing(*args,dict(choice,cik="0000000013"))
        with patch.dict("os.environ",{"STOCKINSIGHT_WATCHLIST_FILE":"auto","STOCKINSIGHT_WATCHLIST_NAME":"personal"}):
            with self.assertRaises(ValueError):
                universe.confirm_listing(*args,choice)
        saved = universe.confirm_listing(*args,choice)
        current, = universe.active_instruments(self.conn)
        self.assertNotEqual(current["id"],row["id"])
        self.assertEqual((current["ticker"],current["resolution_status"]),("ACME.B","resolved"))
        self.assertNotEqual(original["id"],saved["id"])
        self.assertEqual(universe.accepted_watchlist(self.conn,"personal",original["accepted_at"])["members"][0]["ticker"],"ACMEB")
        with self.assertRaises(ValueError):
            universe.confirm_listing(*args,choice)

    def test_conflicting_class_symbols_and_duplicate_correction_do_not_merge(self):
        original = self.load("ticker\nACMEB\nACME.B")
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn,[("ACME.B","NYSE","STK","Acme Class B")],"nasdaq")
            watch_sources._apply_directory(self.conn,[("NYSE","ACME-B","0000000012","ACME Inc")],"sec")
        listed, = universe.watchlist(self.conn)["watchlists"]
        bare,other = listed["members"]
        args = (self.conn,bare["id"],listed["active_snapshot_id"])
        choice, = universe.listing_choices(*args)
        with self.assertRaises(ValueError):
            universe.confirm_listing(*args,choice)
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn,[("NYSE","ACME-B","0000000012","ACME Inc"),
                 ("NYSE","ACME.B","0000000013","Another Inc")],"sec")
        now, = universe.watchlist(self.conn)["watchlists"]
        self.assertEqual(now["members"][1]["resolution_status"],"issuer_unverified")
        self.assertFalse(universe.listing_choices(self.conn,bare["id"],now["active_snapshot_id"]))
        self.assertNotEqual(original["id"],now["active_snapshot_id"])

    def test_read_only_ibkr_project_and_exact_contract(self):
        requests = []

        def get(path):
            requests.append(path)
            if "watchlist?" in path:
                return {"id": "42", "instruments": [{"C": 15, "accountId": "DU123456", "position": 998}]}
            return {
                "con_id": 15,
                "symbol": "TST",
                "instrument_type": "STK",
                "currency": "USD",
                "exchange": "NYSE",
            }

        rows = watch_sources.read_watchlist("42", get, self.conn, db.now())
        result = watch_sources._apply_ibkr(self.conn, rows, "test", "42")
        self.assertEqual(result["state"], "active")
        self.assertEqual(requests, ["/iserver/watchlist?id=42", "/iserver/contract/15/info"])
        self.assertEqual(universe.active_instruments(self.conn)[0]["conid"], "15")
        self.assertNotIn("DU123456", "\n".join(self.conn.iterdump()))
        with self.assertRaises(ValueError):
            watch_sources.read_watchlist(
                "42", lambda path: {"id": "42", "instruments": [], "hasMore": True}, self.conn, db.now()
            )

import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import db, research
from stockinsight.web import application
from tests.test_portfolio_v1 import packet


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = directory / "new" / "research.sqlite3"
        self.url = "http://127.0.0.1:8765"
        self.enterContext(patch("stockinsight.web.monitor_stream.run_foreground", side_effect=lambda path, stop: stop.wait(20)))
        self.client = self.enterContext(TestClient(application(self.path, 8765, "example", csrf="form"), base_url=self.url))
        self.client.auth = ("research", "example")
        self.client.headers["origin"] = self.url

    def submit(self, route, **fields):
        return self.client.post(route, data={"csrf": "form", **fields})

    def test_navigation_authentication_research_and_lists(self):
        for route in ("/", "/monitor", "/research", "/watchlists", "/portfolio", "/status"):
            self.assertEqual(self.client.get(route).status_code, 200, route)
        self.assertEqual(self.client.get("/status", auth=("research", "wrong")).status_code, 401)
        self.assertEqual(self.client.get("/status", headers={"host": "untrusted.test"}).status_code, 403)
        self.assertEqual(self.client.post("/research", data={"question": "x"}).status_code, 403)
        self.assertEqual(self.client.post("/research", data={"csrf": "form"}, headers={"origin": "https://elsewhere.test"}).status_code, 403)
        self.assertEqual(self.client.get("/today").status_code, 404)
        first = self.submit("/research", question="Revenue trend?", request_key="request-1")
        self.assertIn("Revenue trend?", first.text)
        detail = first.url.path
        self.assertIn("Compare margins", self.submit(detail + "/follow-up", question="Compare margins", request_key="request-2").text)
        result = self.submit("/watchlists/import", csv="ticker\nAAA\nBBB\n", source="themes", name="Themes", complete="yes")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("BBB", result.text)

    def test_portfolio_unlock_snapshot_and_comparison_do_not_enter_research(self):
        denied = self.submit("/portfolio/import", packet=json.dumps(packet()))
        self.assertEqual(denied.status_code, 403)
        key = "private-only-test"
        self.enterContext(patch.dict(os.environ, {"STOCKINSIGHT_PORTFOLIO_KEY": key}))
        self.assertEqual(self.submit("/portfolio/unlock", key="wrong").status_code, 403)
        self.assertEqual(self.submit("/portfolio/unlock", key=key).status_code, 200)
        self.assertEqual(self.submit("/portfolio/import", packet=json.dumps(packet())).status_code, 200)
        ref = next((self.path.parent / "portfolio" / "snapshots").glob("*.json")).stem
        result = self.submit("/portfolio/compare", snapshot=ref, buy="BBB", sell="AAA", amount="20", benchmark="SPY", count="1")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("AAA → BBB", result.text)
        partial = self.submit("/portfolio/compare", snapshot=ref, buy="BBB", sell="CCC", amount="20", benchmark="SPY", count="1")
        self.assertIn("Insufficient CCC balance.", partial.text)
        self.assertIn("Insufficient CCC balance.", self.client.get(partial.url.path).text)
        rejected = self.submit("/portfolio/compare", snapshot=ref, buy="BBB", sell="AAA", amount="80", benchmark="SPY")
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("Insufficient CASH balance.", rejected.text)
        self.assertIn("Insufficient AAA balance.", rejected.text)
        self.assertIn("user ledger", self.client.get("/portfolio/snapshots/" + ref).text)
        self.assertNotIn(ref, self.client.get("/research").text)
        with closing(db.connect(self.path)) as conn:
            self.assertEqual(research.list_cases(conn), [])
        self.submit("/watchlists/import", csv="ticker\nBBB\nAAA", source="fund-list", complete="yes")
        model = self.submit("/portfolio/watchlist", source="fund-list", as_of="2024-01-04T22:00:00Z", window="2", capital="100")
        self.assertEqual(model.status_code, 400)
        model = self.submit("/portfolio/watchlist", source="fund-list", window="2", capital="100")
        self.assertEqual(model.status_code, 200, model.text)
        self.assertIn("equal_weight_watchlist", model.text)
        self.client.cookies.clear()
        report = next((self.path.parent / "portfolio" / "reports").glob("*.json"))
        self.assertEqual(self.client.get("/portfolio/reports/" + report.stem).status_code, 403)

    def test_first_backup_and_restore_in_the_workbench(self):
        self.submit("/research", question="Frozen question?", request_key="before-backup")
        created = self.submit("/status/backup")
        self.assertEqual(created.status_code, 200, created.text)
        backups = self.path.parent.with_name(self.path.parent.name + "-backups")
        snapshot, = backups.iterdir()
        self.submit("/research", question="Later evidence?", request_key="after-backup")
        response = self.submit("/status/restore", snapshot=snapshot.name)
        self.assertEqual(response.status_code, 200, response.text)
        restored, = self.path.parent.parent.glob("new-restored-*")
        with closing(db.connect(restored / self.path.name)) as conn:
            self.assertEqual([r["question"] for r in research.list_cases(conn)], ["Frozen question?"])
        with closing(db.connect(self.path)) as conn:
            self.assertEqual(len(research.list_cases(conn)), 2)

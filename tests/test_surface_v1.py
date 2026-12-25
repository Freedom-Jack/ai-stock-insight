import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import agent_tasks, assistant_mcp, db, evidence, research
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

    def test_fact_check_readers_keep_challenged_statements_with_their_verdict(self):
        quote = "Management expects shipments in May."
        wrong = "Shipments have already started."
        with closing(db.connect(self.path)) as conn:
            ref, = evidence.capture(conn, source_url="https://example.org/notice", title="Notice", raw=quote.encode(),
                                    passages=[dict(text=quote, locator="paragraph 1")])["passage_ids"]
            job = research.ask(conn, "When do shipments start?", claim_type="fact_check", passage_ids=[ref])
            case_id, job_id = job["case_id"], job["job_id"]
            lease = agent_tasks.claim(conn, "public")["lease"]
            research.preflight(conn, job_id, lease, dict(claim_type="fact_check", competing_explanation=wrong,
                                                        falsifier="Look for reported shipments."))
            research.read(conn, job_id, lease, ref)
            rows = [dict(passage_id=ref, quote=quote, verdict=v, statement=s) for v, s in (
                ("supported", quote), ("contradicted", wrong), ("insufficient", "There are two customers."),
                ("interpretation", "May is the target."))]
            agent_tasks.submit(conn, "public", job_id, lease,
                               dict(checks=rows, alternative="The schedule could slip.", next_check="Next update."),
                               research.apply)
            main = assistant_mcp.rpc(conn, "tools/call", dict(name="read_case", arguments=dict(case_id=case_id)),
                                     role="main")
            self.assertFalse(main["isError"], main)
            case = json.loads(main["content"][0]["text"])

        self.assertEqual(self.client.get("/api/v1/research/cases/" + case_id).json(), case)
        self.assertEqual(case["jobs"][0]["result"]["fact_checks"], rows)
        self.assertNotIn(wrong, self.client.get("/api/v1/research/timeline").json()[0]["conclusion"])
        html = self.client.get("/research/cases/" + case_id).text
        checks = html.split("<h3>逐项事实核查</h3>")[1].split("</section></section>")[0]
        rendered = checks.split('<section class="fact">')[1:]
        self.assertEqual(len(rendered), 4)
        for row, label, content in zip(rows, ("已核原文", "原文相反", "证据不足", "助手解读"), rendered):
            self.assertIn(label, content)
            self.assertIn(row["statement"], content)
            self.assertIn(quote, content)
            self.assertIn("/research/evidence/" + ref + "?cutoff=", content)
        self.assertNotIn(wrong, rendered[0])

    def test_historical_fact_check_without_rows_is_labeled(self):
        with closing(db.connect(self.path)) as conn:
            job = research.ask(conn, "What did the company disclose?", claim_type="fact_check")
            old = dict(state="accepted", hypothesis="Historical summary", passage_ids=[], calculation_ids=[],
                       preflight=dict(claim_type="fact_check"), conclusion_level="candidate")
            with db.write(conn):
                conn.execute("UPDATE research_jobs SET state='accepted',result=? WHERE id=?",
                             (json.dumps(old), job["job_id"]))
        timeline, = self.client.get("/api/v1/research/timeline").json()
        self.assertIn("历史判断 · 未逐项核查", timeline["conclusion"])
        html = self.client.get("/research/cases/" + job["case_id"]).text
        self.assertIn("历史判断 · 未逐项核查", html)
        self.assertNotIn("已核原文", html)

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
        lists = "/api/v1/watchlists"
        initial = dict(csv="ticker\nAAA\nBBB\n", source_id="themes", name="Themes", complete=True)
        result = self.client.post(lists, json=initial).json()
        self.assertEqual(result["state"], "active")
        replacement = dict(initial, csv="ticker\nAAA", base_snapshot_id=result["id"])
        candidate = self.client.post(lists, json=replacement).json()
        self.assertEqual(candidate["state"], "candidate")
        self.assertIn("BBB", self.client.get("/watchlists").text)
        accepted = self.client.post(f"{lists}/{candidate['id']}/accept", json={})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertNotIn("BBB", self.client.get("/watchlists").text)

    def test_local_report_read_is_not_a_delivery_and_explicit_acknowledgments_are_separate(self):
        from stockinsight import routing
        with closing(db.connect(self.path)) as conn, db.write(conn):
            key = routing._save(conn,dict(headline="Confirm this report"),"analysis",1,db.now())["alert_id"]
        status = self.client.get("/status").text
        self.assertIn("我在主聊天看到这份",status)
        self.assertIn("我在手机锁屏看到这份",status)
        self.assertEqual(self.client.get("/api/v1/monitor/reports/"+key).status_code,200)
        def observed():
            return self.client.get("/api/v1/monitor/health").json()["continuity"]["recent_delivery"]["market"]
        self.assertEqual(observed()["fetched"],0)
        for choice in ("not_observed","scheduled_run"):
            self.assertEqual(self.submit("/status/receipts",event_id=key,seen=choice).status_code,400)
        self.assertEqual(self.client.post("/status/receipts",data=dict(event_id=key,seen="main_assistant")).status_code,403)
        self.assertEqual(observed()["main"],0)
        self.assertEqual(self.submit("/status/receipts",event_id=key,seen="phone_lock_screen").status_code,200)
        report = observed()
        self.assertEqual((report["main"],report["phone"]),(0,1))
        self.assertEqual(self.submit("/status/receipts",event_id=key,seen="main_assistant").status_code,200)
        report = observed()
        self.assertEqual((report["main"],report["phone"],report["complete"]),(1,1,0))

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
        self.client.post("/api/v1/watchlists", json=dict(csv="ticker\nBBB\nAAA", source_id="fund-list", complete=True))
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

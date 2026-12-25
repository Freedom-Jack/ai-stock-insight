import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from stockinsight import assistant_events, db, portfolio_xray, routing, web


class XrayAndApiTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = folder/"workspace"/"research.sqlite3"
        self.enterContext(patch.dict(os.environ,STOCKINSIGHT_MCP_KEY="main",STOCKINSIGHT_WORKER_KEY="worker",
                                     STOCKINSIGHT_PORTFOLIO_KEY="vault"))
        url = "http://127.0.0.1:8765"
        self.enterContext(patch.object(web.monitor_stream,"run_foreground",side_effect=lambda p,s:s.wait(30)))
        self.client = self.enterContext(TestClient(web.application(self.path,8765,"example",csrf="form"),base_url=url))
        self.client.auth = ("research","example")
        self.client.headers["origin"] = url
        self.private = {"x-stockinsight-portfolio-key":"vault"}

    def test_json_watchlists_research_focus_memory_monitor(self):
        c = self.client
        self.assertEqual(c.post("/api/v1/watchlists",json={"source_id":"list","csv":"ticker\nABC","complete":True}).status_code,200)
        self.assertEqual(c.get("/api/v1/watchlists").json()["watchlists"][0]["members"][0]["ticker"],"ABC")
        asked = c.post("/api/v1/research",json={"request_key":"test","question":"What changed?"}).json()
        self.assertIn(asked["case_id"],c.get("/api/v1/research").text)
        self.assertEqual(c.get("/api/v1/research/cases/"+asked["case_id"]).json()["question"],"What changed?")
        self.assertEqual(c.post("/api/v1/focus",json={"priority_symbols":["ABC"]}).json()["priority_symbols"],["ABC"])
        self.assertEqual(c.post("/api/v1/focus",json={"tier_overrides":{"earnings":4}}).status_code,400)
        stored = c.post("/api/v1/memory",json={"symbol":"abc","text":"Look at bookings"}).json()
        self.assertEqual(c.get("/api/v1/memory?q=BOOK&symbol=ABC").json(),[stored])
        self.assertEqual(c.get("/api/v1/memory").json(),[stored])
        self.assertEqual(c.get("/api/v1/memory?q=other").json(),[])
        for path in ("monitor/events?tier=3&q=GPU","monitor/health","monitor/reports","focus"):
            self.assertEqual(c.get("/api/v1/"+path).status_code,200)
        self.assertEqual(c.post("/api/v1/memory",json={"text":"x"},headers={"origin":"https://another.test"}).status_code,403)

    def rpc(self,name,args,key,private=False):
        headers = {"authorization":"Bearer "+key}
        if private:
            headers.update(self.private)
        with closing(TestClient(self.client.app,base_url="http://127.0.0.1:8765")) as caller:
            return caller.post("/mcp",headers=headers,json={"jsonrpc":"2.0","id":1,"method":"tools/call",
                           "params":{"name":name,"arguments":args}}).json()["result"]

    def test_pull_status_separates_empty_calls_report_reads_and_observed_receipts(self):
        def call(name, role, **args):
            result = self.rpc(name,args,role)
            self.assertFalse(result["isError"],result)
            return json.loads(result["content"][0]["text"])

        def health():
            return self.client.get("/api/v1/monitor/health").json()

        self.assertTrue(self.rpc("claim_task",{},"main")["isError"])
        self.assertTrue(self.rpc("list_reports",{},"worker")["isError"])
        self.assertTrue(self.rpc("get_alert",{"alert_id":"missing"},"main")["isError"])
        self.assertEqual(health()["assistant_activity"],{})
        self.assertEqual(call("claim_task","worker"),{})
        self.assertEqual(call("list_reports","main")["items"],[])
        with closing(db.connect(self.path)) as conn, db.write(conn):
            routing.health_alert(conn,"test_feed",db.now())
        report, = call("list_reports","main")["items"]
        ident = report["alert_id"]
        self.assertFalse(report["main_observed"])
        self.assertIsNone(health()["assistant_activity"]["claim_task"]["last_nonempty_at"])
        self.assertIsNone(health()["worker_activity"]["last_claim"])
        page = self.client.get("/status?pending_only=1").text
        for expected in (ident,"仅拉取","未见 MCP 读取","/status/receipts","test_feed","含采集故障 1 份"):
            self.assertIn(expected,page)
        self.client.get("/api/v1/monitor/reports/"+ident).raise_for_status()
        self.assertEqual(health()["main_inbox"]["unfetched"],1)
        call("get_alert","main",alert_id=ident)
        self.assertEqual(health()["main_inbox"]["unfetched"],0)
        form = dict(csrf="form",event_id=ident,surface="phone_lock_screen",outcome="observed",reference="private receipt")
        self.assertEqual(self.client.post("/status/receipts?before=-1",data=form).status_code,422)
        self.assertFalse(call("monitor_health","main")["receipts"])
        self.client.post("/status/receipts",data=form).raise_for_status()
        self.assertEqual(health()["main_inbox"]["unconfirmed_t1"],1)
        self.client.post("/status/receipts?pending_only=1",data=form | {"surface":"main_assistant"}).raise_for_status()
        self.assertEqual(health()["main_inbox"]["unconfirmed_t1"],0)
        self.assertTrue(call("list_reports","main")["items"][0]["main_observed"])
        self.assertEqual(call("list_reports","main",after=report["cursor"])["items"],[])
        self.assertNotIn("private receipt",str(call("monitor_health","worker")))

    def test_focus_explains_pending_packs_and_gaps_across_surfaces(self):
        focus = {"regions":["欧洲","加拿大"], "topics":[], "risks":[], "digest_interval_minutes":120}
        self.assertEqual(self.client.post("/api/v1/focus", json=focus).json()["regions"], focus["regions"])
        api = self.client.get("/api/v1/monitor/health").json()
        pack, = api["source_packs"]
        self.assertEqual((pack["sources"], pack["healthy_count"]), (["ecb_press"], 0))
        self.assertIn("region:CA", [g["source_id"] for g in api["gaps"]])
        main = self.rpc("monitor_health", {}, "main")
        self.assertEqual(json.loads(main["content"][0]["text"])["source_packs"], api["source_packs"])
        page = self.client.get("/status").text
        for value in ("ecb_press", "关注地区 EU", "CA 尚无本地市场信源包"):
            self.assertIn(value, page)

    def test_browser_cookie_unlocks_only_portfolio_paths(self):
        c = self.client
        self.assertEqual(c.post("/portfolio/unlock",data={"csrf":"form","key":"vault"}).status_code,200)
        result = c.post("/api/v1/portfolio/xray",json={"positions":["ABC"],"window":3,"refresh":False})
        self.assertEqual(result.status_code,200,result.text)
        self.assertNotIn("portfolio_access",c.get("/api/v1/research").request.headers.get("cookie",""))
        c.cookies.clear()
        self.assertEqual(c.get("/api/v1/portfolio/xray/"+result.json()["snapshot_ref"]).status_code,403)

    def test_private_graph_pull_submit_and_public_isolation(self):
        positions = {"positions":{"ABC":4,"XYZ":1},"window":5,"refresh":False,
                     "source_notes":[{"symbols":["ABC","XYZ"],"url":"https://issuer.example/10-k",
                            "published":"2024-02-01","observation":"XYZ sold components to ABC."}]}
        self.assertEqual(self.client.post("/api/v1/portfolio/xray",json=positions).status_code,403)
        view = self.client.post("/api/v1/portfolio/xray",json=positions,headers=self.private).json()
        self.assertEqual(view["quantitative"]["weights"],{"ABC":.8,"XYZ":.2})
        self.assertEqual(view["quantitative"]["covered_weight"],0)
        ref = view["snapshot_ref"]
        self.assertEqual(self.client.get("/api/v1/portfolio/xray/"+ref).status_code,403)
        self.assertNotIn(ref,self.client.get("/api/v1/monitor/health").text)
        self.assertNotIn(ref,self.client.get("/api/v1/research").text)
        self.assertTrue(self.rpc("portfolio_claim_task",{},"worker")["isError"])
        self.assertTrue(self.rpc("claim_task",{},"main")["isError"])
        def private(name,args):
            reply = self.rpc("portfolio_"+name,args,"worker",True)
            self.assertFalse(reply["isError"],reply)
            return json.loads(reply["content"][0]["text"])
        job = private("claim_task",{})
        lease = {k:job[k] for k in ("task_id","lease")}
        self.assertTrue(self.rpc("task_context",lease,"worker")["isError"])
        self.assertEqual(private("task_context",lease)["symbols"],["ABC","XYZ"])
        edge = dict(source="XYZ",target="ABC",kind="supplies",explanation="Reported component sales.",
                    uncertainty="Future volume undisclosed.",citations=["note-0"])
        result = {"edges":[edge],"gaps":[]}
        private("submit_task",dict(**lease,result=result))
        report = self.client.get("/api/v1/portfolio/xray/"+ref,headers=self.private).json()
        self.assertEqual(report["graph"]["edges"],[edge])
        links = {n["id"]:n["linked_weight"] for n in report["graph"]["nodes"]}
        self.assertEqual(links,{"ABC":.2,"XYZ":.8})
        self.assertEqual(report["graph_state"],"done")

    def test_weighted_participation_and_missing_daily_returns(self):
        days = [f"2024-01-0{i}" for i in range(2,7)]
        prices = dict(zip(days,[100,110,99,108.9,98.01]))
        packet = dict(version=1,kind="user",currency="USD",position_source="test",as_of="2024-01-07T00:00:00Z",
                      positions={"A":60,"B":40},calendar=days,series={"A":prices,"B":prices.copy()},return_basis="price")
        result = portfolio_xray.quantitative(packet)
        self.assertAlmostEqual(result["effective_bets"],1)
        self.assertEqual(result["cluster_hhi"],1)
        self.assertEqual(result["clusters"],[{"symbols":["A","B"],"weight":1}])
        self.assertAlmostEqual(result["correlations"]["A"]["B"],1)
        del packet["series"]["B"][days[1]]
        partial = portfolio_xray.quantitative(packet)
        self.assertIsNone(partial["effective_bets"])
        self.assertAlmostEqual(partial["effective_bets_covered"],1)
        self.assertEqual(partial["covered_weight"],.6)
        self.assertEqual(partial["observations"]["A"]["B"],2)
        self.assertIsNone(partial["correlations"]["A"]["B"])
        packet["series"]["B"] = dict(zip(days,[100,110,121,108.9,98.01]))
        independent = portfolio_xray.quantitative(packet)
        self.assertAlmostEqual(independent["effective_bets"],1/(.6**2+.4**2))
        self.assertAlmostEqual(independent["cluster_hhi"],.6**2+.4**2)

    def test_callback_hosts_are_exact_and_delivery_roles_are_distinct(self):
        with patch.dict(os.environ,STOCKINSIGHT_CALLBACK_HOSTS="events.assistant.example"):
            self.assertEqual(assistant_events._destination("https://events.assistant.example/wake").hostname,"events.assistant.example")
            with self.assertRaises(ValueError):
                assistant_events._destination("https://events.assistant.example.invalid/wake")

import asyncio
import hashlib
import json
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from stockinsight import agent_tasks, assistant_mcp, db, downstream_mcp, external_tools, portfolio, portfolio_upstream
from stockinsight import research, universe, watch_sources


DOI = "10.1093/rfs/hhy131"
CROSSREF = json.dumps({"status":"ok", "message-type":"work", "message":{
    "DOI":DOI, "title":["Replicating Anomalies"], "published":{"date-parts":[[2020]]}}}).encode()
PLAN = dict(claim_type="operating_mechanism", competing_explanation="A bibliographic match alone could explain this.",
            falsifier="Compare the quoted operating commitment with its cancellation clause.")


class ExternalResearch(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.conn = self.enterContext(closing(db.connect(self.directory / "desk.sqlite3")))
        universe.import_snapshot(self.conn, b"ticker\nXYZ", complete=True)
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn, [("XYZ","NASDAQ","STK","Example")], "nasdaq")
            watch_sources._apply_directory(self.conn, [("NASDAQ","XYZ","0000000001","Example")], "sec")
        self.case = research.ask(self.conn, "Check commitments and DOI " + DOI, issuer_cik="0000000001")
        self.lease = self.claim()

    def claim(self):
        task = self.call("claim_task")
        return {k:task[k] for k in ("task_id","lease")}

    def call(self, name, *, error=False, role="worker", **args):
        reply = assistant_mcp.rpc(self.conn, "tools/call", {"name":name, "arguments":args}, role=role)
        self.assertEqual(reply["isError"], error, reply["content"])
        return reply["content"][0]["text"] if error else json.loads(reply["content"][0]["text"])

    def test_catalog_is_scoped_and_only_commissioned_identifiers_can_leave(self):
        catalog = self.call("list_research_tools", **self.lease)["tools"]
        self.assertEqual({t["name"] for t in catalog}, {"sec_filing","sec_quarterly","crossref_work"})
        self.assertTrue(all(t["cost"] and t["limitations"] and t["scope"] == "public" for t in catalog))
        names = assistant_mcp.rpc(self.conn, "tools/list", {}, role="worker")["tools"]
        self.assertFalse({t["name"] for t in names} & {t["name"] for t in catalog})
        with patch.object(watch_sources, "get_bytes", return_value=CROSSREF) as get:
            self.call("capture_public", **self.lease, provider="crossref_work", error=True)
            self.call("plan_research", **self.lease, plan=PLAN)
            self.call("list_research_tools", role="main", **self.lease, error=True)
            self.call("capture_public", **self.lease, provider="wealthfolio", error=True)
            self.call("capture_public", **self.lease, provider="crossref_work", reference="10.1234/unassigned", error=True)
            self.call("capture_public", **self.lease, provider="crossref_work", accountId="private", error=True)
            with db.write(self.conn):
                agent_tasks.enqueue(self.conn, "relationships", {"positions":{"SECRET":12}}, scope="portfolio",
                                    lane="batch", stamp=db.now(), ttl=180)
            private = agent_tasks.claim(self.conn, "portfolio")
            for name in ("list_research_tools","capture_public"):
                fields = {"provider":"crossref_work"} if name == "capture_public" else {}
                self.call(name, task_id=private["task_id"], lease=private["lease"], **fields, error=True)
            get.assert_not_called()
            self.assertEqual(self.call("capture_public", **self.lease, provider="crossref_work")["status"], "ok")
            get.assert_called_once_with("https://api.crossref.org/works/10.1093%2Frfs%2Fhhy131", limit=2_000_000)

    def test_registered_adapter_is_discovered_in_bounded_pages_and_invoked(self):
        template = external_tools.CATALOG["crossref_work"]
        additions = {name:replace(template, name=name, origin=name) for name in
                     ("work_a", "work_b", "work_c", "work_d", "work_e", "work_f", "work_g")}
        with patch.dict(external_tools.CATALOG, additions):
            page = self.call("list_research_tools", **self.lease, query="work_")
            self.assertEqual(len(page["tools"]), 6)
            last = self.call("list_research_tools", **self.lease, query="work_", after=page["next_after"])
            self.assertEqual([row["name"] for row in last["tools"]], ["work_g"])
            self.assertIsNone(last["next_after"])
            self.call("plan_research", **self.lease, plan=PLAN)
            with patch.object(watch_sources, "get_bytes", return_value=CROSSREF):
                captured = self.call("capture_public", **self.lease, provider="work_g")
            self.assertEqual(captured["status"], "ok")

    def test_raw_sources_freeze_before_followup_and_survive_provider_change(self):
        self.call("plan_research", **self.lease, plan=PLAN)
        cutoff = research.case(self.conn, self.case["case_id"])["jobs"][0]["cutoff"]
        index = json.dumps({"cik":1,"name":"Example","filings":{"recent":{
            "accessionNumber":["0000000001-25-000002","0000000001-25-000001"], "form":["10-Q","10-K"],
            "filingDate":["2099-04-10","2025-04-10"],"primaryDocument":["future.htm","original.htm"],
            "acceptanceDateTime":["2099-04-10T20:00:00Z","2025-04-10T20:00:00Z"]}}}).encode()
        body = b"""<html><body><ix:header><ix:hidden><ix:nonNumeric name="dei:EntityCentralIndexKey">1</ix:nonNumeric>
            </ix:hidden></ix:header><p><ix:nonNumeric name="dei:DocumentType">10-K</ix:nonNumeric></p>
            <p>Purchase commitments are cancellable.</p><script>hidden-script</script></body></html>"""
        with patch.object(watch_sources, "get_bytes", side_effect=[index,body,CROSSREF]) as get:
            filing = self.call("capture_public", **self.lease, provider="sec_filing")
            metadata = self.call("capture_public", **self.lease, provider="crossref_work")
            self.assertTrue(get.call_args_list[1].args[0].endswith("/000000000125000001/original.htm"))
        self.assertEqual(self.call("list_evidence", **self.lease), [])
        self.call("read_evidence", **self.lease, passage_id=filing["passage_ids"][0], error=True)
        self.assertEqual(len(research.case(self.conn, self.case["case_id"])["jobs"][0]["acquisitions"]), 2)
        self.call("submit_task", **self.lease, result={"reason":"New receipts postdate the cutoff.", "next_check":"Reopen."})
        research.follow_up(self.conn, self.case["case_id"], "Inspect the receipts", "next")
        follow = self.claim()
        plan = self.call("plan_research", **follow, plan=PLAN)
        manifests = {s["origin"]:s for s in plan["sources"]}
        self.assertIn("primary_disclosure", manifests["sec_filing"]["guarantees"])
        self.assertEqual(manifests["crossref_work"]["guarantees"], ["frozen_passage"])
        match, = self.call("list_evidence", **follow, query="CANCELLABLE")
        self.assertIn("Purchase commitments", match["preview"])
        doc = self.call("read_evidence", **follow, passage_id=match["id"])
        self.assertNotIn("hidden-script", doc["text"])
        self.assertLess(doc["published_at"], cutoff)
        self.assertLess(cutoff, doc["received_at"])
        for cap, raw in ((filing, body), (metadata, CROSSREF)):
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual((self.directory/"documents"/digest).read_bytes(), raw)
            self.assertEqual(cap["cutoff"], cutoff)
        title = self.call("read_evidence", **follow, passage_id=metadata["passage_ids"][0])
        self.assertIsNone(title["issuer_cik"])
        self.assertIsNone(title["published_at"])
        self.assertEqual(title["locator"], "/message/title/0")
        result = dict(passage_ids=[title["id"]], calculation_ids=[], hypothesis="Title verified",
                      alternative="Operating effect remains unverified", next_check="Inspect disclosure")
        self.call("submit_task", **follow, result=result)
        with patch.dict(external_tools.CATALOG, clear=True):
            saved = research.case(self.conn, self.case["case_id"])["jobs"][-1]["result"]
            self.assertEqual(saved["conclusion_level"], "exploratory")
            self.assertEqual(saved["citations"][0]["version_hash"], title["version_hash"])

    def test_throttling_restart_upstream_errors_and_lease_loss(self):
        self.call("plan_research", **self.lease, plan=PLAN)
        with patch.object(watch_sources, "get_bytes", side_effect=watch_sources.SourceHTTPError(429,"120")) as get:
            first = self.call("capture_public", **self.lease, provider="crossref_work")
            self.assertEqual((first["reason"], first["http_status"]), ("upstream_backoff",429))
            with closing(db.connect(self.directory/"desk.sqlite3")) as restarted:
                gap = research.capture_public(restarted, self.lease["task_id"], self.lease["lease"], "crossref_work")
                self.assertEqual((gap["reason"], gap["retry_at"]), ("rate_limited", first["retry_at"]))
            get.assert_called_once()
        with patch.object(watch_sources, "get_bytes", return_value=b"{}"):
            gap = self.call("capture_public", **self.lease, provider="sec_filing")
            self.assertEqual(gap["status"], "gap")
        self.conn.execute("UPDATE external_cooldowns SET next_at='2000'")
        def lose_lease(*args, **kwargs):
            self.assertFalse(self.conn.in_transaction)
            concurrent = research.capture_public(self.conn, self.lease["task_id"], self.lease["lease"], "crossref_work")
            self.assertEqual(concurrent["reason"], "rate_limited")
            agent_tasks.fail(self.conn, "public", **self.lease)
            return CROSSREF
        with patch.object(watch_sources, "get_bytes", side_effect=lose_lease):
            self.call("capture_public", **self.lease, provider="crossref_work", error=True)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM documents").fetchone()[0], 0)


class PrivateMCP(unittest.TestCase):
    def test_scope_checked_before_connecting(self):
        async def run():
            async with downstream_mcp.connect("public", "wealthfolio", "", None):
                self.fail("Unexpected connection")
        with self.assertRaisesRegex(ValueError, "scope"):
            asyncio.run(run())

    @unittest.skipUnless(find_spec("mcp"), "Optional fiscal SDK")
    def test_streamable_http_private_reads_and_frozen_snapshot(self):
        import httpx
        from mcp.server.fastmcp import FastMCP
        server = FastMCP("test ledger", stateless_http=True, json_response=True)
        seen = []
        @server.tool()
        def get_holdings(viewMode: str) -> dict:
            seen.append(viewMode)
            return dict(currency="USD",totalValue=100,holdings=[dict(symbol="XYZ",assetId="a1",currency="USD",
                        marketValueBase=100,holdingType="security")])
        @server.tool()
        def get_cash_balances() -> dict:
            return dict(baseCurrency="USD",grandTotalBase=0,accounts=[])
        @server.tool()
        def get_quote_history(assetId: str, startDate: str, endDate: str, source: str, limit: int) -> dict:
            return dict(quoteCurrency="USD",assetId=assetId,quotes=[
                dict(date=endDate,currency="USD",source=source,close=100)])
        @server.tool()
        def place_order() -> dict:
            self.fail("Unexpected upstream invocation")
        app = server.streamable_http_app()
        client = httpx.AsyncClient
        def transport(**kwargs):
            return client(transport=httpx.ASGITransport(app=app), **kwargs)
        async def run():
            async with app.router.lifespan_context(app):
                async with downstream_mcp.connect("portfolio","wealthfolio","http://localhost:8000/mcp",None) as read:
                    with self.assertRaisesRegex(ValueError,"unavailable"):
                        await read("place_order", {})
                return await portfolio_upstream.freeze_wallet(2,"ledger","split-adjusted-price",[],None)
        with patch.object(httpx,"AsyncClient",side_effect=transport), patch.dict("os.environ",
                WEALTHFOLIO_MCP_URL="http://localhost:8000/mcp",WEALTHFOLIO_TOKEN="example"):
            packet = asyncio.run(run())
        self.assertEqual(seen, ["table"])
        self.assertEqual(portfolio.validate(packet), {"XYZ":100})
        receipts = packet["acquisition"]["receipts"]
        self.assertEqual({r["tool"] for r in receipts}, {"get_holdings","get_cash_balances","get_quote_history"})
        self.assertTrue(all(r["received_at"] <= packet["as_of"] and len(r["version_hash"]) == 64 for r in receipts))
        receipts[0]["received_at"] = "2099-01-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "receipt"):
            portfolio.validate(packet)

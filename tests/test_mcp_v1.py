import asyncio
import base64
import hashlib
import hmac
import io
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

from starlette.requests import Request

from stockinsight import assistant_events as events, assistant_mcp as mcp, config, db, desktop_mcp, research


class EventTransportTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "v1.sqlite3"
        self.conn = self.enterContext(closing(db.connect(self.path)))
        self.key = "whsec_" + base64.b64encode(bytes(range(32))).decode()
        self.route = {"name": "alert.qualified", "arguments": {}, "delivery": {
            "mode": "webhook", "url": "https://chatgpt.com/private-callback", "secret": self.key}}
        self.envelope = {"alert_id": "alert_one"}

    def test_signed_retry_survives_restart_and_receipts_stay_independent(self):
        def challenge(url, keys, sub, ident, body):
            return json.dumps({"challenge": body["challenge"]}).encode()
        with patch.object(events, "_post", side_effect=challenge):
            sub = events.subscription(self.conn, self.route)["id"]
        ref = self.conn.execute("SELECT destination FROM subscriptions").fetchone()[0]
        self.assertNotIn("chatgpt", ref)
        self.assertEqual(json.loads(config.read_subscription(self.folder, ref))["key"], self.key)
        with db.write(self.conn):
            for _ in range(2):
                events.enqueue(self.conn, "alert.qualified", "alert_one", self.envelope)
        seen = []
        def send(url, keys, target, ident, body):
            seen.append((ident, target, body["name"], body["data"]))
            if len(seen) == 1:
                raise events.CallbackRejected(503)
        with patch.object(events, "_post", side_effect=send):
            events.tick(self.conn)
            self.conn.execute("UPDATE deliveries SET next_at='2000'")
            with closing(db.connect(self.path)) as reopened:
                events.tick(reopened)
        self.assertEqual(seen, [("alert_one", sub, "alert.qualified", self.envelope)] * 2)
        self.assertEqual(tuple(self.conn.execute("SELECT state,attempts FROM deliveries").fetchone()), ("accepted", 2))
        self.assertFalse(events.status(self.conn)["receipts"])
        events.record_receipt(self.conn, "alert_one", "main_dot", "observed alert_one")
        self.assertEqual(events.status(self.conn)["receipts"][0]["surface"], "main_dot")
        events.subscription(self.conn, self.route, remove=True)
        self.assertEqual(events.status(self.conn)["subscriptions"], 0)
        self.assertFalse((self.folder / "secrets" / ref).exists())

    def test_observed_renewals_are_distinct_from_a_resume_or_first_subscription(self):
        def challenge(url, keys, sub, ident, body):
            return json.dumps({"challenge":body["challenge"]}).encode()
        def status():
            return events.summary(self.conn)["subscription_validity"]["alert.qualified"]
        with patch.object(events, "_post", side_effect=challenge):
            result = events.subscription(self.conn,self.route)
            self.assertEqual(status(),dict(expires_at=result["refreshBefore"],last_renewal=None))
            events.subscription(self.conn,self.route)
            confirmed = status()["last_renewal"]
            self.assertIsNotNone(confirmed)
            events.subscription(self.conn,self.route,remove=True)
            self.assertIsNone(status()["expires_at"])
            events.subscription(self.conn,self.route)
            self.assertEqual(status()["last_renewal"],confirmed)
        self.assertEqual([r[0] for r in self.conn.execute("SELECT operation FROM subscription_changes ORDER BY rowid")],
                         ["started","renewed","cancelled","resumed"])
        self.assertNotIn("callback",json.dumps(status()))

    def test_challenge_wrong_and_real_signed_headers(self):
        with patch.object(events, "_post", return_value=b'{"challenge":"wrong"}'), self.assertRaises(ValueError):
            events.subscription(self.conn, self.route)
        connection = MagicMock()
        connection.getresponse.return_value.status = 204
        with (patch.object(events.socket, "getaddrinfo", return_value=[(None,None,None,None,("8.8.8.8",443))]),
              patch.object(events.socket, "create_connection"), patch.object(events.ssl, "create_default_context"),
              patch.object(events.http.client, "HTTPSConnection", return_value=connection), patch.object(events.time, "time", return_value=90)):
            events._post(self.route["delivery"]["url"], [self.key], "sub", "eid", {"example": 3})
        _, _, raw, headers = connection.request.call_args.args
        digest = hmac.digest(bytes(range(32)), b"eid.90." + raw, hashlib.sha256)
        self.assertEqual(headers["webhook-signature"], "v1," + base64.b64encode(digest).decode())
        self.assertEqual(headers["webhook-id"], "eid")

    def test_restored_subscription_can_resume_pending_research_without_historical_alerts(self):
        def challenge(url, keys, sub, ident, body):
            return json.dumps({"challenge":body["challenge"]}).encode()
        job_route = {**self.route, "name":"research.requested"}
        with patch.object(events, "_post", side_effect=challenge):
            for route in (self.route,job_route):
                events.subscription(self.conn,route)
            job = research.ask(self.conn, "Review a public filing")
            with db.write(self.conn):
                events.enqueue(self.conn, "alert.qualified", "historical", {"alert_id":"historical"})
                self.conn.execute("UPDATE outbox SET active=0 WHERE name='alert.qualified'")
                self.conn.execute("UPDATE deliveries SET state='retired'")
                self.conn.execute("UPDATE subscriptions SET destination='',expires='2000'")
            for route in (self.route,job_route):
                events.subscription(self.conn,route)
        with patch.object(events,"_send") as send:
            self.assertEqual(events.tick(self.conn), job["job_id"])
            self.assertIsNone(events.tick(self.conn))
            self.assertEqual(send.call_count, 1)

    def test_explicit_stdio_worker_never_falls_back_to_main(self):
        request = json.dumps({"jsonrpc":"2.0","method":"tools/list","id":1})
        with patch("http.client.HTTPConnection") as transport, patch.dict(
                "os.environ", STOCKINSIGHT_MCP_KEY="main",STOCKINSIGHT_WORKER_KEY=""):
            out = io.StringIO()
            desktop_mcp.serve(self.folder,8765,[request],out,worker=True)
            transport.assert_not_called()
            self.assertIn("error",json.loads(out.getvalue()))
            response = transport.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"id":1,"result":{}}'
            with patch.dict("os.environ",STOCKINSIGHT_WORKER_KEY="worker"):
                for role in ("main","worker"):
                    desktop_mcp.serve(self.folder,8765,[request],io.StringIO(),worker=role=="worker")
                    self.assertEqual(transport.return_value.request.call_args.args[-1]["X-StockInsight-Key"],role)
                    instructions = mcp.rpc(self.conn,"initialize",{},role=role)["instructions"]
                    self.assertEqual("claim_task" in instructions,role=="worker")
                    self.assertEqual("list_reports" in instructions,role=="main")

    def test_http_auth_tool_discovery_and_forced_private_call(self):
        def call(method, params, headers):
            msg = json.dumps({"jsonrpc":"2.0", "method":method, "id":1, "params":params}).encode()
            async def receive():
                return {"type":"http.request","body":msg}
            request = Request({"type":"http", "method":"POST", "headers":[(b"content-type",b"application/json"), *headers]}, receive)
            return asyncio.run(mcp.endpoint(request, self.path))
        with patch.dict("os.environ", STOCKINSIGHT_MCP_KEY="research-key", STOCKINSIGHT_PORTFOLIO_KEY="portfolio-key"):
            primary = [(b"x-stockinsight-key",b"research-key")]
            extra = [(b"x-stockinsight-portfolio-key",b"portfolio-key")]
            self.assertEqual(call("tools/list", {}, extra).status_code, 403)
            self.assertEqual(call("tools/list", {}, primary+[(b"origin",b"http://example.com")]).status_code, 403)
            for keys, permitted in ((primary,False), (primary+extra,True)):
                result = json.loads(call("tools/list", {}, keys).body)["result"]
                self.assertEqual("analyze_portfolio_change" in {r["name"] for r in result["tools"]}, permitted)
            result = json.loads(call("tools/call", {"name":"analyze_portfolio_change","arguments":{}},primary).body)
            self.assertTrue(result["result"]["isError"])
            names = json.loads(call("events/list", {}, primary).body)["result"]["events"]
            self.assertEqual({item["name"] for item in names}, set(events.EVENTS))
            job = research.ask(self.conn, "Investigate a case without public evidence.")
            args = {"job_id":job["job_id"], "worker_key":"isolated-research-worker"}
            for tool, fields in (("claim_research", args),
                                 ("close_research_gap", {**args,"reason":"No public passage at cutoff.","next_check":"Obtain a filing."})):
                reply = json.loads(call("tools/call", {"name":tool,"arguments":fields}, primary).body)["result"]
                self.assertFalse(reply["isError"], reply["content"])
            self.assertEqual(json.loads(reply["content"][0]["text"])["state"],"gap")

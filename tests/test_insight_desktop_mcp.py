"""Exercise the private desktop launch manifest with a real MCP subprocess."""

import importlib.util
import json
import os
import secrets
import sqlite3
import tempfile
import unittest
from base64 import b64encode
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import assistant, assistant_events, assistant_mcp, db, desktop_mcp, launcher, replay, replay_client


class Scope(unittest.TestCase):
    def test_personal_discovery_does_not_migrate_the_running_desk(self):
        with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, LOCALAPPDATA=scratch, DEV_DATA_ROOT=""):
            personal = desktop_mcp.personal_directory()
            path = personal / "research.sqlite3"
            for version in (15, 16):
                with self.subTest(version=version), patch.object(assistant_mcp, "token", return_value=b"test-only"):
                    with patch.object(db, "migrations", return_value=db.migrations()[:version]):
                        with closing(db.connect(path, fixture=False)) as old:
                            assistant.configure(old)
                    with desktop_mcp.workspace_connection(personal, personal=True, inspect_only=True) as inspector:
                        data = assistant_mcp.rpc(inspector, "tools/list", {})
                        self.assertTrue(data["tools"])
                        self.assertIn("jobs", assistant_mcp.health(inspector))
                        self.assertEqual(inspector.execute("PRAGMA query_only").fetchone()[0], 1)
                    with self.assertRaisesRegex(ValueError, "Restart the personal"):
                        with desktop_mcp.workspace_connection(personal, personal=True):
                            self.fail("A new worker entered the older live desk")
                    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as unchanged:
                        self.assertEqual(unchanged.execute("SELECT max(version) FROM migrations").fetchone()[0], version)

    def test_personal_manifest_selects_only_the_current_users_existing_live_desk(self):
        with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, LOCALAPPDATA=scratch, DEV_DATA_ROOT=""):
            personal = desktop_mcp.personal_directory()
            path = personal / "research.sqlite3"
            with self.assertRaises(sqlite3.OperationalError):
                desktop_mcp.package(personal, personal=True)
            with closing(db.connect(path, fixture=True)) as conn:
                assistant.configure(conn)
            with self.assertRaisesRegex(ValueError, "cannot target a replay"):
                desktop_mcp.package(personal, personal=True)
            other = Path(scratch) / "other"
            with closing(db.connect(other / "research.sqlite3", fixture=False)) as conn:
                assistant.configure(conn)
            with self.assertRaisesRegex(ValueError, "Windows user's personal"):
                desktop_mcp.package(other, personal=True)
        with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, LOCALAPPDATA=scratch, DEV_DATA_ROOT=""):
            personal = desktop_mcp.personal_directory()
            with closing(db.connect(personal / "research.sqlite3", fixture=False)) as conn:
                assistant.configure(conn)
            with patch.object(assistant_mcp, "token", return_value=b"test-only"):
                root = desktop_mcp.package(personal, personal=True)
            config = json.loads((root / "plugins/stock-insight/.mcp.json").read_text())
            server = config["mcpServers"]["stock-insight"]
            self.assertEqual(server["args"][-2:], ["serve", "--personal"])

    def test_refuse_missing_and_personal_database(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            with self.assertRaises(sqlite3.OperationalError):
                desktop_mcp.package(directory)
            path = directory / "research.sqlite3"
            self.assertFalse(path.exists())
            with closing(db.connect(path, fixture=False)) as conn:
                assistant.configure(conn, "Historical replay · company")
            with self.assertRaisesRegex(ValueError, "dedicated"):
                desktop_mcp.package(directory)
            self.assertFalse((directory / "desktop-marketplace").exists())


@unittest.skipUnless(os.name == "nt" and importlib.util.find_spec("mcp"), "requires Windows DPAPI and fiscal extra")
class DesktopTransport(unittest.IsolatedAsyncioTestCase):
    async def test_personal_manifest_discovers_and_subscribes_to_events_through_its_desk(self):
        from mcp import ClientSession, McpError, StdioServerParameters, types
        from mcp.client.stdio import stdio_client
        from stockinsight.web import application
        from tests.test_insight_web import served

        with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, DEV_DATA_ROOT=scratch):
            directory = desktop_mcp.personal_directory()
            path = directory / "research.sqlite3"
            with closing(db.connect(path)) as conn:
                assistant.configure(conn)
            assistant_mcp.token(path, create=True)
            root = desktop_mcp.package(directory, personal=True)
            manifest = root / "plugins/stock-insight/.mcp.json"
            launch = json.loads(manifest.read_text(encoding="utf-8"))["mcpServers"]["stock-insight"]
            async with stdio_client(StdioServerParameters(**launch, env={"DEV_DATA_ROOT": scratch})) as (r, w), ClientSession(r, w) as session:
                async def event(method, params):
                    request = types.Request[dict, str](method=method, params=params)
                    return await session.send_request(request, types.Result)

                self.assertEqual((await session.initialize()).capabilities.events, {})
                self.assertIn("monitor_health", {tool.name for tool in (await session.list_tools()).tools})
                catalog = await event("events/list", {})
                self.assertEqual([(item["name"], item["delivery"]) for item in catalog.events],
                                 [("research.requested", ["webhook"]), ("alert.qualified", ["webhook"])])
                route = {"mode": "webhook", "url": "https://chatgpt.com/isolated-desktop-test"}
                params = {"name": "research.requested", "arguments": {}, "delivery": route}
                signed = {**params, "delivery": {**route, "secret": "whsec_" + b64encode(secrets.token_bytes(32)).decode()}}
                with self.assertRaisesRegex(McpError, "Open the Personal Stock Insight desk"):
                    await event("events/subscribe", signed)

                def echo_challenge(url, keys, sub, ident, body):
                    self.assertEqual((url, body["type"]), (route["url"], "verification"))
                    return json.dumps({"challenge": body["challenge"]}).encode()

                with (served(lambda port: application(path, port, "isolated-test")) as port,
                      launcher.background_session(directory, port, "isolated-test"),
                      patch.object(assistant_events, "_post", side_effect=echo_challenge) as receiver,
                      closing(db.connect(path)) as desk):
                    with self.assertRaises(McpError) as invalid:
                        await event("events/subscribe", params)
                    self.assertEqual(invalid.exception.error.code, -32015)
                    self.assertEqual(assistant_mcp.status(desk)["subscriptions"], 0)
                    first = await event("events/subscribe", signed)
                    self.assertEqual((await event("events/subscribe", signed)).id, first.id)
                    self.assertEqual(assistant_mcp.status(desk)["subscriptions"], 1)
                    self.assertEqual(receiver.call_count, 1)
                    await event("events/unsubscribe", params)
                    self.assertEqual(assistant_mcp.status(desk)["subscriptions"], 0)

    async def test_manifest_claim_research_and_follow_up(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            path = directory / "research.sqlite3"
            with closing(replay.workspace(directory, "company")) as conn:
                job = replay.advance(conn, "company")["jobs"][0]["id"]
            with self.assertRaisesRegex(ValueError, "Enable"):
                desktop_mcp.package(directory)
            assistant_mcp.token(path, create=True)
            market = desktop_mcp.package(directory)
            self.assertEqual(desktop_mcp.package(directory), market)
            manifest = market / "plugins/stock-insight-replay/.mcp.json"
            launch = json.loads(manifest.read_text(encoding="utf-8"))["mcpServers"]["stock-insight-replay"]
            config = {"enabled": True, "transport": {"type": "stdio", **launch},
                      "enabled_tools": ["monitor_health", "claim_research"], "disabled_tools": ["claim_research"]}
            filtered = await replay_client.request(config, "tools/list", {})
            self.assertEqual([item["name"] for item in filtered["tools"]], ["monitor_health"])
            with self.assertRaisesRegex(ValueError, "tool is disabled"):
                await replay_client.request(config, "claim_research", {})
            with self.assertRaisesRegex(ValueError, "plugin is disabled"):
                await replay_client.request({**config, "enabled": False}, "monitor_health", {})
            async with stdio_client(StdioServerParameters(**launch)) as (r, w), ClientSession(r, w) as session:
                self.assertNotIn("events", (await session.initialize()).capabilities.model_dump(exclude_none=True))
                tools = {t.name for t in (await session.list_tools()).tools}
                self.assertEqual(tools, (assistant_mcp.TOOLS.keys() - {"capture_public"}) | {
                    "search_questions","read_question","ask_about_question","list_question_requests","answer_question_request"})

                async def call(name, **args):
                    result = await session.call_tool(name, args)
                    self.assertFalse(result.isError, result.content)
                    return json.loads(result.content[0].text)

                self.assertEqual((await call("monitor_health"))["pending"][0]["job_id"], job)
                for followup in (False, True):
                    current_job = job
                    if followup:
                        with closing(db.connect(path, fixture=True)) as conn:
                            self.assertEqual(replay.advance(conn, "company")["step"], "filing")
                        request = dict(case_id=job, question="What changes if demand slows?", request_key="follow-1")
                        reply = await call("request_followup", **request)
                        self.assertEqual(reply, await call("request_followup", **request))
                        current_job = reply["job_id"]
                    args = dict(job_id=current_job, worker_key=secrets.token_hex(20))
                    self.assertEqual((await call("claim_research", **args))["case_id"], job)
                    passages = [
                        await call("read_evidence", **args, passage_id=item["id"])
                        for item in await call("list_evidence", **args)
                    ]
                    periods = {p["financial"]["period_label"]: p["id"] for p in passages if p.get("financial")}
                    calc = await call("compare_financials", **args, current=periods["Q2 FY25"], baseline=periods["Q1 FY25"])
                    self.assertEqual((calc["difference"], calc["percent_change"]), ("3996", "15.3433"))
                    self.assertEqual(any(p["origin"] == "historical_filing" for p in passages), followup)
                    submission = dict(
                        **args, passage_ids=[p["id"] for p in passages], calculation_ids=[calc["receipt"]],
                        hypothesis="Growing shipments could lift next-quarter revenue.",
                        alternative="Order timing could account for some of the increase.",
                        next_check="Read the next quarter's revenue and inventory disclosure.",
                    )
                    result = await call("accept_research", **submission)
                    self.assertEqual(result, await call("accept_research", **submission))
                    self.assertEqual(len(result["citations"]), 3 if followup else 2)
                self.assertEqual([j["state"] for j in (await call("read_case", case_id=job))["jobs"]], ["accepted"] * 2)
                with closing(db.connect(path, fixture=True)) as conn:
                    self.assertEqual(len(assistant.case(conn, job)["jobs"]), 2)
                    conn.execute("UPDATE assistant_profile SET enabled=0")
                self.assertTrue((await session.call_tool("monitor_health", {})).isError)

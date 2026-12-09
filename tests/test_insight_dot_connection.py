"""Personal desk commissioning, transport lifetime and the difference between readiness and a subscription."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from base64 import b64encode
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from stockinsight import assistant, assistant_mcp, db, dot_connection
from stockinsight.web import application
from tests.test_insight_web import FormFields, served


class DotConnectionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "StockInsight" / "personal" / "research.sqlite3"
        self.conn = self.enterContext(closing(db.connect(self.path)))
        assistant.configure(self.conn, "Personal")
        self.dot = dot_connection.DotConnection(self.path, 8765)
        self.tunnel = "tunnel_localtest0123"
        self.key = "isolated-runtime-key"

    def test_client_binds_only_verified_mcp_and_hides_both_keys(self):
        http = self.enterContext(patch.object(assistant_mcp.http.client, "HTTPConnection"))
        result = http.return_value.getresponse.return_value
        result.status = 200
        result.read.return_value = json.dumps({"result": {"serverInfo": {"name": "Stock Insight"}}}).encode()
        self.enterContext(patch.object(assistant_mcp, "token", return_value="isolated-desk-key"))
        self.enterContext(patch.dict(os.environ, {"OPENAI_ADMIN_KEY": "unrelated", "MCP_SERVER_URL": "unrelated"}))
        launch = self.enterContext(patch.object(assistant_mcp.subprocess, "Popen"))
        health = self.root / "url"
        assistant_mcp.tunnel_process(self.path, 8765, self.tunnel, self.key, client="official", health_file=health)
        http.assert_called_once_with("127.0.0.1", 8765, timeout=3)
        command = launch.call_args.args[0]
        options = launch.call_args.kwargs
        self.assertIn("http://127.0.0.1:8765/mcp", command)
        self.assertIn("127.0.0.1:0", command)
        self.assertIn(str(health), command)
        self.assertNotIn(self.key, str(command))
        self.assertNotIn("isolated-desk-key", str(command))
        self.assertNotIn("OPENAI_ADMIN_KEY", options["env"])
        self.assertNotIn("MCP_SERVER_URL", options["env"])
        self.assertEqual(options["env"]["CONTROL_PLANE_API_KEY"], self.key)
        self.assertEqual(options["env"]["STOCKINSIGHT_TUNNEL_AUTH"], "isolated-desk-key")
        result.status = 403
        with self.assertRaises(ValueError):
            assistant_mcp.tunnel_process(self.path, 8765, self.tunnel, self.key, client="official")
        self.assertEqual(launch.call_count, 1)

    @unittest.skipUnless(os.name == "nt", "Windows user protection")
    def test_persistence_rotation_and_revocation(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "DEV_DATA_ROOT": ""}):
            self.assertIsNone(dot_connection.for_workspace(self.root / "other.sqlite3", 8765))
            self.assertIsNotNone(dot_connection.for_workspace(self.path, 8765))
        with self.assertRaises(ValueError):
            self.dot.configure("wrong", self.key)
        self.assertFalse(self.dot.settings.exists())
        self.dot.configure(self.tunnel, self.key)
        self.assertNotIn(self.key.encode(), self.dot.settings.read_bytes())
        restart = dot_connection.DotConnection(self.path, 8765)
        self.assertEqual(restart._read(), {"id": self.tunnel, "key": self.key})
        with db.write(self.conn):
            self.conn.execute("INSERT INTO assistant_subscriptions VALUES ('sub_test',?,'2099','2026')", (b"opaque",))
        restart.configure(self.tunnel, "rotated-runtime-key")
        self.assertEqual(assistant_mcp.status(self.conn)["subscriptions"], 1)
        restart.configure("tunnel_newworkspace", self.key)
        self.assertEqual(assistant_mcp.status(self.conn)["subscriptions"], 0)
        self.assertEqual(self.conn.execute("SELECT length(destination) FROM assistant_subscriptions").fetchone()[0], 0)
        restart.settings.write_bytes(b"unreadable-old-settings")
        restart.configure(self.tunnel, self.key)
        restart.disconnect()
        restart.disconnect()
        self.assertEqual(restart.status(), {"configured": False, "phase": "unconfigured"})
        with db.write(self.conn):
            self.conn.execute("UPDATE assistant_profile SET replay_clock='2026-01-01'")
        with self.assertRaises(ValueError):
            restart.configure(self.tunnel, self.key)

    @unittest.skipUnless(os.name == "nt", "Windows job ownership and user protection")
    def test_background_client_retries_after_exit_and_stops_with_the_desk(self):
        launched = Event()
        processes = []

        def start(path, port, target, credential, *, health_file):
            self.assertEqual((path, port, target, credential), (self.path, 8765, self.tunnel, self.key))
            health_file.write_text("http://127.0.0.1:12345", encoding="ascii")
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(40)"],
                                     creationflags=subprocess.CREATE_NO_WINDOW)
            processes.append(child)
            launched.set()
            return child

        self.enterContext(patch.object(assistant_mcp, "tunnel_process", side_effect=start))
        probe = self.enterContext(patch.object(dot_connection.subprocess, "run", return_value=Mock(returncode=0)))
        with self.dot.running():
            self.assertFalse(launched.is_set())
            self.dot.configure(self.tunnel, self.key)
            self.assertTrue(launched.wait(5))

            def wait_ready():
                deadline = time.monotonic() + 5
                while self.dot.status()["phase"] != "ready" and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(self.dot.status()["phase"], "ready")

            wait_ready()
            self.assertIn("--require-control-plane-poll", probe.call_args.args[0])
            self.assertEqual(assistant_mcp.status(self.conn)["subscriptions"], 0)
            probe.return_value.returncode = 1
            self.assertEqual(self.dot.status()["phase"], "connecting")
            probe.return_value.returncode = 0
            launched.clear()
            processes[0].terminate()
            self.assertTrue(launched.wait(9))
            wait_ready()
        self.assertEqual(len(processes), 2)
        self.assertTrue(all(child.poll() is not None for child in processes))
        self.assertTrue(self.dot.settings.exists())

    @unittest.skipUnless(os.name == "nt", "Windows Personal setup UI")
    def test_status_and_protected_setup_form(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "DEV_DATA_ROOT": ""}), served(
            lambda port: application(self.path, port, "local-test-password")
        ) as port:
            origin = f"http://127.0.0.1:{port}"
            basic = "Basic " + b64encode(b"research:local-test-password").decode()

            def request(route, form=None, *, auth=basic, source=origin, language="en"):
                headers = {"Authorization": auth}
                if language != "en":
                    headers["Cookie"] = "stockinsight_language=" + language
                if form is not None:
                    headers.update({"Origin": source, "Content-Type": "application/x-www-form-urlencoded"})
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
                    client.request("GET" if form is None else "POST", route, urlencode(form) if form is not None else None, headers)
                    response = client.getresponse()
                    return response.status, response.getheader("Location"), response.read().decode()

            self.assertEqual(request("/status", auth="")[0], 401)
            code, _, html = request("/status")
            self.assertEqual(code, 200)
            self.assertIn("Waiting for DOT to subscribe", html)
            self.assertIn("等待 DOT 订阅", request("/status", language="zh-CN")[2])
            csrf = FormFields(html).values["csrf"]
            form = {"csrf": csrf, "tunnel_id": self.tunnel, "runtime_key": self.key}
            self.assertEqual(request("/actions/dot-connect", form, source="https://example.org")[0], 403)
            self.assertEqual(request("/actions/dot-connect", {**form, "csrf": "wrong"})[0], 403)
            code, _, error = request("/actions/dot-connect", {**form, "tunnel_id": "invalid"})
            self.assertEqual(code, 400)
            self.assertIn("full tunnel_ ID", error)
            self.assertIn("完整 ID", request("/actions/dot-connect", {**form, "tunnel_id": "invalid"}, language="zh-CN")[2])
            self.assertNotIn(self.key, error)
            self.assertEqual(request("/actions/dot-connect", form)[:2], (303, "/status#dot-alerts"))
            body = request("/status")[2]
            self.assertIn("Replace private connection", body)
            self.assertIn("更换私有连接", request("/status", language="zh-CN")[2])
            self.assertNotIn(self.key, body)
            self.assertEqual(request("/actions/dot-disconnect", {"csrf": csrf})[0], 400)
            self.assertEqual(request("/actions/dot-disconnect", {"csrf": csrf, "confirm": "yes"})[0], 303)
            self.assertFalse(self.dot.settings.exists())

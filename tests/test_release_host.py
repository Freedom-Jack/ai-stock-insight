"""Exercise managed installs without GitHub, the owner's workspace or external feeds."""
from argparse import Namespace
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ops import release_host as host
from stockinsight import db, release_status


def release(number):
    commit = str(number) * 40
    return dict(tag=f"stock-insight-{number}-{commit[:12]}",
                manifest=dict(sequence=number, commit=commit, schema=len(db.migrations()), contract=1))


class HostTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.args = Namespace(root=root, role="active", workspace=root / "test-db",
                              extra=["semantic"], tray=False, once=False)
        self.host = host.Host(self.args)
        self.latest = self.enterContext(patch.object(host.release_source, "latest", return_value=release(2)))
        self.old = self.install(release(1))
        self.host.save("current", current=self.old, sequence=1, latest="1"*40)

    def install(self, item):
        name = item["tag"] + "-abcdefgh"
        app = self.host.slot(name)
        app.mkdir(parents=True)
        (app / "release.json").write_text(json.dumps(item["manifest"]), encoding="utf-8")
        return name

    def test_standby_stages_without_launch_or_credentials(self):
        self.args.role, self.args.once, self.args.workspace = "standby", True, None
        with patch.dict(os.environ, STOCKINSIGHT_RELEASE_TOKEN="secret", STOCKINSIGHT_MCP_KEY="private",
                        UV_PROJECT_ENVIRONMENT="unsafe"):
            standby = host.Host(self.args)
        with patch.object(host.release_source, "extract") as download, patch.object(host.subprocess, "run") as run, \
                patch.object(standby, "start") as start, patch.object(standby,"activate") as activate:
            self.assertEqual(standby.run(), 0)
            self.assertEqual(standby.state["phase"], "staged")
            self.assertEqual(standby.state["current"], self.old)
            download.assert_called_once()
            sync, check = run.call_args_list
            self.assertIn("--locked", sync.args[0])
            self.assertIn("semantic", sync.args[0])
            self.assertIn("standby", check.args[0])
            self.assertNotIn("STOCKINSIGHT_RELEASE_TOKEN", check.kwargs["env"])
            self.assertNotIn("STOCKINSIGHT_MCP_KEY", check.kwargs["env"])
            self.assertNotIn("STOCKINSIGHT_DATA_DIR", check.kwargs["env"])
            self.assertTrue(Path(sync.kwargs["env"]["UV_PROJECT_ENVIRONMENT"]).is_relative_to(self.args.root))
            start.assert_not_called()
            activate.assert_not_called()

    def test_no_automatic_migration_contract_change_or_downgrade(self):
        with patch.object(self.host,"stage") as stage:
            for key in ("schema", "contract"):
                item = release(2)
                item["manifest"][key] += 1
                self.latest.return_value = item
                self.host.update()
                self.assertEqual(self.host.state["phase"], "manual")
            self.latest.return_value = release(1)
            with self.assertRaises(ValueError):
                self.host.update()
            stage.assert_not_called()

    def test_rollback_does_not_restore_database_or_retry_bad_build(self):
        new = self.install(release(2))
        with patch.object(self.host,"stage",return_value=new) as stage, \
                patch.object(self.host,"start",side_effect=[RuntimeError("boot"), None]) as start, \
                patch.object(host.subprocess, "run") as checkpoint:
            self.host.update()
            self.assertEqual([c.args[0] for c in start.call_args_list], [new, self.old])
            self.assertEqual(self.host.state["phase"], "rollback")
            self.host.update()
            self.assertEqual(self.host.state["phase"], "blocked")
            stage.assert_called_once()
            checkpoint.assert_called_once()
            self.assertEqual(checkpoint.call_args.args[0][-1], "checkpoint")
            self.assertEqual(host.Host(self.args).state["current"], self.old)

    def test_switch_only_after_checkpoint_and_readiness(self):
        new = self.install(release(2))
        sequence = []
        def boot(name):
            self.assertEqual(self.host.state["current"], self.old)
            sequence.append(name)
        with patch.object(self.host,"stage",return_value=new), patch.object(self.host,"start",side_effect=boot), \
                patch.object(self.host,"stop", side_effect=lambda: sequence.append("stop")), \
                patch.object(host.subprocess,"run",side_effect=lambda *a,**kw: sequence.append("checkpoint")):
            self.host.update()
            self.assertEqual(sequence, ["checkpoint", "stop", new])
            self.assertEqual(host.Host(self.args).state["current"], new)
            self.assertEqual(self.host.state["previous"], self.old)

    def test_handover_checkpoints_online_and_only_boots_prepared_version(self):
        self.args.once = True
        new = self.install(release(2))
        with patch.object(self.host, "stage", return_value=new), patch.object(self.host, "start") as start, \
                patch.object(host.subprocess, "run") as checkpoint:
            self.assertEqual(self.host.run(), 0)
            start.assert_not_called()
            checkpoint.assert_called_once()
            self.assertEqual(self.host.state["phase"], "prepared")
        self.args.once = False
        active = host.Host(self.args)
        active.args.workspace = self.args.root / "wrong"
        with self.assertRaises(RuntimeError):
            active.run()
        active.args.workspace = self.args.root / "test-db"
        with patch.object(active, "check"), patch.object(active, "start", side_effect=lambda _: active.done.set()) as start:
            active.run()
            start.assert_called_once_with(new)
            self.assertEqual(active.state["current"], new)

    def test_failed_checkpoint_does_not_stop_prior_release(self):
        with patch.object(self.host,"start") as start, patch.object(self.host,"stop") as stop, \
                patch.object(host.subprocess,"run",side_effect=OSError):
            with self.assertRaises(OSError):
                self.host.activate("unused")
            stop.assert_not_called()
            start.assert_not_called()
            self.assertEqual(self.host.state["current"], self.old)

    def test_cached_boot_precedes_network_and_honors_exit(self):
        self.latest.side_effect = OSError
        with patch.object(self.host,"check"), patch.object(self.host,"child") as child, patch.object(self.host,"start") as start, \
                patch.object(self.host.done,"wait",side_effect=lambda _: self.host.done.set() or True):
            child.stdin.closed = False
            self.host.run()
            start.assert_called_once_with(self.old)
            self.assertEqual(self.host.state["phase"], "failed")

    def test_exact_schema_required_even_before_first_boot(self):
        path = self.args.workspace / "research.sqlite3"
        with self.assertRaises(ValueError):
            release_status.check_workspace(path)
        self.assertFalse(path.exists())
        with closing(db.connect(path)) as conn:
            release_status.check_workspace(path)
            conn.execute("DELETE FROM migrations WHERE version=?", (len(db.migrations()),))
            with self.assertRaises(ValueError):
                release_status.check_workspace(path)
            self.assertEqual(db.schema_version(conn), len(db.migrations()) - 1)

    def test_standby_preflight_builds_real_mcp_and_workbench_without_workspace(self):
        with patch.object(release_status, "BUILD", release(2)["manifest"]), \
                patch.object(sys, "argv", ["release_status", "standby"]), \
                patch.object(release_status, "check_workspace") as workspace:
            release_status.preflight()
            workspace.assert_not_called()

    def test_version_status_rejects_stale_or_mismatched_evidence(self):
        with closing(db.connect(":memory:")) as conn, patch.dict(os.environ,STOCKINSIGHT_RELEASE_STATE=str(self.host.file)), \
                patch.object(release_status,"BUILD",release(1)["manifest"]):
            self.host.save("current", checked=db.now())
            status = release_status.status(conn)
            self.assertEqual(status["phase"], "current")
            self.assertNotIn("brief",status)
            release_status.record_client(conn,"get_alert","full")
            release_status.record_client(conn,"list_reports","brief")
            self.assertNotIn("brief",release_status.status(conn))
            release_status.record_client(conn,"read_report_page","brief")
            self.assertIn("brief",release_status.status(conn))
            self.host.save("current",checked=(datetime.now(UTC)-timedelta(hours=1)).isoformat())
            self.assertEqual(release_status.status(conn)["phase"],"unknown")
            self.host.save("current",checked=db.now(),latest="2"*40)
            self.assertEqual(release_status.status(conn)["phase"],"unknown")

    def test_managed_server_starts_and_stops_with_parent_pipe(self):
        # Real loopback HTTP and scheduler ownership, synthetic progress, no collectors.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = sock.getsockname()[1]
        program = """
import os, sys, threading
from stockinsight import assistant_mcp, config, continuity, db, monitor_stream
from stockinsight.__main__ import create_server
rpc = assistant_mcp.rpc
def probe(*args, **kwargs):
    # A blocking Windows CRT read holds the descriptor lock. The MCP worker
    # must be able to acquire it while the supervisor still owns the pipe.
    assert threading.current_thread() is not threading.main_thread()
    os.close(os.dup(0))
    return rpc(*args, **kwargs)
assistant_mcp.rpc = probe
def simulate(path, stop):
    conn = db.connect(path)
    continuity.start_lanes(conn, db.now())
    for name in ('router','sender'):
        continuity.progress(conn, name, db.now())
    conn.close()
    stop.wait()
monitor_stream.run_foreground = simulate
create_server(config.data_dir(), int(sys.argv[1])).run()
"""
        ready = self.args.root / "ready"
        env = dict(self.host.build_env, STOCKINSIGHT_DATA_DIR=str(self.args.workspace),
                   STOCKINSIGHT_RELEASE_READY=str(ready), STOCKINSIGHT_WEB_PASSWORD="test-only",
                   STOCKINSIGHT_MCP_KEY="test-main")
        with subprocess.Popen([sys.executable,"-EsB","-c",program,str(port)],
                              env=env,stdin=subprocess.PIPE,stderr=subprocess.PIPE) as child:
            try:
                for _ in range(600):
                    if ready.is_file() or child.poll() is not None:
                        break
                    try:
                        child.wait(timeout=.1)
                    except subprocess.TimeoutExpired:
                        pass
                # Repeat the authenticated probe with the parent pipe still open.
                if not ready.is_file():
                    child.stdin.close()
                    child.wait(timeout=15)
                    self.fail(f"Managed service did not become ready: {child.stderr.read()!r}")
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as client:
                    client.request("POST", "/mcp", json.dumps({"jsonrpc":"2.0", "id":1, "method":"tools/list"}),
                                   {"Content-Type":"application/json", "X-StockInsight-Key":"test-main"})
                    response = client.getresponse()
                    self.assertEqual(response.status, 200)
                    tools = json.loads(response.read())["result"]["tools"]
                    self.assertIn("get_alert", {tool["name"] for tool in tools})
                child.stdin.close()
                child.wait(timeout=15)
                self.assertEqual(child.returncode, 0, child.stderr.read())
            finally:
                if child.poll() is None:
                    child.kill()

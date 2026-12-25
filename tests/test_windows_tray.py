import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from stockinsight.__main__ import create_server


class ServiceTests(unittest.TestCase):
    def test_server_without_console_uses_private_loopback(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "desk"
        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):
            server = create_server(folder, 18765)
        self.assertEqual((server.config.host, server.config.port), ("127.0.0.1", 18765))
        self.assertFalse(server.config.proxy_headers)
        self.assertFalse(server.config.access_log)
        self.assertTrue((folder / "research.sqlite3").exists())


@unittest.skipUnless(sys.platform == "win32", "Windows notification area")
class TrayTests(unittest.TestCase):
    def test_timeout_tolerated_and_local_snapshots_bound_to_pid(self):
        from ops.windows import dot
        state,stop,process = Mock(),Mock(),Mock(pid=27)
        process.poll.return_value=None
        stop.wait.side_effect=[False,False,False,False,True]
        probe=Path(self.enterContext(tempfile.TemporaryDirectory()))/"url"
        probe.write_text("http://127.0.0.1:1001")
        data=dict(ready=True,runtime=dict(instance_id="one"),components={"control-plane":dict(status="ok")})
        with patch.object(dot,"_snapshot",side_effect=[data,data,TimeoutError(),data]), \
                patch.object(dot.subprocess,"run",side_effect=[dot.subprocess.TimeoutExpired("client",15),
                                Mock(returncode=0)]) as command:
            self.assertTrue(dot._monitor(stop,state,process,"client",probe))
            self.assertEqual(command.call_count,2)
            self.assertEqual(state.dot_phase,"ready")
            self.assertEqual(state.dot_checked_at,state.dot_last_ok)
            process.kill.assert_not_called()
        with patch.object(dot,"_snapshot",return_value=data):
            with self.assertRaises(ValueError):
                dot._check("client",probe,process,"different")
            data["components"]["control-plane"]["status"]="degraded"
            self.assertFalse(dot._check("client",probe,process,"one")[0])
        with patch.object(dot.http.client,"HTTPConnection") as connection:
            for value in ("http://example.org:4321","http://127.0.0.1:2/?secret", "http://127.0.0.1:98888"):
                probe.write_text(value)
                with self.assertRaises(ValueError):
                    dot._snapshot(probe)
            connection.assert_not_called()

    def test_sustained_fault_releases_client_for_supervised_restart(self):
        from ops.windows import dot
        stop,process,state=Mock(),Mock(),Mock()
        process.poll.return_value=None
        stop.wait.return_value=False
        with patch.object(dot,"_check",side_effect=TimeoutError()), \
                patch.object(dot.time,"monotonic",side_effect=[0.0,50,180]):
            self.assertFalse(dot._monitor(stop,state,process,None,None))
        self.assertEqual(stop.wait.call_count,3)
        self.assertEqual(state.dot_phase,"uncertain")

    def test_companion_job_owns_a_real_child_on_windows(self):
        from ops.windows import dot
        with dot._owned([sys.executable,"-I","-B","-c","import time; time.sleep(60)"],os.environ.copy()) as process:
            self.assertIsNone(process.poll())
        self.assertIsNotNone(process.poll())

    def test_private_tunnel_is_opt_in_and_never_forwards_other_credentials(self):
        import json
        import win32crypt
        from ops.windows import dot
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test"
        source = folder.parent / "old"
        def sealed(ident):
            return win32crypt.CryptProtectData(json.dumps(dict(id=ident,key="sample-key")).encode(),
                                               None, None, None, None, 1)
        source.write_bytes(sealed("tunnel_example123"))
        with patch.object(dot,"_client",return_value="client"):
            with self.assertRaises(ValueError):
                dot.import_connection(source,folder,expected="different")
            self.assertFalse(folder.exists())
            dot.import_connection(source,folder)
            dot.import_connection(source,folder)
            self.assertEqual((folder/"secrets"/dot.SETTINGS).read_bytes(),source.read_bytes())
            source.write_bytes(sealed("tunnel_another123"))
            with self.assertRaises(ValueError):
                dot.import_connection(source,folder)
        with patch.dict(os.environ, STOCKINSIGHT_PORTFOLIO_KEY="private",CONTROL_PLANE_BASE_URL="wrong"):
            args,env=dot._command("client",18765,"tunnel_example123","runtime-key","mcp-key","probe")
        self.assertIn("http://127.0.0.1:18765/mcp",args)
        self.assertFalse({"runtime-key","mcp-key"} & set(args))
        self.assertNotIn("STOCKINSIGHT_PORTFOLIO_KEY",env)
        self.assertNotIn("CONTROL_PLANE_BASE_URL",env)
        self.assertEqual(env["MCP_EXTRA_HEADERS"],env["MCP_DISCOVERY_EXTRA_HEADERS"])

    def test_sign_in_entry_and_repeated_launch(self):
        from ops.windows import tray

        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        # Exercise the startup layout without loading the live environment's .pth files.
        entry = folder / "ops/windows/start-tray.pyw"
        entry.parent.mkdir(parents=True)
        entry.write_bytes(Path(tray.__file__).with_name(entry.name).read_bytes())
        launch = runpy.run_path(str(entry))["main"]
        with self.assertRaisesRegex(FileNotFoundError, "Missing virtual environment"):
            launch()
        packages = folder / ".venv/Lib/site-packages"
        packages.mkdir(parents=True)
        with patch.dict(os.environ, STOCKINSIGHT_DATA_DIR=str(folder), STOCKINSIGHT_DESK_PORT="18765"), \
                patch.object(sys, "path", sys.path.copy()), patch.object(tray, "host") as host:
            def repeated_launch(*args):
                if host.call_count == 1:
                    tray.run()
            host.side_effect = repeated_launch
            launch()
            self.assertEqual(sys.path[0], str(folder))
            self.assertIn(str(packages), sys.path)
            host.assert_called_once_with(folder, 18765)

    def test_status_tip_is_independent_of_the_main_assistant(self):
        from ops.windows import notifications, tray
        with patch.object(tray.gui, "Shell_NotifyIcon") as notify:
            tray._tip(1, notifications.STATUS["main"])
            action, notice = notify.call_args.args
            self.assertEqual(action,tray.gui.NIM_MODIFY)
            self.assertIn("主助手", notice[5])
            self.assertFalse(notice[2] & tray.gui.NIF_INFO)

    def test_alternating_outages_and_retries_cannot_accumulate_fifteen_minutes(self):
        from ops.windows import notifications as n
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        watcher = n.Watchdog(folder, 18765)
        with patch.object(n, "show") as send:
            for minute in range(60):
                key = "a" if minute < 10 or minute >= 20 else "b"
                check = dict(issues=["feeds"], outages={key: str(minute // 10)}, unfetched_urgent=None)
                watcher.update(check, minute * 60)
            watcher.update(dict(issues=["feeds"], limited_only=True, unfetched_urgent=None), 3600)
            watcher.update(check, 3660)
            watcher.update(check, 5000)  # sleep is not a continuous observation
            send.assert_not_called()

    def test_native_identity_and_activation_use_the_current_loopback_port(self):
        from xml.etree import ElementTree
        from ops.windows import toast
        with patch.object(toast, "_register"), patch.object(toast, "ToastNotificationManager") as manager, \
                patch.object(toast, "XmlDocument") as document, patch.object(toast, "ToastNotification") as notice:
            notifier = manager.create_toast_notifier_with_id.return_value
            notifier.setting = toast.NotificationSetting.ENABLED
            toast.send(18765, "feeds", "a & b", "test <notice>")
            manager.create_toast_notifier_with_id.assert_called_once_with("StockInsight.Desktop")
            xml = ElementTree.fromstring(document.return_value.load_xml.call_args.args[0])
            self.assertEqual(xml.attrib, dict(activationType="protocol", launch="http://127.0.0.1:18765/status"))
            self.assertEqual([r.text for r in xml.iter("text")], ["a & b", "test <notice>"])
            self.assertEqual((notice.return_value.group, notice.return_value.tag), ("18765", "feeds"))
            notifier.show.assert_called_once_with(notice.return_value)
            notifier.setting = toast.NotificationSetting.DISABLED_FOR_USER
            with self.assertRaises(OSError):
                toast.send(18765, "feeds", "a", "b")
            self.assertEqual(notifier.show.call_count, 1)

    def test_one_notice_per_incident_and_six_hour_cooldown_survive_restart(self):
        from ops.windows import notifications as n
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        failure = dict(issues=["feeds"], outages={"private-name": "same"}, unfetched_urgent=None)
        healthy = dict(issues=[], unfetched_urgent=None)
        watcher = n.Watchdog(folder, 18765)
        with patch.object(n, "show") as send:
            for minute in range(15):
                watcher.update(failure, minute * 60)
            send.assert_not_called()
            watcher.update(failure, 900)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[:2], (18765, "feeds"))
            self.assertNotIn("private-name", str(send.call_args))
            self.assertNotIn("private-name", watcher.path.read_text())
            watcher.update(healthy, 960)
            watcher = n.Watchdog(folder, 18765)
            for minute in range(17, 375):
                watcher.update(failure, minute * 60)
            send.assert_called_once()
            watcher.update(failure, 900 + n.COOLDOWN)
            self.assertEqual(send.call_count, 2)
            watcher = n.Watchdog(folder, 18765)
            for minute in range(376, 780):
                watcher.update(failure, minute * 60)
            self.assertEqual(send.call_count, 2)

    def test_outage_does_not_suppress_urgent_or_critical_and_failed_send_retries(self):
        from ops.windows import notifications as n
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        watcher = n.Watchdog(folder, 18765)
        check = dict(issues=["scheduler","feeds"], outages={"a": None}, unfetched_urgent=12)
        with patch.object(n, "show", side_effect=[OSError(), None, None, None]) as send:
            with self.assertRaises(OSError):
                watcher.update(check, 0)
            self.assertFalse(watcher.path.exists())
            watcher.update(check, 60)
            watcher = n.Watchdog(folder, 18765)
            watcher.update(check, 120)
            watcher.update(check, 180)
            watcher.update(dict(check, unfetched_urgent=13), 240)
            self.assertEqual([c.args[1] for c in send.call_args_list], ["urgent","urgent","scheduler","urgent"])

    def test_shell_recovery_open_and_exit(self):
        from ops.windows import tray

        server = Mock(started=True, should_exit=False)
        with patch.object(tray, "create_server", return_value=server), patch.object(tray, "gui") as gui, \
                patch.object(tray.webbrowser, "open") as browser:
            def interact():
                handlers = gui.WNDCLASS.return_value.lpfnWndProc
                hwnd = gui.CreateWindow.return_value
                self.assertTrue(Path(gui.LoadImage.call_args.args[1]).is_file())
                handlers[gui.RegisterWindowMessage.return_value](hwnd, 0, 0, 0)
                self.assertEqual(gui.Shell_NotifyIcon.call_count, 2)
                handlers[tray.CALLBACK](hwnd, tray.CALLBACK, 1, tray.con.WM_LBUTTONUP)
                browser.assert_called_once_with("http://127.0.0.1:18765/monitor")
                handlers[tray.con.WM_CLOSE](hwnd, tray.con.WM_CLOSE, 0, 0)
            gui.PumpMessages.side_effect = interact
            tray.host(Path("unused"), 18765)
            self.assertTrue(server.should_exit)
            self.assertEqual(gui.Shell_NotifyIcon.call_args.args[0], gui.NIM_DELETE)

    def test_failed_start_never_advertises_running(self):
        from ops.windows import tray

        with patch.object(tray, "create_server", return_value=Mock(started=False)), patch.object(tray, "gui") as gui:
            with self.assertRaisesRegex(RuntimeError, "could not start"):
                tray.host(Path("unused"), 18765)
            gui.PumpMessages.assert_not_called()
            self.assertFalse(any(call.args[0] == gui.NIM_ADD for call in gui.Shell_NotifyIcon.call_args_list))

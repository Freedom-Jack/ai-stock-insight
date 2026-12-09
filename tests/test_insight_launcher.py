"""Exercise launcher profile isolation, verified restore and pre-upgrade recovery."""

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from stockinsight import db, launcher, universe


class LauncherWorkspaceTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows Personal desk")
    def test_shared_root_is_used_by_launcher_plugin_and_dot(self):
        from stockinsight import desktop_mcp, dot_connection

        with tempfile.TemporaryDirectory() as scratch, patch.dict(os.environ, DEV_DATA_ROOT=scratch):
            personal = Path(scratch) / "projects" / "ai-stock-insight" / "personal"
            self.assertEqual(launcher.desktop_root() / "personal", personal)
            self.assertEqual(desktop_mcp.personal_directory(), personal)
            self.assertIsNotNone(dot_connection.for_workspace(personal / "research.sqlite3", 8765))
            self.assertIsNone(dot_connection.for_workspace(Path(scratch) / "other.sqlite3", 8765))

    @unittest.skipUnless(os.name == "nt", "Windows per-user encryption")
    def test_saved_password_applies_to_cold_start_and_supersedes_an_old_restart_handoff(self):
        from stockinsight import desktop_host

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            folder = root / "personal"
            with patch.object(launcher.getpass, "getpass", return_value="example-pear"):
                with redirect_stdout(StringIO()):
                    self.assertEqual(launcher.main(["--root", str(root), "--set-password"]), 0)
            self.assertNotIn(b"example-pear", (folder / "desk-password.dpapi").read_bytes())
            args = {"folder": str(folder), "port": 8765, "fixture": False}
            desk = desktop_host.Desk(None, args, None)
            self.assertEqual(desk.password, "example-pear")
            self.assertTrue(desk.csrf)
            resumed = desktop_host.Desk(None, {**args, "password": desk.password, "csrf": desk.csrf}, None)
            self.assertEqual(resumed.csrf, desk.csrf)
            launcher.save_browser_password(folder, "example-plum")
            rotated = desktop_host.Desk(None, {**args, "password": desk.password, "csrf": desk.csrf}, None)
            self.assertEqual(rotated.password, "example-plum")
            self.assertNotEqual(rotated.csrf, desk.csrf)
            with self.assertRaises(ValueError):
                launcher.save_browser_password(folder, "")
            with patch.object(launcher.cli, "serve_desk") as serve:
                self.assertEqual(launcher.cli.main(["--data-dir", str(folder), "serve"]), 0)
                self.assertEqual(serve.call_args.args[2], "example-plum")
            self.assertEqual(launcher.browser_login(root / "demo", "other-session", "other-csrf"),
                             ("other-session", "other-csrf"))

    @unittest.skipUnless(os.name == "nt", "Windows clipboard")
    def test_tray_copies_only_the_selected_password_and_releases_the_clipboard(self):
        from stockinsight import windows_tray

        with patch.object(windows_tray, "win32clipboard") as clipboard:
            windows_tray.copy_password(73, "example-password")
            clipboard.OpenClipboard.assert_called_once_with(73)
            clipboard.SetClipboardText.assert_called_once_with("example-password", windows_tray.con.CF_UNICODETEXT)
            clipboard.CloseClipboard.assert_called_once()
            clipboard.SetClipboardText.side_effect = OSError("clipboard unavailable")
            with self.assertRaises(OSError):
                windows_tray.copy_password(73, "another-password")
            self.assertEqual(clipboard.CloseClipboard.call_count, 2)

    @unittest.skipUnless(os.name == "nt", "Windows per-user encryption")
    def test_encrypted_session_is_reused_only_by_its_listening_process(self):
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch)
            file = folder / "desk-session.dpapi"
            with launcher.background_session(folder, 8765, "test-only-passphrase"):
                self.assertNotIn(b"test-only-passphrase", file.read_bytes())
                listener = f"TCP  127.0.0.1:8765  0.0.0.0:0  LISTENING  {os.getpid()}\r\n".encode()
                with patch.object(launcher.subprocess, "check_output", return_value=listener):
                    self.assertEqual(launcher.existing_session(folder, 8765)["password"], "test-only-passphrase")
                    self.assertIsNone(launcher.existing_session(folder, 8766))
                with patch.object(launcher.subprocess, "check_output", return_value=b""):
                    self.assertIsNone(launcher.existing_session(folder, 8765))
            self.assertFalse(file.exists())

    def test_version_two_upgrade_saves_restorable_original_and_never_overwrites_another_profile(
        self,
    ):
        with (
            tempfile.TemporaryDirectory() as scratch,
            redirect_stdout(StringIO()),
            redirect_stderr(StringIO()),
        ):
            root = Path(scratch) / "profiles"
            path = root / "personal/research.sqlite3"
            with (
                patch.object(db, "migrations", return_value=db.migrations()[:2]),
                closing(db.connect(path)) as old,
            ):
                universe.import_snapshot(old, b"MSFT", complete=True)

            def start(args):
                self.assertIn("serve", args)
                with closing(db.connect(path, fixture=False)) as conn:
                    self.assertEqual(
                        conn.execute("SELECT max(version) FROM migrations").fetchone()[
                            0
                        ],
                        len(db.migrations()),
                    )
                return 0

            with patch.object(launcher.cli, "main", side_effect=start):
                self.assertEqual(launcher.main(["--root", str(root), "--no-browser"]), 0)
            (backup,) = (root / "backups").iterdir()
            with closing(sqlite3.connect(backup / "research.sqlite3")) as original:
                self.assertEqual(
                    original.execute("SELECT max(version) FROM migrations").fetchone()[
                        0
                    ],
                    2,
                )
            self.assertEqual(
                launcher.main(
                    ["--demo", "--root", str(root), "--restore", str(backup)]
                ),
                1,
            )
            self.assertFalse((root / "demo").exists())
            self.assertEqual(
                launcher.main(["--root", str(root), "--restore", str(backup)]), 1
            )
            new_root = Path(scratch) / "recovered"
            self.assertEqual(
                launcher.main(["--root", str(new_root), "--restore", str(backup)]), 0
            )
            with closing(
                db.connect(new_root / "personal/research.sqlite3")
            ) as restored:
                self.assertEqual(
                    universe.universe(restored)["instruments"][0]["ticker"], "MSFT"
                )

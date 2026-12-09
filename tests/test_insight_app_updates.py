"""Exercise source update detection, release identity and user-controlled reloads."""

import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from scripts import windows_release
from stockinsight import app_updates, db
from stockinsight.web import application
from tests.test_insight_web import served


class DesktopUpdatesTest(unittest.TestCase):
    def test_fingerprint_tracks_content_and_excludes_workspace_data(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "stockinsight/templates").mkdir(parents=True)
            (root / "stockwatch").mkdir()
            (root / "pyproject.toml").write_text('[project]\nversion="1.0.0"')
            (root / "uv.lock").touch()
            (root / "stockinsight/stock-insight.ico").touch()
            src = root / "stockinsight/templates/desk.html"
            src.write_text("first")
            status = app_updates.Updates(lambda: app_updates.installed_build(root))
            (root / "research.sqlite3").write_bytes(b"edited")
            self.assertFalse(status.status(force=True)["available"])
            stamp = src.stat()
            src.write_text("other")
            os.utime(src, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertTrue(status.status(force=True)["available"])

    def test_release_feed_requires_verified_identity_and_monotonic_versions(self):
        with (
            tempfile.TemporaryDirectory() as scratch,
            patch.object(windows_release, "sdk", return_value="signtool"),
            patch.object(windows_release.subprocess, "run") as verify,
        ):
            root = Path(scratch)
            package = root / "StockInsight-1.0.0-x64.msix"

            def write(version):
                with zipfile.ZipFile(package, "w") as archive:
                    manifest = (
                        (windows_release.OPS / "desktop-package.xml")
                        .read_text()
                        .replace("@PUBLISHER@", "CN=Test")
                        .replace("@VERSION@", version)
                    )
                    archive.writestr("AppxManifest.xml", manifest)

            write("1.0.0.0")
            feed = windows_release.feed(package, "https://example.test/updates", root)
            verify.assert_called_once_with(["signtool", "verify", "/pa", package], check=True)
            xml = ET.parse(feed).getroot()
            self.assertEqual(xml.find("{*}MainPackage").get("Version"), "1.0.0.0")
            self.assertEqual(xml.find(".//{*}OnLaunch").get("UpdateBlocksActivation"), "false")
            self.assertIsNotNone(xml.find(".//{*}AutomaticBackgroundTask"))
            write("0.9.0.0")
            with self.assertRaises(ValueError):
                windows_release.feed(package, "https://example.test/updates", root)
            verify.side_effect = OSError("Untrusted signature")
            with self.assertRaises(OSError):
                windows_release.feed(package, "https://example.test/updates", root)
            self.assertEqual(ET.parse(feed).getroot().get("Version"), "1.0.0.0")

    @unittest.skipUnless(find_spec("playwright"), "Install browser test dependencies")
    def test_offer_restart_and_keep_an_open_form_until_reload(self):
        from playwright.sync_api import expect, sync_playwright

        class Desktop:
            instance = "original"
            restart_error = ""
            version = "old"

            def __init__(self):
                self.updates = app_updates.Updates(
                    lambda: {"version": "0.2.0", "build": self.version, "channel": "Local development"}
                )

            def request_restart(self):
                self.instance = "replacement"
                self.updates = app_updates.Updates(self.updates.read_build)

        desk = Desktop()
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "research.sqlite3"
            with closing(db.connect(path)):
                pass
            with (
                served(lambda p: application(path, p, "test-code", desktop=desk)) as port,
                sync_playwright() as driver,
            ):
                origin = f"http://127.0.0.1:{port}"
                with driver.chromium.launch(channel="msedge" if os.name == "nt" else None) as browser:
                    with browser.new_context(
                        http_credentials={"username": "research", "password": "test-code"}
                    ) as context:
                        page = context.new_page()
                        page.goto(origin + "/questions")
                        field = page.locator('input[name="q"]')
                        field.fill("unfinished query")
                        desk.version = "new"
                        desk.updates.status(force=True)
                        page.evaluate("window.dispatchEvent(new Event('pageshow'))")
                        button = page.get_by_role("button", name="Restart to update")
                        expect(button).to_be_visible()
                        self.assertEqual(context.request.post(origin + "/desktop/update").status, 403)
                        self.assertIn("original", page.locator("#app-update").get_attribute("data-instance"))
                        button.click()
                        expect(page.get_by_role("button", name="Reload this page")).to_be_visible(
                            timeout=10000
                        )
                        self.assertEqual(field.input_value(), "unfinished query")
                        self.assertTrue(page.url.endswith("/questions"))
                        page.get_by_role("button", name="Reload this page").click()
                        expect(page.locator("#app-update")).to_have_attribute("data-instance", "replacement")
                        page.goto(origin + "/status")
                        desk.version = "newer"
                        page.get_by_role("button", name="Check for app updates").click()
                        expect(page.get_by_text("Update ready.", exact=True)).to_be_visible()

"""Verify language choices through both browser entry points."""

import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from stockinsight import db, question_reader, web
from tests.test_insight_web import FormFields


class InterfaceLanguageTest(unittest.TestCase):
    def test_desktop_and_private_reader_save_the_selected_language(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            desk = root / "desktop.sqlite3"
            with closing(db.connect(desk, fixture=True)):
                pass
            password = "synthetic-reader-password"
            desktop_origin = "http://127.0.0.1:8765"
            reader_origin = "https://reader.example.test"
            desktop = web.application(desk, 8765, password)
            reader = question_reader.application(root / "reader.sqlite3", reader_origin, password, "synthetic-publisher-key")
            for app, origin in ((desktop, desktop_origin), (reader, reader_origin)):
                with self.subTest(origin=origin):
                    client = TestClient(app, base_url=origin, follow_redirects=False)
                    self.addCleanup(client.close)
                    route = "/settings/language"
                    self.assertEqual(client.get(route).status_code, 401)
                    client.auth = ("research", password)
                    settings = client.get(route)
                    self.assertEqual(settings.status_code, 200)
                    self.assertIn('<html lang="en">', settings.text)
                    self.assertIn('value="en" lang="en" selected', settings.text)
                    csrf = FormFields(settings.text).values["csrf"]
                    data = {"csrf": csrf, "language": "zh-CN"}
                    self.assertEqual(client.post(route, data=data).status_code, 403)
                    headers = {"Origin": origin}
                    invalid = client.post(route, data={**data, "language": "fr"}, headers=headers)
                    self.assertEqual(invalid.status_code, 400)
                    self.assertNotIn("set-cookie", invalid.headers)
                    invalid = client.post(route, data={**data, "csrf": "invalid"}, headers=headers)
                    self.assertIn(invalid.status_code, (400, 403))
                    self.assertNotIn("set-cookie", invalid.headers)
                    saved = client.post(route, data=data, headers=headers)
                    self.assertEqual((saved.status_code, saved.headers["location"]), (303, route))
                    self.assertIn("HttpOnly", saved.headers["set-cookie"])
                    self.assertEqual("; Secure" in saved.headers["set-cookie"], origin.startswith("https://"))

                    settings = client.get(route)
                    self.assertIn('<html lang="zh-CN">', settings.text)
                    self.assertIn('value="zh-CN" lang="zh-CN" selected', settings.text)
                    self.assertIn("界面语言", settings.text)
                    self.assertIn("保存语言", settings.text)
                    for url, label in (("/today", "监测" if app is desktop else "今日"), ("/questions", "研究库")):
                        page = client.get(url)
                        self.assertEqual(page.status_code, 200)
                        self.assertIn('<html lang="zh-CN">', page.text)
                        self.assertIn(f"<h1>{label}</h1>", page.text)

                    self.assertEqual(client.post(route, data={**data, "language": "en"}, headers=headers).status_code, 303)
                    self.assertIn("<h1>Research library</h1>", client.get("/questions").text)

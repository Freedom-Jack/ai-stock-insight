"""Reading, following and publishing frozen research across independent stores."""

import base64
import json
import os
import re
import tempfile
import unittest
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import (
    backup,
    db,
    evidence,
    portfolio,
    question_findings,
    question_mcp,
    question_reader,
    question_sources,
    question_sync,
    questions,
    universe,
)
from stockinsight.__main__ import EXAMPLE
from stockinsight.web import application
from tests.test_insight_portfolio import CUTOFF, SCENARIO, TRADES, packet, price_series


class ReadingDeskTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "worker" / "research.sqlite3"
        self.db = db.connect(self.path)
        self.addCleanup(self.db.close)
        self.origin = "http://127.0.0.1:8765"

    def client(self, app, password, origin=None):
        key = base64.b64encode(("research:" + password).encode()).decode()
        result = TestClient(app, base_url=origin or self.origin, headers={"Authorization": "Basic " + key})
        self.addCleanup(result.close)
        return result

    def comparisons(self):
        frozen = packet()
        frozen["positions"]["MISS"] = 1000
        frozen["series"]["SPY"] = price_series([0.03, -0.09, -0.06])
        snapshot = portfolio.register(portfolio.store_root(self.db), frozen)
        first = portfolio.compare_for_desk(self.db, snapshot, TRADES, SCENARIO, CUTOFF)
        second = portfolio.compare_for_desk(
            self.db, snapshot, TRADES, SCENARIO | {"benchmark": "SPY"}, CUTOFF
        )
        return snapshot, first, second

    def test_saved_scenarios_units_drilldown_trial_and_retry(self):
        snapshot, first, second = self.comparisons()
        portfolio.compare_for_desk(self.db, snapshot, TRADES, SCENARIO, CUTOFF)
        app = self.client(application(self.path, 8765, "test"), "test")
        with (
            patch("urllib.request.urlopen", side_effect=AssertionError("unexpected external read")),
            patch.object(portfolio, "analyze", side_effect=AssertionError("unexpected calculation")),
        ):
            recent = questions.search(self.db, "NVDA", personal=True)
            self.assertEqual(len(recent), 1)
            url = recent[0]["url"]
            self.assertIn(url, app.get("/today").text)
            old = questions.ref("edition", "portfolio", "portfolio", first["report_ref"])
            selected = app.get(url, params={"scenario": old, "trade": 1, "units": "capital"})
            self.assertEqual(selected.status_code, 200)
            self.assertIn("3 of 4 positions", selected.text)
            self.assertIn("All changed positions are covered", selected.text)
            self.assertIn("−0.149%", selected.text)
            self.assertIn("2026-10-02", selected.text)
            self.assertIn("SPY · 2 worst", selected.text)
            selection = first["report_ref"] + "~1"
            self.assertIn(selection, selected.text)
            section = questions.read(self.db, recent[0]["question"], old, selection, personal=True)[
                "selected"
            ][selection]
            self.assertEqual(section["trade"]["name"], "swap")
            self.assertEqual(
                section["comparison"]["incremental"]["loss"], first["alternatives"][1]["incremental"]["loss"]
            )
            self.assertEqual(questions.search(self.db, "NVDA"), [])
            self.assertEqual(app.get(url, params={"trade": 70}).status_code, 400)
            self.assertEqual(self.db.execute("SELECT count(trial) FROM question_editions").fetchone()[0], 2)
            self.assertNotIn("SPY · 2 worst", app.get("/questions/" + recent[0]["question"] + "/" + old).text)
            csrf = re.search(r'name="csrf" value="([^"]+)"', selected.text)[1]
            form = {
                "csrf": csrf,
                "section": selection,
                "key": "one",
                "prompt": "Why is the trade delta complete?",
            }
            action = f"/questions/{recent[0]['question']}/{old}/ask"
            self.assertEqual(app.post(action, data=form, headers={"Origin": self.origin}).status_code, 200)
            self.assertEqual(app.post(action, data=form, headers={"Origin": self.origin}).status_code, 200)
            self.assertEqual(questions.pending(self.db, personal=True)[0]["section"], selection)
            self.assertEqual(questions.pending(self.db), [])
            self.assertEqual(
                app.post(
                    action, data=form | {"prompt": "A different question"}, headers={"Origin": self.origin}
                ).status_code,
                400,
            )
            self.assertEqual(
                app.post(
                    url + "/feedback",
                    data={"csrf": csrf, "interruption": "Today was enough", "inspected": "sample days"},
                    headers={"Origin": self.origin},
                ).status_code,
                200,
            )
            self.assertIn("sample days", app.get("/questions/trial").text)
        archive = self.root / "backup"
        backup.create(self.path, archive)
        with closing(db.connect(archive / "research.sqlite3")) as restored:
            self.assertEqual(questions.search(restored, "NVDA", personal=True), recent)
            self.assertEqual(
                portfolio.read_report(portfolio.store_root(restored), second["report_ref"]), second
            )
            self.assertEqual(
                portfolio.load_snapshot(portfolio.store_root(restored), snapshot)["positions"]["MISS"], 1000
            )

    def test_benchmark_gap_keeps_requested_trade_and_other_samples(self):
        snapshot, _, _ = self.comparisons()
        report = portfolio.compare_for_desk(
            self.db, snapshot, TRADES, SCENARIO | {"benchmark": "MISSING"}, CUTOFF
        )
        item = questions.search(self.db, personal=True)[0]
        self.assertEqual(item["attention"], "gap")
        selection = report["report_ref"] + "~1"
        section = questions.read(self.db, item["question"], item["edition"], selection, personal=True)[
            "selected"
        ][selection]
        self.assertIsNone(section["comparison"])
        self.assertEqual(section["trade"]["name"], "swap")
        page = self.client(application(self.path, 8765, "test"), "test").get(
            item["url"], params={"section": selection}
        )
        self.assertEqual(page.status_code, 200)
        self.assertIn("could not establish a comparable set of worst days", page.text)
        self.assertIn("SPY · 2 worst", page.text)
        self.assertIn(selection, page.text)

    def test_corrupt_legacy_receipt_is_a_visible_private_gap(self):
        self.comparisons()
        bad = portfolio.store_root(self.db) / "reports" / ("a" * 64 + ".json")
        bad.write_text("{}", encoding="utf-8")
        client = self.client(application(self.path, 8765, "test"), "test")
        self.assertIn("could not be verified", client.get("/research/inbox").text)
        self.assertEqual(len(questions.search(self.db, personal=True)), 2)
        self.assertEqual(questions.search(self.db), [])
        question_sources.index_existing(self.db, force=True)
        self.assertEqual(len(questions.history(self.db, personal=True)), 3)

    def test_backfilled_earlier_cutoff_cannot_reveal_or_displace_a_later_finding(self):
        def publish(date, text):
            return question_sources.narrative(
                self.db,
                source=date,
                topic="dated",
                title="What changed in supply?",
                subjects=["A"],
                as_of=date,
                finished=date,
                summary=text,
                citations=[],
                reason="Dated observation",
            )

        with db.write(self.db):
            last = publish("2024-08-02T00:00:00Z", "Capacity rose to 100.")
            first = publish("2024-08-01T00:00:00Z", "Capacity is unknown.")
            topic = questions.search(self.db)[0]["question"]
            early = questions.edition(self.db, topic, first)
            questions.review(self.db, early)
        self.assertEqual(questions.search(self.db, attention_only=True)[0]["edition"], last)
        self.assertEqual([r["edition"] for r in questions.read(self.db, topic, first)["history"]], [first])
        with db.write(self.db):
            questions.review(self.db, questions.edition(self.db, topic, last))
            questions.review(self.db, early)
        self.assertEqual(questions.search(self.db, attention_only=True), [])
        self.assertEqual(questions.edition(self.db, topic)["edition"], last)

    def test_private_reader_disconnected_retrieval_and_two_way_activity(self):
        self.comparisons()
        origin = "https://reader.example.test"
        password, publisher, ordinary, personal = (
            "private-test-key-" + s for s in ("browser", "publisher", "research", "portfolio")
        )
        remote = self.client(
            question_reader.application(
                self.root / "reader.sqlite", origin, password, publisher, ordinary, personal
            ),
            password,
            origin,
        )

        def send(url, key, payload):
            reply = remote.post("/reader/exchange", headers={"Authorization": "Bearer " + key}, json=payload)
            self.assertEqual(reply.status_code, 200, reply.text)
            return reply.json()

        def flush():
            for _ in range(12):
                if not question_sync.sync(self.db, origin, publisher, personal=True, send=send):
                    return
            self.fail("Synchronization did not converge")

        flush()
        item = questions.search(self.db, personal=True)[0]
        doc = remote.get(item["url"])
        self.assertEqual(doc.status_code, 200)
        self.assertEqual(doc.headers["Cache-Control"], "no-store")
        csrf = re.search(r'name="csrf" value="([^"]+)"', doc.text)[1]
        self.assertEqual(remote.post(item["url"] + "/ask", data={"csrf": csrf}).status_code, 403)
        self.assertEqual(
            remote.post(
                item["url"] + "/ask",
                headers={"Origin": origin},
                data={"csrf": csrf, "prompt": "Explain this scenario.", "key": "remote"},
            ).status_code,
            200,
        )
        req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "search_questions", "arguments": {"query": "NVDA"}},
        }

        def call(token, msg):
            return json.loads(
                remote.post("/mcp", headers={"Authorization": "Bearer " + token}, json=msg).json()["result"][
                    "content"
                ][0]["text"]
            )

        self.assertEqual(call(ordinary, req), [])
        self.assertEqual(call(personal, req)[0]["edition"], item["edition"])
        self.assertEqual(
            remote.post(
                "/reader/exchange", headers={"Authorization": "Bearer " + personal}, json={}
            ).status_code,
            401,
        )
        self.assertEqual(questions.pending(self.db, personal=True), [])
        flush()
        inquiry = questions.pending(self.db, personal=True)[0]
        question_mcp.call(
            self.db,
            "answer_question_request",
            {
                "request_id": inquiry["id"],
                "answer": "The comparison uses covered trade legs.",
                "evidence_edition": item["edition"],
            },
            True,
        )
        flush()
        self.assertIn("covered trade legs", remote.get(item["url"]).text)
        self.assertEqual(self.db.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 1)

    def test_checked_missing_and_mentioned_are_distinct_and_cited(self):
        path = self.root / "fixture" / "research.sqlite3"
        with closing(db.connect(path, fixture=True)) as fixture:
            universe.import_snapshot(fixture, EXAMPLE.read_bytes(), complete=True)
            listing = next(i for i in universe.universe(fixture)["instruments"] if i["ticker"] == "NVDA")
            a, b = evidence.seed_fixture(fixture, listing["id"])[:2]
            finding = {
                "question_key": "demand",
                "run_key": "scan-a",
                "title": "Demand mentions",
                "as_of": db.now(),
                "attention": "lead",
                "reason": "A watched issuer discussed demand.",
                "summary": "Company commentary by quarter",
                "subjects": ["NVDA"],
                "trend": {
                    "companies": ["NVDA", "MSFT"],
                    "periods": ["2024-Q1", "2024-Q2"],
                    "observations": [
                        {"company": "NVDA", "period": "2024-Q1", "state": "checked", "passage_id": a["id"]},
                        {"company": "NVDA", "period": "2024-Q2", "state": "mentioned", "passage_id": b["id"]},
                    ],
                },
            }
            item = question_findings.publish_finding(fixture, finding)
            grid = questions.read(fixture, item["question"], item["edition"], "trend", personal=True)[
                "selected"
            ]["trend"]
            self.assertEqual(grid["counts"], [{"mentioned": 0, "checked": 1}, {"mentioned": 1, "checked": 1}])
            self.assertEqual(grid["companies"][1]["cells"][0], {"state": "missing"})
            unchanged = question_findings.publish_finding(fixture, finding | {"run_key": "scan-b"})
            self.assertEqual(unchanged["attention"], "quiet")
            self.assertEqual(
                question_findings.publish_finding(fixture, finding | {"run_key": "scan-b"}), unchanged
            )
            client = self.client(application(path, 8765, "test"), "test")
            self.assertIn("Missing source", client.get(item["url"]).text)
            self.assertIn(b["text"][:20], client.get(item["url"], params={"section": b["id"]}).text)
            bad = finding["trend"]["observations"][0] | {"company": "MSFT"}
            with self.assertRaises(ValueError):
                question_findings.publish_finding(
                    fixture, finding | {"trend": finding["trend"] | {"observations": [bad]}}
                )

    def test_reading_history_sources_and_verified_watch(self):
        def record(key, stamp, text):
            with db.write(self.db):
                return question_sources.narrative(
                    self.db,
                    source=key,
                    topic="same",
                    title="Is supply tightening?",
                    subjects=["A"],
                    as_of=stamp,
                    finished=stamp,
                    summary=text,
                    reason="New disclosure",
                    citations=[
                        {
                            "id": key,
                            "title": "Quarterly filing",
                            "text": text,
                            "source_url": "https://issuer.example/report",
                            "origin": "issuer",
                            "locator": "Supply commitments",
                        }
                    ],
                )

        first = record("p1", "2024-08-01T00:00:00Z", "Capacity is reserved.")
        qid = questions.search(self.db)[0]["question"]
        with db.write(self.db):
            row = questions.edition(self.db, qid, first)
            watch = questions.request(
                self.db, row, "p1", "Notify when the issuer quantifies capacity.", "watch", "watch"
            )
            with self.assertRaises(ValueError):
                questions.resolve(self.db, watch["id"], "Capacity was quantified.", first)
        second = record("p2", "2024-08-02T00:00:00Z", "Capacity of 100 units is reserved.")
        client = self.client(application(self.path, 8765, "test"), "test")
        url = "/questions/" + qid
        self.assertNotIn("100 units", client.get(url + "/" + first).text)
        self.assertIn("<ins>of 100 units</ins>", client.get(url + "/" + second).text)
        with db.write(self.db):
            questions.resolve(self.db, watch["id"], "The issuer disclosed 100 units.", second)
        self.assertIn("The issuer disclosed 100 units.", client.get(url).text)

    @unittest.skipUnless(find_spec("playwright"), "Install the browser-test dependency group")
    def test_phone_can_compare_and_queue_the_selected_trade(self):
        self.compare_and_queue_trade(390)

    @unittest.skipUnless(find_spec("playwright"), "Install the browser-test dependency group")
    def test_desktop_can_compare_and_queue_the_selected_trade(self):
        self.compare_and_queue_trade(1440)

    def compare_and_queue_trade(self, width):
        from playwright.sync_api import sync_playwright

        from tests.test_insight_web import served

        self.comparisons()
        with (
            served(lambda port: application(self.path, port, "browser-test")) as port,
            sync_playwright() as driver,
        ):
            origin = f"http://127.0.0.1:{port}"
            with driver.chromium.launch(channel="msedge" if os.name == "nt" else None) as browser:
                with browser.new_context(
                    http_credentials={"username": "research", "password": "browser-test"},
                    viewport={"width": width, "height": 844},
                ) as context:
                    page = context.new_page()
                    networks = set()
                    page.on("request", lambda request: networks.add(request.url.split("/")[2]))
                    page.goto(origin + "/research/inbox")
                    page.locator(".miniature").get_by_role("link", name=re.compile("SPY")).click()
                    self.assertIn("SPY", page.locator("#sample h3").inner_text())
                    page.go_back()
                    page.get_by_role("link", name=re.compile("How do the proposed trades")).click()
                    page.get_by_label("Proposed trade").select_option("1")
                    page.get_by_role("button", name="Compare trade").click()
                    page.get_by_role("link", name="% of model").click()
                    page.get_by_role("link", name=re.compile("NVDA · 2 worst")).click()
                    self.assertEqual(page.locator(".scenario-layout").evaluate(
                        "(el) => getComputedStyle(el).gridTemplateColumns.split(' ').length"),
                        1 if width < 760 else 2)
                    page.get_by_text("Inspect sample days", exact=True).click()
                    self.assertTrue(page.get_by_role("rowheader", name="2026-10-02").is_visible())
                    page.get_by_text("Inspect trade contributors", exact=True).click()
                    self.assertTrue(page.get_by_role("columnheader", name="Loss contribution").is_visible())
                    page.get_by_label("Question for your assistant").fill(
                        "Explain the NVDA sample for this swap."
                    )
                    page.get_by_role("button", name="Queue follow-up").click()
                    self.assertTrue(
                        page.get_by_text("Waiting for the research worker", exact=True).is_visible()
                    )
                    self.assertTrue(questions.pending(self.db, personal=True)[0]["section"].endswith("~1"))
                    self.assertIn("units=capital", page.url)
                    self.assertEqual(page.get_by_role("link", name=re.compile("NVDA · 2 worst")).get_attribute("aria-current"), "true")
                    self.assertTrue(
                        page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                    )
                    self.assertEqual(networks, {f"127.0.0.1:{port}"})

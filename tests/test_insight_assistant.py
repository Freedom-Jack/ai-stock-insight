"""Replay clocks, scoped cloud writes, point-in-time evidence and MCP Events."""

import base64
import json
import os
import secrets
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import assistant, assistant_events, assistant_mcp, db, filing_passages, goals, monitor_feeds, monitor_research, monitor_stream, proactive, replay, universe


class AssistantStage(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "replay"
        self.key = secrets.token_hex(20)

    def start(self, scenario):
        conn = replay.workspace(self.folder, scenario)
        self.addCleanup(conn.close)
        return conn

    def start_job(self, conn, job):
        info = assistant.claim(conn, job, self.key)
        ref = info["event_passage"]
        assistant.read(conn, job, self.key, ref)
        return ref

    def submit(self, conn, job, refs, calcs=()):
        return assistant.accept(
            conn,
            job,
            self.key,
            refs,
            list(calcs),
            "Shipments could change over the next quarter.",
            "Existing contracts could dampen the effect.",
            "Check the next dated primary disclosure.",
        )

    def test_material_monitoring_editions_are_dispatched_and_cited_once(self):
        stamp = db.instant("2026-11-06T20:00:00Z")
        conn = self.enterContext(closing(db.connect(":memory:", fixture=True)))
        assistant.configure(conn)
        universe.import_snapshot(conn, b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD", complete=True)
        goals.save(conn, {"key": "monitor", "objective": "Monitor material market moves and U.S. employment."}, at=stamp)
        employment = {
            "external_id": "2026-10", "period": "2026-10", "kind": "employment_report",
            "title": "Employment Situation", "summary": "Observed employment data.",
            "url": "https://www.bls.gov/news.release/empsit.htm", "status": "published",
        }
        market = {
            "external_id": "NVDA/2026-11-06/down", "kind": "market_anomaly", "symbol": "NVDA",
            "title": "NVDA -6% versus previous close", "summary": "Observed regular session price.",
            "url": "https://www.nasdaq.com/market-activity/stocks/nvda", "status": "observed",
            "published_at": db.instant("2026-11-06T19:35:00Z"),
        }
        for key, item in (("bls_employment", employment), ("nasdaq_nvda_chart", market)):
            monitor_stream.tick(conn, at=stamp, sources={key: monitor_feeds.SOURCES[key]},
                                fetch=lambda *args, **kwargs: {"status": 200, "items": [item]})
        for _ in range(4):
            proactive.tick(conn, at=stamp)
        jobs = conn.execute("SELECT id,question FROM assistant_jobs WHERE state='pending'").fetchall()
        self.assertEqual(len(jobs), 2)
        seen = set()
        for job in jobs:
            info = assistant.claim(conn, job["id"], self.key)
            passage = assistant.read(conn, job["id"], self.key, info["event_passage"])
            seen.add(passage["text"])
            self.assertIn(info["event"], job["question"])
            self.submit(conn, job["id"], [info["event_passage"]])
        self.assertEqual(seen, {employment["summary"], market["summary"]})
        self.assertFalse(proactive.tick(conn, at=stamp))
        self.assertEqual(conn.execute("SELECT count(*) FROM assistant_jobs").fetchone()[0], 2)

    def test_company_news_and_sec_late_filing_reach_the_event_subscriber(self):
        stamp = db.instant("2026-12-05T18:00:00Z")
        conn = self.enterContext(closing(db.connect(":memory:", fixture=True)))
        assistant.configure(conn)
        universe.import_snapshot(conn, b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD", complete=True)
        goals.save(conn, {"key": "disclosures", "objective": "Monitor material earnings disclosures in my watchlist."}, at=stamp)
        media = monitor_feeds.SOURCES["cnbc"]
        monitor_stream.tick(conn, at="2026-12-05T16:00:00Z", sources={media.id: media},
                            fetch=lambda *args, **kwargs: {"status": 200, "items": []})
        headline = {"kind": "news", "external_id": "delay", "title": "Nvidia delays 10-Q report",
                    "published_at": db.instant("2026-12-05T00:09:30Z"),
                    "url": "https://www.cnbc.com/2026/12/04/nvidia-says-quarterly-earnings-filing-will-be-delayed.html"}
        noise = {**headline, "external_id": "survey", "title": "Nvidia takes part in a new industry survey",
                 "url": "https://www.cnbc.com/example/survey"}
        duplicate = {**headline, "external_id": "delay-followup", "title": "Nvidia's 10-Q delay adds to investor anxiety",
                     "url": "https://www.cnbc.com/example/another-filing-delay-story"}
        monitor_stream.tick(conn, at=stamp, sources={media.id: media},
                            fetch=lambda *args, **kwargs: {"status": 200, "items": [duplicate, headline, noise]})
        proactive.tick(conn, at=stamp)
        self.assertEqual(conn.execute("SELECT count(*) FROM assistant_jobs").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT count(*) FROM goal_relevance WHERE reason LIKE 'This filing delay%'")
                         .fetchone()[0], 1)

        sec = monitor_feeds.source_for_issuer("0001045810", None)
        recent = {"form": ["NT 10-Q", "NT 10-Q"], "filingDate": ["2026-12-04", "2026-10-01"],
                  "accessionNumber": ["0001045810-26-000095", "0001045810-26-000012"],
                  "primaryDocument": ["q3fy27nt10-q.htm", "prior.htm"],
                  "acceptanceDateTime": ["2026-12-04T21:45:13Z", "2026-10-01T21:00:00Z"]}
        items, _ = monitor_feeds.parse(sec, json.dumps({"cik": sec.cik, "filings": {"recent": recent}}).encode(), stamp)
        self.assertEqual(len(items), 2)
        monitor_stream.tick(conn, at=stamp, sources={sec.id: sec},
                            fetch=lambda *args, **kwargs: {"status": 200, "items": items})

        self.enterContext(patch.object(assistant_events, "_protect", side_effect=lambda data, **kwargs: data))
        callbacks = []

        def receiver(url, keys, sub, ident, body):
            if body.get("type") == "verification":
                return json.dumps({"challenge": body["challenge"]}).encode()
            self.assertEqual(body["name"], "research.requested")
            self.assertEqual(ident, body["data"]["job_id"])
            callbacks.append(ident)
            return b""

        params = {"name": assistant_events.EVENT, "arguments": {}, "delivery": {
            "url": "https://chatgpt.com/test-callback", "mode": "webhook",
            "secret": "whsec_" + base64.b64encode(b"isolated-test-signing-key-material").decode(),
        }}
        passages = []
        with patch.object(assistant_events, "_post", side_effect=receiver):
            assistant_events.subscription(conn, params)
            for _ in range(3):
                proactive.tick(conn, at=stamp)
                job = assistant_events.tick(conn)
                if job:
                    ref = self.start_job(conn, job)
                    passages.append(assistant.read(conn, job, self.key, ref)["text"])
                    self.submit(conn, job, [ref])
            self.assertIsNone(assistant_events.tick(conn))
        self.assertEqual(len(set(callbacks)), 2)
        self.assertEqual(assistant_mcp.status(conn)["platform_events"], {"accepted": 2})
        self.assertTrue(all("report verified material changes in the user's main chat" in (row[0] or "")
                            for row in conn.execute("SELECT question FROM assistant_jobs")))
        self.assertTrue(any(text.startswith("Media report requiring original-source verification:") for text in passages))
        self.assertTrue(any("SEC late-filing notice: NT 10-Q" in text for text in passages))

    def test_other_events_primary_body_reaches_dot_once_ahead_of_deal_recap(self):
        stamp = db.instant("2026-12-07T19:00:00Z")
        conn = self.enterContext(closing(db.connect(":memory:", fixture=True)))
        assistant.configure(conn)
        universe.import_snapshot(conn, b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD", complete=True)
        goals.save(conn, {"key": "deal", "objective": "Monitor material company news and disclosures."}, at=stamp)
        accession = "0001045810-26-000001"
        cik = "0001045810"
        sec = monitor_feeds.source_for_issuer(cik, None)
        sec_url = "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000001/example.htm"
        filing = {"kind": "disclosure", "form": "8-K", "filing_items": "8.01", "external_id": accession,
                  "title": "8-K", "url": sec_url, "cik": cik, "published_at": stamp}
        media = {"kind": "news", "external_id": "deal", "url": "https://www.cnbc.com/deal",
                 "title": "Tesla and Nvidia scrap merger talks, Microsoft pressured again: Live updates",
                 "published_at": stamp}
        original = ("The special committee evaluated a combination between Nvidia and Tesla. "
                    "The board has discontinued the proposed combination after the parties failed to agree on price.")
        html = (f'<ix:nonNumeric name="dei:EntityCentralIndexKey">{cik}</ix:nonNumeric>'
                f'<div>Item 8.01 Other Events.</div><p>{original}</p>').encode()
        with db.write(conn):
            for src, item in [(sec.id, filing), ("cnbc", media)]:
                monitor_stream.record(conn, src, item, received_at=stamp, reason="Watched company.")
        with (patch.object(filing_passages.providers, "sec_contact", return_value="user@example.com"),
              patch.object(filing_passages.providers, "_fetch", return_value=html) as fetch,
              patch.object(filing_passages, "now", return_value=stamp)):
            for _ in range(2):
                monitor_research.publish(conn, goals.active(conn), stamp, read_filing=filing_passages.other_events)
                proactive.tick(conn, at=stamp)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.args[:2], ("www.sec.gov", sec_url.split(".gov")[1]))
            with self.assertRaises(ValueError):
                filing_passages.other_events({**filing, "url": sec_url.replace("000001/", "000009/")})
            self.assertEqual(fetch.call_count, 1)
        jobs = conn.execute("SELECT id FROM assistant_jobs").fetchall()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(conn.execute("SELECT count(*) FROM goal_relevance WHERE reason LIKE 'The issuer already%'").fetchone()[0], 1)
        job = jobs[0]["id"]
        ref = self.start_job(conn, job)
        passage = assistant.read(conn, job, self.key, ref)
        self.assertIn(original, passage["text"])
        self.assertEqual(passage["source_url"], sec_url)
        args = dict(job_id=job, worker_key=self.key, passage_ids=[ref], calculation_ids=[],
                    hypothesis="Both parties return to their standalone strategies.", alternative="Talks could later resume.",
                    next_check="Check the next filing from either party.")
        for _ in range(2):
            accepted = assistant_mcp.rpc(conn, "tools/call", {"name": "accept_research", "arguments": args})
            self.assertEqual(json.loads(accepted["content"][0]["text"])["main_chat_action"]["case_id"], job)

    def test_media_parties_and_policy_are_scoped_to_the_material_clause(self):
        listings = [{"id": sym, "ticker": sym, "company_name": name, "cik": cik, "resolution_status": status}
                    for sym, name, cik, status in [
                        ("SPCX", "Space Exploration Technologies Corp", "0001181412", "resolved"),
                        ("NVDA", "NVIDIA Corporation", "0001045810", "resolved"),
                        ("TSLA", "Tesla", None, "provisional"),
                        ("MSFT", "Microsoft Corporation", "0000789019", "resolved")]]
        item = {"kind": "news", "title": "Stocks fall as Tesla and SpaceX scrap merger talks, Nvidia pressured again: Live updates"}
        self.assertEqual(monitor_research._kind("cnbc", item), monitor_research.NEWS)
        self.assertEqual(monitor_research._targets(listings, item, monitor_research.NEWS), ["SPCX"])
        self.assertIsNone(monitor_research._kind("cnbc", {**item, "title": "What a theoretical SpaceX merger could mean"}))
        item.update(title="Hearing puts export controls in the spotlight", summary="Congress is investigating Nvidia export controls.")
        self.assertEqual(monitor_research._targets(listings, item, monitor_research.NEWS), ["NVDA"])
        for title, ticker in [
            ("Amazon, Microsoft ordered to comply with EU’s Big Tech gatekeeper rules", "MSFT"),
            ("Chinese CEO charged with conspiracy to divert Nvidia tech to China", "NVDA"),
        ]:
            news = {"kind": "news", "title": title}
            self.assertEqual(monitor_research._kind("cnbc", news), monitor_research.NEWS)
            self.assertEqual(monitor_research._targets(listings, news, monitor_research.NEWS), [ticker])
        item = {"kind": "macro", "title": "U.S. International Trade in Goods and Services, October 2026"}
        self.assertEqual(monitor_research._kind("bea_release", item), monitor_research.ECONOMIC)

    def test_watchlist_reports_the_active_list_names_and_positions(self):
        conn = self.start("company")
        original = goals.listings(conn, "watchlist")[0]
        source_id = original["source_ids"][0]
        universe.rename_source(conn, source_id, "Long term")
        qualified = ",".join(original[field] for field in universe.LISTING)
        header = ",".join(universe.LISTING)
        result = universe.import_snapshot(
            conn, f"{header}\nQQQ,,,\n{qualified}".encode(), complete=True, source_id="research"
        )
        self.assertEqual(result["state"], "complete")
        reply = assistant_mcp.rpc(conn, "tools/call", {"name": "watchlist", "arguments": {}})
        self.assertFalse(reply["isError"])
        listings = {item["id"]: item for item in json.loads(reply["content"][0]["text"])}
        self.assertCountEqual(
            listings[original["id"]]["watchlists"],
            [{"name": "Long term", "position": 1}, {"name": "research", "position": 2}],
        )

    def test_financial_followup_frozen_scope_receipts_and_restart(self):
        conn = self.start("company")
        first = replay.advance(conn, "company")["jobs"][0]
        job = first["id"]
        ref = self.start_job(conn, job)
        with self.assertRaises(ValueError):
            assistant.claim(conn, job, "other-research-worker")
        rows = assistant.sources(conn, job, self.key)
        other = next(p["id"] for p in rows if p["id"] != ref)
        with self.assertRaises(ValueError):
            self.submit(conn, job, [ref, other])
        c = assistant.compare(conn, job, self.key, ref, other)
        self.assertEqual(c["percent_change"], "15.3433")
        with self.assertRaises(ValueError):
            assistant_mcp.capture(conn, job, self.key, "issuer")
        replay.ingest(
            conn, goals.listings(conn, "watchlist")[0], "filing", db.instant(replay.STEPS["company"][1][0])
        )
        later = conn.execute("SELECT id FROM evidence_passages ORDER BY rowid DESC LIMIT 1").fetchone()[0]
        with self.assertRaises(ValueError):
            assistant.read(conn, job, self.key, later)
        self.assertNotIn(later, {p["id"] for p in assistant.sources(conn, job, self.key)})
        b = self.submit(conn, job, [ref, other], [c["receipt"]])
        self.assertIn("15.3433%", b["summary"])
        self.assertEqual(b, self.submit(conn, job, [ref, other], [c["receipt"]]))
        self.assertEqual(replay.advance(conn, "company")["step"], "filing")
        question = "What does the later filing add?"
        follow = assistant.follow_up(conn, job, question, "same-key")
        with closing(db.connect(self.folder / "research.sqlite3", fixture=True)) as restored:
            self.assertEqual(assistant.follow_up(restored, job, question, "same-key"), follow)
            with self.assertRaises(ValueError):
                assistant.follow_up(restored, job, "A changed question?", "same-key")
            new = follow["job_id"]
            self.start_job(restored, new)
            assistant.read(restored, new, self.key, later)
            self.assertEqual(self.submit(restored, new, [ref, later])["parent"], job)
            case = assistant.case(restored, job)
            self.assertEqual(len(case["jobs"]), 2)
            self.assertEqual(
                restored.execute(
                    "SELECT count(*) FROM delivery_notices WHERE notice_key LIKE 'assistant:%'"
                ).fetchone()[0],
                2,
            )

    def test_irrelevance_duplicate_and_changed_news(self):
        conn = self.start("noise")
        self.assertFalse(replay.advance(conn, "noise")["jobs"])
        job = replay.advance(conn, "noise")["jobs"][0]["id"]
        original = self.start_job(conn, job)
        self.submit(conn, job, [original])
        self.assertEqual(len(replay.advance(conn, "noise")["jobs"]), 1)
        self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 1)
        new = replay.advance(conn, "noise")["jobs"][-1]
        self.assertEqual(new["case_id"], job)
        updated = self.start_job(conn, new["id"])
        assistant.read(conn, new["id"], self.key, original)
        result = self.submit(conn, new["id"], [updated, original])
        self.assertIn("one product only", result["summary"])
        self.assertEqual(result["parent"], job)

    def test_reader_followup_claim_and_retired_case_scope(self):
        from stockinsight import question_worker, questions
        conn=self.start("company")
        job=replay.advance(conn,"company")["jobs"][0]["id"]
        source=self.start_job(conn,job)
        self.submit(conn,job,[source])
        saved=questions.search(conn)[0]
        scope=questions.edition(conn,saved["question"],saved["edition"])
        with db.write(conn):
            request=questions.request(conn,scope,source,"What changes in the next disclosure?","asked")
        self.assertTrue(question_worker.tick(conn))
        self.assertFalse(question_worker.tick(conn))
        follow=conn.execute("SELECT job_id FROM question_case_requests WHERE request_id=?",(request["id"],)).fetchone()[0]
        info=assistant.claim(conn,follow,self.key)
        self.assertEqual(info["reading_context"],{"question":saved["question"],"edition":saved["edition"],"section":source})
        assistant.read(conn,follow,self.key,source)
        self.submit(conn,follow,[source])
        self.assertEqual(questions.pending(conn),[])
        self.assertIsNotNone(conn.execute("SELECT answer_edition FROM question_requests WHERE state='answered'").fetchone())
        self.assertEqual(conn.execute("SELECT count(*) FROM question_passages").fetchone()[0],1)
        with db.write(conn):
            conn.execute("UPDATE goal_plans SET ended_at=? WHERE ended_at IS NULL",(db.now(),))
        self.assertEqual(questions.search(conn),[])
        with self.assertRaises(ValueError):
            questions.read(conn,saved["question"],saved["edition"],source)
        self.assertTrue(questions.search(conn,personal=True))

    def test_calendar_alone_cannot_establish_an_outcome(self):
        conn = self.start("policy")
        job = replay.advance(conn, "policy")["jobs"][0]["id"]
        observed = self.start_job(conn, job)
        prep = self.submit(conn, job, [observed])
        self.assertIn("tentative", prep["summary"])
        self.assertEqual(len(replay.advance(conn, "policy")["jobs"]), 1)
        self.assertNotIn("reduced", json.dumps(assistant.case(conn, job)))
        later = replay.advance(conn, "policy")["jobs"][-1]["id"]
        outcome = self.start_job(conn, later)
        self.assertIn("reduced", self.submit(conn, later, [outcome])["summary"])
        self.assertEqual([r[0] for r in conn.execute("SELECT DISTINCT case_id FROM assistant_jobs")], [job])

    def test_real_http_keeps_browser_and_research_credentials_separate(self):
        import http.client
        from stockinsight.web import application
        from tests.test_insight_web import served

        self.start("company")
        path = self.folder / "research.sqlite3"
        key = secrets.token_hex(24)
        with (
            patch.object(assistant_mcp, "token", return_value=key),
            served(lambda port: application(path, port, "desk-password")) as port,
        ):

            def post(headers, route="/mcp", method="tools/list", params=None):
                payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
                with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    conn.request("POST", route, payload, {"Content-Type": "application/json", **headers})
                    reply = conn.getresponse()
                    return reply.status, reply.read()

            self.assertEqual(post({})[0], 403)
            self.assertEqual(post({"Authorization": "Basic ZGVtbw=="})[0], 403)
            self.assertEqual(
                post({"Origin": "http://127.0.0.1:" + str(port), "X-StockInsight-Key": key})[0], 403
            )
            status, body = post({"X-StockInsight-Key": key})
            self.assertEqual(status, 200)
            tools = {r["name"] for r in json.loads(body)["result"]["tools"]}
            self.assertEqual(tools, set(assistant_mcp.TOOLS) | {
                "search_questions","read_question","ask_about_question","list_question_requests","answer_question_request"})
            self.assertEqual(post({"X-StockInsight-Key": key}, "/actions/stop")[0], 403)
            for version in ("2025-11-25", "2025-06-18", "2025-03-26"):
                with self.subTest(version=version):
                    status, body = post({"X-StockInsight-Key": key}, method="initialize",
                                        params={"protocolVersion": version})
                    self.assertEqual(status, 200)
                    result = json.loads(body)["result"]
                    self.assertEqual(result["protocolVersion"], version)
                    info = result["serverInfo"]
                    self.assertEqual(info["name"], "Stock Insight")
                    if version == "2025-11-25":
                        self.assertIn("research jobs", info["description"])
                    else:
                        self.assertNotIn("description", info)

    def test_stale_claim_and_retired_goal_cannot_commit_or_deliver(self):
        conn = self.start("noise")
        replay.advance(conn, "noise")
        first = replay.advance(conn, "noise")["jobs"][0]["id"]
        original = self.start_job(conn, first)
        replay.ingest(
            conn,
            goals.listings(conn, "watchlist")[0],
            "clarification",
            db.instant(replay.STEPS["noise"][-1][0]),
        )
        with self.assertRaises(ValueError):
            self.submit(conn, first, [original])
        plan = goals.active(conn)[0]
        goals.action(conn, "goal-stop", {"plan": plan["id"]})
        self.assertEqual(
            conn.execute("SELECT state FROM assistant_jobs WHERE id=?", (first,)).fetchone()[0], "cancelled"
        )
        self.assertFalse(conn.execute("SELECT 1 FROM delivery_notices").fetchone())

    def test_interrupted_worker_is_fenced_and_reissued_within_bound(self):
        conn = self.start("company")
        job = replay.advance(conn, "company")["jobs"][0]["id"]
        for attempt in range(1, 4):
            ref = self.start_job(conn, job)
            conn.execute("UPDATE assistant_jobs SET lease_until='2000-01-01T00:00:00Z' WHERE id=?", (job,))
            self.assertEqual(assistant.recover(conn), job)
            with self.assertRaises(ValueError):
                self.submit(conn, job, [ref])
            self.assertEqual(
                conn.execute("SELECT state FROM assistant_jobs WHERE id=?", (job,)).fetchone()[0],
                "pending" if attempt < 3 else "failed",
            )
        self.assertEqual(
            conn.execute("SELECT count(*) FROM assistant_interruptions WHERE job_id=?", (job,)).fetchone()[0],
            3,
        )
        self.assertFalse(conn.execute("SELECT 1 FROM delivery_notices").fetchone())

    def test_workspace_guard_precedes_migration(self):
        self.folder.mkdir()
        path = self.folder / "research.sqlite3"
        with closing(sqlite3.connect(path)) as other:
            other.execute("CREATE TABLE private_data(value)")
        original = path.read_bytes()
        with self.assertRaises(ValueError):
            replay.workspace(self.folder, "policy")
        self.assertEqual(original, path.read_bytes())

    @unittest.skipUnless(os.name == "nt", "Windows subscription secret protection")
    def test_verified_subscription_rotation_delivery_restart_and_unsubscribe(self):
        conn = self.start("policy")
        job = replay.advance(conn, "policy")["jobs"][0]["id"]
        key = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
        params = {
            "name": assistant_events.EVENT,
            "arguments": {},
            "delivery": {"mode": "webhook", "url": "https://chatgpt.com/test-callback", "secret": key},
        }

        def receiver(url, keys, sub, ident, body):
            if body.get("type") == "verification":
                return json.dumps({"challenge": body["challenge"]}).encode()
            self.assertEqual(body["eventId"], job)
            self.assertEqual(set(body["data"]), {"case_id", "job_id", "label"})
            return b""

        with patch.object(assistant_events, "_post", side_effect=receiver) as send:
            first = assistant_events.subscription(conn, params)
            self.assertEqual(assistant_events.subscription(conn, params)["id"], first["id"])
            self.assertEqual(send.call_count, 1)
            with closing(db.connect(self.folder / "research.sqlite3")) as restored:
                self.assertEqual(assistant_mcp.status(restored)["subscriptions"], 1)
                self.assertEqual(assistant_events.tick(restored), job)
                self.assertIsNone(assistant_events.tick(restored))
                self.assertEqual(assistant_mcp.status(restored)["platform_events"], {"accepted": 1})
                self.assertEqual(
                    restored.execute("SELECT state FROM assistant_jobs").fetchone()[0], "pending"
                )
                self.assertFalse(restored.execute("SELECT 1 FROM delivery_notices").fetchone())
                params["delivery"]["secret"] = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
                assistant_events.subscription(restored, params)
                dest = restored.execute("SELECT destination FROM assistant_subscriptions").fetchone()[0]
                self.assertNotIn(key.encode(), dest)
                self.assertEqual(json.loads(assistant_events._protect(dest, decrypt=True))["old"], key)
                assistant_events.subscription(restored, params, remove=True)
                self.assertEqual(assistant_mcp.status(restored)["subscriptions"], 0)
        with self.assertRaises(ValueError):
            assistant_events.subscription(
                conn, {**params, "delivery": {**params["delivery"], "url": "http://127.0.0.1/"}}
            )

    def test_transient_retries_keep_event_identity_and_terminal_failures_stop(self):
        conn = self.start("policy")
        job = replay.advance(conn, "policy")["jobs"][0]["id"]
        params = {"name": assistant_events.EVENT, "arguments": {}, "delivery": {
            "url": "https://chatgpt.com/test-callback", "mode": "webhook",
            "secret": "whsec_" + base64.b64encode(b"isolated-test-signing-key-material").decode(),
        }}
        self.enterContext(patch.object(assistant_events, "_protect", side_effect=lambda data, **kwargs: data))
        attempts = []
        responses = iter([503, 413, 410])

        def receiver(url, keys, sub, ident, body):
            if body.get("type") == "verification":
                return json.dumps({"challenge": body["challenge"]}).encode()
            attempts.append(ident)
            raise assistant_events.CallbackRejected(next(responses))

        with patch.object(assistant_events, "_post", side_effect=receiver):
            assistant_events.subscription(conn, params)
            assistant_events.tick(conn)
            self.assertEqual(assistant_mcp.status(conn)["platform_events"], {"pending": 1})
            conn.execute("UPDATE assistant_events SET next_at='2000'")
            assistant_events.tick(conn)
            self.assertEqual(assistant_mcp.status(conn)["platform_events"], {"failed": 1})
            self.assertEqual(assistant_mcp.status(conn)["subscriptions"], 1)
            self.assertIsNone(assistant_events.tick(conn))
            params["delivery"]["url"] += "-second"
            assistant_events.subscription(conn, params)
            assistant_events.tick(conn)
            self.assertEqual(assistant_mcp.status(conn)["platform_events"], {"failed": 1, "retired": 1})
            self.assertEqual(assistant_mcp.status(conn)["subscriptions"], 1)
            self.assertIsNone(assistant_events.tick(conn))
        self.assertEqual(attempts, [job, job, job])

    def test_accepted_callback_without_claim_is_reissued_then_marked_failed(self):
        conn = self.start("policy")
        job = replay.advance(conn, "policy")["jobs"][0]["id"]
        params = {"name": assistant_events.EVENT, "arguments": {}, "delivery": {
            "url": "https://chatgpt.com/test-callback", "mode": "webhook",
            "secret": "whsec_" + base64.b64encode(b"isolated-test-signing-key-material").decode(),
        }}
        self.enterContext(patch.object(assistant_events, "_protect", side_effect=lambda data, **kwargs: data))
        sent = []

        def receiver(url, keys, sub, ident, body):
            if body.get("type") == "verification":
                return json.dumps({"challenge": body["challenge"]}).encode()
            self.assertEqual(body["data"]["job_id"], job)
            sent.append(ident)
            return b""

        with patch.object(assistant_events, "_post", side_effect=receiver):
            assistant_events.subscription(conn, params)
            self.assertEqual(assistant_events.tick(conn), job)
            self.assertIsNone(assistant_events.tick(conn))
            for expected in (job + ".1", job + ".2", job):
                conn.execute("UPDATE assistant_events SET accepted_at='2000' WHERE job_id=?", (job,))
                self.assertEqual(assistant_events.tick(conn), expected)
            self.assertIsNone(assistant_events.tick(conn))
        self.assertEqual(sent, [job, job + ".1", job + ".2"])
        self.assertEqual(conn.execute("SELECT state FROM assistant_jobs WHERE id=?", (job,)).fetchone()[0], "failed")
        self.assertEqual(conn.execute("SELECT count(*) FROM assistant_interruptions WHERE job_id=?", (job,)).fetchone()[0], 3)


if __name__ == "__main__":
    unittest.main()

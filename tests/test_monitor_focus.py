import json
import os
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

from stockinsight import agent_tasks, assistant_mcp, db, evidence, research
from stockinsight import monitor_feeds as feeds, monitor_stream as engine, preferences, research_harness, routing, universe, workbench


class FocusMonitoring(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(":memory:")))
        self.enterContext(patch.dict(os.environ, {"STOCKINSIGHT_SEC_CONTACT": "", "APCA_API_KEY_ID": "",
                                                  "FINNHUB_API_KEY": "", "STOCKINSIGHT_WATCHLIST_FILE": "",
                                                  "STOCKINSIGHT_IBKR_WATCHLIST_IDS": ""}))
        self.start = db.instant("2026-12-09T01:30:30Z")

    def focus(self, **changes):
        result = assistant_mcp.rpc(self.conn, "tools/call", {"name": "update_focus", "arguments": {"changes": changes}},
                                   role="main")
        self.assertFalse(result["isError"], result)

    def health(self):
        return engine.coverage(self.conn)

    def test_old_profile_defaults_and_pack_gaps(self):
        self.conn.execute("INSERT INTO focus_profile VALUES(1,?)", (json.dumps({"topics": ["半导体"]}),))
        plan, _ = engine.source_plan(self.conn)
        self.assertTrue({"nasdaq_halts", "bls_calendar", "ecb_press", "nbs_releases", "federal_register"} <= plan.sources.keys())
        self.assertNotIn("edgar_8k", plan.sources)
        self.assertEqual(plan.sources["fed_calendar"].format,"fomc")
        self.assertIn("primary_disclosure", research_harness.capability("fed_calendar")["guarantees"])
        self.assertIn("edgar_8k", {g["source_id"] for g in plan.gaps})
        self.assertIn("关注 半导体", next(p for p in plan.packs if p["id"] == "trade_policy")["reasons"])
        self.focus(regions=["加拿大"], risks=["出口管制"], topics=["医药"])
        plan, _ = engine.source_plan(self.conn)
        self.assertEqual(set(plan.sources), {"federal_register", "bbc_world"})
        self.assertTrue({"region:CA", "topic:医药"} <= {g["source_id"] for g in plan.gaps})
        with db.write(self.conn):
            item = dict(external_id="risk", title="出台新的出口管制措施", text="发布原文")
            engine.record(self.conn, feeds.SOURCES["bbc_world"], item, b"wire", self.start, [])
        self.assertEqual(self.conn.execute("SELECT lane FROM event_versions").fetchone()[0], "batch")

    def test_accepted_watchlists_reconcile_sources_and_keep_evidence(self):
        self.focus(regions=[], topics=[])
        raw = b"ticker,listing_exchange,security_type,currency\n00700,SEHK,STK,HKD"
        def imported(source, data, complete=True):
            return universe.import_snapshot(self.conn, data, source_id=source, complete=complete)
        candidate = imported("one", raw, False)
        self.assertEqual(candidate["state"], "candidate")
        self.assertNotIn("hkma_releases", engine.source_plan(self.conn)[0].sources)
        for name in ("one", "two"):
            imported(name, raw)
        def poll(stamp):
            engine.tick(self.conn, at=stamp, fetch=lambda s, _: dict(
                status=200, raw=b"original", received_at=stamp,
                items=[dict(external_id=s.id,title="Release",text="Official text",published_at=self.start)]))
        for _ in range(2):
            poll(self.start)
        active = lambda: {r[0] for r in self.conn.execute("SELECT source_id FROM feed_state WHERE active")}
        self.assertEqual(active(), {"bbc_world", "hkma_releases"})
        for name in ("one", "two"):
            replacement = imported(name, b"")
            self.assertEqual(replacement["state"], "candidate")
            universe.accept_candidate(self.conn, replacement["id"])
            poll(agent_tasks.shift(self.start, 60))
            self.assertEqual("hkma_releases" in active(), name == "one")
        self.assertGreater(self.conn.execute("SELECT count(*) FROM event_versions").fetchone()[0], 0)
        imported("one", raw)
        poll(agent_tasks.shift(self.start, 120))
        self.assertIn("hkma_releases", active())

    def test_issuer_and_us_wires_require_verified_scope(self):
        self.focus(regions=[], topics=[])
        with patch.dict(os.environ, STOCKINSIGHT_SEC_CONTACT="qa@example.org", FINNHUB_API_KEY="stub"):
            self.conn.execute("INSERT INTO listing_directory VALUES('sec','ABC','NYSE','Example',NULL,'0000000001','2026-01-01')")
            universe.import_snapshot(self.conn, b"ticker,listing_exchange,security_type,currency\nABC,NYSE,STK,USD\nXYZ,TSX,STK,USD",
                                     complete=True)
            plan, _ = engine.source_plan(self.conn)
            self.assertTrue({"sec:0000000001","edgar_8k","finnhub_company:ABC"} <= plan.sources.keys())
            self.assertNotIn("finnhub_company:XYZ", plan.sources)
            self.assertIn("region:CA", {g["source_id"] for g in plan.gaps})

    def test_publisher_times_lookback_and_malformed_packets(self):
        source = feeds.SOURCES["nbs_releases"]
        xml = b"<rss><channel><title>Statistics</title><item><title>R&amp;D</title><link>https://www.stats.gov.cn/doc</link><pubDate>2026-12-09 09:30:00</pubDate></item></channel></rss>"
        item, = feeds.parse(source, xml)
        self.assertEqual(item["published_at"], db.instant("2026-12-09T01:30:00Z"))
        self.assertEqual(item["title"], "R&D")
        self.assertTrue(feeds._rolling_window(source, [item], self.start)["window_verified"])
        self.assertIn("gap", feeds._rolling_window(source, [item], agent_tasks.shift(self.start, -86400)))
        hk = feeds.SOURCES["hkma_releases"]
        body = {"header":{"success":True}, "result":{"datasize":1, "records":[
            {"link":"https://www.hkma.gov.hk/release", "date":"2026-12-09", "title":"Adjustment of Base Rate"}]}}
        row, = feeds.parse(hk, json.dumps(body).encode())
        self.assertEqual(row["publication_date"], "2026-12-09")
        self.assertNotIn("published_at", row)
        self.assertIn("gap", feeds._rolling_window(hk, [row], self.start))
        body["result"]["datasize"] = 2
        with self.assertRaises(ValueError):
            feeds.parse(hk, json.dumps(body).encode())

    def test_policy_publications_are_verified_and_reviewed_without_an_automatic_headline(self):
        plan,_ = engine.source_plan(self.conn)
        self.assertTrue({"wh_actions","wh_facts","wh_statements"}<=plan.sources.keys())
        source = feeds.SOURCES["wh_statements"]
        self.assertIn("White House",research_harness.capability(source.id)["coverage"])
        xml = b"""<rss><channel><title>Briefings</title><item><guid>one</guid><title>Statement</title>
            <description>Posted details</description><link>https://www.whitehouse.gov/briefings-statements/one/</link>
            <pubDate>Wed, 09 Dec 2026 01:28:00 +0000</pubDate></item></channel></rss>"""
        answer = Mock(status=200)
        answer.getheader.return_value = None
        with patch.object(feeds.http.client, "HTTPSConnection") as http:
            http.return_value.getresponse.return_value = answer
            answer.read.return_value = xml
            data = feeds.fetch(source,dict(watermark=self.start))
            self.assertTrue(http.call_args.kwargs["context"].check_hostname)
            self.assertTrue(data["window_verified"])
            answer.read.return_value = xml.replace(b".gov/",b".gov.example.org/")
            with self.assertRaises(ValueError):
                feeds.fetch(source,{})
        with db.write(self.conn):
            engine.record(self.conn,source,data["items"][0],xml,self.start,[])
        routing.maintain(self.conn,agent_tasks.shift(self.start,301))
        routing.maintain(self.conn,agent_tasks.shift(self.start,8000))
        self.assertEqual(self.conn.execute("SELECT lane,tier FROM event_versions").fetchone()[:],("batch",None))
        self.assertFalse(routing.inbox(self.conn)["items"])

    def test_prior_official_text_can_support_but_not_replace_a_frozen_news_source(self):
        with db.write(self.conn):
            for key,time in [("one",-10),("late",10)]:
                stamp = agent_tasks.shift(self.start,time)
                engine.record(self.conn,feeds.SOURCES["wh_statements"],dict(external_id=key,title="Statement",
                      text="Effective during March",published_at=agent_tasks.shift(self.start,-60)),key.encode(),
                      stamp,[],baseline=True)
            engine.record(self.conn,feeds.SOURCES["cnbc"],dict(external_id="wire",title="Agency reporting",
                      text="The bill was signed",published_at=self.start),b"wire",self.start,[])
        rows = self.conn.execute("SELECT * FROM event_versions WHERE source_id='cnbc'").fetchall()
        ctx = routing._triage_context(self.conn,rows,self.start,None)
        news, = ctx["items"]
        earlier, = ctx["official_context"]
        self.assertEqual(earlier["received_at"],agent_tasks.shift(self.start,-10))
        refs = [earlier["passage_id"]]
        finding = dict(members=[news["member"]],tier=1,category="policy",headline="A bill was signed",
                       push=dict(reason="milestone",wait_cost="实施窗口",deadline=agent_tasks.shift(self.start,30)),
                       transmission="Availability",affected=[],bullish="Continuity",bearish="Expiration",
                       uncertainty="Timing",next_check="Text",passage_ids=refs)
        with self.assertRaises(ValueError),db.write(self.conn):
            routing.apply(self.conn,{},ctx,dict(findings=[finding]),self.start)
        refs.append(news["passages"][0]["id"])
        with db.write(self.conn):
            routing.apply(self.conn,{},ctx,dict(findings=[finding]),self.start)
        report = routing.report(self.conn,routing.inbox(self.conn)["items"][0]["alert_id"])
        self.assertEqual(report["corroboration"][0]["excerpts"][0]["text"],"Effective during March")
        self.assertEqual([s["member"] for s in report["sources"]],[news["member"]])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM event_versions WHERE tier IS NULL").fetchone()[0],2)
        stamp = agent_tasks.shift(self.start,20)
        with patch.object(db,"now",return_value=stamp),patch("stockinsight.research.now",return_value=stamp):
            view = workbench.story_check(self.conn,report)
            option, = view["official"]
            self.assertEqual(option["received_at"],agent_tasks.shift(self.start,10))
            with self.assertRaises(ValueError):
                workbench.verify_story(self.conn,report["alert_id"],"invented")
            job = workbench.verify_story(self.conn,report["alert_id"],option["passage_id"])
            self.assertEqual(job,workbench.verify_story(self.conn,report["alert_id"],option["passage_id"]))
            check, = workbench.story_check(self.conn,report)["checks"]
            self.assertEqual((check["cutoff"],check["id"]),(stamp,job["job_id"]))
            self.assertEqual(self.conn.execute("SELECT count(*) FROM job_passages WHERE assigned").fetchone()[0],3)
            self.assertEqual(report,routing.report(self.conn,report["alert_id"]))

    def test_fixed_check_excludes_unassigned_documents_and_requires_every_reference(self):
        stamp = self.start
        ids = evidence.capture(self.conn,source_url="https://example.org/feed/",raw=b"source",
            title="Excerpt",passages=[dict(locator=str(i),text=str(i)) for i in range(3)],
            received_at=stamp)["passage_ids"]
        with patch.object(research,"now",return_value=stamp),patch.object(agent_tasks,"now",return_value=stamp):
            info = research.ask(self.conn,"Check two sources",claim_type="fact_check",passage_ids=ids[:2],
                                _assigned_only=True)
            ident,key = info["job_id"],"focused-check-isolated"
            research.claim(self.conn,ident,key)
            research.preflight(self.conn,ident,key,dict(claim_type="fact_check",competing_explanation="unclear",
                                                       falsifier="later correction"))
            self.assertEqual({r["id"] for r in research.sources(self.conn,ident,key)},set(ids[:2]))
            with self.assertRaises(ValueError):
                research.read(self.conn,ident,key,ids[2])
            with self.assertRaises(ValueError):
                research.capture_public(self.conn,ident,key,"sec_disclosures")
            for ref in ids[:2]:
                research.read(self.conn,ident,key,ref)
            def deliver(refs,extra,statement=None):
                result = dict(checks=[dict(verdict="supported", passage_id=ref, quote=str(ids.index(ref))) for ref in refs],
                              alternative="Another date "+extra,next_check="Look for legal timing")
                if statement:
                    result["checks"][0].update(verdict="interpretation", statement=statement)
                return agent_tasks.submit(self.conn,"public",ident,key,result,research.apply)
            with self.assertRaisesRegex(ValueError,"cite all"):
                deliver(ids[:1],"")
            with self.assertRaisesRegex(ValueError,"URLs"):
                deliver(ids[:2],"https://other.example.org/article。")
            with self.assertRaisesRegex(ValueError,"URLs"):
                deliver(ids[:2],"","See https://other.example.org/analysis")
            self.assertEqual(deliver(ids[:2],"https://example.org/feed/ 。")["state"],"done")
            result = research.case(self.conn,info["case_id"])["jobs"][0]["result"]
            self.assertNotIn("unverified_links",result)
            result["alternative"] = "见 https://example.org/feed/external（另核）"
            self.assertEqual(research._other_links(result,result["citations"]),["https://example.org/feed/external"])

    def test_interruption_and_review_only_timeout(self):
        self.focus(regions=["EU"], topics=[])
        source = feeds.SOURCES["ecb_press"]
        def poll(seconds, body):
            stamp = agent_tasks.shift(self.start, seconds)
            response = Mock(status=200)
            response.read.return_value = body
            response.getheader.return_value = None
            with patch.object(feeds.http.client, "HTTPSConnection") as http, patch.object(feeds, "now", return_value=stamp):
                http.return_value.getresponse.return_value = response
                self.assertEqual(engine.tick(self.conn, at=stamp), source.id)
        xml = b"<rss><channel><title>ECB</title><item><guid>1</guid><title>Press briefing</title><pubDate>Wed, 09 Dec 2026 02:30:00 +0100</pubDate></item></channel></rss>"
        poll(0, xml)
        routing.maintain(self.conn, agent_tasks.shift(self.start, 301))
        routing.maintain(self.conn, agent_tasks.shift(self.start, 8000))
        self.assertEqual(self.conn.execute("SELECT lane, tier FROM event_versions").fetchone()[:], ("batch", None))
        self.assertFalse(routing.inbox(self.conn)["items"])
        poll(8100, b"<html/>")
        self.assertEqual(self.health()["sources"][0]["last_success"], self.start)
        poll(8190, xml.replace(b"02:30:00", b"03:30:00"))
        self.assertEqual(self.health()["sources"][0]["coverage"], "ok")
        gap, = [g for g in self.health()["gaps"] if g.get("start_at") == self.start]
        self.assertIn("retained release page", gap["detail"])

    def test_digest_preference_preserves_existing_due_dates(self):
        with patch.dict(os.environ, STOCKINSIGHT_DIGEST_INTERVAL_MINUTES="60"):
            for minutes in (15, None):
                self.focus(digest_interval_minutes=minutes)
                with db.write(self.conn):
                    routing._save(self.conn, {"headline":"Scheduled"}, "analysis", 2, self.start)
        self.assertEqual([r[0] for r in self.conn.execute("SELECT due_at FROM analysis_reports ORDER BY rowid")],
                         [db.instant("2026-12-09T01:45:00Z"), db.instant("2026-12-09T02:00:00Z")])
        with self.assertRaises(ValueError):
            preferences.update_profile(self.conn, {"digest_interval_minutes":0})

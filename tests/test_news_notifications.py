import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import agent_tasks, assistant_mcp, config, continuity, db, monitor_feeds, monitor_stream, preferences, release_status, routing, web, workbench


ORIGIN = "https://desk.example.org"
PROPOSAL = {"title":"美越拟签署贸易协议", "impact":"暂不下调进口成本预期。要看正式税率和适用品类。"}


def assessment(ref):
    # Synthetic contract fixture. Model quality is evaluated separately on unlabelled news.
    return dict(fact="公告只披露了初步安排。",refs=[ref],premise="进口成本是否下降",
                support="indirect",change="open",alternative="原有条款可能保留。",
                trigger="正式条款明确适用范围后，核对实际税率。")


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.stamp = db.instant("2024-07-31T18:00:15Z")
        self.enterContext(patch.dict(os.environ, STOCKINSIGHT_WEB_ORIGIN=ORIGIN,
                                    STOCKINSIGHT_DIGEST_INTERVAL_MINUTES="15"))
        self.enterContext(patch.object(agent_tasks,"now",side_effect=lambda:self.stamp))
        self.c = self.enterContext(closing(db.connect(":memory:")))

    def call(self, name, role="main", **args):
        result = assistant_mcp.rpc(self.c,"tools/call",{"name":name,"arguments":args},role=role)
        self.assertFalse(result["isError"],result["content"])
        return json.loads(result["content"][0]["text"])

    def tick(self,seconds):
        self.stamp = agent_tasks.shift(self.stamp,seconds)
        routing.maintain(self.c,self.stamp)

    def record(self,source,title,excerpt,url):
        feed = monitor_feeds.SOURCES[source]
        raw = (f"<rss><channel><title>Replay</title><item><title>{title}</title><link>{url}</link>"
               f"<description>{excerpt}</description><pubDate>Wed, 31 Jul 2024 18:00:00 GMT</pubDate>"
               "</item></channel></rss>").encode()
        article, = monitor_feeds.parse(feed,raw)
        with db.write(self.c):
            return monitor_stream.record(self.c,feed,article,raw,self.stamp,[])

    def claim(self):
        job = self.call("claim_task","worker")
        lease = {k:job[k] for k in ("task_id","lease")}
        context = self.call("task_context","worker",**lease)
        self.assertIn("brief",context["result_schema"]["$defs"]["Finding"]["properties"])
        self.assertEqual(context["push_contract"],3)
        self.assertNotIn("tier",context["result_schema"]["$defs"]["Finding"]["properties"])
        self.assertEqual(context["next_digest_at"],db.instant("2024-07-31T18:15:00Z"))
        self.assertIn("push",context["result_schema"]["$defs"]["Finding"]["properties"])
        return lease,context["items"]

    def submit(self,brief,tier=1,related=None,headline=None,push=None):
        lease,items = self.claim()
        finding = dict(members=[i["member"] for i in items],tier=tier,category="trade",
                       headline=headline or items[0]["passages"][0]["text"],brief=brief,related_report=related,
                       transmission="只有协议生效且覆盖相应商品，关税条款才可能改变进口商的到岸成本。",
                       bullish="若适用税率下调，成本可能下降。",bearish="若税率上升，成本可能增加。",
                       uncertainty="适用范围和生效日期尚不明确。",next_check="核对双方发布的正式文本。",
                       affected=[],affected_groups=["美国进口商"],
                       passage_ids=[i["passages"][0]["id"] for i in items])
        if push is not None:
            finding["push"] = push
            finding["investment"] = assessment(finding["passage_ids"][0])
        self.call("submit_task","worker",**lease,result={"findings":[finding]})

    def test_grouped_proposal_callback_pull_and_exact_edition_after_revision(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "isolated" / "research.sqlite3"
        self.c = self.enterContext(closing(db.connect(path)))
        # Simulated advance notice. The time and venue are context, not a completed signing.
        source = ("cnbc","Trade policy talks","The US and Vietnam plan to sign a trade agreement on Monday at the G20.",
                  "https://example.org/advance")
        self.assertTrue(self.record(*source))
        self.assertFalse(self.record(*source))
        self.record("bbc_world","Policy update","Import duties remain under discussion. Comments close in ten minutes.","https://example.org/second")
        self.tick(300)
        self.submit(PROPOSAL,headline="美越预计周一在 G20 峰会期间签署贸易协议，进口关税仍在讨论中。",
                    push=dict(reason="milestone",wait_cost="下次简报前将截止对相关条款的意见征集。",deadline="2024-07-31T18:10:00Z"))
        payload, = self.c.execute("SELECT payload FROM outbox WHERE name='alert.qualified'").fetchone()
        envelope, = self.call("list_reports")["items"]
        ident = envelope["alert_id"]
        self.assertEqual(envelope["headline"],PROPOSAL["title"])
        self.assertEqual(workbench.feed(self.c,"analysis")["items"][0]["headline"],envelope["headline"])
        self.assertEqual(json.loads(payload),{"alert_id":ident})
        msg = self.call("get_alert",**json.loads(payload),view="brief")
        self.assertEqual(msg,self.call("get_alert",alert_id=ident,view="brief"))
        self.assertEqual(msg["notification"].splitlines(),["【快讯】"+PROPOSAL["title"],"公告只披露了初步安排。",
            "投资判断　"+PROPOSAL["impact"],"下一步　正式条款明确适用范围后，核对实际税率。"])
        legacy = self.call("get_alert",alert_id=ident)
        self.assertEqual(legacy["contract_version"],release_status.CONTRACT)
        self.assertEqual(legacy["notification"],msg["notification"])
        self.assertEqual(legacy["delivery_rule"],msg["delivery_rule"])
        self.assertIn("正文不展示",legacy["delivery_rule"])
        self.assertIn("sources",legacy)
        self.assertEqual(msg["detail_url"],ORIGIN+"/monitor?report="+ident)
        self.assertNotIn("G20",json.dumps(msg))
        self.assertNotIn("sources",msg)
        self.record("cnbc","Trade policy update","The signing was postponed.",source[-1])
        self.tick(300)
        self.submit({"title":"美越推迟签署贸易协议"},related=ident,headline="美越推迟签署协议，尚未公布新日期。",
                    push=dict(reason="correction"))
        latest, = self.call("list_reports",after=envelope["cursor"])["items"]
        revision = self.call("get_alert",alert_id=latest["alert_id"],view="brief")
        self.assertEqual(revision["notification"],"【快讯】更正　美越推迟签署贸易协议")
        self.assertEqual(revision["related_report"],ident)
        self.assertNotEqual(revision["detail_url"],msg["detail_url"])
        # ASGI transport only. Do not start the foreground scheduler.
        client = self.enterContext(closing(TestClient(web.application(path,9876,"test"),base_url=ORIGIN)))
        api = "/api/v1/monitor/reports/"+ident
        for url in (msg["detail_url"],api):
            self.assertEqual(client.get(url).status_code,401)
        client.auth = ("research","test")
        self.assertEqual(client.get(msg["detail_url"]).status_code,200)
        self.assertEqual(client.get(api,headers={"host":"other.example.org"}).status_code,403)
        detail = client.get(api).json()
        self.assertEqual(detail["brief"],PROPOSAL)
        self.assertEqual(detail["impact"],PROPOSAL["impact"])
        self.assertNotEqual(detail["impact"],detail["transmission"])
        self.assertEqual(len(detail["sources"]),2)
        first = detail["sources"][0]
        self.assertTrue(first["member"].endswith(".1"))
        self.assertLess(first["published_at"],first["received_at"])
        self.assertLess(first["received_at"],detail["cutoff"])
        self.assertEqual(first["excerpts"][0]["text"],source[2])
        self.assertEqual(self.call("get_alert",alert_id=ident)["sources"],detail["sources"])
        self.assertIn("适用范围",detail["uncertainty"])
        self.assertFalse(self.c.execute("SELECT 1 FROM delivery_receipts").fetchone())

    def test_mixed_batch_interrupts_only_for_a_window_or_material_correction(self):
        # Synthetic Worker decisions. None of the classification comes from parsing a headline.
        signals = [
            ("订单窗口将关闭", "milestone", "截止早于下一份简报。", 1),
            ("更正交付数量", "correction", None, 1),
            ("交付推迟", "judgment", None, 2),
            ("监管机构启动复核", "milestone", "  ", 2),
            ("背景介绍", "context", "今天。", 3),
            ("同一消息转载", "duplicate", None, 3),
            ("已静音的更正", "correction", None, 3),
        ]
        preferences.update_profile(self.c,{"muted_categories":["muted"],"tier_overrides":{"context":1}})
        for i,(title,*_) in enumerate(signals):
            self.record("cnbc","Policy "+title,"Public evidence "+str(i),"https://example.org/"+str(i))
        self.tick(300)
        lease,items = self.claim()
        findings = []
        for item in items:
            i = int(item["url"].rsplit("/",1)[1])
            title,reason,cost,_ = signals[i]
            findings.append(dict(members=[item["member"]],tier=1,category="muted" if i==6 else reason,
                headline=title,brief=dict(title=title,impact="等正式条款再判断。"),
                investment=assessment(item["passages"][0]["id"]),
                push=dict(reason=reason,wait_cost=cost,deadline="2024-07-31T18:12:00Z" if cost else None),
                transmission="交付变化可能影响确认收入的时间。",
                affected=[],bullish="仍可能按期交付。",bearish="收入可能递延。",
                uncertainty="数量待查。",next_check="核对最终订单。",passage_ids=[item["passages"][0]["id"]]))
        self.assertEqual(len(findings),len(signals))
        for _ in range(2):
            self.call("submit_task","worker",**lease,result=dict(findings=findings))
        initial = self.call("list_reports")
        self.assertCountEqual([r["headline"] for r in initial["items"]],[s[0] for s in signals if s[3]==1])
        self.tick(600)
        envelope, = self.call("list_reports",after=initial["next_cursor"])["items"]
        digest = self.call("get_alert",alert_id=envelope["alert_id"],view="brief")
        self.assertCountEqual([m["push_reason"] for m in digest["items"]],["judgment","milestone"])
        self.assertEqual(digest["event_count"],2)
        self.assertTrue(all(" · " in m["notification"] and "\n" not in m["notification"] for m in digest["items"]))
        self.assertEqual(digest["notification"].splitlines(),["【投资早报】2024-07-31（美东）",
            *(m["notification"] for m in digest["items"])])
        self.assertEqual(len(self.call("list_reports")["items"]),3)
        saved = [json.loads(r[0]) for r in self.c.execute("SELECT body FROM analysis_reports WHERE kind='analysis'")]
        self.assertEqual({r["headline"]:r["tier"] for r in saved},{s[0]:s[3] for s in signals})
        for r in saved:
            if r["tier"]==3:
                self.assertIsNone(assistant_mcp._message(r,"brief")["notification"])
                self.assertTrue(routing.report(self.c,r["alert_id"])["sources"][0]["excerpts"])

    def test_news_keeps_its_delivery_policy_in_a_batch_with_an_official_release(self):
        self.record("cnbc","Policy update","Size not disclosed.","https://example.org/terms")
        self.record("bbc_world","Policy window","Comments close soon.","https://example.org/vote")
        self.record("wh_statements","Statement","Effective immediately.","https://example.org/official")
        self.tick(300)
        task = self.call("claim_task","worker")
        lease = {k:task[k] for k in ("task_id","lease")}
        context = self.call("task_context","worker",**lease)
        self.assertEqual(context["push_contract"],3)
        articles = {item["source"]:item for item in context["items"]}
        self.assertEqual(set(articles),{"wh_statements","cnbc","bbc_world"})
        self.assertEqual(self.c.execute("SELECT count(*) FROM agent_claims").fetchone()[0],1)
        findings = []
        for source, item in articles.items():
            ref = item["passages"][0]["id"]
            row = dict(members=[item["member"]],category="trade",headline=item["headline"],
                       transmission="进口成本可能变化。",affected=[],bullish="成本下降。",bearish="成本上升。",
                       uncertainty="数量待查。",next_check="核对条款。",passage_ids=[ref])
            if source == "wh_statements":
                row["tier"] = 1
            else:
                row.update(push=dict(reason="milestone",wait_cost="意见征集可能结束。"),investment=assessment(ref))
                if source == "cnbc":
                    row["tier"] = 1  # Legacy Worker urgency without a deadline must not interrupt.
                else:
                    row["push"]["deadline"] = "2024-07-31T18:10:00Z"
            findings.append(row)
        self.call("submit_task","worker",**lease,result=dict(findings=findings))
        tiers = dict(self.c.execute("SELECT source_id,tier FROM event_versions"))
        self.assertEqual(tiers,{"wh_statements":1,"cnbc":2,"bbc_world":1})

    def test_assignment_crossing_a_digest_uses_the_next_actual_delivery_window(self):
        self.record("cnbc","Policy update","Comments close at 18:20.","https://example.org/vote")
        self.tick(300)
        self.tick(600)  # First digest boundary passed before the Worker claimed the item.
        self.submit(PROPOSAL,push=dict(reason="milestone",wait_cost="意见征集截止。",deadline="2024-07-31T18:20:00Z"))
        alert, = self.call("list_reports")["items"]
        self.assertEqual(alert["tier"],1)
        saved = json.loads(self.c.execute("SELECT context FROM agent_tasks WHERE kind='triage'").fetchone()[0])
        self.assertEqual(saved["next_digest_at"],db.instant("2024-07-31T18:15:00Z"))

    def test_missing_judgment_copy_requires_the_same_full_report(self):
        self.record("cnbc","Policy vote","The proposal was withdrawn.","https://example.org/vote")
        self.tick(300)
        self.submit({"title":"提案撤回"},push=dict(reason="judgment"))
        self.assertFalse(self.call("list_reports")["items"])
        self.tick(600)
        envelope, = self.call("list_reports")["items"]
        item, = self.call("get_alert",alert_id=envelope["alert_id"],view="brief")["items"]
        self.assertTrue(item["requires_full"])
        self.assertIsNone(item["notification"])
        full = self.call("get_alert",alert_id=item["report_id"])
        self.assertEqual(full["push"]["reason"],"judgment")
        self.assertTrue(full["next_check"])

    def test_asserting_a_judgment_does_not_substitute_for_evidence(self):
        self.record("cnbc","Policy update","Trial allowances increased.","https://example.org/change")
        self.tick(300)
        lease,items = self.claim()
        ref = items[0]["passages"][0]["id"]
        finding = dict(members=[items[0]["member"]],tier=2,category="service",affected=["ABC"],
                       push=dict(reason="judgment"),headline="试用额度上调",transmission="可能增加试用。",
                       bullish="可能促进转化。",bearish="也可能只增加成本。",uncertainty="未披露转化率。",
                       next_check="检查付费人数。",passage_ids=[ref],
                       brief=dict(title="试用额度上调",impact="付费需求翻倍，收入预期应当上调。"))
        for patch_fields in ({},dict(investment=assessment("other")),
                             dict(investment=assessment(ref)|dict(support="direct",change="stronger"),push=dict(reason="context")),
                             dict(investment=assessment(ref)|dict(change="stronger")),
                             dict(investment=assessment(ref),symbol_directions={"ABC":"bullish"}),
                             dict(investment=assessment(ref),direction="bearish")):
            response = assistant_mcp.rpc(self.c,"tools/call",dict(name="submit_task",
                arguments=dict(**lease,result=dict(findings=[finding|patch_fields]))),role="worker")
            self.assertTrue(response["isError"])
            self.assertFalse(self.c.execute("SELECT 1 FROM analysis_reports").fetchone())
        self.call("submit_task","worker",**lease,result=dict(findings=[finding|dict(push=dict(reason="context"),brief=None)]))
        self.tick(600)
        self.assertFalse(self.call("list_reports")["items"])

    def test_public_recheck_is_explicit_blind_and_keeps_the_first_edition(self):
        start = self.stamp
        self.record("cnbc","Policy talks","Negotiations are open.","https://example.org/talks")
        self.tick(300)
        self.submit(None,tier=3,headline="不可泄漏的初判",push=dict(reason="context"))
        self.tick(600)
        self.assertFalse(self.call("find_news_reports",url="https://example.org/other")["items"])
        edition, = self.call("find_news_reports",url="https://example.org/talks")["items"]
        original = edition["report_id"]
        self.assertEqual(edition["version"],1)
        self.assertNotIn("tier",edition)
        before = self.call("get_alert",alert_id=original)
        self.assertEqual(self.call("claim_task","worker"),{})
        self.assertFalse(self.call("list_reports")["items"])
        args = dict(report_id=original,request_key="approved-once")
        review = self.call("request_news_review",**args)
        self.assertEqual(self.call("request_news_review",**args),review)
        self.tick(0)
        wake, = self.c.execute("SELECT payload FROM outbox WHERE name='agent.requested' AND active")
        self.assertEqual(json.loads(wake[0]),{"lane":"research"})
        self.assertEqual(agent_tasks.remaining(self.c,"public","research",self.stamp),12)
        job = self.call("claim_task","worker")
        self.assertEqual(agent_tasks.remaining(self.c,"public","research",self.stamp),11)
        lease = {k:job[k] for k in ("task_id","lease")}
        ctx = self.call("task_context","worker",**lease)
        self.assertEqual(ctx["original_cutoff"],before["cutoff"])
        self.assertLess(ctx["original_cutoff"],ctx["cutoff"])
        self.assertNotIn(before["headline"],str(ctx))
        self.assertFalse({"watchlist","profile","recent_reports","company_questions"} & ctx.keys())
        self.assertEqual(job["task_id"],review["task_id"])
        item, = ctx["items"]
        finding = dict(members=[item["member"]],tier=2,category="trade",headline="谈判正式启动",
            transmission="进口成本可能变动。",brief=PROPOSAL,push=dict(reason="milestone"),
            investment=assessment("S1"),affected=[],bullish="关税可能下降。",bearish="范围可能缩小。",
            uncertainty="适用品类未知。",next_check="查看最终文本。",passage_ids=[item["passages"][0]["id"]])
        source = dict(ref="S1",source="官方",url="https://example.org/notice",published="2024-07-31",
                      excerpt="Talks begin today.",relevance="公告确认谈判开始。")
        checks = {k:dict(finding="暂无可比数据。",refs=[]) for k in routing.ReviewChecks.model_fields}
        checks["terms"] = dict(finding="确认已开始谈判。",refs=["S1"])
        result = dict(findings=[finding],sources=[source],checks=checks)
        # Independent errors should be actionable on the same bounded retry.
        contradictory = result | dict(
            findings=[finding|dict(investment=assessment("S1")|dict(change="stronger"))],
            checks=checks|dict(market=dict(finding="当天涨幅2.4%。",refs=["S1"])))
        rejection = assistant_mcp.rpc(self.c,"tools/call",dict(name="submit_task",
            arguments=dict(**lease,result=contradictory)),role="worker")
        self.assertTrue(rejection["isError"])
        for reason in ("proxy","market"):
            self.assertIn(reason,rejection["content"][0]["text"])
        for invalid in (dict(sources=[]),dict(sources=[source,source]),
                        dict(sources=[source|dict(excerpt="Negotiations are open.")]),
                        dict(sources=[source|dict(published="2024-08-01")]),
                        dict(sources=[source|dict(url="https://127.0.0.1/path")]),
                        dict(checks=checks|dict(market=dict(finding="无法验证。",refs=["S2"]))),
                        dict(findings=[finding|dict(affected=["ABC"])])):
            response = assistant_mcp.rpc(self.c,"tools/call",dict(name="submit_task",
                arguments=dict(**lease,result=result|invalid)),role="worker")
            self.assertTrue(response["isError"])
        self.tick(15)
        self.call("submit_task","worker",**lease,result=result)
        saved = self.call("get_alert",alert_id=review["report_id"])
        self.assertEqual(saved["review_sources"],[source])
        self.assertEqual(saved["review_checks"],checks)
        self.assertEqual(saved["review_of"],original)
        self.assertEqual(saved["story_id"],before["story_id"])
        self.assertLess(saved["cutoff"],saved["review_received_at"])
        self.assertEqual(self.call("get_alert",alert_id=original),before)
        self.assertEqual(self.call("find_news_reports",url=item["url"])["items"],[edition])
        event = self.c.execute("SELECT alert_id,report,tier FROM event_versions").fetchone()
        self.assertEqual((event["alert_id"],json.loads(event["report"])["alert_id"],event["tier"]),(None,original,3))
        self.assertEqual(self.call("request_news_review",**args)["state"],"done")
        self.tick(900)
        digest, = self.call("list_reports")["items"]
        brief = self.call("get_alert",alert_id=digest["alert_id"],view="brief")
        self.assertEqual(brief["event_count"],1)
        message, = brief["items"]
        self.assertEqual(message["notification"],saved["notification"])
        self.assertEqual(len(message["notification"].splitlines()),4)
        self.assertNotIn("review_sources",message)
        delivery = continuity._natural(self.c,start,self.stamp)
        self.assertEqual((delivery["assisted_reports"],delivery["reports"]),(1,0))
        triage, = continuity.worker_run(self.c,start,self.stamp)
        self.assertEqual((triage["category"],triage["assisted"],triage["finished"]),("triage",1,1))
        self.assertFalse(self.call("claim_task","worker"))

        # No conflicting change may slip into a background-only decision. A genuine gap can stay silent.
        later = self.call("request_news_review",report_id=original,request_key="second-check")
        job = self.call("claim_task","worker")
        silent = finding|dict(tier=3,push=dict(reason="context"),
                              investment=assessment("S1")|dict(support="direct",change="weaker"))
        with self.assertRaisesRegex(ValueError,"Background"):
            agent_tasks.submit(self.c,"public",job["task_id"],job["lease"],
                               result|dict(findings=[silent]),routing.apply)
        silent["investment"] = assessment("S1")
        self.call("submit_task","worker",task_id=job["task_id"],lease=job["lease"],
                  result=result|dict(findings=[silent]))
        detail = self.call("get_alert",alert_id=later["report_id"])
        self.assertEqual(detail["tier"],3)
        self.assertIsNone(detail["notification"])
        self.tick(900)
        self.assertEqual(len(self.call("list_reports")["items"]),1)
        self.assertFalse(self.call("claim_task","worker"))

    def test_unconfirmed_evidence_keeps_its_warning_in_both_formats(self):
        item = dict(tier=2,brief=PROPOSAL,evidence_status="assistant_analysis",
                    investment=assessment("e")|dict(support="unconfirmed"))
        for compact in (False,True):
            self.assertTrue(assistant_mcp._message(item,"brief",compact=compact)["notification"].startswith("待核实"))
        for title in ("**消息**","消息 report_id","消息 [来源]"):
            with self.assertRaises(ValueError):
                routing.NewsBrief(title=title)

    def test_conflicting_review_decisions_can_be_reconsidered_either_way(self):
        policy = dict(profile=preferences.profile(self.c),push_contract=2)
        read = routing.InvestmentRead(**assessment("e"))
        decision = routing.PushDecision(reason="judgment")
        finding = routing.Finding.model_construct(category="industry",tier=3,push=decision,investment=read,
                                                brief=routing.NewsBrief(**PROPOSAL))
        def check(row):
            tier = routing._delivery_tier(row,[dict(kind="news")],policy)
            return routing._investment_impact(row,{"e"},tier,strict=True)
        with self.assertRaisesRegex(ValueError,"Conflicting news decisions"):
            check(finding)
        self.assertIsNone(check(finding.model_copy(update=dict(push=routing.PushDecision(reason="context")))))
        publish = finding.model_copy(update=dict(tier=2))
        self.assertEqual(check(publish),PROPOSAL["impact"])
        policy["profile"]["muted_categories"] = ["industry"]
        self.assertIsNone(check(publish))

    def test_lease_compatibility_and_user_priority(self):
        policy = preferences.profile(self.c)
        context = dict(profile=policy)
        news = [dict(kind="news")]
        legacy = routing.Finding.model_construct(category="industry",tier=1)
        self.assertEqual(routing._delivery_tier(legacy,news,context),1)
        context["push_contract"] = 1
        self.assertEqual(routing._delivery_tier(legacy,news,context),2)
        self.assertEqual(routing._delivery_tier(legacy,[dict(kind="halt")],context),1)
        policy["tier_overrides"] = {"industry":1}
        preferred = legacy.model_copy(update=dict(tier=2,push=routing.PushDecision(reason="milestone")))
        self.assertEqual(routing._delivery_tier(preferred,news,context),1)

    def test_paginated_summary_keeps_older_members_and_gaps(self):
        with db.write(self.c):
            ids = [routing._save(self.c,dict(headline="Details",evidence_status="assistant_analysis",
                brief={"title":f"第{i}项变化","impact":"适用范围未定。"}),"analysis",2,self.stamp)["alert_id"] for i in range(26)]
            ids.append(routing._save(self.c,dict(headline="Legacy notice",impact="Unknown"),
                                     "analysis",2,self.stamp)["alert_id"])
            summary = routing._save(self.c,dict(headline="断档补报",report_ids=ids,unreviewed=3,
                unverified_count=1,window_start=self.stamp,window_end=agent_tasks.shift(self.stamp,3600)),
                "catch_up",2,self.stamp)["alert_id"]
        first = self.call("get_alert",alert_id=summary,view="brief")
        last = self.call("read_report_page",ident=summary,offset=first["next_offset"],view="brief")
        self.assertEqual((first["total"],last["next_offset"],last["unreviewed"],last["unverified_count"]),(27,None,3,1))
        self.assertEqual(first["detail_url"],last["detail_url"])
        self.assertTrue(first["notification"].startswith("【快讯】断档补报　2024-07-31 14:00 至 2024-07-31 15:00（美东）"))
        self.assertIn("3 项未研判，1 个时段的覆盖待核实",first["notification"])
        self.assertIsNone(last["notification"])  # Needs the legacy member, never drop it silently.
        self.assertNotIn("header",last)
        self.assertEqual([r["report_id"] for r in first["items"]+last["items"]],ids)
        change, legacy = last["items"]
        self.assertEqual(change["notification"],"第25项变化 · 适用范围未定。")
        self.assertIsNone(legacy["notification"])
        self.assertEqual(legacy["headline"],"Legacy notice")

    def test_digest_header_only_on_first_page_uses_frozen_eastern_date(self):
        stamp = db.instant("2024-12-01T04:30:00Z")
        with db.write(self.c):
            ids = [routing._save(self.c,dict(headline="Details",evidence_status="assistant_analysis",
                brief=dict(title=f"第{i}项变化")),"analysis",2,stamp)["alert_id"] for i in range(26)]
            ident = routing._save(self.c,dict(report_ids=ids),"digest",2,stamp)["alert_id"]
        for args in ({},{"view":"brief"}):
            first = self.call("get_alert",alert_id=ident,**args)
            last = self.call("read_report_page",ident=ident,offset=first["next_offset"],**args)
            self.assertEqual(first["notification"].splitlines()+last["notification"].splitlines(),
                ["【投资早报】2024-11-30（美东）",*(f"第{i}项变化" for i in range(26))])
            self.assertEqual(first["detail_url"],ORIGIN+"/monitor?report="+ident)
        self.assertEqual({r[0] for r in self.c.execute(
            "SELECT operation FROM assistant_activity WHERE operation LIKE 'report_view:%'")},
            {"report_view:full","report_view:brief"})
        self.assertFalse(self.c.execute("SELECT 1 FROM delivery_receipts").fetchone())

    def test_health_and_empty_catchup_keep_their_meaning(self):
        with db.write(self.c):
            routing.health_alert(self.c,"private_source_code",self.stamp)
            health = self.c.execute("SELECT id FROM analysis_reports WHERE kind='health'").fetchone()[0]
            gap = routing._save(self.c,dict(report_ids=[],unreviewed=2,unverified_count=1),
                "catch_up",2,self.stamp)["alert_id"]
        fault = self.call("get_alert",alert_id=health)
        self.assertTrue(fault["notification"].startswith("【快讯】监控故障"))
        self.assertNotIn(fault["source"],fault["notification"])
        self.assertIn("可能漏收",fault["notification"])
        self.assertEqual(self.call("get_alert",alert_id=gap,view="brief")["notification"],
            "【快讯】断档补报\n2 项未研判，1 个时段的覆盖待核实")

    def test_display_only_strips_identifiers_and_decoration_in_every_field(self):
        previous = "report_"+"a"*24
        story = "5"*32
        brief = dict(title=f"🔴【快讯】3M 与 BRK.B 拟调整 G20 供货！ Alert ID: {previous}",
                     impact="毛利率或降 1.25 个百分点！ https://desk.example.org/monitor?report="+previous)
        read = assessment("x")|dict(support="unconfirmed",fact=f"媒体称收入增 2.4% {story}.1",
                                      trigger="等待公司确认。 task_foobar")
        with db.write(self.c):
            ident = routing._save(self.c,dict(brief=brief,investment=read,evidence_status="assistant_analysis",
                story_id=story,related_report=previous,push=dict(reason="correction")),"analysis",1,self.stamp)["alert_id"]
        legacy = self.call("get_alert",alert_id=ident)
        self.assertEqual(legacy["brief"],brief)
        self.assertEqual(legacy["investment"],read)
        self.assertEqual(legacy["story_id"],story)
        self.assertEqual(legacy["related_report"],previous)
        self.assertEqual(legacy["alert_id"],ident)
        self.assertEqual(legacy["notification"],"【快讯】更正　待核实　3M 与 BRK.B 拟调整 G20 供货\n"
            "媒体称收入增 2.4%\n投资判断　毛利率或降 1.25 个百分点\n下一步　等待公司确认。")
        self.assertEqual(self.call("get_alert",alert_id=ident,view="brief")["notification"],legacy["notification"])

    def test_public_names_numbers_and_ordinary_words_survive_display_filter(self):
        line = "C3.ai 与 3M 讨论 event ideas 和 source identification，BRK.B 下调 1.25%"
        self.assertEqual(assistant_mcp._visible(line+" desk.example.org/details"),line)
        self.assertEqual(assistant_mcp._visible(line+" desk.example.org"),line)
        self.assertEqual(assistant_mcp._visible("方案见https://desk.example.org仍未生效"),"方案见仍未生效")
        self.assertEqual(assistant_mcp._visible("来源 a"+"1"*31+".2 仍待确认"),"来源 仍待确认")
        for key in ("title","impact","fact","trigger"):
            with self.subTest(field=key):
                brief,read = PROPOSAL.copy(),assessment("passage_abc")
                (brief if key in brief else read)[key] = "🔴 report_hidden ！"
                item = dict(brief=brief,investment=read,evidence_status="assistant_analysis",
                            tier=1,push=dict(reason="correction"))
                message = assistant_mcp._for_main(item,"alert","brief")
                self.assertIsNone(message["notification"])
                self.assertEqual(message["header"],"【快讯】")
                self.assertTrue(message["requires_full"])

    def test_source_only_preserves_original_for_main(self):
        self.record("fed_monetary","Federal Reserve issues FOMC statement",
                    "The Committee decided to maintain the target range for the federal funds rate at 5-1/4 to 5-1/2 percent.",
                    "https://www.federalreserve.gov/newsevents/pressreleases/monetary20240731a.htm")
        self.tick(0)
        self.tick(91)
        row, = self.call("list_reports")["items"]
        msg = self.call("get_alert",alert_id=row["alert_id"],view="brief")
        self.assertEqual(msg["evidence_status"],"source_only")
        self.assertIsNone(msg["notification"])
        self.assertEqual(msg["header"],"【快讯】")
        self.assertIn("maintain",msg["detail"])
        self.assertTrue(msg["detail_url"].endswith(row["alert_id"]))

    def test_length_and_markup_fall_back_to_the_full_edition_without_clipping(self):
        text = "拟作调整，" * 105 + "尚未通过。"
        self.record("cnbc","Policy review",text,"https://example.org/draft")
        self.tick(300)
        self.submit({"title":"政策调整","impact":"[详情](https://other.example.org)"},headline="政策调整仍待批准。",
                    push=dict(reason="milestone",wait_cost="表决早于下次简报。",deadline="2024-07-31T18:14:00Z"))
        ident = self.call("list_reports")["items"][0]["alert_id"]
        msg = self.call("get_alert",alert_id=ident,view="brief")
        self.assertIsNone(msg["notification"])
        self.assertNotIn("other.example.org",str(msg))
        with db.write(self.c):
            raw = routing._save(self.c,dict(headline="通知",detail=text,evidence_status="source_only"),
                                "analysis",1,self.stamp)["alert_id"]
        fallback = self.call("get_alert",alert_id=raw,view="brief")
        self.assertTrue(fallback["requires_full"])
        self.assertNotIn("detail",fallback)
        self.assertEqual(self.call("get_alert",alert_id=raw,view="full")["detail"],text)

    def test_invalid_copy_does_not_suppress_a_digest(self):
        self.record("cnbc","Policy talks","Unconfirmed reports of a meeting.","https://example.org/news")
        self.tick(300)
        self.submit({"title":"变更" * 20},tier=2)
        self.assertFalse(self.call("list_reports")["items"])
        self.tick(600)
        envelope, = self.call("list_reports")["items"]
        with patch.dict(os.environ,STOCKINSIGHT_WEB_ORIGIN=""):
            digest = self.call("get_alert",alert_id=envelope["alert_id"],view="brief")
        self.assertIsNone(digest["detail_url"])
        self.assertEqual(digest["kind"],"digest")
        self.assertEqual(digest["header"],"【投资早报】2024-07-31（美东）")
        self.assertIsNone(digest["notification"])
        member, = digest["items"]
        self.assertIsNone(member["notification"])
        self.assertIn("Unconfirmed",member["headline"])

    def test_no_local_or_credentialed_link_and_role_boundaries(self):
        with patch.dict(os.environ,STOCKINSIGHT_WEB_ORIGIN="https://DESK.EXAMPLE.ORG:443"):
            self.assertEqual(config.report_origin(),ORIGIN)
        for origin in ("","https://localhost:8765","https://127.0.0.1","https://[::1]","https://127.1",
                       "https://[::ffff:127.0.0.1]","https://localhost.localdomain"):
            with patch.dict(os.environ,STOCKINSIGHT_WEB_ORIGIN=origin):
                self.assertIsNone(config.report_origin())
        for origin in ("http://desk.example.org",ORIGIN+"?key=x",ORIGIN+"/path",ORIGIN+"#x",
                       "https://user:pwd@desk.example.org","https://desk.example.org:bad"):
            with patch.dict(os.environ,STOCKINSIGHT_WEB_ORIGIN=origin):
                self.assertIsNone(config.report_origin())
                with self.assertRaises(ValueError):
                    config.web_origin()
        for role in ("main","combined","worker"):
            info = assistant_mcp.rpc(self.c,"initialize",{},role=role)
            self.assertLessEqual(len(info["instructions"]),512)
            self.assertEqual("notification" in info["instructions"],role!="worker")
            tools = assistant_mcp.rpc(self.c,"tools/list",{},role=role)["tools"]
            for name in ("find_news_reports","request_news_review"):
                self.assertEqual(any(t["name"]==name for t in tools),role!="worker")
            for tool in tools:
                if tool["name"] in {"get_alert","read_report_page"}:
                    self.assertNotEqual(role,"worker")
                    self.assertEqual(tool["inputSchema"]["properties"]["view"]["enum"],["brief","full"])

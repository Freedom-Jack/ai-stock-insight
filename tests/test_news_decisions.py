"""Outcome contracts for public news. No company, headline or real-case answer keys."""
import unittest

from stockinsight import routing
from tests.news_eval import outcome


class DecisionTests(unittest.TestCase):
    def test_title_budget_handles_mixed_scripts_without_dropping_the_judgment(self):
        title = "International Instruments 将扩建 Phoenix 工厂"
        self.assertGreater(len(title),32)
        self.assertEqual(routing.NewsBrief(title=title).title,title)
        for invalid in ("长"*33, "中文"+"Z"*64, "**传言**", "传言 https://invalid.test"):
            with self.assertRaises(ValueError):
                routing.NewsBrief(title=invalid)

    def test_grade_observed_inbox_not_worker_label(self):
        self.assertEqual(outcome([], "first"), "failed")
        self.assertEqual(outcome([dict(phase="first",report=dict(tier=1),deliveries=[])],"first"),"silent")
        delivered = [dict(kind="digest",items=[dict(notification="投资判断")])]
        self.assertEqual(outcome([dict(phase="review",deliveries=delivered)],"review"),"digest")
        delivered[0]["items"][0]["notification"] = None
        self.assertEqual(outcome([dict(phase="review",deliveries=delivered)],"review"),"incomplete")

    def test_do_not_make_the_worker_vote_twice(self):
        for review in (False, True):
            spec = routing._news_schema(review=review)["$defs"]["Finding"]
            self.assertNotIn("tier",spec["properties"])
            self.assertIn("push",spec["required"])
        ctx = dict(push_contract=3,profile=dict(muted_categories=[],tier_overrides={}),
                   cutoff="2025-01-14T19:20:00Z",next_digest_at="2025-01-14T19:30:00Z")
        legacy = routing.Finding.model_construct(category="industry")
        with self.assertRaisesRegex(ValueError,"push"):
            routing._delivery_tier(legacy,[dict(kind="news")],ctx)
        for tier in (1,2,3):
            old = legacy.model_copy(update=dict(tier=tier))
            self.assertEqual(routing._delivery_tier(old,[dict(kind="news")],ctx),max(2,tier))
        archived = ctx | dict(profile=dict(muted_categories=[],tier_overrides={"industry":3}))
        self.assertEqual(routing._delivery_tier(legacy.model_copy(update=dict(tier=1)),[dict(kind="news")],archived),3)

        def route(reason,old_tier,**kwargs):
            push = routing.PushDecision(reason=reason,**kwargs)
            f = routing.Finding.model_construct(category="industry",tier=old_tier,push=push)
            return routing._delivery_tier(f,[dict(kind="news")],ctx)
        self.assertEqual(route("judgment",3),2)
        self.assertEqual(route("milestone",3),2)
        self.assertEqual(route("duplicate",1),3)
        self.assertEqual(route("context",1),3)
        self.assertEqual(route("judgment",1,wait_cost="很重要"),2)
        for end in ("19:30","19:19","20:55"):
            self.assertEqual(route("milestone",1,deadline=f"2025-01-14T{end}:00Z",wait_cost="到期"),2)
        self.assertEqual(route("milestone",2,deadline="2025-01-14T19:27:00Z",wait_cost="表决截止"),1)
        self.assertEqual(route("correction",3),1)
        ctx["profile"]["muted_categories"] = ["industry"]
        self.assertEqual(route("correction",1),3)

    def test_independence_needs_original_evidence_not_a_different_domain(self):
        items = [dict(url="https://ir.example.org/release")]
        sources = {"S1":dict(url="https://ir.example.org/report",origin="Issuer",kind="primary"),
                   "S2":dict(url="https://wire.example.net/copy",origin="Issuer",kind="relay"),
                   "S3":dict(url="https://test.example.net/data",origin="Lab",kind="independent")}
        for ref in ["S1","S2","S3"]:
            sources["S3"]["origin"] = " Issuer "
            with self.assertRaises(ValueError):
                routing.independent_comparison(items,sources,dict(refs=[ref],query="sector survey"))
        sources["S3"]["origin"] = "Lab"
        routing.independent_comparison(items,sources,dict(refs=["S3"],query="sector survey"))
        routing.independent_comparison(items,sources,dict(refs=[],query="no matching research"))
        with self.assertRaises(ValueError):
            routing.independent_comparison(items,sources,dict(refs=["S3"],query=""))

    def test_clock_is_calculated_not_claimed(self):
        # Black Friday is a shortened US session. A time before the story cannot be the market response.
        def point(stamp,session="intraday",value="-3.2",cutoff="2024-11-29T23:00:00Z"):
            p = routing.MarketPoint(ref="S1",symbol="XYZ",as_of=stamp,session=session,
                                    value=value,metric="change_pct")
            return routing.market_observation(p,"2024-11-29T17:00:00Z",cutoff,
                        {"S1":dict(excerpt="XYZ down 3.2% from the previous close",kind="market")},["XYZ"])
        early = point("2024-11-29T11:30:00-05:00")
        self.assertEqual(early["relative"],"before")
        self.assertIn("11:30",early["label"])
        self.assertIn("盘中",early["label"])
        close = point("2024-11-29","close")
        self.assertEqual(close["relative"],"after")
        self.assertIn("13:00",close["label"])
        self.assertEqual(point("2024-11-29T13:20:00-05:00","after_hours")["relative"],"after")
        for args in [("2024-11-29T16:30:00Z","close"), ("2024-11-29T17:12:00",),
                     ("2024-11-29T20:00:00Z",), ("2024-11-28","close"),
                     ("2024-11-29","close","-3.2","2024-11-29T17:59:59Z"),("2024-11-29","close","-5")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                point(*args)

    def test_a_second_untimed_copy_of_a_price_move_is_rejected(self):
        quote = routing.MarketPoint(ref="S1",symbol="XYZ",as_of="2024-02-05T13:10:00-05:00",
                                    session="intraday",metric="change_pct",value="-2.70")
        market = routing.MarketCheck(finding="波动早于报道。",refs=["S1"],quotes=[quote])
        checks = routing.ReviewChecks.model_construct(market=market)
        finding = routing.Finding.model_construct(affected=["XYZ"],bearish="全天跌了2.7%。")
        batch = routing.NewsReview.model_construct(checks=checks,findings=[finding])
        context = dict(items=[dict(published_at="2024-02-05T19:00:00Z")],cutoff="2024-02-05T22:00:00Z")
        args = (batch,context,dict(S1=dict(kind="market",excerpt="XYZ -2.7% 13:10 ET")),
                dict(comparison=dict(refs=[])))
        with self.assertRaisesRegex(ValueError,"repeat"):
            routing._review_evidence(*args)
        finding.bearish = "尚不能判断价格反应。"
        self.assertEqual(routing._review_evidence(*args)["market_observations"][0]["relative"],"before")
        for excerpt, value in [("XYZ −2.70% 13:10 ET", "+2.7"), ("XYZ +2.70% 13:10 ET", "-2.7")]:
            with self.subTest(excerpt=excerpt), self.assertRaisesRegex(ValueError,"direction"):
                routing.market_observation(quote.model_copy(update=dict(value=value)),None,context["cutoff"],
                                           dict(S1=dict(kind="market",excerpt=excerpt)),["XYZ"])

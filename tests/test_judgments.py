"""A triage report can challenge a prior public finding, never modify a user's instructions."""
import json
import unittest
from contextlib import closing
from unittest.mock import patch

from stockinsight import agent_tasks, assistant_mcp, continuity, db, evidence, judgments
from stockinsight import monitor_feeds, monitor_stream, research, reviews, routing, universe, watch_sources


CIK = "0001045810"


class CompanyQuestions(unittest.TestCase):
    def setUp(self):
        self.c = self.enterContext(closing(db.connect(":memory:")))
        self.stamp = db.instant("2026-09-10T14:00:00Z")
        for module in ("research","reviews","universe","agent_tasks","judgments","assistant_mcp","evidence","continuity"):
            self.enterContext(patch("stockinsight."+module+".now",side_effect=lambda:self.stamp))
        universe.import_snapshot(self.c,b"ticker\nNVDA\nUNKNOWN",complete=True)
        with db.write(self.c):
            watch_sources._apply_directory(self.c,[("NVDA","NASDAQ","STK","Nvidia")],"nasdaq")
            watch_sources._apply_directory(self.c,[("NASDAQ","NVDA",CIK,"Nvidia")],"sec")
        self.ids = {s["ticker"]:s["id"] for s in universe.active_instruments(self.c)}

    def rpc(self, role, name, **args):
        reply = assistant_mcp.rpc(self.c,"tools/call",dict(name=name,arguments=args), role=role)
        self.assertFalse(reply["isError"],reply)
        return json.loads(reply["content"][0]["text"])

    def test_intent_is_explicit_versioned_and_does_not_follow_ticker_reuse(self):
        target = self.ids["NVDA"]
        intent = dict(reason="Cloud",indicator="Bookings",invalidation="Cancellations")
        got = self.rpc("main","set_watch_intent",instrument_id=target,revision=0,intent=intent)
        self.assertEqual(got["revision"],1)
        self.assertEqual(judgments.task_context(self.c,[dict(source_symbols=["NVDA"])],self.stamp)[0]["intent"],got)
        for version, update in [(0,intent),(True,intent),(1,{}),(1,dict(intent,clear=True))]:
            with self.assertRaises(ValueError):
                judgments.set_intent(self.c,target,version,update)
        item = dict(source_symbols=["NVDA"],structured=dict(issuer_cik="0000000999"))
        self.assertEqual(judgments.task_context(self.c,[item],self.stamp),[])
        self.c.execute("UPDATE instruments SET cik='0000000999' WHERE id=?",(target,))
        self.assertTrue(judgments.company(self.c,target)["intent"]["binding_changed"])
        self.assertEqual(judgments.set_intent(self.c,target,1,dict(clear=True)),dict(revision=2))
        self.assertEqual(judgments.following(self.c)[self.ids["UNKNOWN"]]["coverage"],"unresolved")
        with self.assertRaises(ValueError):
            judgments.company(self.c,"missing")

    def test_accepted_case_to_frozen_triage_and_manual_trial_exclusion(self):
        target = self.ids["NVDA"]
        ref = evidence.capture(self.c,issuer_cik=CIK,source_url="https://example.org/q1",title="Q1",raw=b"Q1",
                               passages=[dict(text="Company statement",locator="Note 1")])["passage_ids"][0]
        job = research.ask(self.c,"Check supply",instrument_id=target,claim_type="operating_mechanism")["job_id"]
        token = "one-research-secret"
        research.claim(self.c,job,token)
        research.preflight(self.c,job,token,dict(claim_type="operating_mechanism",competing_explanation="Cycle",falsifier="Orders"))
        research.read(self.c,job,token,ref)
        research.accept(self.c,job,token,[ref],[],"Holding up","Cycle","Q2")
        self.assertEqual(judgments.task_context(self.c,[dict(source_symbols=["NVDA"])],agent_tasks.shift(self.stamp,-1)),[])
        self.stamp = agent_tasks.shift(self.stamp,120)
        item = dict(form="10-Q",external_id="0001045810-26-000002",title="Q2",text="New filing",published_at=self.stamp)
        with db.write(self.c):
            monitor_stream.record(self.c,monitor_feeds.source_for_issuer(CIK),item,b"q2",self.stamp,universe.active_instruments(self.c))
        routing.maintain(self.c,self.stamp)
        task = agent_tasks.claim(self.c,"public")
        lease = {k:task[k] for k in ("task_id","lease")}
        ctx = self.rpc("worker","task_context",**lease)
        self.assertEqual(ctx["company_questions"][0]["prior"][0]["job_id"],job)
        change = dict(prior_job=job,change="challenges",reason="Orders declined")
        fact = ctx["items"][0]
        result = dict(members=[fact["member"]],tier=1,category="filing",headline="Q2",
                      transmission="Check new business",affected=["NVDA"],bullish="Capacity",bearish="Cost",
                      uncertainty="One quarter",next_check="Q3",passage_ids=[fact["passages"][0]["id"]])
        for symbols, changes in [([], [change]),(["NVDA"],[change,change]),(["NVDA"],[dict(change,prior_job="other")])]:
            finding = dict(result,affected=symbols,reassessments=changes)
            with self.assertRaises(ValueError):
                agent_tasks.submit(self.c,"public",**lease,result=dict(findings=[finding]),apply=routing.apply)
        self.rpc("worker","submit_task",**lease,result=dict(findings=[dict(result,reassessments=[change])]))
        profile = self.rpc("main","company_brief",instrument_id=target)
        self.assertEqual(profile["state"],"now")
        self.assertEqual(profile["judgments"][0]["updates"][0]["change"],"challenges")
        self.assertEqual(profile["intent"],{"revision":0})
        start = agent_tasks.shift(self.stamp,-300)
        self.assertEqual(continuity._natural(self.c,start,self.stamp)["reports"],1)
        continuity.assist(self.c,task["task_id"])
        counts = continuity._natural(self.c,start,self.stamp)
        self.assertEqual((counts["assisted_reports"],counts["reports"]),(1,0))

    def test_exact_name_recalls_prior_question_without_asserting_ticker(self):
        listings = universe.active_instruments(self.c)
        nv = next(r for r in listings if r["ticker"]=="NVDA")
        firm = dict(nv,issuer_name="NVIDIA Corp.")
        self.assertEqual(judgments.name_candidates([firm],"ngNvidia and NvidiaX"),[])
        self.assertEqual(judgments.name_candidates([firm,dict(firm,cik="0000000088")],"Nvidia"),[])
        self.assertEqual(judgments.name_candidates([dict(firm,identity_conflict=True)],"Nvidia"),[])
        judgments.set_intent(self.c,nv["id"],0,dict(indicator="Orders"))
        source = monitor_feeds.SOURCES["cnbc"]
        item = dict(external_id="x",title="Nvidia’s results",text="NVIDIA issued new results.",published_at=self.stamp)
        with db.write(self.c):
            monitor_stream.record(self.c,source,item,b"news",self.stamp,listings)
        row = self.c.execute("SELECT * FROM event_versions").fetchone()
        self.assertEqual((row["admission_reason"],row["lane"]),("issuer_name","batch"))
        ctx = routing._triage_context(self.c,[row],self.stamp,None)
        self.assertEqual(ctx["items"][0]["source_symbols"],[])
        self.assertIsNone(ctx["items"][0]["structured"])
        self.assertEqual(ctx["company_questions"][0]["intent"]["indicator"],"Orders")

    def test_fact_check_keeps_disputed_statement_separate_through_review(self):
        target = self.ids["NVDA"]
        ref, = evidence.capture(self.c, issuer_cik=CIK, source_url="https://example.org/terms", title="Terms",
                                raw=b"Draft only", passages=[dict(text="Draft only", locator="1")])["passage_ids"]
        first = research.ask(self.c, "Is the order final?", instrument_id=target, claim_type="fact_check")
        plan = dict(claim_type="fact_check", competing_explanation="Only a draft", falsifier="Final order")
        check = dict(verdict="contradicted", passage_id=ref, quote="Draft only", statement="Order signed")
        def submit(checks, *, review=False):
            task = agent_tasks.claim(self.c, "public")
            lease = {k:task[k] for k in ("task_id", "lease")}
            if review:
                prior = self.rpc("worker", "task_context", **lease)["review"]["prior_finding"]
                self.assertNotIn("fact_checks", prior)
            self.rpc("worker", "plan_research", **lease, plan=plan)
            if review:
                prior = self.rpc("worker", "task_context", **lease)["review"]["prior_finding"]
                self.assertEqual(prior["fact_checks"], [check])
            self.rpc("worker", "read_evidence", **lease, passage_id=ref)
            self.rpc("worker", "submit_task", **lease,
                     result=dict(checks=checks, alternative="Draft", next_check="Read contract"))

        submit([check])
        news = [dict(source_symbols=["NVDA"])]
        item, = judgments.task_context(self.c, news, self.stamp)[0]["prior"]
        self.assertEqual(item["fact_checks"], [check])
        self.assertNotIn(check["statement"], item["judgment"])
        due = agent_tasks.shift(self.stamp, 3600)
        reviews.confirm(self.c, first["job_id"], dict(kind="deadline", due_at=due,
                        method_version="v1", invalidation="Signed"))
        self.stamp = due
        with db.write(self.c):
            reviews.expire(self.c, due)
        checks = [check, dict(check, verdict="insufficient", statement="x" * 3000)]
        submit(checks, review=True)
        self.assertEqual(judgments.company(self.c, target)["judgments"][0]["fact_checks"], checks)
        self.assertEqual(judgments.task_context(self.c, news, self.stamp)[0]["prior"][0]["fact_checks_omitted"], 2)
        report, = self.c.execute("SELECT id FROM analysis_reports WHERE kind='research_review'").fetchone()
        body = routing.report(self.c, report)
        self.assertEqual(body["prior_job"], first["job_id"])
        self.assertEqual(body["fact_checks"], checks)
        self.assertNotIn(check["statement"], body["impact"])

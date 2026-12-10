"""Public entry points replay the R09 filings and normalized R16 price paths in an isolated desk."""

import json
import os
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import agent_tasks, assistant_mcp, db, evidence, monitor_feeds, monitor_stream, public_sources
from stockinsight import research, reviews, routing, stress, universe, watch_sources
from stockinsight.web import application


CIK = "0001045810"
METRIC = "PurchaseObligationInventoryPurchaseAndSupplyAgreements"
ANNUAL = ("0001045810-25-000023", "10-K", "2025-01-26", "2025-02-26T21:48:33Z", "30.8", "f-1010")
QUARTER = ("0001045810-25-000116", "10-Q", "2025-04-27", "2025-05-28T20:32:57Z", "29.8", "f-678")
SENSITIVITY = dict(decline_pct=40, gross_exposure_pct=180, reduced_exposure_pct=110, cash_reserve_pct=20,
                   maintenance_pct=30, annual_interest_pct=0, put_strike=90, put_premium=4, expiry_day=2)
OPERATING = dict(claim_type="operating_mechanism", competing_explanation="A product-specific restriction.",
                 falsifier="Check whether the next note reports an actual provision and for which product.")
STRESS = dict(claim_type="stress_scenario", competing_explanation="Put settlement may come after a shortfall.",
              falsifier="Change the assumed expiry or collateral treatment.", stress_inputs=SENSITIVITY)


def index(rows, issuer=CIK):
    recent = dict(accessionNumber=[], form=[], filingDate=[], acceptanceDateTime=[], primaryDocument=[])
    for acc, form, period, published, _, _ in rows:
        for key, value in zip(recent, (acc, form, published[:10], published, "nvda-" + period.replace("-", "") + ".htm")):
            recent[key].append(value)
    return json.dumps(dict(cik=int(issuer), name="NVIDIA" if issuer==CIK else "Other", filings=dict(recent=recent))).encode()


def excerpt(row):
    # Minimal test XHTML carrying the real tag, amount, locator, period and issuer. Text is an excerpt.
    _, form, period, _, value, ident = row
    h20 = "<p>H20 product orders: $2.6 billion. H20 product inventory: $1.9 billion. H20 charge: $4.5 billion.</p>" if form == "10-Q" else ""
    return f'''<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:nvda="http://www.nvidia.com/{period}"
        xmlns:x="http://www.xbrl.org/2003/instance" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
        <body><ix:header><x:context id="balance"><x:entity><x:identifier scheme="http://www.sec.gov/CIK">{CIK}</x:identifier>
        </x:entity><x:period><x:instant>{period}</x:instant></x:period></x:context>
        <x:unit id="usd"><x:measure>iso4217:USD</x:measure></x:unit></ix:header>
        <ix:nonNumeric name="dei:EntityCentralIndexKey">{CIK}</ix:nonNumeric>
        <ix:nonNumeric name="dei:DocumentType">{form}</ix:nonNumeric><p>inventory purchase and long-term supply and
        capacity obligations totaling $<ix:nonFraction unitRef="usd" contextRef="balance" name="nvda:{METRIC}"
        scale="9" id="{ident}">{value}</ix:nonFraction> billion</p>
        <p>in certain instances, these agreements are cancellable</p>{h20}</body></html>'''.encode()


class ReviewLoop(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = self.directory / "desk.sqlite3"
        self.conn = self.enterContext(closing(db.connect(path)))
        self.clock = db.instant("2025-02-27T12:00:00Z")
        for module in ("research","reviews","agent_tasks","public_sources","external_tools","universe","evidence"):
            self.enterContext(patch("stockinsight." + module + ".now", side_effect=lambda:self.clock))
        self.client = TestClient(application(path, 8765, "sample", csrf="form"), base_url="http://127.0.0.1:8765")
        self.addCleanup(self.client.close)
        self.client.auth = ("research","sample")
        self.client.headers["origin"] = "http://127.0.0.1:8765"
        self.source = monitor_feeds.source_for_issuer(CIK)

    def rpc(self, role, name, error=False, **args):
        response = assistant_mcp.rpc(self.conn, "tools/call", dict(name=name, arguments=args), role=role)
        self.assertEqual(response["isError"], error, response)
        if not error:
            return json.loads(response["content"][0]["text"])

    def worker(self, name, **args):
        return self.rpc("worker", name, **self.lease, **args)

    def plan(self, job, plan):
        claimed = self.rpc("worker", "claim_task")
        self.assertEqual(claimed["task_id"], job)
        self.lease = {k:claimed[k] for k in ("task_id","lease")}
        return self.worker("plan_research", plan=plan)

    def submit(self, refs, hypothesis, calc=None):
        return self.worker("submit_task", result=dict(passage_ids=refs, calculation_ids=[calc] if calc else [],
                           hypothesis=hypothesis, alternative=OPERATING["competing_explanation"],
                           next_check=OPERATING["falsifier"]))

    def fetch(self, url, **kwargs):
        if url == self.source.url:
            return index([ANNUAL, QUARTER])
        row = next(r for r in (ANNUAL, QUARTER) if r[0].replace("-", "") in url)
        return excerpt(row)

    def test_r09_two_filings_full_case(self):
        self.enterContext(patch.object(watch_sources, "get_bytes", side_effect=self.fetch))
        universe.import_snapshot(self.conn, b"ticker\nNVDA", complete=True)
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn,[("NVDA","NASDAQ","STK","NVIDIA")],"nasdaq")
            watch_sources._apply_directory(self.conn,[("NASDAQ","NVDA",CIK,"NVIDIA")],"sec")
        question = "如果需求放缓，英伟达的采购和产能承诺会怎样？"
        first = self.rpc("main", "ask_research", question=question, request_key="r09", issuer_cik=CIK,
                         claim_type="operating_mechanism")
        self.plan(first["job_id"], OPERATING)
        self.clock = agent_tasks.shift(self.clock, 5)
        self.worker("capture_public", provider="sec_filing")
        self.assertEqual(self.worker("list_evidence"), [])
        self.worker("submit_task", result=dict(reason="Original arrived after cutoff.",next_check="Read new receipt."))
        case_id = first["case_id"]
        base = self.rpc("main", "request_followup", case_id=case_id, question=question, request_key="annual")
        self.plan(base["job_id"], OPERATING)
        number = self.worker("list_evidence",query=METRIC)[0]["id"]
        self.worker("read_evidence", passage_id=number)
        terms = self.worker("list_evidence",query="these agreements are cancellable")[0]["id"]
        self.worker("read_evidence", passage_id=terms)
        self.submit([number,terms], "部分协议在正式下单前可调整，承诺余额并不衡量已实现损失。")
        url = "/research/jobs/" + base["job_id"] + "/reviews/confirm"
        condition = dict(kind="periodic_filing", due_at="2025-07-01T00:00:00Z", method_version="notes/v1",
                         invalidation="披露口径变更或不再单列承诺。")
        self.rpc("worker", "confirm_review", True, job_id=base["job_id"], condition=condition)
        response = self.client.post(url, data={"csrf":"form", **condition})
        self.assertIn("监控中", response.text)
        self.assertIn("notes/v1", response.text)
        self.assertEqual(reviews.confirm(self.conn,base["job_id"],condition)["state"],"active")
        with self.assertRaisesRegex(ValueError, "new edition"):
            reviews.confirm(self.conn,base["job_id"],condition | {"method_version":"v2"})
        self.clock = db.instant("2025-05-29T12:00:00Z")
        raw = index([QUARTER,ANNUAL])
        items = monitor_feeds.parse(self.source, raw)
        with db.write(self.conn):
            for item in [*reversed(items), *items]:
                monitor_stream.record(self.conn,self.source,item,raw,self.clock,[],baseline=True)
        rule, = self.rpc("main","read_case",case_id=case_id)["review_conditions"]
        run, = rule["runs"]
        self.assertEqual(run["trigger_key"], QUARTER[0])
        self.plan(run["job_id"], OPERATING)
        review = self.worker("task_context")["review"]
        self.assertEqual(review["prior_finding"]["passage_ids"],[number,terms])
        self.assertEqual(review["original_question"],question)
        self.assertEqual(self.worker("list_research_tools",query="sec_filing")["tools"][0]["references"],[QUARTER[0]])
        self.clock = agent_tasks.shift(self.clock, 5)
        acquired = self.worker("capture_public", provider="sec_filing")
        follow = acquired["evidence_job"]
        self.worker("submit_task", result=dict(reason="The new SEC body postdates this index receipt.",
                                               next_check="Read the evidence edition."))
        self.plan(follow, OPERATING)
        new = self.worker("list_evidence",query=METRIC)
        ref = next(r["id"] for r in new if r["locator"] == "#" + QUARTER[-1])
        comparison = self.worker("compare_financials",current=ref,baseline=number)
        self.assertEqual(comparison["difference"], "-1000000000")
        self.assertEqual(comparison["percent_change"], "-3.2468")
        clause = next(r["id"] for r in self.worker("list_evidence",query="these agreements are cancellable")
                      if QUARTER[0].replace("-", "") in r["source_url"])
        self.worker("read_evidence", passage_id=clause)
        h20 = self.worker("list_evidence",query="H20 product orders")[0]
        disclosed = self.worker("read_evidence", passage_id=h20["id"])
        self.assertIn("$2.6",disclosed["text"])
        self.assertIn("$4.5",disclosed["text"])
        self.submit(list(dict.fromkeys([ref,number,clause,h20["id"]])),
                    "承诺余额下降 10 亿美元。H20 的 45 亿美元费用中，26 亿美元来自产品采购义务；"
                    "披露支持产品层面的风险，整体需求放缓仍缺直接证据。",comparison["receipt"])
        self.rpc("main","calibrate_review",job_id=run["job_id"],outcome="useful",reason="新一期确认余额和条款。")
        main = self.rpc("main","read_case",case_id=case_id)
        self.assertEqual(self.client.get("/api/v1/research/cases/"+case_id).json(),main)
        self.assertEqual(main["jobs"][-1]["result"]["conclusion_level"],"candidate")
        self.assertEqual(main["review_conditions"][0]["runs"][0]["outcome"],"useful")
        self.assertIn("有效复查",self.client.get("/research/cases/"+case_id).text)
        due, = self.conn.execute("SELECT due_at FROM analysis_reports WHERE kind='research_review'").fetchone()
        routing.maintain(self.conn,at=due)
        inbox = self.rpc("main","list_reports",after="0")
        digest = self.rpc("main","get_alert",alert_id=inbox["items"][-1]["alert_id"])
        updated, = [r for r in digest["items"] if r.get("case_id") == case_id]
        self.assertEqual(updated["job_id"],follow)
        self.assertTrue(updated["sources"])

    def scenario(self):
        response = self.client.post("/api/v1/research",json=dict(question="下跌时能否避免被迫卖出？",
                                    claim_type="stress_scenario",request_key="r16"))
        job = response.json()
        plan = self.plan(job["job_id"],STRESS)
        self.assertEqual(plan["ceiling"],"scenario_only")
        self.worker("submit_task",error=True,result=dict(**{"conclusion_level":"candidate"},alternative="a",next_check="b"))
        self.worker("submit_task",result=dict(alternative="实际抵押规则可能不同。",next_check="到期复查保护空档。"))
        return job

    def test_r16_deadline_restart_and_surfaces(self):
        job = self.scenario()
        spec = dict(kind="deadline",due_at="2025-03-01T12:00:00Z",method_version=stress.METHOD,
                    invalidation="抵押或结算规则变化")
        self.rpc("main","confirm_review",job_id=job["job_id"],condition=spec)
        self.clock = db.instant(spec["due_at"])
        with closing(db.connect(self.directory/"desk.sqlite3")) as restarted, patch.object(
                monitor_stream,"_sources",return_value=({},[])), patch.object(watch_sources,"sources",return_value=[]):
            for _ in range(2):
                self.assertIsNone(monitor_stream.tick(restarted,at=self.clock))
        rule, = reviews.records(self.conn,job["case_id"])
        run, = rule["runs"]
        self.assertEqual((rule["state"],run["trigger_key"]),("expired","deadline"))
        due = self.plan(run["job_id"],STRESS | {"stress_inputs":SENSITIVITY | {"expiry_day":1}})
        self.assertEqual(self.worker("task_context")["review"]["prior_finding"]["conclusion_level"],"scenario_only")
        self.assertIsNone(due["projection"]["paths"]["gap"]["protective_put"]["first_shortfall_day"])
        self.worker("submit_task",result=dict(alternative="实际无法按这一价格结算。",next_check="核查结算顺序。"))
        self.assertIn("期末净值",self.client.get("/research/cases/"+job["case_id"]).text)

    def filing_condition(self):
        universe.import_snapshot(self.conn,b"ticker\nNVDA",complete=True)
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn,[("NVDA","NASDAQ","STK","NVIDIA")],"nasdaq")
            watch_sources._apply_directory(self.conn,[("NASDAQ","NVDA",CIK,"NVIDIA")],"sec")
        old = evidence.capture(self.conn, source_url="https://example.org/annual", title="Prior note",
            origin="sec_filing", issuer_cik=CIK, received_at=self.clock, raw=b"antecedent", passages=[
                dict(locator="note", text="Original note")])["passage_ids"][0]
        listing = universe.active_instruments(self.conn)[0]["id"]
        job = self.client.post("/api/v1/research",json=dict(question="Review the next note",instrument_id=listing,
                               claim_type="operating_mechanism",request_key="operating")).json()
        self.plan(job["job_id"],OPERATING)
        self.worker("read_evidence",passage_id=old)
        self.submit([old],"Review outstanding obligations.")
        due = agent_tasks.shift(self.clock, 3600)
        reviews.confirm(self.conn,job["job_id"],dict(kind="periodic_filing", due_at=due,method_version="v1",
                        invalidation="The note no longer discloses comparable obligations."))
        return job,due

    def new_filing(self, number, *, cik=CIK, form="10-Q"):
        self.clock = agent_tasks.shift(self.clock, 10)
        acc = f"0001045810-25-{number:06d}"
        raw = index([(acc,form,"2025-01-26",self.clock,"0","id")], issuer=cik)
        source = monitor_feeds.source_for_issuer(cik)
        item, = monitor_feeds.parse(source,raw)
        if form in ("10-Q","10-K"):
            evidence.capture(self.conn,source_url=item["url"],issuer_cik=cik,origin="sec_filing",raw=b"same facts",
                             received_at=self.clock,title="Original report",passages=[dict(locator="note",text="No change")])
        with db.write(self.conn):
            monitor_stream.record(self.conn,source,item,raw,self.clock,[])
        return acc

    def test_calibration_stops_future_filing_and_deadline_work(self):
        job, due = self.filing_condition()
        self.new_filing(101, form="8-K")
        self.new_filing(102, cik="0000000001")
        self.assertEqual(reviews.records(self.conn,job["case_id"])[0]["runs"],[])
        for idx in (103,104):
            acc = self.new_filing(idx)
            rule, = reviews.records(self.conn,job["case_id"])
            run = rule["runs"][-1]
            self.plan(run["job_id"],OPERATING)
            if idx == 104:
                self.assertEqual(self.worker("task_context")["review"]["prior_calibrations"][0]["outcome"],"false_alarm")
            ref = next(r["id"] for r in self.worker("list_evidence",query="No change")
                       if acc.replace("-","") in r["source_url"])
            self.worker("read_evidence",passage_id=ref)
            self.submit([ref],"The comparable disclosure did not change.")
            args = dict(job_id=run["job_id"],outcome="false_alarm",reason="本期披露与条件无关。")
            for _ in range(2):
                self.rpc("main","calibrate_review",**args)
            self.rpc("main","calibrate_review",True,**(args | {"outcome":"useful"}))
        self.new_filing(105)
        self.clock = due
        with db.write(self.conn):
            reviews.expire(self.conn,due)
        rule, = reviews.records(self.conn,job["case_id"])
        self.assertEqual((rule["state"],len(rule["runs"])),("stopped",2))
        self.assertIn("两次",rule["stop_reason"])

    def test_premise_invalidation_and_manual_stop(self):
        job, _ = self.filing_condition()
        acc = self.new_filing(110)
        run, = reviews.records(self.conn,job["case_id"])[0]["runs"]
        self.rpc("main","calibrate_review",True,job_id=run["job_id"],outcome="invalidated",reason="Too early")
        self.plan(run["job_id"],OPERATING)
        ref = next(r["id"] for r in self.worker("list_evidence") if acc.replace("-","") in r["source_url"])
        self.worker("read_evidence",passage_id=ref)
        self.submit([ref],"Definitions changed.")
        self.rpc("main","calibrate_review",job_id=run["job_id"],outcome="invalidated",reason="指标口径已变更。")
        self.assertEqual(reviews.records(self.conn,job["case_id"])[0]["stop_reason"],"指标口径已变更。")
        spec = dict(kind="deadline",due_at=agent_tasks.shift(self.clock, 60),method_version="v2",invalidation="manual")
        self.rpc("main","confirm_review",job_id=run["job_id"],condition=spec)
        self.assertEqual(self.rpc("main","stop_review",job_id=run["job_id"],reason="不再跟踪。")["state"],"stopped")

    def test_due_without_fresh_evidence_retains_gap(self):
        job,due = self.filing_condition()
        self.clock = due
        with db.write(self.conn):
            reviews.expire(self.conn,due)
        run, = reviews.records(self.conn,job["case_id"])[0]["runs"]
        self.plan(run["job_id"],OPERATING)
        self.worker("submit_task",result=dict(reason="No new filing was received.",next_check="Verify coverage."))
        self.rpc("main","calibrate_review",True,job_id=run["job_id"],outcome="false_alarm",reason="No data")
        self.rpc("main","calibrate_review",job_id=run["job_id"],outcome="inconclusive",reason="新附注缺失。")
        self.assertEqual(research.case(self.conn,job["case_id"])["jobs"][-1]["result"]["gap_code"],"no_new_evidence")

    def test_confirmed_filing_scope_outlives_membership_and_reports_missing_provider(self):
        job, _ = self.filing_condition()
        replacement = universe.import_snapshot(self.conn,b"ticker\nOTHER",complete=True)
        universe.accept_candidate(self.conn,replacement["id"])
        with patch.dict(os.environ, {"STOCKINSIGHT_SEC_CONTACT":""}):
            plan,_ = monitor_stream.source_plan(self.conn)
            self.assertNotIn(self.source.id,plan.sources)
            self.assertIn(self.source.id, {g["source_id"] for g in plan.gaps})
        with patch.dict(os.environ, {"STOCKINSIGHT_SEC_CONTACT":"test@example.org"}):
            plan,listings = monitor_stream.source_plan(self.conn)
            self.assertFalse(any(r["cik"] == CIK for r in listings))
            self.assertIn(self.source.id,plan.sources)
            reviews.stop(self.conn,job["job_id"],"Finished.")
            self.assertNotIn(self.source.id,monitor_stream.source_plan(self.conn)[0].sources)

    def test_delayed_capture_selects_the_trigger_even_if_a_newer_filing_is_available(self):
        self.clock = db.instant("2025-06-01T12:00:00Z")
        with patch.object(watch_sources,"get_bytes",side_effect=self.fetch):
            result = public_sources.filing(CIK,self.clock,ANNUAL[0])
            self.assertIn(ANNUAL[0].replace("-",""), result["source_url"])
            with self.assertRaises(public_sources.CoverageGap):
                public_sources.filing(CIK,self.clock,"0001045810-24-000001")


class Calculations(unittest.TestCase):
    def test_path_shortfall_and_expiry(self):
        result = stress.calculate(stress.StressInputs(**SENSITIVITY))["paths"]
        gap = result["gap"]
        self.assertEqual(gap["cash"]["terminal_equity"],"68.0000")
        self.assertEqual(gap["reduced"]["terminal_equity"],"56.0000")
        self.assertEqual(gap["leveraged"]["days"][-1]["shortfall"],"4.4000")
        self.assertEqual(gap["protective_put"]["first_shortfall_day"],1)
        self.assertIsNone(gap["protective_put"]["terminal_equity"])
        self.assertEqual(result["gradual"]["protective_put"]["days"][-1]["put_status"],"expired")
        self.assertEqual(result["recovery"]["cash"]["terminal_equity"],"108.0000")
        financing = stress.StressInputs(**(SENSITIVITY | {"annual_interest_pct":10}))
        financed = stress.calculate(financing)["paths"]["gap"]["reduced"]
        self.assertLess(Decimal(financed["terminal_equity"]),Decimal("56"))
        for changes in ({"gross_exposure_pct":True},{"put_premium":99},{"expiry_day":5},{"decline_pct":100}):
            with self.assertRaises(ValueError):
                stress.StressInputs(**(SENSITIVITY | changes))

    def test_unsupported_balances_keep_text_and_no_fabricated_number(self):
        raw = excerpt(QUARTER)
        for bad in (raw.replace(b"</x:entity>",b"<x:segment/></x:entity>"),
                    raw.replace(b"iso4217:USD",b"iso4217:EUR"),raw.replace(b"29.8",b"29,8"),
                    raw.replace(b'0001045810</x:identifier>',b'0000000001</x:identifier>'),
                    raw.replace(b"</body>",b'<ix:nonFraction unitRef="usd" contextRef="balance" '
                        b'name="nvda:PurchaseObligationInventoryPurchaseAndSupplyAgreements" id="conflict">7</ix:nonFraction></body>')):
            self.assertEqual(public_sources._balance_passages(bad,CIK,QUARTER[3],100),[])

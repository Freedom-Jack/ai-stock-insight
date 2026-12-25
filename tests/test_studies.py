import hashlib
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import agent_tasks,assistant_mcp,db,evidence,event_studies,filing_studies,monitor_feeds
from stockinsight import public_sources,research,research_queries,reviews,studies,universe,watch_sources

CIK = "0001045810"
DESIGN = dict(name="Compare commitments",version="v1",universe="Two adjacent quarters",
              data_requirements="Periodic and interim disclosures",benchmark="Prior quarter",
              procedure="Compare balances and maturities",horizon="Quarter",decision_rule="Check provisions",
              applicability="Same units and buckets",calculator="maturities.v1")
PLAN = dict(claim_type="operating_mechanism",competing_explanation="Advance purchasing",
            falsifier="Contract cancellation",method=DESIGN)
DATES = ["2025-05-31","2025-08-31","2025-08-31"]


def maturity(period,values):
    month = "May" if period==0 else "August"
    return f"Commitments as of {month} 1, 2025, were as follows: Remainder of 2025 2026 2027 and thereafter Total (In billions) Supply " + " ".join("$ "+str(n) for n in values)


class Studies(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.c = self.enterContext(closing(db.connect(self.directory/"studies.sqlite3")))
        self.now = db.instant("2025-10-01T12:00:00Z")
        for mod in ("research","studies","universe","evidence","agent_tasks","reviews"):
            self.enterContext(patch("stockinsight."+mod+".now",side_effect=lambda:self.now))
        universe.import_snapshot(self.c,b"ticker\nNVDA\nMSFT",complete=True)
        with db.write(self.c):
            watch_sources._apply_directory(self.c,[("NVDA","NASDAQ","STK","Nvidia"),("MSFT","NASDAQ","STK","Microsoft")],"nasdaq")
            watch_sources._apply_directory(self.c,[("NASDAQ","NVDA",CIK,"Nvidia"),("NASDAQ","MSFT","0000789019","Microsoft")],"sec")
        self.ids = {s["ticker"]:s["id"] for s in universe.active_instruments(self.c)}

    def issue(self,i,values):
        text = maturity(i,values)
        published = DATES[i]+("T22:00:00Z" if i!=2 else "T21:00:00Z")
        return evidence.capture(self.c,issuer_cik=CIK,source_url="https://example.org/"+str(i),
                 published_at=published,origin="sec_filing",retention="full",title="Report",raw=text.encode(),
                 passages=[dict(text=text,locator="p1")])["passage_ids"][0]

    def rpc(self,role,name,**args):
        result = assistant_mcp.rpc(self.c,"tools/call",dict(name=name,arguments=args),role=role)
        self.assertFalse(result["isError"],result)
        return json.loads(result["content"][0]["text"])

    def worker(self,name,**args):
        return self.rpc("worker",name,**self.lease,**args)

    def claim(self,job):
        info = self.rpc("worker","claim_task")
        self.assertEqual(info["task_id"],job)
        self.lease = {k:info[k] for k in ("task_id","lease")}

    def test_freeze_compute_reuse_and_no_cross_company_grant(self):
        before = self.issue(0,[5,10,20,35])
        after = self.issue(1,[4,12,22,38])
        early = self.issue(2,[4,12,22,38])
        inputs = dict(line="Supply",before=dict(schedule=before),after=dict(schedule=after),earlier_release=early)
        asked = research.ask(self.c,"What changed?",instrument_id=self.ids["NVDA"],
                             claim_type="operating_mechanism")
        self.claim(asked["job_id"])
        original = self.worker("plan_research",plan=PLAN)
        with self.assertRaises(ValueError):
            research.preflight(self.c,**self.lease,plan={k:v for k,v in PLAN.items() if k!="method"})
        result = self.worker("run_study",inputs=inputs)
        self.assertEqual(result,self.worker("run_study",inputs=inputs))
        self.assertEqual(result["delta_pct"],"8.5714")
        self.assertTrue(result["unchanged_since_earlier"])
        self.assertEqual(result["bucket_deltas"]["2026"],"2000")
        self.assertEqual(original["design_hash"],result["design_hash"])
        finding = dict(passage_ids=[before,after,early],calculation_ids=[],hypothesis="Already public",alternative="Costs",
                       next_check="Read terms",study_id=result["study_id"])
        for bad in [dict(study_id="fake"),dict(study_id=None),dict(passage_ids=[after]),dict(method_gap="maybe")]:
            with self.assertRaises(ValueError):
                agent_tasks.submit(self.c,"public",**self.lease,result=finding|bad,apply=research.apply)
        self.worker("submit_task",result=finding)
        source = self.rpc("main","list_methods")[0]
        self.assertEqual(source["method"],DESIGN)
        origin = research.case(self.c,asked["case_id"])["jobs"][0]
        self.assertEqual(origin["result"]["study"],result)
        with self.assertRaises(ValueError):
            reviews.confirm(self.c,source["job_id"],dict(kind="periodic_filing",method_version="v2",invalidation="changed",due_at="2026-01-01T12:00:00Z"))
        self.now = agent_tasks.shift(self.now,60)
        args = dict(instrument_id=self.ids["MSFT"],source_job=source["job_id"],request_key="copy",question="Transfer?")
        new = self.rpc("main","reuse_method",**args)
        self.assertEqual(new,self.rpc("main","reuse_method",**args))
        self.claim(new["job_id"])
        ctx = self.worker("task_context")
        self.assertEqual(ctx["required_plan"],PLAN)
        self.assertEqual(ctx["required_inputs"],dict(line=inputs["line"],provisions=False,earlier_release=True))
        self.assertNotIn("Already public",str(ctx))
        self.assertNotIn("public_keywords",ctx)
        with self.assertRaises(ValueError):
            research.preflight(self.c,**self.lease,plan=PLAN|dict(falsifier="other"))
        copied = self.worker("plan_research",plan=PLAN)
        self.assertEqual((copied["design_hash"],copied["cutoff"]),(source["design_hash"],self.now))
        self.assertEqual(self.worker("list_evidence"),[])
        with self.assertRaisesRegex(ValueError,"prior schedule"):
            research.run_study(self.c,**self.lease,inputs=dict(inputs,line="Other"))
        with self.assertRaises(ValueError):
            research.run_study(self.c,**self.lease,inputs=inputs)
        self.worker("submit_task",result=dict(reason="Nothing eligible",next_check="Wait"))
        self.assertFalse(research.case(self.c,new["case_id"])["review_conditions"])

    def test_non_reconciling_or_late_table_is_rejected(self):
        good = self.issue(0,[2,5,6,13])
        bad = self.issue(1,[4,5,6,14])
        self.claim(research.ask(self.c,"Change?",issuer_cik=CIK)["job_id"])
        self.worker("plan_research",plan=PLAN)
        late = self.issue(1,[4,5,6,15])
        for ref in (bad,late,good):
            with self.assertRaises(ValueError):
                research.run_study(self.c,**self.lease,inputs=dict(line="Supply",before=dict(schedule=good),after=dict(schedule=ref)))
        self.assertEqual(self.c.execute("SELECT count(*) FROM study_calculations").fetchone()[0],0)

    def test_ownership_requires_whole_index_and_keeps_missing(self):
        recent = dict(accessionNumber=["0001045810-25-00000"+str(i) for i in range(1,4)],
                      form=["4","4/A","4"],filingDate=["2025-09-02"]*3,
                      acceptanceDateTime=["2025-09-02T21:00:00Z"]*3,primaryDocument=["doc.xml"]*3)
        raw = json.dumps(dict(cik=CIK,name="Issuer",filings=dict(recent=recent))).encode()
        dates = dict(start_date="2025-09-02",end_date="2025-09-02")
        query = research_queries.Disclosures.model_validate(dict(form="4",**dates),context=dict(cutoff=self.now))
        index,rows = public_sources.disclosure_index(CIK,self.now,query,raw,self.now)
        ref = evidence.capture(self.c,**index,origin="sec_disclosures",retention="full")["passage_ids"][0]
        xml = f"""<ownershipDocument><documentType>4</documentType><issuer><issuerCik>{CIK}</issuerCik></issuer>
            <reportingOwner><reportingOwnerId><rptOwnerCik>99</rptOwnerCik></reportingOwnerId></reportingOwner>
            <aff10b5One>1</aff10b5One><nonDerivativeTable>"""+2*"""<nonDerivativeTransaction>
            <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
            <transactionAmounts><transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts>
            </nonDerivativeTransaction>"""+"</nonDerivativeTable></ownershipDocument>"
        full = public_sources.ownership_document(CIK,rows[0],xml.encode(),self.now)
        evidence.capture(self.c,**full,origin="sec_disclosures",retention="full")
        self.claim(research.ask(self.c,"Owners?",issuer_cik=CIK)["job_id"])
        plan = self.worker("plan_research",plan=PLAN|dict(method=DESIGN|dict(calculator="ownership.v1"),claim_type="event_study"))
        self.assertEqual(plan["available_inputs"],[dict(index=ref,**dates)])
        result = self.worker("run_study",inputs=dict(index=ref,**dates))
        self.assertIsNone(result["concentration"])
        self.assertEqual((result["codes"],result["single_owner_sellers"]),({"S":2},1))
        self.assertEqual((result["sample"]["eligible"],result["sample"]["observed"]),(3,1))
        self.assertEqual((len(result["amendments"]),len(result["missing"])),(1,1))
        with self.assertRaises(ValueError):
            research.run_study(self.c,**self.lease,inputs=dict(index=ref,**dates)|dict(end_date="2025-09-03"))
        done = result["submission_fields"]|dict(hypothesis="Incomplete count",alternative="Missing rows",next_check="Recheck")
        with self.assertRaisesRegex(ValueError,"study ran"):
            agent_tasks.submit(self.c,"public",**self.lease,result=done|dict(study_id=None,method_gap="Missing returns"),
                               apply=research.apply)
        with self.assertRaisesRegex(ValueError,"denominator"):
            agent_tasks.submit(self.c,"public",**self.lease,result=done|dict(sample=done["sample"]|dict(observed=3)),
                               apply=research.apply)
        historic = done|dict(preflight=plan,method_gap="Legacy gap",study_id=None)
        self.assertEqual(studies.unlinked(self.c,self.lease["task_id"],historic),result)
        self.assertIsNone(studies.unlinked(self.c,self.lease["task_id"],historic|dict(passage_ids=[ref])))
        self.worker("submit_task",result=done|dict(sample=None))
        linked = research._job(self.c,self.lease["task_id"])
        self.assertEqual(json.loads(linked["result"])["audit"]["sample"],result["sample"])
        path = self.directory/"documents"/hashlib.sha256(raw).hexdigest()
        path.write_bytes(b"bad")
        with self.assertRaises(ValueError):
            evidence.original(self.c,path.name)

    def test_existing_history_scoped_without_new_returns_or_cross_company_passages(self):
        from tests.test_event_studies import example
        event,days,calendar,prices,through=example()
        msft="0000789019"
        events=[dict(event,cik=code,ticker=ticker,accession=ticker,url="https://example.org/"+ticker)
                for code,ticker in [(CIK,"NVDA"),(msft,"MSFT")]]
        events.append(dict(events[1],accession="incomplete",estimate=event["estimate"]))
        del events[-1]["actual"]
        inputs=dict(format="reconstructed_earnings.v1",basis=event_studies.BASIS,from_day=days[0],
                    to_day=event["day"],market_url=event_studies.MARKET,market_sha256="a"*64,through=through,
                    prices=prices|dict(MSFT=prices["NVDA"]),filings=events,indices=dict(NVDA={},MSFT={}),calendar=calendar)
        with db.write(self.c):
            panel = event_studies._capture(self.c,inputs)["passage_ids"][0]
        origin=research.ask(self.c,"Entry timing",passage_ids=[panel])
        self.claim(origin["job_id"])
        plan=PLAN|dict(method=DESIGN|dict(calculator="delayed_entry.v1"),claim_type="market_timing")
        self.worker("plan_research",plan=plan)
        base=self.worker("run_study",inputs=dict(panel=panel))
        self.worker("submit_task",result=base["submission_fields"]|dict(hypothesis="Test",next_check="Time",alternative="Costs"))
        args = dict(instrument_id=self.ids["MSFT"],source_job=origin["job_id"],request_key="new",question="What about MSFT?")
        transfer=self.rpc("main","reuse_method",**args)
        self.assertEqual(self.rpc("main","reuse_method",**args),transfer)
        self.claim(transfer["job_id"])
        scoped=self.worker("task_context")["required_inputs"]
        self.assertNotEqual(scoped["panel"],panel)
        frozen=self.worker("plan_research",plan=plan)
        self.assertEqual(frozen["available_inputs"],[scoped])
        with self.assertRaises(ValueError):
            research.run_study(self.c,**self.lease,inputs=dict(panel=panel))
        retried=self.worker("run_study",inputs=scoped)
        self.assertEqual(retried["counts"],{"eps_gap":1,"observed":1})
        self.assertEqual(retried["source_sha256"],base["sources"][0]["version_hash"])
        subset=json.loads(evidence.original(self.c,retried["sources"][0]["version_hash"]))
        self.assertNotIn("NVDA",json.dumps(subset))
        self.assertEqual(set(subset["prices"]),{"MSFT","SPY"})
        self.assertEqual(retried["summary"],base["by_ticker"]["MSFT"])

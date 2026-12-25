"""A company question must retain both periods and cite every matched figure."""
from contextlib import closing
from datetime import date
import json
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from stockinsight import agent_tasks, db, evidence, fundamentals, judgments, monitor_feeds, monitor_stream
from stockinsight import operating, preferences, research, universe, watch_sources, workbench
from stockinsight.agent_tasks import shift
from tests.test_fundamentals import packet, ACC, CIK, FILED, STAMP


class Statement(TestCase):
    def setUp(self):
        self.stamp = STAMP
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.conn = self.enterContext(closing(db.connect(folder/"data.sqlite3")))
        for module in (agent_tasks,evidence,fundamentals,judgments,operating,research,universe,db):
            self.enterContext(patch.object(module,"now",side_effect=lambda:self.stamp))
        self.enterContext(patch.dict(os.environ,STOCKINSIGHT_SEC_CONTACT="example@example.org",
                  STOCKINSIGHT_ISSUER_FACTS="1",STOCKINSIGHT_OPERATING_REVIEW="1"))
        universe.import_snapshot(self.conn,b"ticker\nEX",complete=True)
        self.data = packet()
        self.tags = self.data["facts"]["us-gaap"]
        self.rows("Revenues",(300,200))
        self.rows("OperatingIncomeLoss",(60,30))
        self.rows("NetCashProvidedByUsedInOperatingActivities",(24,40))
        self.rows("PaymentsToAcquirePropertyPlantAndEquipment",(18,14))

    def rows(self,tag,values,month=4):
        selected = self.tags.setdefault(tag,{"units":{"USD":[]}})["units"]["USD"]
        selected.extend(dict(accn=ACC,form="10-Q",filed=FILED,start=f"{year}-{month:02d}-01",
                   end=f"{year}-12-31",val=amount) for year,amount in zip((2025,2024),values))

    def prepare(self,baseline=False):
        conn = self.conn
        with db.write(conn):
            watch_sources._apply_directory(conn,[("EX","NASDAQ","STK","Example")],"nasdaq")
            watch_sources._apply_directory(conn,[("NASDAQ","EX",CIK,"Example")],"sec")
            who, = universe.active_instruments(conn)
            self.key = who["id"]
            source = monitor_feeds.source_for_issuer(CIK)
            monitor_stream.record(conn,source,dict(title="10-Q · Example",form="10-Q",external_id=ACC,
                text="10-Q",published_at=shift(STAMP,-100),occurred_at=FILED),b"index",STAMP,[who],baseline=baseline)
        self.stamp = shift(STAMP,1)
        with patch.object(fundamentals,"_ending",return_value=date(2025,12,31)), \
                patch.object(watch_sources,"get_bytes",return_value=json.dumps(self.data).encode()) as fetch:
            self.assertTrue(fundamentals.refresh(conn))
            self.stamp = shift(STAMP,15)
            self.assertTrue(operating.refresh(conn,self.stamp))
            self.assertFalse(operating.refresh(conn,self.stamp,throttle=False))
            self.assertEqual(fetch.call_count,1)
        self.stamp = shift(STAMP,400)
        return fundamentals.read(conn,CIK,self.stamp)

    def test_review_requires_calculations_and_all_evidence(self):
        data = self.prepare()
        conn = self.conn
        self.assertNotIn("drivers",fundamentals.read(conn,CIK,shift(STAMP,12)))
        extra = data["drivers"]
        self.assertEqual(extra["cash_margin"]["change_pp"],"-12.00")
        self.assertEqual(extra["matching_margin"]["current_pct"],"20.00")
        self.assertEqual(extra["reinvestment"]["current_pct"],"75.00")
        focus = data["focus"]
        self.assertIn("走向不同",focus["topic"])
        for ident in focus["inputs"]:
            source = evidence.passage(conn,ident,cutoff=self.stamp)
            self.assertEqual(source["financial"]["duration"],"reported_cumulative")
            self.assertEqual(source["financial"]["period_start"][5:],"04-01")
        with self.assertRaises(ValueError):
            operating.investigate(conn,self.key,"another_document")
        original = operating.investigate(conn,self.key,extra["document_id"])
        self.assertEqual(original,operating.investigate(conn,self.key,extra["document_id"]))
        ident,key = original["job_id"],"fixed-account-check"
        research.claim(conn,ident,key)
        research.preflight(conn,ident,key,dict(claim_type="operating_mechanism",falsifier="next",
                                             competing_explanation="timing"))
        refs = focus["inputs"]
        for ref in refs:
            research.read(conn,ident,key,ref)
        result = dict(passage_ids=refs,calculation_ids=[],hypothesis="Different directions",
                      alternative="Timing",next_check="Payments")
        with self.assertRaisesRegex(ValueError,"every assigned"):
            agent_tasks.submit(conn,"public",ident,key,result,research.apply)
        for cur,prev in zip(refs[::2],refs[1::2]):
            result["calculation_ids"].append(research.compare(conn,ident,key,cur,prev)["receipt"])
        agent_tasks.submit(conn,"public",ident,key,result,research.apply)
        company = judgments.company(conn,self.key)
        values = {v["label"]:v for v in research.case(conn,original["case_id"])["jobs"][0]["result"]["derived"]}
        self.assertEqual(values["经营现金流占所列收入"]["change_pp"],"-12.00")
        self.assertEqual(values["营业利润占所列收入"]["current_pct"],"20.00")
        self.assertEqual(company["operating_review"]["id"],ident)
        self.assertEqual(company["question_count"],1)
        self.assertEqual(company["intent"],{"revision":0})
        self.assertEqual(workbench.daily_brief(conn)["latest_statement"]["job_id"],ident)

    def test_conflict_or_different_duration_never_uses_single_quarter_denominator(self):
        self.rows("Revenues",(321,200))
        self.rows("PaymentsToAcquirePropertyPlantAndEquipment",(18,12))
        self.tags["OperatingIncomeLoss"]["units"]["USD"][-1]["start"]="2024-03-28"
        result = self.prepare()
        self.assertIsNone(result["drivers"]["cash_margin"])
        self.assertIsNone(result["drivers"]["matching_margin"])
        self.assertIsNone(result["drivers"]["reinvestment"])
        self.assertEqual(len(result["focus"]["inputs"]),2)
        self.assertNotIn("比例",result["focus"]["observation"])

    def test_derived_amounts_use_the_original_pair_windows(self):
        a = dict(metric="cash_flow",receipt="a",current_period="new",baseline_period="old",basis="US GAAP",
                 unit="USD",current_value="207",baseline_value="152")
        b = {**a,"metric":"ppe","receipt":"b","current_value":"155","baseline_value":"114"}
        pct,gap = operating.combine([b,a])
        self.assertEqual((pct["baseline_pct"],pct["current_pct"]),("75.00","74.88"))
        self.assertEqual((gap["receipts"],gap["current_value"]),(["a","b"],"52"))
        for bad in (dict(unit="EUR"),dict(current_period="other"),dict(basis="IFRS")):
            self.assertFalse(operating.combine([a,b|bad]))

    def test_review_budget_requires_new_nonbaseline_filing_priority_and_idle_worker(self):
        data = self.prepare()
        conn = self.conn
        def schedule():
            return operating.dispatch(conn,self.stamp)
        self.assertFalse(schedule())
        conn.execute("INSERT INTO subscriptions VALUES(?,?,?,?,?)",
                     ("sub","research.requested","fake",shift(STAMP,86400),STAMP))
        self.assertFalse(schedule())
        preferences.update_profile(conn,{"priority_symbols":["EX"]})
        with patch.object(agent_tasks,"remaining",return_value=6):
            self.assertFalse(schedule())
        conn.execute("UPDATE event_versions SET recovery='past'")
        self.assertFalse(schedule())
        conn.execute("UPDATE event_versions SET recovery=NULL")
        with patch.dict(os.environ,STOCKINSIGHT_OPERATING_REVIEW="0"):
            self.assertFalse(schedule())
        job = schedule()
        self.assertEqual(job,operating.investigate(conn,self.key,data["drivers"]["document_id"]))
        self.assertFalse(schedule())
        self.assertEqual(conn.execute("SELECT count(*) FROM research_cases").fetchone()[0],1)

    def test_reversal_still_excludes_baselines(self):
        self.tags["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"][0]["val"]=-10
        info = self.prepare(baseline=True)
        self.assertIn("由净流入转为净流出",info["focus"]["observation"])
        self.conn.execute("INSERT INTO subscriptions VALUES(?,?,?,?,?)",
                           ("sub","research.requested","fake",shift(STAMP,86400),STAMP))
        self.assertFalse(operating.dispatch(self.conn,self.stamp))

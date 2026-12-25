"""Silent validation uses live cutoffs. Fixtures here exercise the boundaries, never enter the trial."""
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from stockinsight import agent_tasks,db,evidence,monitor_feeds,observations,paper_prices,reviews,routing


CIK = "0000123456"
START = db.instant("2025-03-01T11:30:00Z")


def index(date,form="8-K",ident="000001"):
    return evidence.SourceBody(json.dumps(dict(cik=CIK,name="Example",filings=dict(recent=dict(
        accessionNumber=["0000123456-25-"+ident],form=[form],filingDate=[date[:10]],acceptanceDateTime=[date],
        primaryDocument=["sample.xml" if form=="4" else "report.htm"],items=["2.02,9.01"])))).encode())


class Validation(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.c = self.enterContext(closing(db.connect(directory/"studies.sqlite3")))
        self.time = START
        for mod in (observations,reviews,agent_tasks):
            self.enterContext(patch.object(mod,"now",side_effect=lambda:self.time))
        self.enterContext(patch("stockinsight.research.now",side_effect=lambda:self.time))
        self.source = monitor_feeds.source_for_issuer(CIK)
        self.c.execute("INSERT INTO research_cases VALUES('c',NULL,?,'question',?)",(CIK,START))
        self.c.execute("""INSERT INTO research_jobs (id,case_id,ordinal,request_key,question,cutoff,frozen_seq,state,
            created_at,accepted_at,result,preflight) VALUES('job','c',1,'key','question',?,0,'accepted',?,?,?,?)""",
            (START,START,START,'{"hypothesis":"old","preflight":{},"passage_ids":[]}','{"claim_type":"event_study"}'))
        self.c.execute("""INSERT INTO review_rules(origin_job,issuer_cik,created_at,state,kind,due_at,method_version,invalidation)
            VALUES('job',?,?,'active','deadline','2026-01-01T00:00:00.000000Z','1','counter')""",(CIK,START))
        self.c.execute("INSERT INTO study_targets VALUES('job',?,'EX','delayed_entry.v1')",(CIK,))
        self.c.execute("""INSERT INTO study_previews VALUES('job',?,'2025-04-17',
                        '2025-04-09T04:00:00.000000Z','2025-04-13T04:00:00.000000Z')""",(CIK,))
        from datetime import date
        self.c.executemany("INSERT INTO study_sessions VALUES(?,?,?)",
                           observations._calendar(date(2025,4,1),date(2025,5,20)))

    def ingest(self,payload,stamp):
        self.time = db.instant(stamp)
        with db.write(self.c):
            observations.index(self.c,self.source,payload,self.time)

    def measure(self,day,value,wrong=False):
        task = agent_tasks.claim(self.c,"public")
        self.assertEqual(task["kind"],"measurement")
        lease = {k:task[k] for k in ("task_id","lease")}
        result = dict(day=day,value=value,quote="EPS $"+value,url="https://www.zacks.com/stock/news/7/result-ex")
        if wrong:
            with self.assertRaises(ValueError):
                agent_tasks.submit(self.c,"public",**lease,result=result|dict(day="2025-04-22"),apply=observations.submit)
        agent_tasks.submit(self.c,"public",**lease,result=result,apply=observations.submit)

    def test_prospective_pre_and_post_receipt_and_frozen_reaction(self):
        self.time = db.instant("2025-04-10T18:00:00Z")
        routing.maintain(self.c,self.time)
        self.measure("2025-04-10","3.00",wrong=True)
        item = index("2025-04-17T20:30:00Z")
        self.ingest(item,"2025-04-17T20:30:01Z")
        self.ingest(item,"2025-04-17T20:30:02Z")
        self.measure("2025-04-17","3.50")
        sample = self.c.execute("SELECT * FROM study_samples").fetchone()
        at = db.instant("2025-04-21T23:30:00Z")
        entry = paper_prices._pending(self.c,at)
        self.assertEqual(len(entry),1)
        early = db.instant("2025-04-22T13:30:00Z")
        self.assertEqual(observations.decision(self.c,sample,early)["state"],"missing_reaction")
        end = db.instant("2025-05-06T16:00:00Z")
        def marks(path,digest,tickers,days):
            return {t:{d:dict(open="50",close="45" if d=="2025-04-21" else "50",dividends="0")
                for d in days} for t in tickers}
        with patch.object(paper_prices.earnings,"_bars",side_effect=marks):
            self.assertEqual(paper_prices.settle(self.c,None,"a",at,entry,stamp=at),1)
            self.assertEqual(paper_prices.settle(self.c,None,"a",at,entry,stamp=at),0)
            pending = paper_prices._pending(self.c,end)
            late = agent_tasks.shift(end,8*86400)
            self.assertFalse(paper_prices._pending(self.c,late))
            self.assertEqual(observations.decision(self.c,sample,late)["state"],"missing_exit")
            self.assertEqual(paper_prices.settle(self.c,None,"b",end,pending,stamp=end),1)
            self.assertEqual(observations.decision(self.c,sample,early)["state"],"await_exit")
        self.assertEqual(paper_prices._pending(self.c,end),[])
        record = observations.status(self.c)[0]["samples"][0]
        self.assertEqual(record["marks"]["outcome"]["status"],"observed")
        self.assertFalse(self.c.execute("SELECT 1 FROM analysis_reports").fetchone())

    def test_missing_history_does_not_request_or_reserve_a_release(self):
        with patch.dict("sys.modules", {"pyarrow":None, "pyarrow.parquet":None}), \
             patch.object(paper_prices, "_pending", return_value=[object()]), \
             patch.object(paper_prices, "metadata") as metadata, patch.object(paper_prices, "_open") as fetch:
            paper_prices.check(self.c, None)
        metadata.assert_not_called()
        fetch.assert_not_called()
        digest, message = self.c.execute("SELECT version_hash,message FROM market_checks").fetchone()
        self.assertIsNone(digest)
        self.assertIn("history", message)

    def test_missing_forecast_and_stopped_watch_do_not_imply_success(self):
        self.ingest(index("2025-01-02T21:30:00Z"),"2025-04-17T20:29:00Z")
        self.assertEqual(observations.status(self.c)[0]["samples"],[])
        self.ingest(index("2025-04-17T20:30:00Z"),"2025-04-17T20:30:01Z")
        self.assertEqual(observations.status(self.c)[0]["samples"][0]["state"],"missing_estimate")
        reviews.stop(self.c,"job","end")
        self.ingest(index("2025-04-18T20:30:00Z",ident="000002"),"2025-04-18T20:30:01Z")
        self.assertEqual(len(observations.status(self.c)[0]["samples"]),1)

    def test_stopping_invalidates_measurement_and_expiry_cannot_spawn_new_validation(self):
        self.time = db.instant("2025-04-10T18:00:00Z")
        routing.maintain(self.c,self.time)
        task = agent_tasks.claim(self.c,"public")
        reviews.stop(self.c,"job","stop")
        with self.assertRaises(ValueError):
            agent_tasks.context(self.c,"public",task["task_id"],task["lease"])
        self.assertEqual(observations.status(self.c)[0]["measurements"][0]["state"],"cancelled")

    def test_daily_ownership_window_and_invalid_body(self):
        self.c.execute("UPDATE study_targets SET calculator='ownership.v1'")
        self.c.execute("DELETE FROM study_previews")
        self.ingest(evidence.SourceBody(b"{}"),"2025-04-17T20:00:00Z")
        self.assertTrue(observations.status(self.c)[0]["issue"])
        for number in ("000001","000002"):
            self.ingest(index("2025-04-17T20:40:00Z","4",number),"2025-04-17T20:41:00Z")
        routing.maintain(self.c,self.time)
        self.assertIsNone(self.c.execute("SELECT 1 FROM review_runs").fetchone())
        self.time = db.instant("2025-04-18T00:01:00Z")
        for _ in range(2):
            routing.maintain(self.c,self.time)
        self.assertEqual(self.c.execute("SELECT count(*) FROM review_runs").fetchone()[0],1)
        self.assertEqual(self.c.execute("SELECT count(*) FROM job_passages WHERE assigned").fetchone()[0],2)
        self.assertEqual(len(observations.status(self.c)[0]["samples"]),2)
        self.time = db.instant("2026-01-01T00:00:01Z")
        routing.maintain(self.c,self.time)
        self.assertEqual(self.c.execute("SELECT count(*) FROM review_runs").fetchone()[0],1)
        self.assertIsNone(self.c.execute("SELECT 1 FROM outbox WHERE active AND name='research.requested'").fetchone())

import json
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import cma_announcements, db, evidence, merger_sources, mergers, monitor, providers, universe, web
from tests.test_insight_merger_research import CASE_PATH, LIST, Publisher


NEWS = "/government/news/regulator-announces-final-decision"
JUNE = "2021-06-29T11:00:49Z"


class LinkedPublisher(Publisher):
    def __init__(self):
        super().__init__()
        self.update_case("2021-06-29T15:00:00Z",outcome="mergers-phase-1-clearance")
        details = self.case["details"]
        details["change_history"]=[{"note":"Summary of final report published.","public_timestamp":"2021-06-29T11:01:00Z"}]
        details["body"]=f'<h3>Final report</h3><p><a href="{NEWS}">Press release</a></p>'
        self.news={"base_path":NEWS,"document_type":"press_release","title":"CMA clears Advanced Micro Devices’ purchase of Xilinx",
                   "first_published_at":JUNE,"public_updated_at":JUNE,"links":self.case["links"]}
        self.errors = False

    def fetch(self,host,path):
        if host==merger_sources.CMA and path=="/api/content"+NEWS:
            self.requests.append((host,path))
            if self.errors:
                raise providers.SourceError("unavailable","Temporary publisher outage.")
            return json.dumps(self.news).encode()
        return super().fetch(host,path)


class AnnouncementTests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.folder=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.source=LinkedPublisher()
        self.stamp=db.instant("2021-07-01T12:00:00Z")
        self.stack.enter_context(patch.object(merger_sources,"_publisher",side_effect=lambda h:lambda p:self.source.fetch(h,p)))
        for module in (db,merger_sources,evidence,mergers):
            self.stack.enter_context(patch.object(module,"now",side_effect=lambda:self.stamp))

    def desk(self,label,at,*,old=False):
        path=self.folder/(label+".sqlite")
        scripts=db.migrations()
        with patch.object(db,"migrations",return_value=scripts[:scripts.index(cma_announcements.SCHEMA)] if old else scripts):
            conn=self.stack.enter_context(closing(db.connect(path)))
        universe.import_snapshot(conn,LIST,complete=True)
        item=universe.active_instruments(conn)[0]
        for condition in ("completion","uk_clearance"):
            mergers.adopt(conn,{"listing":item["id"],"counterparty":"Xilinx","condition":condition},at=at)
        return path,conn,item

    def test_exact_minute_local_day_and_unknown_do_not_borrow_upload_times(self):
        cases=[
            (JUNE,"2021-06-29T11:00:48Z",1,1),
            (JUNE,JUNE,0,1),
            (JUNE,"2021-06-29T11:00:50Z",0,1),
            ("2021-06-29","2021-06-28T22:59:59Z",1,1),
            ("2021-06-29","2021-06-29T10:00:00Z",0,0),
            ("2021-06-29","2021-06-29T23:00:00Z",0,1),
            (None,"2021-06-28T22:59:59Z",0,0)]
        for index,(published,adopted,notices,fulfilled) in enumerate(cases):
            with self.subTest(published=published,adopted=adopted):
                _,conn,item=self.desk(str(index),adopted)
                self.source.news.update(first_published_at=published,public_updated_at=published)
                receipt=evidence.capture_public(conn,item,"cma_cases")
                self.assertEqual(receipt["status"],"ok",receipt)
                watches=[tuple(r) for r in conn.execute("SELECT condition,notice IS NOT NULL,fulfilled_by IS NOT NULL FROM merger_watches ORDER BY condition")]
                self.assertEqual(watches,[("completion",0,0),("uk_clearance",notices,fulfilled)])

    def test_only_a_final_cma_original_for_this_transaction_can_supply_the_clock(self):
        meta={"stage":"uk_clearance","counterparty":"Xilinx","cma_path":CASE_PATH,"published":None}
        item={"company_name":"Advanced Micro Devices, Inc."}
        def check(**overrides):
            source=dict(self.source.news,**overrides)
            return cma_announcements.verify(json.dumps(source).encode(),NEWS,item,meta,self.stamp)[0]
        self.assertIsNotNone(check())
        self.assertIsNone(check(title="CMA provisionally clears Advanced Micro Devices’ purchase of Xilinx"))
        self.assertIsNone(check(title="European Commission clears Advanced Micro Devices’ purchase of Xilinx"))
        self.assertIsNone(check(title="CMA clears Advanced Micro Devices’ purchase of Another Chip Company"))
        self.assertIsNone(check(links={"primary_publishing_organisation":[{"base_path":"/government/organisations/other"}]}))
        self.assertIsNone(check(details={"body":'<p>For this decision see <a href="/cma-cases/another-deal">the case</a>.</p>'}))
        self.assertIsNone(check(public_updated_at="2021-06-29T14:00:00Z",details={"change_history":[
            {"public_timestamp":"2021-06-29T14:00:00Z","note":"Updated with final decision."}]}))
        small_edit=check(public_updated_at="2021-06-30T14:00:00Z",details={"change_history":[
            {"public_timestamp":"2021-06-30T14:00:00Z","note":"Corrected a spelling error."}]})
        self.assertEqual(small_edit[0]["published"],db.instant(JUNE))
        body=check(title="Regulator announces its final report",details={"body":
            "<p>The Competition and Markets Authority (CMA) has today cleared the acquisition of Xilinx by Advanced Micro Devices.</p>"})
        self.assertEqual(body[0]["precision"],"instant")

    def test_another_cases_release_cannot_replace_the_regulators_own_dated_paragraph(self):
        self.source.case["details"]["body"] += "<p>29 June 2021: The CMA has cleared the anticipated acquisition.</p>"
        self.source.news["title"]="CMA clears Another Group's purchase of Rival Corp"
        for n,at,expected in ((0,"2021-06-28T00:00:00Z",1),(1,"2021-06-29T12:00:00Z",0)):
            _,conn,item=self.desk(f"case-day-{n}",at)
            self.assertEqual(evidence.capture_public(conn,item,"cma_cases")["status"],"ok")
            self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0],expected)
            cited=conn.execute("SELECT original,precision FROM merger_facts WHERE published='2021-06-29'").fetchone()
            self.assertEqual(tuple(cited),("https://www.gov.uk"+CASE_PATH,"day"))

    def test_current_clause_and_reported_speech_cannot_borrow_a_past_final_decision(self):
        meta={"stage":"uk_clearance","counterparty":"Xilinx","cma_path":CASE_PATH,"published":None}
        item={"company_name":"Advanced Micro Devices, Inc."}
        final="The CMA is now allowing the proposed merger of Advanced Micro Devices and Xilinx to proceed."
        def check(title,description,body=""):
            raw=json.dumps(dict(self.source.news,title=title,description=description,details={"body":body})).encode()
            return cma_announcements.verify(raw,NEWS,item,meta,self.stamp)[0]
        valid=check("Merger approved after in-depth CMA review","After provisional findings in June, "+final)
        self.assertEqual(valid[0]["supporting_statement"],final)
        old="<p>The CMA cleared the merger of Advanced Micro Devices and Xilinx.</p>"
        self.assertIsNone(check("Regulatory update","Following its earlier final approval, the CMA is now seeking views.",old))
        self.assertIsNone(check("Update from the CMA","The parties expect the CMA to clear the acquisition.",
                                "<blockquote>"+old+"</blockquote>"))
        self.assertIsNone(check("Regulatory update","If the CMA clears Advanced Micro Devices and Xilinx, litigation might follow."))
        self.assertIsNone(check("Regulatory update","Next steps in the inquiry.",
            "<p>A spokesperson for the parties claimed that the merger of Advanced Micro Devices and Xilinx was approved by the CMA.</p>"
            "<p>The CMA is still consulting on this transaction.</p>"))
        self.assertIsNone(check("Regulatory update","Next steps in the inquiry.",
            "<p>“The CMA has cleared the merger of Advanced Micro Devices and Xilinx,” said the companies.</p>"))

    def test_old_case_recovers_on_unchanged_catalogue_after_one_failed_announcement(self):
        path,old,item=self.desk("migration","2021-05-01T00:00:00Z",old=True)
        raw=json.dumps(self.source.case).encode()
        run=merger_sources._catalog(old,lambda p:self.source.fetch(merger_sources.CMA,p),self.stamp)
        self.assertTrue(run)
        claim=evidence.claim_public(old,item["id"],"cma_cases",merger_sources.CMA)
        rows=merger_sources.cma_rows(raw,CASE_PATH,item,self.stamp)
        doc=merger_sources._save(old,item,"cma_cases",CASE_PATH,db.instant(self.source.case["public_updated_at"]),raw,rows,
            self.source.case["title"],"https://www.gov.uk"+CASE_PATH,self.stamp,retention="full",check=claim["receipt_id"])
        with db.write(old):
            old.execute("UPDATE source_checks SET status='ok',finished_at=?,document_id=? WHERE id=?",(self.stamp,doc,claim["receipt_id"]))
        prior=old.execute("SELECT edition,record FROM question_editions ORDER BY seq DESC LIMIT 1").fetchone()
        old.close()
        self.source.requests.clear()
        self.stamp=db.instant("2021-07-01T12:01:05Z")
        with closing(db.connect(path)) as conn:
            monitor.configure(conn,item["id"],"cma_cases",240,True,at=self.stamp)
            self.source.errors=True
            receipt=monitor.tick(conn,at=self.stamp,detail=True)
            self.assertEqual(receipt["status"],"failed")
            self.assertTrue(conn.execute("SELECT retry_at FROM cma_citation_reviews WHERE case_document=?",(doc,)).fetchone()[0])
        self.stamp=db.instant("2021-07-01T12:03:06Z")
        self.source.errors=False
        with closing(db.connect(path)) as conn:
            receipt=monitor.tick(conn,at=self.stamp,detail=True)
            self.assertEqual(receipt["status"],"completed",receipt)
            self.assertEqual(self.source.requests,[(merger_sources.CMA,"/api/content"+NEWS)]*2)
            self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0],1)
            topic=mergers.topics(conn,item["id"])[0]
            self.assertEqual(conn.execute("SELECT record FROM question_editions WHERE edition=?",(prior["edition"],)).fetchone()[0],prior["record"])
            self.assertEqual(topic["review"]["status"],"verified")
            self.assertNotEqual(prior["edition"],topic["latest"]["edition"])
            for _ in range(2):
                self.assertTrue(evidence.capture_public(conn,item,"cma_cases")["cached"])
            self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0],1)
            self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())
        with closing(TestClient(web.application(path,8765,"key"),base_url="http://127.0.0.1:8765")) as client:
            client.auth=("research","key")
            latest=topic["latest"]
            for url in ("/companies/"+item["id"], f"/questions/{latest['question']}/{latest['edition']}"):
                page=client.get(url)
                self.assertEqual(page.status_code,200)
                self.assertIn("https://www.gov.uk"+NEWS,page.text)
            earlier=client.get(f"/questions/{latest['question']}/{prior['edition']}")
            self.assertNotIn("https://www.gov.uk"+NEWS,earlier.text)

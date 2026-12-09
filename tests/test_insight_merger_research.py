"""Replay public metadata through both normal source adapters, with an independently controlled clock."""

import json
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

from fastapi.testclient import TestClient

from stockinsight import db, disclosures, evidence, merger_sources as sources, mergers
from stockinsight import monitor, proactive, providers, questions, selection, universe, web


RECORDS = json.loads((Path(__file__).resolve().parents[1]/"examples/merger-research/public-records.json").read_text(encoding="utf-8"))
CASE = RECORDS["cma"]
CASE_PATH = urlsplit(CASE["original"]).path
LIST = b"ticker,listing_exchange,security_type,currency\nAMD,NASDAQ,STK,USD"


class Publisher:
    def __init__(self):
        self.case = None
        self.releases = []
        self.other_cases = []
        self.requests = []
        self.failed_offset = None

    def update_case(self, when, *, remarks=(), outcome=None):
        changes = [c for c in CASE["change_history"] if db.instant(c["public_timestamp"])<=db.instant(when)]
        changes.extend({"note":note,"public_timestamp":stamp} for stamp,note in remarks)
        metadata = {"case_type":"mergers","case_state":"open"}
        if outcome:
            metadata.update(case_state="closed",closed_date="2021-06-29",outcome_type=outcome)
        self.case = dict(base_path=CASE_PATH,document_type="cma_case",title=CASE["title"],description=CASE["description"],
            first_published_at=CASE["first_published_at"],public_updated_at=when,
            links={"primary_publishing_organisation":[{"base_path":sources.ORG}]},
            details={"metadata":metadata,"change_history":changes,"attachments":[
                {"title":"Full text decision","url":CASE["decision_pdf"],"updated_at":"2021-07-16"}]})

    def fetch(self, host, path):
        self.requests.append((host,path))
        if host==sources.CMA:
            if path.startswith("/api/search.json?"):
                params = parse_qs(urlsplit(path).query)
                start,size = int(params["start"][0]),int(params["count"][0])
                if start==self.failed_offset:
                    raise providers.SourceError("rate_limited","Independent test publisher cooldown.")
                entries = list(self.other_cases)
                if self.case:
                    entries += [{"title":self.case["title"],"description":self.case["description"],"link":CASE_PATH,
                                 "public_timestamp":self.case["public_updated_at"]}]
                return json.dumps({"results":entries[start:start+size],"total":len(entries),"start":start}).encode()
            if path=="/api/content"+CASE_PATH:
                return json.dumps(self.case).encode()
        if host==sources.AMD:
            if path=="/sitemap.xml":
                return b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>'
            if path==sources.RSS:
                rss = ET.Element("rss")
                channel = ET.SubElement(rss,"channel")
                ET.SubElement(channel,"title").text="Advanced Micro Devices, Inc. (AMD) Press Releases"
                ET.SubElement(channel,"link").text="https://ir.amd.com"+sources.RSS
                for row in self.releases:
                    item = ET.SubElement(channel,"item")
                    ET.SubElement(item,"title").text=row["headline"]
                    ET.SubElement(item,"link").text=row["original"]
                    ET.SubElement(item,"pubDate").text=format_datetime(datetime.fromisoformat(row["published"]))
                return ET.tostring(rss)
        raise AssertionError((host,path))


class MergerResearchTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.path = Path(self.folder)/"desk.sqlite"
        self.conn = db.connect(self.path)
        self.addCleanup(self.conn.close)
        universe.import_snapshot(self.conn,LIST,source_id="chips",complete=True)
        self.listing = universe.active_instruments(self.conn)[0]
        self.stamp = db.instant("2020-10-26T12:00:00Z")
        self.publisher = Publisher()
        self.stack.enter_context(patch.object(sources,"_publisher",side_effect=lambda h:lambda p:self.publisher.fetch(h,p)))
        for module in (evidence, sources, mergers):
            self.stack.enter_context(patch.object(module,"now",side_effect=lambda:self.stamp))

    def capture(self, route, when):
        self.stamp = db.instant(when)
        return evidence.capture_public(self.conn,self.listing,route)

    def adopt(self, condition):
        return mergers.adopt(self.conn,{"listing":self.listing["id"],"counterparty":"Xilinx","condition":condition},at=self.stamp)

    def notices(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM merger_watches WHERE notice IS NOT NULL ORDER BY rowid")]

    def editions(self):
        return list(self.conn.execute("SELECT * FROM question_editions WHERE scope='desk' ORDER BY seq"))

    def test_reveal_four_public_milestones_with_two_independent_obligations(self):
        group = self.adopt("uk_clearance")
        self.assertEqual(group,self.adopt("completion"))
        frozen = selection.freeze(self.conn,"chips","2020-09-30")
        original_rank = selection.read(self.conn,frozen)
        proposal,closing = RECORDS["issuer"]
        self.publisher.releases=[proposal]
        self.assertEqual(self.capture("amd_ir",proposal["published"])["status"],"ok")
        self.assertEqual(self.notices(),[])
        early_edition = self.editions()[-1]
        clearance = "2021-06-29T11:00:49Z"
        self.publisher.update_case(clearance,outcome="mergers-phase-1-clearance")
        self.assertEqual(self.capture("cma_cases",clearance)["status"],"ok")
        self.assertEqual([w["condition"] for w in self.notices()],["uk_clearance"])
        after_approval = self.editions()
        self.assertIn("Closing still needs",after_approval[-1]["overview"])
        self.publisher.update_case(CASE["public_updated_at"],outcome="mergers-phase-1-clearance")
        self.assertEqual(self.capture("cma_cases",CASE["public_updated_at"])["status"],"ok")
        self.assertEqual(len(self.editions()),len(after_approval)+1)
        self.assertEqual(len(self.notices()),1)
        # A syndicator copying the headline receives no standing as issuer.
        reprint = dict(closing,original="https://example.org/reprint")
        self.publisher.releases = [reprint,proposal]
        self.assertEqual(self.capture("amd_ir",closing["published"])["status"],"ok")
        self.assertEqual(len(self.notices()),1)
        self.publisher.releases.append(closing)
        self.assertEqual(self.capture("amd_ir","2022-02-14T14:00:00Z")["status"],"ok")
        self.assertEqual([w["condition"] for w in self.notices()],["uk_clearance","completion"])
        self.assertEqual(len({w["notice"] for w in self.notices()}),2)
        total = len(self.editions())
        self.assertEqual(self.capture("amd_ir","2022-02-14T15:00:00Z")["status"],"ok")
        self.assertEqual(len(self.editions()),total)
        revised = "2022-02-15T09:00:00Z"
        self.publisher.update_case(revised,outcome="mergers-phase-1-clearance",
                                   remarks=[(revised,"Correction to the published decision text.")])
        self.assertEqual(self.capture("cma_cases",revised)["status"],"ok")
        self.assertEqual(len(self.editions()),total+1)
        self.assertEqual(len(self.notices()),2)
        self.assertEqual(len({r["question"] for r in self.editions()}),1)
        self.assertEqual(self.editions()[1]["record"],early_edition["record"])
        self.assertEqual(selection.read(self.conn,frozen),original_rank)
        self.assertIn("reported revenue contribution",self.editions()[-1]["record"])

    def test_daily_outcomes_quoted_parties_and_retracted_decision(self):
        self.stamp=db.instant("2021-06-29T08:00:00Z")
        self.adopt("completion")
        self.adopt("uk_decision")
        self.publisher.update_case("2021-06-30T09:00:00Z",outcome="mergers-phase-1-clearance")
        details=self.publisher.case["details"]
        details["body"]="<p>29 June 2021: The CMA has cleared the anticipated acquisition.</p>"
        details["change_history"]=[{"public_timestamp":"2021-06-29T11:00:00Z","note":"The parties stated the deal had closed."}]
        self.assertEqual(self.capture("cma_cases","2021-06-30T09:00:05Z")["status"],"ok")
        topics=mergers.topics(self.conn,self.listing["id"])
        self.assertTrue(any(f["precision"]=="day" and f["stage"]=="uk_clearance" for f in topics[0]["facts"]))
        self.assertTrue(any("as reported" in f["authority"] for f in topics[0]["facts"]))
        self.assertFalse(self.notices())
        self.assertIn("Closing still needs",self.editions()[-1]["overview"])
        self.publisher.case["public_updated_at"]="2021-07-01T00:00:00Z"
        self.publisher.case["withdrawn_notice"]={"withdrawn_at":"2021-07-01T00:00:00Z"}
        self.assertEqual(self.capture("cma_cases","2021-07-01T01:00:00Z")["status"],"ok")
        self.assertIn("withdrawn",self.editions()[-1]["overview"])
        self.assertFalse(self.notices())

    def test_automatic_timing_unknown_issuer_and_late_historical_adoption(self):
        unknown = LIST+b"\nZYXQQ,NASDAQ,STK,USD"
        universe.import_snapshot(self.conn,unknown,source_id="chips",complete=True)
        universe.import_snapshot(self.conn,LIST,source_id="overlap",complete=True)
        start="2021-06-29T11:00:48Z"
        with patch.object(providers,"sec_contact",return_value=None):
            proactive.tick(self.conn,at=start)
            routes=list(self.conn.execute("SELECT provider,interval_minutes FROM monitor_schedules WHERE instrument_id=?",(self.listing["id"],)))
        self.assertEqual(sorted(tuple(r) for r in routes if r[0] in sources.LABELS),[("amd_ir",240),("cma_cases",240)])
        self.publisher.releases=[RECORDS["issuer"][0]]
        self.stamp=db.instant(start)
        for _ in range(10):
            if monitor.tick(self.conn,at=self.stamp) is None:
                break
        self.assertFalse(mergers.topics(self.conn,self.listing["id"])[0]["case_id"])
        clearance="2021-06-29T11:00:49Z"
        self.publisher.update_case(clearance,outcome="mergers-phase-1-clearance")
        self.stamp=db.instant("2021-06-29T15:00:48Z")
        for _ in range(10):
            if monitor.tick(self.conn,at=self.stamp) is None:
                break
        facts=mergers.topics(self.conn,self.listing["id"])[0]["facts"]
        seen=next(f for f in facts if f["stage"]=="uk_clearance")
        lag=datetime.fromisoformat(seen["received_at"])-datetime.fromisoformat(db.instant(clearance))
        self.assertEqual(lag,timedelta(hours=4)-timedelta(seconds=1))
        self.adopt("uk_clearance")
        self.assertFalse(self.notices())
        unknown_listing=next(r for r in universe.active_instruments(self.conn) if r["ticker"]=="ZYXQQ")
        coverage=disclosures.coverage(self.conn,unknown_listing)
        self.assertIn("No general IR feed",next(g["gap"] for g in coverage["groups"] if g["name"].startswith("Company")))
        self.assertFalse(evidence.capture_public(self.conn,self.listing,"cma_news")["status"]=="ok")

    def test_catalogue_resumes_after_rate_limit_and_is_shared_across_issuers(self):
        self.publisher.update_case(CASE["public_updated_at"],outcome="mergers-phase-1-clearance")
        self.publisher.other_cases=[{"title":"Advanced Micro Devices Consulting / Xilinx merger inquiry","description":"",
                                    "link":"/cma-cases/-unrelated","public_timestamp":CASE["public_updated_at"]}]
        self.publisher.failed_offset=1
        with patch.object(sources,"PAGE_SIZE",1):
            failed=self.capture("cma_cases","2022-12-01T00:00:00Z")
            self.assertEqual(failed["status"],"rate_limited")
            self.assertIn("1 of 2",failed["message"])
            self.assertEqual(self.capture("cma_cases","2022-12-01T00:00:10Z")["status"],"rate_limited")
            self.conn.close()
            self.conn=db.connect(self.path)
            self.addCleanup(self.conn.close)
            self.publisher.failed_offset=None
            succeeded=self.capture("cma_cases","2022-12-01T00:03:00Z")
            self.assertEqual(succeeded["status"],"ok")
            self.assertIn("1 named-party",succeeded["message"])
            universe.import_snapshot(self.conn,LIST+b"\nMSFT,NASDAQ,STK,USD",source_id="chips",complete=True)
            msft=next(r for r in universe.active_instruments(self.conn) if r["ticker"]=="MSFT")
            prior=len(self.publisher.requests)
            self.stamp=db.instant("2022-12-01T00:03:02Z")
            self.assertEqual(evidence.capture_public(self.conn,msft,"cma_cases")["status"],"ok")
            self.assertEqual(len(self.publisher.requests),prior)
            self.assertFalse(mergers.topics(self.conn,msft["id"]))
            self.assertFalse(sources._parties("AMD / Xilinx merger inquiry","",self.listing))
            self.assertTrue(self.capture("cma_cases","2022-12-01T00:04:00Z")["cached"])

    def test_open_case_party_statement_and_undated_outcome_keep_alert_pending(self):
        self.adopt("uk_decision")
        self.adopt("completion")
        when="2021-05-13T10:00:00Z"
        self.publisher.update_case(when,remarks=[(when,"According to AMD, clearance is expected.")])
        self.assertEqual(self.capture("cma_cases",when)["status"],"ok")
        self.assertIn("outstanding",self.editions()[-1]["overview"])
        section=questions.unpack(self.conn,self.editions()[-1]["record"])["sections"]
        self.assertTrue(any("as reported by the CMA" in s.get("locator","") for s in section.values()))
        self.assertFalse(self.notices())
        self.publisher.case["public_updated_at"]="2021-08-01T09:00:00Z"
        self.publisher.case["details"]["metadata"].update(case_state="closed",closed_date="2021-07-25",
                                                          outcome_type="mergers-phase-2-clearance-with-remedies")
        self.assertEqual(self.capture("cma_cases","2021-08-02T10:00:00Z")["status"],"ok")
        fact=next(f for f in mergers.topics(self.conn,self.listing["id"])[0]["facts"] if f["stage"]=="uk_conditional_clearance")
        self.assertIsNone(fact["published"])
        self.assertIn("with remedies",self.editions()[-1]["overview"])
        self.assertFalse(self.notices())
        self.adopt("uk_decision")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM merger_watches WHERE fulfilled_by IS NULL").fetchone()[0],2)

    def test_company_form_case_and_reader_expose_same_source_backed_question(self):
        self.stamp=db.instant("2023-01-01T12:00:00Z")
        client=TestClient(web.application(self.path,8765,"key",csrf="abc"),base_url="http://127.0.0.1:8765")
        self.addCleanup(client.close)
        client.auth=("research","key")
        client.headers["Origin"]="http://127.0.0.1:8765"
        result=client.post("/actions/merger-watch",data={"csrf":"abc","listing":self.listing["id"],"counterparty":"Xilinx","condition":"completion"})
        self.assertEqual(result.status_code,200)
        self.publisher.update_case(CASE["public_updated_at"],outcome="mergers-phase-1-clearance")
        self.publisher.releases=RECORDS["issuer"]
        for route in sources.LABELS:
            self.assertEqual(self.capture(route,self.stamp)["status"],"ok")
        company=client.get("/companies/"+self.listing["id"])
        topic=mergers.topics(self.conn,self.listing["id"])[0]
        edition=topic["latest"]
        link=f"/questions/{edition['question']}/{edition['edition']}"
        self.assertIn(link,company.text)
        self.assertIn(link,client.get("/cases/"+topic["case_id"]).text)
        self.assertIn("historical",company.text)
        self.assertIn(CASE["decision_pdf"],company.text)
        question=client.get(link)
        self.assertEqual(question.status_code,200)
        self.assertIn("issuer has confirmed closing",question.text)
        self.assertEqual(self.notices(),[])

"""Frozen cohort, reported figures and adopted quarterly operating-margin reviews."""

import json
import os
import tempfile
import unittest
from contextlib import ExitStack, closing
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import db,evidence,journal,proactive,providers,questions,research,selection,selection_reviews,universe,web


class PeerResearchTests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.folder=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.path=self.folder/"research.sqlite3"
        self.conn=self.stack.enter_context(closing(db.connect(self.path)))
        self.stamp=db.instant("2024-05-20T12:00:00Z")
        for module in (db,evidence,journal,research,selection,selection_reviews,universe):
            self.stack.enter_context(patch.object(module,"now",side_effect=lambda:self.stamp))
        self.stack.enter_context(patch.object(providers,"sec_contact",return_value=None))
        universe.import_snapshot(self.conn,b"ticker,listing_exchange,security_type,currency\nAMD,NASDAQ,STK,USD\nNVDA,NASDAQ,STK,USD\nMSFT,NASDAQ,STK,USD",complete=True)
        self.items={r["ticker"]:r for r in universe.active_instruments(self.conn)}
        self.current=("2024-01-01","2024-03-31")
        self.prior=("2023-01-01","2023-03-31")

    def save(self,symbol,period,sales=None,income=None,*,margin=None,unit="USD million",op_unit=None,published=None,filed=None,overrides=None):
        item=self.items[symbol]
        pub=published or self.stamp
        facts=[]
        for metric,value,units in (("revenue",sales,unit),("operating_income",income,op_unit or unit),("operating_margin",margin,"%")):
            if value is not None:
                f=evidence.revenue("CIK"+item["cik"],"quarter ended "+period[1],*period,str(value),units)
                f.update(metric=metric,scope="consolidated")
                if filed:
                    f["filed"]=filed
                if overrides and metric!="revenue":
                    f.update(overrides)
                facts.append((metric+" "+period[1],str(value),self.stamp,f))
        raw=json.dumps([r[3] for r in facts]).encode()
        link=f"https://www.sec.gov/Archives/edgar/data/{int(item['cik'])}/{period[1]}-{facts[0][3]['metric']}.htm"
        staged=evidence._stage(self.conn,"selected_cells_and_hash",raw)
        with db.write(self.conn) as seq:
            evidence._save(self.conn,seq,item["id"],"historical_filing",link,"Controlled consolidated filing",staged,facts,self.stamp,
                           published=pub,precision="test publisher instant",retention="selected_cells_and_hash")

    def initial(self):
        self.save("AMD",self.prior,100,20)
        self.save("AMD",self.current,130,13)
        self.save("NVDA",self.prior,100,-5)
        self.save("NVDA",self.current,105,10500,op_unit="USD thousand")
        self.save("MSFT",self.prior,100)
        self.save("MSFT",self.current,110,6,overrides={"basis":"non-GAAP"})
        return selection.freeze(self.conn,"personal","2024-03-31")

    @unittest.skipUnless(find_spec("playwright"), "Install the browser-test dependency group")
    def test_workspace_quiet_day_peer_comparison_and_cited_passage(self):
        from playwright.sync_api import sync_playwright
        from stockinsight import question_sources
        from tests.test_insight_web import served

        self.initial()
        with served(lambda port: web.application(self.path, port, "desk-test")) as port, sync_playwright() as driver:
            origin = f"http://127.0.0.1:{port}"
            with driver.chromium.launch(channel="msedge" if os.name == "nt" else None) as browser:
                for width in (1440, 390):
                    with self.subTest(width=width), browser.new_context(
                        viewport={"width": width, "height": 900},
                        http_credentials={"username": "research", "password": "desk-test"},
                    ) as context:
                        page = context.new_page()
                        page.goto(origin + "/today")
                        self.assertTrue(page.get_by_text("No signals to review", exact=True).is_visible())
                        page.get_by_role("link", name="Research", exact=True).click()
                        page.locator('a.saved-row[href^="/selection/"]').first.click()
                        page.get_by_role("link", name="Operating margin improvement").click()
                        for ticker in ("AMD", "NVDA"):
                            page.get_by_role("link", name=ticker, exact=True).click()
                            self.assertEqual(page.locator("#company h2").inner_text(), ticker)
                        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

                        with db.write(self.conn):
                            eid = question_sources.narrative(self.conn, source=str(width), topic=str(width),
                                title="What changed in the filing?", subjects=["NVDA"], as_of=self.stamp,
                                finished=self.stamp, summary="The filing quantified the commitment.",
                                citations=[{"id":"capex", "title":"Quarterly filing", "locator":"Note 4",
                                            "text":"The reported commitment was 120 units."}])
                        page.goto(origin + "/research/inbox")
                        page.get_by_role("link", name="Open research").click()
                        self.assertIn(eid, page.url)
                        page.locator(".citation-link a").click()
                        self.assertIn("section=capex#selected-passage", page.url)
                        self.assertIn("120 units", page.locator("#selected-passage blockquote").inner_text())
                        self.assertEqual(page.locator("#followups form[action$='/ask'] input[name=section]").input_value(), "capex")
                        page.go_back()
                        self.assertTrue(page.locator(".citation-link a").is_visible())
                        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                        with db.write(self.conn):
                            row = self.conn.execute("SELECT * FROM question_editions WHERE edition=?", (eid,)).fetchone()
                            questions.review(self.conn, row)

    def test_two_measures_ties_gaps_units_and_cutoffs(self):
        edition=self.initial()
        old=selection.read(self.conn,edition)
        self.assertEqual((old["comparable"],old["margin_comparable"],old["total"]),(3,2,3))
        rows={r["label"]:r for r in old["rows"]}
        self.assertEqual([(rows[s]["rank"],rows[s].get("margin_rank")) for s in ("AMD","NVDA","MSFT")],[(1,2),(3,1),(2,None)])
        self.assertEqual(rows["AMD"]["margin"]["change"],"-10.0000")
        self.assertEqual(rows["NVDA"]["margin"]["change"],"15.0000")
        self.assertEqual(len(rows["NVDA"]["margin"]["current"]["inputs"]),2)
        self.assertIn("margin_gap",rows["MSFT"])
        cutoff=self.stamp
        self.stamp=db.instant("2024-05-23T12:00:00Z")
        self.save("AMD",self.current,105,10.5)
        self.save("MSFT",self.prior,100,margin="12.00")
        self.save("MSFT",self.current,110,margin="12.00")
        newer=selection.read(self.conn,selection.freeze(self.conn,"personal","2024-03-31"))
        revised={r["label"]:r for r in newer["rows"]}
        self.assertEqual(revised["AMD"]["rank"],revised["NVDA"]["rank"])
        self.assertEqual(revised["MSFT"]["margin"]["change"],"0.0000")
        self.assertFalse(revised["MSFT"]["margin"]["current"]["derived"])
        self.assertEqual(selection.freeze(self.conn,"personal","2024-03-31",cutoff),edition)
        self.assertEqual(selection.read(self.conn,edition),old)
        self.save("AMD",self.current,105,234,overrides={"duration":"year_to_date"})
        self.save("NVDA",self.current,0,2)
        self.stamp=db.instant("2024-05-24T12:00:00Z")
        gaps=selection.read(self.conn,selection.freeze(self.conn,"personal","2024-03-31"))
        self.assertEqual(gaps["margin_comparable"],1)

    def test_watch_adoption_restart_correction_cancellation_and_single_today_item(self):
        edition=self.initial()
        user_reason="Check whether store-level costs improved"
        client=TestClient(web.application(self.path,8765,"key",csrf="abc"),base_url="http://127.0.0.1:8765")
        self.addCleanup(client.close)
        client.auth=("research","key")
        client.headers["Origin"]="http://127.0.0.1:8765"
        def adopt(symbol):
            form={"csrf":"abc","key":"my"+symbol,"selection":edition,"listing":self.items[symbol]["id"],"question":"Did profitability improve?",
                  "reason":user_reason,"threshold":"12"}
            self.assertEqual(client.post("/actions/adopt-selection",data=form).status_code,200)
            self.assertEqual(client.post("/actions/adopt-selection",data=form).status_code,200)
        adopt("AMD")
        adopt("NVDA")
        watches={r["label"]:dict(r) for r in selection_reviews.list_reviews(self.conn)}
        self.assertEqual(len(watches),2)
        old=watches["AMD"]
        self.assertEqual(client.post("/actions/cancel-selection",data={"csrf":"abc","watch":watches["NVDA"]["id"]}).status_code,200)
        self.assertNotIn("Quarterly margin reviews",client.get("/research/inbox").text)
        # Incomplete evidence arrives before the missing income and the first qualifying quarter.
        self.stamp=db.instant("2024-08-03T12:00:00Z")
        q2=("2024-04-01","2024-06-30")
        self.save("AMD",q2,100)
        proactive.tick(self.conn,at=self.stamp)
        self.assertFalse(selection_reviews.list_reviews(self.conn,due=True))
        self.save("AMD",q2,income=10)
        proactive.tick(self.conn,at=self.stamp)
        self.assertFalse(selection_reviews.list_reviews(self.conn,due=True))
        self.conn.close()
        self.conn=self.stack.enter_context(closing(db.connect(self.path)))
        q3=("2024-07-01","2024-09-30")
        self.stamp=db.instant("2024-11-01T12:00:00Z")
        for symbol in ("AMD","NVDA"):
            self.save(symbol,q3,100,12)
        proactive.tick(self.conn,at=self.stamp)
        page=client.get("/research/inbox")
        self.assertEqual(page.text.count("AMD · Ready to review"),1)
        self.assertNotIn("NVDA · Ready to review",page.text)
        due=selection_reviews.list_reviews(self.conn,due=True)
        self.assertEqual(len(due),1)
        self.assertIn("12.0000%",due[0]["reason"])
        self.assertIn(user_reason,client.get(f"/selection/{edition}?selected={old['instrument_id']}").text)
        question=lambda w:client.get(f"/questions/{w['question']}/{w['edition']}").text
        self.assertIn("/selection/"+edition,question(due[0]))
        self.assertNotIn(user_reason,question(due[0]))
        self.assertNotIn("2024-09-30",question(old))
        self.assertIn("Open latest evidence",question(old))
        self.assertIn(due[0]["edition"],client.get("/questions/"+old["question"]).text)
        self.save("AMD",q3,100,12)
        proactive.tick(self.conn,at=self.stamp)
        self.assertEqual(selection_reviews.list_reviews(self.conn,due=True)[0]["edition"],due[0]["edition"])
        self.stamp=db.instant("2024-11-02T12:00:00Z")
        self.save("AMD",q3,100000,12000,unit="USD thousand")
        proactive.tick(self.conn,at=self.stamp)
        self.assertEqual(selection_reviews.list_reviews(self.conn,due=True)[0]["edition"],due[0]["edition"])
        self.stamp=db.instant("2024-11-03T12:00:00Z")
        self.save("AMD",q3,100,11)
        proactive.tick(self.conn,at=self.stamp)
        corrected=selection_reviews.list_reviews(self.conn,due=True)
        self.assertEqual((len(corrected),corrected[0]["state"]),(1,"below"))
        self.assertIn("Revised evidence",corrected[0]["reason"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0],0)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_late_history_republication_and_first_fresh_quarter(self):
        edition=self.initial()
        q2=("2024-04-01","2024-06-30")
        q3=("2024-07-01","2024-09-30")
        self.stamp=db.instant("2024-11-04T12:00:00Z")
        self.save("AMD",q3,100,16)
        self.stamp=db.instant("2024-11-10T12:00:00Z")
        selection_reviews.adopt(self.conn,{"selection":edition,"listing":self.items["AMD"]["id"],"key":"watch","threshold":"12"})
        self.stamp=db.instant("2024-11-11T12:00:00Z")
        self.save("AMD",q2,100,15,published="2024-08-05")
        self.save("AMD",q3,100000,16000,unit="USD thousand")
        proactive.tick(self.conn,at=self.stamp)
        self.assertFalse(selection_reviews.list_reviews(self.conn,due=True))
        self.stamp=db.instant("2025-02-10T12:00:00Z")
        self.save("AMD",("2024-10-01","2024-12-31"),100,13)
        proactive.tick(self.conn,at=self.stamp)
        result=selection_reviews.list_reviews(self.conn,due=True)
        self.assertEqual([w["first_period"] for w in result],["2024-12-31"])

    def test_legacy_frozen_comparison_remains_readable(self):
        edition=self.initial()
        record=self.conn.execute("SELECT * FROM selection_editions WHERE id=?",(edition,)).fetchone()
        body=json.loads(record["body"])
        del body["margin_comparable"]
        for row in body["rows"]:
            for name in ("margin","margin_rank","margin_gap","industry_scope"):
                row.pop(name,None)
        original=json.dumps(body)
        with db.write(self.conn):
            self.conn.execute("INSERT INTO selection_editions VALUES(?,?,?,?,?,?,?,?,?)",
                ("old-comparison",record["source_id"],record["cutoff"],record["quarter_end"],record["peers"],
                 "reported-quarterly-revenue-yoy.v1",record["snapshot_id"],record["created_at"],original))
        client=TestClient(web.application(self.path,8765,"key"),base_url="http://127.0.0.1:8765")
        self.addCleanup(client.close)
        response=client.get("/selection/old-comparison",auth=("research","key"))
        self.assertEqual(response.status_code,200)
        self.assertIn("Reported quarterly revenue growth",response.text)
        self.assertIn("30.0000%",response.text)
        self.assertEqual(self.conn.execute("SELECT body FROM selection_editions WHERE id='old-comparison'").fetchone()[0],original)

    def test_direct_margin_must_agree_at_reported_precision(self):
        for symbol,direct in (("AMD","1.00"),("NVDA","12.42")):
            self.save(symbol,self.current,21364,2653,margin=direct)
        for symbol in ("AMD","NVDA"):
            cik,cells=selection.held(self.conn,self.items[symbol]["id"],self.stamp)
            if symbol=="AMD":
                with self.assertRaisesRegex(ValueError,"disagrees"):
                    selection.margin(cells,cik,date.fromisoformat(self.current[1]))
            else:
                self.assertEqual(selection.margin(cells,cik,date.fromisoformat(self.current[1]))[1]["percent"],"12.4181")

    def test_operating_income_uses_the_registered_sec_route_and_filing_locator(self):
        item=self.items["AMD"]
        raw={"cik":int(item["cik"]),"taxonomy":"us-gaap","tag":"OperatingIncomeLoss","units":{"USD":[
            {"start":"2024-01-01","end":"2024-03-31","val":-22000000,"filed":"2024-05-14","form":"10-Q","accn":"0000002488-24-000100"}]}}
        with patch.object(providers,"sec_contact",return_value="test@example.invalid"),patch.object(providers,"_fetch",return_value=json.dumps(raw).encode()) as fetch:
            got=evidence.capture_public(self.conn,item,"sec_operating")
        self.assertEqual(got["status"],"ok",got)
        self.assertTrue(fetch.call_args.args[1].endswith("/us-gaap/OperatingIncomeLoss.json"))
        cell=selection.held(self.conn,item["id"],self.stamp)[1][0]
        self.assertEqual(cell["financial"]["metric"],"operating_income")
        self.assertEqual(cell["locator"],"/units/USD/0/val")
        self.assertEqual(cell["financial"]["value"],"-22000000")

    def test_sec_acceptance_instant_resolves_same_day_condition_after_both_concepts(self):
        edition=self.initial()
        item=self.items["AMD"]
        accession="0000002488-24-000120"
        self.stamp=db.instant("2024-08-05T16:30:00Z")
        selection_reviews.adopt(self.conn,{"selection":edition,"listing":item["id"],"key":"before-publication","threshold":"12"})
        captured={"cik":int(item["cik"]),"filings":{"recent":{"form":["10-Q"],"accessionNumber":[accession],
            "filingDate":["2024-08-05"],"primaryDocument":["report.htm"],"acceptanceDateTime":["2024-08-05T17:00:00Z"]}}}
        with patch.object(providers,"sec_contact",return_value="test@example.invalid"):
            for minute,route,tag,value in (("03","sec",providers.SEC_TAG,100000000),("05","sec_operating","OperatingIncomeLoss",13000000)):
                self.stamp=db.instant("2024-08-05T17:"+minute+":00Z")
                packet={"cik":int(item["cik"]),"taxonomy":"us-gaap","tag":tag,"units":{"USD":[
                    {"start":"2024-04-01","end":"2024-06-30","val":value,"filed":"2024-08-05","form":"10-Q","accn":accession}]}}
                with patch.object(providers,"_fetch",return_value=json.dumps(packet).encode()):
                    self.assertEqual(evidence.capture_public(self.conn,item,route)["status"],"ok")
                proactive.tick(self.conn,at=self.stamp)
            self.assertFalse(selection_reviews.list_reviews(self.conn,due=True))
            self.stamp=db.instant("2024-08-05T17:07:00Z")
            selection_reviews.adopt(self.conn,{"selection":edition,"listing":item["id"],"key":"after-publication","threshold":"11"})
            with patch.object(providers,"_fetch",return_value=json.dumps(captured).encode()):
                self.assertEqual(evidence.capture_public(self.conn,item,"sec_index")["status"],"ok")
            for _ in range(2):
                proactive.tick(self.conn,at=self.stamp)
        due=selection_reviews.list_reviews(self.conn,due=True)
        self.assertEqual([r["threshold"] for r in due],["12"])
        current=selection.held(self.conn,item["id"],self.stamp)[1]
        self.assertEqual({c["first_public_at"] for c in current if c["origin"]=="sec_operating"},{db.instant("2024-08-05T17:00:00Z")})

    def test_original_filing_timestamp_applies_to_form_cells_with_day_precision(self):
        edition=self.initial()
        self.stamp=db.instant("2024-08-05T16:30:00Z")
        selection_reviews.adopt(self.conn,{"selection":edition,"listing":self.items["AMD"]["id"],"key":"known-instant","threshold":"12"})
        self.stamp=db.instant("2024-08-05T17:15:00Z")
        self.save("AMD",("2024-04-01","2024-06-30"),100,13,published="2024-08-05T17:00:00Z",filed="2024-08-05")
        proactive.tick(self.conn,at=self.stamp)
        self.assertEqual([r["threshold"] for r in selection_reviews.list_reviews(self.conn,due=True)],["12"])

    def test_missing_consolidation_and_nonfinancial_scope(self):
        self.save("AMD",self.current,100,10,overrides={"scope":"segment"})
        cik,cells=selection.held(self.conn,self.items["AMD"]["id"],self.stamp)
        with self.assertRaises(ValueError):
            selection.margin(cells,cik,date.fromisoformat(self.current[1]))
        self.save("NVDA",self.current,100,10,overrides={"sic":"6021"})
        cik,cells=selection.held(self.conn,self.items["NVDA"]["id"],self.stamp)
        with self.assertRaisesRegex(ValueError,"nonfinancial"):
            selection.margin(cells,cik,date.fromisoformat(self.current[1]))

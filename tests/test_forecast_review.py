import json
import unittest
from datetime import date,timedelta
from fractions import Fraction
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import db, evidence, forecast_review as review, forecast_sources as sources, selection, web
from tests import test_insight_peer_research as peer


class QuarterlyForecasts(unittest.TestCase):
    def setUp(self):
        self.desk=peer.PeerResearchTests()
        self.desk.setUp()
        self.addCleanup(self.desk.doCleanups)
        self.conn=self.desk.conn
        self.stamp("2024-05-20T12:00:00Z")
        self.edition=self.desk.initial()
        self.client=TestClient(web.application(self.desk.path,8765,"key",csrf="x"),base_url="http://127.0.0.1:8765")
        self.client.auth=("research","key")
        self.client.headers["Origin"]="http://127.0.0.1:8765"
        self.addCleanup(self.client.close)
        self.counter=0

    def stamp(self,value):
        self.desk.stamp=db.instant(value)
        self.conn.execute("UPDATE assistant_profile SET replay_clock=?",(self.desk.stamp,))

    def key(self):
        self.counter+=1
        return "req-"+str(self.counter)

    def enroll(self,symbol="AMD",threshold="12"):
        scope=self.desk.items[symbol]["id"] if symbol else "all"
        values=dict(key=self.key(),scope=scope,selection=self.edition,start="2024-04-01",end="2024-06-30",
                    threshold=threshold,deadline="2024-08-10T12:00:00Z",author="verification")
        page=self.client.post("/actions/forecast-enroll",data={"csrf":"x",**values})
        self.assertEqual(page.status_code,200,page.text[:240])
        self.assertIn("unique issuer events",page.text)
        cohort=page.url.params["cohort"]
        self.assertEqual(review.enroll(self.conn,values),cohort)
        return cohort,self.conn.execute("SELECT event FROM forecast_members WHERE cohort=? ORDER BY position",(cohort,)).fetchone()[0]

    def entry(self,event,p,kind="forecast",**extra):
        form=dict(event=event,key=self.key(),kind=kind,probability=p,reason="Original store cost thesis",next_evidence="Next filing and expense bridge",**extra)
        response=self.client.post("/actions/forecast-note",data={"csrf":"x",**form})
        self.assertEqual(response.status_code,200,response.text[:240])
        self.assertIn("Original store cost thesis",response.text)
        return form

    def test_fixed_quarter_first_forecast_revisions_and_journal(self):
        _,event=self.enroll()
        self.entry(event,"0.8",recorded_at="1999-01-01T00:00:00Z")
        self.entry(event,"0.3")
        self.stamp("2024-07-10T12:00:00Z")
        self.desk.save("AMD",("2024-04-01","2024-06-30"),100,10,published=self.desk.stamp)
        self.assertEqual(review.tick(self.conn),1)
        f=review.result(self.conn,event)
        self.assertEqual((f["outcome"],f["personal_loss"],f["delta"]),(0,Fraction(".64"),"-2"))
        self.assertEqual(f["notes"][0]["entered"],db.instant("2024-05-20T12:00:00Z"))
        self.assertNotEqual(f["notes"][0]["entered"],f["notes"][0]["recorded"])
        self.assertFalse(review.tick(self.conn))
        old=f["revision"]
        self.stamp("2024-10-12T12:00:00Z")
        self.desk.save("AMD",("2024-07-01","2024-09-30"),100,13)
        self.desk.save("AMD",("2024-04-01","2024-06-30"),100,15)
        review.tick(self.conn)
        self.assertEqual(review.result(self.conn,event,old)["latest"]["rate"],"10")
        revised=review.result(self.conn,event)
        self.assertEqual((revised["outcome"],revised["latest"]["rate"]),(0,"15"))
        self.entry(event,"0","reflection")
        self.assertIn("Later reported figures",self.client.get("/forecast/"+event).text)
        self.assertIn("Observation registered",self.client.get("/journal").text)
        self.assertIn("quarterly forecast",self.client.get("/selection/"+self.edition).text)

    def test_earlier_late_arriving_release_same_instant_and_date_only(self):
        _,event=self.enroll()
        self.stamp("2024-07-07T15:00:00Z")
        self.entry(event,"0.8")
        self.stamp("2024-07-15T12:00:00Z")
        self.desk.save("AMD",("2024-04-01","2024-06-30"),100,12,published="2024-07-12T12:00:00Z")
        review.tick(self.conn)
        first=review.result(self.conn,event)
        self.assertEqual(first["outcome"],1)
        self.assertEqual(first["personal_loss"],Fraction(".04"))
        self.stamp("2024-07-16T12:00:00Z")
        self.desk.save("AMD",("2024-04-01","2024-06-30"),200,20,published="2024-07-07")
        review.tick(self.conn)
        second=review.result(self.conn,event)
        self.assertIsNone(second["effective"])
        self.assertIn("uncertain",second["notes"][0]["eligibility"])
        self.assertEqual(review.result(self.conn,event,first["revision"])["outcome"],1)
        self.stamp("2024-07-17T12:00:00Z")
        self.desk.save("AMD",("2024-04-01","2024-06-30"),300,30,published="2024-07-06T12:00:00Z")
        review.tick(self.conn)
        self.assertEqual(review.result(self.conn,event)["notes"][0]["eligibility"],"late")
        self.assertEqual(review.bounds("2024-07-07")[0],db.instant("2024-07-07T04:00:00Z"))

    def test_fixed_slots_missing_quarters_and_paired_scoring(self):
        self.stamp("2024-05-21T12:00:00Z")
        slots=review.fiscal_slots("2024-04-01",self.desk.stamp)
        self.assertEqual((str(slots[0]),str(slots[-1])),("2024-03-31","2022-06-30"))
        for symbol,earnings in (("AMD",[20,10,18]),("NVDA",[5,18,10])):
            for ix,v in zip((0,2,5),earnings):
                end=slots[ix]
                start=review._month_shift(end,-3)+timedelta(days=1)
                self.desk.save(symbol,(str(start),str(end)),100,v,published="2024-05-19T13:00:00Z" if ix else self.desk.stamp)
        group,_=self.enroll(None,threshold="17")
        entries={r["label"]:r["event"] for r in self.conn.execute("SELECT * FROM forecast_members WHERE cohort=?",(group,))}
        for label,p in (("AMD","0.75"),("NVDA","0.80")):
            self.entry(entries[label],p)
        self.entry(entries["MSFT"],"","abstain")
        self.stamp("2024-07-10T14:00:00Z")
        for sym,num in (("AMD",18),("NVDA",9)):
            self.desk.save(sym,("2024-04-01","2024-06-30"),100,num)
        review.tick(self.conn)
        board=review.dashboard(self.conn,group)
        self.assertEqual((board["summaries"][0]["listings"],board["summaries"][0]["abstained"]),(3,1))
        for event in (entries["AMD"],entries["NVDA"]):
            b=board["events"][event]["baseline"]
            self.assertEqual(len(b["slots"]),8)
            self.assertIsNone(b["slots"][1]["report"])
            self.assertEqual(b["probability"],str(Fraction(b["k"]+1,b["n"]+2)))
        self.assertEqual(board["summaries"][0]["personal"],Fraction("0.35125"))

    def test_no_score_for_wrong_duration_scope_revenue_or_time(self):
        _,event=self.enroll()
        self.stamp("2024-07-06T12:00:00Z")
        self.entry(event,"0.9")
        p=("2024-04-01","2024-06-30")
        for index,overrides in enumerate(({"duration":"year_to_date"},{"basis":"non-GAAP"},{"segment":"Retail"})):
            self.desk.save("AMD",p,100+index,10,overrides=overrides)
        self.desk.save("AMD",p,0,10)
        review.tick(self.conn)
        self.assertEqual(review.result(self.conn,event)["state"],"gap")
        self.desk.save("AMD",p,100,12)
        review.tick(self.conn)
        f=review.result(self.conn,event)
        self.assertEqual((f["outcome"],f["notes"][0]["eligibility"]),(1,"late"))

    def test_raw_table_inline_and_retained_full_original(self):
        raw=b"""<table><tr><td colspan="3">CONDENSED CONSOLIDATED STATEMENTS OF INCOME</td></tr>
        <tr><td>in millions</td><td>Three Months Ended</td><td>Nine Months Ended</td></tr>
        <tr><td></td><td>June 30, 2024</td><td>June 30, 2024</td></tr>
        <tr><td>Net sales</td><td>500</td><td>2000</td></tr>
        <tr><td>Operating income</td><td>(10)</td><td>500</td></tr></table>"""
        rows=sources.statement_rows(raw,sources.HD,"2024-04-01","2024-06-30",self.desk.stamp)
        self.assertEqual([f[3]["value"] for f in rows],["500","-10"])
        self.assertFalse(sources.statement_rows(raw,sources.HD,"2024-04-02","2024-06-30",self.desk.stamp))
        ix=b"""<xbrli:context id="c"><xbrli:identifier>354950</xbrli:identifier><xbrli:startDate>2024-07-29</xbrli:startDate>
        <xbrli:endDate>2024-10-27</xbrli:endDate></xbrli:context><xbrli:unit id="u"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
        <ix:nonFraction name="us-gaap:OperatingIncomeLoss" contextRef="c" unitRef="u" scale="6" sign="-">10</ix:nonFraction>"""
        rows=sources.statement_rows(ix,sources.HD,"2024-07-29","2024-10-27",self.desk.stamp)
        self.assertEqual(rows[0][3]["value"],"-10000000")
        self.assertFalse(sources.statement_rows(ix,sources.MSFT,"2024-07-29","2024-10-27",self.desk.stamp))

    def test_earnings_exhibit_units_before_table_merged_cells_and_footnote(self):
        raw=b"""<h2>Condensed Consolidated Statements of Operations</h2><p>(In millions, except shares in thousands)</p>
        <table><tr><td></td><td colspan="2">Three Months Ended</td><td>Six Months Ended</td></tr>
        <tr><td></td><td colspan="2">March 29, 2025</td><td>March 29, 2025</td></tr>
        <tr><td>Products</td><td>76</td><td></td><td>155</td></tr>
        <tr><td>Total net sales (1)</td><td colspan="2">95,359</td><td>219,659</td></tr>
        <tr><td>Operating income</td><td colspan="2">29,589</td><td>72,421</td></tr>
        <tr><td>(1) Net sales by reportable segment:</td></tr>
        <tr><td>Total net sales</td><td>48,299</td><td></td><td>61,122</td></tr></table>"""
        rows=sources.statement_rows(raw,"0000320193","2024-12-29","2025-03-29",self.desk.stamp,prior_ends={"2024-12-28"})
        self.assertEqual([r[1] for r in rows],["95359 USD million","29589 USD million"])
        self.assertEqual(len({r[0] for r in rows}),2)

    def test_paired_arithmetic_uses_identical_two_events(self):
        self.stamp("2024-05-21T12:00:00Z")
        for sym,passes in (("AMD",5),("NVDA",3)):
            for index,end in enumerate(review.fiscal_slots("2024-04-01",self.desk.stamp)):
                start=review._month_shift(end,-3)+timedelta(days=1)
                self.desk.save(sym,(str(start),str(end)),100,13 if index<passes else 11)
        group,_=self.enroll(None)
        events={r["label"]:r["event"] for r in self.conn.execute("SELECT * FROM forecast_members WHERE cohort=?",(group,))}
        self.entry(events["AMD"],"0.75")
        self.entry(events["NVDA"],"0.8")
        self.stamp("2024-07-03T12:00:00Z")
        for sym,amount in (("AMD",12),("NVDA",11)):
            self.desk.save(sym,("2024-04-01","2024-06-30"),100,amount)
        review.tick(self.conn)
        stats=review.dashboard(self.conn,group)["summaries"][0]
        self.assertEqual((stats["paired"],stats["personal"],stats["reference"]),(2,Fraction(".35125"),Fraction(".16")))

    def test_unavailable_earnings_exhibit_only_suspends_its_own_quarter(self):
        _,event=self.enroll()
        self.stamp("2024-07-10T18:30:00Z")
        self.entry(event,"0.8")
        self.stamp("2024-07-12T12:00:00Z")
        self.desk.save("AMD",("2024-04-01","2024-06-30"),100,10)
        review.tick(self.conn)
        old=review.result(self.conn,event)
        listing=self.desk.items["AMD"]["id"]
        url="https://www.sec.gov/Archives/example/ex99.htm"
        meta=dict(kind="exhibit",accession="0000000000-24-000001",published="2024-07-10T12:00:00Z",reported_quarters=["2024-03-31"])
        with db.write(self.conn):
            sources._enqueue(self.conn,event,listing,url,meta,self.desk.stamp)
        review.tick(self.conn)
        self.assertEqual(review.result(self.conn,event)["personal_loss"],Fraction(".64"))
        meta["reported_quarters"]=["2024-06-30"]
        self.conn.execute("UPDATE forecast_source_jobs SET state='deferred',meta=? WHERE event=?",(json.dumps(meta),event))
        review.tick(self.conn)
        uncertain=review.result(self.conn,event)
        self.assertEqual((uncertain["state"],uncertain["effective"],uncertain["personal_loss"]),("uncertain",None,None))
        self.assertEqual(uncertain["latest"]["rate"],"10")
        self.assertEqual(review.result(self.conn,event,old["revision"])["personal_loss"],Fraction(".64"))
        self.stamp("2024-07-13T12:00:00Z")
        # The recovered attachment is a separate immutable original with its SEC acceptance time.
        rows=[]
        for metric,amount in (("revenue","100"),("operating_income","11")):
            f=evidence.revenue("CIK"+self.desk.items["AMD"]["cik"],"Q2 2024","2024-04-01","2024-06-30",amount)
            f.update(metric=metric,scope="consolidated",accession=meta["accession"])
            rows.append((metric,amount,self.desk.stamp,f))
        staged=evidence._stage(self.conn,"full",b"controlled original earnings exhibit")
        with db.write(self.conn) as seq:
            evidence._save(self.conn,seq,listing,"forecast_filing",url,"Exhibit 99.1",staged,rows,self.desk.stamp,
                           published=meta["published"],precision="instant",retention="full")
        review.tick(self.conn)
        latest=review.result(self.conn,event)
        self.assertEqual((latest["state"],latest["first"]["rate"],latest["notes"][0]["eligibility"]),("closed","11","late"))

    def test_official_directory_notice_missing_original_and_unrelated_quarter(self):
        cik=sources.HD
        url="https://ir.homedepot.com/news-releases/2024/11-12-2024-110156861"
        name="The Home Depot Announces Third Quarter Fiscal 2024 Results; Updates Fiscal 2024 Guidance"
        meta=sources.issuer_notice(cik,name,"2024-11-12")
        self.assertEqual(meta["reported_quarters"],["2024-10-27"])
        self.assertEqual(sources.issuer_notice(cik,"Home Depot Announces Fourth Quarter and Fiscal 2024 Results","2025-02-25")["reported_quarters"],["2025-02-02"])
        self.assertNotIn("reported_quarters",sources.issuer_notice(cik,"Home Depot to Host Third Quarter Fiscal 2024 Results Call","2024-11-01"))
        job=dict(url=url,listing="sample",meta=json.dumps(meta))
        later={"first":{"high":"2024-11-19T18:00:00.000000Z"},"sources":[]}
        event=dict(end="2024-10-27",cik=cik)
        self.assertEqual(review._unverified_releases(self.conn,event,later,[job])[0]["title"],name)
        self.assertFalse(review._unverified_releases(self.conn,dict(event,end="2024-07-28"),later,[job]))
        later["sources"]=[{"inputs":[{"source_url":url,"accession":None}]}]
        self.assertFalse(review._unverified_releases(self.conn,event,later,[job]))

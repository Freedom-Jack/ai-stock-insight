import gzip
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import closing
from datetime import date
from unittest.mock import patch

from stockinsight import db, fundamentals, judgments, monitor_feeds, monitor_stream, universe, watch_sources
from stockinsight.agent_tasks import shift


CIK = "0000123456"
FILED = "2026-10-29"
STAMP = db.instant(FILED+"T22:00:00Z")
ACC = "0000123456-26-000987"


def packet(annual=False,tag="Revenues",other="OperatingIncomeLoss",basis="us-gaap",unit="USD"):
    obj = {"cik":123456,"facts":{basis:{}}}
    for concept,amounts in ((tag,(140,100)),(other,(20,-3))):
        rows = [dict(accn=ACC,form="20-F" if annual else "10-Q",filed=FILED,start=f"{year}-"+("01" if annual else "10")+"-01",
                    end=f"{year}-12-31",val=val) for year,val in zip((2025,2024),amounts)]
        obj["facts"][basis][concept] = {"units":{unit:rows}}
    return obj


class Anchors(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(":memory:")))
        self.anchor = dict(issuer_cik=CIK,form="10-Q",filed=FILED,accession=ACC)
        self.date = date(2025,12,31)

    def project(self,obj):
        return fundamentals.extract(gzip.compress(json.dumps(obj).encode()),self.anchor,self.date)

    def test_total_instead_of_narrower_contract_revenue(self):
        obj = packet()
        contract = "RevenueFromContractWithCustomerExcludingAssessedTax"
        narrower = packet(tag=contract)["facts"]["us-gaap"][contract]
        obj["facts"]["us-gaap"][contract] = narrower
        narrower["units"]["USD"][0]["val"] = 13
        rows = self.project(obj)
        self.assertEqual([r["financial"]["tag"] for r in rows[:2]],["Revenues"]*2)
        self.assertEqual([r["text"] for r in rows[:2]],["140","100"])
        narrower["units"]["USD"][1]["val"] = 105
        self.assertEqual(len(self.project(obj)),2)

    def test_same_issuer_period_form_unit_and_baseline(self):
        body = packet()
        self.assertEqual(len(self.project(body)),4)
        with self.assertRaises(ValueError):
            self.project(body|{"cik":9})
        for key,value in (("start","2024-01-01"),("end","2024-11-30"),("filed","2026-10-28"),
                          ("accn","other"),("form","10-K")):
            body = packet()
            body["facts"]["us-gaap"]["Revenues"]["units"]["USD"][1][key]=value
            self.assertEqual([p["financial"]["metric"] for p in self.project(body)],["operating_income"]*2)
        body = packet()
        income = body["facts"]["us-gaap"]["OperatingIncomeLoss"]["units"]
        income["EUR"]=income.pop("USD")
        self.assertEqual(self.project(body),[])
        body = packet()
        sales = body["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
        sales.append(sales[0]|dict(val=1))
        self.assertEqual(len(self.project(body)),2)
        self.anchor["form"]="20-F"
        observed = self.project(packet(True,"Revenue","ProfitLossFromOperatingActivities","ifrs-full","EUR"))
        self.assertEqual(len(observed),4)
        self.assertEqual(observed[0]["financial"]["duration"],"fiscal_year")

    def test_fetch_only_when_due_verify_cutoff_and_next_accession(self):
        self.enterContext(patch.dict(os.environ,STOCKINSIGHT_SEC_CONTACT="example@example.org",STOCKINSIGHT_ISSUER_FACTS="1"))
        universe.import_snapshot(self.conn,b"ticker\nEX",complete=True)
        source=monitor_feeds.source_for_issuer(CIK)
        def filing(at,acc):
            with db.write(self.conn):
                monitor_stream.record(self.conn,source,dict(title="10-Q · Example",form="10-Q",external_id=acc,
                    text="10-Q",published_at=at,occurred_at=FILED),b"index",at,[],baseline=True)
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn,[("EX","NASDAQ","STK","Example")],"nasdaq")
            watch_sources._apply_directory(self.conn,[("NASDAQ","EX",CIK,"Example")],"sec")
        filing(shift(STAMP,-180),ACC)
        key = universe.active_instruments(self.conn)[0]["id"]
        with patch.object(fundamentals,"now",return_value=STAMP), patch.object(fundamentals,"_ending",return_value=self.date), \
                patch.object(watch_sources,"get_bytes",return_value=json.dumps(packet()).encode()) as read:
            self.assertTrue(fundamentals.refresh(self.conn))
            self.assertFalse(fundamentals.refresh(self.conn))
            self.assertEqual(read.call_count,1)
        record = fundamentals.read(self.conn,CIK,STAMP)
        self.assertEqual(record["status"],"ready")
        self.assertEqual(record["metrics"]["revenue"]["percent_change"],"40")
        self.assertIsNone(record["metrics"]["operating_income"]["percent_change"])
        self.assertEqual(record["operating_margin"]["change_pp"],"17.29")
        self.assertEqual(fundamentals.read(self.conn,CIK,shift(STAMP,-1))["status"],"pending")
        with patch.object(judgments,"now",return_value=STAMP):
            self.assertEqual(judgments.company(self.conn,key)["accounts"],record)
        filing(shift(STAMP,60),ACC[:-1]+"8")
        later = shift(STAMP,140)
        self.assertNotIn("metrics",fundamentals.read(self.conn,CIK,later))
        with patch.object(fundamentals,"now",return_value=later), patch.object(fundamentals,"_ending",return_value=self.date), \
                patch.object(watch_sources,"get_bytes",side_effect=watch_sources.SourceHTTPError(429,"600")):
            self.assertTrue(fundamentals.refresh(self.conn))
            self.assertEqual(fundamentals.read(self.conn,CIK,later)["status"],"gap")
            self.assertEqual(self.conn.execute("SELECT next_at FROM external_cooldowns WHERE provider='SEC'").fetchone()[0],
                             shift(later,600))


def inline_source(*,title="Class A Common Stock",listing="NEW YORK STOCK EXCHANGE",symbol="EX"):
    rows = [f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:x="http://www.xbrl.org/2003/instance"
        xmlns:iso="http://www.xbrl.org/2003/iso4217" xmlns:dei="http://xbrl.sec.gov/dei/2025"
        xmlns:fmt="http://www.xbrl.org/inlineXBRL/transformation/2022-02-16"
        xmlns:i="https://xbrl.ifrs.org/taxonomy/2025-03-27/ifrs-full">
        <x:unit id="price"><x:measure>iso:JPY</x:measure></x:unit>"""]
    for year,segment in [(2025,""),(2024,""),(2025,"<x:segment/>")]:
        ref=f"c{year}"+("s" if segment else "")
        rows.append(f"""<x:context id="{ref}"><x:entity><x:identifier scheme="http://www.sec.gov/CIK">{CIK}</x:identifier>
        {segment}</x:entity><x:period><x:startDate>{year}-01-01</x:startDate><x:endDate>{year}-12-31</x:endDate></x:period>
        </x:context>""")
        for tag,amount in [("Revenue","9" if segment else "1,100" if year==2025 else "1,000"),
                           ("ProfitLossFromOperatingActivities","110" if year==2025 else "100")]:
            sign = 'sign="-"' if tag!="Revenue" and year==2024 else ""
            rows.append(f"""<ix:nonFraction id="{tag}{ref}" contextRef="{ref}" unitRef="price" name="i:{tag}"
                    format="fmt:num-dot-decimal" scale="6" {sign}><span>{amount}</span></ix:nonFraction>""")
    for name,value in [("DocumentType","20-F"),("Security12bTitle",title),("TradingSymbol",symbol),
                       ("SecurityExchangeName",listing)]:
        rows.append(f'<ix:nonNumeric name="dei:{name}" id="{name}" contextRef="c2025">{value}</ix:nonNumeric>')
    return ("".join(rows)+"</html>").encode()


class PrimaryFiling(unittest.TestCase):
    def test_no_inferred_class_or_values_outside_context(self):
        filing = dict(issuer_cik=CIK,form="20-F",filed=FILED,accession=ACC)
        end = date(2025,12,31)
        def read(body):
            doc = fundamentals.inline_xbrl.Instance(body,CIK)
            return doc.cover(filing,end),fundamentals._comparable(doc.durations(filing),filing,end,inline=True)
        issue,facts = read(inline_source())
        self.assertEqual(issue[0]["security_type"],"STK")
        self.assertEqual([r["text"] for r in facts],["1100000000","1000000000","110000000","-100000000"])
        self.assertEqual(facts[0]["locator"],"#Revenuec2025")
        self.assertEqual(read(inline_source(title="American Depositary Shares"))[0][0]["security_type"],"ADR")
        self.assertFalse(read(inline_source(title="Warrants to purchase common shares"))[0])
        self.assertFalse(read(inline_source(listing="Other"))[0])
        self.assertFalse(read(inline_source().replace(b'contextRef="c2025">EX',b'contextRef="c2025s">EX'))[0])
        self.assertEqual(read(inline_source().replace(CIK.encode(),b"45")),([],[]))
        self.assertFalse(read(inline_source().replace(b"ifrs.org",b"fake.org"))[1])
        self.assertFalse(read(inline_source().replace(b"num-dot-decimal",b"num-comma-decimal"))[1])
        with self.assertRaises(ValueError):
            read(b"<!DOCTYPE foo>"+inline_source())

    def test_primary_fallback_retains_aggregate_gap_and_effective_listing(self):
        conn=self.enterContext(closing(db.connect(":memory:")))
        self.enterContext(patch.dict(os.environ,STOCKINSIGHT_SEC_CONTACT="example@example.org",STOCKINSIGHT_ISSUER_FACTS="1"))
        universe.import_snapshot(conn,b"ticker\nEX",complete=True)
        source = monitor_feeds.source_for_issuer(CIK)
        url = "https://www.sec.gov/Archives/edgar/data/123456/"+ACC.replace("-","")+"/annual.htm"
        with db.write(conn):
            watch_sources._apply_directory(conn,[("EX","NYSE",None,"Example Ltd.")],"nasdaq")
            watch_sources._apply_directory(conn,[("NYSE","EX",CIK,"Example")],"sec")
            monitor_stream.record(conn,source,dict(title="20-F · Example",form="20-F",external_id=ACC,url=url,
                text="Example",published_at=shift(STAMP,-120),occurred_at=FILED),b"index",STAMP,[],baseline=True)
        self.assertEqual(universe.active_instruments(conn)[0]["resolution_status"],"issuer_matched")
        with patch.object(fundamentals,"now",return_value=STAMP) as time, \
                patch.object(fundamentals,"_ending",return_value=date(2025,12,31)), \
                patch.object(watch_sources,"get_bytes",side_effect=[b'{"cik":123456,"facts":{}}',
                    gzip.compress(inline_source(title="American Depositary Shares"))]) as fetch:
            self.assertTrue(fundamentals.refresh(conn))
            time.return_value=shift(STAMP,13)
            with patch.object(universe,"now",return_value=time.return_value):
                self.assertTrue(fundamentals.refresh(conn))
            self.assertEqual(fetch.call_args.args[0],url)
            self.assertEqual(universe.active_instruments(conn)[0]["resolution_status"],"resolved")
            with db.write(conn), patch.object(universe,"now",return_value=time.return_value):
                watch_sources._apply_directory(conn,[("EX","NYSE","STK","Example Common Stock")],"nasdaq")
                self.assertEqual(universe.active_instruments(conn)[0]["security_type"],"ADR")
                supplied = {f:None for f in universe.FIELDS} | dict(ticker="EX",security_type="STK")
                key,values,cik,_,state = universe._identity(conn,supplied,"other")
                self.assertEqual((values["security_type"],cik,state),("STK",CIK,"issuer_matched"))
            self.assertEqual(fundamentals.read(conn,CIK,STAMP)["status"],"gap")
            summary = fundamentals.read(conn,CIK,time.return_value)
            self.assertEqual(summary["status"],"ready")
            self.assertEqual(summary["origin"],"sec_inline")
            self.assertEqual(summary["metrics"]["revenue"]["unit"],"JPY")
            self.assertIsNone(universe.filing_security(conn,CIK,"EX","NASDAQ",time.return_value))
            self.assertIsNone(universe.filing_security(conn,CIK,"EX","NYSE",shift(STAMP,451*86400)))
            time.return_value=shift(STAMP,48)
            self.assertFalse(fundamentals.refresh(conn))

    def test_foreign_common_stock_cannot_stand_in_for_depositary_receipt(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        c = self.enterContext(closing(db.connect(folder/"test.sqlite3")))
        universe.import_snapshot(c,b"ticker\nEX",complete=True)
        words="Our ADSs are listed on the NYSE with the symbol EX."
        raw=inline_source().replace(b"</html>",words.encode()+b"</html>")
        title="SEC XBRL · 20-F · "+ACC
        document=fundamentals.evidence.capture(c,issuer_cik=CIK,source_url="https://www.sec.gov/Archives/annual.htm",
            origin="sec_inline",published_at=STAMP,raw=raw,retention="full",title=title,
            passages=[dict(locator="#title",text="Common Stock")])
        with db.write(c):
            watch_sources._apply_directory(c,[("EX","NYSE",None,"Example")],"nasdaq")
            watch_sources._apply_directory(c,[("NYSE","EX",CIK,"Example")],"sec")
            c.execute("INSERT INTO filing_extracts VALUES(?,?,?,?,?,?,?,?,?)",
                      (CIK,ACC,STAMP,STAMP,1,None,document["document_id"],None,None))
            c.execute("INSERT INTO filing_securities VALUES(?,?,?,?,?,?)",
                      (CIK,ACC,"EX","NYSE","STK",json.dumps(document["passage_ids"])))
            universe.reconcile_directory(c)
        self.assertEqual(universe.active_instruments(c)[0]["resolution_status"],"issuer_matched")
        for bad in (words+" extra",words.replace("EX","BAD"),words.replace("NYSE","NASDAQ")):
            with self.assertRaises(ValueError):
                fundamentals.confirm_depositary(c,ACC,"EX",bad)
        with patch.object(universe,"now",return_value=shift(STAMP,2)), \
                patch.object(fundamentals.evidence,"now",return_value=shift(STAMP,2)):
            link=fundamentals.confirm_depositary(c,ACC,"EX",words)
            self.assertEqual(link,fundamentals.confirm_depositary(c,ACC,"EX",words))
        self.assertEqual(universe.active_instruments(c)[0]["security_type"],"ADR")
        self.assertIsNone(universe.filing_security(c,CIK,"EX","NYSE",STAMP))
        self.assertEqual(universe.filing_security(c,CIK,"EX","NYSE",shift(STAMP,2))["review_id"],link["passage_id"])

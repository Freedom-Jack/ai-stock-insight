import json
import os
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from stockinsight import continuity, db, evidence, fund_filings as adapter, funds, judgments, universe, watch_sources
from stockinsight.agent_tasks import shift


WHEN = db.instant("2026-11-01T13:00:00Z")
SERIES = "S000000123"
SHARES = "C000000987"
CIK = "0000000123"
ACC = "0000000123-26-001234"


def catalog(same=False):
    data = [[123,SERIES,SHARES,"AA"],[123,"S000000456","C000000456","BB"]]
    if same:
        data.append([123,"S000000321","C000000321","AA"])
    raw = json.dumps(dict(fields=["cik","seriesId","classId","symbol"],data=data)).encode()
    return adapter.directory(raw),evidence.SourceBody(raw),WHEN


def atom(acc=ACC,date="2026-10-31T14:00:00-04:00"):
    return f"""<feed xmlns="http://www.w3.org/2005/Atom"><company-info><cik>{CIK}</cik></company-info>
        <entry><updated>{date}</updated><content>
        <accession-number>{acc}</accession-number><filing-type>NPORT-P</filing-type>
        <filing-date>2026-10-31</filing-date><filing-href>{adapter.path(CIK,acc)}{acc}-index.htm</filing-href>
        </content></entry></feed>""".encode()


def xml(series=SERIES,share=SHARES,day="2026-09-30",weight=70):
    lines = ""
    for code,pct,cat in (("US0378331005",weight,"EC"),("US5949181045",90-weight,"EC"),("US0378331005",10,"DE")):
        lines+=f"""<invstOrSec><name>Issuer</name><title>Example</title><identifiers>
        <isin value="{code}"/></identifiers><valUSD>{pct*10}</valUSD><pctVal>{pct}</pctVal>
        <payoffProfile>Long</payoffProfile><assetCat>{cat}</assetCat></invstOrSec>"""
    return f"""<edgarSubmission xmlns="http://www.sec.gov/edgar/nport">
        <headerData><submissionType>NPORT-P</submissionType><isConfidential>false</isConfidential>
        <filerInfo><filer><issuerCredentials><cik>123</cik></issuerCredentials></filer>
        <seriesClassInfo><seriesId>{series}</seriesId><classId>{share}</classId></seriesClassInfo>
        </filerInfo></headerData>
        <formData><genInfo><regCik>{CIK}</regCik><seriesName>Registered series</seriesName>
        <seriesId>{series}</seriesId><repPdDate>{day}</repPdDate></genInfo>
        <fundInfo><netAssets>1000</netAssets></fundInfo><invstOrSecs>{lines}</invstOrSecs>
        </formData></edgarSubmission>""".encode()


class FundReports(TestCase):
    def setUp(self):
        self.c = self.enterContext(closing(db.connect(":memory:")))
        self.stamp = WHEN
        self.enterContext(patch.dict(os.environ,STOCKINSIGHT_SEC_CONTACT="test@example.org",STOCKINSIGHT_FUND_REPORTS="1"))
        for mod in (universe,funds,judgments):
            self.enterContext(patch.object(mod,"now",side_effect=lambda:self.stamp))
        universe.import_snapshot(self.c,b"ticker\nAA\nBB\nTT",complete=True)
        with db.write(self.c):
            watch_sources._apply_directory(self.c,[(s,"ARCA","ETF","Example") for s in ("AA","BB","TT")],"nasdaq")
            watch_sources._apply_directory(self.c,[("NYSE","TT",CIK,"Trust")],"sec")
            funds.save_directory(self.c,catalog())
        who=universe.active_instruments(self.c)
        self.rows={r["ticker"]:r for r in who}
        self.c.executemany("INSERT INTO feed_state(source_id,next_due,coverage) VALUES(?,?,'ok')",
            [(k,shift(WHEN,86400)) for k,*_ in funds.checks(who)])

    def add(self,ticker,raw,index=None):
        with patch.object(watch_sources,"get_bytes",side_effect=[index or atom(),raw]), patch.object(funds.time,"sleep"):
            p=funds.fetch(self.c,self.rows[ticker])
        with db.write(self.c):
            return funds.save(self.c,p)

    def test_identity_dates_coverage_and_comparison(self):
        row=self.rows["AA"]
        target=funds._target(self.c,row)
        self.assertIn(SERIES,adapter.selector(target))
        entry,=adapter.selection(atom(),target,WHEN)
        for bad in (xml("S000000456"),xml(share="C000000321"),xml(day="2026-11-30"),b"<!DOCTYPE foo>"+xml(),
                    xml().replace(b"<regCik>0000000123",b"<regCik>1234"),xml().replace(b"false",b"true")):
            with self.assertRaises(ValueError):
                adapter.portfolio(bad,entry,target)
        with self.assertRaises(ValueError):
            adapter.selection(atom(date="2026-12-01T00:00:00Z"),target,WHEN)
        base=xml().replace(b"<valUSD>700",b"<valUSD>900")
        info,_,_=adapter.portfolio(base,entry,target)
        self.assertEqual(info["unverified"],1)
        self.assertFalse(info["comparable"])
        self.assertEqual(self.add("AA",xml()),(0,None))
        self.add("BB",xml("S000000456","C000000456",weight=40),atom("0000000123-26-001237"))
        self.assertFalse(self.c.execute("SELECT 1 FROM event_versions").fetchone())
        profile=judgments.company(self.c,row["id"])
        self.assertFalse(profile["issuer_cik"])
        report=profile["fund"]
        self.assertEqual(report["status"],"reported")
        self.assertEqual((report["top_pct"],report["identified_pct"],report["excluded"]),("90.00","90.00",1))
        self.assertEqual((report["overlaps"][0]["weight"],report["overlaps"][0]["count"]),("60.00",2))
        self.c.execute("UPDATE feed_state SET last_success=?",(WHEN,))
        self.c.execute("UPDATE feed_state SET coverage='degraded' WHERE source_id=?",(funds.key(self.rows["BB"]),))
        self.assertEqual(judgments.company(self.c,row["id"])["fund"]["overlaps"],[])
        state,failing,limits = continuity.feed_coverage(self.c,WHEN,dict(ready=0))
        self.assertEqual((state["healthy"],failing), (3,0))
        self.assertTrue(any("1 只基金" in s for s in limits))
        self.c.execute("UPDATE feed_state SET coverage='ok'")
        self.assertEqual(evidence.passage(self.c,report["refs"][3],cutoff=WHEN)["text"],"70")
        self.assertFalse(funds.read(self.c,row,shift(WHEN,-1),{})["status"]=="reported")
        self.stamp=shift(WHEN,60)
        latest=atom("0000000123-26-001238","2026-10-31T19:00:00Z")
        self.assertEqual(self.add("AA",xml(day="2026-10-31"),latest),(1,None))
        self.assertEqual(self.add("AA",xml(day="2026-10-31"),latest),(0,None))
        self.assertEqual(judgments.company(self.c,row["id"])["fund"]["overlaps"],[])
        event,=self.c.execute("SELECT lane,kind,admission_reason FROM event_versions")
        self.assertEqual(tuple(event),("batch","fund_filing","fund_disclosure"))
        with db.write(self.c):
            funds.save_directory(self.c,catalog(same=True))
        self.assertIsNone(funds._target(self.c,row))
        self.assertEqual(judgments.company(self.c,row["id"])["fund"]["status"],"unknown")

    def test_single_trust_crosscheck(self):
        data=dict(cik=CIK,tickers=["TT"],exchanges=["NYSE"],filings=dict(recent=dict(form=["8-K"],
              acceptanceDateTime=[shift(WHEN,-100)],filingDate=["2026-10-30"],items=["8.01"],
              reportDate=["2026-10-29"],primaryDocument=["abc.htm"],accessionNumber=[ACC])))
        target=funds._target(self.c,self.rows["TT"])
        self.assertIsNone(target["series"])
        with self.assertRaises(ValueError):
            adapter.selection(json.dumps(data|dict(tickers=["TT","AA"])),target,WHEN)
        with self.assertRaises(ValueError):
            adapter.selection(json.dumps(data|dict(exchanges=["NASDAQ"])),target,WHEN)
        self.add("TT",b"",json.dumps(data).encode())
        view=judgments.company(self.c,self.rows["TT"]["id"])["fund"]
        self.assertEqual(view["status"],"trust")
        self.assertEqual(view["filings"][0]["accession"],ACC)
        self.assertNotIn("top",view)

    def test_directory_guard_and_opt_out(self):
        self.assertTrue(adapter._isin("US0378331005"))
        self.assertFalse(adapter._isin("US0378331000"))
        self.assertFalse(adapter._isin("not a code"))
        with patch.dict(os.environ,STOCKINSIGHT_FUND_REPORTS="0"):
            self.assertFalse(list(funds.checks(self.rows.values())))

"""Annual customer discovery enters through the saved scope and the ordinary SEC adapter."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from stockinsight import backup, customer_filings, customer_research, db, evidence, goals, priorities, providers, sec_directory, universe, web
from tests.test_insight_watchlist_selection import submissions


ISSUER="0000313927"
PEER="0000104169"
ANNUAL=("10-K","2025-02-13","0000950170-25-019801","chd-20241231.htm","2025-02-13T20:36:46Z","")
AMEND=("10-K/A","2025-02-22","0000950170-25-029801","chd-amend.htm","2025-02-22T16:00:00Z","")
RELEASE=("8-K","2025-02-20","0000104169-25-000010","wmt-8k.htm","2025-02-20T12:30:00Z","2.02,9.01")


def filing(cik, text, *, kind="10-K", period="2024-12-31"):
    return (f'<html><body><ix:nonnumeric name="dei:EntityCentralIndexKey">{cik}</ix:nonnumeric>'
            f'<ix:nonnumeric name="dei:DocumentType">{kind}</ix:nonnumeric>'
            f'<ix:nonnumeric name="dei:DocumentPeriodEndDate">{period}</ix:nonnumeric>{text}</body></html>').encode()


def archive(cik,record):
    return f"/Archives/edgar/data/{int(cik)}/{record[2].replace('-','')}/{record[3]}"


class CustomerResearchTests(unittest.TestCase):
    def setUp(self):
        scope=self.enterContext(ExitStack())
        root=Path(scope.enter_context(tempfile.TemporaryDirectory()))
        self.path=root/"research.sqlite3"
        self.conn=scope.enter_context(closing(db.connect(self.path)))
        self.at=db.instant("2025-02-14T12:00:00Z")
        self.packet={sec_directory.PATH:json.dumps({"fields":["cik","name","ticker","exchange"],
            "data":[[313927,"Church & Dwight Co., Inc.","CHD","NYSE"],[104169,"Walmart Inc.","WMT","NYSE"],
                    [1997103,"Kestrel Panel Systems Ltd.","KPS","Nasdaq"]]}).encode()}
        self.hits=[]
        def transport(host,path,**kw):
            self.hits.append((host,path))
            value=self.packet.get(path)
            if isinstance(value,Exception):
                raise value
            if value is None:
                raise AssertionError("Unexpected public request "+path)
            return value
        scope.enter_context(patch.object(providers,"_fetch",side_effect=transport))
        scope.enter_context(patch.object(providers,"sec_contact",return_value="test@example.invalid"))
        scope.enter_context(patch.object(evidence,"now",side_effect=lambda:self.at))
        scope.enter_context(patch.object(sec_directory,"now",side_effect=lambda:self.at))
        scope.enter_context(patch.object(customer_research.time,"sleep"))
        universe.import_snapshot(self.conn,b"ticker,listing_exchange,security_type,currency\nCHD,NYSE,STK,USD",source_id="consumer",complete=True)
        sec_directory.tick(self.conn)
        self.listing=universe.active_instruments(self.conn)[0]
        self.client=TestClient(web.application(self.path,8765,"test",csrf="key"),base_url="http://127.0.0.1:8765")
        scope.callback(self.client.close)
        self.client.auth=("research","test")
        self.client.headers["Origin"]="http://127.0.0.1:8765"
        self.goal=customer_research.start(self.conn,{"key":"look","scope":"source:consumer","since":"2025-02-01","daily_limit":"4"},at=self.at)
        self.doc=filing(ISSUER,"<p>Sales to our largest customer, Walmart Inc. and its affiliates, accounted for 23%, 23% and 24% of our consolidated net sales in 2024, 2023 and 2022, respectively.</p>")
        self.packet[archive(ISSUER,ANNUAL)]=self.doc

    def capture(self,*records):
        self.packet["/submissions/CIK"+ISSUER+".json"]=submissions(ISSUER,records)
        result=evidence.capture_public(self.conn,self.listing,"sec_index")
        self.assertEqual(result["status"],"ok",result)

    def tick(self,stamp):
        self.at=db.instant(stamp)
        return customer_research.tick(self.conn,at=self.at)

    def test_discover_follow_once_and_track_without_external_membership(self):
        self.at=db.instant("2025-02-14T12:01:00Z")
        self.capture(ANNUAL)
        self.tick("2025-02-14T12:01:02Z")
        view=customer_research.dashboard(self.conn)
        self.assertEqual([r["info"]["cik"] for r in view["leads"]],[PEER],view["tasks"])
        lead=view["leads"][0]
        self.assertEqual(lead["info"]["rates"],{"2024":"23","2023":"23","2022":"24"})
        self.assertEqual(evidence.document_bytes(self.conn,self.listing["id"],lead["document"]),self.doc)
        self.assertTrue(any(x.get("customer_lead")==lead["id"] for x in priorities.dashboard(self.conn,at=self.at)["cards"]))
        self.assertIn("Walmart",self.client.get("/discovery").text)
        self.assertEqual(len(universe.active_instruments(self.conn)),1)
        form={"lead":lead["id"],"version":lead["latest"],"csrf":"key"}
        customer_research.action(self.conn,"customer-follow",form,at=self.at)
        self.packet["/submissions/CIK"+PEER+".json"]=submissions(PEER,[RELEASE])
        self.tick("2025-02-14T12:02:00Z")
        self.assertEqual(customer_research.dashboard(self.conn)["leads"][0]["followers"][0]["state"],"waiting")
        self.assertNotIn(("www.sec.gov",archive(PEER,RELEASE)),self.hits)
        customer_research.action(self.conn,"customer-follow",form,at=db.instant("2025-02-21T12:00:00Z"))
        self.packet[archive(PEER,RELEASE)]=filing(PEER,'<a href="ex99-1.htm">Exhibit 99.1</a>',kind="8-K")
        self.packet[archive(PEER,RELEASE).replace("wmt-8k.htm","ex99-1.htm")]=b"<p>Global inventory was up 2.8% from last year.</p>"
        self.tick("2025-02-21T12:01:00Z")
        follower=customer_research.dashboard(self.conn)["leads"][0]["followers"][0]
        self.assertIn("2.8%",follower["text"],follower)
        self.assertIn("remain unknown",follower["detail"])
        self.assertEqual(follower["published"],db.instant(RELEASE[4]))
        self.assertEqual(self.client.post("/actions/customer-adopt",data=form).status_code,200)
        self.assertEqual([r["ticker"] for r in universe.active_instruments(self.conn)],["CHD"])
        with closing(db.connect(self.path)) as again:
            self.assertEqual(customer_research.dashboard(again)["leads"][0]["decision"],"adopted")
            self.assertEqual(again.execute("SELECT count(*) FROM customer_leads").fetchone()[0],1)

    def test_failed_filing_retry_budget_dedup_and_dismissed_revision(self):
        self.at=db.instant("2025-02-23T12:00:00Z")
        duplicate=("10-K/A","2025-02-21","0000950170-25-028801","same.htm","2025-02-21T16:00:00Z","")
        self.capture(ANNUAL,duplicate,AMEND)
        self.packet[archive(ISSUER,duplicate)]=self.doc
        self.packet[archive(ISSUER,AMEND)]=providers.SourceError("rate_limited","Test publisher limit","2025-02-23T13:00:00.000000Z")
        self.tick("2025-02-23T12:00:02Z")
        lead=customer_research.dashboard(self.conn)["leads"][0]
        customer_research.action(self.conn,"customer-dismiss",{"lead":lead["id"],"version":lead["latest"]},at=self.at)
        self.tick("2025-02-23T12:00:05Z")
        self.assertEqual(customer_research.dashboard(self.conn)["leads"][0]["decision"],"dismissed")
        self.tick("2025-02-23T12:00:08Z")
        task=self.conn.execute("SELECT * FROM customer_tasks WHERE accession=?",(AMEND[2],)).fetchone()
        self.assertEqual((task["state"],task["due"]),("deferred",db.instant("2025-02-23T13:00:00Z")))
        self.packet[archive(ISSUER,AMEND)]=filing(ISSUER,
            "<p>This amendment corrects our major customer note. Walmart Inc. accounted for 27% of our fiscal 2024 consolidated net sales, instead of the 23% originally reported.</p>")
        self.tick("2025-02-23T12:59:00Z")
        self.assertEqual(sum(path==archive(ISSUER,AMEND) for _,path in self.hits),1)
        self.tick("2025-02-23T13:00:01Z")
        current=customer_research.dashboard(self.conn)["leads"][0]
        self.assertEqual((current["id"],current["decision"],current["info"]["rates"]["2024"]),(lead["id"],"open","27"))
        self.assertEqual(self.conn.execute("SELECT count(DISTINCT edition) FROM customer_versions").fetchone()[0],2)
        self.assertTrue(any(v["info"]["rates"].get("2024")=="23" for v in current["versions"]))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM goal_runtime_usage").fetchone()[0],4)

    def test_capacity_releases_first_window_and_one_copy_survives_backup(self):
        self.at=db.instant("2025-02-23T12:00:00Z")
        self.capture(ANNUAL,AMEND)
        self.packet[archive(ISSUER,AMEND)]=(self.doc.replace(b"23%, 23%",b"25%, 23%")+
                                            b"<!--"+b"x"*2_100_000+b"-->")
        customer_research.start(self.conn,{"key":"second","scope":"watchlist","daily_limit":"1"},at=self.at)
        with patch("stockinsight.proactive.GLOBAL_DAILY_LIMIT",1):
            self.tick("2025-02-23T12:00:03Z")
            self.tick("2025-02-23T12:00:06Z")
            queued=self.conn.execute("SELECT due,state,detail FROM customer_tasks WHERE accession=?",(AMEND[2],)).fetchone()
            self.assertEqual(tuple(queued)[:2],(db.instant("2025-02-24T05:00:00Z"),"deferred"))
            self.assertEqual(self.conn.execute("SELECT count(*) FROM goal_runtime_usage").fetchone()[0],1)
            self.tick("2025-02-24T00:00:00Z")
            self.assertEqual(self.conn.execute("SELECT count(*) FROM goal_runtime_usage").fetchone()[0],1)
            self.tick("2025-02-24T05:00:00Z")
        self.assertEqual(sum(path==archive(ISSUER,ANNUAL) for _,path in self.hits),1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM customer_tasks").fetchone()[0],2)
        view=customer_research.dashboard(self.conn)
        lead=view["leads"][0]
        self.assertEqual((lead["info"]["rates"]["2024"],view["counts"]["read"]),("25",2))
        with tempfile.TemporaryDirectory() as scratch:
            copy=backup.create(self.path,Path(scratch)/"archive")
            with closing(db.connect(copy/"research.sqlite3")) as offline:
                self.assertIsNone(customer_research.tick(offline))
                self.assertEqual(customer_research.dashboard(offline)["leads"][0]["latest"],lead["latest"])
                self.assertEqual(evidence.document_bytes(offline,self.listing["id"],lead["document"]),self.packet[archive(ISSUER,AMEND)])

    def test_industry_direction_two_customers_anonymous_and_similar_names(self):
        names=[dict(name="Ash Harbor Inc.",cik="1"),dict(name="Blue Ridge Corporation",cik="2"),
               dict(name="North Bay Inc.",cik="3"),dict(name="North Bay Ltd.",cik="4")]
        raw=filing(ISSUER,"<p>Our customers Ash Harbor and Blue Ridge accounted for 18% and 11% of our consolidated revenue, respectively.</p>"
            "<p>Customer A accounted for 21% of our revenue.</p><p>North Bay was our largest customer, accounting for 15% of total sales.</p>"
            "<p>Ash Harbor is a potential customer accounting for 25% of our revenue forecast.</p>"
            "<p>Blue Ridge ceased to be a customer; it formerly represented 34% of our sales.</p>"
            "<p>Our supplier Ash Harbor accounted for 88% of our purchases.</p>")
        items=customer_filings.customers(customer_filings.read(raw,ISSUER,annual=True),ISSUER,names,"2024-12-31")
        self.assertEqual({x["cik"]:x["rates"]["2024"] for x in items if x["cik"]},{"1":"18","2":"11"})
        self.assertEqual({x["kind"] for x in items},{"confirmed","ambiguous","anonymous"})
        self.assertTrue(all(x["cik"] is None for x in items if x["name"]=="North Bay"))

    def test_subsidiary_brand_requires_an_explicit_group_link_and_one_customer_can_span_sentences(self):
        directory=[dict(name="Acme Corporation",cik="12"),dict(name="Hillside Inc.",cik="18")]
        raw=filing(ISSUER,"<p>Our largest customer, Acme Distribution Ltd., accounted for 19% of our consolidated revenue in 2024.</p>"
            "<p>Hillside is our largest customer. Sales to this customer represented 22% of net sales in 2024.</p>")
        items=customer_filings.customers(customer_filings.read(raw,ISSUER),ISSUER,directory,"2024-12-31")
        self.assertFalse(any(r["cik"]=="12" for r in items))
        self.assertTrue(any(r["name"].startswith("Acme Distribution") and not r["cik"] for r in items))
        self.assertEqual(next(r["rates"] for r in items if r["cik"]=="18"),{"2024":"22"})
        grouped=filing(ISSUER,"<p>Our largest customer, Hill Markets LLC, a subsidiary of Acme Corporation, accounted for 20% of our consolidated revenue during 2024.</p>")
        fact=customer_filings.customers(customer_filings.read(grouped,ISSUER),ISSUER,directory,"2024-12-31")[0]
        self.assertEqual((fact["name"],fact["cik"]),("Hill Markets LLC","12"))

    def test_customer_shares_keep_period_specific_bounds(self):
        raw=filing(ISSUER,"<p>Our largest customer, Hillside Inc., accounted for at least 20% and about 18% of consolidated revenue in 2024 and 2023, respectively.</p>")
        item=customer_filings.customers(customer_filings.read(raw,ISSUER),ISSUER,
                                        [dict(name="Hillside Inc.",cik="18")],"2024-12-31")[0]
        summary=customer_research.describe(item,"ISS")
        self.assertIn("2024: at least 20%",summary)
        self.assertIn("2023: about 18%",summary)
        self.assertNotIn("percentage points",summary)

    def test_omitted_sales_in_performance_metrics_and_actual_reported_revenue(self):
        raw=filing(ISSUER,"<p>Emerging revenue growth included communications products (excluding products sold to our largest customer) and audio products.</p>"
                   "<p>The incentive target was 14% revenue growth excluding sales to our largest customer.</p>"
                   "<p>Sales to our largest customer were excluded from the revenue performance goal of 13%.</p>"
                   "<p>One customer accounted for 12% of our revenue in 2024.</p>")
        facts=customer_filings.customers(customer_filings.read(raw,ISSUER),ISSUER,[],"2024-12-31")
        self.assertEqual([(f["kind"],f["rates"]) for f in facts],[("anonymous",{"2024":"12"})])
        release=filing(ISSUER,"<p>Inventory risks remain. The dividend was $1.</p>"
                       "<p>Services revenue of $4 billion was recorded.</p>"
                       "<p>The Company posted quarterly revenue of $38.2 billion, up 6 percent year over year.</p>")
        _,quote=customer_filings.follow_passage(customer_filings.read(release,ISSUER))
        self.assertIn("quarterly revenue of $38.2 billion",quote)

    def test_second_share_requires_stated_group_same_metric_and_period(self):
        names=[dict(name=name+" Inc.",cik=str(i)) for i,name in enumerate(("Norvale","Celtis","Runell"),1)]
        paragraph=("<p>Norvale and Celtis were our largest customers. Norvale accounted for 17% of our total sales in fiscal 2023. "
                   "Celtis represented 15% in the same year.</p>")
        def extract(markup):
            return {r["cik"]:r for r in customer_filings.customers(customer_filings.read(filing(ISSUER,markup),ISSUER),
                                                                   ISSUER,names,"2024-12-31")}
        second=extract(paragraph)["2"]
        self.assertEqual((second["rates"],second["denominator"]),({"2023":"15"},"total sales"))
        self.assertIn("17%",second["quote"])
        self.assertNotIn("3",extract(paragraph.replace("Celtis represented","Runell represented")))
        self.assertNotIn("2",extract(paragraph.replace("in the same year","of purchases in that year")))

    def test_two_customers_share_one_original_and_open_both_frozen_citations(self):
        self.at=db.instant("2025-02-23T12:00:00Z")
        self.capture(ANNUAL,AMEND)
        self.packet[archive(ISSUER,ANNUAL)]=filing(ISSUER,"<p>Our customers Walmart and Kestrel Panel Systems accounted for 19% and 13% of our net sales, respectively.</p>")
        self.packet[archive(ISSUER,AMEND)]=filing(ISSUER,"<p>Walmart and Kestrel Panel Systems were our largest customers. "
            "Walmart accounted for 21% of our net sales in fiscal 2024. Kestrel Panel Systems represented 14% in the same year.</p>")
        with patch.object(evidence,"_save",side_effect=sqlite3.IntegrityError("interrupted earlier save")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.tick("2025-02-23T12:00:03Z")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM customer_versions").fetchone()[0],0)
        self.tick("2025-02-23T12:05:04Z")
        first=customer_research.dashboard(self.conn)["leads"]
        self.assertEqual((len(first),len({r["edition"] for r in first}),len({r["passage"] for r in first})),(2,2,1))
        self.tick("2025-02-23T12:05:07Z")
        with closing(db.connect(self.path)) as reopened:
            current=customer_research.dashboard(reopened)["leads"]
            self.assertEqual({r["info"]["rates"]["2024"] for r in current},{"21","14"})
            self.assertEqual((len({r["document"] for r in current}),len({r["passage"] for r in current})),(1,2))
            for row in first+current:
                saved=reopened.execute("SELECT locator,text FROM evidence_passages WHERE id=?",(row["passage"],)).fetchone()
                self.assertEqual(saved["text"],row["info"]["quote"])
                self.assertIn("characters",saved["locator"])
                page=self.client.get(f"/questions/{row['question']}/{row['edition']}",params={"section":row["passage"]})
                self.assertEqual(page.status_code,200)
                self.assertIn(saved["text"],page.text)
            self.assertEqual(reopened.execute("SELECT count(*) FROM customer_versions").fetchone()[0],4)
        self.assertIsNone(self.tick("2025-02-23T12:05:10Z"))

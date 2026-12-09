import copy
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import backup, db, portfolio, portfolio_funding as funding, question_mcp, universe, web
from tests.test_insight_portfolio import DAYS, packet


class FundingTests(unittest.TestCase):
    def setUp(self):
        scratch=self.enterContext(tempfile.TemporaryDirectory())
        self.path=Path(scratch)/"desk"/"research.sqlite3"
        self.conn=self.enterContext(closing(db.connect(self.path)))
        self.root=portfolio.store_root(self.conn)
        self.packet=packet()
        self.packet["kind"]="hypothetical_test_portfolio"
        self.ref=portfolio.register(self.root,self.packet)
        self.arguments=dict(snapshot_ref=self.ref,buy="LITE",sell="COHR",unit="amount",amount="5000",
                            benchmark="NVDA",window="3",count="2",note="Private funding rationale")
        address="http://127.0.0.1:8765"
        self.client=TestClient(web.application(self.path,8765,"test",csrf="key"),base_url=address)
        self.addCleanup(self.client.close)
        self.client.auth=("research","test")
        self.client.headers["Origin"]=address

    def submit(self,**changes):
        return funding.view(self.conn,funding.calculate(self.conn,self.arguments|changes))

    def test_three_arrangements_browser_switch_recheck_and_read_only_original(self):
        self.assertIn("cash, a holding switch",self.client.get("/portfolio").text)
        form=self.client.get("/portfolio/funding",params={"snapshot_ref":self.ref})
        self.assertEqual(form.status_code,200)
        self.assertIn("4/4 closes",form.text)
        with patch("stockinsight.providers._fetch",side_effect=AssertionError("unexpected public request")):
            first=self.client.post("/portfolio/funding/compare",data=dict(csrf="key",**self.arguments))
            self.assertEqual(first.status_code,200,first.text)
            for value in ("$2,450.00","$2,725.00","$2,300.00","+$275.00","−$150.00"):
                self.assertIn(value,first.text)
            ident=first.url.path.split("/")[-1]
            one=funding.view(self.conn,ident)
            self.assertAlmostEqual(one["rows"][2]["days"][0]["buy"],350)
            self.assertAlmostEqual(one["rows"][2]["days"][0]["fund"],-450)
            switched=self.client.post("/portfolio/funding/compare",data=dict(csrf="key",previous=ident,snapshot_ref=self.ref,benchmark="LITE"))
            self.assertIn("Direction reversed",switched.text)
            for value in ("$1,950.00","$2,875.00","$2,200.00","+$925.00","+$250.00"):
                self.assertIn(value,switched.text)
            changed=copy.deepcopy(self.packet)
            changed["as_of"]="2026-10-07T22:00:00Z"
            changed["positions"].update(COHR=4000,CASH=76000)
            later=portfolio.register(self.root,changed)
            second=self.client.post("/portfolio/funding/compare",data=dict(csrf="key",previous=ident,snapshot_ref=later))
            self.assertIn("Insufficient COHR balance",second.text)
            self.assertIn("Position changes · CASH, COHR",second.text)
            self.assertIn("Private funding rationale",second.text)
            self.assertIn("−$150.00",self.client.get(first.url.path).text)
        self.assertEqual(portfolio.load_snapshot(self.root,self.ref),self.packet)
        self.assertFalse(universe.active_instruments(self.conn))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM source_checks").fetchone()[0],0)
        result=question_mcp.call(self.conn,"search_questions",{},False)
        self.assertNotIn("LITE",str(result))
        self.assertNotIn(self.arguments["note"],str(result))
        copied=backup.create(self.path,self.path.parent.parent/"safety")
        with closing(db.connect(copied/"research.sqlite3")) as other:
            self.assertEqual(funding.view(other,ident)["rows"][1]["delta"],one["rows"][1]["delta"])

    def test_each_missing_price_and_insufficient_leg_are_independent(self):
        def freeze(change):
            p=copy.deepcopy(self.packet)
            change(p)
            return portfolio.register(self.root,p)
        view=self.submit(snapshot_ref=freeze(lambda p:p["positions"].update(UNQUOTED=1000)))
        self.assertIsNone(view["rows"][0]["after"]["loss"])
        self.assertAlmostEqual(view["rows"][2]["delta"],-150)
        self.assertEqual(view["total"],101000)
        view=self.submit(snapshot_ref=freeze(lambda p:p["series"]["LITE"].pop(DAYS[1])))
        self.assertAlmostEqual(view["rows"][0]["after"]["loss"],2450)
        self.assertIsNone(view["rows"][2]["delta"])
        view=self.submit(snapshot_ref=freeze(lambda p:p["series"]["NVDA"].pop(DAYS[1])))
        self.assertEqual((view["result"]["status"],view["dates"]),("benchmark_gap",[]))
        low=freeze(lambda p:p["positions"].update(CASH=50))
        view=self.submit(snapshot_ref=low)
        self.assertIn("Insufficient CASH",view["rows"][1]["reason"])
        self.assertAlmostEqual(view["rows"][2]["delta"],-150)
        small=self.submit(window="8",count="2")
        self.assertIsNone(small["record"]["report"])
        self.assertIn("3 return sessions",small["record"]["error"])

    def test_watchlist_only_weight_model_and_identity_evidence(self):
        universe.import_snapshot(self.conn,b"ticker,listing_exchange,security_type,currency\nLITE,NASDAQ,STK,USD\nCOHR,NYSE,STK,USD",source_id="test",complete=True)
        ref=funding.make_model(self.conn,"test")
        p=portfolio.load_snapshot(self.root,ref)
        self.assertEqual((p["kind"],p["positions"],p["series"]),("equal_weight_watchlist",{"LITE":.5,"COHR":.5},{}))
        v=self.submit(snapshot_ref=ref,unit="weight",amount="5")
        self.assertEqual((v["record"]["amount"],v["result"]["status"]),(.05,"benchmark_gap"))
        with self.assertRaisesRegex(ValueError,"unit"):
            self.submit(snapshot_ref=ref)
        with self.assertRaisesRegex(ValueError,"100 percentage"):
            self.submit(snapshot_ref=ref,unit="weight")
        target=dict(name="Optics",cik="0000001234",ticker=None,exchange=None)
        snap=copy.deepcopy(self.packet)
        snap["sources"]={"LITE":{"name":"Optics","cik":"1234","exchange_mic":"XNAS"}}
        self.assertIn("XNAS",funding.identity(snap,target,"LITE"))
        snap["sources"]["LITE"]["cik"]="5678"
        with self.assertRaisesRegex(ValueError,"different issuer"):
            funding.identity(snap,target,"LITE","2026-10-01 · issuer listing")
        with self.assertRaisesRegex(ValueError,"Confirm the security"):
            funding.identity(self.packet,target,"LITE")
        with self.assertRaisesRegex(ValueError,"on or before"):
            funding.identity(self.packet,target,"LITE","2026-12-30 · later listing notice")

    def test_customer_card_issuer_or_customer_and_shared_scope(self):
        from tests import test_customer_research as customer
        host=customer.CustomerResearchTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        host.at=db.instant("2025-02-14T12:01:00Z")
        host.capture(customer.ANNUAL)
        host.tick("2025-02-14T12:01:02Z")
        lead=customer.customer_research.dashboard(host.conn)["leads"][0]
        source=lead["edition"]
        original=host.conn.execute("SELECT record FROM question_editions WHERE edition=?",(source,)).fetchone()[0]
        packet=copy.deepcopy(self.packet)
        packet["series"]["WMT"]=packet["series"].pop("LITE")
        packet["sources"]={"WMT":{"cik":"104169","exchange_mic":"XNYS","identity_at":"2025-02-01","name":"Walmart Inc."}}
        ref=portfolio.register(portfolio.store_root(host.conn),packet)
        open_from_card=host.client.get("/discovery")
        self.assertIn("Customer Walmart",open_from_card.text)
        chooser=host.client.get("/portfolio/funding",params=dict(source=source,subject="customer",snapshot_ref=ref))
        self.assertIn("Reporting issuer · CHD",chooser.text)
        self.assertIn("Disclosed customer · Walmart",chooser.text)
        args=self.arguments|dict(csrf="key",source=source,buy="WMT",subject="customer",snapshot_ref=ref)
        result=host.client.post("/portfolio/funding/compare",data=args)
        self.assertIn("−$150.00",result.text)
        self.assertIn(f"/questions/{lead['question']}/{source}",result.text)
        mismatch=host.client.post("/portfolio/funding/compare",data=args|dict(subject=lead["listing"]))
        self.assertIn("different issuer",mismatch.text)
        self.assertEqual(host.conn.execute("SELECT record FROM question_editions WHERE edition=?",(source,)).fetchone()[0],original)
        self.assertNotIn(self.arguments["note"],host.client.get(f"/questions/{lead['question']}/{source}").text)
        self.assertEqual([r["ticker"] for r in universe.active_instruments(host.conn)],["CHD"])
        self.assertNotIn(self.arguments["note"],str(question_mcp.call(host.conn,"search_questions",{},False)))

    def test_selected_peer_edition_round_trip_with_dated_security(self):
        from tests import test_insight_peer_research as peers
        host=peers.PeerResearchTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        source=host.initial()
        subject=host.items["AMD"]["id"]
        packet=copy.deepcopy(self.packet)
        packet["series"]["AMD"]=packet["series"].pop("LITE")
        packet["sources"]={"AMD":{"exchange_mic":"XNAS","cik":host.items["AMD"]["cik"]}}
        ref=portfolio.register(portfolio.store_root(host.conn),packet)
        page=TestClient(web.application(host.path,8765,"test",csrf="key"),base_url="http://127.0.0.1:8765")
        self.addCleanup(page.close)
        page.auth=("research","test")
        page.headers["Origin"]="http://127.0.0.1:8765"
        self.assertIn("Compare funding for AMD",page.get(f"/selection/{source}",params={"selected":subject}).text)
        result=page.post("/portfolio/funding/compare",data=self.arguments|dict(csrf="key",source=source,subject=subject,buy="AMD",snapshot_ref=ref))
        self.assertIn("−$150.00",result.text)
        self.assertIn(f"/selection/{source}?selected={subject}",result.text)

    def test_class_conflicts_and_zero_at_the_displayed_precision(self):
        from stockinsight.portfolio_report import format_loss
        target=dict(cik="0000001234",ticker=None,exchange=None)
        p=copy.deepcopy(self.packet)
        provider=dict(cik="1234",exchange_mic="XNYS",share_class="Class B",provider_symbol="NORTH-B")
        p["sources"]={"NORTH.B":provider}
        self.assertIn("NORTH.B",funding.identity(p,target,"NORTH.B"))
        provider["provider_symbol"]="NORTH-A"
        with self.assertRaisesRegex(ValueError,"Conflicting share class"):
            funding.identity(p,target,"NORTH.B","2026-10-06 · my note")
        p["positions"]["NORTH.B"]=p["positions"].pop("COHR")
        p["series"]["NORTH.B"]=p["series"].pop("COHR")
        ref=portfolio.register(self.root,p)
        refused=self.client.post("/portfolio/funding/compare",data=self.arguments|dict(csrf="key",snapshot_ref=ref,buy="NORTH.B",sell="NVDA"))
        self.assertIn("Conflicting share class",refused.text)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM portfolio_funding_records").fetchone()[0],0)
        self.assertFalse(list((self.root/"reports").glob("*.json")))
        view=self.submit(snapshot_ref=ref,sell="NORTH.B")
        self.assertTrue(view["record"]["identity_gaps"])
        self.assertIsNone(view["rows"][0]["after"]["loss"])
        self.assertAlmostEqual(view["rows"][1]["delta"],275)
        self.assertIsNone(view["rows"][2]["delta"])
        self.assertTrue(all(d["fund"] is None for d in view["rows"][2]["days"]))
        self.assertEqual(portfolio.load_snapshot(self.root,ref),p)
        self.assertEqual(format_loss(-.000000000003,"USD",1,False,True),"$0.00")
        self.assertEqual(format_loss(-.000000000003,"USD",1,True,True),"0.000%")

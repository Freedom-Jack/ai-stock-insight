import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import assistant, assistant_events, assistant_mcp, db, evidence, gdelt_recovery, goals, proactive, providers
from stockinsight import monitor_alerts, monitor_feeds, monitor_market, monitor_stream, sec_directory, universe


class FirstReportTests(unittest.TestCase):
    stamp = db.instant("2026-12-08T15:00:00Z")

    def test_infrastructure_deal_needs_original_agreement_and_survives_midnight(self):
        title = "North Coast shares fall after $4.5 billion buyout deal in data center cooling"
        item = dict(kind="news", title=title, url="https://www.cnbc.com/deal",
                    external_id="wire-a", published_at=self.stamp)
        body = "North Coast said on Tuesday that it will acquire cooling systems maker Blue Peak for about $4.5 billion, expanding its data center cooling business."
        self.assertEqual(monitor_alerts.local_news([item], []), [item])
        self.assertIsNone(monitor_alerts.assess("cnbc", item, []))
        for text in (body.replace("will acquire", "might acquire"), body.replace("will acquire", "denies claims it will acquire"),
                     body.replace("$4.5 billion", "$0.2 billion"),
                     body.replace("data center cooling", "fashion")):
            self.assertIsNone(monitor_alerts.infrastructure_agreement([text]))
        html = f'<meta property="og:title" content="{title}"><p>{body}</p>'
        with patch.object(providers, "_fetch", return_value=html.encode()):
            checked = monitor_alerts.verify_article(item)
        self.assertEqual(checked["infrastructure_agreement"]["target"], "Blue Peak")
        with closing(db.connect(":memory:")) as conn, db.write(conn):
            for source,article in (("cnbc",checked), ("gdelt", dict(checked, external_id="wire-b",
                    url="https://www.reuters.com/deal", published_at="2026-12-09T00:01:00.000000Z"))):
                decision = monitor_alerts.assess(source, article, [])
                monitor_stream.record(conn, source, article, received_at=article["published_at"],
                                      reason=decision[0], qualification=decision)
            reports = [json.loads(r[0]) for r in conn.execute("SELECT report FROM qualified_alerts")]
            self.assertEqual(len(reports), 1)
            self.assertEqual((reports[0]["scope"], reports[0]["named_watchlist"]), ("market", []))
            self.assertIn("Blue Peak", reports[0]["affected"])

    def test_gap_replays_available_minutes_and_keeps_unrecoverable_window(self):
        first = db.instant("2026-12-08T12:00:00Z")
        last = db.instant("2026-12-08T12:01:00Z")
        item = {"external_id":"https://www.cnbc.com/steel", "url":"https://www.cnbc.com/steel",
                "title":"Commission imposes tariffs on steel imports", "kind":"news", "indexed_at":last}
        with closing(db.connect(":memory:")) as conn:
            with db.write(conn):
                conn.execute("INSERT INTO feed_coverage_gaps VALUES('gdelt',?,?,'Offline')",(first,last))
            def get_minute(minute):
                if minute == first:
                    raise providers.SourceError("unsupported","HTTP 404")
                return [item]
            with patch.object(monitor_alerts,"verify_article",side_effect=lambda article: dict(article,original_checked=True)):
                for _ in range(3):
                    gdelt_recovery.tick(conn,at=self.stamp,fetch=get_minute)
            self.assertEqual(tuple(conn.execute("SELECT files,missing,matched FROM gdelt_archive_runs").fetchone()),(1,1,1))
            self.assertEqual(conn.execute("SELECT minute FROM gdelt_archive_missing").fetchone()[0],first)
            self.assertEqual(conn.execute("SELECT count(*) FROM qualified_alerts").fetchone()[0],1)

    def test_empty_watchlist_atomic_delivery_and_restart(self):
        source = monitor_feeds.SOURCES["eu_commission"]
        item = {"external_id":"ip_1","title":"Commission imposes tariffs on steel imports",
                "url":"https://ec.europa.eu/commission/presscorner/detail/en/ip_1","published_at":self.stamp,
                "summary":"The duty takes effect tomorrow.","kind":"news"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"desk.sqlite"
            with closing(db.connect(path)) as conn:
                assistant.configure(conn)
                with patch.object(monitor_alerts,"queue",side_effect=ValueError("simulated failed write")):
                    with self.assertRaises(ValueError), db.write(conn):
                        monitor_stream.record(conn,source.id,item,received_at=self.stamp,reason="tariffs",
                                              qualification=monitor_alerts.assess(source.id,item,[]))
                self.assertEqual(conn.execute("SELECT count(*) FROM feed_editions").fetchone()[0],0)
                monitor_stream.tick(conn,at=self.stamp,sources={source.id:source},scope=[],
                                    fetch=lambda *a,**kw:dict(status=200,items=[item]))
                alert=conn.execute("SELECT alert_id FROM qualified_alerts").fetchone()[0]
                self.assertEqual(conn.execute("SELECT count(*) FROM assistant_jobs").fetchone()[0],0)
                self.assertFalse(assistant_events.tick(conn))
                with db.write(conn):
                    conn.execute("INSERT INTO alert_subscriptions VALUES('main',x'00','2099','2026')")
                with patch.object(assistant_events,"send",side_effect=OSError("offline")):
                    self.assertEqual(monitor_alerts.tick(conn),alert)
                self.assertEqual(conn.execute("SELECT state FROM alert_callbacks").fetchone()[0],"pending")
            with closing(db.connect(path)) as conn, patch.object(assistant_events,"send") as sent:
                with db.write(conn):
                    conn.execute("UPDATE alert_callbacks SET next_at='2000'")
                self.assertEqual(monitor_alerts.tick(conn),alert)
                self.assertFalse(monitor_alerts.tick(conn))
                sent.assert_called_once()
                self.assertEqual(sent.call_args.args[-1],{"alert_id":alert})
                info=assistant_mcp.rpc(conn,"tools/call",{"name":"get_alert","arguments":{"alert_id":alert}})
                self.assertEqual(json.loads(info["content"][0]["text"])["source_url"],item["url"])
                self.assertEqual(assistant_mcp.status(conn)["work_dot"]["main_chat_delivery_receipt"],"unknown")
                monitor_alerts.record_receipt(conn,alert,"main_dot","Read the matching ID in the conversation.")
                monitor_alerts.record_receipt(conn,alert,"phone_lock_screen","Device showed no push.",outcome="not_received")
                receipts=assistant_mcp.status(conn)["work_dot"]
                self.assertEqual(receipts["main_chat_delivery_receipt"],"observed")
                self.assertEqual(receipts["phone_lock_screen_receipt"],"not_received")
                self.assertEqual(receipts["last_surface_receipts"]["main_dot"]["alert_id"],alert)

    def test_syndicated_headline_and_material_revision(self):
        with closing(db.connect(":memory:")) as conn, db.write(conn):
            item={"external_id":"release1","title":"Commission imposes tariffs on steel imports",
                  "kind":"news","url":"https://ec.europa.eu/commission/presscorner/detail/en/ip_1","published_at":self.stamp}
            def save(source,article):
                monitor_stream.record(conn,source,article,received_at=self.stamp,reason="market-wide",
                                      qualification=monitor_alerts.assess(source,article,[]))
            save("eu_commission",item)
            save("cnbc",dict(item,url="https://www.cnbc.com/steel.html",external_id="steel"))
            self.assertEqual(conn.execute("SELECT count(*) FROM qualified_alerts").fetchone()[0],1)
            save("eu_commission",dict(item,title="Commission lifts tariffs on steel imports"))
            reports=[json.loads(r[0]) for r in conn.execute("SELECT report FROM qualified_alerts ORDER BY rowid")]
            self.assertEqual(reports[1]["previous_alert_id"],reports[0]["alert_id"])
            self.assertEqual(reports[0]["headline"],item["title"])

    def test_empty_watchlist_market_case_and_exhausted_budget(self):
        source = monitor_feeds.SOURCES["eu_commission"]
        article = {"external_id": "ip_1", "kind": "news", "title": "Commission imposes tariffs on steel imports",
                   "url": "https://ec.europa.eu/commission/presscorner/detail/en/ip_1", "published_at": self.stamp,
                   "summary": "The Commission published the new duty."}
        with closing(db.connect(":memory:", fixture=True)) as conn:
            assistant.configure(conn)
            goals.save(conn, {"key": "market", "objective": "Investigate major market events."}, at=self.stamp)
            with patch.object(proactive, "GLOBAL_DAILY_LIMIT", 0):
                monitor_stream.tick(conn, at=self.stamp, sources={source.id:source},
                                    fetch=lambda *a, **kw: dict(status=200, items=[article]))
                proactive.tick(conn, at=self.stamp)
                self.assertFalse(proactive.budget_available(conn, "market", 1, self.stamp))
                with db.write(conn):
                    conn.execute("INSERT INTO alert_subscriptions VALUES('main',x'00','2099','2026')")
                with patch.object(assistant_events, "send") as sent:
                    self.assertTrue(monitor_alerts.tick(conn))
                    sent.assert_called_once()
                self.assertEqual(conn.execute("SELECT count(*) FROM assistant_jobs").fetchone()[0], 0)
            _, next_allowance = proactive._budget_window(self.stamp)
            for _ in range(3):
                proactive.tick(conn, at=next_allowance)
            self.assertEqual(universe.active_instruments(conn), [])
            job, subject = conn.execute("SELECT id,instrument_id FROM assistant_jobs").fetchone()
            self.assertEqual(subject, universe.MARKET_SUBJECT)
            worker = "market-research-worker"
            case = assistant.claim(conn, job, worker)
            passage = assistant.read(conn, job, worker, case["event_passage"])
            self.assertEqual(passage["source_url"], article["url"])
            result = assistant.accept(conn, job, worker, [passage["id"]], [],
                "Importers could face higher costs.", "Exemptions could limit the impact.",
                "Check exemptions and the effective date in the final decision.")
            self.assertEqual(result["citations"][0]["source_url"], article["url"])

    def test_filed_appointment_reaches_first_report_and_enriching_old_index_is_silent(self):
        cik = "0000000001"
        source = monitor_feeds.Source("sec:"+cik, "https://data.sec.gov", "disclosure", 300, cik=cik)
        accession = "0000000001-26-000001"
        doc = "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/filing.htm"
        item = dict(external_id=accession, kind="disclosure", cik=cik, form="8-K", filing_items="5.02,9.01",
                    title="8-K "+accession, url=doc, published_at=self.stamp)
        text = "The Board appointed Jordan Smith as a director effective December 8."
        html = ('<ix:nonnumeric name="dei:EntityCentralIndexKey">1</ix:nonnumeric>'
                '<p>Item 5.02</p><p>'+text+'</p><p>Item 9.01</p><p>Financial exhibits.</p>').encode()
        decision = ("Directors or officers changed.", ["TEST"], "primary")
        for previous in ("new", "reported", "baseline"):
            with self.subTest(previous=previous), closing(db.connect(":memory:")) as conn:
                if previous != "new":
                    with db.write(conn):
                        monitor_stream.record(conn, source.id, item, received_at=self.stamp, reason=decision[0],
                                              baseline=previous=="baseline", qualification=decision)
                with patch.object(providers, "sec_contact", return_value="test@example.org"), patch.object(providers, "_fetch", return_value=html):
                    enriched, = monitor_alerts.verified_items(conn, source, [item], [], self.stamp)
                self.assertEqual(enriched["summary"], text)
                with db.write(conn):
                    monitor_stream.record(conn, source.id, enriched, received_at=self.stamp, reason=decision[0], qualification=decision)
                reports = [json.loads(r[0]) for r in conn.execute("SELECT report FROM qualified_alerts")]
                if previous == "baseline":
                    self.assertEqual(reports, [])
                    self.assertEqual(conn.execute("SELECT count(*) FROM feed_observations").fetchone()[0], 2)
                    continue
                self.assertEqual(len(reports), 1)
                self.assertEqual(reports[0]["detail"], "" if previous == "reported" else text)
                if previous == "reported":
                    self.assertIn("terms have not been verified", reports[0]["uncertainty"])

    def test_old_accession_enrichment_does_not_reissue_a_previously_researched_filing(self):
        with closing(db.connect(":memory:")) as conn:
            universe.import_snapshot(conn,b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD",complete=True)
            listing=universe.active_instruments(conn)[0]
            source="sec:"+listing["cik"]
            item={"external_id":"accession","kind":"disclosure","form":"8-K","filing_items":"8.01",
                  "cik":listing["cik"],"title":"8-K filing","url":"https://www.sec.gov/Archives/example.htm"}
            passage="The special committee discontinued the evaluation."
            with db.write(conn) as seq:
                monitor_stream.record(conn,source,item,received_at=self.stamp,reason="Original index.")
                evidence._save(conn,seq,listing["id"],"monitor_public",item["url"],item["title"],("old",None),
                    [("old","SEC Item 8.01: "+passage,self.stamp,None)],self.stamp,published=self.stamp,
                    precision="instant",retention="projection")
                enriched=dict(item,summary=passage,filing_passages=True)
                monitor_stream.record(conn,source,enriched,received_at=self.stamp,reason="Same accession.",
                    qualification=("Transaction update.",["NVDA"],"primary"))
            self.assertEqual(conn.execute("SELECT count(*) FROM feed_editions").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT count(*) FROM qualified_alerts").fetchone()[0],0)

    def test_different_headlines_for_one_charge_and_a_separate_defendant(self):
        title = "An executive was charged with diverting equipment into China"
        def dispatch(key, person, source):
            lead = [f'The indictment says {person} "Sam" Wilson acted on behalf of a distributor.',
                    "Wilson was accused of shipping controlled servers to China."]
            item = {"external_id": key, "kind": "news", "title": title + " — " + key,
                    "reported_action": monitor_alerts.charge_identity(title, lead),
                    "url": "https://example.com/" + key, "published_at": self.stamp}
            self.assertTrue(item["reported_action"])
            monitor_stream.record(conn, source, item, received_at=self.stamp, reason="Charge reported.",
                                  qualification=("Charge reported.", ["NVDA"], "publisher_report"))
        with closing(db.connect(":memory:")) as conn, db.write(conn):
            dispatch("publisher-a", "Alan", "gdelt")
            dispatch("publisher-b", "Alan", "cnbc")
            dispatch("another-person", "David", "cnbc")
            self.assertEqual(conn.execute("SELECT count(*) FROM qualified_alerts").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT count(*) FROM alert_witnesses").fetchone()[0], 3)

    def test_ticker_only_cross_checks_and_reimport(self):
        with closing(db.connect(":memory:")) as conn:
            with db.write(conn):
                conn.execute("INSERT INTO exchange_listings VALUES('MU','NASDAQ','STK','Micron Technology Inc.')")
                conn.execute("INSERT INTO sec_directory_listings VALUES('NASDAQ','MU','0000723125','Micron Technology Inc.')")
            universe.import_snapshot(conn,b"ticker\nMU",complete=True)
            with patch("stockinsight.providers.sec_contact",return_value="test@example.org"),patch("stockinsight.providers._fetch",
                    return_value=b'{"fields":["cik","name","ticker","exchange"],"data":[[723125,"Micron Technology Inc.","MU","Nasdaq"]]}'):
                sec_directory.tick(conn)
            listing=universe.active_instruments(conn)[0]
            self.assertEqual((listing["cik"],listing["listing_exchange"]),("0000723125","NASDAQ"))
            self.assertIn("sec:0000723125",monitor_stream._sources(conn,monitor_market.scope(conn)))
            universe.import_snapshot(conn,b"ticker\nMU\nZZZZ",complete=True)
            self.assertEqual(universe.active_instruments(conn)[0]["id"],listing["id"])
            self.assertIsNone(universe.active_instruments(conn)[1]["cik"])
            media={"title":"Micron Technology cuts annual guidance","kind":"news","url":"https://www.cnbc.com/micron"}
            scope=monitor_market.scope(conn)
            self.assertEqual(monitor_alerts.assess("cnbc",media,scope)[1],["MU"])
            self.assertFalse(monitor_alerts.assess("cnbc",dict(media,title="Micron Technology opens a new office"),scope))

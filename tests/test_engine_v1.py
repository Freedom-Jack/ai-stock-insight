import hashlib
import json
import os
import unittest
from contextlib import closing
from unittest.mock import patch

from stockinsight import db, evidence, monitor_feeds as feeds, monitor_stream as engine, routing, universe


class MonitorPipelineTests(unittest.TestCase):
    def test_historical_and_live_halt_share_identity_without_inventing_publication_time(self):
        source = feeds.Source("halts", "https://example.org/halts", "halt", 60)
        raw = b"""<rss xmlns:t="urn:trade"><channel><title>Exchange</title>
        <item><title>Halt</title><pubDate>Fri, 11 Dec 2026 05:00:00 GMT</pubDate>
        <t:IssueSymbol>ABC</t:IssueSymbol><t:HaltDate>12/11/2026</t:HaltDate>
        <t:HaltTime>09:30:31          .783</t:HaltTime>
        <t:ResumptionDate>12/11/2026</t:ResumptionDate>
        <t:ResumptionTradeTime>09:35:31</t:ResumptionTradeTime></item></channel></rss>"""
        item, = feeds.parse(source, raw)
        live, = feeds.parse(source, raw.replace(b"          .783", b""))
        self.assertEqual(item["external_id"], live["external_id"])
        self.assertEqual(item["occurred_at"], db.instant("2026-12-11T14:35:31Z"))
        self.assertIsNone(item["published_at"])
        self.assertEqual(item["publication_date"], "2026-12-11")
        with self.assertRaises(ValueError):
            feeds.parse(source, raw.replace(b".783", b".not-a-time"))

    def setUp(self):
        self.enterContext(patch.dict(os.environ, STOCKINSIGHT_SEC_CONTACT="test@example.org"))
        self.conn = self.enterContext(closing(db.connect(":memory:")))
        self.source = feeds.source_for_issuer("0000000012")
        self.enterContext(patch.dict(feeds.SOURCES, {}, clear=True))
        self.enterContext(patch("stockinsight.watch_sources.sources", return_value=[]))
        self.conn.execute("INSERT INTO listing_directory VALUES('sec','ABC','NASDAQ','Example Inc',NULL,?,'2024-01-01')",
                          (self.source.cik,))
        universe.import_snapshot(self.conn, b"ticker,listing_exchange,security_type,currency\nABC,NASDAQ,STK,USD",
                                 source_id="following", complete=True)
        self.assertIn(self.source.id, engine._sources(self.conn)[0])

    def poll(self, day, suffix, *, status=200):
        stamp = f"2024-01-02T13:{day:02}:00Z"
        ident = "0000000012-24-" + suffix
        raw = json.dumps({"cik": "12", "name": "Example Inc", "filings": {"recent": {
            "accessionNumber": [ident], "form": ["8-K"], "primaryDocument": ["primary.htm"],
            "filingDate": ["2024-01-01"], "items": ["8.01"], "acceptanceDateTime": ["2024-01-01T13:00:00Z" if suffix=="000001" else "2024-01-02T13:01:30Z"]}}}).encode()
        packet = {"status": status, "raw": raw, "items": feeds.parse(self.source, raw) if status == 200 else [],
                  "received_at": stamp, "etag": suffix}
        engine.tick(self.conn, at=stamp, fetch=lambda source, state: packet)
        return raw

    def test_baseline_new_filing_repeat_304_and_case_have_one_origin(self):
        self.poll(1, "000001")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)
        raw = self.poll(2, "000002")
        self.poll(3, "000002")
        self.poll(4, "000002", status=304)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM event_versions").fetchone()[0], 2)
        routing.maintain(self.conn, "2024-01-02T13:04:00Z")
        routing.maintain(self.conn, "2024-01-02T13:05:31Z")
        first = self.conn.execute("SELECT event_id,version FROM event_versions WHERE tier=1").fetchone()
        engine.investigate(self.conn,*first)
        self.assertEqual(set(dict(self.conn.execute("SELECT name,count(*) FROM outbox GROUP BY name")).items()),
                         {("alert.qualified", 1), ("research.requested", 1), ("agent.requested",1)})
        event = self.conn.execute("SELECT * FROM event_versions WHERE alert_id IS NOT NULL").fetchone()
        report = engine.get_alert(self.conn, event["alert_id"])
        passage = evidence.passage(self.conn, report["passage_ids"][0])
        self.assertEqual(passage["version_hash"], hashlib.sha256(raw).hexdigest())
        self.assertIn("8.01", passage["text"])
        self.assertNotEqual(report["published_at"], report["observed_at"])
        with self.assertRaises(ValueError):
            evidence.passage(self.conn, passage["id"], cutoff="2024-01-01T14:00:00Z")

    def test_queue_failure_rolls_back_version_checkpoint_and_evidence(self):
        self.poll(1, "000001")
        record = engine.record
        def fail_after_capture(*args,**kwargs):
            record(*args,**kwargs)
            raise ValueError("failed source transaction")
        with patch.object(engine,"record",side_effect=fail_after_capture):
            self.poll(2, "000002")
        row = self.conn.execute("SELECT etag,coverage,failures FROM feed_state").fetchone()
        self.assertEqual(tuple(row), ("000001", "degraded", 1))
        for table in ("documents", "event_versions", "event_evidence"):
            self.assertEqual(self.conn.execute("SELECT count(*) FROM " + table).fetchone()[0], 1)
        self.poll(3, "000002")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM event_versions WHERE lane IS NOT NULL").fetchone()[0], 1)

    def test_revision_freezes_new_passage_in_the_same_case_and_syndication_adds_one_witness(self):
        listings = universe.active_instruments(self.conn)
        first = feeds.Source("wire", "https://example.org/rss", "news", 60)
        ir = feeds.Source("ir", "https://issuer.example.org/feed", "issuer", 60, self.source.cik)
        item = dict(external_id="wire-1", text="First account.", title="Issuer update", url="https://issuer.example.org/story")
        with db.write(self.conn):
            engine.record(self.conn, first, item, b"Wire text", db.instant("2024-01-02T13:00:00Z"), listings)
            item.update(external_id="press-1", text="Official statement.")
            engine.record(self.conn, ir, item, b"Official statement.", db.instant("2024-01-02T14:00:00Z"), listings)
            engine.record(self.conn, first, dict(item, external_id="wire-2"), b"Second wire text", db.instant("2024-01-02T15:00:00Z"), listings)
            engine.record(self.conn, ir, dict(item, text="Updated statement."), b"Updated statement.",
                          db.instant("2024-01-02T16:00:00Z"), listings)
        self.assertEqual(self.conn.execute("SELECT count(distinct event_id),count(*) FROM event_versions").fetchone()[:], (1,3))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM event_evidence").fetchone()[0], 4)
        verified = self.conn.execute("SELECT event_id,version FROM event_versions WHERE version=2").fetchone()
        frozen = engine.edition(self.conn, *verified)
        engine.investigate(self.conn,*verified)
        engine.investigate(self.conn,verified[0],3)
        facts = self.conn.execute("SELECT structured_facts FROM event_versions WHERE version=2").fetchone()[0]
        self.assertEqual(frozen["passage_ids"], json.loads(facts)["passage_ids"])
        self.assertEqual(len(frozen["passage_ids"]), 1)
        self.assertEqual(self.conn.execute("SELECT count(distinct case_id),count(*) FROM research_jobs").fetchone()[:], (1,2))
        assigned = self.conn.execute("""SELECT p.text FROM research_jobs j JOIN job_passages a ON a.job_id=j.id
            JOIN passages p ON p.id=a.passage_id ORDER BY j.ordinal""").fetchall()
        self.assertEqual([x[0] for x in assigned], ["Official statement.", "Updated statement."])

    def test_repeated_news_enqueues_one_frozen_context_with_original_digest(self):
        source = feeds.Source("wire", "https://example.org/rss", "news", 60)
        raw = b"<rss><channel><title>Wire</title><item><guid>article</guid><title>A report</title></item></channel></rss>"
        with patch.object(engine,"_sources",return_value=({source.id:source},[])):
            for minute in (0,1,2):
                stamp = f"2024-02-01T13:0{minute}:00Z"
                packet = dict(status=200,raw=raw,received_at=stamp,items=feeds.parse(source,raw) if minute else [])
                engine.tick(self.conn,at=stamp,fetch=lambda *_:packet)
        routing.maintain(self.conn,"2024-02-01T13:07:00Z")
        items = json.loads(self.conn.execute("SELECT context FROM agent_tasks").fetchone()[0])["items"]
        self.assertEqual([p["version_hash"] for i in items for p in i["passages"]],[hashlib.sha256(raw).hexdigest()])

    def test_open_news_requires_triage_and_calendar_keeps_scheduled_time(self):
        source = feeds.Source("wire", "https://example.com/rss", "news", 60)
        raw = b"<rss><channel><title>Wire</title><item><guid>123</guid><title>Issuer announced a change</title></item></channel></rss>"
        item = feeds.parse(source, raw)[0]
        with db.write(self.conn):
            engine.record(self.conn, source, item, raw, db.now(), [])
        self.assertEqual(self.conn.execute("SELECT qualification FROM event_versions").fetchone()[0], "candidate")
        original = b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:release1\r\nSUMMARY:Release calendar\r\nDTSTART:20240105T120000Z\r\nEND:VEVENT\r\nEND:VCALENDAR"
        calendar = feeds.parse(feeds.SOURCES.get("bls_calendar") or feeds.Source("calendar", "https://example.com", "calendar", 60), original)[0]
        self.assertEqual(calendar["occurred_at"], db.instant("2024-01-05T12:00:00Z"))
        self.assertIsNone(calendar.get("published_at"))

class IssuerScopeTests(unittest.TestCase):
    def test_market_edgar_scope_and_day_precision_register(self):
        with closing(db.connect(":memory:")) as conn:
            source = feeds.SOURCES["edgar_8k"]
            stamp = db.instant("2025-04-02T12:10:00Z")
            accession = "0000000001-25-000012"
            raw = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
              <id>urn:tag:sec.gov,2008:accession-number={accession}</id><category term="8-K"/>
              <title>8-K filing</title><updated>2025-04-02T08:09:00-04:00</updated>
              <link href="https://www.sec.gov/Archives/edgar/data/1/000000000125000012/{accession}-index.htm"/>
              </entry></feed>""".encode()
            item, = feeds.parse(source,raw)
            fr = feeds.SOURCES["federal_register"]
            packet = json.dumps({"results":[dict(title="Proposed rule",type="Proposed Rule",abstract=None,
                agencies=[{"slug":feeds.FR_AGENCIES[0]}],publication_date="2025-04-02",document_number="2025-12345",
                html_url="https://www.federalregister.gov/documents/2025/04/02/2025-12345/example")]}).encode()
            rule, = feeds.parse(fr,packet)
            self.assertEqual(rule["publication_date"],"2025-04-02")
            self.assertNotIn("occurred_at",rule)
            with db.write(conn):
                engine.record(conn,source,item,raw,stamp,[])
                engine.record(conn,fr,rule,packet,stamp,[])
                form4 = feeds.SOURCES["edgar_form4"]
                own, = feeds.parse(form4,raw.replace(b'term="8-K"',b'term="4"'))
                engine.record(conn,form4,own,raw,stamp,[])
            rows = conn.execute("SELECT event_id,lane,published_at FROM event_versions ORDER BY rowid").fetchall()
            self.assertEqual([(r[1],r[2]) for r in rows],[("batch",None),("batch",None),("archive",None)])
            case = engine.investigate(conn,rows[0][0],1)
            self.assertEqual(conn.execute("SELECT issuer_cik FROM research_cases WHERE id=?",(case["case_id"],)).fetchone()[0],
                             "0000000001")

    def test_two_named_snapshots_resolve_to_one_issuer_research_scope(self):
        self.enterContext(patch.dict(os.environ, STOCKINSIGHT_SEC_CONTACT="test@example.org"))
        import tempfile
        from pathlib import Path
        from stockinsight import assistant_mcp as mcp, watch_sources
        cik = "0000000012"
        worker = "isolated-issuer-worker-key"
        facts = json.dumps({"cik":12,"taxonomy":"us-gaap","tag":"RevenueFromContractWithCustomerExcludingAssessedTax","units":{"USD":[{
            "form":"10-Q","start":"2024-01-01","end":"2024-03-31","filed":"2024-04-20",
            "accn":"0000000012-24-000001","val":100}]}}).encode()
        for second_symbol in ("ABC", "ABC.B"):
            with self.subTest(second_symbol=second_symbol), tempfile.TemporaryDirectory() as tmp, closing(db.connect(Path(tmp)/"desk.sqlite3")) as conn:
                for name, symbol in (("first","ABC"), ("second",second_symbol)):
                    universe.import_snapshot(conn, ("ticker\n" + symbol).encode(), source_id=name, complete=True)
                self.assertTrue(all(not r.get("cik") for r in universe.active_instruments(conn)))
                symbols = sorted({"ABC", second_symbol})
                with db.write(conn):
                    watch_sources._apply_directory(conn, [(s,"NASDAQ","STK","Example Inc") for s in symbols], "nasdaq")
                    watch_sources._apply_directory(conn, [("NASDAQ",s,cik,"Example Inc") for s in symbols], "sec")
                source = feeds.source_for_issuer(cik)
                with patch.dict(feeds.SOURCES,{},clear=True), patch.object(watch_sources,"sources",return_value=[]):
                    for index, accession in enumerate(("0000000012-24-000001","0000000012-24-000002"),1):
                        stamp = f"2024-05-0{index}T14:00:00Z"
                        raw = json.dumps({"cik":12,"name":"Example Inc","filings":{"recent":{
                            "accessionNumber":[accession],"form":["10-Q"],"primaryDocument":["filing.htm"],
                            "filingDate":["2024-05-01"],"acceptanceDateTime":["2024-05-01T13:00:00Z"]}}}).encode()
                        packet = {"status":200,"raw":raw,"received_at":stamp,"items":feeds.parse(source,raw)}
                        engine.tick(conn, at=stamp, fetch=lambda *_:packet)
                event = conn.execute("SELECT event_id,version,structured_facts FROM event_versions WHERE lane IS NOT NULL").fetchone()
                engine.investigate(conn,event["event_id"],event["version"])
                queued = conn.execute("SELECT id FROM research_jobs").fetchone()
                self.assertIsNotNone(queued, (universe.active_instruments(conn), engine.coverage(conn)))
                job = queued[0]
                def call(name, **args):
                    response = mcp.rpc(conn,"tools/call",{"name":name,"arguments":args})
                    self.assertFalse(response["isError"],response["content"])
                    return json.loads(response["content"][0]["text"])
                claimed = call("claim_research",job_id=job,worker_key=worker)
                with patch.object(watch_sources,"get_bytes",return_value=facts) as fetch:
                    result = call("capture_public",job_id=job,worker_key=worker,provider="sec")
                    self.assertEqual(result["status"],"ok")
                    self.assertIn("/CIK0000000012/",fetch.call_args.args[0])
                self.assertEqual(claimed["issuer_cik"],cik)
                self.assertEqual(bool(claimed["instrument_id"]), second_symbol=="ABC")
                self.assertEqual(json.loads(event["structured_facts"])["affected"],symbols)
                watched = call("watchlist")
                self.assertEqual(len(watched),len(symbols))
                self.assertCountEqual([w["name"] for item in watched for w in item["watchlists"]],["first","second"])
                self.assertEqual(conn.execute("SELECT count(*) FROM research_cases").fetchone()[0],1)

"""Developer replay cases for watched membership, disclosure identity and frozen ranks."""

import json
import os
import tempfile
import unittest
from contextlib import closing
from datetime import timedelta, datetime
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import db, disclosures, evidence, filing_passages, monitor, providers, selection, sources_calendar, universe, watch_files, web


HEADER = b"ticker,listing_exchange,security_type,currency\n"


def names(*tickers):
    return HEADER + b"\n".join(f"{t},NASDAQ,STK,USD".encode() for t in tickers)


def submissions(cik, records):
    columns = ("form", "filingDate", "accessionNumber", "primaryDocument", "acceptanceDateTime", "items")
    return json.dumps({"cik":int(cik), "filings":{"recent":{key:[r[i] for r in records]
                                                               for i,key in enumerate(columns)}}}).encode()


class WatchlistSelection(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows write-sharing contract")
    def test_writer_held_at_binding_restart_and_read_only_peer(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(universe.time, "sleep"):
            directory = Path(tmp)
            path, csv = directory / "desk.sqlite", directory / "members.csv"
            with closing(db.connect(path)) as conn:
                with csv.open("wb") as writer:
                    writer.write(names("AMD","NVDA"))
                    writer.flush()
                    watch_files.bind(conn,"chips",csv)
                    self.assertIn("Waiting for the upstream writer", watch_files.status(conn)["status"])
                    self.assertIsNone(conn.execute("SELECT id FROM watchlist_snapshots").fetchone())
                    writer.write(b"\nMSFT,NASDAQ,STK,USD")
                with csv.open("rb"):
                    watch_files.tick(conn)
                baseline = watch_files.history(conn,"chips")
                self.assertTrue(baseline[0]["is_baseline"])
                self.assertEqual(len(baseline[0]["members"]), 3)
                cutoff = db.now()
            with csv.open("wb") as writer, closing(db.connect(path)) as restarted:
                writer.write(names("AMD","NVDA"))
                writer.flush()
                for _ in range(2):
                    watch_files.tick(restarted)
                    self.assertEqual(watch_files.history(restarted,"chips"), baseline)
                edition = selection.freeze(restarted,"chips","2024-06-30")
                self.assertEqual(selection.read(restarted,edition)["total"], 3)
            with closing(db.connect(path)) as conn, csv.open("rb"):
                watch_files.tick(conn)
                current = watch_files.history(conn,"chips")
                self.assertEqual([s["removed"] for s in current], [1,0])
                self.assertEqual([m["label"] for m in current[0]["members"]], ["AMD","NVDA"])
                old = selection.freeze(conn,"chips","2024-06-30",cutoff)
                self.assertEqual(selection.read(conn,old)["total"], 3)
                watch_files.tick(conn)
                self.assertEqual(watch_files.history(conn,"chips"), current)

    @unittest.skipUnless(os.name == "nt", "Windows rename with an open read handle")
    def test_replace_during_protected_read_retries_without_promoting_old_bytes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(universe.time, "sleep"):
            directory = Path(tmp)
            csv, new = directory / "chips.csv", directory / "replacement.csv"
            csv.write_bytes(names("AMD"))
            with closing(db.connect(directory/"desk.sqlite")) as conn:
                watch_files.bind(conn,"chips",csv)
                csv.write_bytes(names("AMD","NVDA"))
                new.write_bytes(names("AMD","MSFT"))
                original_stat = os.fstat
                def replace_after_open(fd):
                    metadata = original_stat(fd)
                    csv.rename(directory / "previous.csv")
                    os.replace(new,csv)
                    return metadata
                with patch.object(universe.os,"fstat",side_effect=replace_after_open):
                    watch_files.tick(conn)
                self.assertEqual(len(watch_files.history(conn,"chips")),1)
                watch_files.tick(conn)
                history = watch_files.history(conn,"chips")
                self.assertEqual(len(history),2)
                self.assertEqual([m["label"] for m in history[0]["members"]],["AMD","MSFT"])

    def test_named_file_change_restarts_review_and_original_order(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(universe.time,"sleep"):
            folder = Path(tmp)
            path = folder / "desk.sqlite"
            selected = folder / "list.csv"
            selected.write_bytes(names("NVDA"))
            with closing(db.connect(path)) as conn:
                watch_files.bind(conn,"chips",selected)
                baseline = watch_files.history(conn,"chips")[0]
                self.assertTrue(baseline["is_baseline"])
            with closing(db.connect(path)) as conn:
                universe.import_snapshot(conn,names("AMD"),source_id="other",complete=True)
                new = selected.with_suffix(".new")
                new.write_bytes(names("MSFT","NVDA","AMD"))
                os.replace(new,selected)
                self.assertTrue(watch_files.tick(conn))
                snapshot = watch_files.history(conn,"chips")[0]
                self.assertEqual([(m["label"],m["added"]) for m in snapshot["members"]],
                                 [("MSFT",1),("NVDA",0),("AMD",1)])
                watch_files.tick(conn)
                self.assertEqual(len(watch_files.history(conn,"chips")),2)
                selected.write_bytes(names("AMD","NVDA","MSFT"))
                watch_files.tick(conn)
                self.assertEqual(watch_files.history(conn,"chips")[0]["added"],0)
                selected.write_bytes(names("MSFT"))
                watch_files.tick(conn)
                self.assertEqual(len(watch_files.history(conn,"chips")[0]["members"]),3)
                candidate = universe.universe(conn)["candidates"][0]["id"]
                selected.write_bytes(b"ticker,conid\n\x22AMD")
                watch_files.tick(conn)
                self.assertEqual(len(watch_files.history(conn,"chips")[0]["members"]),3)
                selected.unlink()
                watch_files.tick(conn)
                with self.assertRaises(ValueError):
                    universe.accept_candidate(conn,candidate)
                selected.write_bytes(names("MSFT"))
                watch_files.tick(conn)
                candidate = universe.universe(conn)["candidates"][0]["id"]
                universe.accept_candidate(conn,candidate)
                selected.write_bytes(names("MSFT","AMD"))
                watch_files.tick(conn)
                self.assertEqual(watch_files.history(conn,"chips")[0]["added"],1)
                amd = next(r for r in universe.active_instruments(conn) if r["ticker"]=="AMD")
                self.assertEqual(sorted(amd["source_ids"]),["chips","other"])
                self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())

    def test_sec_index_retains_batch_and_amendment_quiet_cache_and_source_errors(self):
        checked = db.instant("2025-01-17T15:00:00Z")
        filings = [
            ("8-K","2024-08-28","0001045810-24-000262","nvda-20240828.htm","2024-08-28T20:21:16Z","2.02,9.01"),
            ("10-Q","2025-01-16","0000000001-25-000002","q.htm","",""),
            ("10-Q/A","2025-01-17","0000000001-25-000003","qa.htm","2025-01-17T14:30:00Z",""),
        ]
        packet = submissions("0001045810",filings)
        with (closing(db.connect(":memory:")) as conn, patch.object(providers,"sec_contact",return_value="offline@example.invalid"),
              patch.object(evidence,"now",side_effect=lambda: checked)):
            universe.import_snapshot(conn,names("NVDA"),complete=True)
            listing = universe.active_instruments(conn)[0]
            with patch.object(providers,"_fetch",return_value=packet) as fetch:
                captured = evidence.capture_public(conn,listing,"sec_index")
                self.assertEqual(captured["status"],"ok")
                self.assertIn("3 new",captured["message"])
                self.assertEqual(evidence.capture_public(conn,listing,"sec_index")["checked_at"],checked)
                fetch.assert_called_once()
                checked = db.instant("2025-01-17T16:00:00Z")
                self.assertIn("0 new",evidence.capture_public(conn,listing,"sec_index")["message"])
            result = disclosures.coverage(conn,listing)
            self.assertEqual(len(result["events"]),3)
            self.assertEqual(filing_passages.select(packet, listing["cik"], checked)[1],filings[0][2])
            day = next(e for e in result["events"] if e["form"]=="10-Q")
            self.assertIn("2025-01-17T05:00",day["published_range"])
            self.assertEqual(day["first_seen"],db.instant("2025-01-17T15:00:00Z"))
            self.assertEqual(evidence.document_bytes(conn,listing["id"],captured["document_id"]),packet)
            checked = db.instant("2025-01-17T17:00:00Z")
            with patch.object(providers,"_fetch",return_value=submissions("0000002488",filings)):
                self.assertEqual(evidence.capture_public(conn,listing,"sec_index")["status"],"error")
            self.assertEqual(len(disclosures.coverage(conn,listing)["events"]),3)

    def test_scheduled_discovery_budgets_and_witness_timestamps(self):
        start = datetime.fromisoformat("2025-08-15T10:00:00+00:00")
        clock = start
        def stamp():
            return db.instant(clock.isoformat())
        available = db.instant((start+timedelta(seconds=1)).isoformat())
        release = "New issuer release"
        def transport(host, path, **options):
            present = clock > start
            if host == providers.SEC_HOST:
                rows = [("10-Q","2025-08-15","0001045810-25-000001","income.htm",available,"")] if present else []
                return submissions("0001045810",rows)
            self.assertEqual(host,providers.ISSUER_HOST)
            rows = [("Old release","Thu, 14 Aug 2025 10:00:00 +0000")]
            if present:
                rows.append((release,"Fri, 15 Aug 2025 10:00:01 +0000"))
            return ("<rss><channel><title>Press Release - NVIDIA Newsroom</title>"+"".join(
                f"<item><title>{title}</title><link>https://nvidianews.nvidia.com/news/{title.replace(' ','-')}</link>"
                f"<pubDate>{date}</pubDate></item>" for title,date in rows)+"</channel></rss>").encode()
        with (closing(db.connect(":memory:")) as conn, patch.object(db,"now",side_effect=stamp),
              patch.object(evidence,"now",side_effect=stamp),patch.object(providers,"_fetch",side_effect=transport),
              patch.object(providers,"sec_contact",return_value="offline@example.invalid")):
            universe.import_snapshot(conn,names("NVDA"),complete=True)
            listing = universe.active_instruments(conn)[0]
            cadence = sources_calendar.recommended(listing)
            for route in ("sec_index","issuer_news"):
                monitor.configure(conn,listing["id"],route,cadence[route],True,at=stamp())
            for minutes in (0,60,120,180,240):
                clock = start+timedelta(minutes=minutes)
                while monitor.tick(conn,at=stamp()):
                    pass
            events = disclosures.coverage(conn,listing)["events"]
            targets = {e["route"]:e for e in events if e["title"]!="Old release"}
            self.assertEqual(set(targets),{"sec_index","issuer_news"})
            for route, expectation in (("sec_index",3599),("issuer_news",14399)):
                event = targets[route]
                disclosures.record_witness(conn,listing["id"],event["passage_id"],available,"Controlled publisher fixture")
                refreshed = next(e for e in disclosures.coverage(conn,listing)["events"] if e["passage_id"]==event["passage_id"])
                self.assertEqual(refreshed["witnesses"][0]["seconds_to_readable"],expectation)

    def test_index_and_news_only_link_after_specific_filed_exhibit(self):
        filing = ("8-K","2024-08-28","0001045810-24-000262","nvda-20240828.htm","2024-08-28T20:21:16Z","2.02,9.01")
        packet = submissions("0001045810",[filing])
        title = "NVIDIA Announces Financial Results for Second Quarter Fiscal 2025"
        slug = title.lower().replace(" ","-")
        rss = (f"<rss><channel><title>Press Release - NVIDIA Newsroom</title><item><title>{title}</title>"
               f"<link>https://nvidianews.nvidia.com/news/{slug}</link>"
               "<pubDate>Wed, 28 Aug 2024 16:20:00 -0400</pubDate></item></channel></rss>").encode()
        # Small document with the filing identity and release exhibit preserved from the public archive.
        filing_html = b"""<ix:nonnumeric name="dei:EntityCentralIndexKey">1045810</ix:nonnumeric>
            <p>Item 2.02 Results of Operations</p><p>The issuer issued a press release announcing its quarterly results.</p>
            <a href="q2fy25pr.htm">Quarterly press release</a>"""
        with (closing(db.connect(":memory:")) as conn, patch.object(providers,"sec_contact",return_value="offline@example.invalid"),
              patch.object(filing_passages.time,"sleep")):
            universe.import_snapshot(conn,names("NVDA"),complete=True)
            listing = universe.active_instruments(conn)[0]
            with patch.object(providers,"_fetch",side_effect=[rss,packet]):
                self.assertEqual(evidence.capture_public(conn,listing,"issuer_news")["status"],"ok")
                self.assertEqual(evidence.capture_public(conn,listing,"sec_index")["status"],"ok")
            self.assertFalse(disclosures.coverage(conn,listing)["relations"])
            future = db.instant((datetime.fromisoformat(db.now())+timedelta(seconds=3)).isoformat())
            with (patch.object(evidence,"now",return_value=future),patch.object(providers,"_fetch",side_effect=[packet,filing_html])):
                self.assertEqual(evidence.capture_public(conn,listing,"sec_filing")["status"],"ok")
            linked = disclosures.coverage(conn,listing)["relations"]
            self.assertEqual([(r["judgment"],r["origins"]) for r in linked],[("same_account",["Issuer NVDA"])])

    def test_fixed_membership_ranking_corrections_and_wrong_periods(self):
        with closing(db.connect(":memory:",fixture=True)) as conn:
            universe.import_snapshot(conn,names("NVDA","MSFT","AMD"),complete=True)
            listings = {r["ticker"]:r for r in universe.active_instruments(conn)}
            def report(ticker, current, prior, *, start="2024-04-01", end="2024-06-30", unit="USD"):
                listing = listings[ticker]
                facts = [evidence.revenue("CIK"+listing["cik"],label,a,b,str(value),unit=unit)
                         for label,a,b,value in (("current",start,end,current),("prior","2023-04-01","2023-06-30",prior))]
                stamp = db.now()
                payload = json.dumps(facts).encode()
                with db.write(conn) as seq:
                    evidence._save(conn,seq,listing["id"],"fixture","fixture:"+ticker,ticker,
                                   evidence._stage(conn,"full",payload),
                                   [(f["period_end"],f["value"],stamp,f) for f in facts],stamp,
                                   published="2024-08-01",precision="day",retention="full",fixture=True)
            report("NVDA",120,100)
            report("AMD",210,200)
            boundary = db.now()
            old = selection.freeze(conn,"personal","2024-06-30",boundary)
            result = selection.read(conn,old)
            self.assertEqual((result["comparable"],result["total"]),(2,3))
            self.assertEqual([(r["rank"],r["growth"]) for r in result["rows"] if "rank" in r],
                             [(1,"20.0000"),(2,"5.0000")])
            self.assertEqual([r["label"] for r in result["rows"]],["NVDA","AMD","MSFT"])
            universe.import_snapshot(conn,names("NVDA","AMD","MSFT","NEW"),complete=True)
            report("AMD",240,200)
            report("MSFT",20,0)
            latest = selection.read(conn,selection.freeze(conn,"personal","2024-06-30"))
            self.assertEqual((latest["comparable"],latest["total"]),(2,4))
            self.assertEqual([r.get("rank") for r in latest["rows"]],[1,1,None,None])
            self.assertIn("positive",latest["rows"][2]["gap"])
            self.assertEqual(selection.read(conn,old),result)
            self.assertEqual(selection.freeze(conn,"personal","2024-06-30",boundary),old)
            same = selection.read(conn,selection.freeze(conn,"personal","2024-06-30",boundary,"NVDA,AMD"))
            self.assertEqual([r["growth"] for r in same["rows"]],["20.0000","5.0000"])
            report("AMD",210,200,start="2024-01-01",end="2024-03-31")
            report("NVDA",120,100,unit="shares")
            bad = selection.read(conn,selection.freeze(conn,"personal","2024-06-30"))
            self.assertEqual(bad["comparable"],0)

    def test_web_forms_bind_open_company_and_freeze_without_remote_services(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(universe.time,"sleep"):
            path = Path(tmp)/"desk.sqlite"
            selected = Path(tmp)/"chips.csv"
            selected.write_bytes(names("AMD","NVDA"))
            client = TestClient(web.application(path,8765,"key",csrf="abc"),base_url="http://127.0.0.1:8765")
            client.auth=("research","key")
            client.headers["Origin"]="http://127.0.0.1:8765"
            bound = client.post("/actions/watch-file",data={"source":"chips","path":str(selected),"csrf":"abc"})
            self.assertEqual(bound.status_code,200)
            self.assertIn("File baseline",bound.text)
            with closing(db.connect(path)) as conn:
                item = universe.active_instruments(conn)[0]
            self.assertIn("Independent news",client.get("/companies/"+item["id"]).text)
            result = client.post("/actions/selection",data={"source":"chips","quarter":"2024-06-30","csrf":"abc"})
            self.assertEqual(result.status_code,200)
            self.assertIn("0 comparable / 2 selected",result.text)

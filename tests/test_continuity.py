import gzip
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from stockinsight import continuity, db, macro, monitor_catalog, monitor_feeds
from stockinsight import monitor_stream as stream, routing, universe, watch_sources, workbench
from stockinsight.agent_tasks import shift


START = db.instant("2026-12-15T13:27:00Z")
CALENDAR = b"""<table><tr><td>December 2026</td></tr>
<tr><td class="somatdR dirColL"><div>15 <br><span>
<a href="https://example.com/cpi.toc.htm">Other release</a><br/>(08:00)
<a href="https://www.bls.gov/pPI/">Producer prices</a><br/>(08:30)
</span></div></td></tr></table>"""


def observations(period=11, *, invalid=None):
    series = []
    for code, amount in (("WPSFD4", "100.05"), ("WPUFD4", "102"), ("CUSR0000SA0","97"),
                         ("CUUR0000SA0","100"), ("CES0000000001","158990"), ("LNS14000000","4.1")):
        rows = []
        for y,m,v in [(2026,period,amount),(2026,period-1,"100"),(2025,period,"100")]:
            rows.append(dict(year=str(y),period=f"M{m:02}",value="-" if invalid==code else v))
        series.append(dict(seriesID=code,data=rows))
    return json.dumps({"status":"REQUEST_SUCCEEDED","Results":{"series":series}}).encode()


class Observations(unittest.TestCase):
    def setUp(self):
        self.c = db.connect(":memory:")
        self.addCleanup(self.c.close)

    def test_healthy_intake_does_not_mask_failed_callback_or_router(self):
        continuity.start_lanes(self.c,START)
        self.assertTrue(all(r["state"]=="starting" for r in continuity.lanes(self.c,START)))
        checked = shift(START,191)
        continuity.pulse(self.c,checked)
        continuity.progress(self.c,"fast",checked)
        view = continuity.summary(self.c,checked)
        self.assertNotIn("scheduler",view["issues"])
        self.assertIn("stalled",view["issues"])
        self.assertEqual({r["lane"] for r in view["lanes"] if r["state"]=="stalled"},{"sender","router"})
        for name in ("router","sender"):
            continuity.progress(self.c,name,checked)
        self.assertNotIn("stalled",continuity.issues(self.c,checked))
        self.assertIn("stalled",continuity.issues(self.c,shift(START,901)))

    def test_worker_reopens_after_failed_connect_and_rolled_back_operation(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))/"desk"/"research.sqlite3"
        con = db.connect(path)
        self.addCleanup(con.close)
        continuity.start_lanes(con,db.now())
        stop = threading.Event()
        delays = []
        def wait(delay):
            delays.append(delay)
            if len(delays)>2:
                stop.set()
        def action(conn):
            if len(delays)==1:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM scheduler_lanes")
                raise RuntimeError("fixture interruption")
            self.assertEqual(conn.execute("SELECT count(*) FROM scheduler_lanes").fetchone()[0],5)
        with patch.object(stream,"connect",side_effect=[sqlite3.OperationalError("busy"),db.connect(path),db.connect(path)]), \
                patch.object(stop,"wait",side_effect=wait), self.assertLogs(stream.__name__,level="ERROR"):
            stream._worker(path,stop,"sender",action)
        self.assertEqual(delays,[2,4,2])
        self.assertTrue(con.execute("SELECT last_ok FROM scheduler_lanes WHERE lane='sender'").fetchone()[0])

    def test_reduced_bls_coverage_keeps_diagnostics_until_a_second_path_breaks(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))/"desk"/"research.sqlite3"
        conn = db.connect(path)
        self.addCleanup(conn.close)
        now = db.now()
        for name in ("bls_calendar","bls_latest","nyfed_schedule","bls_series"):
            state = "degraded" if name in ("bls_calendar","bls_latest") else "ok"
            conn.execute("INSERT INTO feed_state(source_id,next_due,coverage,last_success) VALUES(?,?,?,?)",
                         (name,shift(now,600),state,now))
        limited = continuity.inspect(path)
        self.assertIn("feeds",limited["issues"])
        self.assertTrue(limited["limited_only"])
        self.assertNotIn("outages",limited)
        self.assertEqual(continuity.inspect(path,include_sources=True)["outages"],{})
        conn.execute("INSERT INTO feed_state(source_id,next_due,coverage,last_success) VALUES(?,?,'degraded',?)",
                     ("example",shift(now,600),now))
        self.assertEqual(continuity.inspect(path,include_sources=True)["outages"],{"example":now})
        conn.execute("UPDATE feed_state SET coverage='ok' WHERE source_id='example'")
        conn.execute("UPDATE feed_state SET coverage='degraded' WHERE source_id='bls_series'")
        self.assertFalse(continuity.inspect(path)["limited_only"])

    def test_optional_gateway_distinguishes_lost_telemetry_and_reconnection(self):
        def phase(seconds):
            return continuity.summary(self.c,shift(START,seconds))["connection"]
        self.assertIsNone(phase(0))
        for gap,name in [(0,"connecting"),(2,"ready"),(35,"ready")]:
            continuity.channel(self.c,name,shift(START,gap))
        self.assertEqual(phase(40)["since"],shift(START,2))
        self.assertNotIn("connection",continuity.issues(self.c,shift(START,40)))
        self.assertEqual(phase(186)["phase"],"stale")
        self.assertIn("connection",continuity.issues(self.c,shift(START,186)))
        for gap,name in [(187,"uncertain"),(200,"offline"),(220,"ready")]:
            continuity.channel(self.c,name,shift(START,gap))
        view = continuity.summary(self.c,shift(START,221))
        self.assertEqual(view["connection"]["last_ok"],shift(START,220))
        self.assertEqual([row["phase"] for row in view["connection_history"]],
                         ["ready","offline","uncertain","ready","connecting"])
        continuity.channel(self.c,"stopped",shift(START,228))
        self.assertIsNone(phase(230))

    def test_partial_coverage_requires_both_current_alternatives(self):
        self.c.executemany("INSERT INTO feed_state(source_id,coverage,last_success,next_due) VALUES(?,?,?,?)",
            [(name,status,START,shift(START,60)) for name,status in (
             ("bls_calendar","degraded"),("bls_latest","degraded"),("nyfed_schedule","ok"),
             ("bls_series","ok"),("us_session_prices","partial"))])
        continuity.pulse(self.c,START)
        self.c.executemany("INSERT INTO subscriptions VALUES(?,?,'test',?,?)",
            [(name,name,shift(START,3600),START) for name in ("alert.qualified","research.requested","agent.requested")])
        with patch.object(db,"now",return_value=START):
            self.assertTrue(workbench.daily_brief(self.c)["blocking"])  # No verified prices.
            self.c.execute("UPDATE feed_state SET active=0 WHERE source_id='us_session_prices'")
            brief = workbench.daily_brief(self.c)
            self.assertEqual((brief["state"],brief["blocking"],len(brief["limitations"])),("quiet",False,1))
            self.c.execute("UPDATE feed_state SET next_due=? WHERE source_id='bls_series'",(shift(START,-160),))
            self.assertEqual(workbench.daily_brief(self.c)["state"],"incomplete")
            self.c.execute("UPDATE feed_state SET next_due=?",(START,))
            continuity.channel(self.c,"offline",START)
            self.assertTrue(workbench.daily_brief(self.c)["blocking"])

    def test_calendar_requires_dated_bls_link_and_converts_eastern(self):
        items, absent = macro.schedule(CALENDAR, date(2026,12,1), "https://example.com")
        self.assertEqual(absent,["cpi","jobs"])
        self.assertEqual(items[0]["occurred_at"],shift(START,180))
        self.assertNotIn("published_at",items[0])
        with self.assertRaises(ValueError):
            macro.schedule(CALENDAR, date(2027,1,1), "https://example.com")
        with self.assertRaises(ValueError):
            macro.schedule(CALENDAR.replace(b"www.bls.gov",b"www.bls.gov.evil"),date(2026,12,1),"")
        july = CALENDAR.replace(b"December",b"July")
        self.assertIn("12:30:00",macro.schedule(july,date(2026,7,1),"")[0][0]["occurred_at"])

    def test_second_filing_witness_and_specific_source_fallback(self):
        cik = "0000123456"
        company = monitor_feeds.source_for_issuer(cik)
        market = monitor_feeds.SOURCES["edgar_8k"]
        universe.import_snapshot(self.c,b"ticker\nEX",complete=True)
        watched = [dict(universe.active_instruments(self.c)[0],cik=cik,resolution_status="resolved")]
        item = dict(form="8-K",title="8-K · EX",external_id="0000123456-26-000012",published_at=START,
                    text="8-K · 0000123456-26-000012 · 2.02,9.01",items="2.02,9.01",cik=cik)
        with db.write(self.c):
            self.c.executemany("INSERT INTO feed_state(source_id,next_due) VALUES(?,?)",
                               [(s.id,START) for s in (company,market)])
            stream.record(self.c,company,item,b"issuer",START,watched)
        self.assertEqual(continuity.filing_checks(self.c,START,START)["waiting"],1)

        past = shift(START,1805)
        result = continuity.filing_checks(self.c,START,past)
        self.assertEqual((result["company_only"],result["unmatched"][0]["accession"]),(1,item["external_id"]))
        guide = json.loads(self.c.execute("SELECT structured_facts FROM event_versions").fetchone()[0])
        self.assertIn("经营业绩",guide["headline"])
        self.assertIn("业绩附件",guide["next_check"])
        self.assertEqual(monitor_feeds.filing_guide(dict(item,items="5.07,9.01"))["timeout_tier"],2)
        self.assertNotIn("timeout_tier",monitor_feeds.filing_guide(dict(item,items="4.02,5.07")))
        with db.write(self.c):
            stream.record(self.c,market,dict(item,title="8-K - EX"),b"market",past,watched)
        check = continuity.filing_checks(self.c,START,past)
        self.assertEqual((check["total"],check["both"],check["company_only"]),(1,1,0))
        self.assertEqual(continuity.filing_checks(self.c,START,START)["waiting"],1)

    def test_only_fresh_reports_are_current_attention(self):
        body = dict(story_id="old",headline="Earlier release",affected=["XX"])
        with db.write(self.c):
            group = routing.recovery(self.c,START)
            routing._save(self.c,body,"analysis",1,START,group)
            routing._save(self.c,dict(story_id="new",headline="Current",affected=["YY"]),"analysis",2,START)
        with patch.object(db,"now",return_value=shift(START,600)):
            home = workbench.overview(self.c)
            self.assertEqual((home["total"],home["urgent"],home["brief"]["recovered_24h"]),(1,0,1))
            self.assertEqual(home["brief"]["top"]["headline"],"Current")
            self.assertEqual(list(workbench.watch_signals(self.c)),["YY"])
            self.assertEqual(len(workbench.feed(self.c,"analysis")["items"]),2)

    def test_meeting_dates_distinct_from_matching_release_and_cancelled_schedule(self):
        source = monitor_feeds.SOURCES["fed_calendar"]
        raw = b"""<h4><a>2027 FOMC Meetings</a></h4>
        <div class="row fomc-meeting"><div class="fomc-meeting__month"><strong>Apr/May</strong></div>
        <div class="fomc-meeting__date">30-1*</div>
        <a href="/newsevents/pressreleases/monetary20270501a.htm">HTML</a></div>
        <div class="row fomc-meeting"><div class="fomc-meeting__month">June</div>
        <div class="fomc-meeting__date">15-16</div><p>Monetary Policy Strategy Meeting</p></div>"""
        first = db.instant("2027-04-20T16:00:00Z")
        stamp = db.instant("2027-05-01T18:00:00Z")
        rows = monitor_feeds.parse(source,raw,first)
        self.assertEqual(rows[0]["occurred_at"],"2027-05-01")
        macro.record_meetings(self.c,[r|{"statement":None} for r in rows],first)
        self.assertEqual([r["status"] for r in continuity.policy_checks(self.c,first)],["planned","strategy"])
        macro.record_meetings(self.c,rows,stamp)
        self.assertEqual(continuity.policy_checks(self.c,stamp)[0]["status"],"missing")
        item = dict(external_id="a",title="Fed",text="Statement",published_at=stamp,url=rows[0]["statement"])
        with db.write(self.c):
            stream.record(self.c,monitor_feeds.SOURCES["fed_monetary"],item,b"raw",shift(stamp,60),[])
        self.assertEqual(continuity.policy_checks(self.c,shift(stamp,70))[0]["status"],"seen")
        macro.record_meetings(self.c,rows[:1],shift(stamp,90))
        self.assertEqual(len(continuity.policy_checks(self.c,shift(stamp,90))),1)
        with self.assertRaises(ValueError):
            monitor_feeds.parse(source,raw.replace(b"30-1*",b"26-9"),first)

    def test_sec_compression_and_off_hours(self):
        response = Mock()
        response.getheader.return_value = "gzip"
        response.read.return_value = gzip.compress(b"*r"*20000)
        self.assertEqual(monitor_feeds._read_response(response,40000),b"*r"*20000)
        with self.assertRaises(ValueError):
            monitor_feeds._read_response(response,39999)
        self.assertEqual(monitor_feeds.sec_due(START),shift(START,60))
        weekend = db.instant("2026-12-12T13:00:00Z")
        self.assertEqual(monitor_feeds.sec_due(weekend),shift(weekend,600))
        self.assertEqual(monitor_feeds.sec_due("2026-12-14T10:58:00Z"),db.instant("2026-12-14T11:00:00Z"))

    def test_figures_are_paired_and_revision_is_not_a_new_release(self):
        day = date(2026,12,15)
        items, missing = macro.indicators(observations(), day)
        self.assertFalse(missing)
        ppi = next(i for i in items if i["indicator"]=="ppi")
        self.assertIn("+0.1%",ppi["text"])
        self.assertIn("+2.0%",ppi["text"])
        self.assertNotIn("published_at",ppi)
        partial, missing = macro.indicators(observations(invalid="WPSFD4"),day)
        self.assertEqual((len(partial),missing),(2,["ppi"]))
        with self.assertRaises(ValueError):
            macro.indicators(observations(),date(2026,11,1))
        with self.assertRaises(ValueError):
            macro.indicators(b'{"status":"REQUEST_FAILED"}', day)
        source = monitor_catalog.SOURCES["bls_series"]
        with db.write(self.c):
            stream.record(self.c,source,ppi,b"release",START,[])
            stream.record(self.c,source,dict(ppi,text="Updated series"),b"revision",shift(START,60),[])
        self.assertEqual([r[0] for r in self.c.execute("SELECT lane FROM event_versions ORDER BY version")],["fast","batch"])

    def test_quota_charged_before_request_across_failures(self):
        with db.write(self.c):
            for i in range(macro.DAY_LIMIT):
                self.assertIsNone(macro.reserve(self.c,shift(START,i)))
            self.assertEqual(macro.reserve(self.c,shift(START,300)),shift(START,86401))
            self.assertIsNone(macro.reserve(self.c,shift(START,86402)))
        self.assertEqual(macro.next_poll(START),shift(START,190))
        self.assertGreater(macro.next_poll(shift(START,190),failed=True), shift(START,249))

    def test_scheduled_probe_from_baseline_through_observation(self):
        day = date(2026,12,15)
        schedule, _ = macro.schedule(CALENDAR,day,"https://example.com")
        with db.write(self.c):
            stream.record(self.c,monitor_feeds.SOURCES["nyfed_schedule"],schedule[0],CALENDAR,START,[],baseline=True)
        def packet(source, state):
            raw = observations(10 if not state["last_success"] else 11)
            data, _ = macro.indicators(raw,day)
            return dict(raw=raw,items=[i for i in data if i["indicator"]=="ppi"],status=200,received_at=state["poll_at"])
        source = monitor_catalog.SOURCES["bls_series"]
        with patch.object(stream,"_sources",return_value=({source.id:source},[])),patch.object(watch_sources,"sources",return_value=[]):
            stream.tick(self.c,at=START,fetch=packet)
            self.assertEqual(continuity.release_checks(self.c,START)[0]["status"], "planned")
            self.assertEqual(continuity.release_checks(self.c,shift(START,2100))[0]["status"], "missing")
            stream.tick(self.c,at=shift(START,190),fetch=packet)
        for delta in (190,281):
            routing.maintain(self.c,shift(START,delta))
        summary = continuity.summary(self.c,shift(START,282))
        check = summary["scheduled"][0]
        self.assertEqual(check["status"],"seen")
        self.assertTrue(check["observation"]["inbox_id"])
        self.assertEqual(summary["natural"]["main"],0)
        self.assertEqual(summary["natural"]["reports"],1)
        ident = check["observation"]["inbox_id"]
        self.c.execute("UPDATE outbox SET first_fetched_at=? WHERE id=?",(shift(START,285),ident))
        self.c.execute("INSERT INTO delivery_receipts VALUES(?,?,?,?,?)",
                       (ident,"main_dot","observed","fixture",shift(START,292)))
        summary = continuity.summary(self.c,shift(START,300))
        natural = summary["natural"]
        self.assertEqual([natural[k] for k in ("reports","fetched","main","phone")],[1,1,1,0])
        self.assertEqual(summary["scheduled"][0]["observation"]["main_at"],shift(START,292))
        self.assertEqual(routing.latency(self.c,shift(START,300))["groups"][0]["within_target"],0)

    def test_recent_delivery_counts_envelopes_not_items_or_faults(self):
        from stockinsight.assistant_events import recent_delivery
        with db.write(self.c):
            for category in ("analysis","health","catch_up","digest"):
                msg = routing._save(self.c,dict(headline="Test",report_ids=["a","b","c"]),category,
                                    2 if category in ("catch_up","digest") else 1,START)
            ident = msg["alert_id"]
            routing._save(self.c,dict(headline="In queue"),"analysis",2,START)
            routing._save(self.c,dict(headline="Too old"),"analysis",1,shift(START,-86401))
            self.c.execute("UPDATE outbox SET first_fetched_at=?,fully_fetched_at=? WHERE id=?",
                           (shift(START,1100),shift(START,1100),ident))
            self.c.execute("INSERT INTO delivery_receipts VALUES(?,?,?,?,?)",
                           (ident,"phone_lock_screen","observed","fixture",shift(START,1120)))
            self.c.execute("INSERT INTO delivery_receipts VALUES(?,?,?,?,?)",
                           (ident,"main_dot","not_received","fixture",shift(START,1200)))
        early = recent_delivery(self.c,shift(START,20))
        self.assertEqual([early[k] for k in ("health","catch_up","pending")],[1,1,1])
        self.assertEqual([early["market"][k] for k in ("reports","urgent","digests","fetched","phone","main_missed")],
                         [2,1,1,0,0,0])
        self.assertEqual(recent_delivery(self.c,shift(START,1000))["market"]["unread_after_grace"],2)
        after = recent_delivery(self.c,shift(START,1210))
        self.assertEqual([after["market"][k] for k in ("accepted","fetched","read_late","main","main_missed","phone")],
                         [0,1,1,0,1,1])
        self.assertNotIn("fixture",json.dumps(after))
        self.assertNotIn("Test",json.dumps(after))

    def test_health_and_interruption_do_not_assume_delivery(self):
        self.assertIn("scheduler",continuity.issues(self.c,START))
        for delta in (0,60,601,661):
            with db.write(self.c):
                continuity.pulse(self.c,shift(START,delta))
        summary = continuity.summary(self.c,shift(START,670))
        self.assertEqual(summary["interruption_count"],1)
        self.assertEqual(summary["interrupted_seconds"],541)
        self.assertIn("main",summary["issues"])
        self.assertNotIn("scheduler",summary["issues"])
        self.assertIn("scheduler",continuity.issues(self.c,shift(START,900)))
        with self.assertRaises(ValueError):
            continuity.feedback(self.c,"missing","useful")

    def test_known_gap_is_idempotent_scoped_and_excluded_from_natural_results(self):
        source = monitor_catalog.SOURCES["bea_release"]
        with db.write(self.c):
            continuity.pulse(self.c,START)
            for seconds in (-20000,-600,None):
                stream.record(self.c,source,dict(external_id=str(seconds),title="Test",text="Official",
                              published_at=shift(START,seconds) if seconds else None),b"releases",START,[],baseline=True)
        with patch.object(stream,"_sources",return_value=({source.id:source},[])):
            for count in (1,0):
                outcome = stream.recover_baseline(self.c,shift(START,-800),at=shift(START,1000))
                self.assertEqual(len(outcome["restored"]),count)
            with self.assertRaises(ValueError):
                stream.recover_baseline(self.c,shift(START,-15*86400),at=shift(START,1000))
        for delta in (1000,1601,1801):
            routing.maintain(self.c,shift(START,delta))
        inbox = routing.inbox(self.c)["items"]
        self.assertEqual([i["kind"] for i in inbox],["catch_up"])
        report = routing.report(self.c,inbox[0]["alert_id"])
        self.assertEqual(report["unverified_count"],1)
        self.assertEqual(report["window_start"],shift(START,-800))
        self.assertEqual(report["items"][0]["sources"][0]["received_at"],START)
        self.assertEqual(continuity.summary(self.c,shift(START,1801))["natural"]["reports"],0)

    def test_both_directories_allow_disclosure_without_share_class(self):
        universe.import_snapshot(self.c,b"ticker\nABC",complete=True)
        with db.write(self.c):
            watch_sources._apply_directory(self.c,[("ABC","NASDAQ",None,"ABC Holdings")],"nasdaq")
            watch_sources._apply_directory(self.c,[("NASDAQ","ABC","0000000999","ABC Holdings")],"sec")
        row = universe.active_instruments(self.c)[0]
        self.assertEqual(row["resolution_status"],"issuer_matched")
        self.assertEqual(row["cik"],"0000000999")
        self.assertFalse(monitor_catalog.us_listing(row))
        self.assertIsNone(row["security_type"])
        with db.write(self.c):
            watch_sources._apply_directory(self.c,[("NASDAQ","ABC","0000000123","Another")],"sec")
        row = universe.active_instruments(self.c)[0]
        self.assertEqual(row["resolution_status"],"issuer_unverified")
        self.assertIsNone(row["cik"])

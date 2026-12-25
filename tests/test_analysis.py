import json
import os
import unittest
from contextlib import closing
from unittest.mock import patch

from stockinsight import agent_tasks, assistant_mcp, db, market_feeds, monitor_feeds, monitor_stream, preferences, routing, workbench


class AnalysisPipelineTests(unittest.TestCase):
    stamp = db.instant("2025-01-13T14:00:00Z")

    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(":memory:")))
        self.wire = monitor_feeds.Source("wire","https://example.com/news","news",60)
        self.enterContext(patch.dict(os.environ,STOCKINSIGHT_DIGEST_TIMES="10:00"))
        os.environ.pop("STOCKINSIGHT_DIGEST_INTERVAL_MINUTES", None)
        self.enterContext(patch.object(agent_tasks,"now",side_effect=lambda:self.stamp))

    def tick(self,seconds):
        self.stamp = agent_tasks.shift(self.stamp,seconds)
        routing.maintain(self.conn,self.stamp)

    def articles(self,n):
        with db.write(self.conn):
            for i in range(n):
                item = dict(external_id=str(i),title=f"Development {i}",text=f"Source passage {i}",url=f"https://example.com/{i}")
                monitor_stream.record(self.conn,self.wire,item,b"source",self.stamp,[])

    def rpc(self,name,role="worker",**args):
        response = assistant_mcp.rpc(self.conn,"tools/call",{"name":name,"arguments":args},role=role)
        self.assertFalse(response["isError"],response["content"])
        return json.loads(response["content"][0]["text"])

    def results(self,items,category,tier):
        return dict(members=[x["member"] for x in items],tier=tier,category=category,headline="Equipment order change",
                    push=dict(reason="context" if tier==3 else "judgment",
                              wait_cost="Order window closes before the next digest." if tier==1 else None,
                              deadline=agent_tasks.shift(self.stamp,60) if tier==1 else None),
                    investment=dict(fact="设备订单调整。",refs=[items[0]["passages"][0]["id"]],
                                    premise="是否提前交货",support="direct",change="open",
                                    alternative="数量可能不变。",trigger="核对下一季订单。"),
                    transmission="Orders bring forward optical component demand.",affected=["OPT"],
                    bullish="Component volume could rise.",bearish="Expedited orders can reduce margins.",
                    uncertainty="Customer volumes are undisclosed.",next_check="Check next quarter's bookings.",
                    passage_ids=[x["passages"][0]["id"] for x in items])

    def test_workbench_groups_revisions_before_paging_and_filtering(self):
        self.articles(3)
        self.tick(300)
        job = self.rpc("claim_task")
        lease = {k:job[k] for k in ("task_id","lease")}
        items = self.rpc("task_context",**lease)["items"]
        first = self.results(items[:2],"industry",1)
        second = self.results(items[2:],"shipping",2)
        self.rpc("submit_task",**lease,result={"findings":[first,second]})
        before = workbench.feed(self.conn,"analysis")["items"]
        self.assertEqual(len(before),2)
        self.assertEqual(before[1]["tier"],1)
        # Revise the first story after the second story was already analyzed.
        self.articles(4)
        self.tick(300)
        job = self.rpc("claim_task")
        lease = {k:job[k] for k in ("task_id","lease")}
        revision = self.results(self.rpc("task_context",**lease)["items"],"industry",2)
        revision.update(related_report=before[1]["report_id"],affected=["OPT","BUY"],
                        direction="mixed",symbol_directions={"OPT":"bullish","BUY":"bearish"})
        self.rpc("submit_task",**lease,result={"findings":[revision]})
        self.assertEqual(workbench.feed(self.conn,"analysis",tier=1)["items"],[])
        with patch.object(db,"now",return_value=self.stamp):
            overview = workbench.overview(self.conn)
            self.assertEqual((overview["total"],overview["affected"],overview["urgent"]),(2,2,0))
            signals = workbench.watch_signals(self.conn)
            self.assertEqual((signals["OPT"]["count"],signals["BUY"]["direction"]),(2,"bearish"))

    def test_batch_grouping_provenance_preferences_digest_and_archive(self):
        preferences.update_profile(self.conn,{"tier_overrides":{"industry":2},"muted_categories":["syndication"]})
        self.articles(4)
        self.tick(290)
        self.assertEqual(self.rpc("claim_task"),{})
        self.tick(10)
        job = self.rpc("claim_task")
        lease = {k:job[k] for k in ("task_id","lease")}
        ctx = self.rpc("task_context",**lease)
        self.assertEqual(len(ctx["items"]),4)
        groups = [self.results(ctx["items"][:2],"industry",1),self.results(ctx["items"][2:3],"syndication",1),
                  self.results(ctx["items"][3:],"urgent",1)]
        bad = [*groups[:-1],groups[-1] | {"passage_ids":["unassigned"]}]
        with self.assertRaises(ValueError):
            agent_tasks.submit(self.conn,"public",**lease,result={"findings":bad},apply=routing.apply)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM analysis_reports").fetchone()[0],0)
        for _ in range(2):
            self.assertEqual(self.rpc("submit_task",**lease,result={"findings":groups}),{"state":"done"})
        first = self.rpc("list_reports",role="main",after="0")
        self.assertEqual(len(first["items"]),1)
        self.tick(3300)
        self.tick(90)
        briefs = self.rpc("list_reports",role="main",after=first["next_cursor"])
        self.assertEqual(len(briefs["items"]),1)
        brief = self.rpc("get_alert",role="main",alert_id=briefs["items"][0]["alert_id"])
        self.assertEqual(brief["kind"],"digest")
        grouped = routing.report(self.conn,brief["items"][0]["report_id"])
        self.assertEqual((len(grouped["sources"]),grouped["outside_watchlist"]),(2,["OPT"]))
        self.assertEqual([r[0] for r in self.conn.execute("SELECT tier FROM event_versions ORDER BY rowid")],[2,2,3,1])

    def test_report_excerpts_are_cited_and_frozen_across_surfaces(self):
        self.articles(2)
        self.tick(300)
        job = self.rpc("claim_task")
        lease = {k:job[k] for k in ("task_id","lease")}
        ctx = self.rpc("task_context",**lease)
        original, other = ctx["items"]
        first = self.results([original],"industry",1) | {
            "why_it_matters":"A decision is due today.", "affected_groups":["component makers"]}
        second = self.results([other],"market",3)
        self.rpc("submit_task",**lease,result={"findings":[first,second]})
        alert, = self.rpc("list_reports",role="main")["items"]
        report = self.rpc("get_alert",role="main",alert_id=alert["alert_id"])
        self.assertEqual(report["cutoff"],ctx["cutoff"])
        self.assertEqual(report["affected_groups"],first["affected_groups"])
        source, = report["sources"]
        excerpt, = source["excerpts"]
        self.assertEqual((excerpt["id"],excerpt["text"]),(first["passage_ids"][0],"Source passage 0"))
        # Even a stray reference in a historical body cannot expand access to another member.
        source["passage_ids"].extend(second["passage_ids"])
        report["passage_ids"].extend(second["passage_ids"])
        routing._cited_excerpts(self.conn,report,brief=False)
        self.assertEqual(source["excerpts"],[excerpt])
        self.assertEqual(source["passage_ids"],first["passage_ids"])
        report["cutoff"] = agent_tasks.shift(original["received_at"],-1)
        routing._cited_excerpts(self.conn,report,brief=False)
        self.assertEqual(source["excerpts"],[])
        self.assertEqual(source["passage_ids"],[])

    def test_intake_separates_baseline_archive_pending_batch_and_budget(self):
        source = monitor_feeds.SOURCES["edgar_form4"]
        with db.write(self.conn):
            for n in range(2):
                item = dict(external_id=str(n),title="Ownership",text="Filing",form="4")
                monitor_stream.record(self.conn,source,item,b"filing",self.stamp,[],baseline=n==0)
        self.articles(1)
        with patch.object(monitor_stream,"now",side_effect=lambda:self.stamp):
            desk = monitor_stream.coverage(self.conn)
            intake = desk["intake"]
            self.assertEqual((intake["total"],intake["baseline"],intake["archive"],intake["batch"]),(3,1,1,1))
            self.assertEqual(intake["archive_reasons"],{"unscoped_ownership":1})
            self.assertEqual(intake["not_queued"],{"batch":1})
            self.assertEqual([g["lane"] for g in desk["latency"]["groups"]],["batch"])
            self.tick(300)
            with patch.dict(os.environ,STOCKINSIGHT_BATCH_CLAIMS_PER_HOUR="0"):
                row, = monitor_stream.coverage(self.conn)["worker_activity"]["ready"]
                self.assertEqual((row["tasks"],row["unclaimed"],row["remaining"]),(1,1,0))

    def test_lease_reclaim_retry_limits_and_private_scope(self):
        with db.write(self.conn):
            task = agent_tasks.enqueue(self.conn,"example",{},scope="public",lane="batch",stamp=self.stamp,ttl=900)
        owner = self.rpc("claim_task")
        self.assertFalse(agent_tasks.claim(self.conn,"portfolio"))
        self.assertFalse(self.rpc("claim_task"))
        self.tick(181)
        second = self.rpc("claim_task")
        self.assertNotEqual(owner["lease"],second["lease"])
        with self.assertRaises(ValueError):
            agent_tasks.context(self.conn,"public",task,owner["lease"])
        self.rpc("fail_task",task_id=task,lease=second["lease"])
        self.tick(16)
        third = self.rpc("claim_task")
        self.rpc("fail_task",task_id=task,lease=third["lease"])
        self.tick(16)
        self.assertEqual(self.conn.execute("SELECT state FROM agent_tasks").fetchone()[0],"expired")
        with db.write(self.conn):
            for i in range(13):
                agent_tasks.enqueue(self.conn,"test",{},scope="portfolio",lane="batch",stamp=self.stamp,ttl=900)
        self.assertEqual(sum(bool(agent_tasks.claim(self.conn,"portfolio")) for _ in range(13)),12)

    def test_first_success_recovers_only_dated_releases_since_monitoring_started(self):
        source = monitor_feeds.Source("official","https://example.com/rss","macro",60)
        start = self.stamp
        def fetch(_,state):
            if state["failures"] < 2:
                raise ValueError("Public feed HTTP 403.")
            items = [dict(title=key,text=key,external_id=key,
                          published_at=agent_tasks.shift(start,offset) if offset else None)
                     for key,offset in (("before",-60),("missed",30),("fresh",590),("undated",None))]
            return dict(status=200,raw=b"releases",items=items,received_at=self.stamp)
        with patch.object(monitor_stream,"_sources",return_value=({source.id:source},[])),patch("stockinsight.watch_sources.sources",return_value=[]):
            for offset in (0,60,600,660):
                self.stamp = agent_tasks.shift(start,offset)
                monitor_stream.tick(self.conn,at=self.stamp,fetch=fetch)
        rows = self.conn.execute("SELECT external_id,admission_reason,recovery IS NOT NULL FROM event_versions ORDER BY external_id")
        self.assertEqual([tuple(r) for r in rows],[("before","baseline",0),("fresh","official_event",0),
                                                   ("missed","catch_up_official",1),("undated","baseline",0)])
        self.assertEqual(self.conn.execute("SELECT start_at,end_at FROM feed_gaps").fetchone()[:],
                         (start,agent_tasks.shift(start,600)))

    def test_source_recovery_merges_old_items_and_preserves_fresh_hard_event(self):
        source = monitor_feeds.Source("official","https://example.com/rss","issuer",60,"0000000012")
        listing = {"id":"a","ticker":"ABC","cik":source.cik}
        self.conn.execute("INSERT INTO instruments(id,identity_key,ticker,resolution_status) VALUES('a','abc','ABC','provisional')")
        def poll(delta,ages):
            self.stamp = agent_tasks.shift(self.stamp,delta)
            items = [dict(title=f"Release {i}",text=f"Statement {i}",external_id=str(i),
                          published_at=agent_tasks.shift(self.stamp,-age)) for i,age in enumerate(ages)]
            monitor_stream.tick(self.conn,at=self.stamp,fetch=lambda *_:dict(status=200,raw=b"releases",items=items,received_at=self.stamp))
        with patch.object(monitor_stream,"_sources",return_value=({source.id:source},[listing])),patch("stockinsight.watch_sources.sources",return_value=[]):
            poll(0,[])
            poll(14400,[3600,1800,20])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM feed_gaps").fetchone()[0],1)
        self.tick(0)
        self.tick(91)
        feed = routing.inbox(self.conn)
        self.assertEqual(len(feed["items"]),1)
        self.assertEqual(routing.report(self.conn,feed["items"][0]["alert_id"])["evidence_status"],"source_only")
        self.tick(210)
        self.tick(601)
        self.tick(300)
        messages = [routing.report(self.conn,m["alert_id"]) for m in routing.inbox(self.conn)["items"]]
        self.assertEqual([m["kind"] for m in messages],["analysis","catch_up"])
        self.assertEqual(len(messages[-1]["items"]),2)
        self.assertEqual(len(workbench.feed(self.conn,"analysis",tier=2)["items"]),2)

    def test_real_adapter_page_cursor_and_checkpoint(self):
        source = market_feeds.ALPACA
        previous = agent_tasks.shift(self.stamp,-7200)
        self.conn.execute("INSERT INTO feed_state(source_id,next_due,last_success,watermark) VALUES(?,?,?,?)",
                          (source.id,previous,previous,previous))
        def page(i,token):
            return json.dumps(dict(news=[dict(id=i,headline="Trade policy",summary="The release",url=f"https://example.com/{i}",
                        symbols=["ABC"],created_at=previous,updated_at=previous)],next_page_token=token)).encode()
        calls = []
        def response(url,params,headers):
            calls.append(params.copy())
            if len(calls)==2:
                raise market_feeds.SourceError(429)
            return page(len(calls),"next" if len(calls)==1 else None)
        with (patch.object(market_feeds,"request",side_effect=response),
              patch.object(monitor_stream,"_sources",return_value=({source.id:source},[])),
              patch("stockinsight.watch_sources.sources",return_value=[])):
            for seconds in (0,2,62):
                monitor_stream.tick(self.conn,at=agent_tasks.shift(self.stamp,seconds))
                if seconds<62:
                    self.assertEqual(self.conn.execute("SELECT watermark FROM feed_state").fetchone()[0],previous)
        self.assertEqual(calls[1],calls[2])
        self.assertEqual(calls[0]["end"],calls[-1]["end"])
        row = self.conn.execute("SELECT watermark,cursor FROM feed_state").fetchone()
        self.assertEqual(tuple(row),(self.stamp,None))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM event_versions").fetchone()[0],2)

    def test_free_account_delay_company_history_and_iex_marks(self):
        with patch.dict(os.environ,APCA_API_KEY_ID="id",APCA_API_SECRET_KEY="secret",FINNHUB_API_KEY="key",
                        STOCKINSIGHT_NEWS_DELAY_SECONDS=""):
            with patch.object(market_feeds,"request",side_effect=[market_feeds.SourceError(403),b'{"news":[]}']) as read:
                page = market_feeds.news(market_feeds.ALPACA,{},self.stamp)
                self.assertEqual(page["provider_delay"],901)
                self.assertEqual(read.call_args.args[1]["end"],agent_tasks.shift(self.stamp,-901))
            story = dict(id=12,headline="Quarterly release",summary="Original passage",url="https://example.com/release",
                         datetime=1736770000,related="ABC")
            with patch.object(market_feeds,"request",return_value=json.dumps([story]).encode()) as read:
                page = market_feeds.company_news(market_feeds.company("ABC"),{"watermark":"2025-01-10T12:00:00Z"},self.stamp)
                self.assertEqual(read.call_args.args[1],{"symbol":"ABC","from":"2025-01-10","to":"2025-01-11"})
                self.assertEqual(page["items"][0]["symbols"],["ABC"])
                self.assertTrue(page["cursor"])
            listing = {"ticker":"ABC","currency":"USD","listing_exchange":"NASDAQ","resolution_status":"resolved"}
            trades = json.dumps({"trades":{"ABC":{"p":101.25,"t":self.stamp}}}).encode()
            with patch("stockinsight.universe.active_instruments",return_value=[listing]),patch.object(market_feeds,"request",return_value=trades) as read:
                market_feeds.save_trades(self.conn,market_feeds.latest_trades(self.conn))
                self.assertEqual(read.call_args.args[1],{"symbols":"ABC","feed":"iex"})
                self.assertEqual(self.conn.execute("SELECT price FROM latest_trades").fetchone()[0],101.25)

    def test_halt_history_uses_eastern_dates_and_advances_one_day(self):
        source = monitor_feeds.SOURCES["nasdaq_halts"]
        raw = b"<rss><channel><title>Historical halts</title></channel></rss>"
        with patch.object(market_feeds,"request",return_value=raw) as read:
            packet = market_feeds.halt_history(source,{"watermark":"2025-01-12T02:00:00Z"},self.stamp)
        self.assertEqual(read.call_args.args[1],{"haltdate":"01112025"})
        self.assertEqual(packet["watermark"],db.instant("2025-01-12T05:00:00Z"))

    def test_optional_executor_uses_same_cited_submission(self):
        self.articles(1)
        self.tick(300)
        def analyze(kind,context):
            self.assertEqual(kind,"triage")
            self.assertFalse(self.conn.in_transaction)
            return {"findings":[self.results(context["items"],"industry",1)]}
        self.assertTrue(agent_tasks.run_one(self.conn,"public",analyze,routing.apply))
        self.assertEqual(len(routing.inbox(self.conn)["items"]),1)

    def test_one_health_alert_per_failure_episode(self):
        with (patch.object(monitor_stream,"_sources",return_value=({self.wire.id:self.wire},[])),
              patch("stockinsight.watch_sources.sources",return_value=[])):
            for n in range(5):
                monitor_stream.tick(self.conn,at=agent_tasks.shift(self.stamp,n*3600),
                                    fetch=lambda *_: (_ for _ in ()).throw(TimeoutError()))
        self.assertEqual(len(routing.inbox(self.conn)["items"]),1)
        self.assertEqual(self.conn.execute("SELECT failures FROM feed_state").fetchone()[0],5)
        notice = routing.report(self.conn,routing.inbox(self.conn)["items"][0]["alert_id"])
        self.assertIn("连续 3 次失败 · TimeoutError · 本轮尚未成功采集",notice["detail"])
        self.assertIn(agent_tasks.shift(self.stamp,7200+240),notice["detail"])

    def test_general_admission_copy_backpressure_and_fast_reservation(self):
        general = monitor_feeds.SOURCES["bbc_world"]
        def add(source, ident, title, **extra):
            item = dict(external_id=ident,title=title,text=title,url="https://example.org/"+ident,**extra)
            monitor_stream.record(self.conn,source,item,title.encode(),self.stamp,[])
        with db.write(self.conn):
            add(general,"noise","Weekend sailing")  # 'ai' is only a substring.
            add(general,"lead","New semiconductor policy")
            add(general,"copy","New semiconductor policy")
        self.articles(60)
        for _ in range(6):
            self.tick(300)
        rows = self.conn.execute("SELECT external_id,lane,task_id FROM event_versions WHERE source_id=? ORDER BY rowid",(general.id,)).fetchall()
        self.assertEqual([(r[0],r[1],bool(r[2])) for r in rows],
                         [("noise","archive",False),("lead","batch",True),("copy","archive",False)])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM agent_tasks").fetchone()[0],4)
        with patch.dict(os.environ,STOCKINSIGHT_BATCH_CLAIMS_PER_HOUR="0"):
            with db.write(self.conn):
                add(monitor_feeds.SOURCES["fed_monetary"],"decision","Agency release",published_at=self.stamp)
            self.tick(0)
            job = self.rpc("claim_task")
            self.assertEqual(self.rpc("task_context",task_id=job["task_id"],lease=job["lease"])["items"][0]["source"],"fed_monetary")
            self.assertFalse(self.rpc("claim_task"))
            self.tick(91)
            msg = routing.inbox(self.conn)["items"][0]
            self.assertEqual(routing.report(self.conn,msg["alert_id"])["evidence_status"],"source_only")

    def test_daily_digest_follows_new_york_clock_across_weekends_and_dst(self):
        os.environ.pop("STOCKINSIGHT_DIGEST_TIMES")
        for start, expected in (
            ("2025-03-07T14:00:00Z", "2025-03-08T14:00:00Z"),
            ("2025-03-08T14:00:00Z", "2025-03-09T13:00:00Z"),
            ("2025-03-09T12:59:59Z", "2025-03-09T13:00:00Z"),
            ("2025-11-01T13:00:00Z", "2025-11-02T14:00:00Z"),
        ):
            self.assertEqual(routing.next_digest(start), db.instant(expected))
        os.environ["STOCKINSIGHT_DIGEST_TIMES"] = "08:30,16:15"
        self.assertEqual(routing.next_digest(self.stamp), db.instant("2025-01-13T21:15:00Z"))
        os.environ["STOCKINSIGHT_DIGEST_INTERVAL_MINUTES"] = "30"
        self.assertEqual(routing.next_digest(self.stamp), db.instant("2025-01-13T14:30:00Z"))
        self.assertEqual(routing.next_digest(self.stamp, 15), db.instant("2025-01-13T14:15:00Z"))

    def test_empty_morning_stays_silent_and_restart_delivers_every_due_page_once(self):
        os.environ.pop("STOCKINSIGHT_DIGEST_TIMES")
        self.tick(0)  # 09:00 EST
        self.assertFalse(routing.inbox(self.conn)["items"])
        with db.write(self.conn):
            ids = [routing._save(self.conn,dict(headline=f"Story {i}"),"analysis",2,self.stamp)["alert_id"]
                   for i in range(61)]
        self.tick(86400-1)
        self.assertFalse(routing.inbox(self.conn)["items"])
        self.tick(601)  # Scheduler resumes ten minutes late.
        self.tick(1)
        envelope, = routing.inbox(self.conn)["items"]
        self.assertEqual(envelope["member_count"],len(ids))
        seen, offset = [], "0"
        while offset is not None:
            page = routing.report(self.conn,envelope["alert_id"],offset)
            seen.extend(item["report_id"] for item in page["items"])
            offset = page["next_offset"]
        self.assertCountEqual(seen,ids)
        self.assertFalse(self.conn.execute("SELECT 1 FROM analysis_reports WHERE delivered IS NULL").fetchone())

    def test_daily_schedule_is_separate_from_the_two_hour_delivery_reference(self):
        os.environ.pop("STOCKINSIGHT_DIGEST_TIMES")
        self.stamp = db.instant("2025-01-13T18:00:00Z")
        with db.write(self.conn):
            for name in ("scheduled","urgent"):
                item = dict(external_id=name,title=name,text=name,published_at=self.stamp)
                monitor_stream.record(self.conn,self.wire,item,b"article",self.stamp,[])
        self.tick(300)
        job = self.rpc("claim_task")
        lease = {k:job[k] for k in ("task_id","lease")}
        ctx = self.rpc("task_context",**lease)
        due = db.instant("2025-01-14T14:00:00Z")
        self.assertEqual(ctx["next_digest_at"],due)
        rows = [self.results([item],"market",tier) for item,tier in zip(ctx["items"],(2,1),strict=True)]
        self.rpc("submit_task",**lease,result=dict(findings=rows))
        urgent, = routing.inbox(self.conn)["items"]
        self.assertEqual(urgent["tier"],1)
        preferences.update_profile(self.conn,dict(digest_interval_minutes=30))
        self.tick(7300)
        def pending(at):
            info = routing.latency(self.conn,at)
            self.assertEqual(info["target_seconds"]["T2"],7200)
            scheduled, = [g for g in info["groups"] if g["tier"]==2]
            self.assertEqual(scheduled["overdue_unconfirmed"],1)
            return scheduled["digest_not_due"],scheduled["digest_overdue"]
        self.assertEqual(pending(self.stamp),(1,0))
        self.assertEqual(pending(due),(0,1))
        routing.maintain(self.conn,due)
        self.assertEqual(pending(due),(0,0))
        digest, = routing.inbox(self.conn,urgent["cursor"])["items"]
        self.assertEqual((digest["kind"],digest["created_at"]),("digest",due))

    def test_three_stage_latency_uses_digest_receipt_and_counts_missing_times(self):
        with db.write(self.conn):
            for ident, published in (("a",agent_tasks.shift(self.stamp,-120)),("b",None)):
                item = dict(external_id=ident,title=ident,text=ident,published_at=published)
                monitor_stream.record(self.conn,self.wire,item,b"article",self.stamp,[])
        with patch.dict(os.environ,STOCKINSIGHT_DIGEST_INTERVAL_MINUTES="15"):
            self.tick(300)
            owner = self.rpc("claim_task")
            lease = {k:owner[k] for k in ("task_id","lease")}
            ctx = self.rpc("task_context",**lease)
            self.tick(30)
            self.rpc("submit_task",**lease,result={"findings":[self.results(ctx["items"],"market",2)]})
            self.tick(570)
        group, = routing.latency(self.conn,self.stamp)["groups"]
        self.assertEqual(group["awaiting_delivery"],2)
        self.assertEqual(group["stages"]["decision_to_delivery"]["samples"],0)
        digest = routing.inbox(self.conn)["items"][0]["alert_id"]
        self.conn.execute("INSERT INTO subscriptions VALUES('client','alert.qualified','ref','2100',?)",(self.stamp,))
        self.conn.execute("INSERT INTO deliveries VALUES(?,'client','accepted',1,?,?)",(digest,self.stamp,self.stamp))
        accepted, = routing.latency(self.conn,self.stamp)["groups"]
        self.assertEqual(accepted["stages"]["decision_to_callback"]["samples"],2)
        self.assertEqual((accepted["within_target"],accepted["awaiting_delivery"]),(0,2))
        with patch.object(assistant_mcp,"now",return_value=self.stamp):
            entry, = self.rpc("get_alert",role="main",alert_id=digest)["items"]
        self.assertEqual(entry["cutoff"],ctx["cutoff"])
        self.assertEqual(entry["sources"][0]["excerpts"][0]["text"],"a")
        summary, = routing.latency(self.conn,self.stamp)["groups"]
        self.assertEqual(summary["stages"]["decision_to_main_fetch"]["samples"],2)
        self.assertEqual(summary["awaiting_delivery"],2)
        self.tick(60)
        self.conn.execute("INSERT INTO delivery_receipts VALUES(?,?,?,?,?)",(digest,"main_dot","observed","seen",self.stamp))
        group, = routing.latency(self.conn,self.stamp)["groups"]
        stats = group["stages"]
        self.assertEqual((group["within_target"],group["awaiting_delivery"]),(1,0))
        for stage,n,seconds in (("publication_to_receipt",1,120),("receipt_to_first_claim",2,300),
                                ("receipt_to_decision",2,330),("decision_to_inbox",2,570),
                                ("decision_to_delivery",2,630),("publication_to_delivery",1,1080)):
            self.assertEqual((stats[stage]["samples"],stats[stage]["mean_seconds"]),(n,seconds))

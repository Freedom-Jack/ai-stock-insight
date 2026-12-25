import os
import unittest
from contextlib import closing
from unittest.mock import patch

from stockinsight import agent_tasks as tasks, assistant_mcp, continuity, db, monitor_feeds, monitor_stream, preferences, routing, workbench


class WorkerRecoveryTests(unittest.TestCase):
    start = db.instant("2026-11-09T12:00:00Z")

    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(":memory:")))
        self.enterContext(patch.dict(os.environ, STOCKINSIGHT_DIGEST_INTERVAL_MINUTES="15"))
        self.stamp = self.start
        self.enterContext(patch.object(tasks, "now", side_effect=lambda: self.stamp))

    def tick(self, seconds):
        self.stamp = tasks.shift(self.start, seconds)
        routing.maintain(self.conn, self.stamp)

    def release(self, name="notice", *, batch=False):
        source = (monitor_feeds.Source("wire","https://example.org","news",60) if batch
                  else monitor_feeds.SOURCES["fed_monetary"])
        item = dict(external_id=name,title=name,text="Revised facility terms",published_at=self.stamp)
        with db.write(self.conn):
            monitor_stream.record(self.conn,source,item,b"public release",self.stamp,[])
        routing.maintain(self.conn,self.stamp)

    def claim(self):
        job = tasks.claim(self.conn,"public")
        return job["task_id"],job["lease"]

    def submit(self, lease, tier=1):
        item, = tasks.context(self.conn,"public",*lease)["items"]
        finding = dict(members=[item["member"]],tier=tier,category="policy",
                       headline="Facility terms changed",why_it_matters="The next auction is imminent.",
                       transmission="Borrowing conditions could change.",affected=[],affected_groups=["Borrowers"],
                       bullish="Cheaper credit",bearish="Lower access",uncertainty="Utilization unknown",
                       next_check="Next auction",passage_ids=[item["passages"][0]["id"]])
        for _ in range(2):
            tasks.submit(self.conn,"public",*lease,{"findings":[finding]},routing.apply)

    def idle_worker(self):
        with patch.object(assistant_mcp,"now",return_value=self.stamp):
            return assistant_mcp._poll(self.conn,"claim_task",lambda c:tasks.claim(c,"public"),{})

    def test_returning_worker_checks_expired_news_once_without_rewriting_initial_deadline(self):
        self.release(batch=True)
        self.tick(300)
        self.tick(7501)
        original = self.conn.execute("SELECT id,deadline,expired_at FROM agent_tasks").fetchone()
        with patch.object(db,"now",return_value=self.stamp):
            daily = workbench.daily_brief(self.conn)
            self.assertEqual((daily["expired_24h"],daily["late_reviewed_24h"]),(1,0))
        with patch.dict(os.environ,STOCKINSIGHT_BATCH_CLAIMS_PER_HOUR="0"):
            self.assertEqual(self.idle_worker(),{})
        resumed = self.idle_worker()
        lease = (resumed["task_id"],resumed["lease"])
        self.assertTrue(tasks.context(self.conn,"public",*lease)["late_review"])
        self.tick(7640)
        self.assertFalse(routing.inbox(self.conn)["items"])
        self.submit(lease)
        self.tick(7641)
        with patch.object(db,"now",return_value=self.stamp):
            daily = workbench.daily_brief(self.conn)
            self.assertEqual((daily["expired_24h"],daily["late_reviewed_24h"]),(1,1))
        item, = routing.inbox(self.conn)["items"]
        packet = routing.report(self.conn,item["alert_id"])
        self.assertEqual(packet["kind"],"catch_up")
        self.assertEqual(packet["items"][0]["tier"],2)
        self.assertEqual(self.conn.execute("""SELECT task_id,deadline,expired_at FROM event_versions
            JOIN agent_tasks ON task_id=id""").fetchone()[:],original[:])
        self.assertEqual(self.idle_worker(),{})

    def notice(self,group=None):
        item = dict(external_id="a",title="notice",text="comment period",publication_date=self.stamp[:10])
        with db.write(self.conn):
            monitor_stream.record(self.conn,monitor_feeds.SOURCES["federal_register"],item,b"notice",self.stamp,[],
                                  recovery=group)
        self.tick(300)

    def test_ordinary_source_digest_gets_one_idle_reassessment_without_duplicate(self):
        self.notice()
        self.tick(7501)
        self.tick(8100)
        head, = routing.inbox(self.conn)["items"]
        self.conn.execute("INSERT INTO delivery_receipts VALUES(?,?,?,?,?)",
                          (head["alert_id"],"main_assistant","observed","seen",self.stamp))
        head["main_observed"] = True
        self.conn.execute("INSERT INTO subscriptions VALUES('worker','agent.requested','test',?,?)",
                          (tasks.shift(self.start,16000),self.start))
        self.tick(8101)
        wake, = self.conn.execute("SELECT event_id FROM deliveries WHERE state='pending'")
        self.assertTrue(wake[0].endswith("_late"))
        self.conn.execute("UPDATE deliveries SET state='accepted',accepted_at=?",(self.stamp,))
        self.tick(8410)
        self.assertFalse(self.conn.execute("SELECT 1 FROM deliveries WHERE state='pending'").fetchone())
        job = self.idle_worker()
        self.submit((job["task_id"],job["lease"]),tier=3)
        self.tick(8600)
        self.assertEqual(routing.inbox(self.conn)["items"],[head])
        latency, = routing.latency(self.conn,self.stamp)["groups"]
        self.assertEqual((latency["tier"],latency["source_only"],latency["stages"]["decision_to_delivery"]["samples"]),
                         (2,1,1))
        self.assertEqual(self.idle_worker(),{})
        self.assertEqual(self.conn.execute("SELECT count(*) FROM late_reviews").fetchone()[0],1)
        recovery,ordinary = continuity.worker_run(self.conn,self.start,self.stamp)
        self.assertEqual((recovery["category"],recovery["finished"],ordinary["expired"]),("recovery",1,1))
        continuity.assist(self.conn,job["task_id"])
        manual = continuity.worker_run(self.conn,self.start,self.stamp)[0]
        self.assertEqual((manual["finished"],manual["assisted"]),(0,1))

    def test_idle_review_replaces_pending_source_in_catchup_before_next_digest(self):
        self.notice()
        self.tick(7501)  # The source-only edition is scheduled for the next regular digest.
        original, = self.conn.execute("SELECT id FROM analysis_reports").fetchone()
        job = self.idle_worker()
        self.submit((job["task_id"],job["lease"]),tier=2)
        self.tick(7650)
        self.tick(8100)
        head, = routing.inbox(self.conn)["items"]
        self.assertEqual(head["kind"],"catch_up")
        member, = routing.report(self.conn,head["alert_id"])["items"]
        self.assertEqual(member["source_report_ids"],[original])
        self.assertEqual(self.conn.execute("SELECT delivery_event_id FROM analysis_reports WHERE id=?",
                                           (original,)).fetchone()[0],head["alert_id"])
        self.assertEqual(continuity._natural(self.conn,self.start,self.stamp)["reports"],0)

    def test_silent_review_cancels_an_unsent_source_inside_an_open_catchup(self):
        with db.write(self.conn):
            group = routing.recovery(self.conn,self.stamp)
        self.notice(group)
        with db.write(self.conn):
            routing.recovery(self.conn,tasks.shift(self.start,870))  # Replay remains active at expiry.
        self.tick(901)
        self.assertFalse(routing.inbox(self.conn)["items"])
        job = self.idle_worker()
        self.submit((job["task_id"],job["lease"]),tier=3)
        self.tick(1800)
        self.assertFalse(routing.inbox(self.conn)["items"])
        self.assertTrue(self.conn.execute("SELECT closed_at FROM recoveries WHERE id=?",(group,)).fetchone()[0])

    def test_backlog_is_bounded_and_a_second_timeout_cannot_duplicate_a_source_alert(self):
        self.release()
        self.tick(901)
        self.assertTrue(self.idle_worker())
        self.tick(2800)
        self.assertEqual(self.idle_worker(),{})
        self.assertEqual(self.conn.execute("SELECT count(*) FROM analysis_reports WHERE kind='analysis'").fetchone()[0],1)
        self.release("old",batch=True)
        self.tick(3200)
        self.tick(3 * 86400)
        self.assertFalse(self.idle_worker())

    def test_scheduled_pull_after_first_report_preserves_receipt_and_adds_one_digest(self):
        self.release()
        self.tick(89)
        self.assertFalse(routing.inbox(self.conn)["items"])
        self.tick(90)
        first = routing.inbox(self.conn)
        original = first["items"][0]["alert_id"]
        self.conn.execute("INSERT INTO delivery_receipts VALUES(?,?,?,?,?)",
                          (original,"main_assistant","observed","seen",tasks.shift(self.start,120)))
        self.tick(300)
        self.submit(self.claim())
        latest, = workbench.feed(self.conn,"analysis")["items"]
        self.assertEqual(latest["tier"],2)
        self.assertEqual(routing.report(self.conn,original)["evidence_status"],"source_only")
        self.tick(899)
        self.assertFalse(routing.inbox(self.conn,first["next_cursor"])["items"])
        self.tick(900)
        self.tick(1200)
        digest, = routing.inbox(self.conn,first["next_cursor"])["items"]
        followup, = routing.report(self.conn,digest["alert_id"])["items"]
        self.assertEqual(followup["report_id"],latest["report_id"])
        self.assertEqual(followup["source_report_ids"],[original])
        self.assertEqual(followup["evidence_status"],"assistant_analysis")
        latency, = routing.latency(self.conn,self.stamp)["groups"]
        self.assertEqual((latency["tier"],latency["source_only"],latency["within_target"]),(1,1,1))
        self.assertEqual(latency["stages"]["receipt_to_first_claim"]["mean_seconds"],300)

    def test_worker_before_digest_replaces_pending_source_or_silences_it(self):
        preferences.update_profile(self.conn,{"tier_overrides":{"macro":2}})
        self.release("supplement")
        self.tick(91)
        preferences.update_profile(self.conn,{"digest_interval_minutes":60})
        self.submit(self.claim())
        self.release("silent")
        self.tick(182)
        self.submit(self.claim(),tier=3)
        self.tick(900)
        self.assertEqual(len(routing.inbox(self.conn)["items"]),1)
        self.tick(3600)
        digest, = routing.inbox(self.conn)["items"]
        analysis, = routing.report(self.conn,digest["alert_id"])["items"]
        self.assertEqual(analysis["evidence_status"],"assistant_analysis")
        self.assertEqual(len(analysis["source_report_ids"]),1)
        visible, = workbench.feed(self.conn,"analysis")["items"]
        self.assertEqual(visible["report_id"],analysis["report_id"])

    def test_lease_crossing_first_deadline_can_still_silence_followup(self):
        self.release()
        self.tick(85)
        lease = self.claim()
        items = tasks.context(self.conn,"public",*lease)["items"]
        self.assertFalse(routing.source_reports(self.conn,items))
        self.tick(90)
        original, = routing.source_reports(self.conn,items)
        self.tick(120)
        self.submit(lease,tier=3)
        self.tick(900)
        visible, = workbench.feed(self.conn,"analysis")["items"]
        self.assertEqual(visible["report_id"],original)
        self.assertEqual(monitor_stream.get_alert(self.conn,original)["evidence_status"],"source_only")
        self.assertEqual(self.conn.execute("SELECT alert_id,tier FROM event_versions").fetchone()[:],(original,3))
        self.assertEqual(len(routing.inbox(self.conn)["items"]),1)

    def test_unassisted_trace_separates_source_batch_and_worker_times(self):
        self.release("ordinary",batch=True)
        self.tick(300)
        self.tick(319)
        lease = self.claim()
        self.tick(332)
        self.submit(lease,tier=3)
        trace = continuity.latest_triage(self.conn,self.start,self.stamp)
        self.assertEqual((trace["tier"],trace["publication"],trace["queue"],trace["claim"],trace["decision"]),
                         (3,"0 秒","5 分 0 秒","19 秒","13 秒"))
        stages = routing.latency(self.conn,self.stamp)["groups"][0]["stages"]
        self.assertEqual(stages["queue_to_decision"]["mean_seconds"],32)
        self.assertEqual(stages["receipt_to_decision"]["mean_seconds"],332)
        continuity.assist(self.conn,lease[0])
        self.assertIsNone(continuity.latest_triage(self.conn,self.start,self.stamp))

    def test_retry_lease_timeout_attempt_cap_and_no_duplicate_first_alert(self):
        self.conn.execute("INSERT INTO subscriptions VALUES('worker','agent.requested','test',?,?)",
                          (tasks.shift(self.start,3600),self.start))
        def active():
            return [r[0] for r in self.conn.execute("""SELECT event_id FROM deliveries
                JOIN outbox ON event_id=id WHERE active=1 AND state='pending'""")]
        self.release()
        initial, = active()
        self.conn.execute("UPDATE deliveries SET state='accepted',accepted_at=?",(self.start,))
        self.tick(1)
        tasks.fail(self.conn,"public",*self.claim())
        self.tick(15)
        self.assertFalse(active())
        self.tick(16)
        retry, = active()
        self.assertNotEqual(retry,initial)
        second = self.claim()
        self.tick(90)
        self.assertFalse(active())
        self.tick(196)
        next_retry, = active()
        self.assertNotEqual(next_retry,retry)
        third = self.claim()
        with self.assertRaises(ValueError):
            tasks.context(self.conn,"public",*second)
        tasks.fail(self.conn,"public",*third)
        self.tick(197)
        self.assertEqual(self.conn.execute("SELECT expired_at FROM agent_tasks").fetchone()[0],self.stamp)
        self.tick(1000)
        self.assertFalse(tasks.claim(self.conn,"public"))
        self.assertFalse(active())
        self.assertEqual(self.conn.execute("SELECT state,attempts FROM agent_tasks").fetchone()[:],("expired",3))
        self.assertEqual(len(routing.inbox(self.conn)["items"]),1)

    def test_deep_research_has_one_rescue_wake_and_retains_original_budget(self):
        self.conn.execute("INSERT INTO subscriptions VALUES('worker','agent.requested','test',?,?)",
                          (tasks.shift(self.start,4000),self.start))
        with db.write(self.conn):
            task = tasks.enqueue(self.conn,"research",{},scope="public",lane="research",stamp=self.start,ttl=3600)
        def accept(seconds):
            self.tick(seconds)
            return self.conn.execute("""UPDATE deliveries SET state='accepted',accepted_at=?
                                      WHERE state='pending'""",(self.stamp,)).rowcount
        self.assertEqual(accept(299),0)
        self.assertEqual(accept(300),1)
        self.assertEqual(accept(650),0)
        token = self.claim()
        self.assertEqual(token[0],task)
        self.assertEqual(accept(660),0)
        tasks.fail(self.conn,"public",*token)
        self.assertEqual(accept(674),0)
        self.assertEqual(accept(675),1)
        self.assertEqual(self.claim()[0],task)
        self.assertEqual(accept(1574),0)
        self.assertEqual(accept(1575),1)
        self.assertEqual(self.conn.execute("SELECT attempts,deadline FROM agent_tasks").fetchone()[:],
                         (2,tasks.shift(self.start,3600)))
        self.assertEqual(len(routing.inbox(self.conn)["items"]),0)

    def test_accepted_wake_without_claim_gets_one_bounded_reminder(self):
        self.conn.execute("INSERT INTO subscriptions VALUES('worker','agent.requested','test',?,?)",
                          (tasks.shift(self.start,600),self.start))
        def accept(seconds):
            self.tick(seconds)
            return self.conn.execute("""UPDATE deliveries SET state='accepted',accepted_at=?
                                      WHERE state='pending'""",(self.stamp,)).rowcount
        self.release()
        self.release("ordinary",batch=True)
        self.assertEqual(accept(2),1)
        self.assertEqual(accept(61),0)
        self.assertEqual(accept(62),1)
        self.assertEqual(accept(200),0)
        self.assertEqual(accept(300),1)
        self.assertEqual(accept(599),0)
        self.assertEqual(accept(600),0)  # subscription expired
        self.conn.execute("UPDATE subscriptions SET expires=?",(tasks.shift(self.start,8000),))
        self.assertEqual(accept(601),1)
        self.assertEqual(accept(901),0)
        self.assertFalse(self.conn.execute("SELECT 1 FROM agent_claims").fetchone())
        self.assertEqual(self.conn.execute("SELECT state,attempts FROM agent_tasks WHERE lane='fast'").fetchone()[:],
                         ("expired",0))
        self.assertEqual(len(routing.inbox(self.conn)["items"]),1)

    def test_budget_restoration_rearms_a_waiting_batch_without_a_new_event(self):
        with patch.dict(os.environ,STOCKINSIGHT_BATCH_CLAIMS_PER_HOUR="1"):
            self.release(batch=True)
            self.tick(300)
            tasks.fail(self.conn,"public",*self.claim())
            self.tick(3899)
            self.assertFalse(tasks.claim(self.conn,"public"))
            self.assertFalse(self.conn.execute("SELECT id FROM outbox WHERE active=1").fetchall())
            self.tick(3900)
            self.assertEqual(len(self.conn.execute("SELECT id FROM outbox WHERE active=1").fetchall()),1)
            self.assertTrue(tasks.claim(self.conn,"public"))

    def test_inflight_callback_covers_arrivals_across_a_slot_boundary(self):
        self.conn.execute("INSERT INTO subscriptions VALUES('worker','agent.requested','mock',?,?)",
                          (tasks.shift(self.start,3600),self.start))
        self.release()
        self.tick(58)
        self.release("second")
        self.conn.execute("UPDATE deliveries SET state='sending'")
        self.tick(60)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM deliveries").fetchone()[0],1)
        self.conn.execute("UPDATE deliveries SET state='accepted',accepted_at=?",(tasks.shift(self.start,61),))
        self.tick(120)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM deliveries").fetchone()[0],1)
        self.tick(121)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM deliveries").fetchone()[0],2)
        self.conn.execute("UPDATE deliveries SET attempts=5,next_at=? WHERE state='pending'",
                          (tasks.shift(self.start,1051),))
        self.tick(571)
        self.release("fresh")
        self.assertEqual([tuple(r) for r in self.conn.execute("SELECT state,attempts FROM deliveries ORDER BY rowid")],
                         [("accepted",0),("retired",5),("pending",0)])

    def test_same_slot_followup_wake_and_fresh_event_priority(self):
        self.release()
        self.tick(10)
        self.release("new")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM outbox").fetchone()[0],1)
        self.tick(60)
        self.assertEqual(self.conn.execute("SELECT count(*),sum(active) FROM outbox").fetchone()[:],(2,1))
        self.tick(91)
        item, = tasks.context(self.conn,"public",*self.claim())["items"]
        self.assertEqual(item["headline"],"new")

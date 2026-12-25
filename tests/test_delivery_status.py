import base64
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import agent_tasks, assistant_events as events, assistant_mcp, db, routing


class DeliveryStatusTests(unittest.TestCase):
    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(":memory:")))

    def report(self, ident, tier=1, kind="analysis"):
        with db.write(self.conn):
            routing._save(self.conn, {"alert_id": ident, "headline": "Headline " + ident}, kind, tier, db.now())

    def test_pull_only_receipt_boundaries_and_privacy(self):
        self.report("alert")
        self.report("muted", 3)
        self.report("waiting", 2)
        with db.write(self.conn):
            events.enqueue(self.conn, "agent.requested", "wake", {"lane": "fast"})
        view = events.status(self.conn)
        self.assertEqual(view["deliveries"], [])
        self.assertEqual(set(view["subscription_states"].values()), {"absent"})
        self.assertEqual(view["main_inbox"]["total"], 1)
        row, = view["main_inbox"]["items"]
        self.assertEqual(row["event_id"], routing.inbox(self.conn)["items"][0]["alert_id"])
        self.assertEqual((row["push_state"], row["main"], row["phone"]), ("pull_only", "unknown", "unknown"))
        self.assertIsNone(row["first_fetched_at"])
        with self.assertRaises(ValueError):
            events.record_receipt(self.conn, "wake", "main_dot", "wrong event")
        events.record_receipt(self.conn, "alert", "scheduled_run", "private note")
        events.record_receipt(self.conn, "alert", "phone_lock_screen", "phone")
        events.record_receipt(self.conn, "alert", "main_dot", "missed", "not_received")
        response = assistant_mcp.rpc(self.conn, "tools/call",
                                     {"name": "get_alert", "arguments": {"alert_id": "alert"}}, role="main")
        self.assertFalse(response["isError"])
        health = events.summary(self.conn)
        self.assertEqual(health["main_inbox"], dict(total=1, unconfirmed=1, unconfirmed_t1=1, unconfirmed_t1_health=0, unfetched=0,
                                                   oldest_unconfirmed_at=row["created_at"]))
        row, = events.status(self.conn, health=health, pending_only=True)["main_inbox"]["items"]
        self.assertEqual((row["main"], row["phone"], row["scheduled"]), ("not_received", "observed", "observed"))
        self.assertIsNotNone(row["first_fetched_at"])
        public = assistant_mcp.rpc(self.conn, "tools/call", {"name": "monitor_health"}, role="worker")
        self.assertFalse(public["isError"])
        data = public["content"][0]["text"]
        self.assertEqual(json.loads(data)["main_inbox"], health["main_inbox"])
        for private in ("private note", "Headline"):
            self.assertNotIn(private, data)
        events.record_receipt(self.conn, "alert", "main_assistant", "confirmed")
        events.record_receipt(self.conn, "alert", "main_assistant", "late negative", "not_received")
        self.assertEqual(events.status(self.conn)["main_inbox"]["items"][0]["main"], "observed")
        self.assertEqual(events.status(self.conn, pending_only=True)["main_inbox"]["items"], [])

    def test_out_of_order_digest_reads_only_complete_after_every_member(self):
        members = [f"brief_{n}" for n in range(71)]
        for ident in members:
            self.report(ident,2)
        with db.write(self.conn):
            rows = self.conn.execute("SELECT * FROM analysis_reports ORDER BY rowid").fetchall()
            routing._summary(self.conn,rows,"digest",db.now())
        key = routing.inbox(self.conn)["items"][0]["alert_id"]
        def read(offset=None):
            name,args = ("get_alert",{"alert_id":key}) if offset is None else (
                "read_report_page",{"ident":key,"offset":str(offset)})
            result = assistant_mcp.rpc(self.conn,"tools/call",dict(name=name,arguments=args),role="main")
            self.assertFalse(result["isError"])
            return json.loads(result["content"][0]["text"])
        self.assertEqual(read()["next_offset"],"25")
        read(55)
        read(55)
        read(25)
        # Positions 50..54 were never requested, despite fetching the last page.
        info = events.recent_delivery(self.conn,db.now())["market"]
        self.assertEqual((info["fetched"],info["complete"],info["main"]),(1,0,0))
        self.assertIsNone(events.status(self.conn)["main_inbox"]["items"][0]["fully_fetched_at"])
        self.assertEqual(routing.inbox(self.conn)["items"][0]["resume_offset"],"50")
        read(50)
        first = events.status(self.conn)["main_inbox"]["items"][0]
        self.assertNotIn("resume_offset",routing.inbox(self.conn)["items"][0])
        self.assertIsNotNone(first["fully_fetched_at"])
        read(0)
        self.assertEqual(events.status(self.conn)["main_inbox"]["items"][0],first)
        result = events.recent_delivery(self.conn,db.now())["market"]
        self.assertEqual((result["reports"],result["fetched"],result["complete"],result["phone"]),(1,1,1,0))

    def test_large_digest_preserves_whole_multibyte_items_and_variable_offsets(self):
        with db.write(self.conn):
            members = [f"heavy_{n}" for n in range(21)]
            for member in members:
                routing._save(self.conn,dict(alert_id=member,headline="变化"*220,impact="中"*1500,
                              next_check="查原始披露"),"analysis",2,db.now())
            rows = self.conn.execute("SELECT * FROM analysis_reports ORDER BY rowid").fetchall()
            routing._summary(self.conn,rows,"digest",db.now())
        ident = routing.inbox(self.conn)["items"][0]["alert_id"]
        seen = []
        offset = "0"
        while offset is not None:
            self.assertEqual(int(offset),len(seen))
            result = routing.report(self.conn,ident,offset)
            self.assertTrue(result["items"])
            self.assertLessEqual(len(json.dumps(result,ensure_ascii=False).encode()),routing._PAGE_BYTES)
            self.assertEqual(result["items"][0]["next_check"],"查原始披露")
            seen.extend(i["report_id"] for i in result["items"])
            offset = result["next_offset"]
        self.assertEqual(seen,members)

    def test_unconfirmed_filter_paginates_envelopes_without_losing_older_reports(self):
        for i in range(28):
            self.report(str(i))
        self.report("digest", 2, "digest")
        self.conn.execute("UPDATE outbox SET active=0 WHERE id='27'")
        events.record_receipt(self.conn, "3", "main_dot", "seen")
        first = events.status(self.conn, pending_only=True)["main_inbox"]
        self.assertEqual((first["total"], first["unconfirmed"], first["unconfirmed_t1"], first["unfetched"]),
                         (28, 27, 26, 27))
        self.assertEqual(first["items"][0]["kind"], "digest")
        self.assertEqual(len(first["items"]), 25)
        self.report("new")
        second = events.status(self.conn, before=first["next_before"], pending_only=True)["main_inbox"]
        self.assertIsNone(second["next_before"])
        self.assertEqual([r["event_id"] for r in second["items"]], ["1", "0"])
        for cursor in ("0", -1, "x", 2**63):
            with self.assertRaises(ValueError):
                events.status(self.conn, before=cursor)

    def test_main_can_resume_partway_through_a_page_and_skip_push_confirmations(self):
        for n in range(53):
            self.report(str(n))
        events.record_receipt(self.conn,"49","main_dot","seen in chat")
        first = routing.inbox(self.conn)
        self.assertTrue(first["has_more"])
        self.assertEqual(len(first["items"]),50)
        retry = routing.inbox(self.conn,first["items"][46]["cursor"])
        self.assertEqual([m["alert_id"] for m in retry["items"] if not m["main_observed"]],
                         ["47","48","50","51","52"])
        self.assertFalse(retry["has_more"])
        self.assertFalse(routing.inbox(self.conn,retry["next_cursor"])["items"])

    def test_multiple_callbacks_do_not_duplicate_or_confirm_a_report(self):
        self.report("one")
        for name, expires, dest in (("a", "2000", "expired"), ("b", "2100", ""), ("c", "2100", "sensitive")):
            self.conn.execute("INSERT INTO subscriptions VALUES(?,?,?,?,?)",
                              (name, "alert.qualified", dest, expires, db.now()))
        self.conn.execute("INSERT INTO deliveries VALUES('one','a','pending',1,'2000',NULL)")
        self.assertEqual(events.status(self.conn)["main_inbox"]["items"][0]["push_state"], "expired")
        self.conn.execute("INSERT INTO deliveries VALUES('one','c','sending',1,'2000',NULL)")
        self.assertEqual(events.status(self.conn)["main_inbox"]["items"][0]["push_state"], "sending")
        self.conn.execute("UPDATE deliveries SET state='accepted',accepted_at=? WHERE subscription_id='c'", (db.now(),))
        status = events.status(self.conn)
        self.assertEqual(status["subscriptions"], 1)
        self.assertEqual(status["subscription_counts"]["alert.qualified"], 1)
        self.assertEqual(status["subscription_states"]["alert.qualified"], "active")
        self.assertEqual({d["subscription_id"]: d["active"] for d in status["deliveries"]}, {"a": 0, "c": 1})
        self.assertNotIn("sensitive", json.dumps(status))
        row, = status["main_inbox"]["items"]
        self.assertEqual((row["push_state"], row["main"]), ("accepted", "unknown"))
        self.assertIsNotNone(row["accepted_at"])
        self.assertEqual(status["main_inbox"]["unconfirmed"], 1)
        events.record_receipt(self.conn, "one", "main_dot", "confirmed")
        confirmed = events.status(self.conn)["main_inbox"]["items"][0]
        self.assertEqual((confirmed["main"], confirmed["accepted_at"]), ("observed", row["accepted_at"]))


class CallbackRecoveryTests(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "v1.sqlite3"
        self.conn = self.enterContext(closing(db.connect(path)))
        self.route = {"name": "alert.qualified", "arguments": {}, "delivery": {
            "mode": "webhook", "url": "https://chatgpt.com/mock", "secret": "whsec_" + base64.b64encode(bytes(32)).decode()}}
        self.post = self.enterContext(patch.object(events, "_post"))
        self.post.side_effect = lambda *args: json.dumps({"challenge": args[-1].get("challenge")}).encode()

    def test_live_push_only_stops_for_observed_chat_including_abandoned_sends(self):
        events.subscription(self.conn,self.route)
        with db.write(self.conn):
            for ident in ("seen","abandoned","phone","schedule","missing"):
                events.enqueue(self.conn,"alert.qualified",ident,{"alert_id":ident})
        self.conn.execute("UPDATE deliveries SET state='sending',attempts=1,next_at='2100' WHERE event_id='abandoned'")
        events.record_receipt(self.conn,"seen","main_dot","seen via pull")
        events.record_receipt(self.conn,"abandoned","main_assistant","seen via pull")
        events.record_receipt(self.conn,"phone","phone_lock_screen","phone only")
        events.record_receipt(self.conn,"schedule","scheduled_run","worker ran")
        events.record_receipt(self.conn,"missing","main_dot","missed","not_received")
        self.conn.execute("UPDATE deliveries SET next_at='2000' WHERE event_id='abandoned'")
        self.assertEqual([events.tick(self.conn) for _ in range(4)],["phone","schedule","missing",None])
        states = {d["event_id"]:(d["state"],d["attempts"]) for d in events.status(self.conn)["deliveries"]}
        self.assertEqual(states["seen"],("retired",0))
        self.assertEqual(states["abandoned"],("retired",1))

    def test_receipt_during_push_preserves_success_without_retrying_a_timeout(self):
        events.subscription(self.conn,self.route)
        with db.write(self.conn):
            for ident in ("success","timeout"):
                events.enqueue(self.conn,"alert.qualified",ident,{"alert_id":ident})
        def in_flight(_,row):
            events.record_receipt(self.conn,row["event_id"],"main_dot","read during send")
            if row["event_id"]=="timeout":
                raise TimeoutError()
        with patch.object(events,"_send",side_effect=in_flight):
            self.assertEqual(events.tick(self.conn),"success")
            self.assertEqual(events.tick(self.conn),"timeout")
        rows = {d["event_id"]:d for d in events.status(self.conn)["deliveries"]}
        self.assertEqual(rows["success"]["state"],"accepted")
        self.assertIsNotNone(rows["success"]["accepted_at"])
        self.assertEqual(rows["timeout"]["state"],"retired")

    def test_subscribe_skips_pull_confirmation_and_reconnects_without_replaying_accepted(self):
        with db.write(self.conn):
            for ident in ("seen", "unseen"):
                events.enqueue(self.conn, "alert.qualified", ident, {"alert_id": ident})
        events.record_receipt(self.conn, "seen", "main_dot", "displayed via pull")
        events.record_receipt(self.conn, "unseen", "phone_lock_screen", "phone only")
        events.subscription(self.conn, self.route)
        with db.write(self.conn):
            events.enqueue(self.conn, "alert.qualified", "seen", {"alert_id": "seen"})
        with patch.object(events, "_send", side_effect=events.CallbackRejected(410)):
            self.assertEqual(events.tick(self.conn), "unseen")
        self.assertEqual(events.status(self.conn)["subscriptions"], 0)
        self.assertEqual(events.summary(self.conn)["subscription_states"]["alert.qualified"], "expired")
        self.assertIsNone(events.tick(self.conn))
        events.subscription(self.conn, self.route)
        self.assertEqual(events.tick(self.conn), "unseen")
        events.subscription(self.conn, self.route, remove=True)
        self.assertEqual(events.summary(self.conn)["subscription_states"]["alert.qualified"], "cancelled")
        events.subscription(self.conn, self.route)
        self.assertIsNone(events.tick(self.conn))
        delivery, = events.status(self.conn)["deliveries"]
        self.assertEqual((delivery["state"], delivery["event_id"]), ("accepted", "unseen"))

    def test_expired_retry_reconciles_a_pull_receipt_and_retains_failure_limits(self):
        events.subscription(self.conn, self.route)
        with db.write(self.conn):
            for ident in ("seen", "pending", "failed"):
                events.enqueue(self.conn, "alert.qualified", ident, {"alert_id": ident})
        with patch.object(events, "_send", side_effect=[events.CallbackRejected(503),
                                                      events.CallbackRejected(503), events.CallbackRejected(413)]):
            for ident in ("seen", "pending", "failed"):
                self.assertEqual(events.tick(self.conn), ident)
        self.conn.execute("UPDATE subscriptions SET expires='2000'")
        self.conn.execute("UPDATE deliveries SET next_at='2000'")
        events.record_receipt(self.conn, "seen", "main_assistant", "displayed during gap")
        events.subscription(self.conn, self.route)
        self.assertEqual(events.tick(self.conn), "pending")
        events.subscription(self.conn, self.route)
        self.assertIsNone(events.tick(self.conn))
        states = {d["event_id"]: (d["state"], d["attempts"]) for d in events.status(self.conn)["deliveries"]}
        self.assertEqual(states, {"seen": ("retired", 1), "pending": ("accepted", 2), "failed": ("failed", 1)})

    def test_reconnect_only_renews_active_worker_wakes(self):
        route = {**self.route, "name": "agent.requested"}
        events.subscription(self.conn, route)
        with db.write(self.conn):
            agent_tasks.enqueue(self.conn,"triage",{},scope="public",lane="fast",stamp=db.now(),ttl=900)
            for ident in ("old", "current"):
                events.enqueue(self.conn, "agent.requested", ident, {"lane": "fast"})
        self.conn.execute("UPDATE outbox SET active=0 WHERE id='old'")
        with patch.object(events, "_send", side_effect=events.CallbackRejected(410)):
            self.assertEqual(events.tick(self.conn), "current")
        events.subscription(self.conn, route)
        self.assertEqual(events.tick(self.conn), "current")
        self.assertIsNone(events.tick(self.conn))
        self.assertEqual({d["event_id"]: d["active"] for d in events.status(self.conn)["deliveries"]},
                         {"current": 1, "old": 0})

    def test_replacement_worker_wakes_only_for_a_still_claimable_lane(self):
        def subscribe(path):
            route = {**self.route,"name":"agent.requested","delivery":{
                **self.route["delivery"],"url":"https://chatgpt.com/"+path}}
            return events.subscription(self.conn,route)["id"]
        old = subscribe("old")
        with db.write(self.conn):
            agent_tasks.enqueue(self.conn,"triage",{},scope="public",lane="fast",stamp=db.now(),ttl=900)
            events.enqueue(self.conn,"agent.requested","wake",{"lane":"fast"})
            events.enqueue(self.conn,"agent.requested","empty",{"lane":"batch"})
        self.assertEqual(events.tick(self.conn),"wake")
        subscribe("parallel")
        self.assertIsNone(events.tick(self.conn))
        self.conn.execute("UPDATE subscriptions SET expires='2000' WHERE id=?",(old,))
        subscribe("new")
        self.assertEqual(events.tick(self.conn),"wake")
        self.assertIsNone(events.tick(self.conn))
        self.conn.execute("UPDATE subscriptions SET expires='2000'")
        subscribe("last")
        self.assertTrue(agent_tasks.claim(self.conn,"public"))
        self.assertIsNone(events.tick(self.conn))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM deliveries WHERE state='accepted'").fetchone()[0],2)

import json
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from stockinsight import assistant, assistant_events, db, delivery, evidence, goals, issuer_news, monitor, proactive, providers, replay, sources_calendar
from tests.test_insight_delivery import CONFIG
from tests.test_insight_evidence import sec_packet, workspace
from tests.test_insight_sources_calendar import NOW, fed


PACK = Path(__file__).resolve().parents[1] / "docs" / "stock-insight-guided-research-2026-11-26"
CASES = {c["id"]: c for c in map(json.loads, next(PACK.rglob("eval_cases.jsonl")).read_text("utf-8").splitlines())}


class OperationsContracts(unittest.TestCase):
    def test_headline_first_detailed_earnings_and_later_editorial_revision(self):
        conn, listings = workspace(fixture=True)
        self.addCleanup(conn.close)
        listing = listings["NVDA"]
        stamp = db.instant("2024-08-29T12:00:00Z")
        title = "NVIDIA Announces Financial Results for Second Quarter Fiscal 2025"
        link = "https://" + issuer_news.HOST + "/news/" + title.lower().replace(" ", "-")

        def publish(headline, article=link):
            raw = (f"<rss><channel><title>Press Release - NVIDIA Newsroom</title>"
                   f"<item><title>{headline}</title><link>{article}</link>"
                   f"<pubDate>Wed, 28 Aug 2024 16:20:00 -0400</pubDate></item></channel></rss>").encode()
            with db.write(conn) as seq:
                doc = evidence._save(conn, seq, listing["id"], "issuer_news", "fixture:issuer-feed", "feed",
                                     evidence._stage(conn, "projection", raw), issuer_news.rows(raw, stamp),
                                     stamp, published=None, precision="publisher timestamps", retention="projection", fixture=True)
            monitor._observe(conn, listing, "issuer_news", doc)

        def job():
            return conn.execute("SELECT * FROM assistant_jobs WHERE state='pending' ORDER BY rowid DESC LIMIT 1").fetchone()

        goals.save(conn, {"objective": "Monitor earnings", "key": "match-final", "cadence": "sunday", "clock": "23:50"}, at=stamp)
        assistant.configure(conn)
        publish(title)
        proactive.tick(conn, at=stamp)
        teaser = job()
        self.assertIsNotNone(teaser)
        replay.ingest(conn, listing, "earnings", stamp)
        proactive.tick(conn, at=stamp)
        detail = job()
        self.assertNotEqual(detail["id"], teaser["id"])
        self.assertEqual(detail["case_id"], teaser["case_id"])
        self.assertEqual(conn.execute("SELECT state FROM assistant_jobs WHERE id=?", (teaser["id"],)).fetchone()[0], "superseded")
        self.assertEqual(conn.execute("SELECT count(*) FROM source_comparisons WHERE judgment='same_account'").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 0)
        # Same date, but a separately published preview is meaningful distinct work.
        publish("NVIDIA Sets Conference Call for Third Quarter Financial Results", link + "-preview")
        proactive.tick(conn, at=stamp)
        self.assertNotEqual(job()["case_id"], detail["case_id"])
        self.assertEqual(conn.execute("SELECT count(*) FROM source_comparisons").fetchone()[0], 1)
        # A source correction to an already linked announcement needs review even
        # once its date and replacement wording fall outside the normal screen.
        publish("Publisher correction to the attached statement")
        changed = proactive._shift(stamp, days=12)
        for _ in range(4):
            proactive.tick(conn, at=changed)
        self.assertTrue(conn.execute("""SELECT 1 FROM goal_relevance r JOIN event_versions e ON e.id=r.event_version_id
            JOIN evidence_passages p ON p.id=e.source_ref WHERE p.text=? AND r.decision='investigate'""",
            ("Publisher correction to the attached statement",)).fetchone())

    def test_already_selected_earnings_revision_survives_age_cutoff(self):
        ctx = CASES["ALERT08"]["context"]
        conn, instruments = workspace()
        self.addCleanup(conn.close)
        listing = instruments["NVDA"]
        original = sec_packet()
        original["units"]["USD"][0]["val"] = ctx["prior_revenue"]
        original["units"]["USD"][1]["val"] = ctx["old_current_revenue"]
        correction = json.loads(json.dumps(original))
        correction["units"]["USD"][1]["val"] = ctx["corrected_current_revenue"]
        reordered = json.loads(json.dumps(correction))
        reordered["units"]["USD"].reverse()
        dates = ["2024-08-28T21:00:00Z", "2024-09-12T21:00:00Z", "2024-09-13T21:00:00Z"]
        for day, packet in zip(dates, (original, correction, reordered)):
            with patch.dict(os.environ, STOCKINSIGHT_SEC_CONTACT="contract@example.org"), patch.object(
                providers, "_fetch", return_value=json.dumps(packet).encode()
            ), patch.object(evidence, "now", return_value=day):
                captured = evidence.capture_public(conn, listing, "sec")
            self.assertEqual(captured["status"], "ok")
            monitor._observe(conn, listing, "sec", captured["document_id"])
            if day == dates[0]:
                first_doc = captured["document_id"]
                goals.save(conn, {"objective": "Watch earnings releases", "key": "earnings"}, at=day)
            with patch("stockinsight.local_model.available", return_value=False):
                proactive.tick(conn, at=day)
        # Redelivery of a formerly current cached snapshot cannot roll the correction back.
        monitor._observe(conn, listing, "sec", first_doc)
        events = list(conn.execute("""SELECT e.id,e.event_id,e.supersedes,p.text,p.document_id,g.decision
                        FROM event_versions e JOIN evidence_passages p ON p.id=e.source_ref
                        JOIN goal_relevance g ON g.event_version_id=e.id ORDER BY e.commit_seq"""))
        self.assertEqual(len(events), 2)
        self.assertEqual([r["text"] for r in events], ["150", "145"])
        self.assertEqual(events[0]["id"], events[1]["supersedes"])
        self.assertEqual(events[0]["event_id"], events[1]["event_id"])
        self.assertEqual([r["decision"] for r in events], ["investigate"] * 2)
        corrected = events[1]
        periods = [evidence.get(conn, listing["id"], p[0]) for p in conn.execute(
            "SELECT id FROM evidence_passages WHERE document_id=? ORDER BY json_extract(financial,'$.period_end') DESC",
            (corrected["document_id"],),
        )]
        calc = evidence.compare_current(*periods, "period_trend")
        self.assertAlmostEqual(float(calc["percent_change"]), (145 / 120 - 1) * 100, places=4)
        # Catch-up after downtime can precede due event work.
        with patch("stockinsight.local_model.available", return_value=False):
            for _ in range(3):
                proactive.tick(conn, at=dates[-1])
        notices = conn.execute("""SELECT r.event_version_id,n.report_path FROM goal_relevance r
            JOIN goal_dispatch d ON d.decision_id=r.id AND d.kind='event'
            JOIN goal_report_delivery g ON g.report_id=d.id JOIN delivery_notices n ON n.id=g.notice_id""")
        self.assertCountEqual([r[0] for r in notices], [r["id"] for r in events])

    def test_selected_revision_losing_topic_and_irrelevant_old_control(self):
        event = {"kind": "issuer_announcement", "text": "Corrected table.", "state": "occurred",
                 "occurred_at": "2026-01-03", "scheduled_start": None, "supersedes": "old"}
        plan = {"objective": "Monitor earnings"}
        self.assertEqual(proactive._decision(plan, event, NOW, previously_relevant=True)[0], "investigate")
        self.assertEqual(proactive._decision(plan, event, NOW)[0], "suppress")
        self.assertEqual(proactive._decision(plan, {**event, "supersedes": None}, NOW)[0], "suppress")

    def test_scheduled_quiet_and_failed_coverage_control(self):
        for case in ("ALERT03", "ALERT04"):
            ctx = CASES[case]["context"]
            sources = ctx.get("sources") or [ctx["source"]]
            conn, instruments = workspace(fixture=True)
            self.addCleanup(conn.close)
            ids = list(instruments.values())[:len(sources)]
            start = db.instant("2026-11-20T12:00:00Z")
            observed = db.instant("2026-11-20T13:10:00Z")
            scope = "watchlist" if len(sources) > 1 else "listing:" + ids[0]["id"]
            goals.save(conn, {"scope": scope, "objective": "Start research at 08:30 every day", "key": case}, at=start)
            with db.write(conn) as seq:
                for item, source in zip(ids, sources):
                    conn.execute("INSERT INTO source_checks VALUES(?,?,?,?,?,?,?,NULL,NULL,?)",
                                 (source["id"], item["id"], "issuer", observed, observed, source["status"], "", seq))
            job = proactive.tick(conn, at="2026-11-20T13:30:01Z")
            body = goals.report(conn, job)["body"]
            self.assertEqual(body["guidance"]["method_version"], "scheduled_coverage.v1")
            self.assertEqual(body["status"], "complete" if case == "ALERT03" else "partial")
            self.assertEqual(len(body["coverage"]), len(sources))
            self.assertEqual({r["receipt"]["id"] for r in body["coverage"]}, {s["id"] for s in sources})
            self.assertEqual(body["reports"], [])
            self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], int(case == "ALERT04"))

    def test_shared_connected_calendar_report_and_uncertain_notice(self):
        conn, instruments = workspace()
        self.addCleanup(conn.close)
        route = "fed_calendar"
        host, path, title = sources_calendar.ROUTES[route]
        for listing in instruments.values():
            rows = sources_calendar.rows(route, fed(), NOW, cik=listing["cik"])
            with db.write(conn) as seq:
                saved = evidence._save(conn, seq, listing["id"], route, "https://" + host + path, title,
                                       evidence._stage(conn, "metadata", fed()), rows, NOW,
                                       published=None, precision="source precision", retention="metadata")
            monitor._observe(conn, listing, route, saved)
        assistant.configure(conn)
        goals.save(conn, {"key": "shared", "objective": "Prepare for monetary policy events"}, at=NOW)
        key = "test-connected-calendar-owner"
        reports = []
        for index in range(2):
            job = proactive.tick(conn, at=NOW)
            reports.append(job)
            ref = assistant.claim(conn, job, key)["event_passage"]
            assistant.read(conn, job, key, ref)
            assistant.accept(conn, job, key, [ref], [], "The calendar establishes a review window.",
                             "Expected policy may already be reflected in prices.", "Compare the statement after publication.")
            if index == 0:
                # Existing installations saved the first connected report's dispatch as its group.
                conn.execute("UPDATE goal_report_delivery SET group_key=report_id WHERE report_id=?", (job,))
        self.assertEqual(goals.report(conn, reports[1])["related_reports"][0]["id"], reports[0])
        notices = conn.execute("SELECT id,created_at FROM delivery_notices").fetchall()
        self.assertEqual(len(notices), 1)
        notice_id, created = notices[0]
        with patch.dict(os.environ, CONFIG), patch.object(delivery.http.client, "HTTPSConnection") as wire:
            wire.return_value.getresponse.side_effect = TimeoutError
            self.assertEqual(delivery.tick(conn, at=created), "uncertain")
            self.assertIsNone(delivery.tick(conn, at=monitor._stamp(created, timedelta(minutes=10))))
            self.assertEqual(wire.return_value.request.call_count, 1)
        self.assertEqual(conn.execute("SELECT id,state,accepted_at,shown_at FROM delivery_notices").fetchone()[:],
                         (notice_id, "uncertain", None, None))
        self.assertEqual(conn.execute("SELECT count(*) FROM assistant_jobs WHERE state='accepted'").fetchone()[0], 2)

    def test_stale_callback_receipt_cannot_ack_reissued_work(self):
        with tempfile.TemporaryDirectory() as folder:
            conn = replay.workspace(Path(folder) / "policy", "policy")
            try:
                job = replay.advance(conn, "policy")["jobs"][0]["id"]
                destination = json.dumps({"key": "test-key", "url": "https://chatgpt.com/test"}).encode()
                with db.write(conn):
                    conn.execute("INSERT INTO assistant_subscriptions VALUES('sub',?,'2099-01-01',?)",
                                 (destination, db.now()))

                def receive(url, keys, sub, ident, body):
                    self.assertEqual(ident, job)
                    assistant.claim(conn, job, "interrupted-worker-key")
                    conn.execute("UPDATE assistant_jobs SET lease_until='2000-01-01' WHERE id=?", (job,))
                    assistant.recover(conn, job)
                    # Another dispatcher acquired the new generation before this HTTP reply returned.
                    with db.write(conn):
                        conn.execute("INSERT INTO assistant_events VALUES(?,?,'sending',1,'2000-01-01',NULL)",
                                     (job, sub))

                with patch.object(assistant_events, "_protect", side_effect=lambda data, **kw: data), patch.object(
                    assistant_events, "_post", side_effect=receive,
                ):
                    self.assertEqual(assistant_events.tick(conn), job)
                self.assertEqual(conn.execute("SELECT state,accepted_at FROM assistant_events").fetchone()[:],
                                 ("sending", None))
                conn.execute("UPDATE assistant_events SET attempts=?", (assistant_events.MAX_ATTEMPTS,))
                with patch.object(assistant_events, "_post") as callback:
                    assistant_events.tick(conn)
                    assistant_events.tick(conn)
                    callback.assert_not_called()
                self.assertEqual(conn.execute("SELECT state FROM assistant_events").fetchone()[0], "unconfirmed")
            finally:
                conn.close()

    def test_digest_reports_unclaimed_research_once_and_records_recovery(self):
        conn, instruments = workspace(fixture=True)
        self.addCleanup(conn.close)
        listing = instruments["NVDA"]
        start = db.instant(replay.STEPS["policy"][0][0])
        goals.save(conn, {"scope": "listing:" + listing["id"], "objective": "Start research at 17:00 every day on monetary policy",
                          "key": "calendar-digest"}, at=start)
        assistant.configure(conn)
        replay.ingest(conn, listing, "calendar", start)
        with patch.object(assistant, "now", return_value=start):
            job = proactive.tick(conn, at=start)

        def digest(day):
            observed = db.instant(day + "T20:59:59Z")
            with db.write(conn) as seq:
                conn.execute("INSERT INTO source_checks VALUES(?,?,'issuer',?,?,'ok','',NULL,NULL,?)",
                             ("source-" + day, listing["id"], observed, observed, seq))
            return goals.report(conn, proactive.tick(conn, at=day + "T21:00:01Z"))["body"]

        first = digest("2024-09-12")
        self.assertEqual((first["status"], first["research_queue"]["count"]), ("partial", 1))
        self.assertEqual(first["citations"][0]["origin"], "fed_calendar")
        self.assertEqual(conn.execute("SELECT state,started_at FROM assistant_jobs").fetchone()[:], ("pending", None))
        again = digest("2024-09-13")
        self.assertEqual(first["research_queue"], again["research_queue"])
        self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 1)
        key = "scheduled-remote-worker"
        with patch.object(assistant, "now", return_value=db.instant("2024-09-13T22:00:00Z")):
            ref = assistant.claim(conn, job, key)["event_passage"]
            assistant.read(conn, job, key, ref)
            assistant.accept(conn, job, key, [ref], [], "The calendar provides a future observation date.",
                             "A schedule revision could move the observation window.", "Check for a dated policy statement.")
        recovered = digest("2024-09-14")
        self.assertEqual((recovered["status"], recovered["research_queue"]["count"]), ("complete", 0))
        self.assertEqual(conn.execute("SELECT attention FROM question_editions ORDER BY seq DESC LIMIT 1").fetchone()[0],
                         "changed")
        self.assertEqual(conn.execute("SELECT count(*) FROM assistant_jobs").fetchone()[0], 1)

    def test_transient_source_retry_uses_normal_capture_and_retains_failure(self):
        ctx = CASES["FAULT02"]["context"]
        conn, instruments = workspace()
        self.addCleanup(conn.close)
        listing = instruments["NVDA"]
        packet = sec_packet()
        packet["units"]["USD"][1]["val"] = ctx["attempt_responses"][1]["value"]
        retry_at = monitor._stamp(NOW, timedelta(minutes=1))
        cooldown = providers.SourceError("unavailable", "Publisher HTTP 503", retry_at)
        monitor.configure(conn, listing["id"], "sec", 60, True, at=NOW)
        with patch.dict(os.environ, STOCKINSIGHT_SEC_CONTACT="contract@example.org"), patch.object(
            providers, "_fetch", side_effect=(cooldown, json.dumps(packet).encode()),
        ) as transport:
            with patch.object(evidence, "now", return_value=NOW):
                first = monitor.tick(conn, at=NOW, detail=True)
            with patch.object(evidence, "now", return_value=retry_at):
                second = monitor.tick(conn, at=retry_at, detail=True)
                self.assertIsNone(monitor.tick(conn, at=retry_at))
        self.assertEqual(transport.call_count, ctx["retry_policy"]["max_attempts"])
        self.assertEqual((first["status"], second["status"]), ("failed", "completed"))
        self.assertEqual(conn.execute("SELECT status FROM source_checks WHERE id=?", (first["source_check_id"],)).fetchone()[0], "unavailable")
        value = conn.execute("""SELECT p.text FROM event_versions e JOIN evidence_passages p ON p.id=e.source_ref
                                 WHERE p.document_id=?""", (second["document_id"],)).fetchone()[0]
        self.assertEqual(int(value), ctx["attempt_responses"][1]["value"])

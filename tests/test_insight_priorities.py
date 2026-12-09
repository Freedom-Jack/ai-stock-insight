"""End-to-end reading choices, private postponements, and competition for one investigation."""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import db, events, evidence, goals, priorities, proactive, question_sources, questions, universe, web


class PriorityTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/"research.sqlite3"
        self.conn=db.connect(self.path,fixture=True)
        self.addCleanup(self.conn.close)
        self.clock=db.instant("2026-11-20T14:00:00Z")
        self.zone="America/New_York"

    def publish(self,topic,source,when,attention,summary):
        with db.write(self.conn):
            return question_sources.narrative(self.conn,topic=topic,source=source,title=topic,subjects=[],
                as_of=when,finished=when,summary=summary,attention=attention,reason=summary,trial=False,
                citations=[dict(id="cell"+source,title="Filed data",locator="/filing/table/cell",text=summary,
                                source_url="https://www.sec.gov/Archives/",version_hash=source)])

    def seed_reading(self):
        prior=self.publish("Adopted margin question","old","2026-11-20T10:00:00Z","quiet","Operating margin was 14%.")
        changed=self.publish("Adopted margin question","revision","2026-11-20T11:00:00Z","changed","Correction: operating margin was 9%, below 12%.")
        for n in range(105):
            self.publish("Other question "+str(n),"lead"+str(n),"2026-11-20T12:00:00Z","lead","Reported a new lead.")
        self.publish("Routine refresh","routine","2026-11-20T13:00:00Z","quiet","Evidence unchanged.")
        return prior,changed

    def test_correction_survives_first_page_and_duplicate_quiet_checks(self):
        prior,changed=self.seed_reading()
        before=questions.search(self.conn,personal=True,attention_only=True)
        self.assertNotIn(changed,[r["edition"] for r in before])
        data=priorities.dashboard(self.conn,at=self.clock)
        self.assertEqual(len(data["cards"]),106)
        first=data["cards"][0]
        self.assertEqual(first["edition"],changed)
        self.assertTrue(first["previous"].endswith(prior))
        self.assertEqual(first["citation"],"cellrevision")
        self.assertEqual(data["checked"],2)
        self.assertEqual(data["activity"]["used"],0)

    def test_http_snooze_restart_return_correction_and_review_old_only(self):
        a=self.publish("Adopted margin question","a","2026-11-20T11:00:00Z","lead","Inspect the filing")
        self.publish("Independent goal","b","2026-11-20T12:00:00Z","lead","Inspect the release")
        reader=TestClient(web.application(self.path,8765,"test",csrf="abc"),base_url="http://127.0.0.1:8765")
        self.addCleanup(reader.close)
        reader.auth=("research","test")
        reader.headers["Origin"]="http://127.0.0.1:8765"
        row=self.conn.execute("SELECT * FROM question_editions WHERE edition=?",(a,)).fetchone()
        form=dict(csrf="abc",question=row["question"],edition=a,until="2026-11-20T10:00",timezone=self.zone)
        with patch.object(priorities,"now",side_effect=lambda:self.clock):
            self.assertEqual(reader.post("/actions/postpone-reading",data=form).status_code,200)
            with closing(db.connect(self.path)) as restored:
                view=priorities.dashboard(restored,at=self.clock)
                self.assertEqual([r["title"] for r in view["cards"]],["Independent goal"])
                self.assertIn("10:00 EST",view["delayed"][0]["until"])
                self.assertEqual(priorities.dashboard(restored,at="2026-11-20T15:00:00Z")["delayed"],[])
            self.assertEqual(reader.post("/actions/resume-reading",data=form).status_code,200)
            self.assertEqual(len(priorities.dashboard(self.conn,at=self.clock)["cards"]),2)
            reader.post("/actions/postpone-reading",data=form)
            edition=self.publish("Adopted margin question","amend","2026-11-20T13:59:00Z","changed","The filing corrected operating margin from 14% to 9%.")
            page=reader.get("/research/inbox")
            self.assertIn("a newer edition materially changes",page.text)
            self.assertIn("14% to 9%",page.text)
            self.assertEqual(reader.get("/questions/"+row["question"]+"/"+edition).status_code,200)
            self.assertFalse(self.conn.execute("SELECT 1 FROM question_reviews").fetchone())
            with db.write(self.conn):
                questions.review(self.conn,row)
            self.assertEqual(priorities.dashboard(self.conn,at=self.clock)["cards"][0]["edition"],edition)

    def add_goals(self,clocks=("22:00","12:45")):
        universe.import_snapshot(self.conn,b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD",complete=True)
        listing=universe.active_instruments(self.conn)[0]
        ref=evidence.seed_fixture(self.conn,listing["id"])[0]["id"]
        plans=[]
        for key,objective,clock in (("later","Research earnings and sales",clocks[0]),("sooner","Review earnings costs before my deadline",clocks[1])):
            plans.append(goals.save(self.conn,dict(key=key,objective=objective,scope="listing:"+listing["id"],
                cadence="daily",clock=clock,timezone="UTC",intent="report_by",daily_limit="2"),at="2026-11-20T09:00:00Z"))
        event=events.append_event(self.conn,listing["id"],kind="earnings_release",state="confirmed",precision="day",
            scheduled_start="2026-11-23",source_timezone=self.zone,source_ref=ref)
        return listing,plans,event

    def test_deadline_changes_reading_order_and_real_global_slot_goes_to_one_goal(self):
        self.publish("Corrected earlier finding","revised","2026-11-20T10:00:00Z","changed","Evidence changed from 14% to 9%.")
        listing,(late,soon),event=self.add_goals()
        stamp=db.instant("2026-11-20T11:00:00Z")
        for p in goals.active(self.conn):
            proactive._discover(self.conn,p,stamp)
        with patch.object(proactive,"GLOBAL_DAILY_LIMIT",1):
            view=priorities.dashboard(self.conn,at=stamp)
            self.assertEqual(view["cards"][0]["title"],"Corrected earlier finding")
            self.assertEqual(view["activity"]["pending"][0]["action"],"Next investigation")
            self.assertEqual(view["activity"]["pending"][1]["action"],"Wait")
            self.assertEqual(view["activity"]["used"],0)
            work=proactive.tick(self.conn,at=stamp)
            self.assertEqual(goals.report(self.conn,work)["plan_id"],soon)
            self.assertIsNone(proactive.tick(self.conn,at=stamp))
            view=priorities.dashboard(self.conn,at=stamp)
            self.assertEqual(view["activity"]["used"],1)
            self.assertEqual(view["activity"]["choices"][0]["competing"],1)
            self.assertEqual(view["activity"]["pending"][0]["next_at"],db.instant("2026-11-21T00:00:00-05:00"))
            result=self.conn.execute("SELECT e.* FROM goal_reading_editions ge JOIN question_editions e USING(edition) WHERE dispatch=?",(work,)).fetchone()
            self.assertEqual(view["cards"][0]["edition"],result["edition"])
            priorities.preference(self.conn,"postpone-reading",{"question":result["question"],"edition":result["edition"],
                "until":"2026-11-20T18:00","timezone":"UTC"},at=stamp)
            card=next(r for r in priorities.dashboard(self.conn,at=stamp)["cards"] if r.get("edition")==result["edition"])
            self.assertIn("agreed deadline is near",card["override"])
            with db.write(self.conn):
                goals._end(self.conn,late,stamp)
            self.assertNotIn("Research earnings and sales",[p["objective"] for p in priorities.dashboard(self.conn,at=stamp)["activity"]["pending"]])
            self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_swapped_due_times_change_the_choice_and_one_source_can_serve_two_contracts(self):
        _,(first,second),event=self.add_goals(("12:45","22:00"))
        stamp=db.instant("2026-11-20T11:00:00Z")
        with patch.object(proactive,"GLOBAL_DAILY_LIMIT",2):
            work=[proactive.tick(self.conn,at=stamp) for _ in range(2)]
            self.assertEqual([goals.report(self.conn,w)["plan_id"] for w in work],[first,second])
            self.assertEqual({goals.report(self.conn,w)["event_version_id"] for w in work},{event["id"]})
            self.assertIsNone(proactive.tick(self.conn,at=stamp))
            view=priorities.dashboard(self.conn,at=stamp)
            self.assertEqual(len({r["question"] for r in view["cards"]}),2)
            self.assertEqual(view["activity"]["used"],2)

    def test_first_fraction_of_utc_day_is_visible_in_the_same_budget_as_the_worker(self):
        self.add_goals()
        for at in ("2026-11-21T00:00:00Z","2026-11-21T00:00:00.500000Z","2026-11-21T00:00:01Z"):
            with self.subTest(at=at):
                restored=db.connect(":memory:",fixture=True)
                with closing(restored):
                    self.conn.backup(restored)
                    stamp=db.instant(at)
                    with patch.object(proactive,"GLOBAL_DAILY_LIMIT",1):
                        for _ in range(5):
                            proactive.tick(restored,at=stamp)
                        view=priorities.dashboard(restored,at=stamp)
                        self.assertEqual(view["activity"]["used"],1)
                        self.assertNotIn("Next investigation",[p["action"] for p in view["activity"]["pending"]])

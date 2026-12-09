"""Restore evidence and operating obligations to a distinct, initially passive private host."""

import json
import runpy
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import backup, db, delivery, evidence, goals, monitor, portfolio, priorities, proactive
from stockinsight import question_sources, questions, selection, selection_reviews, universe, watch_files, web
from tests.test_insight_portfolio import CUTOFF, SCENARIO, TRADES, packet


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base=Path(scratch.name)
        self.source=self.base/"original"
        self.archive=self.base/"archive"
        self.restored=self.base/"restored"

    def client(self,folder):
        c=TestClient(web.application(folder/"research.sqlite3",8765,"private",csrf="test"),
                     base_url="http://127.0.0.1:8765")
        c.auth=("research","private")
        c.headers["Origin"]="http://127.0.0.1:8765"
        self.addCleanup(c.close)
        return c

    def test_private_research_survives_offline_origin_and_verified_ui_takeover(self):
        seed=runpy.run_path(str(Path(__file__).resolve().parents[1]/"examples/peer-research/replay.py"))["replay"]
        comparison=seed(self.source)
        row=comparison["rows"][0]
        original=self.client(self.source)
        with closing(db.connect(self.source/"research.sqlite3")) as conn:
            watch=selection_reviews.adopt(conn,{"key":"my-condition","selection":comparison["id"],
                "listing":row["instrument_id"],"reason":"Private expense question","threshold":"15"})
            w=selection_reviews.list_reviews(conn)[0]
            old=(w["question"],w["edition"])
            with db.write(conn) as seq:
                blob=evidence._stage(conn,"full",b"owned recovery test source")
                doc=evidence._save(conn,seq,row["instrument_id"],"issuer","https://recovery.example.invalid/filing",
                    "Retained original",blob,[],db.now(),published=db.now(),precision="instant",retention="full")
                editions=[]
                for key,text in (("original","Earlier guidance estimated $2 million."),("revised","The provision is $12 million.")):
                    editions.append(question_sources.narrative(conn,topic="private-question",source=key,title="Provision change",subjects=["HD"],
                        as_of=db.now(),finished=db.now(),summary=text,citations=[{"id":"note","title":"Test provision disclosure",
                        "locator":"Note 3","text":text}],scope="desk"))
                revised=editions[-1]
                delivery.enqueue(conn,key="unconfirmed-history",title="Review",message="Saved",report_path="/today",at=db.now())
            q=conn.execute("SELECT question FROM question_editions WHERE edition=?",(revised,)).fetchone()[0]
            priorities.preference(conn,"postpone-reading",{"question":q,"edition":revised,"timezone":"America/New_York",
                "until":"2040-12-01T10:00"})
            reference=portfolio.register(portfolio.store_root(conn),packet())
            scenario=portfolio.compare_for_desk(conn,reference,TRADES,SCENARIO,CUTOFF)
            universe.import_snapshot(conn,b"invalid,fields\nx,y",source_id="home-improvement",complete=True)
            counts=backup.inventory(conn)["counts"]
            self.assertEqual(counts["Accepted list versions"],1)
            self.assertEqual(counts["Rejected list observations"],1)
        post=lambda app,action,**data:app.post("/actions/"+action,data={"csrf":"test",**data})
        response=post(original,"backup-create",destination=str(self.archive))
        self.assertEqual(response.status_code,200)
        self.assertIn(str(self.archive),response.text)
        self.assertNotIn("Private expense question",response.text)
        self.assertNotIn('action="/actions/backup-open"',response.text)
        self.assertEqual(post(original,"backup-create",destination=str(self.archive)).status_code,409)
        self.assertEqual(post(original,"backup-restore",archive=str(self.archive),destination=str(self.restored)).status_code,200)
        with patch("stockinsight.launcher.existing_session",return_value=None),patch("stockinsight.launcher.start_tray_desk",return_value={"port":8879}) as launch:
            if web.os.name=="nt":
                opened=original.post("/actions/backup-open",data={"csrf":"test"},follow_redirects=False)
                self.assertEqual(opened.headers["location"],"http://127.0.0.1:8879/recovery")
                self.assertEqual(launch.call_args.args[0],self.restored)
        self.source.rename(self.base/"disconnected-original")
        restored=self.client(self.restored)
        self.assertIn("Inspection copy",restored.get("/recovery").text)
        self.assertIn("Private expense question",restored.get("/selection/"+comparison["id"]+"?selected="+row["instrument_id"]).text)
        self.assertEqual(restored.get("/questions/"+old[0]+"/"+old[1]).status_code,200)
        for edition,phrase in zip(editions,("Earlier guidance estimated $2 million.","The provision is $12 million.")):
            self.assertIn(phrase,restored.get("/questions/"+q+"/"+edition+"?section=note").text)
        self.assertEqual(restored.get("/sources/"+row["instrument_id"]+"/"+doc).content,b"owned recovery test source")
        self.assertEqual(post(restored,"resume-reading",question=q,edition=revised).status_code,423)
        with closing(db.connect(self.restored/"research.sqlite3")) as conn:
            self.assertEqual(backup.inventory(conn)["counts"],counts)
            self.assertEqual(selection.read(conn,comparison["id"]),comparison)
            self.assertEqual(portfolio.read_report(portfolio.store_root(conn),scenario["report_ref"]),scenario)
            self.assertEqual(conn.execute("SELECT id FROM selection_reviews").fetchone()[0],watch)
            self.assertIsNone(proactive.tick(conn))
            self.assertIsNone(monitor.tick(conn))
            self.assertIsNone(delivery.tick(conn))
            self.assertEqual(conn.execute("SELECT count(*) FROM delivery_attempts").fetchone()[0],0)
        self.assertEqual(post(restored,"takeover").status_code,400)
        self.assertIn("Active research host",post(restored,"takeover",confirm="yes").text)
        self.assertTrue(backup.inspection_path(self.archive/"research.sqlite3"))
        self.assertFalse(backup.inspection_path(self.restored/"research.sqlite3"))

    def test_reconnect_reports_new_removed_rejoined_and_preserves_observation_window(self):
        original_file=self.base/"private upstream.csv"
        second_file=self.base/"second upstream.csv"
        replacement=self.base/"replacement.csv"
        def rows(symbols):
            return "ticker,listing_exchange,security_type,currency\n"+"\n".join(s+",NASDAQ,STK,USD" for s in symbols)
        original_file.write_text(rows(["AMD","NVDA","MSFT","AAPL"]))
        second_file.write_text(rows(["HD","LOW"]))
        with closing(db.connect(self.source/"research.sqlite3")) as conn:
            watch_files.bind(conn,"retail",second_file)
            former=watch_files.history(conn,"retail")[0]
            watch_files.bind(conn,"chips",original_file)
            original_file.write_text(rows(["AMD","NVDA","MSFT"]))
            watch_files.tick(conn)
            last=watch_files.status(conn)["last_success_at"]
            before=watch_files.history(conn,"chips")[0]
            self.assertEqual(before["removed_labels"],["AAPL"])
            backup.create(self.source/"research.sqlite3",self.archive)
        backup.create(self.archive/"research.sqlite3",self.restored,restoring=True)
        replacement.write_text(rows(["MSFT","AAPL","INTC","AMD"]))
        second_file.write_text(rows(["HD","LOW","WMT"]))
        with closing(db.connect(self.restored/"research.sqlite3")) as conn:
            self.assertFalse(watch_files.status(conn)["connected"])
            self.assertEqual(watch_files.status(conn)["last_success_at"],last)
            backup.activate(conn)
            watch_files.bind(conn,"chips",replacement)
            latest=watch_files.history(conn,"chips")[0]
            self.assertFalse(latest["is_baseline"])
            self.assertEqual(latest["base_snapshot_id"],before["id"])
            self.assertEqual([r["label"] for r in latest["members"]],["MSFT","AAPL","INTC","AMD"])
            self.assertEqual(latest["removed_labels"],["NVDA"])
            self.assertIsNotNone(latest["discovered_at"])
            self.assertEqual(latest["previous_check"],last)
            self.assertFalse(watch_files.tick(conn))
            self.assertEqual(watch_files.history(conn,"chips")[0]["id"],latest["id"])
            page=self.client(self.restored).get("/watchlists/chips/history").text
            self.assertRegex(page,r"AAPL\s*· rejoined")
            self.assertRegex(page,r"INTC\s*· added")
            watch_files.bind(conn,"retail",second_file)
            added=watch_files.history(conn,"retail")[0]
            self.assertFalse(added["is_baseline"])
            self.assertEqual(added["base_snapshot_id"],former["id"])
            self.assertEqual([x["label"] for x in added["members"] if x["added"]],["WMT"])
            self.assertEqual([(x["instrument_id"],x["first_seen_at"]) for x in added["members"][:2]],
                             [(x["instrument_id"],x["first_seen_at"]) for x in former["members"]])
            watch_files.bind(conn,"brand-new",replacement)
            self.assertTrue(watch_files.history(conn,"brand-new")[0]["is_baseline"])

    def test_prior_backup_without_a_recorded_clock_keeps_legacy_cutoff_unknown(self):
        with patch.object(db,"migrations",return_value=db.migrations()[:23]):
            with closing(db.connect(self.source/"research.sqlite3")) as conn:
                universe.import_snapshot(conn,b"ticker,listing_exchange,security_type,currency\nAMD,NASDAQ,STK,USD",complete=True)
        self.assertIsNone(backup.verify(self.source)["snapshot"])
        backup.create(self.source/"research.sqlite3",self.restored,restoring=True)
        saved=backup.verify(self.restored)["snapshot"]
        self.assertEqual(saved["mode"],"inspect")
        self.assertIsNone(saved["snapshot_at"])
        self.assertTrue(saved["last_commit"])
        with closing(sqlite3.connect(self.source/"research.sqlite3")) as conn:
            self.assertEqual(conn.execute("SELECT max(version) FROM migrations").fetchone()[0],23)

    def test_card_selects_the_evidence_for_the_question_and_states_the_specific_missing_explanation(self):
        with closing(db.connect(self.source/"research.sqlite3")) as conn:
            def publish(topic,key,citations):
                with db.write(conn):
                    return question_sources.narrative(conn,topic=topic,source=key,title=topic,subjects=["TestCo"],as_of=db.now(),
                        finished=db.now(),summary="Financial report published.",citations=citations,scope="desk")
            def cite(key,text):
                return dict(id=key,title="Company filing",locator="Note "+key,text=text)
            first=publish("Which warranty reserve changed?","amend",[cite("a","Revenue increased to $900 million."),
                cite("b","Revenue increased to $900 million. The warranty reserve was $8 million. Earlier guidance expected $3 million.")])
            second=publish("What happened to the rollout schedule?","schedule",[cite("c","Net sales reached $700 million."),
                cite("d","The rollout schedule was postponed until after customer testing.")])
            third=publish("Why did operating costs change?","empty",[cite("e","The company published its earnings report.")])
            cards={r["edition"]:r for r in priorities.dashboard(conn)["cards"]}
            reversed_order=publish("How has the warranty reserve changed?","reversed",[cite("f",
                "Sales were $900 million. Previously the warranty reserve was $3 million. The warranty reserve is $8 million.")])
            other_measure=publish("What happened to the inventory provision?","unrelated",[cite("g",
                "The inventory provision increased to $4 million. Prior sales guidance was $750 million.")])
            cause=publish("Why did the warranty reserve rise?","cause",[cite("h",
                "The warranty reserve rose to $8 million. Earlier guidance expected $3 million. This increase was due to higher repair costs.")])
            cards.update({r["edition"]:r for r in priorities.dashboard(conn)["cards"][:3]})
            self.assertEqual(cards[first]["citation"],"b")
            self.assertIn("Earlier guidance expected $3 million.",cards[first]["source_excerpt"]["text"])
            self.assertNotIn("900",cards[first]["source_excerpt"]["text"])
            self.assertEqual(cards[reversed_order]["source_excerpt"]["text"],"Previously the warranty reserve was $3 million. The warranty reserve is $8 million.")
            self.assertNotIn("750",cards[other_measure]["source_excerpt"]["text"])
            self.assertIn("higher repair costs",cards[cause]["source_excerpt"]["text"])
            self.assertNotIn("gap",cards[cause]["source_excerpt"])
            self.assertIn("warranty reserve",cards[first]["source_excerpt"]["gap"])
            self.assertEqual(cards[second]["citation"],"d")
            self.assertIn("establishes publication",cards[third]["source_excerpt"]["gap"])
            forecast=publish("How did the credit allowance compare with its budget?","budget",[cite("i",
                "Net sales increased to $820 million. The credit allowance was set at $14 million. Our original budget for that allowance was $9 million. Inventory was $75 million.")])
            reason=publish("Why did the credit allowance decline?","settled",[cite("j",
                "The credit allowance fell from $14 million to $9 million as customers paid overdue accounts.")])
            period=publish("Why did the credit reserve increase?","period",[cite("k",
                "The credit reserve was $9 million versus $7 million during the second fiscal quarter of 2025. Freight costs fell as diesel prices declined.")])
            cards={r["edition"]:r for r in priorities.dashboard(conn)["cards"][:3]}
            self.assertEqual(cards[forecast]["source_excerpt"]["text"],"The credit allowance was set at $14 million. Our original budget for that allowance was $9 million.")
            self.assertIn("credit allowance",cards[forecast]["source_excerpt"]["gap"])
            self.assertIn("customers paid overdue accounts",cards[reason]["source_excerpt"]["text"])
            self.assertNotIn("gap",cards[reason]["source_excerpt"])
            self.assertIn("credit reserve",cards[period]["source_excerpt"]["gap"])
            self.assertNotIn("diesel",cards[period]["source_excerpt"]["text"])
            attribution=publish("How did the pension reserve compare with the forecast?","attribution",[cite("l",
                "Our forecast for the pension reserve was $24 million. The pension reserve was booked at $27 million. Management ascribed the difference to longer lifespans.")])
            card=next(r for r in priorities.dashboard(conn)["cards"] if r["edition"]==attribution)["source_excerpt"]
            self.assertIn("longer lifespans",card["text"])
            self.assertIn("$24 million",card["text"])
            self.assertIn("$27 million",card["text"])
            self.assertNotIn("gap",card)
            competing=publish("Why did the warranty reserve increase?","different-account",[cite("m",
                "The warranty reserve increased to $8 million. Management attributed freight costs to higher volumes of warranty shipments.")])
            card=next(r for r in priorities.dashboard(conn)["cards"] if r["edition"]==competing)["source_excerpt"]
            self.assertNotIn("shipments",card["text"])
            self.assertIn("warranty reserve",card["gap"])
            self.assertEqual(conn.execute("SELECT count(*) FROM goal_runtime_usage").fetchone()[0],0)

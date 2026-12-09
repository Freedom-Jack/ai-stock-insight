"""Regression tests at the same entry points used by the desk and connected worker."""

import json
import re
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import assessment, assistant, db, evidence, executor, guidance, replay, research, universe, workspace
from stockinsight.__main__ import EXAMPLE
from stockinsight.bridge import Bridge


class GuidedIntake(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "desk.db"
        self.conn = db.connect(self.path, fixture=True)
        self.addCleanup(self.conn.close)
        universe.import_snapshot(self.conn, EXAMPLE.read_bytes(), complete=True)
        self.nvda = next(i["id"] for i in universe.universe(self.conn)["instruments"] if i["ticker"] == "NVDA")

    def job(self, job):
        row = self.conn.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        return {**dict(row), "guidance": json.loads(row["guidance"])}

    def test_direct_arithmetic_and_qualified_question_through_same_case(self):
        evidence.seed_fixture(self.conn, self.nvda)
        raw = " 算两季收入环比。 "
        first = research.ask(self.conn, self.nvda, raw)
        case = self.job(first)["case_id"]
        brief = research.run_job(self.conn, first, engine="local")
        record = workspace.case_detail(self.conn, case)
        self.assertEqual(record["question"], raw)
        first_edition = record["briefs"][0]
        self.assertEqual(first_edition["id"], brief)
        self.assertEqual(first_edition["body"]["alternative_explanations"], [])
        self.assertEqual(first_edition["body"]["next_steps"], [])
        self.assertTrue(first_edition["comparisons"])

        updated = "The earnings beat means the stock will rise tomorrow. What does reported revenue show?"
        follow = research.continuation(self.conn, case, question=updated, request_key="correct", expected_revision=1)
        self.assertEqual(research.continuation(self.conn, case, question=updated, request_key="correct", expected_revision=1), follow)
        with self.assertRaisesRegex(ValueError, "idempotency_conflict"):
            research.continuation(self.conn, case, question=raw, request_key="correct", expected_revision=1)
        research.run_job(self.conn, follow, engine="local")
        record = workspace.case_detail(self.conn, case)
        second, archived = record["briefs"]
        self.assertEqual(archived["manifest_hash"], first_edition["manifest_hash"])
        self.assertEqual(record["question"], raw)
        self.assertEqual(second["manifest"]["context"]["guidance"]["parent_job"], first)
        self.assertEqual(second["manifest"]["context"]["question"], updated)
        self.assertEqual(second["body"]["status"], "partial")
        self.assertTrue(second["body"]["claims"])
        self.assertIn("next session", second["body"]["conclusion"])
        self.assertEqual(second["manifest"]["conclusion_scope"]["intervention_level"], "L4")

    def test_education_and_explicit_multi_turn_correction_without_data_collection(self):
        base = research.ask(self.conn, self.nvda, "目标是十年以上的分散积累，先解释配置、成本与再平衡。")
        case = self.job(base)["case_id"]
        self.assertEqual(self.job(base)["state"], "discussed")
        self.assertIsNone(research.run_job(self.conn, base, engine="local"))
        self.assertIn("investor.gov", self.job(base)["guidance"]["method_references"][0])
        correction = research.continuation(self.conn, case, question="我说的不是五天交易，是五年持有。")
        guide = self.job(correction)["guidance"]
        self.assertEqual(guide["horizon"]["value"], "五年")
        for text in ("I meant five years, not a five-day trade.", "I meant five years rather than five days."):
            self.assertEqual(guidance.interpret(text, origin="user_followup")["horizon"]["value"], "five years")
        self.assertIsNone(guidance.interpret("Compare a five-day and a five-year horizon.", origin="user_request")["horizon"]["value"])
        self.assertEqual(guide["parent_job"], base)
        self.assertEqual(guide["previous_explicit_goal"], "十年以上的分散积累")
        discussion = research.continuation(self.conn, case, question="理论上如果研究三日反弹，会怎样设计？先讨论。")
        restored = self.job(discussion)
        self.assertEqual(restored["guidance"]["previous_explicit_goal"], "十年以上的分散积累")
        self.assertEqual(restored["state"], "discussed")
        self.assertIsNone(research.run_job(self.conn, discussion, engine="local"))
        for table in ("runs", "receipts", "briefs", "monitor_schedules", "goal_plans"):
            self.assertEqual(self.conn.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_normal_wording_and_unsupported_leap(self):
        control = "I know a beat cannot predict a rise. What was the reported revenue?"
        for wording in (control, "What was the reported revenue surprise?", "What was the supplier's reported profit?"):
            self.assertFalse(guidance.interpret(wording, origin="user_request")["premises"], wording)
        self.assertFalse(assessment.required_checks(control))
        exploration = guidance.interpret("我想检验均线能否预测反弹。", origin="user_request")
        self.assertEqual(exploration["proposed_method"], exploration["original_request"])
        self.assertEqual(exploration["task_mode"], "exploration")
        self.assertTrue(guidance.interpret("Explain why beating estimates guarantees a price rise.", origin="user_request")["premises"])
        self.assertEqual(assessment.objective("请计算最近两季营收环比。").latest_requirements, (("revenue", "unspecified"),))
        self.assertFalse(assessment._scope_supported("计算微软两季收入环比。", {"ticker": "NVDA", "company_name": "NVIDIA"}))
        self.assertNotEqual(self.job(research.ask(self.conn, self.nvda, "Do not explain options; calculate a stop-loss from 100 to 95."))["state"], "discussed")
        q = "假设从100亏到80，只需上涨20%就能回本。"
        guide = self.job(research.ask(self.conn, self.nvda, q))["guidance"]
        self.assertEqual(guide["intervention_level"], "L1")
        self.assertEqual(guide["scenario_calculations"][0]["value"], "25")

    def test_explicit_change_fences_slow_submission(self):
        evidence.seed_fixture(self.conn, self.nvda)
        first = research.ask(self.conn, self.nvda, "Compare sequential revenue.")
        lease = research.claim(self.conn, first, "owner", "first")
        ctx = json.loads(research.authorized(self.conn, lease)["context"])
        draft = executor.execute(ctx["question"], ctx, Bridge(self.conn, lease).call, fixture=True)
        research.continuation(self.conn, self.job(first)["case_id"], question="只是了解期权机制，我还没决定使用。")
        with self.assertRaisesRegex(ValueError, "revision_conflict"):
            research.submit(self.conn, lease, draft, {})
        self.assertEqual(self.job(first)["state"], "superseded")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM briefs").fetchone()[0], 0)

    def test_revising_scenario_under_same_question_fences_old_draft(self):
        evidence.seed_fixture(self.conn, self.nvda)
        question = "Compare sequential revenue."
        scenario = {"kind": "stop_fill", "entry_price": "100", "stop_trigger": "95", "fill_price": "85"}
        first = research.ask(self.conn, self.nvda, question, scenario=scenario)
        lease = research.claim(self.conn, first, "owner", "first")
        ctx = json.loads(research.authorized(self.conn, lease)["context"])
        draft = executor.execute(ctx["question"], ctx, Bridge(self.conn, lease).call, fixture=True)
        research.continuation(self.conn, self.job(first)["case_id"], question=question,
                              scenario={**scenario, "fill_price": "88"})
        with self.assertRaisesRegex(ValueError, "revision_conflict"):
            research.submit(self.conn, lease, draft, {})
        self.assertEqual(self.job(first)["state"], "superseded")

    def test_payoff_and_recovery_use_only_supplied_scenario_operands(self):
        prompt = "胜率90%，每次赢1单位、输20单位，不计成本，说明这个策略赚钱。"
        first = research.ask(self.conn, self.nvda, prompt)
        record = self.job(first)
        self.assertEqual(record["state"], "discussed")
        self.assertEqual(record["guidance"]["scenario_calculations"][0]["value"], "-1.1")
        control = "只算这组假想盈亏的单次期望，不评价我的资产。"
        follow = research.continuation(self.conn, record["case_id"], question=control)
        saved = self.job(follow)["guidance"]
        self.assertEqual(saved["intervention_level"], "L0")
        self.assertEqual(saved["scenario_calculations"][0]["source_job"], first)
        self.assertEqual(saved["scenario_calculations"][0]["value"], "-1.1")
        isolated = self.job(research.ask(self.conn, self.nvda, control))
        self.assertEqual(isolated["state"], "discussed")
        self.assertFalse(isolated["guidance"]["scenario_calculations"])
        self.assertIn("win probability", isolated["guidance"]["scope_notes"][0])
        recovery = self.job(research.ask(self.conn, self.nvda, "假设我从100亏到80，用两倍杠杆尽快回本。"))
        self.assertEqual(recovery["guidance"]["scenario_calculations"][0]["value"], "25")
        self.assertTrue(recovery["guidance"]["premises"])
        for table in ("runs", "receipts", "briefs", "monitor_schedules", "goal_plans"):
            self.assertEqual(self.conn.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_scenario_desk_entry_retry_and_input_revision(self):
        from fastapi.testclient import TestClient
        from stockinsight.web import application

        app = application(self.path, 8402, "test-only-code", csrf="fixture-token")
        client = TestClient(app, base_url="http://127.0.0.1:8402")
        self.addCleanup(client.close)
        client.auth = ("research", "test-only-code")
        page = client.get("/research/new")
        self.assertEqual(page.status_code, 200)
        key = re.search(r'name="key" value="(request_[a-z0-9]+)"', page.text)[1]
        question = "用我给的假想A60%、B40%分析共同下跌，不读取账户。"
        fields = {"key": key, "csrf": "fixture-token", "instrument_id": self.nvda, "question": question,
                  "scenario_kind": "weighted_return", "scenario_rows": "A,60,-10\nB,40,-20"}
        headers = {"Origin": "http://127.0.0.1:8402"}
        answer = client.post("/actions/ask", data=fields, headers=headers)
        self.assertEqual(answer.status_code, 200)
        self.assertIn("is -14% before costs", answer.text)
        self.assertIn("Supplied scenario inputs", answer.text)
        repeated = client.post("/actions/ask", data=fields, headers=headers)
        self.assertEqual(answer.url, repeated.url)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)
        initial = self.conn.execute("SELECT id,case_id FROM jobs").fetchone()
        first = self.job(initial["id"])["guidance"]["scenario"]
        changed = {**first["inputs"], "members": [{"label": "A", "weight_percent": 100, "return_percent": -5}]}
        with self.assertRaisesRegex(ValueError, "idempotency_conflict"):
            research.ask(self.conn, self.nvda, question, request_key=key, scenario=changed)
        follow = research.continuation(self.conn, initial["case_id"], question="计算新的假想加权跌幅。",
                                       request_key="new-scenario", expected_revision=0, scenario=changed)
        self.assertEqual(self.job(follow)["guidance"]["scenario"]["result"]["portfolio_return_percent"], "-5")
        self.assertEqual(self.job(initial["id"])["guidance"]["scenario"]["result"]["portfolio_return_percent"], "-14")
        self.assertEqual(self.job(follow)["guidance"]["parent_job"], initial["id"])
        more = research.continuation(self.conn, initial["case_id"])
        self.assertEqual(self.job(more)["guidance"]["scenario"]["inputs"]["members"][0]["label"], "A")
        new = research.continuation(self.conn, initial["case_id"], question="What was the reported revenue?")
        self.assertNotIn("scenario", self.job(new)["guidance"])
        for table in ("runs", "monitor_schedules", "goal_plans", "delivery_notices"):
            self.assertEqual(self.conn.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_fault08_cancellation_preserves_committed_read_and_blocks_next_tool(self):
        evidence.seed_fixture(self.conn, self.nvda)
        first = research.ask(self.conn, self.nvda, "Compare sequential revenue.")
        untouched = research.ask(self.conn, self.nvda, "What was the reported revenue?")
        lease = research.claim(self.conn, first, "owner", "first")
        bridge = Bridge(self.conn, lease)
        bridge.call("search_evidence", {})
        self.assertEqual(research.cancel(self.conn, first), research.cancel(self.conn, first))
        with patch.object(bridge, "_perform", side_effect=AssertionError("cancelled operation reached provider")):
            with self.assertRaisesRegex(ValueError, "expired or closed"):
                bridge.call("search_evidence", {})
        self.assertEqual(self.job(first)["state"], "cancelled")
        self.assertEqual(self.job(untouched)["state"], "ready")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM receipts").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 0)

    def test_connected_arithmetic_reuses_sources_and_requires_correct_own_receipt(self):
        conn = replay.workspace(self.root / "replay", "company")
        self.addCleanup(conn.close)
        job = replay.advance(conn, "company")["jobs"][0]["id"]
        worker = "private-replay-owner"
        event = assistant.claim(conn, job, worker)["event_passage"]
        assistant.read(conn, job, worker, event)
        with self.assertRaisesRegex(ValueError, "future price move"):
            assistant.accept(conn, job, worker, [event], [], "The stock is guaranteed to rise tomorrow.",
                             "Timing could also matter.", "Read the next release.")
        self.assertEqual(conn.execute("SELECT state FROM assistant_jobs WHERE id=?", (job,)).fetchone()[0], "running")
        self.assertFalse(guidance.guarantees_price_move("The release cannot guarantee the stock will rise tomorrow."))
        self.assertFalse(guidance.guarantees_price_move("To break even, the share price would have to rise by 25%."))
        assistant.accept(conn, job, worker, [event], [], "Demand may change.", "Timing could also matter.", "Read the next release.")
        follow = assistant.follow_up(conn, job, "Compare sequential revenue.", "compare")["job_id"]
        frozen = assistant.claim(conn, follow, worker)
        self.assertIn(event, frozen["prior_passage_ids"])
        other = next(p["id"] for p in assistant.sources(conn, follow, worker) if p["id"] != event)
        calc = assistant.compare(conn, follow, worker, event, other)
        with self.assertRaises(ValueError):
            assistant.accept(conn, follow, worker, [event, other], [], "", "", "")
        body = assistant.accept(conn, follow, worker, [event, other], [calc["receipt"]], "", "", "")
        self.assertEqual(body["status"], "complete")
        self.assertEqual(body["gaps"], [])
        self.assertIn("event_research_gaps", body)
        self.assertEqual(body["alternative"], "")
        self.assertEqual(body["next_observations"], [])
        self.assertIn(calc["percent_change"], body["summary"])

    def test_legacy_job_migrates_without_rewriting_old_case(self):
        old_path = self.root / "legacy.db"
        scripts = db.migrations()
        with (patch.object(db, "migrations", return_value=scripts[:scripts.index(guidance.SCHEMA)]),
              closing(db.connect(old_path, fixture=True)) as old):
            universe.import_snapshot(old, EXAMPLE.read_bytes(), complete=True)
            instrument = universe.universe(old)["instruments"][0]["id"]
            with db.write(old) as seq:
                old.execute("INSERT INTO cases VALUES('case1',?,'Compare sequential revenue.',NULL,0,?,?)", (instrument, db.now(), seq))
                old.execute("INSERT INTO jobs VALUES('job1','case1',0,'old','ready',0,?,'',?)", (db.now(), seq))
        upgraded = db.connect(old_path)
        self.addCleanup(upgraded.close)
        lease = research.claim(upgraded, "job1", "owner", "first")
        self.assertEqual(json.loads(research.authorized(upgraded, lease)["context"])["guidance"]["original_request"],
                         "Compare sequential revenue.")

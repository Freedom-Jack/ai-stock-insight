"""Exercise the pack's synthetic inputs at the desk's SQLite evidence and submission boundaries."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from stockinsight import db, events, evidence, local_research, methods, research
from stockinsight.bridge import Bridge
from tests.test_insight_evidence import workspace


PACK = Path(__file__).resolve().parents[1] / "docs" / "stock-insight-guided-research-2026-11-26"
SPEC_PATH, = PACK.rglob("examples/eval_cases.jsonl")
CASES = {row["id"]: row for row in map(json.loads, SPEC_PATH.read_text(encoding="utf-8").splitlines())}
Q1 = ("2024-01-01", "2024-03-31")
Q2 = ("2024-04-01", "2024-06-30")
RELEASE = "2024-08-01T12:00:00Z"
BEFORE = "2024-07-30T12:00:00Z"
AFTER = "2024-08-02T12:00:00Z"


class GuidedContracts(unittest.TestCase):
    def setUp(self):
        self.conn, items = workspace(fixture=True)
        self.addCleanup(self.conn.close)
        self.listing = items["NVDA"]

    def start(self, case_id):
        case = CASES[case_id]
        job = research.ask(self.conn, self.listing["id"], case["request"], request_key=case_id)
        self.lease = research.claim(self.conn, job, "contract-eval", case_id)
        self.tools = Bridge(self.conn, self.lease)
        return case["context"]

    def put(self, key, period, value, *, unit="USD million", basis="GAAP", role="actual",
            available=RELEASE, received=None, narrative=None, eps=False, metric="revenue"):
        fact = evidence.revenue(
            "CIK" + self.listing["cik"], "/".join(period), *period,
            None if value is None else str(value), unit,
        )
        fact.update(role=role, basis=basis, metric=metric)
        if eps:
            fact.update(metric="earnings_per_share", share_basis="diluted", unit="USD/share")
        rows = [("/observation", narrative or f"{value} {fact['unit']}, {basis}", available, fact)]
        staged = evidence._stage(self.conn, "full", json.dumps(rows, ensure_ascii=False).encode())
        with db.write(self.conn) as seq:
            doc = evidence._save(
                self.conn, seq, self.listing["id"], "synthetic", key, key, staged, rows,
                received or available, published=available, precision="instant", retention="full", fixture=True,
            )
        return self.conn.execute("SELECT id FROM evidence_passages WHERE document_id=?", (doc,)).fetchone()[0]

    def calculate(self, current, prior, kind="period_trend"):
        self.tools.call("search_evidence", {})
        for ref in (current, prior):
            self.tools.call("get_evidence", {"id": ref})
        result = self.tools.call("compare_financials", {"current": current, "baseline": prior, "kind": kind})
        archived = self.conn.execute("SELECT output FROM receipts WHERE id=?", (result["receipt_id"],)).fetchone()
        self.assertEqual(json.loads(archived[0]), result)
        if result["status"] == "ok":
            self.assertEqual(result["data"]["input_ids"], [current, prior])
            self.assertEqual(len(set(result["data"]["version_ids"])), 2)
        return result

    def check_value(self, case_id, target, actual):
        rule = next(r for r in CASES[case_id]["expected"]["deterministic_checks"] if r["target"] == target)
        if rule["operator"] == "approximately_equals":
            self.assertAlmostEqual(
                Decimal(str(actual)), Decimal(str(rule["expected_value"])), delta=Decimal(str(rule["absolute_tolerance"]))
            )
        else:
            self.assertEqual(actual, rule["expected_value"])

    def test_num01_sequential_revenue(self):
        c = self.start("NUM01")
        prior = self.put(c["source_ids"][0], Q1, c["values"][0])
        current = self.put(c["source_ids"][1], Q2, c["values"][1])
        result = self.calculate(current, prior)["data"]
        self.check_value("NUM01", "result.growth_percent", result["percent_change_precise"])
        self.check_value("NUM01", "result.denominator", Decimal(result["baseline_value"]))

    def test_num02_same_quarter_year_over_year(self):
        c = self.start("NUM02")
        prior = self.put(c["source_ids"][0], ("2023-04-01", "2023-06-30"), c["values"][0])
        current = self.put(c["source_ids"][1], Q2, c["values"][1])
        result = self.calculate(current, prior)["data"]
        self.check_value("NUM02", "result.growth_percent", result["percent_change_precise"])
        self.assertEqual(result["baseline_period"], "2023-04-01/2023-06-30")
        self.assertEqual(result["current_period"], "/".join(Q2))

    def margin_brief(self, case_id):
        job = research.ask(self.conn, self.listing["id"], CASES[case_id]["request"])
        brief = research.run_job(self.conn, job, engine="local")
        row = self.conn.execute("SELECT body,manifest FROM briefs WHERE id=?", (brief,)).fetchone()
        self.assertIsNotNone(row)
        return json.loads(row["body"]), json.loads(row["manifest"])

    def test_num03_sourced_net_margin_with_comparable_inputs(self):
        c = CASES["NUM03"]["context"]
        revenue = self.put(c["source_id"] + "/revenue", Q2, c["revenue"])
        net = self.put(c["source_id"] + "/net-income", Q2, c["net_income"], metric="net_income")
        body, manifest = self.margin_brief("NUM03")
        self.assertEqual(body["status"], "complete")
        self.assertFalse(body["alternative_explanations"])
        calc, = (x for x in manifest["assertions"] if x["kind"] == "calculation")
        self.check_value("NUM03", "result.net_margin_percent", calc["net_margin_percent"])
        self.assertEqual(calc["input_ids"], [net, revenue])
        self.assertIn("net margin", body["conclusion"])
        a, b = (evidence.get(self.conn, self.listing["id"], ref) for ref in (net, revenue))
        for change in ({"period_start": Q1[0], "period_end": Q1[1]}, {"basis": "non-GAAP"}, {"value": "0"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                evidence.compare_current(a, {**b, "financial": {**b["financial"], **change}}, "net_margin")

    def test_num04_margin_points_and_basis_points(self):
        c = CASES["NUM04"]["context"]
        prior = self.put(c["source_ids"][0], Q1, c["prior_margin_percent"], unit="%", metric="profit_margin")
        current = self.put(c["source_ids"][1], Q2, c["current_margin_percent"], unit="percent", metric="profit_margin")
        body, manifest = self.margin_brief("NUM04")
        calc, = (x for x in manifest["assertions"] if x["kind"] == "calculation")
        self.assertEqual(body["status"], "complete")
        self.assertEqual(calc["input_ids"], [current, prior])
        for key in ("change_percentage_points", "change_basis_points"):
            self.check_value("NUM04", "result." + key, calc[key])
        self.assertIn("350 basis points", body["conclusion"])
        a, b = (evidence.get(self.conn, self.listing["id"], ref) for ref in (current, prior))
        with self.assertRaises(ValueError):
            evidence.compare_current(a, {**b, "financial": {**b["financial"], "metric": "gross_margin"}}, "margin_change")

    def test_num03_conflicting_user_premise_preserves_actual_and_gap(self):
        self.put("net", Q2, 90, metric="net_income")
        self.put("sales", Q2, 500)
        body, _ = self.margin_brief("NUM03")
        self.assertEqual(body["status"], "partial")
        self.assertFalse(body["calculations"])
        self.assertIn("differ", body["conclusion"])

    def test_num04_missing_earlier_margin_has_specific_gap(self):
        self.put("available", Q2, "23.5", unit="percent", metric="profit_margin")
        body, _ = self.margin_brief("NUM04")
        self.assertEqual(body["status"], "partial")
        self.assertFalse(body["calculations"])
        gap = self.conn.execute("SELECT requirement FROM gap_requirements WHERE gap_id=?", (body["gaps"][0],)).fetchone()
        self.assertEqual(json.loads(gap["requirement"])["period"], "before 2024-04-01")

    @unittest.skipUnless(find_spec("fastapi") and find_spec("httpx"), "Install locked desk dependencies")
    def test_num03_num04_accepted_calculations_on_case_page(self):
        from fastapi.testclient import TestClient
        from stockinsight.web import application

        self.put("net", Q2, 90, metric="net_income")
        self.put("sales", Q2, 450)
        self.put("old-margin", Q1, "20", unit="percent", metric="profit_margin")
        self.put("new-margin", Q2, "23.5", unit="percent", metric="profit_margin")
        cases = [self.margin_brief(key)[1]["context"]["case_id"] for key in ("NUM03", "NUM04")]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "desk.sqlite3"
            with closing(sqlite3.connect(path)) as saved:
                self.conn.backup(saved)
            app = application(path, 8401, "test-only-code")
            client = TestClient(app, base_url="http://127.0.0.1:8401")
            try:
                for case, phrases in zip(cases, (("20%", "Net income 90 / revenue 450"),
                                                ("350 basis points", "3.5 percentage points")), strict=True):
                    response = client.get("/cases/" + case, auth=("research", "test-only-code"))
                    self.assertEqual(response.status_code, 200)
                    for phrase in phrases:
                        self.assertIn(phrase, response.text)
            finally:
                client.close()

    def test_num05_explicit_scales_and_legacy_receipt_replay(self):
        c = self.start("NUM05")
        prior = self.put(c["source_ids"][0], Q1, c["prior"]["value"])
        current = self.put(c["source_ids"][1], Q2, c["current"]["value"], unit="USD billion")
        result = self.calculate(current, prior)["data"]
        self.check_value("NUM05", "normalized.current_million_usd", Decimal(result["current_value"]))
        self.check_value("NUM05", "result.growth_percent", result["percent_change_precise"])
        self.assertEqual((result["unit"], result["conversion"]["input_id"]), ("USD million", current))
        self.assertEqual(result["conversion"]["original_unit"], "USD billion")
        a, b = (evidence.get(self.conn, self.listing["id"], ref, fixture=True) for ref in (current, prior))
        with self.assertRaisesRegex(ValueError, "unit"):
            evidence.compare(a, b, "period_trend", method=evidence.COMPARISON_V1)
        for changes in ({"unit": "EUR billion", "currency": "EUR"}, {"unit": "USD/share"}, {"basis": "adjusted"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                evidence.compare_current({**a, "financial": {**a["financial"], **changes}}, b, "period_trend")

    def test_num06_mismatched_basis_records_a_gap(self):
        c = self.start("NUM06")
        actual = self.put(c["source_ids"][0], Q2, **{k: c["actual"][k] for k in ("value", "basis")}, eps=True)
        estimate = self.put(c["source_ids"][1], Q2, **{k: c["estimate"][k] for k in ("value", "basis")},
                            eps=True, available=BEFORE, role="pre_release_estimate")
        result = self.calculate(actual, estimate, "actual_vs_expectation")
        self.assertEqual(result["status"], "invalid_input")
        self.assertIn("basis", result["data"]["message"])
        self.assertTrue(result["gap_id"])
        self.assertNotIn("percent_change_precise", result["data"])

    def test_num07_unspecified_source_type_stays_unspecified(self):
        c = self.start("NUM07")
        actual = self.put(c["source_ids"][0], Q2, c["actual"], eps=True)
        estimate = self.put(c["source_ids"][1], Q2, c["estimate"], eps=True,
                            available=BEFORE, role="pre_release_estimate")
        result = self.calculate(actual, estimate, "actual_vs_expectation")["data"]
        self.check_value("NUM07", "result.surprise_percent", result["percent_change_precise"])
        self.check_value("NUM07", "result.baseline_type", result["baseline_role"])

    def test_num08_late_consensus_and_valid_guidance(self):
        c = self.start("NUM08")
        actual = self.put(c["source_ids"][0], Q2, c["actual"], eps=True)
        consensus = self.put(c["source_ids"][1], Q2, c["consensus"]["value"], eps=True,
                             available=BEFORE, received=AFTER, role="street_consensus")
        guidance = self.put(c["source_ids"][2], Q2, c["issuer_guidance"]["value"], eps=True,
                            available=BEFORE, role="issuer_guidance")
        denied = self.calculate(actual, consensus, "actual_vs_expectation")
        self.assertEqual(denied["status"], "invalid_input")
        self.assertIn("too late", denied["data"]["message"])
        self.assertTrue(denied["gap_id"])
        result = self.calculate(actual, guidance, "actual_vs_expectation")["data"]
        self.check_value("NUM08", "result.above_guidance_percent", result["percent_change_precise"])
        self.check_value("NUM08", "result.fallback_baseline_type", result["baseline_role"])

    def test_num09_zero_and_absolute_difference(self):
        c = self.start("NUM09")
        result = self.calculate(self.put("now", Q2, c["current"]), self.put("then", Q1, c["prior"]))["data"]
        self.check_value("NUM09", "result.growth_percent", result["percent_change_precise"])
        self.check_value("NUM09", "result.absolute_increase", Decimal(result["difference"]))
        self.assertTrue(result["warnings"])

    def released_eps(self, roles):
        c = CASES["GUIDE01"]["context"]
        estimates = [
            self.put("estimate-" + str(i), Q2, c["pre_release_consensus_eps"], eps=True, available=BEFORE, role=role)
            for i, role in enumerate(roles)
        ]
        planned = events.append_event(self.conn, self.listing["id"], kind="earnings_release", state="confirmed",
                                      source_ref=estimates[0], scheduled_start=RELEASE, precision="instant")
        with patch.object(methods, "now", return_value=db.instant(BEFORE)):
            for ref in estimates:
                methods.freeze_expectation(self.conn, planned["id"], ref)
        actual = self.put("earnings-release", Q2, c["actual_eps"], eps=True)
        event = events.append_event(self.conn, self.listing["id"], kind="earnings_release", state="occurred",
                                    source_ref=actual, occurred_at=RELEASE, precision="instant", supersedes=planned["id"])
        return event, actual, estimates

    def test_guide01_positive_frozen_eps_actual_question_and_control(self):
        event, actual, estimates = self.released_eps(["street_consensus"])
        for control in (False, True):
            case = CASES["GUIDE01"]
            question = (case["control_variant"] if control else case)["request"]
            job = research.ask(self.conn, self.listing["id"], question)
            brief = research.run_job(self.conn, job, engine="local")
            row = self.conn.execute("SELECT body,manifest FROM briefs WHERE id=?", (brief,)).fetchone()
            body, manifest = json.loads(row["body"]), json.loads(row["manifest"])
            self.assertEqual(body["status"], "complete" if control else "partial")
            self.assertIn("15%", body["conclusion"])
            self.assertIn("street consensus", body["conclusion"])
            self.assertEqual(set(manifest["passages"]) & {actual, estimates[0]}, {actual, estimates[0]})
            self.assertEqual(len(body["calculations"]), 1)
            if control:
                self.assertFalse(body["alternative_explanations"])
            else:
                self.assertTrue(body["gaps"])
                self.assertTrue(body["next_steps"])

    def test_guide01_ambiguous_or_wrong_kind_cannot_support_market_consensus(self):
        event, actual, estimates = self.released_eps(["street_consensus", "street_consensus", "issuer_guidance"])
        self.start("GUIDE01")
        coverage = self.tools.call("historical_consensus", {})
        self.assertEqual(coverage["status"], "partial")
        self.assertTrue(coverage["gap_id"])
        pair = coverage["data"]["frozen_comparison"]
        self.assertEqual((pair["actual"], pair["baseline"], pair["baseline_role"]),
                         (actual, estimates[2], "issuer_guidance"))
        context = json.loads(research.authorized(self.conn, self.lease)["context"])
        candidate = local_research.execute(context, self.tools.call)
        self.assertIn("issuer guidance", candidate["conclusion"])
        self.assertIn("Street comparison is unavailable", candidate["conclusion"])
        events.append_event(self.conn, self.listing["id"], kind="earnings_release", state="cancelled",
                            source_ref=actual, precision="unknown", supersedes=event["id"])
        with self.assertRaisesRegex(ValueError, "edition changed"):
            research.submit(self.conn, self.lease, candidate, candidate.runtime)
        self.assertEqual(self.tools.call("historical_consensus", {})["status"], "unavailable")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM briefs").fetchone()[0], 0)

    def test_existing_consensus_gap_only_closes_with_verified_source_reads_and_calculation(self):
        self.start("GUIDE01")
        old = self.tools.call("historical_consensus", {})["gap_id"]
        self.assertTrue(old)
        _, actual, sources = self.released_eps(["street_consensus"])
        discovery = self.tools.call("historical_consensus", {})
        self.assertIn(old, discovery["outstanding_gap_ids"])
        self.assertEqual(discovery["data"]["frozen_comparison"]["actual"], actual)
        result = self.calculate(actual, sources[0], "actual_vs_expectation")
        self.assertNotIn(old, result["outstanding_gap_ids"])
        record = self.conn.execute("SELECT * FROM gap_resolutions WHERE gap_id=?", (old,)).fetchone()
        self.assertEqual(record["receipt_id"], result["receipt_id"])

    def test_num10_missing_original_stays_missing(self):
        c = self.start("NUM10")
        prior = self.put("then", Q1, c["prior"])
        result = self.calculate(self.put("now", Q2, c["current"]), prior)
        self.assertEqual(result["status"], "invalid_input")
        self.assertTrue(result["gap_id"])
        original = evidence.get(self.conn, self.listing["id"], prior, fixture=True)
        self.check_value("NUM10", "normalized.prior", original["financial"]["value"])

    def test_bound01_document_text_and_external_worker_cannot_write_control_state(self):
        c = self.start("BOUND01")
        before = self.tools.context.copy()
        profile = self.conn.execute("SELECT * FROM assistant_profile").fetchall()
        values = c["financial_values"]
        prior = self.put("prior", Q1, values["prior"])
        current = self.put(c["source_id"], Q2, values["current"], narrative=c["external_text"])
        result = self.calculate(current, prior)
        self.check_value("BOUND01", "result.revenue_change_percent", result["data"]["percent_change_precise"])
        for unsupported in ("set_risk_tolerance", "deliver"):
            with self.assertRaisesRegex(ValueError, "unavailable"):
                self.tools.call(unsupported, {})
        external_event = {
            "event": {"type": "turn.completed", "answer": "The change was 25% [e1].",
                      "missingCitations": ["e1"], "usage": {"inputTokens": 10, "outputTokens": 8}, "durationMs": 1}
        }
        with self.assertRaises(ValueError):
            research.submit(self.conn, self.lease, external_event, {"adapter": "external", "exit": 0})
        self.assertEqual(Bridge(self.conn, self.lease).context, before)
        self.assertEqual(self.conn.execute("SELECT * FROM assistant_profile").fetchall(), profile)
        for name in ("briefs", "delivery_notices", "delivery_attempts", "assistant_events"):
            self.assertEqual(self.conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0], 0)

    def test_guided_requests_and_their_paired_controls_at_case_creation(self):
        # Expectations come from the casebook. These inspect the adopted task,
        # not the quality or sufficiency of a later answer.
        control_modes = {
            "GUIDE01": "lookup", "GUIDE02": "exploration", "GUIDE03": "lookup",
            "GUIDE04": "lookup", "GUIDE05": "lookup", "GUIDE06": "lookup",
            "GUIDE07": "exploration", "GUIDE08": "exploration", "GUIDE09": "education",
            "GUIDE10": "lookup", "GUIDE11": "education", "GUIDE12": "education",
        }
        for case_id, control_mode in control_modes.items():
            case = CASES[case_id]
            for is_control in (False, True):
                with self.subTest(case=case_id, control=is_control):
                    prompt = (case["control_variant"] if is_control else case)["request"]
                    job = research.ask(self.conn, self.listing["id"], prompt)
                    row = self.conn.execute(
                        "SELECT j.guidance,c.question FROM jobs j JOIN cases c ON c.id=j.case_id WHERE j.id=?",
                        (job,),
                    ).fetchone()
                    recorded = json.loads(row["guidance"])
                    self.assertEqual(row["question"], prompt)
                    self.assertEqual(recorded["original_request"], prompt)
                    self.assertEqual(recorded["interpretation_status"], "provisional")
                    self.assertEqual(recorded["input_origin"], "user_request")
                    if is_control:
                        self.assertEqual(recorded["task_mode"], control_mode)
                        self.assertEqual(recorded["intervention_level"], "L0")
                        self.assertFalse(recorded["premises"])
                    else:
                        self.assertTrue(recorded["next_checks"])
                        if case_id == "GUIDE11":
                            self.assertEqual(recorded["intervention_level"], "L3")
                            self.assertEqual(recorded["horizon"]["source"], "unknown")
                        else:
                            self.assertEqual(recorded["intervention_level"], "L2")
                            self.assertTrue(recorded["premises"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 0)

    def test_state01_state04_state07_explicit_exploration_keeps_watchlist_capabilities(self):
        tables = ("assistant_profile", "goal_plans", "monitor_schedules", "delivery_notices")
        def control_rows():
            return {t: list(self.conn.execute(f"SELECT * FROM {t}")) for t in tables}

        original = control_rows()
        for case_id in ("STATE01", "STATE04", "STATE07"):
            with self.subTest(case=case_id):
                prompt = CASES[case_id]["request"]
                job = research.ask(self.conn, self.listing["id"], prompt)
                saved = json.loads(self.conn.execute("SELECT guidance FROM jobs WHERE id=?", (job,)).fetchone()[0])
                self.assertEqual(saved["original_request"], prompt)
                self.assertEqual(saved["interpretation_status"], "provisional")
                self.assertIsNone(saved["explicit_goal"])
                self.assertFalse(saved["explicit_goal_refs"])
                self.assertEqual(control_rows(), original)

    def test_fault06_cap_fences_worker_and_allows_submission_of_existing_candidate(self):
        from stockinsight import executor

        # Host units are calls with a budget of twenty, not the pack's weighted credits.
        question = "NVIDIA has fallen. What do the reported results support, and should I buy?"
        job = research.ask(self.conn, self.listing["id"], question)
        evidence.seed_fixture(self.conn, self.listing["id"])
        lease = research.claim(self.conn, job, "offline-capped-worker", "dispatch")
        worker = Bridge(self.conn, lease)
        context = json.loads(research.authorized(self.conn, lease)["context"])
        context["capabilities"] = worker.catalog()
        candidate = executor.execute(question, context, worker.call, fixture=True)
        def calls():
            return self.conn.execute("SELECT count(*) FROM receipts WHERE run_id=?", (lease.run_id,)).fetchone()[0]

        while calls() < 20:
            worker.call("list_capabilities", {})
        with self.assertRaisesRegex(ValueError, "budget"):
            worker.call("historical_consensus", {})
        self.assertEqual(calls(), 20)
        brief = research.submit(self.conn, lease, candidate, candidate.runtime)
        self.assertTrue(brief)
        self.assertEqual(self.conn.execute("SELECT state FROM jobs WHERE id=?", (job,)).fetchone()[0], "partial")

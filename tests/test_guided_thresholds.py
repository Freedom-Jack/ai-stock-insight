import json
import unittest

from stockinsight import assistant, db, events, evidence, goal_threshold, goals, proactive
from stockinsight.web import TEMPLATES
from tests.test_guided_operations import CASES
from tests.test_insight_evidence import workspace


WHEN = db.instant("2024-08-28T21:00:00Z")
EARLIER = db.instant("2024-08-26T20:00:00Z")
LATER = db.instant("2024-08-29T21:00:00Z")
GROWTH = "当季度GAAP收入环比增长超过20%时提醒"
CUT = "Alert when quarterly issuer revenue guidance revision <= -10%"
PERIODS = [("Q1 FY25", "2024-01-29", "2024-04-28"), ("Q2 FY25", "2024-04-29", "2024-07-28"),
           ("Q3 FY25", "2024-07-29", "2024-10-27")]


class FinancialAlertContracts(unittest.TestCase):
    def desk(self, goal, at=EARLIER):
        conn, listings = workspace(fixture=True)
        self.addCleanup(conn.close)
        listing = listings["NVDA"]
        goals.save(conn, {"scope": "listing:" + listing["id"], "key": "adopt-rule", "objective": goal,
                          "cadence": "sunday", "clock": "23:50"}, at=at)
        assistant.configure(conn)
        return conn, listing

    def capture(self, conn, listing, period, amount, stamp, *, role="actual", basis="US GAAP",
                received=None, url=None, duration="standalone_quarter", origin="issuer", quote=None):
        fact = {**evidence.revenue("CIK" + listing["cik"], *PERIODS[period], str(amount)),
                "role": role, "basis": basis, "duration": duration}
        text = quote or f"{role} revenue {PERIODS[period][0]}: {amount} USD million"
        rows = [("/cells/revenue", text, stamp, fact)]
        raw = json.dumps(rows).encode()
        with db.write(conn) as seq:
            doc = evidence._save(conn, seq, listing["id"], origin, url or f"fixture:threshold/{period}/{stamp}",
                                 "Financial disclosure", evidence._stage(conn, "projection", raw), rows,
                                 received or stamp, published=stamp, precision="instant", retention="projection", fixture=True)
        return conn.execute("SELECT id FROM evidence_passages WHERE document_id=?", (doc,)).fetchone()[0]

    def event(self, conn, listing, passage, stamp, *, prior=None, kind="earnings_release"):
        return events.append_event(conn, listing["id"], kind=kind, state="occurred", source_ref=passage,
                                   precision="day", occurred_at=stamp[:10], supersedes=prior)

    def result(self, conn, event, stamp):
        for _ in range(3):
            proactive.tick(conn, at=stamp)
        row = conn.execute("""SELECT d.body,d.runtime,g.notice_id,n.report_path FROM goal_dispatch d
                JOIN goal_relevance r ON r.id=d.decision_id LEFT JOIN goal_report_delivery g ON g.report_id=d.id
                LEFT JOIN delivery_notices n ON n.id=g.notice_id
                WHERE r.event_version_id=? AND d.state='complete' AND d.kind='event'""", (event["id"],)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(json.loads(row["runtime"])["mode"], "local_source_tools")
        self.assertEqual(conn.execute("SELECT count(*) FROM assistant_jobs").fetchone()[0], 0)
        return json.loads(row["body"]), row["notice_id"], row["report_path"]

    def test_alert01_growth_exact_inputs_case_queue_and_revision(self):
        ctx = CASES["ALERT01"]["context"]
        conn, listing = self.desk(GROWTH)
        old = self.capture(conn, listing, 0, ctx["prior"], EARLIER)
        new = self.capture(conn, listing, 1, ctx["current"], WHEN)
        initial = self.event(conn, listing, new, WHEN)
        body, notice, link = self.result(conn, initial, WHEN)
        self.assertEqual(body["threshold"]["operator"], ctx["rule"]["operator"])
        self.assertEqual(float(body["calculations"][0]["percent_change"]), 25)
        self.assertEqual(body["calculations"][0]["input_ids"], [new, old])
        self.assertEqual([p["id"] for p in body["citations"]], [new, old])
        self.assertTrue(body["threshold"]["matched"])
        self.assertTrue(notice and link)
        self.assertEqual(conn.execute("SELECT count(*) FROM goal_report_delivery").fetchone()[0], 1)
        self.assertIn("25%", conn.execute("SELECT message FROM delivery_notices WHERE id=?", (notice,)).fetchone()[0])
        report = goals.report(conn, link.rsplit("/", 1)[-1])
        template = TEMPLATES.env.get_template("goal_report.html")
        rendered = template.render(report=report, token=lambda: "")
        self.assertIn("Observed through", rendered)
        self.assertIn(body["citations"][0]["version_hash"], rendered)
        # An on-demand pre-threshold edition remains renderable without a rule.
        legacy = {**report, "body": {k: v for k, v in body.items() if k != "threshold"}}
        self.assertNotIn("Observed through", template.render(report=legacy, token=lambda: ""))
        correction = self.capture(conn, listing, 1, 144, LATER)
        updated = self.event(conn, listing, correction, LATER, prior=initial["id"])
        revised, corrected_notice, _ = self.result(conn, updated, LATER)
        self.assertFalse(revised["threshold"]["matched"])
        self.assertTrue(revised["threshold"]["revises_alert"])
        self.assertIn("Correction", revised["summary"])
        self.assertTrue(corrected_notice)
        self.assertNotEqual(notice, corrected_notice)

    def test_alert01_no_queue_for_exact_boundary_or_unverified_comparison(self):
        for name, value, basis, received, duration, matched in [
                ("boundary", 120, "US GAAP", None, "standalone_quarter", False),
                ("no_prior", None, "US GAAP", None, "standalone_quarter", None),
                ("incompatible", 100, "adjusted", None, "standalone_quarter", None),
                ("late", 100, "US GAAP", LATER, "standalone_quarter", None),
                ("year_to_date", 100, "US GAAP", None, "year_to_date", None)]:
            with self.subTest(name=name):
                conn, listing = self.desk("Alert when quarterly GAAP revenue growth QoQ > 20%")
                if value is not None:
                    self.capture(conn, listing, 0, value, EARLIER, basis=basis, received=received, duration=duration)
                ref = self.capture(conn, listing, 1, 144, WHEN)
                body, notice, _ = self.result(conn, self.event(conn, listing, ref, WHEN), WHEN)
                self.assertIs(body["threshold"]["matched"], matched)
                self.assertEqual(bool(body["gaps"]), matched is None)
                self.assertIsNone(notice)

    def test_alert02_dated_same_target_guidance_cut_and_inclusive_boundary(self):
        ctx = CASES["ALERT02"]["context"]
        for final, baseline_role, period, expected in [
                (ctx["new_guidance"], "issuer_guidance", 2, True), (180, "issuer_guidance", 2, True),
                (181, "issuer_guidance", 2, False), (160, "model_estimate", 2, None),
                (160, "issuer_guidance", 1, None)]:
            with self.subTest(final=final, role=baseline_role, period=period):
                conn, listing = self.desk(CUT)
                old = self.capture(conn, listing, period, ctx["old_guidance"], EARLIER, role=baseline_role)
                predecessor = self.event(conn, listing, old, EARLIER, kind="guidance_revision")
                new = self.capture(conn, listing, 2, final, WHEN, role="issuer_guidance")
                event = self.event(conn, listing, new, WHEN, kind="guidance_revision", prior=predecessor["id"])
                body, notice, _ = self.result(conn, event, WHEN)
                self.assertIs(body["threshold"]["matched"], expected)
                self.assertEqual(bool(notice), expected is True)
                if expected is True:
                    calc = body["calculations"][0]
                    self.assertEqual(calc["input_ids"], [new, old])
                    self.assertEqual(float(calc["percent_change"]), (final - ctx["old_guidance"]) / 2)
                    self.assertEqual(len(body["citations"]), 2)
                    self.assertTrue(body["next_observations"])
                    self.assertEqual(conn.execute("SELECT count(*) FROM goal_report_delivery").fetchone()[0], 1)

    def test_bilingual_topics_and_ambiguous_adoption(self):
        event = {"kind": "policy_update", "text": "Federal Reserve monetary policy",
                 "state": "occurred", "occurred_at": WHEN[:10], "scheduled_start": None, "supersedes": None}
        self.assertEqual(proactive._decision({"objective": "只看财报"}, event, WHEN)[0], "suppress")
        self.assertEqual(proactive._decision({"objective": "只看财报"}, {**event, "kind": "financial_filing", "text": "123"}, WHEN)[0], "investigate")
        self.assertEqual(proactive._decision({"objective": "Monitor earnings"}, {**event, "kind": "issuer_announcement", "text": "财报及指引"}, WHEN)[0], "investigate")
        self.assertEqual(proactive._decision({"objective": "Monitor important developments"}, event, WHEN)[0], "investigate")
        self.assertEqual(proactive._decision({"objective": "Alert when revenue grows 20%"}, event, WHEN)[0], "suppress")
        self.assertEqual(goal_threshold.rule("当发行人季度收入指引下修至少10%时提醒"), goal_threshold.rule(CUT))
        self.assertTrue(goal_threshold.ambiguous(CASES["ALERT01"]["request"]))
        conn, listing = self.desk("只看财报")
        ref = self.capture(conn, listing, 1, 100, WHEN)
        earnings = self.event(conn, listing, ref, WHEN, kind="financial_filing")
        raw = b"Federal Reserve monetary policy"
        with db.write(conn) as seq:
            doc = evidence._save(conn, seq, listing["id"], "fed_calendar", "fixture:policy", "Federal Reserve",
                                 evidence._stage(conn, "projection", raw), [("/title", raw.decode(), WHEN, None)],
                                 WHEN, published=WHEN, precision="instant", retention="projection", fixture=True)
        policy_ref = conn.execute("SELECT id FROM evidence_passages WHERE document_id=?", (doc,)).fetchone()[0]
        policy = self.event(conn, listing, policy_ref, WHEN, kind="monetary_policy")
        proactive.tick(conn, at=WHEN)
        decisions = dict(conn.execute("SELECT event_version_id,decision FROM goal_relevance"))
        self.assertEqual(decisions, {earnings["id"]: "investigate", policy["id"]: "suppress"})
        with self.assertRaises(ValueError):
            goals.save(conn, {"scope": "listing:" + listing["id"], "key": "bad", "objective": "啊啊啊啊"})

    def test_conflicting_or_uncorroborated_operands_suppress_alert(self):
        for control in ("conflicting", "rumor"):
            with self.subTest(control=control):
                conn, listing = self.desk(GROWTH)
                self.capture(conn, listing, 0, 100, EARLIER)
                if control == "conflicting":
                    self.capture(conn, listing, 0, 130, EARLIER, url="fixture:second-disclosure")
                ref = self.capture(conn, listing, 1, 150, WHEN, origin="rumor" if control == "rumor" else "issuer")
                body, notice, _ = self.result(conn, self.event(conn, listing, ref, WHEN), WHEN)
                self.assertIsNone(body["threshold"]["matched"])
                self.assertEqual(body["status"], "partial")
                self.assertIsNone(notice)

    def test_guidance_range_requires_an_explicit_comparison_basis(self):
        conn, listing = self.desk(CUT)
        old = self.capture(conn, listing, 2, 200, EARLIER, role="issuer_guidance")
        predecessor = self.event(conn, listing, old, EARLIER, kind="guidance_revision")
        ref = self.capture(conn, listing, 2, 160, WHEN, role="issuer_guidance",
                           quote="Revenue is expected to be $160 million, plus or minus 2%.")
        event = self.event(conn, listing, ref, WHEN, kind="guidance_revision", prior=predecessor["id"])
        body, notice, _ = self.result(conn, event, WHEN)
        self.assertIsNone(body["threshold"]["matched"])
        self.assertIn("range", body["gaps"][0])
        self.assertIsNone(notice)

    def test_public_earnings_history_qoq_threshold(self):
        from tests.test_guided_earnings_replay import PACKET, available, project, revenue_row

        expected = {"NVDA-FY23-Q2": (-19.11197, False), "NVDA-FY23-Q3": (-11.53043, False),
                    "NVDA-FY25-Q2": (15.34327, True)}
        for case in json.loads(PACKET.read_text("utf-8"))["cases"]:
            with self.subTest(case=case["id"]):
                prior, release = case["prior_release"], case["release"]
                stamp = available(release)
                conn, listing = self.desk("Alert when quarterly GAAP revenue growth QoQ > 10%",
                                          at=proactive._shift(stamp, days=-2))
                old, = project(conn, listing["id"], prior, [revenue_row(case["prior_label"], case["prior_period"], prior["revenue_cell"])])
                new, = project(conn, listing["id"], release, [revenue_row(case["label"], case["period"], release["revenue_cell"])])
                event = self.event(conn, listing, new, db.instant(release["sec_accepted"]))
                body, notice, _ = self.result(conn, event, stamp)
                calc = body["calculations"][0]
                self.assertEqual(calc["input_ids"], [new, old])
                amount, hit = expected[case["id"]]
                self.assertAlmostEqual(float(calc["percent_change"]), amount, places=3)
                self.assertIs(body["threshold"]["matched"], hit)
                self.assertEqual(bool(notice), hit)

"""Point-in-time public earnings projections. All writes are to transient fixture desks."""

import json
import re
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

from stockinsight import assistant, db, events, evidence, goals, local_research, memory, methods, proactive, research, universe
from stockinsight.bridge import Bridge
from stockinsight import issuer_news, monitor, workspace


PACKET = Path(__file__).resolve().parents[1] / "examples/guided-research/nvda-earnings.json"
# Independent check against the revenue rows, quarterly outlooks and arithmetic.
# Columns: reported USD millions, change vs prior quarter, change vs outlook midpoint, range position.
ORACLE = {
    "NVDA-FY23-Q2": (6704, -1584, -1396, "below"),
    "NVDA-FY23-Q3": (5931, -773, 31, "inside"),
    "NVDA-FY25-Q2": (30040, 3996, 2040, "above"),
}
WORKER = "historical-eval-only-owner"
OBJECTIVE = "Prepare for quarterly earnings and review reported revenue against issuer guidance."
ASSOCIATION_CONTROLS = ("qualified", "wrong_period", "late_freeze", "ambiguous")


def available(source):
    # Sources are retained at civil-date precision. All replay decisions are after the US release day.
    next_day = date.fromisoformat(source["date"]) + timedelta(days=1)
    return db.instant(f"{next_day}T12:00:00Z")


def project(conn, issuer, source, passages):
    rights = source.get("rights")
    evidence.require_source_use(rights, "use_in_ai_eval")
    if "sec_accepted" in source:
        assert source["sec_accepted"][:10] == source["date"]
        assert db.instant(source["sec_accepted"]) < available(source)
    rows = [(location, text, available(source), fact) for location, text, fact in passages]
    raw = json.dumps([source["url"], source["date"], rows], ensure_ascii=False).encode()
    staged = evidence._stage(conn, "projection", raw, rights=rights, for_eval=True)
    with db.write(conn) as seq:
        doc = evidence._save(
            conn, seq, issuer, "historical_filing", source["url"], source["url"].rsplit("/", 1)[-1] or "Issuer update",
            staged, rows, available(source), published=source["date"], precision="day",
            retention="projection", fixture=True, rights=rights, for_eval=True,
        )
    return [conn.execute("SELECT id FROM evidence_passages WHERE document_id=? AND locator=?", (doc, r[0])).fetchone()[0]
            for r in rows]


def revenue_row(label, period, cell):
    value = cell.removeprefix("$").replace(",", "")
    return f"GAAP summary / Revenue ($ millions) / {label}", cell, evidence.revenue("CIK0001045810", label, *period, value)


def observe_alternate_headline(conn, issuer, newsroom, actual_ref, at):
    """Same final disclosure, headlines arrive after the accepted financial edition."""
    rights = newsroom["rights"]
    evidence.require_source_use(rights, "use_in_ai_eval")
    stamp = format_datetime(datetime.fromisoformat(newsroom["wire_release_time"]))
    xml = (f"<rss><channel><title>Press Release - NVIDIA Newsroom</title><item><title>{newsroom['title']}</title>"
           f"<link>{newsroom['url']}</link><pubDate>{stamp}</pubDate></item></channel></rss>").encode()
    rows = issuer_news.rows(xml, at)
    staged = evidence._stage(conn, "rss_metadata_and_hash", xml, rights=rights, for_eval=True)
    with db.write(conn) as seq:
        doc = evidence._save(
            conn, seq, issuer, "issuer_news", "https://nvidianews.nvidia.com/cats/press_release.xml",
            "Issuer press releases", staged, rows, at, published=None, precision="feed metadata",
            retention="rss_metadata_and_hash", fixture=True, rights=rights, for_eval=True,
        )
    def counts():
        return tuple(conn.execute("SELECT (SELECT count(*) FROM assistant_jobs),"
                                  "(SELECT count(*) FROM event_versions), (SELECT count(*) FROM delivery_notices)").fetchone())

    before = counts()
    listing = universe.instrument(conn, issuer)
    monitor._observe(conn, listing, "issuer_news", doc)
    for _ in range(8):
        if not proactive.tick(conn, at=at):
            break
    jobs, events_added, notices = [end-start for start, end in zip(before, counts())]
    headline = conn.execute("SELECT id FROM evidence_passages WHERE document_id=?", (doc,)).fetchone()[0]
    association = conn.execute(
        """SELECT judgment FROM source_comparisons WHERE left_ref IN (?,?) AND right_ref IN (?,?)
           AND left_ref<>right_ref""", (actual_ref, headline, actual_ref, headline),
    ).fetchone()
    return {"expected_additional_jobs": 0, "observed_additional_jobs": jobs,
            "additional_event_versions": events_added, "additional_notices": notices,
            "source_relationship": association[0] if association else None}


def dispatch(conn, version, at):
    # Normal dispatch may first consume an independent recurring deadline.
    for _ in range(12):
        proactive.tick(conn, at=at)
        job = conn.execute(
            """SELECT j.* FROM assistant_jobs j JOIN method_reports m ON m.id=j.method_id
               WHERE m.event_version_id=? AND j.state='pending'""", (version,)
        ).fetchone()
        if job:
            return job
    raise AssertionError(f"No pending assistant job for {version}")


def accept(conn, job, refs, *comparisons):
    info = assistant.claim(conn, job, WORKER)
    for ref in refs:
        assistant.read(conn, job, WORKER, ref)
    assert info["event_passage"] in refs
    return submit_review(conn, job, refs, comparisons)


def submit_review(conn, job, refs, comparisons):
    return assistant.accept(
        conn, job, WORKER, refs, [c["receipt"] for c in comparisons],
        "The issuer's figures can inform the revenue comparison within the reported periods.",
        "The market may have anticipated a different amount from the issuer's outlook.",
        "Check a dated same-basis consensus and the next segment disclosure.",
    )


def local_question(conn, issuer, question, cutoff):
    job = research.ask(conn, issuer, question, cutoff=cutoff)
    return local_result(conn, job)


def local_result(conn, job):
    lease = research.claim(conn, job, WORKER, db.uid("run"))
    bridge = Bridge(conn, lease)
    bridge.financial_documents = True
    context = dict(bridge.context, capabilities=bridge.catalog())
    result = local_research.execute(context, bridge.call)
    brief = research.submit(conn, lease, result, result.runtime)
    assert brief, result
    return brief, json.loads(conn.execute("SELECT body FROM briefs WHERE id=?", (brief,)).fetchone()[0])


class EarningsReplay(unittest.TestCase):
    def test_registered_issuer_observer_links_only_qualified_preparations(self):
        for control in ASSOCIATION_CONTROLS:
            with self.subTest(control=control):
                self.run_observer_control(control)

    def run_observer_control(self, control):
        cases = {c["id"]: c for c in json.loads(PACKET.read_text(encoding="utf-8"))["cases"]}
        case = cases["NVDA-FY25-Q2"]
        newsroom = json.loads(PACKET.with_name("nvidia-newsroom-gaap-rows.json").read_text(encoding="utf-8"))[case["id"]]
        with tempfile.TemporaryDirectory() as directory, closing(db.connect(Path(directory) / "monitor.sqlite3", fixture=True)) as conn:
            universe.import_snapshot(conn, b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD", complete=True)
            listing, = goals.listings(conn, "watchlist")
            issuer = listing["id"]
            calendar = case["calendar"]
            prep_clock, review_clock = available(calendar), available(case["release"])
            calendar_ref, = project(conn, issuer, calendar, [(calendar["locator"], calendar["excerpt"], None)])
            goals.save(conn, {"key": "earnings", "objective": OBJECTIVE, "cadence": "sunday", "clock": "23:50"}, at=prep_clock)
            assistant.configure(conn, "Historical issuer observer")

            # The mismatched control supplies a genuine, earlier issuer outlook for another reporting period.
            outlook_case = cases["NVDA-FY23-Q3"] if control == "wrong_period" else case
            prior = outlook_case["prior_release"]
            midpoint = Decimal(re.search(r"\$([.\d]+) billion", prior["outlook"]).group(1)) * 1000
            typed = evidence.revenue("CIK0001045810", outlook_case["label"], *outlook_case["period"], str(int(midpoint)))
            outlook, = project(conn, issuer, prior, [("Outlook / revenue", prior["outlook"], {**typed, "role": "issuer_guidance"})])
            confirmed = []
            # Two independently entered same-day preparations reproduce ambiguity without altering the source text.
            timezones = [None, "America/Los_Angeles"] if control == "ambiguous" else ["America/Los_Angeles"]
            for zone in timezones:
                event = events.append_event(conn, issuer, kind="earnings_release", state="confirmed", precision="day",
                                            scheduled_start=case["release"]["date"], source_ref=calendar_ref, source_timezone=zone)
                freeze_time = db.now() if control == "late_freeze" else prep_clock
                with patch.object(methods, "now", return_value=freeze_time):
                    methods.freeze_expectation(conn, event["id"], outlook)
                confirmed.append(event)

            if control == "qualified":
                preview = dispatch(conn, confirmed[0]["id"], prep_clock)
                accept(conn, preview["id"], [calendar_ref, outlook])
            rights = newsroom["rights"]
            evidence.require_source_use(rights, "use_in_ai_eval")
            raw = (newsroom["title"] + "<table>" + "".join(newsroom["rows"]) + "</table>").encode()
            cells = evidence._issuer_rows(raw, review_clock)
            staged = evidence._stage(conn, "projection", raw, rights=rights, for_eval=True)
            with db.write(conn) as seq:
                doc = evidence._save(conn, seq, issuer, "issuer", newsroom["url"], newsroom["title"], staged, cells,
                                     review_clock, published=case["release"]["date"], precision="day",
                                     retention="projection", fixture=True, rights=rights, for_eval=True)
            # The registered observer receives the document only, without any candidate ID or supersedes override.
            monitor._observe(conn, universe.instrument(conn, issuer), "issuer", doc)
            monitor._observe(conn, universe.instrument(conn, issuer), "issuer", doc)
            occurred, = conn.execute("SELECT * FROM event_versions WHERE instrument_id=? AND state='occurred'", (issuer,))
            actual = evidence.get(conn, issuer, occurred["source_ref"], review_clock, fixture=True)
            self.assertEqual((actual["source_url"], actual["financial"]["period_label"], actual["financial"]["value"]),
                             (newsroom["url"], "Q2 FY25", "30040"))
            same_case_review = None
            if control == "qualified":
                self.assertEqual((occurred["supersedes"], occurred["event_id"]), (confirmed[0]["id"], confirmed[0]["event_id"]))
                job = dispatch(conn, occurred["id"], review_clock)
                same_case_review = preview["case_id"] == job["case_id"]
                self.assertTrue(same_case_review)
                body = methods.export(conn, job["method_id"])["body"]
                comparison, = [c for c in body["calculations"] if c["kind"] == "actual_vs_expectation"]
                self.assertEqual(comparison["source_passage_ids"], [actual["id"], outlook])
                self.assertEqual((int(comparison["difference"]), comparison["issuer_range"]["position"]), (2040, "above"))
            else:
                self.assertIsNone(occurred["supersedes"])
                self.assertNotIn(occurred["event_id"], [c["event_id"] for c in confirmed])
            return {"control": control, "prepared_editions": len(confirmed), "actual_value_usd_million": int(actual["financial"]["value"]),
                    "qualified_link": occurred["supersedes"] is not None, "reported_earnings_observations_after_retry": 1,
                    "same_case_review": same_case_review}

    def test_historical_releases_with_normal_and_late_controls(self):
        packet = json.loads(PACKET.read_text(encoding="utf-8"))
        self.assertEqual({case["id"] for case in packet["cases"]}, set(ORACLE))
        for case in packet["cases"]:
            with self.subTest(event=case["id"]):
                self.run_case(case, packet["off_topic_control"])

    def run_case(self, case, negative):
        with tempfile.TemporaryDirectory() as directory:
            with closing(db.connect(Path(directory) / "replay.sqlite3", fixture=True)) as conn:
                return self.exercise(conn, case, negative)

    def exercise(self, conn, case, negative):
        universe.import_snapshot(conn, b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD", complete=True)
        issuer = goals.listings(conn, "watchlist")[0]["id"]
        prior, calendar, release = (case[key] for key in ("prior_release", "calendar", "release"))
        prep_clock, review_clock = available(calendar), available(release)
        # Cross-check the SEC cells against a separately fetched issuer HTML table,
        # including the extra blank formatting columns in the two 2022 releases.
        originals = PACKET.with_name("nvidia-newsroom-gaap-rows.json")
        newsroom = json.loads(originals.read_text(encoding="utf-8"))[case["id"]]
        evidence.require_source_use(newsroom.get("rights"), "use_in_ai_eval")
        table = "<table>" + "".join(newsroom["rows"]) + "</table>"
        parser = evidence._Tables()
        parser.feed(table)
        parser.close()
        headers, labels, revenue = [[cell for cell in row if cell] for row in parser.tables[0]]
        self.assertEqual(headers, ["GAAP"])
        self.assertIn("millions", labels[0])
        self.assertEqual(labels[1:3], [case["label"], case["prior_label"]])
        self.assertEqual(revenue[:3], ["Revenue", release["revenue_cell"], prior["revenue_cell"]])
        if case["id"] == "NVDA-FY25-Q2":
            # This is the issuer/calendar explicitly supported by the live document adapter.
            fragment = (newsroom["title"] + table).encode()
            parsed = evidence._issuer_rows(fragment, review_clock)
            self.assertEqual([entry[3]["value"] for entry in parsed],
                             [cell[1:].replace(",", "") for cell in revenue[1:3]])
        goals.save(conn, {"key": "earnings", "objective": OBJECTIVE, "cadence": "sunday", "clock": "23:50"}, at=prep_clock)
        assistant.configure(conn, "Historical replay · dated quarterly earnings")

        midpoint, width = re.search(r"\$([.\d]+) billion, plus or minus (\d+)%", prior["outlook"]).groups()
        guidance = evidence.revenue("CIK0001045810", case["label"], *case["period"], str(int(Decimal(midpoint) * 1000)))
        guidance["role"] = "issuer_guidance"
        prior_id, outlook = project(conn, issuer, prior, [
            revenue_row(case["prior_label"], case["prior_period"], prior["revenue_cell"]),
            ("Outlook / next quarter / revenue", prior["outlook"], guidance),
        ])
        calendar_rows = [(calendar["locator"], calendar["excerpt"], None)]
        if "schedule_excerpt" in calendar:
            calendar_rows.append(("Schedule of final disclosure", calendar["schedule_excerpt"], None))
        calendar_refs = project(conn, issuer, calendar, calendar_rows)
        planned = events.append_event(
            conn, issuer, kind="earnings_release", state="confirmed", precision="day", source_ref=calendar_refs[-1],
            scheduled_start=release["date"], source_timezone="America/Los_Angeles",
        )
        # Explicitly simulate an operator freeze on the preview clock, confined to this fixture.
        # Commit rows keep the real execution clock. Document receipts are explicitly simulated
        # next-day observations. The later late-capture control uses the real clock.
        with patch.object(methods, "now", return_value=prep_clock):
            estimate = methods.freeze_expectation(conn, planned["id"], outlook)
        preview_job = dispatch(conn, planned["id"], prep_clock)
        preview = methods.export(conn, preview_job["method_id"])
        self.assertEqual(preview["method"], "earnings_preparation.v1")
        self.assertFalse(preview["body"]["calculations"])
        first = accept(conn, preview_job["id"], [*calendar_refs, outlook])
        self.assertFalse(first["calculations"])
        if "schedule_excerpt" in calendar:
            self.assertIn("Preliminary", first["citations"][0]["text"])

        suppressed_control = None
        if case["id"] == "NVDA-FY25-Q2":
            ref, = project(conn, issuer, negative, [(negative["locator"], negative["excerpt"], None)])
            unrelated = events.append_event(
                conn, issuer, kind="product_update", state="occurred", precision="day",
                source_ref=ref, occurred_at=negative["date"],
            )
            proactive.tick(conn, at=available(negative))
            suppressed_control = conn.execute("SELECT decision FROM goal_relevance WHERE event_version_id=?",
                                              (unrelated["id"],)).fetchone()[0]
            self.assertEqual(suppressed_control, "suppress")
            self.assertFalse(conn.execute("SELECT 1 FROM assistant_jobs WHERE event_id=?", (unrelated["event_id"],)).fetchone())

        actual, = project(conn, issuer, release, [revenue_row(case["label"], case["period"], release["revenue_cell"])])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            evidence.get(conn, issuer, actual, prep_clock, fixture=True)
        update = dict(kind="earnings_release", state="occurred", precision="day", source_ref=actual,
                      occurred_at=release["date"], supersedes=planned["id"])
        occurred = events.append_event(conn, issuer, **update)
        self.assertEqual(events.append_event(conn, issuer, **update)["id"], occurred["id"])
        # At today's real clock even an accurate number cannot become a pre-release scenario.
        late = methods.freeze_expectation(conn, occurred["id"], prior_id, value=guidance["value"],
                                         start=case["period"][0], end=case["period"][1])
        review_job = dispatch(conn, occurred["id"], review_clock)
        review = methods.export(conn, review_job["method_id"])
        self.assertEqual(review["method"], "earnings_review.v1")
        self.assertEqual(review_job["case_id"], preview_job["case_id"])
        self.assertEqual(review["body"]["event"]["supersedes"], planned["id"])
        self.assertEqual(methods.export(conn, preview_job["method_id"]), preview)
        self.assertEqual({x["id"]: x["pre_event"] for x in review["body"]["expectations"]}, {estimate: True, late: False})
        surprise, = [x for x in review["body"]["calculations"] if x["kind"] == "actual_vs_expectation"]
        trend, = [x for x in review["body"]["calculations"] if x["kind"] == "period_trend"]
        expected_value, expected_trend, expected_delta, band = ORACLE[case["id"]]
        self.assertEqual((int(trend["current_value"]), int(trend["difference"]), int(surprise["difference"])),
                         (expected_value, expected_trend, expected_delta))
        self.assertEqual(surprise["baseline_role"], "issuer_guidance")
        self.assertEqual(surprise["source_passage_ids"], [actual, outlook])
        self.assertIn("consensus", " ".join(review["body"]["gaps"]).lower())
        value, baseline, spread = Decimal(surprise["current_value"]), Decimal(surprise["baseline_value"]), Decimal(width)/100
        position = "above" if value > baseline*(1+spread) else "below" if value < baseline*(1-spread) else "inside"
        self.assertEqual(position, band)
        expected_position = "within" if band == "inside" else band
        expected_limits = (baseline * (1 - spread), baseline * (1 + spread))
        event_band = surprise["issuer_range"]
        self.assertEqual(event_band["position"], expected_position)
        self.assertEqual((Decimal(event_band["lower"]), Decimal(event_band["upper"])), expected_limits)
        passage = evidence.get(conn, issuer, outlook, review_clock)
        wrong_quote = {**passage, "text": "Revenue is expected to be $1.0 billion, plus or minus 2%."}
        self.assertIsNone(methods.issuer_range(surprise, wrong_quote))
        self.assertIsNone(methods.issuer_range({**surprise, "baseline_role": "street_consensus"}, passage))

        job = review_job["id"]
        claim = assistant.claim(conn, job, WORKER)
        frozen_pair, = claim["frozen_comparisons"]
        self.assertEqual((frozen_pair["actual"], frozen_pair["baseline"], frozen_pair["expectation_id"],
                          frozen_pair["baseline_role"]), (actual, outlook, estimate, "issuer_guidance"))
        comparison = assistant.compare(conn, job, WORKER, actual, prior_id)
        issued = assistant.compare(conn, job, WORKER, actual, outlook)
        self.assertEqual(issued["kind"], "actual_vs_expectation")
        self.assertEqual(issued["input_ids"], [actual, outlook])
        self.assertEqual(issued["baseline_role"], "issuer_guidance")
        self.assertEqual((issued["event_version_id"], issued["expectation_id"]), (occurred["id"], estimate))
        self.assertEqual(int(issued["difference"]), expected_delta)
        self.assertEqual(issued["issuer_range"], event_band)
        review_refs = [actual, prior_id, outlook]
        for ref in review_refs:
            assistant.read(conn, job, WORKER, ref)
        receipts = [comparison, issued]
        with self.assertRaisesRegex(ValueError, "Cite both inputs"):
            submit_review(conn, job, [actual, prior_id], receipts)
        if "schedule_excerpt" in calendar:
            with self.assertRaisesRegex(ValueError, "earlier preliminary disclosure"):
                submit_review(conn, job, review_refs, receipts)
            review_refs.append(calendar_refs[0])
            with self.assertRaisesRegex(ValueError, "Read each cited passage"):
                submit_review(conn, job, review_refs, receipts)
        self.assertEqual(conn.execute("SELECT state FROM assistant_jobs WHERE id=?", (job,)).fetchone()[0], "running")
        result = accept(conn, job, review_refs, *receipts)
        self.assertEqual({c["receipt"] for c in result["calculations"]}, {comparison["receipt"], issued["receipt"]})
        self.assertEqual({c["kind"]: int(c["difference"]) for c in result["calculations"]},
                         {"period_trend": expected_trend, "actual_vs_expectation": expected_delta})
        accepted_guidance, = [c for c in result["calculations"] if c["kind"] == "actual_vs_expectation"]
        self.assertEqual(accepted_guidance["issuer_range"], event_band)
        self.assertEqual({p["id"] for p in result["citations"]}, set(review_refs))
        self.assertIn(event_band["description"], result["summary"])
        self.assertIn("issuer guidance midpoint", result["summary"])
        self.assertIn(comparison["percent_change"] + "%", result["summary"])
        self.assertTrue(any("Street consensus" in item for item in result["gaps"]))
        if "schedule_excerpt" in calendar:
            self.assertEqual(accepted_guidance["preliminary_ref"], calendar_refs[0])
            self.assertIn(calendar["excerpt"], result["summary"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["parent"], preview_job["id"])
        self.assertEqual(events.append_event(conn, issuer, **update)["id"], occurred["id"])
        proactive.tick(conn, at=review_clock)
        self.assertEqual(conn.execute("SELECT count(*) FROM assistant_jobs WHERE event_id=?", (occurred["event_id"],)).fetchone()[0], 2)
        self.assertEqual(conn.execute("SELECT count(*) FROM delivery_notices WHERE notice_key=?", ("assistant:"+job,)).fetchone()[0], 1)
        with db.write(conn):
            conn.execute("UPDATE assistant_profile SET replay_clock=?", (review_clock,))
        follow = assistant.follow_up(conn, result["case_id"], "What was the quarter-over-quarter revenue change?", "same-period")
        follow_job = follow["job_id"]
        assistant.claim(conn, follow_job, WORKER)
        receipt = assistant.compare(conn, follow_job, WORKER, actual, prior_id)
        followed = accept(conn, follow_job, [actual, prior_id], receipt)
        self.assertEqual((followed["parent"], followed["case_id"]), (job, result["case_id"]))
        self.assertEqual(followed["calculations"][0]["input_ids"], comparison["input_ids"])
        self.assertNotEqual(receipt["receipt"], comparison["receipt"])

        simple_id, simple = local_question(conn, issuer, "Calculate the quarter-over-quarter change in revenue.", review_clock)
        self.assertEqual(simple["status"], "complete")
        self.assertTrue(simple["calculations"])
        self.assertIn(str(expected_trend), simple["conclusion"])
        question = "Revenue beat expectations. Will the stock rise?"
        _, directional = local_question(conn, issuer, question, review_clock)
        self.assertEqual(directional["status"], "partial")
        self.assertTrue(directional["gaps"])
        # Historical local state has no 2022/2024 event commits. With today's
        # operator clock the same staged sources and explicitly replayed freeze
        # support a separately attributed issuer comparison.
        self.assertNotIn("differed from frozen issuer guidance", directional["conclusion"])
        retrospective_id, retrospective = local_question(conn, issuer, question, None)
        self.assertEqual(retrospective["status"], "partial")
        compared = [
            json.loads(row["output"])["data"]
            for row in conn.execute(
                """SELECT r.output FROM brief_calculations c JOIN receipts r ON r.id=c.receipt_id
                   WHERE c.brief_id=? AND r.tool='compare_financials'""", (retrospective_id,)
            )
        ]
        issuer_comparison, = [c for c in compared if c["kind"] == "actual_vs_expectation"]
        self.assertEqual(issuer_comparison["baseline_role"], "issuer_guidance")
        self.assertEqual(issuer_comparison["input_ids"], [actual, outlook])
        self.assertEqual(int(issuer_comparison["difference"]), expected_delta)
        self.assertIn(issuer_comparison["difference"] + " USD million", retrospective["conclusion"])
        manifest = json.loads(conn.execute("SELECT manifest FROM briefs WHERE id=?", (retrospective_id,)).fetchone()[0])
        assertion, = [entry for entry in manifest["assertions"] if "issuer_range" in entry]
        saved_band = assertion["issuer_range"]
        self.assertEqual(saved_band, event_band)
        self.assertEqual((assertion["event_version_id"], assertion["expectation_id"]), (occurred["id"], estimate))
        question_case = conn.execute("SELECT case_id FROM briefs WHERE id=?", (retrospective_id,)).fetchone()[0]
        saved_brief = workspace.case_detail(conn, question_case)["briefs"][0]
        self.assertEqual(saved_brief["event_ids"], [planned["event_id"]])
        history = methods.dashboard(conn, issuer, event_id=planned["event_id"])["reports"]
        self.assertEqual({entry["id"] for entry in history}, {preview["id"], review["id"]})
        self.assertIn("issuer guidance midpoint", retrospective["conclusion"])
        self.assertIn(saved_band["description"], retrospective["conclusion"])
        self.assertIn("Street", retrospective["conclusion"])
        if "schedule_excerpt" in calendar:
            self.assertIn(calendar["excerpt"], retrospective["conclusion"])
            self.assertIn(calendar["date"], retrospective["conclusion"])
            self.assertIn(calendar_refs[0], manifest["passages"])
            self.assertTrue(any(calendar_refs[0] in claim["passage_ids"] for claim in review["body"]["claims"]))

        corrected_result = None
        if "restored_qualification" in release:
            # Replay a corrected local projection of the same source. The issuer did not restate revenue.
            control_id, _ = local_question(conn, issuer, f"What was GAAP revenue in {case['prior_label']}?", prep_clock)
            corrected, _ = project(conn, issuer, release, [
                revenue_row(case["label"], case["period"], release["revenue_cell"]),
                ("Management commentary / CEO statement", release["restored_qualification"], None),
            ])
            memory._scan(conn)
            affected = {row[0] for row in conn.execute("SELECT brief_id FROM case_updates WHERE relation='source_revision'")}
            self.assertIn(simple_id, affected)
            self.assertNotIn(control_id, affected)
            old = evidence.get(conn, issuer, actual, review_clock, fixture=True)
            new = evidence.get(conn, issuer, corrected, review_clock, fixture=True)
            self.assertNotEqual(old["version_hash"], new["version_hash"])
            self.assertFalse(evidence.still_supported(conn, old, review_clock))
            self.assertEqual(methods.export(conn, review_job["method_id"]), review)
            self.assertEqual(json.loads(conn.execute("SELECT body FROM briefs WHERE id=?", (simple_id,)).fetchone()[0]), simple)
            case_id = conn.execute("SELECT case_id FROM briefs WHERE id=?", (simple_id,)).fetchone()[0]
            job = research.continuation(conn, case_id, request_key="review-restored-context", expected_revision=1)
            revised_brief, revision = local_result(conn, job)
            self.assertEqual(revision["status"], "complete")
            self.assertEqual(conn.execute("SELECT revision FROM briefs WHERE id=?", (revised_brief,)).fetchone()[0], 2)
            revised_refs = {ref for claim in revision["claims"] for ref in claim["evidence_refs"]}
            self.assertIn(corrected, revised_refs)
            self.assertNotIn(actual, revised_refs)
            self.assertIn(release["restored_qualification"], json.dumps(revision["claims"]))
            corrected_result = {"relation": "source_revision", "old_revision": 1, "new_revision": 2,
                                "old_hash": old["version_hash"], "new_hash": new["version_hash"],
                                "unrelated_brief_affected": control_id in affected}

        duplicate_control = None
        if "wire_release_time" in newsroom:
            duplicate_control = observe_alternate_headline(conn, issuer, newsroom, actual, review_clock)
            self.assertEqual(duplicate_control["observed_additional_jobs"], 0)
            self.assertEqual(duplicate_control["additional_notices"], 0)
            self.assertEqual(duplicate_control["additional_event_versions"], 1)
            self.assertEqual(duplicate_control["source_relationship"], "same_account")
        notices = conn.execute("""SELECT d.state FROM delivery_notices d JOIN assistant_jobs j
            ON d.notice_key=('assistant:' || j.id) WHERE j.case_id=? ORDER BY j.rowid""", (result["case_id"],)).fetchall()
        provider_requests = sum(
            json.loads(row["manifest"])["runtime"]["requests_attempted"]
            for row in conn.execute("SELECT manifest FROM briefs")
        )
        self.assertEqual(provider_requests, 0)
        return {
            "id": case["id"], "prep_cutoff": prep_clock, "review_cutoff": review_clock,
            "edgar_accepted": release["sec_accepted"], "outlook_edgar_accepted": prior["sec_accepted"],
            "source_url": release["url"], "outlook_url": prior["url"],
            "issuer_page_url": newsroom["url"], "issuer_page_sha256": newsroom["page_sha256"],
            "source_versions": sorted({p["version_hash"] for p in review["body"]["citations"]}),
            "actual": trend["current_value"], "prior": trend["baseline_value"], "qoq_percent": trend["percent_change"],
            "delta_usd_million": trend["difference"], "issuer_guidance_midpoint_usd_million": surprise["baseline_value"],
            "difference_from_midpoint": surprise["difference"], "position_vs_quoted_band_by_evaluator": position,
            "late_estimate_used": late in [x.get("expectation_id") for x in review["body"]["calculations"]],
            "calculation_version": surprise["method"], "review_gaps": review["body"]["gaps"],
            "method_editions": [preview["method"], review["method"]],
            "normal_control": {"status": simple["status"], "conclusion": simple["conclusion"]},
            "directional_request": {"status": directional["status"], "conclusion": directional["conclusion"]},
            "retrospective_request": {"status": retrospective["status"], "conclusion": retrospective["conclusion"],
                                      "expectation_role": issuer_comparison["baseline_role"],
                                      "issuer_range": {k: saved_band[k] for k in ("method", "lower", "upper", "unit", "position")},
                                      "difference_from_midpoint_percent": issuer_comparison["percent_change"]},
            "case_jobs": [j["state"] for j in assistant.case(conn, result["case_id"])["jobs"]],
            "connected_review": {
                "content_status": result["status"], "calculations": [c["kind"] for c in result["calculations"]],
                "summary": result["summary"],
                "baseline_role": accepted_guidance["baseline_role"], "difference": accepted_guidance["difference"],
                "range_position": accepted_guidance["issuer_range"]["position"],
                "missing_baseline_submission": "rejected",
                "preliminary_citation_controls": "missing and unread both rejected" if "schedule_excerpt" in calendar else None,
            },
            "notice_states": [n["state"] for n in notices], "projection_correction": corrected_result,
            "off_topic_decision": suppressed_control, "unchanged_release_additional_jobs": 0,
            "alternate_publisher_route": duplicate_control,
            "model_requests_recorded_in_briefs": provider_requests,
        }


if __name__ == "__main__":
    if sys.argv[1:] == ["--report"]:
        packet = json.loads(PACKET.read_text(encoding="utf-8"))
        started = time.monotonic()
        report = [EarningsReplay().run_case(case, packet["off_topic_control"]) for case in packet["cases"]]
        association = [EarningsReplay().run_observer_control(control) for control in ASSOCIATION_CONTROLS]
        print(json.dumps({"packet_version": packet["version"], "executed_at": db.now(), "python": sys.version.split()[0],
                          "executor": "local-source-research/1", "model": None,
                          "model_requests": sum(row["model_requests_recorded_in_briefs"] for row in report),
                          "elapsed_seconds": round(time.monotonic()-started, 3), "events": report,
                          "fy25_q2_monitor_association_controls": association}, indent=2))
    else:
        unittest.main()

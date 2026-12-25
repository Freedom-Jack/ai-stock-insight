"""User-confirmed public research reminders. A filing hit requests a review, never a trade signal."""

import json
from contextlib import nullcontext
from typing import Literal

from pydantic import Field

from . import research_harness as harness
from .db import instant, now, write


class Condition(harness.Strict):
    kind: Literal["periodic_filing", "deadline"]
    due_at: str
    method_version: harness.Note = Field(max_length=120)
    invalidation: harness.Note


def confirm(conn, job_id, condition):
    from . import research

    spec = Condition.model_validate(condition).model_dump()
    spec["due_at"] = instant(spec["due_at"])
    with nullcontext() if conn.in_transaction else write(conn):
        job = research._job(conn, job_id)
        old = conn.execute("SELECT * FROM review_rules WHERE origin_job=?", (job_id,)).fetchone()
        if old:
            if any(old[key] != value for key, value in spec.items()):
                raise ValueError("This edition already has a condition. Use a new edition to change the method.")
            return dict(old)
        stamp = now()
        result = json.loads(job["result"] or "{}")
        if job["state"] != "accepted" or not result.get("preflight") or result["preflight"].get("legacy"):
            raise ValueError("Confirm a condition on an edition with a completed research preflight and finding.")
        method = result["preflight"].get("method")
        if method and method["version"]!=spec["method_version"]:
            raise ValueError("A review must use the frozen method version.")
        if spec["due_at"] <= stamp:
            raise ValueError("Choose a future review deadline.")
        if spec["kind"] == "periodic_filing" and (not job["issuer_cik"] or
                                                  result["conclusion_level"] == "scenario_only"):
            raise ValueError("A filing condition requires issuer research. Use a deadline for a scenario.")
        conn.execute("""INSERT INTO review_rules(origin_job,issuer_cik,created_at,state,kind,due_at,method_version,invalidation)
                        VALUES(:origin_job,:issuer_cik,:stamp,'active',:kind,:due_at,:method_version,:invalidation)""",
                     dict(**spec, origin_job=job_id, issuer_cik=job["issuer_cik"], stamp=stamp))
        return dict(conn.execute("SELECT * FROM review_rules WHERE origin_job=?", (job_id,)).fetchone())


def records(conn, case_id):
    rules = [dict(r) for r in conn.execute("""SELECT r.* FROM review_rules r JOIN research_jobs j
        ON j.id=r.origin_job WHERE j.case_id=? ORDER BY j.ordinal""", (case_id,))]
    for rule in rules:
        rule["validation"] = bool(conn.execute("SELECT 1 FROM study_targets WHERE origin_job=?",(rule["origin_job"],)).fetchone())
        rule["runs"] = [dict(r) for r in conn.execute(
            "SELECT * FROM review_runs WHERE origin_job=? ORDER BY opened_at,rowid", (rule["origin_job"],))]
    return rules


def stop(conn, job_id, reason):
    reason = harness.NoteAdapter.validate_python(reason)
    with write(conn):
        row = conn.execute("SELECT * FROM review_rules WHERE origin_job=?", (job_id,)).fetchone()
        if not row:
            raise ValueError("Unknown review condition.")
        if row["state"] == "active":
            stamp = now()
            conn.execute("UPDATE review_rules SET state='stopped',stop_reason=?,stopped_at=? WHERE origin_job=?",
                         (reason, stamp, job_id))
            _retire_observations(conn,job_id,stamp)
        elif row["state"] != "stopped" or row["stop_reason"] != reason:
            raise ValueError("This review condition has already ended.")
        return dict(conn.execute("SELECT * FROM review_rules WHERE origin_job=?", (job_id,)).fetchone())


def calibrate(conn, job_id, outcome, reason):
    if outcome not in ("useful", "false_alarm", "invalidated", "inconclusive"):
        raise ValueError("Unknown review outcome.")
    reason = harness.NoteAdapter.validate_python(reason)
    with write(conn):
        row = conn.execute("""SELECT r.*,j.state FROM review_runs r JOIN research_jobs j
            ON j.id=coalesce(r.evidence_job,r.job_id) WHERE r.job_id=?""", (job_id,)).fetchone()
        if not row:
            raise ValueError("Unknown review.")
        if row["outcome"]:
            if (row["outcome"], row["calibration"]) != (outcome, reason):
                raise ValueError("Calibration already recorded.")
            return dict(row)
        if row["state"] not in ("accepted", "gap") or (row["state"] == "gap" and outcome != "inconclusive"):
            raise ValueError("Complete the review first. An evidence gap only supports an inconclusive calibration.")
        stamp = now()
        conn.execute("UPDATE review_runs SET outcome=?,calibration=?,calibrated_at=? WHERE job_id=?",
                     (outcome, reason, stamp, job_id))
        # Order by trigger, including pending reviews. An intervening unknown cannot prove a streak.
        consecutive = conn.execute("""SELECT 1 FROM (
            SELECT outcome,lag(outcome) OVER (ORDER BY opened_at,rowid) AS previous FROM review_runs WHERE origin_job=?
            ) WHERE outcome='false_alarm' AND previous='false_alarm' LIMIT 1""", (row["origin_job"],)).fetchone()
        if outcome == "invalidated" or consecutive:
            why = reason if outcome == "invalidated" else "连续两次复查确认为误报。"
            conn.execute("""UPDATE review_rules SET state='stopped',stopped_at=?,stop_reason=?
                WHERE origin_job=? AND state='active'""", (stamp, why, row["origin_job"]))
            _retire_observations(conn,row["origin_job"],stamp)
        return dict(conn.execute("SELECT * FROM review_runs WHERE job_id=?", (job_id,)).fetchone())


def _open(conn, rule, stamp, trigger, refs, event=None, version=None):
    from . import research

    origin = research._job(conn, rule["origin_job"])
    previous = conn.execute("""SELECT j.id FROM review_runs r JOIN research_jobs j
        ON j.id=coalesce(r.evidence_job,r.job_id) WHERE r.origin_job=? AND j.state='accepted'
        AND j.accepted_at<=? ORDER BY r.opened_at DESC,r.rowid DESC LIMIT 1""", (origin["id"], stamp)).fetchone()
    prior_id = previous[0] if previous else origin["id"]
    prefix = ("到期复查" if trigger == "deadline" else
              "Form 4 · "+trigger[10:] if trigger.startswith("ownership:") else "定期申报复查")
    question = f"{prefix} · {origin['question']}"[:2000]
    job = research._schedule(conn, origin["case_id"], question, f"review:{origin['id']}:{trigger}",
                             stamp, refs, json.loads(origin["preflight"])["claim_type"],allow_advance=event is None)
    conn.execute("""INSERT INTO review_runs(job_id,origin_job,prior_job,trigger_key,opened_at,event_id,event_version)
        VALUES(?,?,?,?,?,?,?)""", (job["job_id"], origin["id"], prior_id, trigger, stamp, event, version))


def on_filing(conn, issuer, accession, published, received, refs, event, version):
    if not published or published > received:
        return
    for rule in conn.execute("""SELECT * FROM review_rules r WHERE state='active' AND kind='periodic_filing'
        AND issuer_cik=? AND created_at<? AND due_at>? AND NOT EXISTS
        (SELECT 1 FROM review_runs h WHERE h.origin_job=r.origin_job AND h.trigger_key=?)""",
                             (issuer, published, received, accession)).fetchall():
        _open(conn, rule, received, accession, refs, event, version)


def _retire_observations(conn,origin,stamp):
    """Release budget and invalidate unfinished leases when a validation window closes."""
    from . import research
    if not conn.execute("SELECT 1 FROM study_targets WHERE origin_job=?",(origin,)).fetchone():
        return False
    rows = conn.execute("""UPDATE agent_tasks SET state='cancelled',lease=NULL,lease_until=NULL
        WHERE state IN ('ready','leased') AND id IN (
            SELECT task_id FROM study_measurements WHERE origin_job=:origin
            UNION SELECT job_id FROM review_runs WHERE origin_job=:origin
            UNION SELECT evidence_job FROM review_runs WHERE origin_job=:origin)
        RETURNING id,kind""",{"origin":origin}).fetchall()
    for ident,kind in rows:
        if kind=="research":
            research._finish(conn,research._job(conn,ident),dict(state="gap",gap_code="observation_closed",
                reason="静默验证已结束。",next_check="如需继续，请另开新研究。",passage_ids=[],calculation_ids=[]),stamp)
    return True


def expire(conn, stamp):
    for rule in conn.execute("""SELECT * FROM review_rules WHERE state='active' AND due_at<=?
        ORDER BY due_at LIMIT 32""", (stamp,)).fetchall():
        if not _retire_observations(conn,rule["origin_job"],stamp):
            _open(conn, rule, stamp, "deadline", [])
        conn.execute("UPDATE review_rules SET state='expired' WHERE origin_job=?", (rule["origin_job"],))


def context(conn, job_id, planned):
    row = conn.execute("""SELECT h.*,r.kind,r.method_version,r.due_at,r.invalidation,c.question AS original_question,
        j.result AS prior_result FROM review_runs h JOIN review_rules r ON r.origin_job=h.origin_job
        JOIN research_jobs j ON j.id=h.prior_job JOIN research_cases c ON c.id=j.case_id
        WHERE h.job_id=? OR h.evidence_job=?""", (job_id, job_id)).fetchone()
    if not row:
        return {}
    info = {k:row[k] for k in ("origin_job","prior_job","kind","trigger_key","method_version","due_at",
                               "invalidation","event_id","event_version","original_question")}
    previous = json.loads(row["prior_result"])
    info["prior_finding"] = {k: previous.get(k) for k in ("hypothesis","alternative","next_check","conclusion_level")}
    info["prior_method"] = {k: v for k, v in previous["preflight"].items()
                            if k in ("claim_type", "competing_explanation", "falsifier", "stress_inputs", "method")}
    info["validation_only"] = bool(conn.execute("SELECT 1 FROM study_targets WHERE origin_job=?", (row["origin_job"],)).fetchone())
    if planned:
        info["prior_finding"]["passage_ids"] = previous["passage_ids"]
        if previous.get("fact_checks"):
            info["prior_finding"]["fact_checks"] = previous["fact_checks"]
        info["assigned_passages"] = [r[0] for r in conn.execute(
            "SELECT passage_id FROM job_passages WHERE job_id=? AND assigned=1", (job_id,))]
        info["prior_calibrations"] = [dict(r) for r in conn.execute("""SELECT job_id,trigger_key,outcome,
            calibration,calibrated_at FROM review_runs WHERE origin_job=? AND calibrated_at<=
            (SELECT cutoff FROM research_jobs WHERE id=?) AND job_id<>? ORDER BY opened_at DESC LIMIT 12""",
            (row["origin_job"], job_id, row["job_id"]))]
    return {"review": info}


def publish(conn, job, finding, stamp):
    from . import routing

    row = conn.execute("""SELECT prior.result AS prior,r.prior_job,r.origin_job,r.trigger_key,c.question
        FROM review_runs r JOIN research_jobs prior ON prior.id=r.prior_job
        JOIN research_cases c ON c.id=prior.case_id JOIN review_rules rule ON rule.origin_job=r.origin_job
        WHERE coalesce(r.evidence_job,r.job_id)=? AND rule.state!='stopped'
        AND NOT EXISTS (SELECT 1 FROM study_targets t WHERE t.origin_job=r.origin_job)""", (job["id"],)).fetchone()
    if not row:
        return
    sources = [dict(r) for r in conn.execute("""SELECT d.origin AS source,d.source_url AS url,d.published_at,
        d.received_at,json_group_array(p.id) AS refs FROM passages p JOIN documents d ON d.id=p.document_id
        WHERE p.id IN (SELECT value FROM json_each(?)) GROUP BY d.id""", (json.dumps(finding["passage_ids"]),))]
    for source in sources:
        source["passage_ids"] = json.loads(source.pop("refs"))
    previous = json.loads(row["prior"])
    report = dict(headline="研究复查 · " + row["question"], case_id=job["case_id"], job_id=job["id"],
                  origin_job=row["origin_job"], trigger=row["trigger_key"], cutoff=job["cutoff"],
                  prior_job=row["prior_job"], prior_judgment=previous["hypothesis"],
                  impact=finding.get("hypothesis") or finding.get("reason"),
                  uncertainty=finding.get("alternative") or finding.get("reason"), next_check=finding["next_check"],
                  evidence_status=finding.get("conclusion_level", "gap"), sources=sources)
    if finding.get("fact_checks"):
        report["fact_checks"] = finding["fact_checks"]
    routing._save(conn, report, "research_review", 2, stamp)


def captured_filing(conn, job, saved, stamp):
    """Freeze a new edition after local receipt. Repeated captures keep the same review edition."""
    from . import research

    hit = conn.execute("""SELECT h.* FROM review_runs h JOIN review_rules r ON r.origin_job=h.origin_job
                       WHERE h.job_id=? AND h.event_id IS NOT NULL AND r.state!='stopped'""",
                       (job["id"],)).fetchone()
    if not hit:
        return None
    if hit["evidence_job"]:
        return hit["evidence_job"]
    continuation = research._schedule(conn, job["case_id"], job["question"],
                                      "review-filing:" + job["id"], stamp, [saved["passage_ids"][0]],
                                      json.loads(job["preflight"])["claim_type"])
    conn.execute("UPDATE review_runs SET evidence_job=? WHERE job_id=?", (continuation["job_id"], job["id"]))
    return continuation["job_id"]

"""Research cases over a frozen view of public evidence, shared by the workbench and MCP."""

import hashlib
import json
import secrets
from contextlib import nullcontext
from datetime import datetime, timedelta

from . import evidence
from .db import instant, now, uid, write


def _tx(conn):
    return nullcontext() if conn.in_transaction else write(conn)


def _text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"Invalid {label}.")
    return value.strip()


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _listing_cik(conn, instrument_id, cutoff):
    binding = conn.execute(
        """SELECT json_extract(m.identity_at_acceptance,'$.cik') FROM watchlist_members m
        JOIN watchlist_snapshots s ON s.id=m.snapshot_id WHERE m.instrument_id=? AND s.accepted_at<=?
        ORDER BY s.accepted_at DESC,s.rowid DESC LIMIT 1""", (instrument_id,cutoff)).fetchone()
    return binding[0] if binding else None


def _scope_at(conn, row, cutoff):
    item = dict(row)
    if item["instrument_id"] and not item["issuer_cik"]:
        item["issuer_cik"] = _listing_cik(conn,item["instrument_id"],cutoff)
    return item


def _schedule(conn, case_id, question, key, cutoff, refs):
    from .assistant_events import enqueue

    created = now()
    if cutoff > created:
        raise ValueError("A research cutoff must be in the past.")
    scope = conn.execute(
        "SELECT instrument_id,issuer_cik FROM research_cases WHERE id=?", (case_id,)
    ).fetchone()
    scope = _scope_at(conn,scope,cutoff)
    if not isinstance(refs, (list, tuple)) or len(refs) > 32 or not all(isinstance(ref, str) for ref in refs):
        raise ValueError("Supply a bounded list of public passage IDs.")
    for ref in refs:
        passage = evidence.passage(conn, ref, cutoff=cutoff)
        if not _belongs(scope, passage) and (passage["instrument_id"] or passage["issuer_cik"]):
            raise ValueError("Assigned evidence belongs to a different issuer.")
    job = uid("job")
    ordinal = conn.execute(
        "SELECT coalesce(max(ordinal),0)+1 FROM research_jobs WHERE case_id=?", (case_id,)
    ).fetchone()[0]
    frozen = conn.execute("SELECT coalesce(max(seq),0) FROM documents").fetchone()[0]
    conn.execute(
        """INSERT INTO research_jobs(id,case_id,ordinal,request_key,question,cutoff,
        frozen_seq,state,created_at) VALUES(?,?,?,?,?,?,?,'pending',?)""",
        (job, case_id, ordinal, key, question, cutoff, frozen, created),
    )
    conn.executemany(
        "INSERT INTO job_passages(job_id,passage_id,assigned) VALUES(?,?,1)",
        [(job, ref) for ref in dict.fromkeys(refs)],
    )
    enqueue(conn, "research.requested", job, {"job_id": job, "case_id": case_id, "label": question})
    return {"case_id": case_id, "job_id": job}


def ask(conn, question, *, instrument_id=None, issuer_cik=None, cutoff=None, request_key=None, passage_ids=()):
    question = _text(question, "question", 2000)
    key = "ask:" + (_text(request_key, "request key", 256) if request_key is not None else uid("request"))
    with _tx(conn):
        old = conn.execute(
            """SELECT j.*,c.instrument_id,c.issuer_cik FROM research_jobs j JOIN research_cases c
            ON c.id=j.case_id WHERE j.request_key=?""",
            (key,),
        ).fetchone()
        if old:
            assigned = {
                r[0]
                for r in conn.execute(
                    "SELECT passage_id FROM job_passages WHERE job_id=? AND assigned=1", (old["id"],)
                )
            }
            if (
                old["question"] != question
                or old["instrument_id"] != instrument_id
                or (issuer_cik is not None and old["issuer_cik"] != issuer_cik)
                or (cutoff and old["cutoff"] != instant(cutoff))
                or assigned != set(passage_ids)
            ):
                raise ValueError("Research request key already used for another request.")
            return {"case_id": old["case_id"], "job_id": old["id"]}
        if (
            instrument_id
            and not conn.execute("SELECT 1 FROM instruments WHERE id=?", (instrument_id,)).fetchone()
        ):
            raise ValueError("Unknown research subject.")
        case_id = uid("case")
        stamp = now()
        at = instant(cutoff) if cutoff else stamp
        if issuer_cik:
            proven = conn.execute(
                """SELECT 1 FROM instruments i JOIN watchlist_members m ON m.instrument_id=i.id
                JOIN watchlists w ON w.active_snapshot_id=m.snapshot_id WHERE i.cik=? AND i.resolution_status='resolved'
                AND (? IS NULL OR i.id=?)""",
                (issuer_cik, instrument_id, instrument_id),
            ).fetchone()
            if not proven:
                raise ValueError("Research requires a verified watched issuer.")
        elif instrument_id:
            issuer_cik = _listing_cik(conn,instrument_id,at)
        conn.execute(
            "INSERT INTO research_cases VALUES(?,?,?,?,?)",
            (case_id, instrument_id, issuer_cik, question, stamp),
        )
        return _schedule(conn, case_id, question, key, instant(cutoff) if cutoff else stamp, passage_ids)


def follow_up(conn, case_id, question, request_key, *, cutoff=None, passage_ids=None):
    question = _text(question, "question", 2000)
    key = "follow:" + case_id + ":" + _text(request_key, "request key", 256)
    with _tx(conn):
        previous = conn.execute(
            "SELECT id FROM research_jobs WHERE case_id=? ORDER BY ordinal DESC LIMIT 1", (case_id,)
        ).fetchone()
        if not previous:
            raise ValueError("Unknown case.")
        old = conn.execute(
            "SELECT id,question,cutoff FROM research_jobs WHERE request_key=?", (key,)
        ).fetchone()
        if old:
            assigned = {
                r[0]
                for r in conn.execute(
                    "SELECT passage_id FROM job_passages WHERE job_id=? AND assigned=1", (old["id"],)
                )
            }
            if (
                old["question"] != question
                or (cutoff and old["cutoff"] != instant(cutoff))
                or (passage_ids is not None and set(passage_ids) != assigned)
            ):
                raise ValueError("Follow-up key already used for another question.")
            return {"case_id": case_id, "job_id": old["id"]}
        if passage_ids is None:
            passage_ids = [
                r[0]
                for r in conn.execute(
                    "SELECT passage_id FROM job_passages WHERE job_id=? AND assigned=1", (previous[0],)
                )
            ]
        return _schedule(conn, case_id, question, key, instant(cutoff) if cutoff else now(), passage_ids)


def list_cases(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM research_cases ORDER BY created_at DESC,id")]


def case(conn, case_id):
    row = conn.execute("SELECT * FROM research_cases WHERE id=?", (case_id,)).fetchone()
    if not row:
        raise ValueError("Unknown case.")
    jobs = []
    for job in conn.execute(
        """SELECT id,ordinal,question,cutoff,state,created_at,accepted_at,result
        FROM research_jobs WHERE case_id=? ORDER BY ordinal""",
        (case_id,),
    ):
        jobs.append({**dict(job), "result": _result(conn, job) if job["result"] else None})
    return {**dict(row), "case_id": case_id, "jobs": jobs}


def _job(conn, ident):
    row = conn.execute(
        """SELECT j.*,c.instrument_id,c.issuer_cik FROM research_jobs j JOIN research_cases c
        ON c.id=j.case_id WHERE j.id=?""",
        (ident,),
    ).fetchone()
    if not row:
        raise ValueError("Unknown research job.")
    return _scope_at(conn,row,row["cutoff"])


def _worker(key):
    if not isinstance(key, str) or not 16 <= len(key) <= 200:
        raise ValueError("Supply a per-job worker key of at least 16 characters.")
    return _digest(key)


def _result(conn, job):
    saved = json.loads(job["result"])
    citations = [evidence.passage(conn, ref, cutoff=job["cutoff"]) for ref in saved.pop("passage_ids")]
    calculations = []
    for ref in saved.pop("calculation_ids"):
        calc = conn.execute(
            "SELECT result FROM financial_calculations WHERE job_id=? AND id=?", (job["id"], ref)
        ).fetchone()
        calculations.append({"receipt": ref, **json.loads(calc[0])})
    return {**saved, "citations": citations, "calculations": calculations}


def _authorize(conn, job_id, worker_key):
    row = _job(conn, job_id)
    if (
        row["state"] != "running"
        or row["lease_until"] <= now()
        or not secrets.compare_digest(row["owner"] or "", _worker(worker_key))
    ):
        raise ValueError("A current research lease is required.")
    return row


def claim(conn, job_id, worker_key):
    owner = _worker(worker_key)
    with _tx(conn):
        job = _job(conn, job_id)
        if job["state"] in ("accepted", "gap"):
            return {"state": job["state"], "case_id": job["case_id"]}
        stamp = now()
        if job["state"] == "running" and job["owner"] != owner and job["lease_until"] > stamp:
            raise ValueError("Another worker holds the research lease.")
        if job["owner"] and job["owner"] != owner:
            conn.execute("UPDATE job_passages SET was_read=0 WHERE job_id=?", (job_id,))
            conn.execute("DELETE FROM financial_calculations WHERE job_id=?", (job_id,))
        until = instant((datetime.fromisoformat(stamp) + timedelta(minutes=15)).isoformat())
        conn.execute(
            "UPDATE research_jobs SET state='running',owner=?,lease_until=? WHERE id=?", (owner, until, job_id)
        )
        return {
            "job_id": job_id,
            "case_id": job["case_id"],
            "question": job["question"],
            "cutoff": job["cutoff"],
            "lease_until": until,
            "state": "running",
            "instrument_id": job["instrument_id"],
            "issuer_cik": job["issuer_cik"],
        }


def _belongs(scope, passage):
    if scope["issuer_cik"] and passage["issuer_cik"]:
        return scope["issuer_cik"] == passage["issuer_cik"]
    if scope["instrument_id"]:
        return passage["instrument_id"] == scope["instrument_id"]
    return scope["issuer_cik"] is None


def _passage(conn, job, ref):
    item = evidence.passage(conn, ref, cutoff=job["cutoff"])
    assigned = conn.execute(
        "SELECT 1 FROM job_passages WHERE job_id=? AND passage_id=? AND assigned=1", (job["id"], ref)
    ).fetchone()
    if item["seq"] > job["frozen_seq"] or (not _belongs(job, item) and not assigned):
        raise ValueError("Passage outside the job scope.")
    return item


def sources(conn, job_id, worker_key):
    job = _authorize(conn, job_id, worker_key)
    return [
        dict(r)
        for r in conn.execute(
            """SELECT p.id,d.title,p.locator,d.source_url FROM passages p
        JOIN documents d ON d.id=p.document_id WHERE d.seq<=? AND d.received_at<=? AND p.available_at<=?
        AND (d.published_at IS NULL OR d.published_at<=?) AND ((? IS NULL AND ? IS NULL) OR d.issuer_cik=?
            OR (d.instrument_id=? AND (d.issuer_cik IS NULL OR ? IS NULL OR d.issuer_cik=?)) OR EXISTS(
            SELECT 1 FROM job_passages a WHERE a.job_id=? AND a.passage_id=p.id AND a.assigned=1))
        ORDER BY EXISTS(SELECT 1 FROM job_passages a WHERE a.job_id=? AND a.passage_id=p.id AND a.assigned=1) DESC,
                 d.seq DESC,p.rowid LIMIT 200""",
            (
                job["frozen_seq"],
                job["cutoff"],
                job["cutoff"],
                job["cutoff"],
                job["instrument_id"],
                job["issuer_cik"],
                job["issuer_cik"],
                job["instrument_id"],
                job["issuer_cik"],
                job["issuer_cik"],
                job_id,
                job_id,
            ),
        )
    ]


def _mark_read(conn, job_id, passage_id):
    conn.execute(
        """INSERT INTO job_passages(job_id,passage_id,was_read) VALUES(?,?,1)
        ON CONFLICT(job_id,passage_id) DO UPDATE SET was_read=1""",
        (job_id, passage_id),
    )


def read(conn, job_id, worker_key, passage_id):
    with _tx(conn):
        item = _passage(conn, _authorize(conn, job_id, worker_key), passage_id)
        _mark_read(conn, job_id, passage_id)
        return item


def compare(conn, job_id, worker_key, current, baseline):
    with _tx(conn):
        job = _authorize(conn, job_id, worker_key)
        current_item, base_item = (_passage(conn, job, ref) for ref in (current, baseline))
        kind = (
            "period_trend"
            if (base_item["financial"] or {}).get("role") == "actual"
            else "actual_vs_expectation"
        )
        result = evidence.compare_current(current_item, base_item, kind)
        for ref in (current, baseline):
            _mark_read(conn, job_id, ref)
        conn.execute(
            """INSERT INTO financial_calculations VALUES(?,?,?,?,?)
            ON CONFLICT(job_id,current_ref,baseline_ref) DO NOTHING""",
            (uid("calc"), job_id, current, baseline, json.dumps(result)),
        )
        ref = conn.execute(
            "SELECT id FROM financial_calculations WHERE job_id=? AND current_ref=? AND baseline_ref=?",
            (job_id, current, baseline),
        ).fetchone()[0]
        return {"receipt": ref, **result}


def accept(conn, job_id, worker_key, passage_ids, calculation_ids, hypothesis, alternative, next_check):
    if (
        not isinstance(passage_ids, list)
        or not 1 <= len(passage_ids) <= 16
        or not isinstance(calculation_ids, list)
        or len(calculation_ids) > 16
    ):
        raise ValueError("Supply read passages and optional calculation receipts.")
    for refs in (passage_ids, calculation_ids):
        if not all(isinstance(k, str) for k in refs) or len(set(refs)) != len(refs):
            raise ValueError("Invalid or duplicate reference.")
    for text in (hypothesis, alternative, next_check):
        if not isinstance(text, str) or len(text) > 3000:
            raise ValueError("Invalid research narrative.")
    if not calculation_ids and not hypothesis.strip():
        raise ValueError("Supply a research conclusion.")
    signature = _digest(
        json.dumps([passage_ids, calculation_ids, hypothesis, alternative, next_check], ensure_ascii=False)
    )
    with _tx(conn):
        job = _job(conn, job_id)
        if job["state"] == "accepted":
            if job["selection_hash"] != signature or not secrets.compare_digest(
                job["owner"], _worker(worker_key)
            ):
                raise ValueError("This accepted result is immutable.")
            return _result(conn, job)
        job = _authorize(conn, job_id, worker_key)
        for ref in passage_ids:
            if not conn.execute(
                "SELECT 1 FROM job_passages WHERE job_id=? AND passage_id=? AND was_read=1", (job_id, ref)
            ).fetchone():
                raise ValueError("A citation must be read by the assigned worker.")
            _passage(conn, job, ref)
        for ref in calculation_ids:
            row = conn.execute(
                "SELECT * FROM financial_calculations WHERE job_id=? AND id=?", (job_id, ref)
            ).fetchone()
            if not row or not {row["current_ref"], row["baseline_ref"]}.issubset(passage_ids):
                raise ValueError("A calculation must cite both inputs from this assignment.")
        result = dict(
            job_id=job_id,
            case_id=job["case_id"],
            state="accepted",
            hypothesis=hypothesis,
            alternative=alternative,
            next_check=next_check,
            passage_ids=passage_ids,
            calculation_ids=calculation_ids,
            cutoff=job["cutoff"],
        )
        return _finish(conn, job_id, result, signature)


def _finish(conn, job_id, result, signature):
    conn.execute(
        "UPDATE research_jobs SET state=?,result=?,selection_hash=?,accepted_at=?,lease_until=NULL WHERE id=?",
        (result["state"], json.dumps(result), signature, now(), job_id),
    )
    conn.execute("UPDATE outbox SET active=0 WHERE id=?", (job_id,))
    conn.execute(
        "UPDATE deliveries SET state='retired' WHERE event_id=? AND state IN ('pending','sending')",
        (job_id,),
    )
    return _result(conn, _job(conn, job_id))


def close_gap(conn, job_id, worker_key, reason, next_check):
    """Close an empty frozen assignment without creating an evidence-backed investment finding."""
    reason = _text(reason, "evidence gap description", 1000)
    next_check = _text(next_check, "next evidence check", 1000)
    signature = _digest(json.dumps(["gap", reason, next_check]))
    with _tx(conn):
        job = _job(conn, job_id)
        if job["state"] == "gap":
            if job["selection_hash"] != signature or not secrets.compare_digest(
                job["owner"], _worker(worker_key)
            ):
                raise ValueError("This recorded gap is immutable.")
            return _result(conn, job)
        if sources(conn, job_id, worker_key):
            raise ValueError("Eligible evidence exists. Inspect it before submitting a research result.")
        result = dict(
            state="gap",
            job_id=job_id,
            case_id=job["case_id"],
            cutoff=job["cutoff"],
            gap_code="no_eligible_evidence",
            reason=reason,
            next_check=next_check,
            passage_ids=[],
            calculation_ids=[],
        )
        return _finish(conn, job_id, result, signature)


def capture_public(conn, job_id, worker_key, provider):
    from .watch_sources import get_bytes

    job = _authorize(conn, job_id, worker_key)
    tags = {
        "sec": evidence.SEC_TAG,
        "sec_revenue": evidence.SEC_TAG,
        "sec_operating_income": "OperatingIncomeLoss",
    }
    if provider not in tags:
        raise ValueError("Choose sec or sec_operating_income.")
    if not job["issuer_cik"]:
        raise ValueError("EDGAR acquisition requires a verified issuer.")
    cik, tag = job["issuer_cik"], tags[provider]
    url = f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json"
    raw = get_bytes(url, limit=8_000_000)
    received = now()
    rows = evidence._sec_rows(raw, received, cik, tag=tag)
    if not rows:
        raise ValueError("No comparable standalone-quarter filings were available.")
    with _tx(conn):
        _authorize(conn, job_id, worker_key)
        saved = evidence.capture(
            conn,
            instrument_id=job["instrument_id"],
            issuer_cik=cik,
            origin="sec",
            source_url=url,
            title=f"EDGAR {tag} for CIK {cik}",
            raw=raw,
            received_at=received,
            retention="full",
            passages=[dict(locator=loc, text=text, financial=fact) for loc, text, _, fact in rows],
        )
    return {
        **saved,
        "status": "ok",
        "checked_at": received,
        "next": "Open a follow-up to use newly received evidence.",
    }

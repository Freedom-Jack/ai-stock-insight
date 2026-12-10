"""Research cases over a frozen view of public evidence, shared by the workbench and MCP."""

import json
import secrets
from contextlib import nullcontext
from pydantic import TypeAdapter

from . import agent_tasks as tasks, evidence, research_harness as harness
from .db import instant, now, uid, write


def _tx(conn):
    return nullcontext() if conn.in_transaction else write(conn)


def _text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"Invalid {label}.")
    return value.strip()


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


def _schedule(conn, case_id, question, key, cutoff, refs, claim_type=None):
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
    if claim_type is not None and claim_type not in harness.REQUIRES:
        raise ValueError("Unknown research claim type.")
    context = dict(job_id=job, case_id=case_id, question=question, cutoff=cutoff, requested_claim=claim_type)
    tasks.enqueue(conn, "research", context, scope="public", lane="research", stamp=created,
                  ttl=7*86400, ident=job)
    enqueue(conn, "research.requested", job, {"job_id": job, "case_id": case_id, "label": question})
    return {"case_id": case_id, "job_id": job}


def ask(conn, question, *, instrument_id=None, issuer_cik=None, cutoff=None, request_key=None, passage_ids=(), claim_type=None):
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
                or claim_type != _context(conn, old["id"]).get("requested_claim")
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
            if not proven and not instrument_id and isinstance(passage_ids,(list,tuple)):
                proven = conn.execute("""SELECT 1 FROM documents d JOIN passages p ON p.document_id=d.id
                    WHERE d.issuer_cik=? AND d.origin='edgar_8k' AND p.id IN (SELECT value FROM json_each(?))
                    LIMIT 1""",(issuer_cik,json.dumps(passage_ids))).fetchone()
            if not proven:
                raise ValueError("Research requires a verified issuer identity.")
        elif instrument_id:
            issuer_cik = _listing_cik(conn,instrument_id,at)
        conn.execute(
            "INSERT INTO research_cases VALUES(?,?,?,?,?)",
            (case_id, instrument_id, issuer_cik, question, stamp),
        )
        return _schedule(conn, case_id, question, key, instant(cutoff) if cutoff else stamp, passage_ids, claim_type)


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
        return _schedule(conn, case_id, question, key, instant(cutoff) if cutoff else now(), passage_ids, _context(conn, previous[0]).get("requested_claim"))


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
    return tasks.digest(key)


def _result(conn, job):
    saved = json.loads(job["result"])
    citations = [evidence.passage(conn, ref, cutoff=job["cutoff"]) for ref in saved.pop("passage_ids")]
    calculations = []
    for ref in saved.pop("calculation_ids"):
        calc = conn.execute(
            "SELECT result FROM financial_calculations WHERE job_id=? AND id=?", (job["id"], ref)
        ).fetchone()
        calculations.append({"receipt": ref, **json.loads(calc[0])})
    if saved["state"] == "accepted":
        saved.setdefault("conclusion_level", "legacy_ungraded")
    return {**saved, "citations": citations, "calculations": calculations}


def _context(conn, job_id):
    row = conn.execute("SELECT context FROM agent_tasks WHERE id=? AND scope='public' AND kind='research'",
                       (job_id,)).fetchone()
    return json.loads(row[0]) if row else {}


def _authorize(conn, job_id, worker_key, *, planned=True):
    tasks.authorize(conn, "public", job_id, worker_key)
    job = _job(conn, job_id)
    if planned and not job["preflight"]:
        raise ValueError("Record the research preflight before reading evidence or submitting a finding.")
    return job


def task_context(conn, context):
    job = _job(conn, context["job_id"])
    frozen_plan = json.loads(job["preflight"]) if job["preflight"] else None
    return {**context, "issuer_cik":job["issuer_cik"], "instrument_id":job["instrument_id"],
            "plan":frozen_plan, "plan_schema":harness.Plan.model_json_schema(),
            "result_schema":TypeAdapter(harness.Finding | harness.Gap).json_schema(),
            "instructions":"Use plan_research(task_id, lease, plan) before reading or comparing evidence. "
                           "Use list_evidence, read_evidence and compare_financials with task_id and lease. "
                           "Submit a finding or an empty-evidence gap via submit_task."}


def preflight(conn, task_id, lease, plan):
    proposal = harness.Plan.model_validate(plan).model_dump()
    with _tx(conn):
        job = _authorize(conn, task_id, lease, planned=False)
        requested = _context(conn, task_id).get("requested_claim")
        if requested and proposal["claim_type"] != requested:
            raise ValueError("Claim type differs from the commissioned research question.")
        if job["preflight"]:
            saved = json.loads(job["preflight"])
            if any(saved[k] != v for k,v in proposal.items()) or saved.get("legacy"):
                raise ValueError("Frozen plan is immutable. Open a follow-up for a different method.")
            return saved
        origins = [s["origin"] for s in _sources(conn,job,origins_only=True)]
        manifests = [harness.capability(origin) for origin in origins]
        saved = dict(**proposal, sources=manifests, cutoff=job["cutoff"], planned_at=now(),
                     **harness.assess(proposal["claim_type"], manifests))
        conn.execute("UPDATE research_jobs SET preflight=? WHERE id=?", (tasks.encoded(saved),task_id))
        return saved


def claim(conn, job_id, worker_key):
    """Compatibility adapter for v1 clients. The task queue owns even this lease."""
    owner = _worker(worker_key)
    with _tx(conn):
        job = _job(conn, job_id)
        if job["state"] in ("accepted","gap"):
            return {"state":job["state"], "case_id":job["case_id"]}
        row = conn.execute("SELECT * FROM agent_tasks WHERE id=? AND scope='public' AND kind='research'",
                           (job_id,)).fetchone()
        if row["state"] == "leased" and row["lease_until"] > tasks.now() and row["lease"] == owner:
            until = row["lease_until"]
        else:
            claimed = tasks.claim_selected(conn, "public", "research", job_id, worker_key)
            if not claimed:
                raise ValueError("Research lease unavailable.")
            until = claimed["lease_until"]
            if not job["preflight"] and not _context(conn,job_id).get("requested_claim"):
                conn.execute("UPDATE research_jobs SET preflight=? WHERE id=?",
                             (tasks.encoded(dict(legacy=True, claim_type="unclassified", ceiling="exploratory",
                                                 cutoff=job["cutoff"])),job_id))
        return dict(job_id=job_id, state="running", lease_until=until,
                    **{k:job[k] for k in ("case_id","question","cutoff","instrument_id","issuer_cik")})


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
    return _sources(conn, _authorize(conn, job_id, worker_key))


def _sources(conn, job, *, origins_only=False):
    job_id = job["id"]
    fields = "DISTINCT d.origin" if origins_only else "p.id,d.title,p.locator,d.source_url,d.origin"
    order = (" ORDER BY d.origin" if origins_only else
             " ORDER BY EXISTS(SELECT 1 FROM job_passages a WHERE a.job_id=:job AND a.passage_id=p.id AND a.assigned=1) DESC, d.seq DESC,p.rowid LIMIT 200")
    return [
        dict(r)
        for r in conn.execute(
            f"""SELECT {fields} FROM passages p JOIN documents d ON d.id=p.document_id
        WHERE d.seq<=:frozen_seq AND d.received_at<=:cutoff AND p.available_at<=:cutoff
        AND (d.published_at IS NULL OR d.published_at<=:cutoff) AND ((:instrument_id IS NULL AND :issuer_cik IS NULL)
            OR d.issuer_cik=:issuer_cik OR (d.instrument_id=:instrument_id AND
            (d.issuer_cik IS NULL OR :issuer_cik IS NULL OR d.issuer_cik=:issuer_cik)) OR EXISTS(
            SELECT 1 FROM job_passages a WHERE a.job_id=:job AND a.passage_id=p.id AND a.assigned=1))""" + order,
            {**job, "job":job_id},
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


def apply(conn, row, context, result, stamp):
    job = _job(conn, row["id"])
    if "reason" in result:
        gap = harness.Gap.model_validate(result)
        if _sources(conn, job):
            raise ValueError("Eligible evidence exists. Inspect it before submitting a research result.")
        saved = dict(state="gap", gap_code="no_eligible_evidence", **gap.model_dump(),
                     passage_ids=[], calculation_ids=[])
    else:
        if not job["preflight"]:
            raise ValueError("Research preflight required.")
        finding = harness.Finding.model_validate(result)
        refs, calcs = finding.passage_ids, finding.calculation_ids
        if len(set(refs)) != len(refs) or len(set(calcs)) != len(calcs):
            raise ValueError("Duplicate research reference.")
        if not calcs and not finding.hypothesis.strip():
            raise ValueError("Supply a research conclusion.")
        passages = []
        for ref in refs:
            if not conn.execute("SELECT 1 FROM job_passages WHERE job_id=? AND passage_id=? AND was_read=1",
                                (job["id"], ref)).fetchone():
                raise ValueError("A citation must be read by the assigned worker.")
            passages.append(_passage(conn, job, ref))
        for ref in calcs:
            pair = conn.execute("SELECT current_ref,baseline_ref FROM financial_calculations WHERE job_id=? AND id=?",
                                (job["id"], ref)).fetchone()
            if not pair or not set(pair).issubset(refs):
                raise ValueError("A calculation must cite both inputs from this assignment.")
        plan = json.loads(job["preflight"])
        audit = harness.audit(plan, finding, passages)
        saved = dict(state="accepted", **finding.model_dump(exclude={"sample","conclusion_level","rival_status","rival_passage_ids"}),
                     preflight=plan, audit=audit, conclusion_level=audit["level"])
    _finish(conn, job, saved, stamp)


def _finish(conn, job, result, stamp):
    result.update(job_id=job["id"], case_id=job["case_id"], cutoff=job["cutoff"])
    conn.execute("UPDATE research_jobs SET state=?,result=?,accepted_at=? WHERE id=?",
                 (result["state"], tasks.encoded(result), stamp, job["id"]))
    conn.execute("UPDATE outbox SET active=0 WHERE id=?", (job["id"],))
    conn.execute("UPDATE deliveries SET state='retired' WHERE event_id=? AND state IN ('pending','sending')",
                 (job["id"],))


def expired(conn, task_id, stamp):
    _finish(conn, _job(conn,task_id), dict(state="gap", gap_code="worker_timeout",
            reason="Research assignment expired before a result was accepted.",
            next_check="Open a follow-up to retry.", passage_ids=[], calculation_ids=[]), stamp)


def _legacy_submit(conn, job_id, worker_key, result, old_selection):
    job = _job(conn, job_id)
    if job["selection_hash"] and job["state"] in ("accepted","gap"):
        if tasks.digest(old_selection) == job["selection_hash"] and secrets.compare_digest(job["owner"],_worker(worker_key)):
            return _result(conn, job)
        raise ValueError("This historical result is immutable.")
    tasks.submit(conn,"public",job_id,worker_key,result,apply)
    return _result(conn, _job(conn,job_id))


def accept(conn, job_id, worker_key, passage_ids, calculation_ids, hypothesis, alternative, next_check):
    result = dict(passage_ids=passage_ids, calculation_ids=calculation_ids, hypothesis=hypothesis,
                  alternative=alternative, next_check=next_check)
    return _legacy_submit(conn,job_id,worker_key,result,json.dumps(list(result.values()),ensure_ascii=False))


def close_gap(conn, job_id, worker_key, reason, next_check):
    return _legacy_submit(conn,job_id,worker_key,dict(reason=reason,next_check=next_check),
                          json.dumps(["gap",reason,next_check]))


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

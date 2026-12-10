"""Research cases over a frozen view of public evidence, shared by the workbench and MCP."""

import json
import secrets
from contextlib import nullcontext
from pydantic import TypeAdapter

from . import agent_tasks as tasks, evidence, external_tools, research_harness as harness, reviews, stress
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
            if not issuer_cik and cutoff is None:
                # Today's workbench selection can have been verified after its snapshot was accepted.
                binding = conn.execute("""SELECT i.cik FROM instruments i JOIN watchlist_members m ON m.instrument_id=i.id
                    JOIN watchlists w ON w.active_snapshot_id=m.snapshot_id WHERE i.id=? AND i.resolution_status='resolved'
                    LIMIT 1""", (instrument_id,)).fetchone()
                issuer_cik = binding[0] if binding else None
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
        captures = conn.execute("""SELECT a.tool,a.document_id,a.checked_at,d.source_url,d.version_hash
            FROM research_acquisitions a JOIN documents d ON d.id=a.document_id WHERE job_id=?
            ORDER BY checked_at,document_id""", (job["id"],))
        jobs.append({**dict(job), "acquisitions": [dict(row) for row in captures],
                     "result": _result(conn, job) if job["result"] else None})
    return {**dict(row), "case_id": case_id, "jobs": jobs, "review_conditions": reviews.records(conn, case_id)}


def _job(conn, ident):
    row = conn.execute(
        """SELECT j.*,c.instrument_id,c.issuer_cik,
        (SELECT trigger_key FROM review_runs r WHERE (r.job_id=j.id OR r.evidence_job=j.id)
         AND r.event_id IS NOT NULL) AS filing_accession
        FROM research_jobs j JOIN research_cases c ON c.id=j.case_id WHERE j.id=?""",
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
    scenario = (frozen_plan or {}).get("claim_type", context.get("requested_claim")) == "stress_scenario"
    return {**context, "issuer_cik":job["issuer_cik"], "instrument_id":job["instrument_id"],
            **reviews.context(conn, job["id"], bool(frozen_plan)),
            "plan":frozen_plan, "plan_schema":harness.Plan.model_json_schema(),
            "result_schema":(harness.ScenarioReview.model_json_schema() if scenario else
                             TypeAdapter(harness.Finding | harness.Gap).json_schema()),
            "instructions":("Freeze a stress_scenario plan with hypothetical inputs. Inspect the computed paths in "
                            "plan.projection before submitting alternative and next_check." if scenario else
                           "Use plan_research(task_id, lease, plan) before reading or comparing evidence. "
                           "Use list_evidence, read_evidence and compare_financials with task_id and lease. "
                           "For a filing review, inspect review.prior_finding and capture_public(sec_filing) for the "
                           "trigger accession. Review its primary text in the returned evidence_job. "
                           "Discover eligible acquisitions with list_research_tools. Use capture_public after planning; "
                           "new material is citable in a follow-up with a new cutoff. "
                           "Submit a finding or an empty-evidence gap via submit_task.")}


def preflight(conn, task_id, lease, plan):
    model = harness.Plan.model_validate(plan)
    proposal = model.model_dump(exclude_none=True)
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
        manifests = ([stress.CAPABILITY] if model.stress_inputs else
                     [harness.capability(s["origin"]) for s in _sources(conn,job,origins_only=True)])
        saved = dict(**proposal, sources=manifests, cutoff=job["cutoff"], planned_at=now(),
                     **harness.assess(proposal["claim_type"], manifests))
        if model.stress_inputs:
            saved["projection"] = stress.calculate(model.stress_inputs)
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


# A later edition of an issuer case can cite unscoped literature fetched for that case.
# Both the document and its first case receipt must belong to the frozen view.
_ACQUIRED = """SELECT 1 FROM research_acquisitions a JOIN research_jobs owner ON owner.id=a.job_id
    WHERE owner.case_id=:case_id AND owner.ordinal<:ordinal AND a.checked_at<=:cutoff AND a.document_id="""


def _passage(conn, job, ref):
    item = evidence.passage(conn, ref, cutoff=job["cutoff"])
    assigned = conn.execute(
        "SELECT 1 FROM job_passages WHERE job_id=? AND passage_id=? AND assigned=1", (job["id"], ref)
    ).fetchone()
    if item["seq"] > job["frozen_seq"] or (not _belongs(job, item) and not assigned and
            not conn.execute(_ACQUIRED + ":document_id", {**job, "document_id":item["document_id"]}).fetchone()):
        raise ValueError("Passage outside the job scope.")
    return item


def sources(conn, job_id, worker_key, query=None):
    if query is not None:
        query = _text(query, "local evidence search", 160)
    return _sources(conn, _authorize(conn, job_id, worker_key), query=query)


def _sources(conn, job, *, origins_only=False, query=None, received_after=None):
    job_id = job["id"]
    fields = "DISTINCT d.origin" if origins_only else "p.id,d.title,p.locator,d.source_url,d.origin"
    search_filter = ""
    if query:
        match = "instr(lower(p.text),lower(:query))"
        search_filter = f" AND {match}>0"
        fields += f",substr(p.text,max(1,{match}-60),240) AS preview"
    order = (" ORDER BY d.origin" if origins_only else
             " ORDER BY EXISTS(SELECT 1 FROM job_passages a WHERE a.job_id=:job AND a.passage_id=p.id AND a.assigned=1) DESC, d.seq DESC,p.rowid LIMIT 200")
    return [
        dict(r)
        for r in conn.execute(
            f"""SELECT {fields} FROM passages p JOIN documents d ON d.id=p.document_id
        WHERE d.seq<=:frozen_seq AND d.received_at<=:cutoff AND p.available_at<=:cutoff
        AND (:received_after IS NULL OR max(d.received_at,p.available_at,coalesce(d.published_at,''))>:received_after)
        AND (d.published_at IS NULL OR d.published_at<=:cutoff) AND ((:instrument_id IS NULL AND :issuer_cik IS NULL)
            OR d.issuer_cik=:issuer_cik OR (d.instrument_id=:instrument_id AND
            (d.issuer_cik IS NULL OR :issuer_cik IS NULL OR d.issuer_cik=:issuer_cik)) OR EXISTS(
            SELECT 1 FROM job_passages a WHERE a.job_id=:job AND a.passage_id=p.id AND a.assigned=1)
            OR EXISTS({_ACQUIRED}d.id))""" + search_filter + order,
            {**job, "job":job_id, "query":query, "received_after":received_after},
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
    plan = json.loads(job["preflight"] or "{}")
    filing = None
    if job["filing_accession"]:
        filing = conn.execute("""SELECT e.url FROM review_runs r JOIN event_versions e
            ON (e.event_id,e.version)=(r.event_id,r.event_version) WHERE r.job_id=? OR r.evidence_job=?""",
                              (job["id"], job["id"])).fetchone()[0]
    if plan.get("claim_type") == "stress_scenario":
        review = harness.ScenarioReview.model_validate(result)
        gap = plan["projection"]["paths"]["gap"]
        breaches = sum(s["first_shortfall_day"] is not None for s in gap.values())
        saved = dict(state="accepted", **review.model_dump(), preflight=plan, conclusion_level="scenario_only",
                     hypothesis=f"假设跳空下跌 {plan['stress_inputs']['decline_pct']}% 时，四种方案中有 {breaches} 种触及资金缺口。",
                     audit=dict(return_signal_validated=False, limitations=plan["projection"]["limitations"]),
                     passage_ids=[], calculation_ids=[])
    elif "reason" in result:
        gap = harness.Gap.model_validate(result)
        code = "no_eligible_evidence"
        if filing:
            code = "missing_trigger_filing"
            available = conn.execute("""SELECT 1 FROM documents WHERE origin='sec_filing' AND source_url=?
                AND issuer_cik=? AND received_at<=? AND seq<=? LIMIT 1""",
                                     (filing, job["issuer_cik"], job["cutoff"], job["frozen_seq"])).fetchone()
        else:
            prior = conn.execute("""SELECT j.cutoff FROM review_runs r JOIN research_jobs j ON j.id=r.prior_job
                                    WHERE r.job_id=? AND r.trigger_key='deadline'""", (job["id"],)).fetchone()
            if prior:
                code = "no_new_evidence"
            available = _sources(conn, job, origins_only=True, received_after=prior[0] if prior else None)
        if available:
            raise ValueError("Eligible evidence exists. Inspect it before submitting a research result.")
        saved = dict(state="gap", gap_code=code, **gap.model_dump(),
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
        if filing and not any(p["origin"] == "sec_filing" and p["source_url"] == filing and
                              p["issuer_cik"] == job["issuer_cik"] for p in passages):
            raise ValueError("Cite the triggered primary filing or record the missing filing as a gap.")
        for ref in calcs:
            pair = conn.execute("SELECT current_ref,baseline_ref FROM financial_calculations WHERE job_id=? AND id=?",
                                (job["id"], ref)).fetchone()
            if not pair or not set(pair).issubset(refs):
                raise ValueError("A calculation must cite both inputs from this assignment.")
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
    reviews.publish(conn, job, result, stamp)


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


def list_research_tools(conn, job_id, worker_key, query="", after=""):
    job = _authorize(conn, job_id, worker_key, planned=False)
    return external_tools.discover(job, query, after)


def capture_public(conn, job_id, worker_key, provider, reference=None):
    job = _authorize(conn, job_id, worker_key)
    tool, document = external_tools.acquire(conn, job, provider, reference)
    with _tx(conn):
        _authorize(conn, job_id, worker_key)
        if document.get("status") == "gap":
            return dict(**document, provider=tool.name, cutoff=job["cutoff"])
        saved = evidence.capture(conn, **document, origin=tool.origin, retention="full",
                                 instrument_id=job["instrument_id"] if document.get("issuer_cik") else None)
        stamp = now()
        conn.execute("""INSERT INTO research_acquisitions VALUES(?,?,?,?)
                        ON CONFLICT(job_id,document_id,tool) DO NOTHING""",
                     (job_id, saved["document_id"], tool.name, stamp))
        if job["filing_accession"] and tool.name == "sec_filing":
            follow = reviews.captured_filing(conn, job, saved, stamp)
            if follow:
                return dict(**saved, status="ok", provider=tool.name, cutoff=job["cutoff"],
                            checked_at=document["received_at"], evidence_job=follow)
    return dict(**saved, status="ok", provider=tool.name, cutoff=job["cutoff"], checked_at=document["received_at"],
                next="Open a follow-up to use newly received evidence.")

"""Research cases over a frozen view of public evidence, shared by the workbench and MCP."""

import json
import re
import secrets
from contextlib import nullcontext
from pydantic import TypeAdapter

from . import agent_tasks as tasks, evidence, external_tools, research_harness as harness, research_queries, reviews, stress, studies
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


def _schedule(conn, case_id, question, key, cutoff, refs, claim_type=None, public_keywords=(), reuse_job=None,
              *, allow_advance=False, evidence_parent=None, assigned_only=False):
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
    if assigned_only:
        if not refs or claim_type not in ("fact_check","operating_mechanism") or allow_advance:
            raise ValueError("A fixed comparison requires assigned evidence and a compatible question.")
        context["assigned_only"] = True
    if public_keywords:
        context["public_keywords"] = public_keywords
    if reuse_job:
        context["reuse_job"] = reuse_job
    if allow_advance:
        context["allow_advance"] = True
    if evidence_parent:
        context["evidence_parent"] = evidence_parent
    tasks.enqueue(conn, "research", context, scope="public", lane="research", stamp=created,
                  ttl=7*86400, ident=job)
    enqueue(conn, "research.requested", job, {"job_id": job, "case_id": case_id, "label": question})
    return {"case_id": case_id, "job_id": job}


def ask(conn, question, *, instrument_id=None, issuer_cik=None, cutoff=None, request_key=None, passage_ids=(),
        claim_type=None, public_keywords=None, _reuse=None, _assigned_only=False):
    question = _text(question, "question", 2000)
    terms = research_queries.keywords.validate_python([] if public_keywords is None else public_keywords, strict=True)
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
                or terms != _context(conn, old["id"]).get("public_keywords", [])
                or _reuse != _context(conn, old["id"]).get("reuse_job")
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
                JOIN watchlists w ON w.active_snapshot_id=m.snapshot_id WHERE i.cik=? AND i.resolution_status IN ('resolved','issuer_matched')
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
                    JOIN watchlists w ON w.active_snapshot_id=m.snapshot_id WHERE i.id=? AND i.resolution_status IN ('resolved','issuer_matched')
                    LIMIT 1""", (instrument_id,)).fetchone()
                issuer_cik = binding[0] if binding else None
        conn.execute(
            "INSERT INTO research_cases VALUES(?,?,?,?,?)",
            (case_id, instrument_id, issuer_cik, question, stamp),
        )
        return _schedule(conn, case_id, question, key, instant(cutoff) if cutoff else stamp, passage_ids, claim_type, terms, _reuse,
                         allow_advance=cutoff is None and not _assigned_only,assigned_only=_assigned_only)


def methods(conn):
    """Latest completed use of each frozen method, with no grant of access to the original company."""
    results, seen = [], set()
    for row in conn.execute("""SELECT id,case_id,question,preflight,cutoff FROM research_jobs
            WHERE state='accepted' AND json_extract(preflight,'$.method') IS NOT NULL
            AND json_extract(result,'$.method_gap') IS NULL ORDER BY accepted_at DESC,rowid DESC"""):
        plan = json.loads(row["preflight"])
        key = plan["design_hash"]
        if key not in seen:
            results.append(dict(job_id=row["id"],case_id=row["case_id"],question=row["question"],
                                cutoff=row["cutoff"],design_hash=key,**studies.recipe(plan)))
            seen.add(key)
    return results


def reuse_method(conn, source_job, instrument_id, question, request_key):
    with _tx(conn):
        source = _job(conn,source_job)
        design = json.loads(source["preflight"] or "{}")
        if source["state"]!="accepted" or not design.get("method") or json.loads(source["result"]).get("method_gap"):
            raise ValueError("Choose a completed study with a reusable method.")
        target = conn.execute("""SELECT i.cik,i.ticker FROM instruments i JOIN watchlist_members m ON m.instrument_id=i.id
            JOIN watchlists w ON w.active_snapshot_id=m.snapshot_id WHERE i.id=?
            AND i.resolution_status IN ('resolved','issuer_matched')""",(instrument_id,)).fetchone()
        if not target or not target[0]:
            raise ValueError("Choose an active issuer with verified identity.")
        refs = []
        if design["method"]["calculator"]=="delayed_entry.v1":
            from . import event_studies
            refs = event_studies.company_panel(conn,source,target["ticker"],target["cik"])
        return ask(conn,question,instrument_id=instrument_id,issuer_cik=target[0],request_key=request_key,
                   claim_type=design["claim_type"],_reuse=source_job,passage_ids=refs)


def _required_recipe(conn, job_id):
    context = _context(conn,job_id)
    if context.get("evidence_parent"):
        return studies.recipe(json.loads(_job(conn,context["evidence_parent"])["preflight"]))
    source = context.get("reuse_job")
    if not source:
        row = conn.execute("SELECT origin_job FROM review_runs WHERE job_id=? OR evidence_job=?",
                           (job_id,job_id)).fetchone()
        source = row[0] if row else None
    if source:
        plan = json.loads(_job(conn,source)["preflight"])
        if plan.get("method"):
            return studies.recipe(plan)


def follow_up(conn, case_id, question, request_key, *, cutoff=None, passage_ids=None, public_keywords=None):
    question = _text(question, "question", 2000)
    terms = research_queries.keywords.validate_python([] if public_keywords is None else public_keywords, strict=True)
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
                or terms != _context(conn, old["id"]).get("public_keywords", [])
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
        return _schedule(conn, case_id, question, key, instant(cutoff) if cutoff else now(), passage_ids,
                         _context(conn, previous[0]).get("requested_claim"), terms,allow_advance=cutoff is None)


def _advance(conn,row,context,result,stamp):
    if row["kind"]!="research" or not context.get("allow_advance") or context.get("evidence_parent"):
        raise ValueError("Only an original, current public research assignment can continue once.")
    job = _job(conn,row["id"])
    plan = json.loads(job["preflight"] or "{}")
    if (not plan.get("claim_type") or plan.get("legacy") or plan.get("stress_inputs") or
            job["filing_accession"] or job["cutoff"]>=stamp):
        raise ValueError("Use a current non-scenario preflight. Filing reviews use their trigger capture.")
    if job["instrument_id"] and job["issuer_cik"] and not conn.execute("""SELECT 1 FROM instruments
            WHERE id=? AND cik=? AND resolution_status IN ('resolved','issuer_matched')""",
            (job["instrument_id"],job["issuer_cik"])).fetchone():
        raise ValueError("The commissioned issuer must still match the listing.")
    run = conn.execute("""SELECT h.evidence_job,r.state,r.due_at,h.trigger_key FROM review_runs h
              JOIN review_rules r ON h.origin_job=r.origin_job WHERE h.job_id=?""",(job["id"],)).fetchone()
    if run and (run["evidence_job"] or run["state"]=="stopped" or
                run["trigger_key"]!="deadline" and run["due_at"]<=stamp):
        raise ValueError("Review cannot open another edition.")
    acquired = conn.execute("""SELECT p.id,d.seq FROM research_acquisitions a
        JOIN documents d ON d.id=a.document_id JOIN passages p ON p.document_id=d.id
        WHERE a.job_id=:id AND a.checked_at<=:at AND d.received_at<=:at AND p.available_at<=:at
          AND (d.published_at IS NULL OR d.published_at<=:at)
          AND (d.seq>:frozen_seq OR d.received_at>:cutoff OR p.available_at>:cutoff)
          AND (d.issuer_cik IS NULL OR d.issuer_cik=:issuer_cik)
        GROUP BY d.seq HAVING min(p.rowid) IS NOT NULL ORDER BY d.seq""",dict(job,at=stamp)).fetchall()
    if not acquired:
        raise ValueError("Capture new public material for this job before continuing.")
    refs = [r[0] for r in conn.execute("SELECT passage_id FROM job_passages WHERE job_id=? AND assigned=1",(job["id"],))]
    # Unpinned pages remain searchable in the same case. Never grant fresh external search terms.
    refs += [r["id"] for r in acquired[:32-len(refs)]]
    follow = _schedule(conn,job["case_id"],job["question"],"captures:"+job["id"],stamp,refs,plan["claim_type"],
                       reuse_job=context.get("reuse_job"),evidence_parent=job["id"])
    ident = follow["job_id"]
    if run:
        conn.execute("UPDATE review_runs SET evidence_job=? WHERE job_id=?",(ident,job["id"]))
    conn.execute("INSERT OR IGNORE INTO assisted_tasks SELECT ?,? FROM assisted_tasks WHERE task_id=?",
                 (ident,stamp,job["id"]))
    _finish(conn,job,dict(state="gap",gap_code="new_edition",preflight=plan,
             reason="本期截止后取得原件，已另开一期复查。",next_check="按同一方法核对新材料。",
             passage_ids=[],calculation_ids=[],evidence_job=ident),stamp)


def continue_research(conn,task_id,lease):
    """Complete an acquisition-only task and atomically freeze one successor. Same-lease retries are safe."""
    tasks.submit(conn,"public",task_id,lease,{"advance":"captured_evidence"},_advance)
    saved = json.loads(_job(conn,task_id)["result"])
    return dict(state="done",evidence_job=saved["evidence_job"],next="Use claim_task for the queued edition.")


def list_cases(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM research_cases ORDER BY created_at DESC,id")]


def case(conn, case_id):
    from . import observations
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
                     "observations":observations.status(conn,job["id"]),
                     "reuse_job":_context(conn,job["id"]).get("reuse_job"),
                     "result": _result(conn, job) if job["result"] else None})
    return {**dict(row), "case_id": case_id, "jobs": jobs, "review_conditions": reviews.records(conn, case_id)}


def _job(conn, ident):
    row = conn.execute(
        """SELECT j.*,c.instrument_id,c.issuer_cik,
        coalesce((SELECT json_extract(t.context,'$.assigned_only') FROM agent_tasks t
                  WHERE t.id=j.id AND t.kind='research' AND t.scope='public'),0) AS assigned_only,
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


def _source_links(conn, citations, cutoff):
    """An archived feed and the article it links to have different coverage."""
    by_id = {p["id"]:p for p in citations}
    if not by_id:
        return
    for row in conn.execute("""SELECT x.passage_id,e.url FROM event_evidence x
        JOIN event_versions e USING(event_id,version) WHERE x.passage_id IN (SELECT value FROM json_each(?))
          AND e.url IS NOT NULL AND x.witness_source=e.source_id AND e.received_at<=?
          AND (e.published_at IS NULL OR e.published_at<=?) ORDER BY e.received_at""",
        (json.dumps(list(by_id)),cutoff,cutoff)):
        ref = by_id[row[0]]
        if row[1].startswith(("https://","http://")) and ref["source_url"]!=row[1]:
            ref.setdefault("article_url",row[1])


def _other_links(result,citations):
    """Flag explicit URLs outside the frozen references. This is not a semantic fact check."""
    content = " ".join(result.get(k) or "" for k in ("hypothesis","alternative","next_check"))
    for check in result.get("fact_checks", result.get("checks", [])):
        content += " " + check["quote"] + " " + (check.get("statement") or "")
    if "http" not in content.lower():
        return []
    links = {url.rstrip(".,:;!?)】）]") for url in re.findall(r"""https?://[^\s<>"'，。！？；、（）【】]+""",content,re.I)}
    return sorted(links-{ref.get(k) for ref in citations for k in ("source_url","article_url")})


def _result(conn, job):
    saved = json.loads(job["result"])
    orphan = studies.unlinked(conn,job["id"],saved)
    if orphan:
        saved["unlinked_calculation"] = orphan
    citations = [evidence.passage(conn, ref, cutoff=job["cutoff"]) for ref in saved.pop("passage_ids")]
    _source_links(conn,citations,job["cutoff"])
    if links:=_other_links(saved,citations):
        saved["unverified_links"] = links
    calculations = []
    for ref in saved.pop("calculation_ids"):
        calc = conn.execute(
            "SELECT result FROM financial_calculations WHERE job_id=? AND id=?", (job["id"], ref)
        ).fetchone()
        calculations.append({"receipt": ref, **json.loads(calc[0])})
    if saved["state"] == "accepted":
        saved.setdefault("conclusion_level", "legacy_ungraded")
    if saved.get("study_id"):
        saved["study"] = studies.receipt(conn,job["id"],saved["study_id"])
    if calculations and _context(conn,job["id"]).get("assigned_only"):
        from . import operating
        saved["derived"] = operating.combine(calculations)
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
    required = _required_recipe(conn,job["id"])
    claim = (frozen_plan or required or {}).get("claim_type", context.get("requested_claim"))
    scenario = claim == "stress_scenario"
    calculator = ((frozen_plan or required or {}).get("method") or {}).get("calculator")
    outcome = (harness.FactReview if claim == "fact_check" else harness.Finding) | harness.Gap
    if context.get("allow_advance"):
        outcome = outcome | harness.ContinueWithEvidence
    review = ("For fact_check, supply checks instead of hypothesis. Quote one contiguous extract per check "
              "with passage_id and context for subject, date, units and planned vs achieved status. "
              "Use supported only for verbatim text. Include statement for interpretation (including translations), "
              "contradicted or insufficient. Specify missing originals or independent review in next_check. ")
    fixed_evidence = (review if claim == "fact_check" else
                      "Call compare_financials for every matched financial pair and include each receipt in calculation_ids. "
                      "Use its derived ratios and differences, preserving the periods. Do not estimate any additional figures. ")
    fixed = ("Use plan_research with the requested claim, competing explanation and falsifier. "
             "This is a closed comparison. Use list_evidence and read_evidence on ALL assigned passages. "
             f"Cite every passage, including irrelevant or contradictory ones. {fixed_evidence}"
             "No discovery, new captures, external links, outside knowledge or method selection. "
             "Explain limitations, distinguish publication from local receipt, and submit_task.")
    result_fields = (review + "Only copy passage_ids from run_study.submission_fields. " if claim == "fact_check"
                     else "Add hypothesis and cite all supporting passages. ")
    return {**context, "issuer_cik":job["issuer_cik"], "instrument_id":job["instrument_id"],
            **reviews.context(conn, job["id"], bool(frozen_plan)),
            "plan":frozen_plan, "plan_schema":harness.Plan.model_json_schema(),"required_plan":required,
            "calculation_schema":studies.schema(calculator),
            "required_inputs":studies.requirements(conn,job["id"]),
            "result_schema":(harness.ScenarioReview.model_json_schema() if scenario else
                             TypeAdapter(outcome).json_schema()),
            "instructions":(fixed if job["assigned_only"] else
                            "Freeze a stress_scenario plan with hypothetical inputs. Inspect the computed paths in "
                            "plan.projection before submitting alternative and next_check." if scenario else
                           "If present use required_plan unchanged. Use plan_research(task_id, lease, plan) before reading or comparing evidence. "
                           "Refresh task_context after planning for the applicable result_schema. "
                           "For a calculator use run_study(inputs) with the calculation_schema and required_inputs. "
                           "When run_study returns a calculation, copy submission_fields into result. "
                           f"{result_fields}Add alternative and next_check, then submit_task. "
                           "Even a partial calculation needs its study_id. Use method_gap only if no calculation ran. "
                           "Missing returns and predictive evidence limit interpretation, not the historical count. "
                           "Use list_evidence, read_evidence and compare_financials with task_id and lease. "
                           "For a filing review, inspect review.prior_finding and capture_public(sec_filing) for the "
                           "trigger accession. Review its primary text in the returned evidence_job. "
                           "Discover with list_research_tools, then describe_research_tool for the selected inputSchema. "
                           "After planning use capture_public(provider, arguments) with those fields. "
                           "For an ownership review, use sec_disclosures over the single UTC day in the trigger, "
                           "then collect each ownership_position in that index. "
                           "If allow_advance is true, submit_task with result {\"advance\":\"captured_evidence\"} "
                           "once after all new captures. It closes the lease and queues one same-plan "
                           "edition. For a returned evidence_job from sec_filing, use that dedicated edition. "
                           "Submit a finding or an empty-evidence gap via submit_task.")}


def preflight(conn, task_id, lease, plan):
    model = harness.Plan.model_validate(plan)
    proposal = model.model_dump(exclude_none=True)
    with _tx(conn):
        job = _authorize(conn, task_id, lease, planned=False)
        requested = _context(conn, task_id).get("requested_claim")
        if requested and proposal["claim_type"] != requested:
            raise ValueError("Claim type differs from the commissioned research question.")
        if job["assigned_only"] and model.method:
            raise ValueError("Review the assigned passages directly, without a separate method.")
        required = _required_recipe(conn,task_id)
        if required and required!=proposal:
            raise ValueError("Use the frozen required_plan or open a separate study for a different design.")
        if job["preflight"]:
            saved = json.loads(job["preflight"])
            if studies.recipe(saved)!=proposal or saved.get("legacy"):
                raise ValueError("Frozen plan is immutable. Open a follow-up for a different method.")
            return saved
        manifests = ([stress.CAPABILITY] if model.stress_inputs else
                     [harness.capability(s["origin"]) for s in _sources(conn,job,origins_only=True)])
        saved = dict(**proposal, sources=manifests, cutoff=job["cutoff"], planned_at=now(),
                     **harness.assess(proposal["claim_type"], manifests))
        if model.stress_inputs:
            saved["projection"] = stress.calculate(model.stress_inputs)
        if model.method:
            saved["design_hash"] = tasks.digest(tasks.encoded(proposal))
            saved["calculation_schema"] = studies.schema(model.method.calculator)
            available = studies.available(conn,job,model.method.calculator)
            if available:
                saved["available_inputs"] = available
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
    if item["seq"] > job["frozen_seq"] or (job["assigned_only"] and not assigned) or (not _belongs(job, item) and not assigned and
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
        AND (NOT :assigned_only OR EXISTS(SELECT 1 FROM job_passages a WHERE a.job_id=:job
                                      AND a.passage_id=p.id AND a.assigned=1))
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
        job = _authorize(conn, job_id, worker_key)
        item = _passage(conn, job, passage_id)
        _source_links(conn,[item],job["cutoff"])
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
        if job["assigned_only"]:
            from . import operating
            rows = conn.execute("SELECT id,result FROM financial_calculations WHERE job_id=? ORDER BY rowid",(job_id,))
            result["derived"] = operating.combine([dict(receipt=r[0],**json.loads(r[1])) for r in rows])
        return {"receipt": ref, **result}


def run_study(conn,task_id,lease,inputs):
    job = _authorize(conn,task_id,lease)
    key,arguments,result = studies.calculate(conn,job,inputs,lambda ident:_passage(conn,job,ident))
    with _tx(conn):
        _authorize(conn,task_id,lease)
        for ref in result["sources"]:
            _mark_read(conn,task_id,ref["id"])
        return studies.save(conn,task_id,key,arguments,result)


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
        saved = dict(state="gap", gap_code=code, **gap.model_dump(),preflight=plan,
                     passage_ids=[], calculation_ids=[])
    else:
        if not job["preflight"]:
            raise ValueError("Research preflight required.")
        review = harness.FactReview.model_validate(result) if plan["claim_type"] == "fact_check" else None
        finding = review.finding() if review else harness.Finding.model_validate(result)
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
        if job["assigned_only"]:
            required = {v[0] for v in conn.execute(
                "SELECT passage_id FROM job_passages WHERE job_id=? AND assigned=1",(job["id"],))}
            if required!=set(refs):
                raise ValueError("Read and cite all assigned passages, including any without new information.")
            _source_links(conn,passages,job["cutoff"])
            if _other_links(result,passages):
                raise ValueError("Remove URLs outside the assigned evidence and base conclusions on the frozen excerpts.")
            if plan["claim_type"]=="operating_mechanism":
                covered = set()
                for pair in conn.execute("""SELECT current_ref,baseline_ref FROM financial_calculations
                    WHERE job_id=? AND id IN (SELECT value FROM json_each(?))""",(job["id"],json.dumps(calcs))):
                    covered.update(pair)
                if covered!=required:
                    raise ValueError("Compare every assigned financial pair and include all receipts in calculation_ids.")
        if filing and not any(p["origin"] == "sec_filing" and p["source_url"] == filing and
                              p["issuer_cik"] == job["issuer_cik"] for p in passages):
            raise ValueError("Cite the triggered primary filing or record the missing filing as a gap.")
        for ref in calcs:
            pair = conn.execute("SELECT current_ref,baseline_ref FROM financial_calculations WHERE job_id=? AND id=?",
                                (job["id"], ref)).fetchone()
            if not pair or not set(pair).issubset(refs):
                raise ValueError("A calculation must cite both inputs from this assignment.")
        study_inputs = studies.verify(conn,job,plan,finding)
        if review and set(refs) - study_inputs - {check.passage_id for check in review.checks}:
            raise ValueError("Use a check for each cited passage outside the study receipt.")
        audit = harness.audit(plan, finding, passages)
        saved = dict(state="accepted", **finding.model_dump(exclude_none=True,exclude={"sample","conclusion_level","rival_status","rival_passage_ids"}),
                     preflight=plan, audit=audit, conclusion_level=audit["level"])
        if review:
            saved["fact_checks"] = review.cited_checks(passages)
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


def _acquisition_job(conn,job_id,worker_key,*,planned=False):
    job = _authorize(conn,job_id,worker_key,planned=planned)
    if job["assigned_only"]:
        raise ValueError("This comparison is limited to assigned evidence. Use list_evidence after planning.")
    return job


def list_research_tools(conn, job_id, worker_key, query="", after=""):
    job = _acquisition_job(conn, job_id, worker_key)
    return external_tools.discover(job, query, after)


def describe_research_tool(conn, job_id, worker_key, provider):
    job = _acquisition_job(conn, job_id, worker_key)
    job["public_keywords"] = _context(conn, job_id).get("public_keywords", [])
    return external_tools.describe(job, provider)


def capture_public(conn, job_id, worker_key, provider, reference=None, arguments=None):
    job = _acquisition_job(conn, job_id, worker_key,planned=True)
    if arguments is not None and json.loads(job["preflight"]).get("legacy"):
        raise ValueError("Typed acquisitions require a research edition with a frozen plan_research preflight.")
    job["public_keywords"] = _context(conn, job_id).get("public_keywords", [])
    tool, document = external_tools.acquire(conn, job, provider, reference, arguments)
    with _tx(conn):
        _authorize(conn, job_id, worker_key)
        stamp = now()
        def archive(material):
            saved = evidence.capture(conn, **material, origin=tool.origin, retention="full",
                                     instrument_id=job["instrument_id"] if material.get("issuer_cik") else None)
            conn.execute("""INSERT INTO research_acquisitions VALUES(?,?,?,?)
                            ON CONFLICT(job_id,document_id,tool) DO NOTHING""",
                         (job_id, saved["document_id"], tool.name, stamp))
            return saved
        index = document.pop("index_document", None)
        selection = {"selection_index": archive(index)} if index is not None else {}
        directory = document.pop("filing_directory_document", None)
        if directory is not None:
            selection["filing_directory"] = archive(directory)
        if document.get("status") == "gap":
            return dict(**document, **selection, provider=tool.name, cutoff=job["cutoff"])
        saved = {**archive(document), **selection}
        if job["filing_accession"] and tool.name == "sec_filing":
            follow = reviews.captured_filing(conn, job, saved, stamp)
            if follow:
                return dict(**saved, status="ok", provider=tool.name, cutoff=job["cutoff"],
                            checked_at=document["received_at"], evidence_job=follow)
    return dict(**saved, status="ok", provider=tool.name, cutoff=job["cutoff"], checked_at=document["received_at"],
                next=('After all captures submit_task with result {"advance":"captured_evidence"} for a new cutoff.' if
                      _context(conn,job_id).get("allow_advance") else "Open a follow-up to use newly received evidence."))

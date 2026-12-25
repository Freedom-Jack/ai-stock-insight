"""Frozen recipes and reproducible calculations over the same public research scope."""
import json
from datetime import date
from typing import Annotated

from pydantic import Field, StringConstraints

from . import agent_tasks as tasks, research_harness as harness
from .db import now, uid


Ref = Annotated[str, StringConstraints(strip_whitespace=True,min_length=1,max_length=128)]


class Quarter(harness.Strict):
    schedule: Ref
    provision: Ref | None = None


class Maturities(harness.Strict):
    line: Ref = Field(description="Exact USD maturity row label, shared by both editions")
    before: Quarter
    after: Quarter
    earlier_release: Ref | None = Field(default=None,description="Earlier disclosure of the same ending period")


class Ownership(harness.Strict):
    index: Ref = Field(description="One recent-columns-v1 passage of a Form 4 window. The original index sets the sample.")
    start_date: str
    end_date: str


class Entries(harness.Strict):
    panel: Ref = Field(description="Server captured release panel. No inline prices or hypothetical returns.")


INPUTS = {"maturities.v1":Maturities,"ownership.v1":Ownership,"delayed_entry.v1":Entries}


def schema(calculator):
    return INPUTS[calculator].model_json_schema() if calculator in INPUTS else None


def recipe(plan):
    return {k:v for k,v in plan.items() if k in harness.Plan.model_fields}


def requirements(conn,job_id):
    """Carry comparable input definitions, never another issuer's evidence, into a reuse or review."""
    row = conn.execute("""SELECT c.inputs,h.trigger_key FROM agent_tasks t
        LEFT JOIN review_runs h ON h.job_id=t.id OR h.evidence_job=t.id
        JOIN research_jobs j ON j.id=coalesce(h.origin_job,json_extract(t.context,'$.reuse_job'))
        JOIN study_calculations c ON c.job_id=j.id AND c.id=json_extract(j.result,'$.study_id')
        WHERE t.id=?""",(job_id,)).fetchone()
    if not row:
        return {}
    inputs = json.loads(row["inputs"])
    if "panel" in inputs:
        scoped = _panel(conn,job_id)
        return dict(panel=scoped) if scoped else {}
    if "line" in inputs:
        return dict(line=inputs["line"],provisions=bool(inputs["before"].get("provision")),
                    earlier_release=bool(inputs.get("earlier_release")))
    if "start_date" in inputs:
        first,last = (date.fromisoformat(inputs[k]) for k in ("start_date","end_date"))
        rule = dict(utc_days=1+(last-first).days)
        if (row["trigger_key"] or "").startswith("ownership:"):
            rule["acceptance_day"] = row["trigger_key"][10:]
        return rule
    return {}


def _panel(conn,job_id):
    row = conn.execute("""SELECT a.passage_id FROM job_passages a JOIN passages p ON p.id=a.passage_id
            JOIN documents d ON d.id=p.document_id WHERE job_id=? AND a.assigned=1 AND d.origin='earnings_panel'
            AND p.locator='filings' AND d.retention='full' ORDER BY d.seq DESC LIMIT 1""",(job_id,)).fetchone()
    return row[0] if row else None


def available(conn,job,calculator):
    """Offer actual in-scope inputs after the plan is fixed, without seeing the results."""
    if calculator=="delayed_entry.v1":
        panel = _panel(conn,job["id"])
        return [dict(panel=panel)] if panel else []
    if calculator!="ownership.v1" or not job.get("issuer_cik"):
        return []
    required = requirements(conn,job["id"])
    if required.get("utc_days",1)!=1:
        return []
    found = []
    for r in conn.execute("""SELECT d.title,d.received_at,p.id,p.text FROM documents d
            JOIN passages p ON p.document_id=d.id WHERE d.issuer_cik=:issuer_cik AND d.retention='full'
            AND d.origin='sec_disclosures' AND d.received_at<=:cutoff AND d.seq<=:frozen_seq
            AND p.available_at<=:cutoff AND p.locator GLOB 'recent-columns-v1*'
            AND p.rowid=(SELECT min(q.rowid) FROM passages q WHERE q.document_id=d.id)
            ORDER BY d.seq DESC LIMIT 12""",job):
        entry = json.loads(r["text"])
        day = entry["accepted_at"][:10]
        prefix = f"SEC CIK {job['issuer_cik']} · Form 4 · {day} to {day} UTC · "
        if (day<r["received_at"][:10] and r["title"].startswith(prefix)
                and day==required.get("acceptance_day",day)):
            found.append(dict(index=r["id"],start_date=day,end_date=day))
    return found


def _check_inputs(spec,rule):
    if isinstance(spec,Entries) and "panel" in rule and rule["panel"]!=spec.panel:
        raise ValueError("Use the same complete sample window for a scoped reanalysis.")
    if isinstance(spec,Maturities) and "line" in rule:
        if (spec.line!=rule["line"] or bool(spec.before.provision)!=rule["provisions"]
                or bool(spec.earlier_release)!=rule["earlier_release"]):
            raise ValueError("Use the prior schedule label and disclosure set or report a method gap.")
    if isinstance(spec,Ownership) and "utc_days" in rule:
        span = (date.fromisoformat(spec.end_date)-date.fromisoformat(spec.start_date)).days+1
        if span!=rule["utc_days"] or rule.get("acceptance_day",spec.start_date)!=spec.start_date:
            raise ValueError("Match the original UTC window length and any required trigger date.")


def receipt(conn,job_id,ident):
    row = conn.execute("SELECT * FROM study_calculations WHERE job_id=? AND id=?",(job_id,ident)).fetchone()
    if not row:
        raise ValueError("Use a calculation from this assignment.")
    result = json.loads(row["result"])
    link = dict(study_id=ident,passage_ids=[ref["id"] for ref in result["sources"]],calculation_ids=[])
    if "sample" in result:
        link["sample"] = result["sample"]
    return dict(study_id=ident,created_at=row["created_at"],inputs=json.loads(row["inputs"]),
                input_digest=row["input_digest"],submission_fields=link,**result)


def unlinked(conn,job_id,result):
    """Render a previously unlinked calculation independently, without rewriting a dated assessment."""
    if result.get("study_id") or not result.get("method_gap"):
        return
    matches = []
    for row in conn.execute("SELECT id FROM study_calculations WHERE job_id=?",(job_id,)):
        value = receipt(conn,job_id,row[0])
        if (result["preflight"].get("design_hash")==value["design_hash"]
                and set(value["submission_fields"]["passage_ids"])<=set(result["passage_ids"])):
            matches.append(value)
    if len(matches)==1:
        return matches[0]


def calculate(conn,job,inputs,read_ref):
    """Pure read of a scoped, immutable input set. Do not take the scheduler's write lock."""
    plan = json.loads(job["preflight"])
    calculator = (plan.get("method") or {}).get("calculator")
    if calculator not in INPUTS:
        raise ValueError("Choose a study calculator in the preflight first.")
    spec = INPUTS[calculator].model_validate(inputs)
    _check_inputs(spec,requirements(conn,job["id"]))
    arguments = tasks.encoded(spec.model_dump(exclude_none=True))
    key = tasks.digest(tasks.encoded([plan["design_hash"],job["id"],arguments]))
    prior = conn.execute("SELECT id FROM study_calculations WHERE job_id=? AND input_digest=?",(job["id"],key)).fetchone()
    if prior:
        return key,arguments,receipt(conn,job["id"],prior[0])
    refs = {}
    def read(ident):
        item = read_ref(ident)
        if job["issuer_cik"] and job["issuer_cik"]!=item["issuer_cik"]:
            raise ValueError("Use material from this issuer only.")
        item["accepted_at"] = item["published_at"] if item["origin"]=="sec_filing" else None
        if item["origin"]=="issuer_pdf":
            event = conn.execute("""SELECT e.published_at,e.url FROM filing_copies f
                JOIN event_versions e ON (e.event_id,e.version)=(f.event_id,f.version)
                WHERE f.document_id=? AND e.received_at<=? AND e.published_at<=?""",
                (item["document_id"],job["cutoff"],job["cutoff"])).fetchone()
            if event:
                item["accepted_at"],item["filing_url"] = event
        refs[ident] = {k:item[k] for k in ("id","document_id","version_hash","locator","published_at","received_at")}
        if item.get("filing_url"):
            refs[ident].update(filing_url=item["filing_url"],sec_accepted_at=item["accepted_at"])
        return item
    if calculator=="delayed_entry.v1":
        from . import event_studies
        data = event_studies.evaluate(conn,job,spec,read)
    else:
        from . import filing_studies
        if calculator=="maturities.v1":
            data = filing_studies.maturities(spec,read)
        else:
            data = filing_studies.ownership(conn,job,spec,read)
    if not 1<=len(refs)<=32:
        raise ValueError("Narrow the sample to at most 32 referenced passages.")
    result = dict(calculator=calculator,design_hash=plan["design_hash"],cutoff=job["cutoff"],
                  sources=list(refs.values()),**data)
    return key,arguments,result


def save(conn,job_id,key,arguments,result):
    if "study_id" not in result:
        conn.execute("""INSERT INTO study_calculations VALUES(?,?,?,?,?,?)
                        ON CONFLICT(job_id,input_digest) DO NOTHING""",
                     (uid("study"),job_id,key,now(),arguments,tasks.encoded(result)))
    ident = conn.execute("SELECT id FROM study_calculations WHERE job_id=? AND input_digest=?",(job_id,key)).fetchone()[0]
    return receipt(conn,job_id,ident)


def verify(conn,job,plan,finding):
    """Validate the study receipt and return the passages it accounts for."""
    calc = (plan.get("method") or {}).get("calculator")
    if calc in INPUTS:
        if bool(finding.method_gap)==bool(finding.study_id):
            raise ValueError("Cite one completed calculation or explain the missing data in method_gap.")
        if finding.method_gap and conn.execute("SELECT 1 FROM study_calculations WHERE job_id=?",
                                                (job["id"],)).fetchone():
            raise ValueError("The study ran. Use run_study.submission_fields including study_id. "
                             "Describe remaining limitations in hypothesis and next_check, omit method_gap.")
    elif finding.study_id or finding.method_gap:
        raise ValueError("No calculator was requested in the plan.")
    if finding.study_id:
        value = receipt(conn,job["id"],finding.study_id)
        inputs = set(value["submission_fields"]["passage_ids"])
        if value["design_hash"]!=plan["design_hash"] or not inputs<=set(finding.passage_ids):
            raise ValueError("Cite all calculation inputs under the same method.")
        if value.get("sample"):
            if finding.sample and finding.sample.model_dump()!=value["sample"]:
                raise ValueError("The submitted sample must match the frozen calculation denominator.")
            finding.sample = harness.Sample.model_validate(value["sample"])
        elif finding.sample:
            raise ValueError("The specified study does not calculate a sample.")
        return inputs
    return set()

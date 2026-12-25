"""Current company questions backed by public cases and optional personal watch instructions."""

import json
import re
from collections import defaultdict

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import agent_tasks, fundamentals, funds, operating, session_prices, universe
from .db import now, write


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    reason: str = Field(default="",max_length=800)
    indicator: str = Field(default="",max_length=500)
    invalidation: str = Field(default="",max_length=800)
    next_check: str = Field(default="",max_length=500)
    clear: bool = False

    @model_validator(mode="after")
    def valid(self):
        if self.clear == any((self.reason,self.indicator,self.invalidation,self.next_check)):
            raise ValueError("Supply watch instructions, or clear them explicitly.")
        return self


def _instrument(db, instrument_id):
    subject = next((r for r in universe.active_instruments(db) if r["id"]==instrument_id),None)
    if not subject:
        raise ValueError("Select an instrument from an accepted watchlist.")
    return subject


def _current(db, subject, stamp):
    row = db.execute("""SELECT * FROM watch_intents WHERE instrument_id=? AND created_at<=?
                     ORDER BY revision DESC LIMIT 1""",(subject["id"],stamp)).fetchone()
    if not row:
        return dict(revision=0)
    if row["issuer_cik"] and subject["cik"]!=row["issuer_cik"]:
        return dict(revision=row["revision"],binding_changed=True)
    data = json.loads(row["body"])
    if data["clear"]:
        return dict(revision=row["revision"])
    return dict(revision=row["revision"],recorded_at=row["created_at"],**data)


def set_intent(db,instrument_id,revision,intent):
    """Replace a user instruction with optimistic concurrency; never infer it from a finding."""
    spec = Intent.model_validate(intent).model_dump()
    with write(db):
        subject = _instrument(db,instrument_id)
        stamp = now()
        current = _current(db,subject,stamp)
        if type(revision) is not int or current["revision"]!=revision:
            raise ValueError("关注依据已更新，请重新读取。")
        db.execute("INSERT INTO watch_intents VALUES(?,?,?,?,?)",
                   (instrument_id,current["revision"]+1,subject["cik"],stamp,agent_tasks.encoded(spec)))
        return _current(db,subject,stamp)


def _findings(db, stamp, *, detail=False):
    """Use the most recently accepted judgment as of the cutoff, one per question."""
    rows = db.execute("""SELECT c.id AS case_id,c.instrument_id,c.issuer_cik,c.question,j.id AS job_id,
            j.cutoff,j.accepted_at,j.result,r.due_at,r.state AS review_state
        FROM research_cases c JOIN research_jobs j ON j.id=(SELECT id FROM research_jobs f
              WHERE f.case_id=c.id AND f.state='accepted' AND f.accepted_at<=? AND f.cutoff<=?
              ORDER BY f.cutoff DESC,f.ordinal DESC LIMIT 1)
        LEFT JOIN review_runs h ON h.job_id=j.id OR h.evidence_job=j.id
        LEFT JOIN review_rules r ON r.origin_job=coalesce(h.origin_job,j.id)
        WHERE c.instrument_id IS NOT NULL OR c.issuer_cik IS NOT NULL
        ORDER BY j.cutoff DESC,j.ordinal DESC""",(stamp,stamp))
    result = defaultdict(list)
    for row in rows:
        value = json.loads(row["result"])
        if value.get("conclusion_level")=="scenario_only" or not value.get("hypothesis") or not value.get("passage_ids"):
            continue
        plan = value.get("preflight",{})
        item = {k:row[k] for k in ("case_id","job_id","cutoff","accepted_at","question","due_at","review_state")}
        item.update(judgment=value["hypothesis"],counter=value.get("alternative"),next_check=value.get("next_check"),
                    invalidation=plan.get("falsifier"),level=value.get("conclusion_level","legacy_ungraded"),
                    passage_ids=value["passage_ids"],method=(plan.get("method") or {}).get("name"))
        if checks := value.get("fact_checks"):
            # A single triage task can recall 24 judgments. Keep long reviews in
            # the linked case and company detail, never clip a claim or its verdict.
            if detail or sum(len(c["quote"]) + len(c["statement"]) for c in checks) <= 3000:
                item["fact_checks"] = checks
            else:
                item["fact_checks_omitted"] = len(checks)
        item["updates"] = [dict(r) for r in db.execute("""SELECT a.report_id,a.change,a.reason,b.created_at,
            json_extract(b.body,'$.headline') AS headline,b.tier FROM reassessments a
            JOIN analysis_reports b ON b.id=a.report_id WHERE a.prior_job=? AND b.created_at<=?
            ORDER BY b.created_at DESC LIMIT 3""",(row["job_id"],stamp))]
        # Do not let an instrument later bound to a different CIK inherit a thesis.
        key = ("cik",row["issuer_cik"]) if row["issuer_cik"] else ("instrument",row["instrument_id"])
        result[key].append(item)
    return result


def _related(index,subject):
    found = index.get(("cik",subject.get("cik")),[]) + index.get(("instrument",subject["id"]),[])
    return sorted(found,key=lambda i:i["cutoff"],reverse=True)


_LEGAL = {"corp","corporation","inc","incorporated","co","company","limited","ltd","plc","llc","pbc"}


def name_candidates(listings,text):
    """Exact full-word issuer names for recall only, never a claim of exposure or a ticker binding."""
    tokens = " "+" ".join(re.findall(r"\w+",text.casefold()))+" "
    names = defaultdict(set)
    for row in listings:
        if (not row.get("cik") or row.get("identity_conflict") or
                row.get("resolution_status") not in ("resolved","issuer_matched")):
            continue
        parts = re.findall(r"\w+",(row.get("issuer_name") or "").casefold())
        while parts and parts[-1] in _LEGAL:
            parts.pop()
        phrase = " ".join(parts)
        if len("".join(parts))>=5 and (" "+phrase+" ") in tokens:
            names[phrase].add(row["cik"])
    return [dict(name=k,issuer_cik=next(iter(v))) for k,v in sorted(names.items()) if len(v)==1][:8]


def relates(ticker,cik,item):
    fact = item.get("structured") or {}
    if fact.get("issuer_cik"):
        return fact["issuer_cik"]==cik
    return (ticker in item.get("source_symbols",[]) or ticker in fact.get("affected",[]) or
            any(r["issuer_cik"]==cik for r in item.get("name_candidates",[])))


def task_context(db, items, stamp):
    """Recall for triage. A name hit requires separate confirmation before a finding."""
    symbols = {s for m in items for s in [*m.get("source_symbols",[]),*(m.get("structured") or {}).get("affected",[])]}
    ciks = {(m.get("structured") or {}).get("issuer_cik") for m in items} - {None}
    ciks.update(r["issuer_cik"] for m in items for r in m.get("name_candidates",[]))
    if not (symbols or ciks):
        return []
    findings = _findings(db,stamp)
    result = []
    for s in universe.active_instruments(db):
        if (not s.get("cik") or s.get("identity_conflict") or s.get("resolution_status") not in ("resolved","issuer_matched")
                or not any(relates(s["ticker"],s["cik"],m) for m in items)):
            continue
        prior = _related(findings,s)[:3]
        intent = _current(db,s,stamp)
        accounts = fundamentals.read(db,s["cik"],stamp)
        if not prior and not intent.get("recorded_at") and not accounts.get("metrics"):
            continue
        result.append(dict(ticker=s["ticker"],issuer_cik=s["cik"],instrument_id=s["id"],
                           prior=prior,intent=intent,accounts=accounts))
        if len(result)==8:
            break
    return result


def _coverage(subject,health):
    if subject.get("resolution_status")=="issuer_unverified":
        return "identity_changed","发行人有变化，暂停归属"
    if subject.get("security_type")=="ETF":
        return "fund","基金 · 缺少专属持仓与净值监控"
    if not subject.get("cik"):
        return "unresolved","身份待核对，无法保证公司覆盖"
    feed = health.get("sec:"+subject["cik"])
    if not feed or feed["coverage"]!="ok" or feed["overdue"]:
        return "degraded","发行人披露来源待恢复"
    if subject.get("resolution_status")=="issuer_matched":
        return "issuer_only","已覆盖发行人披露，证券类别待核"
    return "issuer","发行人披露正常"


def _profile(db, subject, findings, health, stamp, *, detail=False):
    intent = _current(db,subject,stamp)
    prior = _related(findings,subject)
    coverage, label = _coverage(subject,health)
    price = session_prices.read(db,subject,stamp,health)
    unusual = price.get("status")=="ready" and price.get("unusual")
    fund = funds.read(db,subject,stamp,health,detail=detail) if coverage=="fund" else {}
    if fund.get("status")=="reported":
        label = "基金持仓 · "+fund["period"]
    elif fund.get("status")=="trust":
        label = "信托 · 已核申报索引"
    elif coverage=="fund":
        label = "基金 · 披露待核"
    accounts = (fundamentals.read(db,subject["cik"],stamp) if subject.get("cik") and
                coverage not in ("fund","identity_changed") else {})
    focus = accounts.get("focus") or {}
    anchor = prior[0] if prior else {}
    after = anchor.get("cutoff") or intent.get("recorded_at")
    filings = []
    if subject.get("cik"):
        filings = [dict(row) for row in db.execute("""SELECT event_id,version,external_id,title,summary,
              published_at,received_at,url,tier,json_extract(report,'$.alert_id') AS report_id
            FROM event_versions WHERE source_id=? AND kind='filing' AND received_at<=?
            AND (published_at IS NULL OR published_at<=?) AND (? IS NULL OR received_at>?)
            ORDER BY (tier IS 1) DESC,coalesce(published_at,received_at) DESC,version DESC LIMIT 5""",
            ("sec:"+subject["cik"],stamp,stamp,after,after))]
        for row in filings:
            row["timing"] = ("reference" if not after else "unknown" if not row["published_at"] else
                             "late_capture" if row["published_at"]<=after else "new")
    updates = {u["report_id"]:u for p in prior for u in p["updates"]}
    changes = [item for item in filings if item["timing"]=="new"
               and updates.get(item["report_id"],{}).get("change")!="no_change"]
    challenges = [r for r in updates.values() if r["change"]=="challenges"]
    if (any(r["tier"]==1 and r["received_at"]>agent_tasks.shift(stamp,-86400) for r in changes)
            or any(r["tier"]==1 and r["created_at"]>agent_tasks.shift(stamp,-86400) for r in challenges)):
        state = "now"
    elif changes or challenges or unusual or price.get("status")=="adjustment_check":
        state = "review"
    elif coverage=="fund" and fund.get("status")=="reported" and not intent.get("binding_changed"):
        state = "waiting"
    elif coverage not in ("issuer","issuer_only") or intent.get("binding_changed"):
        state = "incomplete"
    elif any(r["timing"] in ("unknown","late_capture") for r in filings):
        state = "verify"
    else:
        state = "waiting" if after else "tracking" if focus else "unassessed"
    default = ("先确认代码和上市地。" if coverage in ("unresolved","identity_changed") else
               "下期对照股票集中度和同日持仓重叠。" if fund.get("comparable") and fund["status"]=="reported" else
               "核对衍生品和其他资产，暂不比较持股重叠。" if fund.get("status")=="reported" else
               "核对信托申报和份额变动。" if fund.get("status")=="trust" else
               "核对基金跟踪指数、集中度和费用。" if coverage=="fund" else
               "对照同比变化，核查收入和利润的驱动因素能否延续。" if accounts.get("metrics") else
               "先核对最近业绩、经营变量与反证，建立判断。")
    action = ("核对新反证，复查原有判断。" if challenges else
              "核实拆并股和复权口径，暂停采用当日价格变化。" if price.get("status")=="adjustment_check" else
              "核对收盘异动，先查公司行动、除息和相关公告。" if unusual and not changes else
              "打开新增披露，对照原判断和失效条件。" if state in ("now","review") else
              "核对原始发布时间，区分补录与新事实。" if state=="verify" else
              "先恢复公司披露来源。" if coverage=="degraded" else
              intent.get("next_check") or anchor.get("next_check") or focus.get("next_check") or default)
    return dict(instrument_id=subject["id"],ticker=subject["ticker"],issuer_cik=subject.get("cik"),
                security_evidence=universe.filing_security(db,subject["cik"],subject["ticker"],
                    subject["listing_exchange"],stamp) if subject.get("cik") else None,
                coverage=coverage,coverage_label=label,as_of=stamp,state=state,accounts=accounts,price=price,
                accounts_status=accounts.get("status"),fund=fund,
                intent=intent,judgments=prior[:6],question_count=len(prior),
                disclosures=filings,after=after,next_check=action)


def _profiles(db, subjects, stamp, *,detail=False):
    index = _findings(db,stamp,detail=detail)
    health = {r["source_id"]:r for r in db.execute("""SELECT source_id,coverage,watermark,next_due<? AS overdue
               FROM feed_state WHERE active""",(agent_tasks.shift(stamp,-150),))}
    return [_profile(db,s,index,health,stamp,detail=detail) for s in subjects]


def company(db,instrument_id):
    from . import splits
    who = _instrument(db,instrument_id)
    result = _profiles(db,[who],now(),detail=True)[0]
    result["split_checks"] = splits.checks(db,result["as_of"],who)
    result["operating_review"] = operating.existing(db,result["accounts"])
    return result


def following(db):
    profiles = _profiles(db,universe.active_instruments(db),now())
    return {p["instrument_id"]:dict(
        {k:p[k] for k in ("coverage","coverage_label","state","after","next_check","question_count","accounts_status")},
        price={k:v for k,v in p["price"].items() if k in ("day","change_pct","status","unusual","limited")},
        operating_question=(p["accounts"].get("focus") or {}).get("topic"),
        fund={k:v for k,v in p["fund"].items() if k in ("name","status","period","comparable","equity_pct")},
        revenue_yoy=p["accounts"].get("metrics",{}).get("revenue",{}).get("percent_change"),
        period_end=p["accounts"].get("end")) for p in profiles}

"""Two explicit financial alert conditions for adopted watchlist goals."""

import re
from datetime import date, timedelta
from decimal import Decimal, localcontext

from . import evidence, guidance, methods, universe
from .db import instant, is_fixture


_PERCENT = r"(\d{1,3}(?:\.\d{1,4})?)\s*[%％]"
_DISCLOSURES = {"issuer", "sec", "msft_release", "sec_filing"}
_RULES = (
    ("revenue_growth_percent", ">", r"alert when quarterly GAAP revenue growth QoQ\s*>\s*" + _PERCENT),
    ("revenue_growth_percent", ">", r"当季度\s*GAAP\s*收入环比增长超过\s*" + _PERCENT + r"\s*时提醒"),
    ("guidance_revision_percent", "<=", r"alert when quarterly issuer revenue guidance revision\s*<=\s*-" + _PERCENT),
    ("guidance_revision_percent", "<=", r"当发行人季度收入指引下修至少\s*" + _PERCENT + r"\s*时提醒"),
)


def rule(objective):
    text = objective.strip().rstrip(".。")
    for metric, op, pattern in _RULES:
        match = re.fullmatch(pattern, text, re.I)
        if match:
            if op == "<=" and Decimal(match[1]) == 0:
                return None
            value = match[1] if op == ">" else "-" + match[1]
            return {"metric": metric, "operator": op, "threshold": value}
    return None


def ambiguous(objective):
    return bool(re.search(r"[%％]", objective)
                and re.search(r"revenue|收入|营收", objective, re.I)
                and (re.search(r"\b(?:alert|notify)(?: me)? (?:when|if)\b", objective, re.I)
                     or (re.search(r"提醒|通知", objective)
                         and re.search(r"超过|至少|低于|增长|下修|下调|下降|大于|小于|[<>≤≥]", objective))))


def _read(db, listing, ref, stamp):
    p = evidence.get(db, listing["id"], ref, stamp, fixture=is_fixture(db))
    if instant(p["received_at"]) > stamp:
        raise ValueError("A threshold input arrived after the observation cutoff.")
    publication = p["published_at"]
    if publication and ((len(publication) == 10 and publication > stamp[:10])
                        or (len(publication) != 10 and instant(publication) > stamp)):
        raise ValueError("A threshold input was published after the observation cutoff.")
    return p


def _quarter(p):
    fact = p["financial"]
    if not fact or fact.get("duration") != "standalone_quarter":
        return False
    start, end = evidence._period(fact)
    return 80 <= (end - start).days + 1 <= 100


def _disclosure(p):
    return p["origin"] in _DISCLOSURES or (p["fixture"] and p["origin"] in {"historical_filing", "synthetic"})


def _ranged(p):
    return re.search(r"±|plus or minus|\brange\b|\bbetween\b|\d\s*(?:–|—|to)\s*\$?\d|区间|上下浮动", p["text"], re.I)


def _operands(db, listing, event, condition, stamp):
    actual = condition["metric"] == "revenue_growth_percent"
    role = "actual" if actual else "issuer_guidance"
    source = _read(db, listing, event["source_ref"], stamp)
    if not _disclosure(source):
        raise ValueError("The alert requires a qualified issuer or regulatory disclosure.")
    if source["financial"] and source["financial"].get("role") == role and source["financial"].get("metric") == "revenue":
        # A companyconcept edition contains many filing dates and accessions.
        # Bind each event to its observed cell rather than the latest in the archive.
        numbers = [source] if evidence.supports_actual({**source["financial"], "role": "actual"}, listing["cik"]) else []
    elif source["origin"] == "sec":
        numbers = []
    else:
        numbers = methods._numbers(db, listing, document=source["document_id"], metric="revenue", role=role, cutoff=stamp, limit=51)
    if len(numbers) >= 51:
        raise ValueError("Too many candidate observations to identify an unambiguous current quarter.")
    numbers = [p for p in numbers if _quarter(p)]
    if actual:
        numbers = [p for p in numbers if p["financial"]["basis"] == "US GAAP"
                   and p["financial"]["period_end"] <= stamp[:10]]
    if not numbers:
        raise ValueError("The disclosure lacks a qualified quarterly revenue observation on the requested basis.")
    # Multiple target periods in guidance are ambiguous. For reported results,
    # the latest standalone quarter in the event document is the current period.
    latest = numbers[0]["financial"]["period_end"]
    current = [p for p in numbers if not actual or p["financial"]["period_end"] == latest]
    if len(current) != 1:
        raise ValueError("The current target period or value is ambiguous.")
    current = _read(db, listing, current[0]["id"], stamp)
    if not evidence.still_supported(db, current, stamp):
        raise ValueError("A newer edition changed the current revenue input.")
    if not actual and _ranged(current):
        raise ValueError("A guidance range requires an explicit choice of comparable endpoints or midpoints.")
    if actual:
        end = date.fromisoformat(current["financial"]["period_start"]) - timedelta(days=1)
        candidates = methods._numbers(db, listing, metric="revenue", end=end.isoformat(), cutoff=stamp, limit=51)
    else:
        # An earlier edition of this event or a frozen expectation chain explicitly
        # identifies the baseline. Unrelated guidance for the same quarter cannot substitute.
        ids = [row[0] for row in db.execute("""
            SELECT p.id FROM event_versions v JOIN evidence_passages s ON s.id=v.source_ref
            JOIN evidence_passages p ON p.document_id=s.document_id WHERE v.id=?
            AND json_extract(p.financial,'$.role')='issuer_guidance'
            UNION SELECT prior.source_ref FROM method_expectations current JOIN method_expectations prior
            ON prior.id=current.prior_id WHERE current.source_ref=? AND current.instrument_id=?
        """, (event["supersedes"], current["id"], listing["id"]))]
        candidates = [{"id": ref} for ref in ids]
    if len(candidates) >= 51:
        raise ValueError("Too many candidate baselines to verify the comparison.")
    accepted = {}
    for candidate in candidates:
        try:
            candidate = _read(db, listing, candidate["id"], stamp)
            if not _quarter(candidate) or not _disclosure(candidate):
                continue
            if not actual and _ranged(candidate):
                continue
            calc = evidence.compare_current(current, candidate, "period_trend" if actual else "guidance_revision")
        except ValueError:
            continue
        if calc["percent_change"] is not None and Decimal(calc["baseline_value"]) > 0:
            with localcontext() as ctx:
                ctx.prec = 80
                amount = Decimal(calc["baseline_value"]).scaleb(evidence._money_scale(candidate["financial"]))
            accepted.setdefault(amount, (candidate, calc))
    if len(accepted) != 1:
        raise ValueError("A unique, comparable previous quarter or dated prior guidance edition is required.")
    baseline, calculation = next(iter(accepted.values()))
    return [current, baseline], calculation


def report(db, work, condition, stamp):
    listing = universe.instrument(db, work["instrument_id"])
    event = methods._event(db, work["event_version_id"])
    prior = db.execute("""
        SELECT json_extract(d.body,'$.threshold.matched') FROM goal_dispatch d
        JOIN goal_relevance r ON r.id=d.decision_id JOIN event_versions v ON v.id=r.event_version_id
        WHERE d.plan_id=? AND d.state='complete' AND v.event_id=? AND v.commit_seq<?
        AND json_type(d.body,'$.threshold')='object' ORDER BY v.commit_seq DESC LIMIT 1
    """, (work["plan_id"], event["event_id"], event["commit_seq"])).fetchone()
    was_matched = bool(prior and prior[0])
    check = {**condition, "matched": None, "cutoff": stamp, "revises_alert": was_matched}
    body = {"title": listing["ticker"] + " quarterly revenue alert check", "status": "partial",
            "threshold": check, "calculations": [], "claims": [], "citations": [], "gaps": [], "next_observations": [],
            "guidance": guidance.interpret(work["objective"], origin="standing_goal",
                                          method_version="financial_threshold.v1", goal_ref=work["plan_id"])}
    try:
        sources, calc = _operands(db, listing, event, condition, stamp)
    except ValueError as exc:
        body["summary"] = "The adopted threshold could not be evaluated. " + str(exc)
        if was_matched:
            body["summary"] = "Correction to the earlier alert. " + body["summary"]
        body["gaps"].append(str(exc))
        return body
    with localcontext() as ctx:
        ctx.prec = 100
        change = Decimal(calc["difference"]) * 100
        limit = Decimal(condition["threshold"]) * abs(Decimal(calc["baseline_value"]))
        check["matched"] = change > limit if condition["operator"] == ">" else change <= limit
    label = "Reported GAAP revenue (QoQ)" if condition["metric"] == "revenue_growth_percent" else "Quarterly issuer revenue guidance"
    state = "met" if check["matched"] else "did not meet"
    checks = ["Review the disclosed drivers of the quarterly revenue change."] if condition["metric"] == "revenue_growth_percent" else [
        "Review management’s explanation for the revised guidance and compare the next reported quarter with the revised figure."
    ]
    body.update(status="supported", calculations=[calc], next_observations=checks,
                summary=f"{label} changed from {calc['baseline_value']} to {calc['current_value']} {calc['unit']} "
                        f"({calc['percent_change']}%). This {state} the adopted {condition['operator']} {condition['threshold']}% threshold.")
    if was_matched and not check["matched"]:
        body["summary"] = "Correction to the earlier alert. " + body["summary"]
    methods._claim(body, body["summary"], *sources)
    methods._qualifications(db, body, stamp)
    if body["gaps"]:
        body["status"] = "partial"
    return body

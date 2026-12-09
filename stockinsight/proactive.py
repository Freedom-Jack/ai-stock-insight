"""Dispatch standing goals from watchlist evidence and persist independent delivery work."""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from . import (
    assistant,
    delivery,
    exposure,
    filing_passages,
    goal_schedule,
    goal_threshold,
    goals,
    issuer_news,
    local_model,
    market_statements,
    methods,
    monitor,
    monitor_research,
    sources_calendar,
    universe,
)
from .db import instant, is_fixture, now, uid, write

GLOBAL_DAILY_LIMIT = 24
RESEARCH_TIMEZONE = "America/New_York"
FOCI = {
    "disclosure": "Identify what the issuer or public authority actually disclosed and what remains unknown.",
    "expectations": "Compare the reported event with dated prior expectations and comparable financial periods.",
    "exposure": "Trace supported links between the event and the watched business, including alternative mechanisms.",
}
EVENT_WORDS = {
    "earnings": r"earnings|quarterly results|financial results|guidance|profit|revenue|财报|业绩|营收|收入|利润|指引|季报|年报",
    "policy": r"policy|monetary|regulat|export|interest rates|fomc|tariff|政策|货币政策|监管|出口|利率|关税|美联储|议息",
    "corporate": r"acqui[rs]|merger|supply chain|shareholder|investor|capital expenditure|financial community|收购|并购|供应链|股东|投资者|资本开支",
}


def _shift(stamp, **delta):
    return instant((datetime.fromisoformat(stamp) + timedelta(**delta)).isoformat())


def _event_zone(event):
    try:
        return goal_schedule.zone(event["source_timezone"])
    except ValueError:
        # The latest civil timezone gives a conservative boundary when the publisher supplies none.
        return timezone(timedelta(hours=-12))


def _decision(plan, e, stamp, *, previously_relevant=False):
    rule = goal_threshold.rule(plan["objective"])
    if rule:
        if (e["state"] != "occurred" or e["kind"] not in {
            "earnings_release", "financial_filing", "issuer_guidance", "guidance_update", "guidance_revision"
        }):
            return "suppress", "This rule requires a published financial observation.", 0, None
    elif goal_threshold.ambiguous(plan["objective"]):
        return "suppress", "Specify the quarterly revenue comparison and exact alert operator in the adopted goal.", 0, None
    if e["kind"] in monitor_research.KINDS:
        if not monitor_research.relevant(plan, e["kind"]) or not e["occurred_at"]:
            return "suppress", "The observed monitoring event is outside this goal's topics.", 0, None
        if not _shift(stamp, days=-2)[:10] <= e["occurred_at"][:10] <= stamp[:10]:
            return "suppress", "The monitoring event is outside the recent discovery window.", 0, None
        priority = 98 if e["kind"] == monitor_research.DISCLOSURE else 96
        return "investigate", "A monitoring source has a recent change to verify.", priority, None
    if e["kind"] in market_statements.KINDS:
        if not market_statements.requested(plan["objective"], e["kind"]):
            return "suppress", "This statement is outside the goal's adopted topics.", 0, None
        if (e["state"] != "occurred" or not e["occurred_at"]
                or not _shift(stamp, days=-7) <= e["occurred_at"] <= stamp):
            return "suppress", "Statement outside the seven-day discovery window.", 0, None
        return "investigate", "A primary publisher issued or revised a statement on the adopted market-wide topic.", 95, None
    if e["supersedes"] and previously_relevant:
        return (
            "investigate",
            "The source changed an event already selected for this goal. Review the revised evidence.",
            100,
            None,
        )
    day = (e["scheduled_start"] or e["occurred_at"] or "")[:10]
    age = (datetime.fromisoformat(stamp).date() - datetime.fromisoformat(day).date()).days if day else None
    if e["state"] == "occurred" and (age is None or age > 7):
        return (
            "suppress",
            "Historical observation retained for context outside the seven-day discovery window.",
            0,
            None,
        )
    text = (e["kind"].replace("_", " ") + " " + e["text"]).casefold()
    topics = {name for name, pattern in EVENT_WORDS.items() if re.search(pattern, text)}
    if e["kind"] == "financial_filing":
        # EDGAR's retained revenue cell may contain only its numeric value.
        topics.add("earnings")
    requested = {name for name, pattern in EVENT_WORDS.items() if re.search(pattern, plan["objective"], re.I)}
    if market_statements.requested(plan["objective"]):
        requested.add("cryptography")
    if requested and not requested.intersection(topics):
        return (
            "suppress",
            "The observed subject falls outside this goal's research topics.",
            0,
            None,
        )
    if e["supersedes"] and topics:
        return (
            "investigate",
            "The named source revised an earlier watchlist event. Compare both editions.",
            100,
            None,
        )
    if e["state"] in ("confirmed", "tentative", "postponed") and age is not None:
        end = e["scheduled_end"] or e["scheduled_start"]
        clock = datetime.fromisoformat(stamp)
        publisher_zone = _event_zone(e)
        age = (clock.astimezone(publisher_zone).date() - datetime.fromisoformat(day).date()).days
        if len(end) == 10:
            past = clock.astimezone(publisher_zone).date() > datetime.fromisoformat(end).date()
        else:
            past = clock > datetime.fromisoformat(end)
        if past:
            return (
                "suppress",
                "The scheduled date has passed. A published outcome is still required.",
                0,
                None,
            )
        if age < -30:
            due = goal_schedule.civil(
                datetime.fromisoformat(day).date() - timedelta(days=30), "00:00", publisher_zone
            ).isoformat()
            return (
                "later",
                "Prepare when the event enters the thirty-day horizon.",
                10,
                instant(due),
            )
        return (
            "prepare",
            "A sourced watchlist event is within the thirty-day preparation window.",
            85,
            None,
        )
    if topics or e["kind"] in ("earnings_release", "financial_filing"):
        return (
            "investigate",
            "Primary-source development for a watched listing: "
            + ", ".join(sorted(topics) or ["filing"])
            + ".",
            75,
            None,
        )
    # Specific subjects in the operator's goal may warrant a read without matching a financial category.
    stop = {
        "keep",
        "prepared",
        "important",
        "developments",
        "affecting",
        "these",
        "companies",
        "watchlist",
        "monitor",
        "research",
        "about",
        "report",
        "notify",
        "please",
        "weekly",
        "daily",
        "watch",
        "updates",
        "news",
        "company",
    }
    terms = {t for t in re.findall(r"[a-z]{4,}", plan["objective"].casefold()) if t not in stop}
    matching = sorted(terms.intersection(re.findall(r"[a-z]{4,}", text)))
    if matching:
        return (
            "investigate",
            "The primary observation matches the adopted subject: " + ", ".join(matching[:4]) + ".",
            60,
            None,
        )
    return (
        "suppress",
        "Logged in watchlist coverage. No specific material change was identified for this goal.",
        0,
        None,
    )


def _queue(db, plan_id, key, kind, ready, decision=None):
    db.execute(
        """INSERT OR IGNORE INTO goal_dispatch(id,plan_id,trigger_key,kind,state,ready_at,decision_id)
                  VALUES(?,?,?,?,'ready',?,?)""",
        (uid("dispatch"), plan_id, key, kind, ready, decision),
    )
    return db.execute("SELECT id FROM goal_dispatch WHERE trigger_key=?", (key,)).fetchone()[0]


def _discover(db, plan, stamp):
    listings = goals.research_subjects(db, plan["scope"])
    active_ids = {i["id"] for i in listings}
    market_kinds = (*market_statements.KINDS, *monitor_research.MARKET_WIDE)
    placeholders = ",".join("?" for _ in market_kinds)
    for item in listings:
        rows = db.execute(
            f"""SELECT e.*,p.text,d.title,r.id AS known,
                EXISTS(SELECT 1 FROM goal_relevance old JOIN event_versions v ON v.id=old.event_version_id
                       WHERE old.plan_id=? AND v.event_id=e.event_id AND v.commit_seq<e.commit_seq
                       AND old.decision IN ('prepare','investigate','linked')) AS previously_relevant
            FROM event_versions e
            JOIN evidence_passages p ON p.id=e.source_ref
            JOIN documents d ON d.id=p.document_id
            LEFT JOIN goal_relevance r ON r.event_version_id=e.id AND r.plan_id=?
            WHERE e.instrument_id=? AND (r.id IS NULL OR (r.decision='later' AND r.next_check<=?))
                 AND (e.kind NOT IN ({placeholders}) OR (p.available_at<=? AND e.instrument_id=?))
            AND NOT EXISTS(SELECT 1 FROM event_versions n WHERE n.supersedes=e.id)
            ORDER BY e.commit_seq DESC, (e.kind='material_company_disclosure') DESC LIMIT 64""",
             (plan["id"], plan["id"], item["id"], stamp, *market_kinds, stamp, universe.MARKET_SUBJECT),
        ).fetchall()
        if not rows:
            continue
        with write(db) as seq:
            for e in rows:
                previously_relevant = e["previously_relevant"]
                if e["supersedes"] and e["kind"] == "issuer_announcement" and not previously_relevant:
                    related = issuer_news.related_release_events(db, e["supersedes"])
                    previously_relevant = any(db.execute("""
                        SELECT 1 FROM goal_relevance r JOIN event_versions v ON v.id=r.event_version_id
                        WHERE r.plan_id=? AND v.event_id=? AND r.decision IN ('investigate','prepare','linked')
                    """, (plan["id"], other)).fetchone() for other in related)
                decision, reason, priority, when = _decision(
                    plan, e, stamp, previously_relevant=previously_relevant
                )
                if (e["kind"] in monitor_research.MARKET_WIDE and decision == "investigate"
                        and monitor_research.already_dispatched(db, plan["id"], e["source_ref"])):
                    decision, reason, priority = "suppress", "This market edition already has a case.", 0
                if (e["kind"] == monitor_research.NEWS and decision == "investigate"
                        and monitor_research.repeats_filing_delay(db, plan["id"], e, stamp)):
                    decision, reason, priority = "suppress", "This filing delay already has a case for this listing.", 0
                if (e["kind"] == monitor_research.NEWS and decision == "investigate"
                        and monitor_research.repeats_deal_headline(db, plan["id"], e, stamp)):
                    decision, reason, priority = "suppress", "The issuer already confirmed the end of these talks.", 0
                if e["kind"] in market_statements.KINDS and decision == "investigate":
                    prior = market_statements.prior_dispatch(db, plan["id"], e["source_ref"], active_ids)
                    if prior:
                        decision = "suppress" if prior == "complete" else "later"
                        reason, priority = "This goal already has a case for the same market statement edition.", 0
                        when = _shift(stamp, minutes=market_statements.INTERVAL_MINUTES) if decision == "later" else None
                counterpart = issuer_news.associate_result(db, e, stamp, seq)
                if counterpart and e["kind"] == "issuer_announcement":
                    decision, reason, priority, when = (
                        "suppress", "The headline repeats the same issuer's dated final earnings release.", 0, None
                    )
                elif counterpart and decision == "investigate":
                    # A full release can arrive while a headline-only assignment is still queued.
                    db.execute("""UPDATE goal_dispatch SET state='superseded',ended_at=?,detail='Full earnings release available'
                        WHERE state IN ('ready','running','awaiting_assistant') AND decision_id IN (
                        SELECT id FROM goal_relevance WHERE plan_id=? AND event_version_id=?)""",
                        (stamp, plan["id"], counterpart))
                    db.execute("""UPDATE assistant_jobs SET state='superseded' WHERE state IN ('pending','running')
                        AND dispatch_id IN (SELECT d.id FROM goal_dispatch d JOIN goal_relevance r ON r.id=d.decision_id
                        WHERE d.state='superseded' AND r.plan_id=? AND r.event_version_id=?)""",
                        (plan["id"], counterpart))
                ident = e["known"] or uid("relevance")
                if e["known"]:
                    db.execute(
                        "UPDATE goal_relevance SET decision=?,reason=?,priority=?,next_check=? WHERE id=?",
                        (decision, reason, priority, when, ident),
                    )
                else:
                    changed = db.execute(
                        """INSERT OR IGNORE INTO goal_relevance VALUES(?,?,?,?,?,?,?,?,?)""",
                        (
                            ident,
                            plan["id"],
                            e["id"],
                            item["id"],
                            decision,
                            reason,
                            priority,
                            stamp,
                            when,
                        ),
                    ).rowcount
                    if not changed:
                        continue
                if e["supersedes"]:
                    db.execute(
                        """UPDATE goal_dispatch SET state='superseded',ended_at=? WHERE state IN ('ready','running','awaiting_assistant')
                        AND decision_id IN (SELECT r.id FROM goal_relevance r JOIN event_versions v ON v.id=r.event_version_id
                        WHERE r.plan_id=? AND v.event_id=? AND v.id<>?)""",
                        (stamp, plan["id"], e["event_id"], e["id"]),
                    )
                    db.execute("""UPDATE assistant_jobs SET state='superseded' WHERE state IN ('pending','running')
                               AND event_id=? AND method_id IN (SELECT id FROM method_reports WHERE event_version_id<>?)""",
                               (e["event_id"],e["id"]))
                if decision in ("investigate", "prepare"):
                    if e["kind"] in market_statements.KINDS:
                        market_statements.notify_observation(db, e, stamp)
                    _queue(
                        db,
                        plan["id"],
                        f"{plan['id']}:{e['id']}:event",
                        "event",
                        stamp,
                        ident,
                    )
                    if e["state"] in ("cancelled", "postponed") and e["supersedes"]:
                        delivery.enqueue(
                            db,
                            key="event-revision:" + e["id"],
                            title="Watchlist calendar changed",
                            message="A source revised a scheduled event. The dated observation is ready to inspect.",
                            report_path="/events/" + e["id"],
                            at=stamp,
                        )
                    if e["scheduled_start"] and e["state"] in (
                        "confirmed",
                        "tentative",
                        "postponed",
                    ):
                        # A date-only source supplies no intraday moment. Check after the full local date.
                        end = e["scheduled_end"] or e["scheduled_start"]
                        if len(end) == 10:
                            tz = _event_zone(e)
                            end = goal_schedule.civil(
                                datetime.fromisoformat(end).date() + timedelta(days=1),
                                "00:00",
                                tz,
                            ).isoformat()
                        _queue(
                            db,
                            plan["id"],
                            f"{plan['id']}:{e['id']}:follow",
                            "followthrough",
                            _shift(end, hours=1),
                            ident,
                        )


def _linked(db, plan, stamp):
    if goal_threshold.rule(plan["objective"]) or goal_threshold.ambiguous(plan["objective"]):
        return  # These conditions apply to the selected issuer's own financial observations.
    watched = {i["id"]: i for i in goals.listings(db, plan["scope"])}
    for subject, item in watched.items():
        rows = db.execute(
            """SELECT DISTINCT e.id,e.instrument_id FROM exposure_proposals p
            JOIN exposure_decisions a ON a.proposal_id=p.id AND a.state='approved'
            JOIN event_versions e ON e.kind=p.trigger_kind AND (e.instrument_id=p.instrument_id OR e.instrument_id=p.counterparty_id)
            WHERE p.instrument_id=? AND NOT EXISTS(SELECT 1 FROM exposure_decisions x WHERE x.proposal_id=p.id AND x.state='revoked')
              AND NOT EXISTS(SELECT 1 FROM event_versions n WHERE n.supersedes=e.id)
              AND substr(coalesce(e.occurred_at,e.scheduled_start),1,10) BETWEEN ? AND ?
              AND NOT EXISTS(SELECT 1 FROM goal_impacts x JOIN goal_relevance r ON r.id=x.relevance_id WHERE
                   x.proposal_id=p.id AND r.plan_id=? AND r.event_version_id=e.id)
            ORDER BY e.commit_seq DESC LIMIT 48""",
            (
                subject,
                _shift(stamp, days=-7)[:10],
                _shift(stamp, days=30)[:10],
                plan["id"],
            ),
        ).fetchall()
        for e in rows:
            links = exposure.for_event(db, item, e["id"])
            if not links:
                continue
            with write(db):
                r = db.execute(
                    "SELECT * FROM goal_relevance WHERE plan_id=? AND event_version_id=?",
                    (plan["id"], e["id"]),
                ).fetchone()
                reason = "Approved watchlist exposure to " + links[0]["entity"] + ". " + links[0]["reason"]
                ident = r["id"] if r else uid("relevance")
                if not r:
                    db.execute(
                        "INSERT INTO goal_relevance VALUES(?,?,?,?,?,?,?,?,NULL)",
                        (
                            ident,
                            plan["id"],
                            e["id"],
                            subject,
                            "linked",
                            reason,
                            90,
                            stamp,
                        ),
                    )
                elif r["decision"] in ("suppress", "later"):
                    db.execute(
                        "UPDATE goal_relevance SET decision='linked',reason=?,priority=90,instrument_id=?,next_check=NULL WHERE id=?",
                        (reason, subject, ident),
                    )
                db.executemany(
                    "INSERT OR IGNORE INTO goal_impacts VALUES(?,?,?,?)",
                    [(ident, link["id"], subject, stamp) for link in links],
                )
                _queue(
                    db,
                    plan["id"],
                    f"{plan['id']}:{e['id']}:event",
                    "event",
                    stamp,
                    ident,
                )


def _deadlines(db, plan, stamp):
    today = (
        datetime.fromisoformat(stamp)
        .astimezone(
            goal_schedule.zone(
                "America/New_York" if plan["cadence"] in ("closing", "premarket") else plan["timezone"]
            )
        )
        .date()
    )
    horizon = (today + timedelta(days=14)).isoformat()
    expansion_due = plan["expand_on"] <= horizon and (
        plan["cadence"] not in ("closing", "premarket") or int(plan["expand_on"][:4]) in goal_schedule.CLOSED
    )
    if (
        not expansion_due
        and not db.execute(
            """SELECT 1 FROM goal_deadlines WHERE plan_id=? AND
        ((state='pending' AND start_at<=?) OR (state='started' AND due_at<? AND ?='report_by')) LIMIT 1""",
            (plan["id"], stamp, stamp, plan["intent"]),
        ).fetchone()
    ):
        return
    with write(db):
        goal_schedule.expand(db, plan, stamp)
        # A report-by target cannot be rendered timely by starting after its deadline.
        # A start-at target cares when work was first dispatched.
        overdue = db.execute(
            """SELECT * FROM goal_deadlines WHERE plan_id=? AND state IN ('pending','started')
            AND due_at<? AND (state='pending' OR ?='report_by') ORDER BY due_at""",
            (
                plan["id"],
                _shift(stamp, seconds=-60) if plan["intent"] == "start_at" else stamp,
                plan["intent"],
            ),
        ).fetchall()
        if overdue:
            key = f"{plan['id']}:catch-up:{overdue[-1]['due_at']}"
            work = _queue(db, plan["id"], key, "recovery", stamp)
            for d in overdue:
                if d["report_id"]:
                    db.execute(
                        """UPDATE goal_dispatch SET state='superseded',ended_at=?,detail='Original deadline missed'
                                WHERE id=? AND state IN ('ready','running')""",
                        (stamp, d["report_id"]),
                    )
                db.execute(
                    "UPDATE goal_deadlines SET state='missed',report_id=? WHERE id=?",
                    (work, d["id"]),
                )
        for d in db.execute(
            """SELECT * FROM goal_deadlines WHERE plan_id=? AND state='pending' AND report_id IS NULL
                            AND start_at<=? ORDER BY due_at""",
            (plan["id"], stamp),
        ).fetchall():
            work = _queue(
                db,
                plan["id"],
                f"{plan['id']}:deadline:{d['due_at']}",
                "scheduled",
                stamp,
            )
            db.execute("UPDATE goal_deadlines SET report_id=? WHERE id=?", (work, d["id"]))


def _candidates(db,stamp,*,only_ready=True):
    _, next_reset = _budget_window(stamp)
    rows=db.execute("""WITH promises AS (
        SELECT plan_id,min(due_at) AS deadline FROM goal_deadlines
        WHERE state IN ('pending','started') AND due_at>=? GROUP BY plan_id)
        SELECT d.*,p.goal_id,p.objective,p.scope,p.daily_limit,p.timezone,p.intent,
            r.event_version_id,r.instrument_id,r.priority,r.reason,r.decision,t.deadline
        FROM goal_dispatch d JOIN goal_plans p ON p.id=d.plan_id LEFT JOIN goal_relevance r ON r.id=d.decision_id
        LEFT JOIN promises t ON t.plan_id=p.id WHERE p.ended_at IS NULL AND d.state='ready' AND (?=0 OR d.ready_at<=?)
        ORDER BY (d.ready_at>?), (d.decision_id IS NULL) DESC,
            CASE WHEN t.deadline<? THEN t.deadline ELSE '9999' END,
            r.priority DESC,t.deadline IS NULL,t.deadline,d.ready_at,d.rowid""",(stamp,int(only_ready),stamp,stamp,next_reset)).fetchall()
    # Scheduled promises and deterministic checks of held operands use no investigation slot.
    return sorted(rows,key=lambda w:(w["ready_at"]>stamp,w["ready_at"] if w["ready_at"]>stamp else "",
                                      0 if not w["decision_id"] else 1 if goal_threshold.rule(w["objective"]) else 2))


def _choice_reason(work,stamp):
    _, next_reset = _budget_window(stamp)
    before_reset=work["deadline"] and work["deadline"]<next_reset
    why=(f"The agreed {work['intent'].replace('_',' ')} time is {work['deadline']} before the next daily allowance."
         if before_reset else "Eligible work is ordered by its relevance to the adopted instruction and its ready time.")
    return why+" "+(work["reason"] or "Prepare the requested coverage report.")


def _claim(db, stamp):
    _, next_reset = _budget_window(stamp)
    # Older versions deferred exhausted goals to UTC midnight. Recheck those
    # persisted decisions under the local allowance before reclaiming them.
    legacy_wait = "state='ready' AND detail='Daily research budget reached' AND substr(ready_at,12,8)='00:00:00'"
    if not db.execute(
        f"""SELECT 1 FROM goal_dispatch WHERE
           (state='ready' AND ready_at<=?) OR (state='running' AND lease_until<=?) OR ({legacy_wait}) LIMIT 1""",
        (stamp, stamp),
    ).fetchone():
        return None
    with write(db):
        db.execute(f"UPDATE goal_dispatch SET ready_at=? WHERE {legacy_wait} AND ready_at>?", (stamp, stamp))
        db.execute(
            """UPDATE goal_dispatch SET state=CASE WHEN attempts>=3 THEN 'failed' ELSE 'ready' END,
                      detail='Worker lease expired' WHERE state='running' AND lease_until<=?""",
            (stamp,),
        )
        candidates = _candidates(db,stamp)
        for work in candidates:
            if work["decision_id"]:
                if not _eligible_work(db, work, stamp):
                    db.execute(
                        "UPDATE goal_dispatch SET state='superseded',ended_at=?,detail='Event or scope changed before dispatch' WHERE id=?",
                        (stamp, work["id"]),
                    )
                    continue
            investigate=bool(work["decision_id"] and not goal_threshold.rule(work["objective"]))
            if investigate:
                if not budget_available(db,work["goal_id"],work["daily_limit"],stamp):
                    db.execute(
                        "UPDATE goal_dispatch SET ready_at=?,detail='Daily research budget reached' WHERE id=?",
                        (next_reset, work["id"]),
                    )
                    continue
            lease = uid("lease")
            db.execute(
                """UPDATE goal_dispatch SET state='running',attempts=attempts+1,lease_id=?,lease_until=?,detail=NULL
                          WHERE id=?""",
                (lease, _shift(stamp, minutes=5), work["id"]),
            )
            if work["kind"] == "scheduled":
                db.execute(
                    """UPDATE goal_deadlines SET state='started',started_at=coalesce(started_at,?)
                              WHERE report_id=? AND state='pending'""",
                    (stamp, work["id"]),
                )
            if investigate:
                db.execute("INSERT INTO goal_investigation_choices VALUES(?,?,?,?,?)",
                    (work["id"],work["attempts"]+1,_choice_reason(work,stamp),
                     sum(1 for w in candidates if w["id"]!=work["id"] and w["decision_id"] and
                         not goal_threshold.rule(w["objective"]) and _eligible_work(db,w,stamp)),work["deadline"]))
                db.execute(
                    "INSERT INTO goal_runtime_usage VALUES(?,?,?,?)",
                    (
                        work["id"],
                        work["attempts"] + 1,
                        stamp,
                        "connected_assistant" if assistant.profile(db)["enabled"] else
                        "fixture" if is_fixture(db) else "on_device" if local_model.available() else "local",
                    ),
                )
            return {**dict(work), "lease_id": lease}
    return None


def _budget_window(stamp):
    zone = goal_schedule.zone(RESEARCH_TIMEZONE)
    day = datetime.fromisoformat(stamp).astimezone(zone).date()
    start = goal_schedule.civil(day, "00:00", zone)
    end = goal_schedule.civil(day + timedelta(days=1), "00:00", zone)
    return instant(start.isoformat()), instant(end.isoformat())


def budget_available(db,goal,limit,stamp):
    day_start, _ = _budget_window(stamp)
    used,personal=db.execute("""SELECT count(*),coalesce(sum(p.goal_id=?),0) FROM goal_runtime_usage u
        JOIN goal_dispatch d ON d.id=u.dispatch_id JOIN goal_plans p ON p.id=d.plan_id
        WHERE u.started_at BETWEEN ? AND ?""",(goal,day_start,stamp)).fetchone()
    return used<GLOBAL_DAILY_LIMIT and personal<limit


def _eligible_work(db, work, stamp):
    if work["instrument_id"] not in {i["id"] for i in goals.research_subjects(db, work["scope"])}:
        return False
    event = db.execute(
        """SELECT v.* FROM event_versions v WHERE v.id=? AND NOT EXISTS
                     (SELECT 1 FROM event_versions n WHERE n.supersedes=v.id)""",
        (work["event_version_id"],),
    ).fetchone()
    if event is None or (
        work["decision"] == "linked" and not exposure.for_event(db, work["instrument_id"], event["id"])
    ):
        return False
    if work["kind"] == "event" and event["state"] == "occurred" and not event["supersedes"]:
        return bool(event["occurred_at"] and event["occurred_at"][:10] >= _shift(stamp, days=-7)[:10])
    return True


def activity(db,stamp):
    """Explain the same choices the foreground worker can actually claim, without dispatching them."""
    day_start, reset = _budget_window(stamp)
    counts={r["goal_id"]:r["used"] for r in db.execute("""SELECT p.goal_id,count(*) AS used FROM goal_runtime_usage u
        JOIN goal_dispatch d ON d.id=u.dispatch_id JOIN goal_plans p ON p.id=d.plan_id
        WHERE u.started_at BETWEEN ? AND ? GROUP BY p.goal_id""",(day_start,stamp))}
    used=sum(counts.values())
    pending=[]
    reserved={}
    available=max(0,GLOBAL_DAILY_LIMIT-used)
    for w in _candidates(db,stamp,only_ready=False):
        if not w["decision_id"] or not _eligible_work(db,w,stamp):
            continue
        if goal_threshold.rule(w["objective"]):
            pending.append(dict(action="Check saved figures",objective=w["objective"],url="/events/"+w["event_version_id"],
                reason="Evaluate the adopted condition against retained filing cells. This uses no investigation slot.",
                next_at=w["ready_at"] if w["ready_at"]>stamp else None))
            continue
        exhausted=w["ready_at"]<reset and (available<=0 or counts.get(w["goal_id"],0)+reserved.get(w["goal_id"],0)>=w["daily_limit"])
        wait=max(reset if exhausted else stamp,w["ready_at"])
        action="Wait" if wait>stamp else "Next investigation" if not reserved else "Queued investigation"
        if wait==stamp:
            reserved[w["goal_id"]]=reserved.get(w["goal_id"],0)+1
            available-=1
        reason=("Wait for the scheduled window to end and a source confirming the outcome."
                if w["kind"]=="followthrough" and w["ready_at"]>stamp else _choice_reason(w,stamp))
        pending.append(dict(action=action,objective=w["objective"],url="/events/"+w["event_version_id"],
            reason=("The remaining daily slots are used or assigned to earlier work. " if exhausted or w["detail"]=="Daily research budget reached" else "")+reason,
            next_at=wait if wait>stamp else None))
    running=[dict(r) for r in db.execute("""SELECT p.objective,d.state,r.event_version_id FROM goal_dispatch d
        JOIN goal_plans p ON p.id=d.plan_id JOIN goal_relevance r ON r.id=d.decision_id
        WHERE p.ended_at IS NULL AND d.state IN ('running','awaiting_assistant') ORDER BY d.rowid""")]
    choices=[dict(r) for r in db.execute("""SELECT p.objective,d.id,d.state,u.started_at,u.engine,c.reason,c.competing,
        r.event_version_id,ge.edition,e.question FROM goal_runtime_usage u JOIN goal_dispatch d ON d.id=u.dispatch_id
        JOIN goal_plans p ON p.id=d.plan_id JOIN goal_relevance r ON r.id=d.decision_id
        LEFT JOIN goal_investigation_choices c ON c.dispatch=d.id AND c.attempt=u.attempt
        LEFT JOIN goal_reading_editions ge ON ge.dispatch=d.id LEFT JOIN question_editions e ON e.edition=ge.edition
        WHERE u.started_at<=? ORDER BY u.started_at DESC,u.rowid DESC LIMIT 5""",(stamp,))]
    waiting=[dict(r) for r in db.execute("""SELECT p.objective,r.reason,r.next_check,r.event_version_id,r.decision
        FROM goal_relevance r JOIN goal_plans p ON p.id=r.plan_id WHERE p.ended_at IS NULL
        AND r.observed_at<=? AND r.decision IN ('suppress','later') AND NOT EXISTS (
        SELECT 1 FROM event_versions e WHERE e.supersedes=r.event_version_id)
        ORDER BY (r.decision='later') DESC,r.observed_at DESC,r.rowid DESC LIMIT 10""",(stamp,))]
    sources=[dict(r) for r in db.execute("""WITH receipts AS (
        SELECT sc.instrument_id,sc.provider,sc.finished_at,sc.status,sc.retry_at,sc.rowid AS ordering FROM source_checks sc WHERE sc.finished_at<=?
        UNION ALL SELECT s.instrument_id,s.provider,o.finished_at,CASE o.status WHEN 'completed' THEN 'ok' ELSE o.status END,
        sc.retry_at,o.rowid FROM monitor_occurrences o JOIN monitor_schedules s ON s.id=o.schedule_id
        LEFT JOIN source_checks sc ON sc.id=o.source_check_id WHERE o.status IN ('completed','failed','missed')
        AND s.superseded_at IS NULL AND o.finished_at<=?),
        last_check AS (SELECT *,row_number() OVER(PARTITION BY instrument_id,provider ORDER BY finished_at DESC,ordering DESC) AS n FROM receipts)
        SELECT l.provider,l.status,l.finished_at,i.ticker,l.retry_at FROM last_check l JOIN instruments i ON i.id=l.instrument_id WHERE l.n=1 AND l.status<>'ok'
        AND EXISTS (SELECT 1 FROM source_memberships m WHERE m.instrument_id=i.id AND m.status='active')
        ORDER BY l.finished_at DESC""",(stamp,stamp))]
    local=[dict(r) for r in db.execute("""SELECT p.objective,d.ended_at,json_extract(d.body,'$.summary') AS summary,
        json_extract(d.body,'$.threshold.matched') AS matched,ge.edition,e.question
        FROM goal_dispatch d JOIN goal_plans p ON p.id=d.plan_id JOIN goal_reading_editions ge ON ge.dispatch=d.id
        JOIN question_editions e ON e.edition=ge.edition WHERE d.state='complete' AND d.ended_at<=?
        AND p.ended_at IS NULL AND json_type(d.body,'$.threshold')='object'
        ORDER BY d.ended_at DESC,d.rowid DESC LIMIT 5""",(stamp,))]
    missed=[dict(r) for r in db.execute("""SELECT p.objective,g.due_at,g.finished_at,p.timezone FROM goal_deadlines g
        JOIN goal_plans p ON p.id=g.plan_id WHERE g.state='missed' AND g.due_at BETWEEN ? AND ?
        ORDER BY g.due_at DESC LIMIT 10""",(_shift(stamp,days=-7),stamp))]
    return dict(used=used,limit=GLOBAL_DAILY_LIMIT,reset=reset,pending=pending,running=running,choices=choices,
                waiting=waiting,sources=sources,local=local,missed=missed)


def _pending_research(db, plan, stamp):
    """Summarize unfinished commissioned event work at this goal's existing reporting deadline."""
    allowed = {item["id"] for item in goals.research_subjects(db, plan["scope"])}
    ids = []
    citation = None
    for job in db.execute("""
        SELECT j.*,v.source_ref,v.id AS event_version,v.instrument_id AS event_listing
        FROM assistant_jobs j JOIN goal_dispatch d ON d.id=j.id
        JOIN method_reports m ON m.id=j.method_id JOIN event_versions v ON v.id=m.event_version_id
        WHERE d.plan_id=? AND d.state='awaiting_assistant' AND j.state IN ('pending','running')
        AND j.created_at<=? AND NOT EXISTS(SELECT 1 FROM event_versions n WHERE n.supersedes=v.id)
        ORDER BY j.created_at,j.id
    """, (plan["id"], stamp)):
        if job["instrument_id"] not in allowed:
            continue
        if job["event_listing"] != job["instrument_id"] and not exposure.for_event(
            db, job["instrument_id"], job["event_version"]
        ):
            continue
        ids.append(job["id"])
        if citation is None:
            try:
                citation = assistant._passage(db, job, job["source_ref"])
            except ValueError:
                continue  # The queue still exists if its frozen source is no longer available.
    return {
        "count": len(ids),
        "signature": hashlib.sha256(json.dumps(ids).encode()).hexdigest() if ids else "",
    }, citation


def _run(db, work, stamp):
    prior, method_id, runtime = [], None, {}
    if work["decision_id"]:
        prior = db.execute(
            """SELECT f.* FROM goal_followups f JOIN goal_dispatch d ON d.id=f.report_id
            JOIN goal_plans p ON p.id=d.plan_id WHERE p.goal_id=? AND f.instrument_id=?
            ORDER BY f.created_at DESC,f.id LIMIT 2""",
            (work["goal_id"], work["instrument_id"]),
        ).fetchall()
        source = db.execute(
            """SELECT p.text,v.kind,v.instrument_id,d.origin FROM event_versions v JOIN evidence_passages p ON p.id=v.source_ref
                            JOIN documents d ON d.id=p.document_id
                            WHERE v.id=?""",
            (work["event_version_id"],),
        ).fetchone()
        task = work["objective"] + "\nObserved source: " + source["text"][:650]
        followthrough = None
        if work["kind"] == "followthrough":
            task += "\nCheck what the scheduled outcome established; the original schedule alone cannot prove it occurred."
            listing = universe.instrument(db, source["instrument_id"])
            if source["origin"] in sources_calendar.ROUTE_LABELS and sources_calendar.eligible(
                listing, source["origin"]
            ):
                checked = monitor._capture(db, listing, source["origin"])
                followthrough = {
                    k: checked.get(k)
                    for k in (
                        "status",
                        "receipt_id",
                        "document_id",
                        "cached",
                        "checked_at",
                    )
                }
            else:
                followthrough = {"status": "no eligible update route"}
        for f in prior:
            task += "\nPrior open question: " + f["question"][:240]
        if not is_fixture(db) and local_model.available():
            focus, runtime = local_model.choose(task[:2000], FOCI)
        else:
            focus = "expectations" if "earn" in source["kind"] else "disclosure"
            runtime = {
                "mode": "fixture" if is_fixture(db) else "local_source_tools",
                "selected_plan": focus,
            }
        result = methods.event_report(
            db,
            work["event_version_id"],
            goal_id=work["goal_id"],
            instrument_id=work["instrument_id"],
            objective=work["objective"],
            focus=focus,
            request_key=work["id"],
        )
        method_id = result["id"]
        impacts = []
        for item in goals.listings(db, work["scope"]):
            impacts.extend(
                {**link, "ticker": item["ticker"]}
                for link in exposure.for_event(db, item, work["event_version_id"])
            )
        body = {
            "title": result["title"],
            "summary": result["summary"],
            "status": result["status"],
            "exposures": impacts,
            "next_observations": result["body"]["next_observations"],
            "citations": result["body"]["citations"],
            "gaps": result["body"]["gaps"],
        }
        if followthrough is not None:
            body.update(
                title="Outcome check · " + result["title"],
                status="partial",
                followthrough=followthrough,
                summary="The scheduled window has ended. The retained event edition does not establish an outcome.",
                gaps=[
                    *body["gaps"],
                    "A dated account of what occurred is still required.",
                ],
            )
    else:
        plan = db.execute("SELECT * FROM goal_plans WHERE id=?", (work["plan_id"],)).fetchone()
        deadlines = db.execute(
            "SELECT due_at,state FROM goal_deadlines WHERE report_id=? ORDER BY due_at",
            (work["id"],),
        ).fetchall()
        since = max(plan["created_at"], _shift(deadlines[0][0] if deadlines else stamp, days=-1))
        checked = goals.coverage(db, plan, since, stamp)
        records = db.execute(
            """SELECT id,body FROM goal_dispatch WHERE plan_id=? AND decision_id IS NOT NULL
                             AND state='complete' AND ended_at BETWEEN ? AND ? ORDER BY ended_at DESC LIMIT 30""",
            (work["plan_id"], since, stamp),
        ).fetchall()
        ok = sum(c["state"] == "ok" for c in checked)
        queue, citation = _pending_research(db, plan, stamp)
        body = {
            "title": "Recovery update" if work["kind"] == "recovery" else "Scheduled research update",
            "summary": f"{len(records)} completed event investigations in the coverage interval. {ok} of {len(checked)} required source checks have a successful receipt.",
            "coverage": checked,
            "interval": [since, stamp],
            "reports": [{"id": r["id"], "title": json.loads(r["body"])["title"]} for r in records],
            "status": "complete" if checked and ok == len(checked) and not queue["count"] else "partial",
            "missed": sum(d["state"] == "missed" for d in deadlines),
            "research_queue": queue,
            "gaps": [],
            "next_observations": [],
        }
        if queue["count"]:
            gap = f"{queue['count']} event investigation(s) still await an accepted result from the connected assistant."
            body["summary"] += " " + gap
            body["gaps"].append(gap)
            body["next_observations"].append("Check the existing scheduled worker and pending jobs in monitor_health.")
            if citation:
                body["citations"] = [citation]
    from . import guidance
    body["guidance"] = guidance.interpret(
        work["objective"],
        origin="standing_goal",
        method_version=result["method"] if work["decision_id"] else "scheduled_coverage.v1",
        goal_ref=work["plan_id"],
    )
    return body, method_id, runtime, prior


def notify_report(db, dispatch_id, finished, *, key, title, message):
    """Link an accepted report to the first notice for the same shared calendar edition."""
    group = dispatch_id
    first = None
    common = db.execute(
        """SELECT d.plan_id,d.kind,c.origin_group,c.subject,c.signature FROM goal_dispatch d
        JOIN goal_relevance r ON r.id=d.decision_id JOIN event_versions e ON e.id=r.event_version_id
        JOIN calendar_reports c ON c.source_ref=e.source_ref
        WHERE d.id=? AND c.provider IN ('fed_calendar','bls_calendar')""", (dispatch_id,),
    ).fetchone()
    if common:
        group = hashlib.sha256(json.dumps(list(common)).encode()).hexdigest()
        # Older connected-assistant reports used a per-dispatch group key.
        first = db.execute(
            """SELECT g.notice_id FROM goal_report_delivery g JOIN goal_dispatch d ON d.id=g.report_id
            JOIN goal_relevance r ON r.id=d.decision_id JOIN event_versions e ON e.id=r.event_version_id
            JOIN calendar_reports c ON c.source_ref=e.source_ref
            WHERE d.plan_id=? AND d.kind=? AND c.origin_group=? AND c.subject=? AND c.signature=?
              AND c.provider IN ('fed_calendar','bls_calendar') ORDER BY g.rowid LIMIT 1""", tuple(common),
        ).fetchone()
    notice = (
        first[0]
        if first
        else delivery.enqueue(
            db,
            key=key,
            title=title,
            message=message,
            report_path="/goals/reports/" + dispatch_id,
            at=finished,
        )
    )
    db.execute("INSERT INTO goal_report_delivery VALUES(?,?,?)", (dispatch_id, notice, group))


def operational_receipts(db):
    """Aggregate local stage timestamps without returning private reports or callback addresses."""
    return {
        "local_schedule": dict(db.execute(f"""
            SELECT (SELECT min(o.scheduled_at) FROM monitor_occurrences o JOIN ({monitor.ACTIVE_SCHEDULES}) s
                    ON s.id=o.schedule_id WHERE o.status='pending')
                   AS next_source_due,
                   (SELECT min(d.due_at) FROM goal_deadlines d JOIN goal_plans p ON p.id=d.plan_id
                    WHERE p.ended_at IS NULL AND d.state='pending') AS next_goal_due,
                   (SELECT max(finished_at) FROM monitor_occurrences WHERE status='completed') AS last_source_completed
        """).fetchone()),
        "research": dict(db.execute("""
            SELECT min(CASE WHEN state='pending' THEN created_at END) AS oldest_pending,
                   max(started_at) AS last_claim, max(accepted_at) AS last_acceptance FROM assistant_jobs
        """).fetchone()),
        "delivery": dict(db.execute("""
            SELECT (SELECT enabled FROM delivery_settings) AS enabled,
                   count(CASE WHEN state='pending' THEN 1 END) AS pending_count,
                   count(CASE WHEN state='uncertain' THEN 1 END) AS uncertain_count,
                   max(created_at) AS last_queued,
                   (SELECT max(started_at) FROM delivery_attempts) AS last_attempt,
                   max(accepted_at) AS last_channel_acceptance, max(shown_at) AS last_shown
            FROM delivery_notices
        """).fetchone()),
        "platform_schedule_receipt": "unknown",
        "channel_read_receipt": "unknown",
    }


def tick(db, *, at=None):
    from . import backup, customer_research, selection_reviews
    if backup.inspecting(db):
        return None
    stamp = instant(at or now())
    peer_work=selection_reviews.tick(db,at=stamp)
    plans = goals.active(db)
    goals.reconcile_sources(db, plans, stamp)
    if plans:
        live = at is None and not is_fixture(db)
        monitor_research.publish(db, plans, stamp, read_filing=filing_passages.other_events if live else None)
        if live:
            stamp = now()  # Include the just-received primary document in the research cutoff.
    for plan in plans:
        if not customer_research.requested(plan["objective"]):
            _discover(db, plan, stamp)
            _linked(db, plan, stamp)
        _deadlines(db, plan, stamp)
    work = _claim(db, stamp)
    if not work:
        return peer_work
    rule = goal_threshold.rule(work["objective"]) if work["decision_id"] else None
    try:
        if rule:
            body, method_id, runtime, prior = None, None, {"mode": "local_source_tools"}, []
        elif work["decision_id"] and assistant.profile(db)["enabled"] and assistant.can_research(db, work["event_version_id"]):
            assistant.enqueue(db, work, stamp, clock=(lambda: stamp) if at is not None else now)
            return work["id"]
        else:
            body, method_id, runtime, prior = _run(db, work, stamp)
    except (ValueError, OSError) as exc:
        with write(db):
            db.execute(
                """UPDATE goal_dispatch SET state=CASE WHEN attempts>=3 THEN 'failed' ELSE 'ready' END,
                ready_at=?,detail=? WHERE id=? AND state='running' AND lease_id=?""",
                (
                    _shift(stamp, minutes=5),
                    str(exc)[:240] if isinstance(exc, ValueError) else "Source unavailable",
                    work["id"],
                    work["lease_id"],
                ),
            )
        return work["id"]
    finished = instant(at or now())
    with write(db):
        if work["decision_id"] and not _eligible_work(db, work, finished):
            db.execute(
                """UPDATE goal_dispatch SET state='superseded',ended_at=?,detail='Event or scope changed during research'
                        WHERE id=? AND state='running' AND lease_id=?""",
                (finished, work["id"], work["lease_id"]),
            )
            return work["id"]
        if rule:
            body = goal_threshold.report(db, work, rule, finished)
            finished = instant(at or now())
        changed = db.execute(
            """UPDATE goal_dispatch SET state='complete',ended_at=?,method_report=?,body=?,runtime=?
            WHERE id=? AND state='running' AND lease_id=? AND lease_until>? AND EXISTS(
            SELECT 1 FROM goal_plans p WHERE p.id=plan_id AND p.ended_at IS NULL) AND
            (kind<>'scheduled' OR EXISTS(SELECT 1 FROM goal_deadlines g WHERE g.report_id=goal_dispatch.id AND g.state='started'))""",
            (
                finished,
                method_id,
                json.dumps(body),
                json.dumps(runtime),
                work["id"],
                work["lease_id"],
                finished,
            ),
        ).rowcount
        if changed:
            if work["decision_id"] and not rule and runtime.get("mode"):
                db.execute("UPDATE goal_runtime_usage SET engine=? WHERE dispatch_id=? AND attempt=?",
                    (runtime["mode"],work["id"],work["attempts"]+1))
            for f in prior:
                db.execute("INSERT INTO goal_context_reads VALUES(?,?)", (work["id"], f["id"]))
            for question in body["next_observations"]:
                db.execute(
                    "INSERT OR IGNORE INTO goal_followups VALUES(?,?,?,?,?)",
                    (
                        uid("followup"),
                        work["id"],
                        work["instrument_id"],
                        question,
                        finished,
                    ),
                )
            db.execute(
                """UPDATE goal_deadlines SET state=CASE WHEN state='missed' OR (due_at<? AND
                (SELECT intent FROM goal_plans WHERE id=plan_id)='report_by') THEN 'missed' ELSE 'completed' END,
                finished_at=? WHERE report_id=?""",
                (finished, finished, work["id"]),
            )
            from .question_sources import from_goal
            edition = from_goal(db, work["id"])
            if db.execute("SELECT attention FROM question_editions WHERE edition=?", (edition,)).fetchone()[0] != "quiet":
                profile = assistant.profile(db)
                title = profile["label"] + " · research update" if profile["replay_clock"] else "Stock Insight research update"
                message = body["summary"] if rule else "A research report is ready in your private desk."
                notify_report(db, work["id"], finished, key="goal:" + work["id"], title=title,
                              message=message)
    return work["id"]

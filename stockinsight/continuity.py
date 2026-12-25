"""Observed scheduler activity, recovery scope, and natural-event verification."""

import sqlite3
from contextlib import closing
from datetime import date, datetime

from . import macro
from .agent_tasks import shift
from .db import now, schema_version, write


# Independent of the feed status. A successful pass with an empty queue counts.
LANE_LIMITS = {"fast":150,"reference":300,"router":150,"sender":150,"observations":900}


def start_lanes(db, stamp):
    db.executemany("INSERT OR REPLACE INTO scheduler_lanes VALUES(?,?,NULL)",
                   [(key,stamp) for key in LANE_LIMITS])


def progress(db, lane, stamp):
    db.execute("UPDATE scheduler_lanes SET last_ok=? WHERE lane=? AND coalesce(last_ok,started_at)<=?",
               (stamp,lane,stamp))


def lanes(db, stamp):
    states = []
    for name,started,checked in db.execute("SELECT lane,started_at,last_ok FROM scheduler_lanes"):
        if name not in LANE_LIMITS or started>stamp:
            continue
        stalled = (checked or started)<shift(stamp,-LANE_LIMITS[name])
        states.append(dict(lane=name,started_at=started,last_ok=checked,
                           state="stalled" if stalled else "ok" if checked else "starting"))
    return states


def channel(db, phase, at):
    """Record local connector evidence separately from provider callbacks and display receipts."""
    prior = db.execute("SELECT * FROM channel_windows ORDER BY started_at DESC LIMIT 1").fetchone()
    if prior and prior[1]>at:
        return
    if prior and phase==prior[2] and prior[1]>=shift(at,-120):
        db.execute("UPDATE channel_windows SET last_at=? WHERE started_at=?",(at,prior[0]))
    elif prior or phase!="stopped":
        db.execute("INSERT OR IGNORE INTO channel_windows VALUES(?,?,?)",(at,at,phase))


def _channel(db, stamp):
    current = db.execute("""SELECT phase,last_at,started_at FROM channel_windows
        WHERE last_at<=? ORDER BY started_at DESC LIMIT 1""",(stamp,)).fetchone()
    if not current or current[0]=="stopped":
        return
    restored = db.execute("""SELECT max(last_at) FROM channel_windows WHERE phase='ready' AND last_at<=?""",
                          (stamp,)).fetchone()[0]
    return dict(phase=current[0] if current[1]>=shift(stamp,-150) else "stale",
                checked_at=current[1],since=current[2],last_ok=restored)


def feed_coverage(conn,end,prices=None):
    """Distinguish known reductions in scope from outages that stop an everyday decision."""
    active,other,limits = _classify_feeds(conn,end,prices)
    return active,len(other),limits


def _classify_feeds(conn,end,prices=None):
    from . import funds, session_prices, universe
    rows = conn.execute("""SELECT source_id,coverage,last_success,next_due,watermark,cursor IS NOT NULL AS replay
        FROM feed_state WHERE active""").fetchall()
    threshold = shift(end,-150)
    good = {r["source_id"] for r in rows if r["coverage"]=="ok" and r["last_success"] and r["next_due"]>=threshold}
    other = {r["source_id"]:r for r in rows if r["source_id"] not in good}
    active = dict(total=len(rows),healthy=len(good),replaying=sum(r["replay"] for r in rows),
                  last_success=max((r["last_success"] for r in rows if r["last_success"]),default=None))
    limits = []
    local_funds = [k for k,r in other.items() if k.startswith(funds.PREFIX) and r["next_due"]>=threshold]
    ok_funds = sum(k.startswith(funds.PREFIX) for k in good)
    if (local_funds and funds.DIRECTORY_KEY in good and ok_funds and
            len(local_funds)<=max(1,ok_funds//4)):
        for key in local_funds:
            other.pop(key)
        limits.append(f"{len(local_funds)} 只基金的披露待核实")
    if {"bls_series","nyfed_schedule"}<=good and other.keys() & {"bls_calendar","bls_latest"}:
        other.pop("bls_calendar",None)
        other.pop("bls_latest",None)
        limits.append("BLS 仅能交叉核对日程和部分数据，公告覆盖受限")
    pr = other.get(session_prices.KEY)
    if pr and pr["coverage"]=="partial" and pr["next_due"]>=threshold and prices is None:
        state = {session_prices.KEY:dict(pr,overdue=False)}
        quotes = [session_prices.read(conn,row,end,state) for row in universe.active_instruments(conn)
                  if session_prices.eligible(row)]
        prices = dict(eligible=len(quotes),ready=sum(q["status"]=="ready" for q in quotes))
    if (pr and pr["coverage"]=="partial" and pr["next_due"]>=threshold and prices["ready"]
            and prices["ready"]*5>=prices["eligible"]*4):
        other.pop(session_prices.KEY)
        gap = prices["eligible"]-prices["ready"]
        limits.append(f"{gap} 只收盘口径待核实" if gap else "收盘数据覆盖不全")
    return active,other,limits


def issues(db, stamp):
    """Compact, privacy-preserving checks usable without HTTP, Dot or a model."""
    faults = []
    seen = db.execute("SELECT last_seen_at FROM service_windows ORDER BY started_at DESC LIMIT 1").fetchone()
    if not seen or seen[0] < shift(stamp, -150):
        faults.append("scheduler")
    if any(r["state"]=="stalled" for r in lanes(db,stamp)):
        faults.append("stalled")
    overdue, failed = db.execute("""SELECT sum(next_due<?),sum(coverage IN ('degraded','empty','partial'))
        FROM feed_state WHERE active""", (shift(stamp,-150),)).fetchone()
    if overdue:
        faults.append("overdue")
    gateway = _channel(db,stamp)
    if gateway and gateway["phase"]!="ready":
        faults.append("connection")
    if db.execute("""SELECT 1 FROM agent_tasks WHERE scope='public' AND state IN ('ready','leased')
                  AND (deadline<=? OR (attempts=0 AND ((lane='fast' AND created_at<=?)
                  OR (lane<>'fast' AND created_at<=?)))) LIMIT 1""",
                  (stamp, shift(stamp,-90),shift(stamp,-900))).fetchone():
        faults.append("unclaimed")
    counts = {r[0] for r in db.execute("SELECT name FROM subscriptions WHERE destination<>'' AND expires>?", (stamp,))}
    calls = dict(db.execute("SELECT operation,last_at FROM assistant_activity"))
    if "alert.qualified" not in counts and calls.get("list_reports","") < shift(stamp,-900):
        faults.append("main")
    assisted = db.execute("""SELECT 1 FROM last_worker_poll l JOIN assisted_tasks a ON a.task_id=l.task_id
        WHERE l.polled_at=?""",(calls.get("claim_task",""),)).fetchone()
    if not {"agent.requested","research.requested"} <= counts and (assisted or calls.get("claim_task","") < shift(stamp,-900)):
        faults.append("worker")
    if db.execute("""SELECT 1 FROM outbox o WHERE o.active AND o.name='alert.qualified'
            AND o.fully_fetched_at IS NULL AND o.created_at<=? AND NOT EXISTS (SELECT 1
            FROM delivery_receipts r WHERE r.event_id=o.id AND r.surface IN ('main_dot','main_assistant')
            AND r.outcome='observed') LIMIT 1""", (shift(stamp,-900),)).fetchone():
        faults.append("unfetched")
    if failed:
        faults.append("feeds")
    return faults


def inspect(path, *, include_sources=False):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        schema_version(db)
        checked = now()
        urgent = db.execute("""SELECT max(o.rowid) FROM outbox o JOIN analysis_reports a ON o.id=a.id
            WHERE o.name='alert.qualified' AND o.active AND a.tier=1 AND a.kind='analysis'
            AND o.created_at BETWEEN ? AND ? AND o.first_fetched_at IS NULL AND NOT EXISTS
            (SELECT 1 FROM delivery_receipts r WHERE r.event_id=o.id AND r.surface IN ('main_assistant','main_dot')
             AND r.outcome='observed')""",(shift(checked,-1800),shift(checked,-90))).fetchone()[0]
        faults = issues(db,checked)
        other = _classify_feeds(db,checked)[1] if "feeds" in faults else {}
        result = dict(checked_at=checked,issues=faults,limited_only="feeds" in faults and not other,
                      unfetched_urgent=urgent)
        if include_sources:
            # Local watchdog only. A successful retry between two samples starts a new outage.
            result["outages"] = {key:row["last_success"] if row["coverage"]=="degraded" else None
                                 for key,row in other.items() if row["coverage"] in ("degraded","empty","partial")}
            if "overdue" in faults:
                result["overdue_sources"] = dict(db.execute(
                    "SELECT source_id,next_due FROM feed_state WHERE active AND next_due<?", (shift(checked,-150),)))
        return result


def pulse(db, stamp):
    db.execute("INSERT OR IGNORE INTO monitor_trial VALUES(1,?)", (stamp,))
    previous = db.execute("SELECT * FROM service_windows ORDER BY started_at DESC LIMIT 1").fetchone()
    if previous and previous["last_seen_at"] > shift(stamp, -30):
        return
    if previous and previous["last_seen_at"] >= shift(stamp, -300):
        db.execute("UPDATE service_windows SET last_seen_at=? WHERE started_at=?", (stamp, previous[0]))
    else:
        db.execute("INSERT INTO service_windows VALUES(?,?)", (stamp, stamp))
    # Keep the detailed failure, change and service history. Bound repetitive successful polls.
    db.execute("""DELETE FROM feed_checks WHERE id IN (SELECT id FROM feed_checks
        WHERE finished_at<? AND result='ok' AND observed=0 ORDER BY finished_at DESC LIMIT 250)""",
               (shift(stamp, -45*86400),))


def recovered(db, recovery, key, start, end, limitation):
    db.execute("""INSERT INTO recovery_windows VALUES(?,?,?,?,?)
        ON CONFLICT(recovery,source_id) DO UPDATE SET
        start_at=min(start_at,excluded.start_at),end_at=max(end_at,excluded.end_at),
        limitation=coalesce(limitation,excluded.limitation)""", (recovery,key,start,end,limitation))


def scope(db, group):
    start, end, n = db.execute("""SELECT min(start_at),max(end_at),count(*) FROM recovery_windows
                                 WHERE recovery=?""", (group,)).fetchone()
    gaps = [dict(r) for r in db.execute("""SELECT source_id,start_at,end_at,limitation FROM recovery_windows
        WHERE recovery=? AND limitation IS NOT NULL ORDER BY source_id""", (group,))]
    return dict(window_start=start,window_end=end,source_count=n,unverified_count=len(gaps),unverified=gaps[:20])


def _interruptions(db, stamp, start):
    rows = db.execute("""SELECT * FROM service_windows WHERE started_at<=? AND last_seen_at>=?
              UNION SELECT * FROM (SELECT * FROM service_windows WHERE last_seen_at<? ORDER BY started_at DESC LIMIT 1)
              ORDER BY started_at""", (stamp,start,start))
    gaps, last = [], None
    for row in rows:
        if last:
            gaps.append(dict(start_at=last,end_at=row[0]))
        last = row[1]
    if last and last < shift(stamp,-300):
        gaps.append(dict(start_at=last,end_at=None))
    for gap in gaps:
        gap["seconds"] = int((datetime.fromisoformat(gap["end_at"] or stamp) -
                              datetime.fromisoformat(max(start,gap["start_at"]))).total_seconds())
    return dict(last_seen_at=last,gaps=list(reversed(gaps[-10:])),interruption_count=len(gaps),
                interrupted_seconds=sum(item["seconds"] for item in gaps))


def release_checks(db, stamp):
    """Check the usual preceding reference month; the target is a schedule, not publication proof."""
    rows = db.execute("""SELECT external_id,occurred_at,received_at,url FROM event_versions e
        WHERE source_id='nyfed_schedule' AND received_at<=? AND occurred_at>=?
        AND NOT EXISTS (SELECT 1 FROM event_versions v WHERE v.source_id=e.source_id
        AND v.external_id=e.external_id AND v.version>e.version AND v.received_at<=?)
        ORDER BY occurred_at""", (stamp, shift(stamp,-35*86400), stamp))
    checks = []
    for key, scheduled, recorded, url in rows:
        indicator, month = key.split(":")
        expected = macro._month(date.fromisoformat(month+"-01"), 1)
        target = shift(scheduled,1800)
        row = db.execute("""SELECT e.received_at,e.qualification,e.recovery,e.url,e.title,e.event_id,e.version,
                a.id AS report_id,a.delivery_event_id AS inbox_id,o.first_fetched_at,
                (SELECT min(r.observed_at) FROM delivery_receipts r WHERE r.event_id=o.id
                 AND r.surface IN ('main_assistant','main_dot') AND r.outcome='observed') AS main_at,
                (SELECT r.observed_at FROM delivery_receipts r WHERE r.event_id=o.id
                 AND r.surface='phone_lock_screen' AND r.outcome='observed') AS phone_at
            FROM event_versions e LEFT JOIN analysis_reports original
                 ON original.id=json_extract(e.structured_facts,'$.alert_id') AND original.delivered IS NOT NULL
            LEFT JOIN analysis_reports a ON a.id=coalesce(original.id,json_extract(e.report,'$.alert_id'))
            LEFT JOIN outbox o ON o.id=a.delivery_event_id
            WHERE e.source_id='bls_series' AND e.external_id=? AND e.received_at<=?
            ORDER BY e.version LIMIT 1""", (indicator+":"+expected,stamp)).fetchone()
        status = "planned" if scheduled>stamp else "awaiting" if stamp<=target else "missing"
        if row:
            if recorded>scheduled or row["qualification"]=="baseline" or row["recovery"]:
                status = "retrospective"
            elif row["received_at"] < scheduled:
                status = "check_period"
            elif row["received_at"] > target:
                status = "late_data"
            else:
                status = "seen"
        checks.append(dict(indicator=indicator,name=macro.SERIES[indicator][0],scheduled_at=scheduled,
                           calendar_at=recorded,calendar_url=url,expected_period=expected,status=status,
                           observation=dict(row) if row else None))
    return checks


def policy_checks(db,stamp):
    """Use the link from the official calendar to check the independently collected press feed."""
    today = datetime.fromisoformat(stamp).astimezone(macro.ET).date().isoformat()
    start = datetime.fromisoformat(shift(stamp,-35*86400)).astimezone(macro.ET).date().isoformat()
    rows = db.execute("""SELECT m.*, e.received_at,e.published_at,e.qualification,
              a.delivery_event_id AS inbox_id FROM policy_meetings m
        LEFT JOIN event_versions e ON e.rowid=(SELECT v.rowid FROM event_versions v
          WHERE v.source_id='fed_monetary' AND v.url=m.statement AND v.received_at<=?
          ORDER BY v.received_at,v.rowid LIMIT 1)
        LEFT JOIN analysis_reports a ON a.id=coalesce((SELECT r.id FROM analysis_reports r
          WHERE r.id=json_extract(e.structured_facts,'$.alert_id') AND r.delivered IS NOT NULL),
          json_extract(e.report,'$.alert_id'))
        WHERE m.active AND m.ending>=? AND m.checked_at<=? ORDER BY m.ending LIMIT 5""",
        (stamp,start,stamp))
    results = []
    for row in rows:
        if row["strategy"]:
            status = "strategy"
        elif row["ending"]>today:
            status = "planned"
        elif not row["statement"]:
            status = "check_page" if row["ending"]<today else "awaiting"
        elif not row["received_at"]:
            status = "missing"
        elif not row["published_at"] or row["first_seen"]>=row["published_at"] or row["qualification"]=="baseline":
            status = "retrospective"
        elif row["received_at"]<row["published_at"]:
            status = "check_time"
        else:
            status = "seen" if row["received_at"]<=shift(row["published_at"],1800) else "late_data"
        results.append(dict(row,status=status))
    return results


def filing_checks(db,start,stamp):
    """Join two collection paths by SEC accession, including secondary witnesses of one edition."""
    sources = db.execute("""SELECT count(*) FILTER(WHERE source_id='edgar_8k'),
        count(*) FILTER(WHERE source_id LIKE 'sec:%') FROM feed_state WHERE active""").fetchone()
    rows = db.execute("""WITH observed AS (
        SELECT d.issuer_cik AS issuer,w.witness_id AS accession,
           min(d.received_at) FILTER (WHERE w.witness_source='edgar_8k') AS market_at,
           min(d.received_at) FILTER (WHERE w.witness_source='sec:'||d.issuer_cik) AS company_at,
           min(d.published_at) FILTER (WHERE w.witness_source='sec:'||d.issuer_cik) AS published_at,
           min(d.received_at) AS first_at, max(e.recovery IS NOT NULL) AS recovered
        FROM event_versions e JOIN event_evidence w USING(event_id,version)
        JOIN passages p ON p.id=w.passage_id JOIN documents d ON d.id=p.document_id
        JOIN feed_state f ON f.source_id='sec:'||d.issuer_cik AND f.active
        WHERE e.received_at BETWEEN ? AND ? AND d.received_at<=? AND e.qualification<>'baseline'
        AND (w.witness_source='edgar_8k' OR (w.witness_source=f.source_id AND
              (d.title LIKE '8-K · %' OR d.title LIKE '8-K/A · %')))
        GROUP BY d.issuer_cik,w.witness_id
    ) SELECT * FROM observed ORDER BY first_at DESC""",(start,stamp,stamp))
    summary = dict(active=bool(all(sources)),issuers=sources[1],total=0,both=0,
                   company_only=0,market_only=0,waiting=0,recovered=0,unmatched=[])
    deadline = shift(stamp,-1800)
    for row in rows:
        summary["total"] += 1
        summary["recovered"] += row["recovered"]
        status = ("both" if row["market_at"] and row["company_at"] else
                  "waiting" if row["first_at"]>deadline else
                  "company_only" if row["company_at"] else "market_only")
        summary[status] += 1
        if status.endswith("_only") and len(summary["unmatched"])<10:
            summary["unmatched"].append(dict(row,status=status))
    return summary


def assist(db, task_id):
    """Exclude operator intervention from autonomous trials, without changing the original job."""
    with write(db):
        row = db.execute("SELECT 1 FROM agent_tasks WHERE scope='public' AND id=?",(task_id,)).fetchone()
        if not row:
            raise ValueError("Unknown public task.")
        db.execute("INSERT OR IGNORE INTO assisted_tasks VALUES(?,?)",(task_id,now()))
        return dict(task_id=task_id,assisted=True)


def _natural(db, start, stamp):
    # Count unique visible reports, not each constituent of a digest. Exclude
    # initialization, recoveries, test alerts and operational notices. A
    # manually selected news review also makes its delivery envelope assisted.
    reports = db.execute("""WITH classified AS (
          SELECT a.delivery_event_id AS event_id,
                 max(json_extract(a.body,'$.review_of') IS NOT NULL
                   OR EXISTS(SELECT 1 FROM assisted_tasks t WHERE t.task_id=json_extract(a.body,'$.job_id'))
                   OR EXISTS(SELECT 1 FROM json_each(a.body,'$.sources') s
                          JOIN event_versions v ON v.event_id=substr(s.value->>'member',1,32)
                              AND v.version=substr(s.value->>'member',34)
                          JOIN assisted_tasks t ON t.task_id=v.task_id
                          WHERE json_extract(a.body,'$.evidence_status')='assistant_analysis')) AS assisted
          FROM analysis_reports a
          WHERE a.recovery IS NULL AND a.kind IN ('analysis','research_review')
          AND a.delivered BETWEEN :start AND :stamp AND a.tier<3
          GROUP BY a.delivery_event_id
        )
        SELECT count(*) AS reports,(SELECT count(*) FROM classified WHERE assisted) AS assisted_reports,
           coalesce(sum(o.first_fetched_at<=:stamp),0) AS fetched,
           coalesce(sum(o.fully_fetched_at<=:stamp),0) AS complete,
           coalesce(sum(EXISTS(SELECT 1 FROM deliveries d WHERE d.event_id=o.id
                               AND d.accepted_at<=:stamp)),0) AS accepted,
           coalesce(sum(EXISTS(SELECT 1 FROM delivery_receipts r WHERE r.event_id=o.id
                               AND r.outcome='observed' AND r.observed_at<=:stamp
                               AND r.surface IN ('main_assistant','main_dot'))),0) AS main,
           coalesce(sum(EXISTS(SELECT 1 FROM delivery_receipts r WHERE r.event_id=o.id
                               AND r.outcome='observed' AND r.observed_at<=:stamp AND r.surface='phone_lock_screen')),0) AS phone
        FROM classified c JOIN outbox o ON o.id=c.event_id AND o.name='alert.qualified'
        WHERE c.assisted=0""",dict(start=start,stamp=stamp)).fetchone()
    unreviewed = db.execute("""SELECT count(*) FROM event_versions e JOIN agent_tasks t ON t.id=e.task_id
        WHERE e.received_at BETWEEN ? AND ? AND e.recovery IS NULL
        AND t.state='expired' AND e.report IS NULL""",(start,stamp)).fetchone()[0]
    feedback = dict(db.execute("""SELECT outcome,count(*) FROM attention_feedback f JOIN analysis_reports a
        ON f.report_id=a.id WHERE a.created_at BETWEEN ? AND ? AND a.recovery IS NULL
        GROUP BY outcome""", (start,stamp)))
    return dict(reports,expired_without_decision=unreviewed,feedback=feedback)


def feedback(db, report_id, outcome):
    if outcome not in ("useful","noise","duplicate","missed"):
        raise ValueError("Unknown feedback outcome.")
    with write(db):
        if not db.execute("""SELECT 1 FROM analysis_reports WHERE id=?
                          AND kind IN ('analysis','digest','research_review','catch_up')""",(report_id,)).fetchone():
            raise ValueError("Choose a research or monitoring report.")
        db.execute("""INSERT INTO attention_feedback VALUES(?,?,?) ON CONFLICT(report_id) DO UPDATE SET
                   outcome=excluded.outcome,recorded_at=excluded.recorded_at""",(report_id,outcome,now()))
    return dict(report_id=report_id,outcome=outcome)


def worker_run(db,start,stamp):
    """Count completed public work separately from report visibility, operator assistance and old gaps."""
    return [dict(r) for r in db.execute("""WITH eligible AS (
        SELECT t.state,t.attempts,
            (a.task_id IS NOT NULL OR json_extract(t.context,'$.review_of') IS NOT NULL) AS manual,CASE
            WHEN t.kind='triage' AND json_extract(t.context,'$.recovery') IS NOT NULL THEN 'recovery'
            WHEN t.kind='research' AND EXISTS(SELECT 1 FROM review_runs h
                         WHERE h.job_id=t.id OR h.evidence_job=t.id) THEN 'review'
            ELSE t.kind END AS category
        FROM agent_tasks t LEFT JOIN assisted_tasks a ON a.task_id=t.id
        WHERE t.scope='public' AND t.created_at BETWEEN ? AND ?)
        SELECT category,count(*) AS tasks,sum(manual) AS assisted,
           count(*) FILTER (WHERE NOT manual AND attempts>0) AS claimed,
           count(*) FILTER (WHERE NOT manual AND state='done') AS finished,
           count(*) FILTER (WHERE NOT manual AND state='expired') AS expired,
           count(*) FILTER (WHERE NOT manual AND state IN ('ready','leased')) AS pending
        FROM eligible GROUP BY category ORDER BY category""",(start,stamp))]


def latest_triage(db,start,stamp):
    """One edition of the latest completed unattended decision. Keep the text in the local UI."""
    row = db.execute("""SELECT v.source_id,a.tier,v.published_at,v.received_at,t.created_at AS queued_at,
              t.first_claimed_at,a.created_at AS decided_at,json_extract(a.body,'$.headline') AS headline,
              json_extract(a.body,'$.next_check') AS next_check
        FROM event_versions v JOIN agent_tasks t ON t.id=v.task_id
        JOIN analysis_reports a ON a.id=json_extract(v.report,'$.alert_id')
        WHERE v.lane IN ('batch','fast') AND t.created_at BETWEEN ? AND ? AND t.scope='public'
              AND t.kind='triage' AND t.state='done' AND t.first_claimed_at IS NOT NULL
              AND a.kind='analysis' AND a.created_at<=? AND a.recovery IS NULL AND v.recovery IS NULL
              AND json_extract(a.body,'$.evidence_status')='assistant_analysis'
              AND NOT EXISTS (SELECT 1 FROM assisted_tasks m WHERE m.task_id=t.id)
        ORDER BY a.created_at DESC,v.received_at DESC,v.event_id DESC LIMIT 1""",(start,stamp,stamp)).fetchone()
    if not row:
        return
    def elapsed(a,b):
        if not a or len(a)<=10 or not b or b<a:
            return
        seconds = int((datetime.fromisoformat(b)-datetime.fromisoformat(a)).total_seconds())
        minutes,sec = divmod(seconds,60)
        return (f"{minutes} 分 " if minutes else "")+f"{sec} 秒"
    return dict(row,publication=elapsed(row["published_at"],row["received_at"]),
                queue=elapsed(row["received_at"],row["queued_at"]),
                claim=elapsed(row["queued_at"],row["first_claimed_at"]),
                decision=elapsed(row["first_claimed_at"],row["decided_at"]))


def summary(db, stamp):
    from . import assistant_events
    start = shift(stamp,-14*86400)
    first = db.execute("SELECT started_at FROM monitor_trial").fetchone()
    since = max(start,first[0]) if first else stamp
    return dict(since=since,trial_started_at=first[0] if first else None,issues=issues(db,stamp),
                connection=_channel(db,stamp),lanes=lanes(db,stamp),
                recent_delivery=assistant_events.recent_delivery(db,stamp),
                connection_history=[dict(r) for r in db.execute("""SELECT phase,started_at,last_at
                     FROM channel_windows WHERE last_at>=? AND last_at<=? AND phase!='stopped'
                     ORDER BY started_at DESC LIMIT 12""",(start,stamp))],
                trial_minimum_at=shift(first[0],14*86400) if first else None,
                worker=worker_run(db,since,stamp),natural=_natural(db,since,stamp),
                scheduled=release_checks(db,stamp),meetings=policy_checks(db,stamp),
                filings=filing_checks(db,since,stamp),
                **_interruptions(db,stamp,start))

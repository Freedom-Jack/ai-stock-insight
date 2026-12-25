"""Read models for the interactive workbench. Group editions before filtering or paging."""

from collections import Counter
from datetime import datetime, timedelta
import json

from . import agent_tasks, continuity, db, judgments, routing, splits, universe


# Reports are appended when analysis finishes. A late worker may analyze an
# older article after newer articles, so article row IDs cannot order reports.
# Negative cursors keep pre-Worker alerts page-able in their original order.
_STORIES = """
WITH entries AS (
    SELECT rowid AS cursor, json_extract(body,'$.story_id') AS story_id,
           tier,body AS report,created_at AS stamp,NULL AS event_id,NULL AS version,recovery,
           CASE WHEN json_extract(body,'$.category') IS NULL THEN
               (SELECT kind FROM event_versions WHERE alert_id=r.id) END AS kind
    FROM analysis_reports r WHERE kind='analysis' AND tier IN (1,2) AND created_at>=:since
      -- A silent review can cancel a deferred source alert before its first digest.
      AND (tier=1 OR due_at IS NOT NULL OR delivered IS NOT NULL OR recovery IS NOT NULL
           OR json_extract(body,'$.evidence_status') IS NOT 'source_only')
    UNION ALL
    SELECT rowid-9223372036854775807,event_id,tier,report,received_at,event_id,version,recovery,kind
    FROM event_versions WHERE tier IN (1,2) AND report IS NOT NULL AND received_at>=:since
      AND json_extract(report,'$.story_id') IS NULL
), latest AS (
    SELECT *, row_number() OVER (PARTITION BY story_id ORDER BY cursor DESC) AS edition FROM entries
)
"""


def _summary(row,*,checked=None):
    item = json.loads(row["report"])
    brief = item.get("brief") or {}
    sources = item.get("sources") or []
    event_id, version = row["event_id"], row["version"]
    if sources:
        event_id, version = sources[0]["member"].rsplit(".",1)
    return dict(report_id=item["alert_id"], event_id=event_id, version=version,
                tier=row["tier"], headline=brief.get("title") or item["headline"],recovered=bool(row["recovery"]),
                impact=brief.get("impact") if brief else item.get("impact",item.get("transmission")),
                affected=item.get("affected", []),
                next_check=item.get("next_check"),followup=checked,
                direction=item.get("direction", "unknown"), category=item.get("category") or row["kind"],
                symbol_directions=item.get("symbol_directions", {}),
                created_at=row["stamp"], source_count=len({s["source"] for s in [*sources,*item.get("review_sources",[])]}) or 1)


def _summaries(conn,rows,as_of):
    """Display a later check only for the exact edition the operator chose to verify."""
    updates = {}
    stories = {r["story_id"] for r in rows if r["story_id"]}
    if stories:
        for job in conn.execute("""SELECT j.id,j.request_key,j.accepted_at,j.cutoff,
                   json_extract(j.result,'$.next_check') AS next_check,
                   (SELECT json_group_array(passage_id) FROM job_passages p
                     WHERE p.job_id=j.id AND p.assigned) AS refs
            FROM research_jobs j JOIN agent_tasks t ON j.id=t.id AND t.scope='public'
            WHERE j.request_key GLOB 'ask:verify-*' AND j.state='accepted' AND j.accepted_at<=?
              AND substr(j.request_key,12,32) IN (SELECT value FROM json_each(?))
            ORDER BY j.accepted_at DESC""",(as_of,json.dumps(list(stories)))):
            updates.setdefault(job["request_key"][11:43],[]).append(job)
    result = []
    for row in rows:
        checked = None
        for job in updates.get(row["story_id"],()):
            refs = sorted(json.loads(job["refs"]))
            here = json.loads(row["report"])
            if (job["cutoff"]>=row["stamp"] and refs and set(here.get("passage_ids",[]))<=set(refs)
                    and job["request_key"]=="ask:"+_verification_key(row["story_id"],here["alert_id"],refs)):
                checked = dict(job_id=job["id"],checked_at=job["accepted_at"],next_check=job["next_check"])
                break
        result.append(_summary(row,checked=checked))
    return result


def feed(conn, kind, tier=None, before=None, symbol=""):
    if kind == "analysis":
        rows = conn.execute(_STORIES + """
            SELECT * FROM latest WHERE edition=1 AND (:before IS NULL OR cursor<:before) AND (:tier IS NULL OR tier=:tier)
            AND (:symbol='' OR EXISTS (SELECT 1 FROM json_each(report,'$.affected') WHERE upper(value)=upper(:symbol)))
            ORDER BY cursor DESC LIMIT 41""", dict(since="",before=before,tier=tier,symbol=symbol)).fetchall()
        items = _summaries(conn,rows[:40],db.now())
    else:
        rows = conn.execute("""SELECT rowid AS cursor,id,created_at,kind,
            json_extract(body,'$.headline') AS headline,json_array_length(body,'$.report_ids') AS total
            FROM analysis_reports WHERE kind=? AND (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT 41""",
            (kind,before,before)).fetchall()
        items = [dict(row) for row in rows[:40]]
    return dict(items=items, next_before=str(rows[39]["cursor"]) if len(rows)>40 else None)


def overview(conn):
    end = db.now()
    start = db.instant((datetime.fromisoformat(end) - timedelta(hours=24)).isoformat())
    rows = conn.execute(_STORIES + """
        SELECT * FROM latest WHERE edition=1 AND stamp<=:end ORDER BY stamp DESC,cursor DESC""", dict(since=start,end=end))
    all_items = _summaries(conn,rows.fetchall(),end)
    items = [r for r in all_items if not r["recovered"]]
    recovered = len(all_items)-len(items)
    return dict(as_of=end, start=start, total=len(items), urgent=sum(r["tier"]==1 for r in items),
                affected=len({s for r in items for s in r["affected"]}), recent=items[:12],
                brief=_brief(conn,items,start,end,recovered))


def _brief(conn,items,start,end,recovered):
    """One daily answer for the workbench and Main. A silent queue cannot establish healthy coverage."""
    issues = continuity.issues(conn,end)
    watch = judgments.following(conn)
    coverage = Counter(s["coverage"] for s in watch.values())
    accounts = Counter(s["accounts_status"] for s in watch.values() if s["accounts_status"])
    questions = sum(bool(s["operating_question"]) for s in watch.values())
    statement = conn.execute("""SELECT j.id AS job_id,i.ticker,j.accepted_at FROM research_jobs j
        JOIN agent_tasks t ON t.id=j.id JOIN research_cases c ON c.id=j.case_id
        JOIN instruments i ON i.id=c.instrument_id AND i.cik=c.issuer_cik
        WHERE j.request_key GLOB 'ask:operating-*' AND j.state='accepted' AND j.accepted_at BETWEEN ? AND ?
          AND json_extract(t.context,'$.assigned_only') AND EXISTS (SELECT 1 FROM watchlist_members m
              JOIN watchlists w ON w.active_snapshot_id=m.snapshot_id WHERE m.instrument_id=i.id)
        ORDER BY j.accepted_at DESC LIMIT 1""",(start,end)).fetchone()
    prices = [s["price"] for s in watch.values() if s["price"]]
    current = [q for q in prices if q["status"]=="ready"]
    pricing = dict(eligible=len(prices),ready=len(current),limited=sum(bool(q.get("limited")) for q in current),
                   unusual=sum(bool(q.get("unusual")) for q in current),day=max((q["day"] for q in current),default=None))
    fund_stats = Counter(s["fund"].get("status") for s in watch.values() if s.get("fund"))
    active,failing,limits = continuity.feed_coverage(conn,end,pricing)
    notices = [n for n in splits.checks(conn,end) if n["expected_at"]>=agent_tasks.shift(end,-14*86400)]
    outstanding = sum(n["state"] in ("missing","unverified") for n in notices)
    if outstanding:
        limits.append(f"{outstanding} 项拆并股复权待核对")
    if fund_stats["stale"] and not any("基金" in l for l in limits):
        limits.append(f"{fund_stats['stale']} 只基金披露已过期或中断")
    pending,missed,reviewed = conn.execute("""SELECT count(*) FILTER (WHERE state IN ('ready','leased')),
            count(*) FILTER (WHERE state='expired'),
            count(*) FILTER (WHERE state='expired' AND kind='triage'
                AND EXISTS (SELECT 1 FROM event_versions WHERE task_id=t.id)
                AND NOT EXISTS (SELECT 1 FROM event_versions e LEFT JOIN late_reviews l USING(event_id,version)
                    LEFT JOIN agent_tasks a ON a.id=l.task_id WHERE e.task_id=t.id AND a.state IS NOT 'done'))
            FROM agent_tasks t WHERE scope='public' AND (state IN ('ready','leased')
                  OR (state='expired' AND coalesce(expired_at,deadline) BETWEEN ? AND ?))""",(start,end)).fetchone()
    studies = conn.execute("""SELECT count(DISTINCT origin_job) FROM review_rules
                  WHERE state='active' AND due_at>?""",(end,)).fetchone()[0]
    trigger = conn.execute("""SELECT id AS report_id,json_extract(body,'$.headline') AS headline
            FROM analysis_reports WHERE kind='research_review' AND created_at BETWEEN ? AND ?
            ORDER BY created_at DESC LIMIT 1""",(start,end)).fetchone()
    imminent = next((i for i in items if i["tier"]==1),None)
    following = {row["ticker"] for row in universe.active_instruments(conn)
                 if row["ticker"] and row["resolution_status"] in ("resolved","identified_listing","issuer_matched")}
    relevant = next((item for item in items if following.intersection(item["affected"])),None)
    priority = imminent or (dict(trigger) if trigger else relevant or next(iter(items),None))
    planned = next((r for r in continuity.release_checks(conn,end) if r["status"]=="planned"),None)
    upcoming = {k:planned[k] for k in ("scheduled_at","name","calendar_at")} if planned else None
    urgent = sum(item["tier"]==1 for item in items)
    faults = []
    if "scheduler" in issues or "overdue" in issues:
        faults.append("采集检查中断或逾期")
    if "stalled" in issues:
        faults.append("后台采集、分流或推送循环未按时运行")
    if "connection" in issues:
        faults.append("本机与助手之间的连接待核实")
    if "main" in issues:
        faults.append("主聊天无订阅，近期也未拉取")
    elif "unfetched" in issues:
        faults.append("主聊天尚未取回部分报告")
    if "worker" in issues or "unclaimed" in issues:
        faults.append("后台研判未接通或有积压")
    if missed>reviewed:
        faults.append(f"{missed-reviewed} 个任务过期未补查")
    if failing:
        faults.append(f"{failing} 个来源未正常更新")
    if coverage["degraded"]:
        faults.append(f"{coverage['degraded']} 只标的的公司披露待恢复")
    if not active["total"]:
        faults.append("等待首次采集")
    if active["replaying"]:
        faults.append("正在补查断档")
    changed = sum(s["state"] in ("review","now") for s in watch.values())
    if urgent:
        state,title = "now",f"先核对 {urgent} 件紧急变化"
    elif faults:
        state,title = "incomplete",("主聊天提醒未接通" if "main" in issues else "监控有缺口，暂时不能判断平静")
    elif priority or changed or statement or outstanding:
        state,title = "review",f"{len(items)} 件变化，暂无紧急项" if items else "有新证据值得复查"
    elif recovered:
        state,title = "review","有历史补报可看"
    elif pending or studies:
        state,title = "wait","等待新证据，暂时无需处理"
    else:
        state,title = "quiet","已覆盖范围内暂无需处理的变化"
    if state=="now":
        action = "先查看紧急事件和原始依据。"
    elif state=="incomplete":
        action = ("先在这里查看事件，再核对主聊天连接。" if "main" in issues else "先核对运行状态和未覆盖范围。")
    elif outstanding:
        action = "先核实拆并股口径，暂缓采用相关涨跌幅。"
    elif changed:
        action = f"复查 {changed} 只标的的新增证据。"
    elif priority:
        action = ("对照复查结果和原定的判断条件。" if trigger else
                  "核对对自选标的的影响。" if relevant else
                  "暂未确认对自选标的的直接影响。")
    elif statement:
        action = "查看最新财报复核和下次要验证的条件。"
    elif recovered:
        action = "有历史补报，可在方便时核对。"
    else:
        action = "可等下一次有效变化。"
    target = {k:priority.get(k) for k in ("report_id","headline","impact","next_check","followup")} if priority else None
    return dict(as_of=end,state=state,title=title,action=action,top=target,issues=issues,blocking=bool(faults),
                limitations=faults+limits,late_reviewed_24h=reviewed,
                events_24h=len(items),recovered_24h=recovered,next_release=upcoming,
                urgent=urgent,pending=pending,expired_24h=missed,
                active_reviews=studies,sources=dict(active),following=len(watch),
                operating_questions=questions,latest_statement=dict(statement) if statement else None,
                issuer_coverage=coverage["issuer"]+coverage["issuer_only"],funds=coverage["fund"],
                fund_coverage=dict(fund_stats),split_checks=notices,
                unresolved=coverage["unresolved"]+coverage["identity_changed"],
                under_review=changed,accounts=dict(accounts),closing_prices=pricing)


def daily_brief(conn):
    return overview(conn)["brief"]


def watch_signals(conn):
    since = db.instant((datetime.fromisoformat(db.now()) - timedelta(days=7)).isoformat())
    latest, counts = {}, Counter()
    for row in conn.execute(_STORIES + "SELECT * FROM latest WHERE edition=1 AND recovery IS NULL ORDER BY stamp DESC,cursor DESC", {"since":since}):
        story = _summary(row)
        for symbol in set(story["affected"]):
            counts[symbol] += 1
            latest.setdefault(symbol, story)
    result = {}
    for symbol, count in counts.items():
        item = latest[symbol]
        fallback = item["direction"] if len(item["affected"]) == 1 else "unknown"
        result[symbol] = dict(count=count, latest=item, direction=item["symbol_directions"].get(symbol,fallback))
    return result


def story_check(conn,report):
    """Current follow-up options for a public story. Keep them out of the immutable delivery packet."""
    if report.get("kind")!="analysis" or not report.get("story_id"):
        return
    now = db.now()
    story = report["story_id"]
    rows = conn.execute("""SELECT id,created_at,tier,body FROM analysis_reports
        WHERE kind='analysis' AND json_extract(body,'$.story_id')=? AND created_at<=?
        ORDER BY id=? DESC,created_at DESC LIMIT 8""",(story,now,report["alert_id"])).fetchall()
    refs,history = [],[]
    for row in rows:
        data = json.loads(row["body"])
        if row["id"]!=report["alert_id"]:
            history.append(dict(id=row["id"],created_at=row["created_at"],tier=row["tier"],headline=data["headline"]))
        refs.extend(data.get("passage_ids",[]))
    refs = list(dict.fromkeys(refs))
    if not refs or len(refs)>31:
        return
    scoped = conn.execute("""SELECT 1 FROM passages p JOIN documents d ON d.id=p.document_id
        WHERE p.id IN (SELECT value FROM json_each(?)) AND
          (d.issuer_cik IS NOT NULL OR d.instrument_id IS NOT NULL OR d.received_at>?) LIMIT 1""",
        (json.dumps(refs),now)).fetchone()
    if scoped or not conn.execute("""SELECT 1 FROM event_versions e JOIN event_evidence x USING(event_id,version)
        WHERE e.kind IN ('news','regulation','macro') AND x.passage_id IN (SELECT value FROM json_each(?))""",
        (json.dumps(refs),)).fetchone():
        return
    # Limit manual supplements to archived, unscoped official items near the story.
    official = [dict(r) for r in conn.execute("""SELECT e.title,e.published_at,e.received_at,e.url,x.passage_id
        FROM event_versions e JOIN event_evidence x USING(event_id,version)
        JOIN passages p ON p.id=x.passage_id JOIN documents d ON d.id=p.document_id
        WHERE e.kind IN ('macro','regulation') AND e.published_at BETWEEN ? AND ?
          AND max(e.received_at,d.received_at,p.available_at)<=? AND d.issuer_cik IS NULL AND d.instrument_id IS NULL
          AND x.witness_source=e.source_id AND x.passage_id NOT IN (SELECT value FROM json_each(?))
          AND NOT EXISTS (SELECT 1 FROM event_versions n WHERE n.event_id=e.event_id AND n.version>e.version)
        ORDER BY e.published_at DESC LIMIT 12""",
        (agent_tasks.shift(report["created_at"],-36*3600),min(now,agent_tasks.shift(report["created_at"],7*86400)),
         now,json.dumps(refs)))]
    checked = [dict(r) for r in conn.execute("""SELECT j.id,j.state,j.cutoff,
            coalesce(json_extract(j.result,'$.hypothesis'),json_extract(j.result,'$.reason')) AS answer
        FROM research_jobs j JOIN agent_tasks t ON j.id=t.id AND t.scope='public'
        WHERE j.request_key GLOB ? AND EXISTS (SELECT 1 FROM job_passages p WHERE p.job_id=j.id AND p.assigned
                 AND p.passage_id IN (SELECT value FROM json_each(?)))
        ORDER BY j.created_at DESC LIMIT 3""",("ask:verify-"+story+"-*",json.dumps(refs)))]
    return dict(as_of=now,history=history,official=official,checks=checked,passage_ids=refs)


def _verification_key(story,report_id,refs):
    return "verify-"+story+"-"+agent_tasks.digest(agent_tasks.encoded([report_id,refs]))


def verify_story(conn,report_id,extra=None):
    """Recheck a prior claim at a new cutoff. A suggested source is not automatically corroboration."""
    from . import research
    with db.write(conn):
        report = routing.report(conn,report_id)
        info = story_check(conn,report)
        if not info or (extra and extra not in {r["passage_id"] for r in info["official"]}):
            raise ValueError("请选择当前报道可用的公开材料。")
        refs = sorted(set(info["passage_ids"]+([extra] if extra else [])))
        key = _verification_key(report["story_id"],report_id,refs)
        question = ("核实报道和后续变化 · "+report["headline"]+
            "。逐一核对指定原文是否有关联，列出其实际支持的事实和限定。区分发布、本机收到、实际生效和仍待确认的事项。"
            "比较后续报道与原结论，不推断送达、持仓或交易。")
        return research.ask(conn,question,claim_type="fact_check",passage_ids=refs,request_key=key, _assigned_only=True)


def timeline(conn, instrument_id="", q=""):
    return [dict(row) for row in conn.execute("""
        SELECT j.id,j.case_id,j.question,j.state,j.cutoff,coalesce(j.accepted_at,j.created_at) AS stamp,
               c.instrument_id,i.ticker,c.question AS topic,json_extract(j.result,'$.evidence_job') AS evidence_job,
               CASE WHEN j.state='accepted' THEN coalesce(json_extract(j.result,'$.conclusion_level'),'legacy_ungraded') END AS conclusion_level,
               CASE WHEN j.state='accepted' AND json_extract(j.result,'$.preflight.claim_type')='fact_check'
                    AND coalesce(json_array_length(j.result,'$.fact_checks'),0)=0 THEN '历史判断 · 未逐项核查 · '
                    ELSE '' END || coalesce(json_extract(j.result,'$.hypothesis'),json_extract(j.result,'$.reason')) AS conclusion
        FROM research_jobs j JOIN research_cases c ON c.id=j.case_id
        LEFT JOIN instruments i ON i.id=c.instrument_id
        WHERE (?='' OR c.instrument_id=?) AND
            (?='' OR instr(lower(c.question),lower(?)) OR instr(lower(j.question),lower(?)))
        ORDER BY stamp DESC,j.rowid DESC""", (instrument_id,instrument_id,q,q,q))]

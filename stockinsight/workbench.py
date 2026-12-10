"""Read models for the interactive workbench. Group editions before filtering or paging."""

from collections import Counter
from datetime import datetime, timedelta
import json

from . import db, monitor_feeds


# Reports are appended when analysis finishes. A late worker may analyze an
# older article after newer articles, so article row IDs cannot order reports.
# Negative cursors keep pre-Worker alerts page-able in their original order.
_STORIES = """
WITH entries AS (
    SELECT rowid AS cursor, json_extract(body,'$.story_id') AS story_id,
           tier,body AS report,created_at AS stamp,NULL AS event_id,NULL AS version,
           CASE WHEN json_extract(body,'$.category') IS NULL THEN
               (SELECT kind FROM event_versions WHERE alert_id=r.id) END AS kind
    FROM analysis_reports r WHERE kind='analysis' AND tier IN (1,2) AND created_at>=:since
    UNION ALL
    SELECT rowid-9223372036854775807,event_id,tier,report,received_at,event_id,version,kind
    FROM event_versions WHERE tier IN (1,2) AND report IS NOT NULL AND received_at>=:since
      AND json_extract(report,'$.story_id') IS NULL
), latest AS (
    SELECT *, row_number() OVER (PARTITION BY story_id ORDER BY cursor DESC) AS edition FROM entries
)
"""


def _summary(row):
    item = json.loads(row["report"])
    sources = item.get("sources") or []
    event_id, version = row["event_id"], row["version"]
    if sources:
        event_id, version = sources[0]["member"].rsplit(".",1)
    return dict(report_id=item["alert_id"], event_id=event_id, version=version,
                tier=row["tier"], headline=item["headline"],
                impact=item.get("transmission") or item.get("impact"), affected=item.get("affected", []),
                direction=item.get("direction", "unknown"), category=item.get("category") or row["kind"],
                symbol_directions=item.get("symbol_directions", {}),
                created_at=row["stamp"], source_count=len({s["source"] for s in sources}) or 1)


def feed(conn, kind, tier=None, before=None, symbol=""):
    if kind == "analysis":
        rows = conn.execute(_STORIES + """
            SELECT * FROM latest WHERE edition=1 AND (:before IS NULL OR cursor<:before) AND (:tier IS NULL OR tier=:tier)
            AND (:symbol='' OR EXISTS (SELECT 1 FROM json_each(report,'$.affected') WHERE upper(value)=upper(:symbol)))
            ORDER BY cursor DESC LIMIT 41""", dict(since="",before=before,tier=tier,symbol=symbol)).fetchall()
        items = [_summary(row) for row in rows[:40]]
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
    items = [_summary(row) for row in rows]
    return dict(as_of=end, start=start, total=len(items), urgent=sum(r["tier"]==1 for r in items),
                affected=len({s for r in items for s in r["affected"]}), recent=items[:12])


def watch_signals(conn):
    since = db.instant((datetime.fromisoformat(db.now()) - timedelta(days=7)).isoformat())
    latest, counts = {}, Counter()
    for row in conn.execute(_STORIES + "SELECT * FROM latest WHERE edition=1 ORDER BY stamp DESC,cursor DESC", {"since":since}):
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


def issuer_sources(member):
    cik = member.get("cik")
    ids = ["finnhub_company:" + member["ticker"]] if member.get("ticker") else []
    if cik:
        ids.append("sec:" + cik)
        ids.extend(s.id for s in monitor_feeds.SOURCES.values() if s.cik == cik)
    return ids


def timeline(conn, instrument_id="", q=""):
    return [dict(row) for row in conn.execute("""
        SELECT j.id,j.case_id,j.question,j.state,j.cutoff,coalesce(j.accepted_at,j.created_at) AS stamp,
               c.instrument_id,i.ticker,c.question AS topic,
               CASE WHEN j.state='accepted' THEN coalesce(json_extract(j.result,'$.conclusion_level'),'legacy_ungraded') END AS conclusion_level,
               coalesce(json_extract(j.result,'$.hypothesis'),json_extract(j.result,'$.reason')) AS conclusion
        FROM research_jobs j JOIN research_cases c ON c.id=j.case_id
        LEFT JOIN instruments i ON i.id=c.instrument_id
        WHERE (?='' OR c.instrument_id=?) AND
            (?='' OR instr(lower(c.question),lower(?)) OR instr(lower(j.question),lower(?)))
        ORDER BY stamp DESC,j.rowid DESC""", (instrument_id,instrument_id,q,q,q))]

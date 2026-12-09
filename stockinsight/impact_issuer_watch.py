"""Optional, zero-fee issuer disclosure checks for a selected impact research watch."""

import json
import re
from dataclasses import replace

from . import impact_research, impact_watch, monitor_feeds, providers
from .db import instant, now, write


LIMIT = 8
INTERVAL = 6 * 3600
_VERIFIED = {"Verified desk issuer binding", "SEC filing cover page", "SEC exchange listing directory"}
_PREFIX = "impact-issuer:"


def _eligible(report, watch_symbols):
    if watch_symbols is None:
        return []
    issuers = {}
    for row in report["candidates"]:
        cik = row.get("cik") or ""
        if (row.get("scope") != "outside_watchlist" or row["ticker"] in watch_symbols
                or row.get("identity_source") not in _VERIFIED
                or not re.fullmatch(r"[0-9]{10}", cik) or not int(cik)
                or not any(x.get("kind") in {"operating detail", "financial figure"}
                           and x.get("source_id") in row["source_ids"] for x in row.get("evidence_checks", []))):
            continue
        issuers.setdefault(cik, {k: row[k] for k in ("cik", "ticker", "name")})
    return list(issuers.values())[:LIMIT]


def status(db, edition, *, report=None):
    if report is None:
        report = impact_research.read(db, edition)
    topic = impact_watch._topic(db, report["event_id"])
    saved = db.execute("""SELECT s.value FROM question_settings s JOIN impact_watches w
        ON s.key=?||w.topic WHERE w.topic=? AND w.active=1""", (_PREFIX, topic)).fetchone()
    issuers = json.loads(saved[0])["issuers"] if saved else _eligible(report, impact_research.watch_symbols_at(db, report["cutoff"]))
    return dict(enabled=bool(saved), issuers=issuers,
                limit=LIMIT, sec_contact=bool(providers.sec_contact()))


def configure(db, edition, *, enabled, at=None):
    stamp = instant(at or now())
    with write(db):
        report = impact_research.read(db, edition)
        topic = impact_watch._topic(db, report["event_id"])
        if enabled:
            watch = db.execute("SELECT active FROM impact_watches WHERE topic=?", (topic,)).fetchone()
            if not watch or not watch["active"] or report["cutoff"] > stamp:
                raise ValueError("Enable local tracking for this available research edition first.")
            issuers = _eligible(report, impact_research.watch_symbols_at(db, report["cutoff"]))
            if not issuers:
                raise ValueError("No outside-watchlist issuer has both a verified SEC identity and issuer-specific evidence.")
            db.execute("INSERT OR IGNORE INTO question_settings VALUES(?,?)",
                       (_PREFIX + topic, json.dumps(dict(issuers=issuers, started_at=stamp))))
        else:
            db.execute("DELETE FROM question_settings WHERE key=?", (_PREFIX + topic,))
        return status(db, edition, report=report)


def active(db):
    """Freeze the issuer set at opt-in. Shared CIKs use one source and the oldest active enrollment."""
    rows = db.execute("""SELECT i.value AS issuer,json_extract(s.value,'$.started_at') started_at
        FROM impact_watches w JOIN question_settings s ON s.key=?||w.topic,
        json_each(s.value,'$.issuers') i WHERE w.active=1 ORDER BY started_at,w.topic""", (_PREFIX,))
    result = {}
    for row in rows:
        issuer = json.loads(row["issuer"])
        result.setdefault(issuer["cik"], dict(issuer, started_at=row["started_at"]))
    return result


def extra_sources(db, watched):
    """Use only fixed public endpoints, preserving manual disables and the normal watchlist settings."""
    ciks = active(db).keys() - watched.keys()
    if not ciks:
        return {}
    disabled = {(r["cik"], r["provider"]) for r in db.execute("""SELECT c.cik,s.provider FROM monitor_schedules s
        JOIN instruments i ON i.id=s.instrument_id JOIN companies c ON c.id=i.company_id
        WHERE s.superseded_at IS NULL AND s.enabled=0 AND NOT EXISTS
          (SELECT 1 FROM goal_auto_sources a WHERE a.schedule_id=s.id)""")}
    result = {}
    for cik in sorted(ciks):
        if providers.sec_contact() and (cik, "sec_index") not in disabled:
            source = monitor_feeds.source_for_issuer(cik, None)
            result[source.id] = replace(source, interval_seconds=INTERVAL)
        # NVIDIA Newsroom is the registered recurring investor press-release adapter.
        source = monitor_feeds.SOURCES["issuer_news"]
        if source.cik == cik and (cik, source.id) not in disabled:
            result[source.id] = replace(source, interval_seconds=INTERVAL)
    return result


def checkpoint(db, source, items, stamp, cutoff):
    """Select at most one newly published accession per check. Metadata alone cannot establish an impact."""
    if source.kind != "disclosure":
        return None
    issuer = active(db).get(source.cik)
    if not issuer:
        return None
    fresh = []
    for item in items:
        published = item.get("published_at")
        if not published:
            continue
        if len(published) == 10:
            lower, upper = max(issuer["started_at"], cutoff)[:10], stamp[:10]
        else:
            published = instant(published)
            lower, upper = max(issuer["started_at"], cutoff), stamp
        if not lower < published <= upper:
            continue
        fresh.append((published, item["external_id"]))
    for _, accession in sorted(fresh, reverse=True):
        if not db.execute("SELECT 1 FROM feed_observations WHERE source_id=? AND external_id=? LIMIT 1",
                          (source.id, accession)).fetchone():
            return accession, (f"{issuer['name']} ({issuer['ticker']}) filed a new SEC disclosure. "
                "Review the filing for the tracked research question. The filing index establishes submission only.")
    return None

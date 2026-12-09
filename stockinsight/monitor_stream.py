"""Versioned public monitoring observations and rules on the personal desk."""

import hashlib
import json
import logging
import os
import random
import re
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from urllib.parse import unquote_plus, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from . import delivery, market_statements, monitor_alerts, monitor_observations
from .db import connect, instant, is_fixture, now, uid, write


SCHEMA = """
CREATE TABLE feed_state(
    source_id TEXT PRIMARY KEY, next_due TEXT NOT NULL, last_attempt TEXT, last_success TEXT,
    last_change TEXT, coverage TEXT NOT NULL DEFAULT 'pending', detail TEXT, failures INTEGER NOT NULL DEFAULT 0,
    etag TEXT, last_modified TEXT, cursor TEXT, lease TEXT, lease_until TEXT, gap_at TEXT
);
CREATE TABLE feed_checks(
    id INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES feed_state, attempted_at TEXT NOT NULL,
    finished_at TEXT NOT NULL, result TEXT NOT NULL, item_count INTEGER, changed INTEGER, detail TEXT
);
CREATE INDEX feed_checks_source ON feed_checks(source_id,id);
CREATE TABLE feed_observations(
    id INTEGER PRIMARY KEY, source_id TEXT NOT NULL, external_id TEXT NOT NULL,
    event_id TEXT NOT NULL, received_at TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX feed_identity ON feed_observations(source_id,external_id,id);
CREATE INDEX feed_event ON feed_observations(event_id,id);
CREATE INDEX feed_halts ON feed_observations(json_extract(payload,'$.symbol'),json_extract(payload,'$.halt_at'),id)
    WHERE source_id='nasdaq_halts';
CREATE TABLE feed_editions(
    event_id TEXT NOT NULL, version INTEGER NOT NULL, observation_id INTEGER NOT NULL REFERENCES feed_observations,
    attention TEXT NOT NULL, reason TEXT NOT NULL, reminder_at TEXT, reminded INTEGER NOT NULL DEFAULT 0,
    notice_id TEXT REFERENCES delivery_notices, reminder_notice TEXT REFERENCES delivery_notices,
    PRIMARY KEY(event_id,version)
);
CREATE INDEX feed_reminders ON feed_editions(reminder_at) WHERE reminded=0;
"""

# A 304 can omit the TTL from the original body. Keep it across restarts and
# failed requests, which replace next_due with their own backoff deadline.
TIMING = """
ALTER TABLE feed_state ADD COLUMN cache_seconds INTEGER NOT NULL DEFAULT 0;
ALTER TABLE feed_editions ADD COLUMN created_at TEXT;
"""

EASTERN = ZoneInfo("America/New_York")
_POLL_METADATA = {"received_at", "indexed_at", "rank", "score", "updated_at", "sequence", "response_hashes"}


def _shift(stamp, seconds):
    return instant((datetime.fromisoformat(stamp) + timedelta(seconds=seconds)).isoformat())


def _hash(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def _article_key(url):
    parts = urlsplit(url)
    # Preserve the ordering, encoding and duplicate values of application parameters.
    keep = [p for p in parts.query.split("&") if not unquote_plus(p.partition("=")[0]).lower().startswith("utm_")]
    return urlunsplit(parts._replace(query="&".join(keep)))


def _url(value):
    """Keep query parameters intact. Only clickable public web references are retained."""
    if not isinstance(value, str) or len(value) > 4096:
        return None
    try:
        split = urlsplit(value)
        if split.scheme not in ("https", "http") or not split.hostname or split.username or split.password:
            return None
        return urlunsplit((split.scheme, split.netloc.lower(), split.path, split.query, ""))
    except ValueError:
        return None


def _when(value):
    if not value or len(value) == 10:
        return value
    return datetime.fromisoformat(value).astimezone(EASTERN).strftime("%Y-%m-%d %H:%M %Z")


def _reminder(item):
    start = item.get("event_at")
    if item["kind"] != "calendar" or not start or item.get("status") == "cancelled":
        return None
    if len(start) == 10:
        # The start of the publisher's local day is an internal reminder boundary.
        start = datetime.fromisoformat(start).replace(tzinfo=ZoneInfo(item.get("timezone") or EASTERN.key)).isoformat()
    return _shift(instant(start), -24 * 3600)


def _notice(db, event_id, version, item, reason, stamp, *, reminder=False):
    title = ("Upcoming · " if reminder else "") + item["title"]
    facts = item.get("summary") or "The source supplied a headline only."
    schedule = f" · {_when(item['event_at'])}" if item.get("event_at") else ""
    return delivery.enqueue_monitor(db, event_id=event_id + ("-reminder" if reminder else ""),
        version=version, title=title[:200], message=(reason + schedule + " · " + facts)[:2000],
        report_path=f"/monitor/events/{event_id}/{version}", at=stamp)


def record(db, source_id, item, *, received_at, reason, baseline=False, attention="alert", event_key=None, created_at=None,
           qualification=None):
    """Commit the source evidence, event transition and notice in the caller's transaction."""
    if not db.in_transaction:
        raise ValueError("A monitoring observation needs an enclosing transaction.")
    if attention not in ("alert", "candidate", "silent") or not item.get("title") or not item.get("external_id"):
        raise ValueError("Incomplete monitoring observation.")
    received_at = instant(received_at)
    item = dict(item, url=_url(item.get("url")))
    external = str(item["external_id"])
    payload = json.dumps(item, sort_keys=True, ensure_ascii=False, allow_nan=False)
    # Transport time, feed rank and a new poll do not change a publisher's facts.
    facts = {k: v for k, v in item.items() if k not in _POLL_METADATA}
    digest = _hash(json.dumps(facts, sort_keys=True, ensure_ascii=False))
    prior = db.execute("""SELECT * FROM feed_observations WHERE source_id=? AND external_id=?
                          ORDER BY id DESC LIMIT 1""", (source_id, external)).fetchone()
    same_facts = prior is not None and prior["digest"] == digest
    historical_enrichment = False
    if prior:
        prior_item = json.loads(prior["payload"])
        # An accession identifies an immutable filed document. Enrichment by a
        # newer adapter must not replay an already observed filing after upgrade.
        if source_id.startswith("sec:") and prior_item.get("url") == item.get("url"):
            if prior_item.get("filing_passages") and not item.get("filing_passages"):
                return False
            if item.get("filing_passages") and not prior_item.get("filing_passages"):
                earlier = db.execute("""SELECT 1 FROM documents d JOIN evidence_passages p ON p.document_id=d.id
                    WHERE d.origin='monitor_public' AND d.source_url=? AND p.text LIKE 'SEC Item 8.01:%'
                    AND instr(p.text,?)>0 LIMIT 1""",(item["url"],item.get("summary","")[:180])).fetchone()
                already_handled = db.execute("""SELECT 1 FROM qualified_alerts WHERE event_id=?
                    UNION ALL SELECT 1 FROM feed_editions WHERE event_id=? AND is_baseline=1 LIMIT 1""",
                    (prior["event_id"], prior["event_id"])).fetchone()
                historical_enrichment = bool(earlier or already_handled)
        if not same_facts and item.get("cik") and item["kind"] in ("issuer", "calendar", "disclosure"):
            # Early captures stored ticker alone on issuer feeds and a selected
            # share class on SEC filings. Filling these local identifiers is not
            # a publisher revision. Preserve the original frozen edition.
            comparable = dict(prior_item)
            if not comparable.get("cik"):
                comparable["cik"] = item["cik"]
            if item["kind"] == "disclosure" and source_id == "sec:" + item["cik"] and item.get("symbol") is None:
                comparable["symbol"] = None
            same_facts = {k: v for k, v in comparable.items() if k not in _POLL_METADATA} == facts
        sequence, old_sequence = item.get("sequence"), prior_item.get("sequence")
        if sequence is not None and old_sequence is not None and sequence < old_sequence:
            return False
        if item.get("updated_at") and prior_item.get("updated_at") and item["updated_at"] < prior_item["updated_at"]:
            return False
        if (same_facts and sequence == old_sequence
                and item.get("updated_at") == prior_item.get("updated_at")):
            return False
        event_id = prior["event_id"]
    else:
        # A publisher's article permalink can join syndicated witnesses, unlike a
        # shared calendar/feed URL. Stable publisher IDs survive headline changes.
        key = event_key or (("article:" + _article_key(item["url"])) if item["kind"] in ("news", "technology", "issuer")
                            and item["url"] and item.get("article_permalink", True) else json.dumps([source_id, external]))
        event_id = _hash(key)[:32]
    current = db.execute("""SELECT e.*,o.source_id,o.external_id FROM feed_editions e
                            JOIN feed_observations o ON o.id=e.observation_id WHERE e.event_id=?
                            ORDER BY e.version DESC LIMIT 1""", (event_id,)).fetchone()
    observation = db.execute("""INSERT INTO feed_observations(source_id,external_id,event_id,received_at,digest,payload)
                                VALUES(?,?,?,?,?,?)""", (source_id, external, event_id, received_at, digest, payload)).lastrowid
    if historical_enrichment:
        return True
    if current:
        # A second outlet linking the same article adds provenance. Let the original
        # witness publish corrections; syndication titles alone do not revise it.
        other_witness = (current["source_id"], current["external_id"]) != (source_id, external)
        confirmation = item["kind"] == "issuer" and current["attention"] != "alert" and attention == "alert"
        if qualification and other_witness:
            old = db.execute("""SELECT json_extract(report,'$.evidence_status') FROM qualified_alerts
                WHERE event_id=? ORDER BY version DESC LIMIT 1""",(event_id,)).fetchone()
            confirmation = confirmation or not old or (old[0]=="publisher_report" and qualification[2]=="primary")
        if (other_witness and not confirmation) or same_facts:
            return True
    version = current["version"] + 1 if current else 1
    reminder_at = _reminder(item) if attention != "silent" else None
    if current:
        # A revised calendar must never deliver an obsolete pending reminder.
        db.execute("""UPDATE delivery_notices SET state='expired' WHERE id IN (?,?)
                      AND state IN ('pending','failed','uncertain')""", (current["notice_id"], current["reminder_notice"]))
    notice = None
    created_at = instant(created_at or received_at)
    if attention == "alert" and not baseline:
        notice = _notice(db, event_id, version, item, reason, created_at)
    elif current and not baseline and db.execute(
        "SELECT 1 FROM question_settings WHERE key=?", ("monitor-follow:" + event_id,)
    ).fetchone():
        published = item.get("published_at")
        if not published or instant(published if len(published) != 10 else published + "T00:00:00Z") <= received_at:
            notice = _notice(db, event_id, version, item, "The publisher revised an event you follow.", created_at)
    # A change notice inside the reminder window already carries the scheduled time.
    reminded = bool(notice and reminder_at and reminder_at <= created_at)
    db.execute("""INSERT INTO feed_editions(event_id,version,observation_id,attention,reason,reminder_at,notice_id,created_at,reminded,is_baseline)
                  VALUES(?,?,?,?,?,?,?,?,?,?)""", (event_id, version, observation,
                      "silent" if baseline else attention, reason, reminder_at, notice, created_at, int(reminded), int(baseline)))
    if not baseline and qualification:
        monitor_alerts.queue(db,source_id,event_id,version,item,created_at,qualification)
    return True


def _health(db, source, status, stamp, message):
    record(db, source.id, {"external_id": "__connection__", "kind": "source_health", "status": status,
        "title": source.id + " · " + status, "summary": message, "url": source.url},
        reason="Monitoring coverage changed.", received_at=stamp)


def _sources(db, scope):
    from collections import defaultdict
    from . import impact_issuer_watch, monitor_feeds
    issuers = defaultdict(set)
    for listing in scope:
        if (listing.get("cik") and listing.get("symbol") and not listing.get("identity_conflict")
                and listing.get("resolution_status") != "issuer_unverified"):
            issuers[listing["cik"]].add(listing.get("id"))
    sources = {s.id: s for s in monitor_feeds.SOURCES.values() if not s.cik or s.cik in issuers}
    for cik in sorted(issuers):
        # An accession belongs to the issuer. Changing the list of monitored
        # share classes must not create revisions of the issuer's old filings.
        source = monitor_feeds.source_for_issuer(cik, None)
        sources[source.id] = source
    manual = db.execute("""SELECT c.cik,s.instrument_id,s.provider,s.enabled,s.interval_minutes FROM monitor_schedules s
        JOIN instruments i ON i.id=s.instrument_id JOIN companies c ON c.id=i.company_id
        WHERE s.superseded_at IS NULL AND NOT EXISTS(SELECT 1 FROM goal_auto_sources a WHERE a.schedule_id=s.id)""")
    preferences = defaultdict(dict)
    for override in manual:
        key = "sec:" + override["cik"] if override["provider"] == "sec_index" and override["cik"] else override["provider"]
        if key in sources and sources[key].cik == override["cik"] and override["instrument_id"] in issuers[override["cik"]]:
            preferences[key][override["instrument_id"]] = override["interval_minutes"] * 60 if override["enabled"] else None
    for key, overrides in preferences.items():
        source = sources[key]
        # Share one issuer request at the fastest enabled cadence. A class
        # without a manual setting retains its default monitoring.
        intervals = [overrides.get(ident, source.interval_seconds) for ident in issuers[source.cik]]
        enabled = [interval for interval in intervals if interval is not None]
        if enabled:
            sources[key] = replace(source, interval_seconds=min(enabled))
        else:
            del sources[key]
    sources.update(impact_issuer_watch.extra_sources(db, issuers))
    disabled = {k.strip() for k in os.getenv("STOCKINSIGHT_MONITOR_DISABLED_SOURCES", "").split(",")}
    sources = {key: source for key, source in sources.items() if key not in disabled}
    return sources


def _listing_relation(item, scope):
    """Return personal relevance backed by issuer identity or a unique listed symbol."""
    cik, symbol = item.get("cik"), item.get("symbol")
    if cik:
        matches = [r for r in scope if r.get("cik") == cik]
    else:
        matches = [r for r in scope if symbol and r.get("symbol") == symbol]
        if len(matches) != 1 or not matches[0].get("verified_listing"):
            return ""
    labels = []
    for row in matches:
        if not row.get("symbol") or row.get("identity_conflict") or row.get("resolution_status") == "issuer_unverified":
            continue
        roles = [role for role in row["roles"] if role != "holding" or row.get("verified_listing")]
        if roles:
            identity = " ".join(row[k] for k in ("symbol", "listing_exchange", "security_type", "currency") if row.get(k))
            labels.append(f"{identity} ({', '.join(sorted(roles))})")
    return " · ".join(sorted(set(labels)))


def _rule(item, scope, stamp, *, previous=False):
    kind = item["kind"]
    published = item.get("published_at")
    cutoff = _shift(stamp, -48 * 3600)
    current = stamp
    if published and len(published) == 10:
        # A filing date without acceptance time has day precision in Eastern time.
        zone = EASTERN if kind == "disclosure" else ZoneInfo(item.get("timezone") or "UTC")
        current = datetime.fromisoformat(stamp).astimezone(zone).date().isoformat()
        cutoff = datetime.fromisoformat(cutoff).astimezone(zone).date().isoformat()
    elif published:
        published = instant(published)
    if published and published > current:
        return "silent", "Publisher time is ahead of receipt; verify source clock."
    if kind == "calendar":
        relation = _listing_relation(item, scope)
        if (item.get("symbol") or item.get("cik")) and not relation:
            return "silent", "Outside monitored listings."
        if item.get("event_at") and item["event_at"][:10] < stamp[:10] and not previous:
            return "silent", "Historical schedule."
        reason = "Publisher updated the scheduled event. Actual release and consensus remain unknown."
        return "alert", f"{relation}. {reason}" if relation else reason
    # Preserve late evidence without interrupting for an old first-seen headline.
    if not previous and published and published < cutoff:
        return "silent", "Late discovery; original publication time retained."
    if kind in ("halt", "disclosure", "issuer", monitor_observations.PRICE):
        relation = _listing_relation(item, scope)
        return ("alert", relation + ".") if relation else ("silent", "Outside monitored listings.")
    if kind in ("macro", monitor_observations.EMPLOYMENT):
        return "alert", "Official macroeconomic release affecting the market context. Consensus unavailable."
    text = item["title"] + " " + (item.get("summary") or "")
    for listing in scope:
        if listing.get("identity_conflict") or ("holding" in listing["roles"] and not listing.get("verified_listing")):
            continue
        ticker = listing.get("symbol")
        # Single-letter and short words need a cashtag to avoid ordinary prose.
        if ticker and re.search((r"(?<![\w.])\$" if len(ticker) <= 2 else r"(?<![\w.])\$?")
                                 + re.escape(ticker) + r"(?![\w.])", text):
            return "alert", f"The publisher names {ticker} in your {', '.join(listing['roles'])}."
        company = re.sub(r"(?:[, ]+(?:incorporated|corporation|corp|inc|plc|ltd|llc)\.?)+$",
                         "", listing.get("company_name") or "", flags=re.I).strip()
        if len(company) >= 4 and re.search(r"(?<!\w)" + re.escape(company) + r"(?!\w)", text, re.I):
            return "alert", f"The publisher names {company}, associated with {ticker} in your {', '.join(listing['roles'])}."
        if listing.get("resolution_status") == "resolved":
            for alias in market_statements.ISSUER_ALIASES.get(listing.get("cik"), ()):
                if re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", text, re.I):
                    return "alert", f"The publisher names {alias}, associated with {ticker} in your {', '.join(listing['roles'])}."
    return "candidate", "Discovery lead. Original facts and portfolio relevance await verification."


def _claim(db, sources, stamp):
    if not sources:
        return None
    known = {r["source_id"]: r for r in db.execute("SELECT * FROM feed_state")}
    due = [key for key in sources if key not in known or
           (known[key]["next_due"] <= stamp and (not known[key]["lease_until"] or known[key]["lease_until"] <= stamp))]
    if not due:
        return None
    key = min(due, key=lambda k: (known[k]["next_due"] if k in known else "", k))
    with write(db):
        db.execute("INSERT OR IGNORE INTO feed_state(source_id,next_due) VALUES(?,?)", (key, stamp))
        state = dict(db.execute("SELECT * FROM feed_state WHERE source_id=?", (key,)).fetchone())
        token = uid("poll")
        claimed = db.execute("""UPDATE feed_state SET lease=?,lease_until=?,last_attempt=? WHERE source_id=?
                         AND next_due<=? AND (lease_until IS NULL OR lease_until<=?)""",
                         (token, _shift(stamp, 240), stamp, key, stamp, stamp)).rowcount
        if claimed:
            return sources[key], state, token


def _relationships(db, scope, stamp):
    """Only documented, dated edges with one endpoint in the personal scope."""
    watched = {r["company_id"] for r in scope if r.get("company_id")}
    if not watched:
        return []
    rows = db.execute("""SELECT x.*,a.name AS origin,b.name AS counterpart FROM exposures x
                         JOIN companies a ON a.id=x.from_company_id JOIN companies b ON b.id=x.to_company_id
                         JOIN commits c ON c.seq=x.commit_seq WHERE x.status='supported' AND x.valid_from<=?
                         AND (x.valid_until IS NULL OR x.valid_until>?) AND c.committed_at<=?""", (stamp, stamp, stamp))
    result = []
    for row in rows:
        if (row["from_company_id"] in watched) == (row["to_company_id"] in watched):
            continue
        name = row["counterpart"] if row["from_company_id"] in watched else row["origin"]
        detail = f"Saved relationship: {row['origin']} → {row['counterpart']} ({row['relation']})."
        result.append((name, row["valid_from"], detail, json.loads(row["evidence_refs"])))
    return result


def _newest_source_time(items, stamp):
    times = (item.get("indexed_at") or item.get("published_at") for item in items)
    return max((time for time in times if time and time <= stamp), default=None)


def _finish(db, source, state, token, stamp, scope, result=None, error=None, *, clock=None):
    from . import disclosures, impact_issuer_watch
    with write(db):
        owned = db.execute("SELECT last_attempt FROM feed_state WHERE source_id=? AND lease=?", (source.id, token)).fetchone()
        if not owned:
            return
        attempted = owned[0]
        if error is not None:
            failures = state["failures"] + 1
            delay = min(6 * 3600, max(60, min(source.interval_seconds, 600)) * 2 ** min(failures-1, 9))
            due = _shift(stamp, delay + random.uniform(0, delay / 5))
            retry = getattr(error, "retry_at", None)
            if retry:
                due = max(due, instant(retry))
            status = getattr(error, "status", "parse_error")
            detail = str(error)[:350]
            if not state["failures"]:
                _health(db, source, "degraded", stamp, detail)
            db.execute("""UPDATE feed_state SET failures=?,coverage=?,detail=?,next_due=?,lease=NULL,lease_until=NULL
                          WHERE source_id=?""", (failures, status, detail, due, source.id))
            db.execute("""INSERT INTO feed_checks(source_id,attempted_at,finished_at,result,detail) VALUES(?,?,?,?,?)""",
                       (source.id, attempted, stamp, status, detail))
            return

        status = result["status"]
        if status not in (200, 304) or (status == 304 and not state["last_success"]):
            raise ValueError("Invalid first or subsequent feed response.")
        baseline = not state["last_success"]
        changed = 0
        items = result["items"]
        newest = result.get("newest_source_at") or _newest_source_time(items, stamp)
        if source.id == "gdelt":
            items = monitor_alerts.local_news(items, scope) if not result.get("locally_filtered") else items
        checkpoint = None if baseline else impact_issuer_watch.checkpoint(db, source, items, stamp, _shift(stamp, -48 * 3600))
        themes = [r[0] for r in db.execute("SELECT name FROM themes WHERE length(name)>=3")]
        relationships = _relationships(db, scope, stamp) if source.kind in ("news", "technology") else []
        candidates = db.execute("""SELECT count(*) FROM feed_editions e JOIN feed_observations o ON o.id=e.observation_id
                                   WHERE e.attention='candidate' AND o.received_at>=?""", (stamp[:10],)).fetchone()[0]
        for item in items:
            if source.cik:
                if item.get("cik") and item["cik"] != source.cik:
                    raise ValueError("Observation issuer differs from its configured source.")
                item = dict(item, cik=source.cik)
            prior = db.execute("SELECT 1 FROM feed_observations WHERE source_id=? AND external_id=? LIMIT 1",
                               (source.id, str(item["external_id"]))).fetchone()
            attention, reason = _rule(item, scope, stamp, previous=bool(prior))
            source_time = item.get("updated_at") or item.get("published_at") or item.get("indexed_at")
            fresh = not source_time or _shift(stamp,-48 * 3600)[:len(source_time)] <= source_time <= stamp
            decision = monitor_alerts.assess(source.id,item,scope) if fresh else None
            if not decision and prior and fresh and monitor_alerts.REVISION.search(item["title"]):
                old = db.execute("""SELECT a.report FROM feed_observations o JOIN alert_witnesses w USING(event_id)
                       JOIN qualified_alerts a ON a.alert_id=w.alert_id
                       WHERE o.source_id=? AND o.external_id=? ORDER BY a.version DESC LIMIT 1""",
                       (source.id,item["external_id"])).fetchone()
                if old:
                    report = json.loads(old[0])
                    decision = ("The original publisher revised or withdrew a previously qualified report.",
                                report["named_watchlist"],report["evidence_status"])
            if decision:
                attention, reason = "alert", decision[0]
            if checkpoint and item["external_id"] == checkpoint[0] and attention == "silent":
                attention, reason = "alert", checkpoint[1]
            if attention == "candidate":
                theme = next((name for name in themes if name.casefold() in item["title"].casefold()), None)
                if theme:
                    reason = f"Matches your theme “{theme}”. Original facts await verification."
                for name, valid_from, detail, refs in relationships:
                    if (item.get("published_at") or stamp) >= valid_from and re.search(
                            r"(?<!\w)" + re.escape(name) + r"(?!\w)", item["title"], re.I):
                        reason = f"{detail} Evidence {', '.join(refs[:2])}. The effect of this report remains unknown."
                        break
                if candidates >= 24:
                    attention, reason = "silent", "Recorded beyond today's discovery queue of 24."
            fresh_first_poll = monitor_observations.fresh_first_poll(item, stamp) or (
                baseline and source.kind == "disclosure" and item.get("form") in disclosures.LATE_FORMS
                and not prior and attention == "alert" and bool(item.get("published_at"))
            )
            if decision and source_time and len(source_time)>10 and _shift(stamp,-3600) <= source_time <= stamp:
                fresh_first_poll = True
            saved = record(db, source.id, item, received_at=result.get("received_at") or stamp,
                           baseline=baseline and not fresh_first_poll,
                           created_at=clock() if clock else stamp, attention=attention, reason=reason, qualification=decision)
            changed += saved
            if saved and attention == "candidate" and not baseline:
                candidates += 1
        cache_seconds = int(result.get("ttl_seconds") or 0)
        if status == 304:
            cache_seconds = max(cache_seconds, state["cache_seconds"])
        interval = max(source.interval_seconds, cache_seconds)
        # Retain the gap even after recovery: a finite feed cannot attest to the missing interval.
        gap = state["gap_at"]
        if state["last_success"] and attempted > _shift(state["next_due"], max(300, interval * 2)):
            gap = stamp
        if state["failures"] and state["last_success"] and state["last_success"] < _shift(stamp, -max(300, interval * 2)):
            gap = stamp
        gap_note = f"Coverage gap since {state['last_success']}. The publisher window may be incomplete."
        if gap == stamp:
            db.execute("INSERT OR IGNORE INTO feed_coverage_gaps VALUES(?,?,?,?)",
                       (source.id,state["last_success"],stamp,gap_note))
        if newest:
            db.execute("UPDATE feed_state SET newest_source_at=? WHERE source_id=?", (newest,source.id))
        if state["failures"]:
            _health(db, source, "recovered", stamp, gap_note if gap == stamp else "Successful request after a failed check.")
        elif gap == stamp:
            _health(db, source, "coverage_gap", stamp, gap_note)
        if status == 304:
            previous = db.execute("""SELECT item_count FROM feed_checks WHERE source_id=? AND result='200'
                                     ORDER BY id DESC LIMIT 1""", (source.id,)).fetchone()
            empty = previous is not None and previous[0] == 0
        else:
            empty = not result.get("scanned_count",len(items)) and source.id != "hacker_news"
        coverage = "empty" if empty else "ok"
        def validator(name):
            return (result.get(name) or state[name]) if status == 304 else result.get(name)
        finished = clock() if clock else stamp
        next_poll = (monitor_observations.next_check(source.id, finished, interval)
                     if source.id in ("bls_employment", "nasdaq_nvda_chart") else _shift(finished, interval))
        db.execute("""UPDATE feed_state SET last_success=?,last_change=?,coverage=?,detail=NULL,failures=0,
                      next_due=?,etag=?,last_modified=?,cursor=?,lease=NULL,lease_until=NULL,gap_at=?,
                      cache_seconds=? WHERE source_id=?""",
                   (finished, finished if changed else state["last_change"], coverage, next_poll,
                    validator("etag"), validator("last_modified"), validator("cursor"), gap, cache_seconds, source.id))
        db.execute("""INSERT INTO feed_checks(source_id,attempted_at,finished_at,result,item_count,changed,detail)
                      VALUES(?,?,?,?,?,?,?)""", (source.id, attempted, finished, str(status), result.get("scanned_count",len(items)), changed,
                        "Baseline saved" if baseline else (gap_note if gap == stamp else None)))


def tick(db, *, at=None, sources=None, fetch=None, scope=None):
    from . import backup, monitor_feeds, monitor_market, providers
    if backup.inspecting(db) or (is_fixture(db) and fetch is None):
        return None
    clock = lambda: instant(at or now())
    current_scope = monitor_market.scope(db) if scope is None else scope
    selected = _sources(db, current_scope) if sources is None else sources
    if fetch is None and providers.sec_contact():
        # A missing local setting never reached EDGAR. Actual remote failures retain their backoff.
        waiting_for_contact = "source_id GLOB 'sec:*' AND coverage='unavailable' AND detail=? AND next_due>?"
        stamp = clock()
        if db.execute(f"SELECT 1 FROM feed_state WHERE {waiting_for_contact} LIMIT 1",
                      (monitor_feeds.SEC_CONTACT_REQUIRED, stamp)).fetchone():
            with write(db):
                db.execute(f"UPDATE feed_state SET next_due=? WHERE {waiting_for_contact}",
                           (stamp, monitor_feeds.SEC_CONTACT_REQUIRED, stamp))
    claim = _claim(db, selected, clock())
    if not claim:
        return None
    source, state, token = claim
    try:
        result = (fetch or monitor_feeds.fetch)(source, state, received_at=instant(at) if at else None)
        if fetch is None and result["items"]:
            result["scanned_count"] = len(result["items"])
            result["newest_source_at"] = _newest_source_time(result["items"], result["received_at"])
            result["items"] = monitor_alerts.verified_items(db,source,result["items"],current_scope,clock())
            result["locally_filtered"] = source.id == "gdelt"
        # Membership can change while the GET is in flight.
        current_scope = monitor_market.scope(db) if scope is None else scope
        _finish(db, source, state, token, clock(), current_scope, result=result, clock=clock)
    except (ValueError, KeyError, TypeError, OSError) as error:
        _finish(db, source, state, token, clock(), current_scope, error=error)
    return source.id


def reminders(db, *, at=None):
    stamp = instant(at or now())
    query = """SELECT e.*,o.payload,o.source_id FROM feed_editions e JOIN feed_observations o ON o.id=e.observation_id
               WHERE e.reminder_at BETWEEN ? AND ? AND e.reminded=0 AND NOT EXISTS
               (SELECT 1 FROM feed_editions n WHERE n.event_id=e.event_id AND n.version>e.version)
               ORDER BY e.reminder_at"""
    bounds = (_shift(stamp, -24 * 3600), stamp)
    if not db.execute(query, bounds).fetchone():
        return None
    with write(db):
        from . import monitor_feeds, monitor_market
        scope = monitor_market.scope(db)
        sent = 0
        for row in db.execute(query, bounds).fetchall():
            item = json.loads(row["payload"])
            source = monitor_feeds.SOURCES.get(row["source_id"])
            if source and source.cik and not item.get("cik"):
                item["cik"] = source.cik
            reason = row["reason"]
            if item.get("symbol") or item.get("cik"):
                attention, reason = _rule(item, scope, stamp, previous=True)
                if attention != "alert":
                    continue
            notice = _notice(db, row["event_id"], row["version"], item, reason, stamp, reminder=True)
            db.execute("UPDATE feed_editions SET reminded=1,reminder_notice=? WHERE event_id=? AND version=?",
                       (notice, row["event_id"], row["version"]))
            sent += 1
            if sent >= 25:
                break
    return True


def halted(db, symbol, *, at):
    """Latest known halt for this listing, using exchange times visible by the cutoff."""
    stamp = instant(at)
    row = db.execute("""SELECT payload FROM feed_observations WHERE source_id='nasdaq_halts'
                        AND json_extract(payload,'$.symbol')=? AND json_extract(payload,'$.halt_at')<=?
                        AND received_at<=? ORDER BY json_extract(payload,'$.halt_at') DESC,id DESC LIMIT 1""",
                        (symbol, stamp, stamp)).fetchone()
    if not row:
        return False
    trade = json.loads(row[0]).get("trade_at")
    return not trade or trade > stamp


def run_foreground(path, stop, lane):
    from . import assistant, backup, gdelt_recovery, monitor_market
    actions = (tick, gdelt_recovery.tick) if lane == "feeds" else (monitor_alerts.tick, delivery.tick, reminders, monitor_market.tick)
    with closing(connect(path)) as db:
        if is_fixture(db):
            return
        while not stop.is_set():
            busy = False
            try:
                if not backup.inspecting(db) and not assistant.profile(db)["replay_clock"]:
                    for action in actions:
                        busy = bool(action(db)) or busy
            except (sqlite3.Error, OSError, ValueError):
                logging.getLogger(__name__).exception("Monitoring %s check failed", lane)
            stop.wait(1 if busy else 5)


_EDITIONS = """SELECT e.*,o.source_id,o.external_id,o.received_at,o.payload,n.state AS delivery_state,
               n.accepted_at FROM feed_editions e JOIN feed_observations o ON o.id=e.observation_id
               LEFT JOIN delivery_notices n ON n.id=e.notice_id"""


def _view(row):
    item = json.loads(row["payload"])
    return {**dict(row), "item": item, "received": _when(row["received_at"]),
            "published": _when(item.get("published_at")), "when": _when(item.get("event_at"))}


def edition(db, event_id, version):
    row = db.execute(_EDITIONS + " WHERE e.event_id=? AND e.version=?", (event_id, version)).fetchone()
    if not row:
        raise ValueError("Unknown monitoring event version.")
    view = _view(row)
    # Later receipts never become supporting evidence for an earlier edition.
    view["witnesses"] = [{"source": w["source_id"], "received": _when(w["received_at"]), "item": json.loads(w["payload"])}
                         for w in db.execute("""SELECT * FROM feed_observations WHERE event_id=? AND id<=?
                                               ORDER BY id DESC LIMIT 25""", (event_id, row["observation_id"]))]
    view["latest"] = db.execute("SELECT max(version) FROM feed_editions WHERE event_id=?", (event_id,)).fetchone()[0]
    check = db.execute("SELECT next_due FROM feed_state WHERE source_id=?", (row["source_id"],)).fetchone()
    view["next_check"] = _when(check[0]) if check else None
    return view


def history(db, cutoff, *, limit=100):
    """Latest edition of each event whose supporting observation had arrived by the cutoff."""
    cutoff = instant(cutoff)
    rows = db.execute("""SELECT e.event_id,e.version,e.attention,e.reason,e.created_at,o.payload,o.source_id,o.received_at
                    FROM feed_editions e JOIN feed_observations o ON o.id=e.observation_id
                    WHERE o.received_at<=? AND coalesce(e.created_at,o.received_at)<=? AND NOT EXISTS(SELECT 1 FROM feed_editions n
                      JOIN feed_observations newer ON newer.id=n.observation_id WHERE n.event_id=e.event_id
                      AND n.version>e.version AND newer.received_at<=? AND coalesce(n.created_at,newer.received_at)<=?)
                    ORDER BY o.received_at DESC,e.observation_id DESC LIMIT ?""", (cutoff, cutoff, cutoff, cutoff, limit))
    return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]


def dashboard(db, *, at=None):
    from . import monitor_market
    stamp = instant(at or now())
    scope = monitor_market.scope(db)
    sources = _sources(db, scope)
    states = {r["source_id"]: dict(r) for r in db.execute("SELECT * FROM feed_state")}
    last_gaps = {r["source_id"]: dict(r) for r in db.execute("""SELECT g.*,r.cursor,r.files,r.missing,r.last_error
        FROM feed_coverage_gaps g LEFT JOIN gdelt_archive_runs r
        ON g.source_id='gdelt' AND r.start=g.from_at AND r.finish=g.to_at
        WHERE g.to_at=(SELECT max(other.to_at) FROM feed_coverage_gaps other WHERE other.source_id=g.source_id)""")}
    for gap in last_gaps.values():
        if gap["missing"]:
            gap["missing_minutes"] = [_when(row[0]) for row in db.execute("""SELECT minute FROM gdelt_archive_missing
                WHERE start=? AND finish=? ORDER BY minute DESC LIMIT 8""", (gap["from_at"], gap["to_at"]))]
        gap["from_local"], gap["to_local"] = _when(gap["from_at"]), _when(gap["to_at"])
    health = []
    for key, source in sources.items():
        state = states.get(key, {})
        status = state.get("coverage", "pending")
        if status in ("ok", "empty") and stamp > _shift(state["next_due"], max(300, source.interval_seconds * 2)):
            status = "overdue"
        health.append({"source_id": key, "url": source.url, "status": status, "detail": state.get("detail"),
                       "last_gap": last_gaps.get(key),
                       "source_day": state.get("newest_source_at") if len(state.get("newest_source_at") or "") == 10 else None,
                       "source_age_minutes": max(0,int((datetime.fromisoformat(stamp) -
                           datetime.fromisoformat(state["newest_source_at"])).total_seconds()//60))
                           if len(state.get("newest_source_at") or "") > 10 else None,
                       **{k: _when(state.get(k)) for k in ("last_attempt","last_success","last_change","next_due","gap_at")}})
    latest = " AND NOT EXISTS(SELECT 1 FROM feed_editions newer WHERE newer.event_id=e.event_id AND newer.version>e.version)"
    def recent(attention, limit):
        return [_view(r) for r in db.execute(_EDITIONS + " WHERE e.attention=?" + latest +
                     " ORDER BY e.observation_id DESC LIMIT ?", (attention, limit))]
    calendar = [_view(r) for r in db.execute(_EDITIONS + """ WHERE e.reminder_at IS NOT NULL
                AND e.reminder_at>=?""" + latest + " ORDER BY e.reminder_at LIMIT 30", (_shift(stamp, -86400),))]
    upcoming_earnings = {r[0] for r in db.execute("""SELECT json_extract(o.payload,'$.cik')
                    FROM feed_editions e JOIN feed_observations o ON o.id=e.observation_id
                    WHERE json_extract(o.payload,'$.subject')='earnings_conference_call' AND e.reminder_at>=?"""
                    + latest, (_shift(stamp, -86400),))}
    unconfirmed = sorted({r["symbol"] for r in scope if r.get("symbol")
                          and (not r.get("cik") or r["cik"] not in upcoming_earnings)})
    return {"health": health, "alerts": recent("alert", 30), "candidates": recent("candidate", 24),
            "calendar": calendar, "earnings_dates_unconfirmed": unconfirmed, "market": monitor_market.status(db)}

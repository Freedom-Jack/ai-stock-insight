"""One scheduler for watchlist reconciliation, source polling and durable delivery."""

import hashlib
import http.client
import json
import logging
import sqlite3
import threading
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

from . import assistant_events, evidence, monitor_feeds, research, universe, watch_sources
from .db import connect, instant, now, uid, write


def _shift(stamp, seconds):
    return instant((datetime.fromisoformat(stamp) + timedelta(seconds=seconds)).isoformat())


def listing_groups(rows):
    """Map membership-specific IDs to one listing only when their resolved identities agree."""
    groups = defaultdict(list)
    for row in rows:
        identity = tuple(row.get(k) for k in ("ticker","listing_exchange","security_type","currency"))
        if not all(identity) or row.get("resolution_status") not in {"resolved","identified_listing"}:
            identity = (row["id"],)
        groups[identity].append(row)
    aliases = {}
    for group in groups.values():
        conflicts = any(len({r[k] for r in group if r.get(k)}) > 1 for k in ("conid","cik"))
        if conflicts:
            aliases.update((r["id"], r["id"]) for r in group)
        else:
            representative = min(group, key=lambda r: (not r.get("cik"),not r.get("conid"),r["id"]))
            aliases.update((r["id"], representative["id"]) for r in group)
    return aliases


def _sources(db):
    rows = universe.active_instruments(db)
    aliases = listing_groups(rows)
    active = [row for row in rows if row["id"] == aliases[row["id"]]]
    ciks = {row["cik"] for row in active if row.get("cik")}
    sources = {k: s for k, s in monitor_feeds.SOURCES.items() if not s.cik or s.cik in ciks}
    for listing in active:
        if listing.get("cik") and not listing.get("identity_conflict"):
            source = monitor_feeds.source_for_issuer(listing["cik"])
            sources[source.id] = source
    return sources, active


@dataclass(frozen=True)
class TriageEvidence:
    source_id: str
    source_url: str
    original_url: str
    locator: str
    title: str
    passage: str
    source_sha256: str
    published_at: str | None
    received_at: str


@dataclass(frozen=True)
class Assessment:
    reason: str
    uncertainty: str
    instrument_ids: tuple[str, ...] = ()


def _decide(source, item, listings, assessment):
    uncertainty = "The source establishes the reported facts. Financial impact requires further evidence."
    if source.kind in {"filing", "issuer"}:
        hits = [row for row in listings if row.get("cik") == source.cik]
        reason = "A watched issuer published an official announcement."
        if source.kind == "filing":
            reason = "A watched issuer filed a periodic or current report."
            uncertainty = "The SEC index establishes the form and accession. The filing's terms require the actual document."
    elif source.kind == "halt":
        hits = [row for row in listings if row.get("ticker") == item.get("symbol") and
                row.get("resolution_status") in {"resolved","identified_listing"} and row.get("currency")=="USD"]
        if not hits or len({(r["listing_exchange"], r["security_type"]) for r in hits}) != 1:
            return None
        reason = "An exchange trading halt or resumption affects a watched listing."
    elif source.kind in {"macro", "calendar"}:
        return ("The agency published a release or updated its official schedule.", uncertainty, [])
    else:
        if assessment:
            ids = set(assessment.instrument_ids)
            hits = [row for row in listings if row["id"] in ids]
            if (ids == {r["id"] for r in hits} and assessment.reason.strip() and assessment.uncertainty.strip()):
                return (assessment.reason, assessment.uncertainty, hits)
        return None
    return (reason, uncertainty, hits) if hits else None


def record(db, source, item, raw, received_at, listings, *, baseline=False, assessment=None):
    """Save a source edition and its effects in the caller's checkpoint transaction."""
    if not db.in_transaction:
        raise ValueError("An active source transaction is required.")
    external = str(item["external_id"])
    url = item.get("url") or source.url
    key = json.dumps([source.id, external], ensure_ascii=False)
    if source.kind in {"issuer","news"} and url != source.url:
        link = urlsplit(url)
        key = urlunsplit((link.scheme.lower(),link.netloc.lower(),link.path,link.query,""))
    event_id = hashlib.sha256(key.encode()).hexdigest()[:32]
    digest = hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    witness = db.execute("""SELECT event_id,witness_digest FROM event_evidence WHERE witness_source=? AND witness_id=?
                         ORDER BY rowid DESC LIMIT 1""", (source.id,external)).fetchone()
    if witness:
        event_id = witness["event_id"]
        if witness["witness_digest"] == digest:
            return False
    prior = db.execute("SELECT * FROM event_versions WHERE event_id=? ORDER BY version DESC LIMIT 1", (event_id,)).fetchone()
    if prior:
        if prior["source_id"] == source.id and prior["digest"] == digest:
            return False
        if any(item.get(k) is not None and prior[k] is not None and item[k] < prior[k] for k in ("sequence", "updated_at")):
            return False
    version = prior["version"] + 1 if prior else 1
    published = item.get("published_at")
    if published:
        published = instant(published)
    decision = None if baseline or (published and published > received_at) else _decide(source, item, listings, assessment)
    reason, uncertainty, hits = decision or ("", "", [])
    aliases = listing_groups(hits)
    subjects = set(aliases.values())
    instrument_id = subjects.pop() if len(subjects) == 1 else None
    issuer_cik = source.cik if source.kind in {"filing","issuer"} else None
    title, excerpt = item["title"], item["text"]
    retain = source.kind in {"filing","macro","calendar"} and bool(db.execute("PRAGMA database_list").fetchone()[2])
    capture = evidence.capture(db, source_url=source.url, title=title, raw=raw,
                               passages=[{"text": excerpt, "locator": external}], published_at=published,
                               received_at=received_at, instrument_id=instrument_id, issuer_cik=issuer_cik, origin=source.id,
                               retention="full" if retain else "excerpt")
    passages = capture["passage_ids"]
    if prior and prior["source_id"] != source.id and not (decision and prior["kind"] == "news" and source.kind == "issuer"):
        # A second feed linking the very same article adds a witness. A newly
        # confirmed issuer publication can promote an earlier news lead.
        db.executemany("INSERT OR IGNORE INTO event_evidence VALUES(?,?,?,?,?,?)",
                       [(event_id,prior["version"],p,source.id,external,digest) for p in passages])
        return False
    alert_id = f"alert_{event_id}.{version}" if decision else None
    report = None
    if alert_id:
        report = dict(alert_id=alert_id, event_id=event_id, version=version, headline=title, detail=excerpt,
                      impact=reason, why_it_matters=reason, affected=sorted({row["ticker"] for row in hits}),
                      uncertainty=uncertainty, previous_alert_id=prior["alert_id"] if prior else None,
                      evidence_status="publisher_report" if source.kind=="news" else "primary",
                      source=source.id, source_url=url, evidence_url=source.url, passage_ids=passages, issuer_cik=issuer_cik,
                      published_at=published, occurred_at=item.get("occurred_at"), observed_at=received_at)
    qualification = "qualified" if decision else ("baseline" if baseline else "candidate")
    db.execute("""INSERT INTO event_versions
        (event_id,version,source_id,external_id,digest,published_at,occurred_at,received_at,title,summary,url,kind,
         qualification,alert_id,report,sequence,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (event_id, version, source.id, external, digest, published, item.get("occurred_at"), received_at, title,
         excerpt, url, source.kind, qualification, alert_id, json.dumps(report, ensure_ascii=False) if report else None,
         item.get("sequence"), item.get("updated_at")))
    db.executemany("INSERT INTO event_evidence VALUES(?,?,?,?,?,?)", [(event_id,version,p,source.id,external,digest) for p in passages])
    if alert_id:
        assistant_events.enqueue(db, "alert.qualified", alert_id, {"alert_id": alert_id}, received_at)
        if hits:
            existing = db.execute("""SELECT c.id FROM event_versions e JOIN research_cases c ON c.id=e.case_id
                WHERE e.event_id=? AND ((? IS NOT NULL AND c.issuer_cik=?) OR (? IS NULL AND c.instrument_id IS ?))
                ORDER BY e.version DESC LIMIT 1""", (event_id,issuer_cik,issuer_cik,issuer_cik,instrument_id)).fetchone()
            if existing:
                job = research.follow_up(db, existing[0], "What changed in the revised report? " + title,
                                         alert_id, cutoff=received_at, passage_ids=passages)
            else:
                job = research.ask(db, "What does this development mean for the watched issuer? " + title,
                                   instrument_id=instrument_id, issuer_cik=issuer_cik, cutoff=received_at,
                                   request_key=alert_id, passage_ids=passages)
            db.execute("UPDATE event_versions SET case_id=? WHERE event_id=? AND version=?", (job["case_id"],event_id,version))
    return True


def _assess_packet(db, source, packet, listings, triage):
    decisions = {}
    if not triage or source.kind != "news" or not packet["items"]:
        return decisions
    checksum = hashlib.sha256(packet["raw"]).hexdigest()
    for item in packet["items"]:
        ident = str(item["external_id"])
        digest = hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if db.execute("SELECT 1 FROM event_evidence WHERE witness_source=? AND witness_id=? AND witness_digest=?",
                      (source.id,ident,digest)).fetchone():
            continue
        material = TriageEvidence(source.id, source.url, item.get("url") or source.url, ident, item["title"],
                                  item["text"], checksum, item.get("published_at"), packet["received_at"])
        try:
            assessment = triage(material, tuple(dict(r) for r in listings))
            if isinstance(assessment, Assessment):
                decisions[ident] = assessment
        except (OSError, TimeoutError, ValueError):
            logging.getLogger(__name__).warning("Semantic triage unavailable for %s", source.id)
    return decisions


def tick(db, *, at=None, fetch=None, triage=None):
    stamp = instant(at or now())
    sources, listings = _sources(db)
    adapters = {key: (interval, read, apply) for key, interval, read, apply in watch_sources.sources()}
    intervals = {key: source.interval for key, source in sources.items()}
    intervals.update({key: settings[0] for key, settings in adapters.items()})
    with write(db):
        existing = {r["source_id"]: r["active"] for r in db.execute("SELECT source_id,active FROM feed_state")}
        for key in set(existing) - set(intervals):
            if existing[key]:
                db.execute("UPDATE feed_state SET active=0,lease=NULL,lease_until=NULL WHERE source_id=?", (key,))
        for key in set(intervals) - {key for key, active in existing.items() if active}:
            db.execute("""INSERT INTO feed_state(source_id,next_due) VALUES(?,?)
                          ON CONFLICT(source_id) DO UPDATE SET active=1,next_due=excluded.next_due,coverage='pending',
                          last_success=NULL,etag=NULL,last_modified=NULL,failures=0,detail=NULL""", (key, stamp))
        row = db.execute("""SELECT * FROM feed_state WHERE active AND next_due<=?
            AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_due,source_id LIMIT 1""", (stamp, stamp)).fetchone()
        if not row:
            return None
        key, token = row["source_id"], uid("poll")
        db.execute("UPDATE feed_state SET lease=?,lease_until=?,last_attempt=? WHERE source_id=?",
                   (token, _shift(stamp, 150), stamp, key))
    try:
        packet = adapters[key][1](db) if key in adapters else (fetch or monitor_feeds.fetch)(sources[key], dict(row))
        decisions = _assess_packet(db, sources[key], packet, listings, triage) if key in sources and row["last_success"] else {}
        finished = instant(at or now())
        with write(db):
            if not db.execute("SELECT 1 FROM feed_state WHERE source_id=? AND lease=?", (key, token)).fetchone():
                return key
            observed = 0
            coverage, detail = "ok", None
            etag, modified = None, None
            if key in adapters:
                adapters[key][2](db, packet)
            else:
                current_sources, listings = _sources(db)
                if key not in current_sources:
                    db.execute("UPDATE feed_state SET active=0,lease=NULL,lease_until=NULL WHERE source_id=?", (key,))
                    return key
                status = packet["status"]
                if status not in (200, 304) or (status == 304 and not row["last_success"]):
                    raise ValueError("Invalid first or subsequent feed response.")
                received = instant(packet["received_at"])
                if status == 304 and row["coverage"] == "empty":
                    coverage, detail = "empty", row["detail"]
                elif status == 200 and not packet["items"] and sources[key].kind in ("issuer", "macro", "calendar", "news"):
                    coverage, detail = "empty", "The publisher returned a valid feed with no entries."
                for item in packet["items"]:
                    observed += record(db, sources[key], item, packet["raw"], received, listings,
                                       baseline=row["last_success"] is None, assessment=decisions.get(str(item["external_id"])))
                etag, modified = packet.get("etag"), packet.get("last_modified")
            db.execute("""UPDATE feed_state SET coverage=?,detail=?,last_success=?,next_due=?,failures=0,
                etag=?,last_modified=?,lease=NULL,lease_until=NULL WHERE source_id=?""",
                (coverage,detail,finished, _shift(finished, intervals[key]), etag, modified, key))
            db.execute("INSERT INTO feed_checks(source_id,attempted_at,finished_at,result,observed) VALUES(?,?,?,?,?)",
                       (key, stamp, finished, coverage, observed))
    except (ValueError, KeyError, IndexError, TypeError, OSError, sqlite3.Error, http.client.HTTPException) as exc:
        finished = instant(at or now())
        # The only messages exposed by the scheduler are known public feed errors.
        message = str(exc)[:180] if isinstance(exc, ValueError) and key in sources else type(exc).__name__
        delay = min(21600, 60 * 2 ** min(9, row["failures"]))
        with write(db):
            changed = db.execute("""UPDATE feed_state SET coverage='degraded',detail=?,gap_at=?,failures=failures+1,
                next_due=?,lease=NULL,lease_until=NULL WHERE source_id=? AND lease=?""",
                (message, finished, _shift(finished, delay), key, token)).rowcount
            if changed:
                db.execute("INSERT INTO feed_checks(source_id,attempted_at,finished_at,result) VALUES(?,?,?,'degraded')",
                           (key, stamp, finished))
    return key


def _worker(path, stop, action):
    with closing(connect(path)) as conn:
        while not stop.is_set():
            try:
                active = action(conn)
            except (sqlite3.Error, OSError, ValueError):
                logging.getLogger(__name__).exception("Scheduler operation failed")
                active = False
            stop.wait(0.25 if active else 2)


def run_foreground(path, stop):
    """Under a single process lock, network callbacks run independently from slow feed requests."""
    sender = threading.Thread(target=_worker, args=(path, stop, assistant_events.tick), name="mcp-delivery")
    sender.start()
    try:
        _worker(path, stop, tick)
    finally:
        stop.set()
        sender.join()


def edition(db, event_id, version):
    row = db.execute("SELECT * FROM event_versions WHERE event_id=? AND version=?", (event_id, version)).fetchone()
    if not row:
        raise ValueError("Unknown event edition.")
    result = dict(row)
    result["report"] = json.loads(result["report"]) if result["report"] else None
    result["passage_ids"] = [r[0] for r in db.execute("""SELECT e.passage_id FROM event_evidence e
        JOIN passages p ON p.id=e.passage_id JOIN documents d ON d.id=p.document_id
        WHERE e.event_id=? AND e.version=? AND e.witness_source=? AND e.witness_id=? AND d.received_at<=?
        ORDER BY e.passage_id""", (event_id, version, row["source_id"], row["external_id"], row["received_at"]))]
    return result


def get_alert(db, alert_id):
    row = db.execute("SELECT report FROM event_versions WHERE alert_id=?", (alert_id,)).fetchone()
    if not row:
        raise ValueError("Unknown alert ID.")
    return json.loads(row[0])


def coverage(db):
    sources = [dict(r) for r in db.execute("SELECT * FROM feed_state WHERE active ORDER BY source_id")]
    gaps = [{"source_id": r["source_id"], "detail": r["detail"] or r["coverage"]} for r in sources if r["coverage"] != "ok"]
    gaps.extend({"source_id": "listing:" + row["id"], "detail": f"No verified SEC issuer for {row.get('ticker') or row['id']}."}
                for row in universe.active_instruments(db) if not row.get("cik") and row.get("security_type") != "ETF")
    return {"sources": sources, "gaps": gaps}


def dashboard(db):
    events = db.execute("SELECT event_id,version FROM event_versions ORDER BY received_at DESC,rowid DESC LIMIT 100")
    return {"events": [edition(db, *r) for r in events], **coverage(db), **assistant_events.status(db)}

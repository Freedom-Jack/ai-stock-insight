"""One scheduler for watchlist reconciliation, source polling and durable delivery."""

import hashlib
import http.client
import json
import logging
import sqlite3
import threading
from collections import defaultdict
from contextlib import closing
from functools import partial
from datetime import datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

from . import assistant_events, evidence, market_feeds, monitor_feeds, routing, universe, watch_sources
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
    sources.update(market_feeds.configured(active))
    for listing in active:
        if listing.get("cik") and not listing.get("identity_conflict"):
            source = monitor_feeds.source_for_issuer(listing["cik"])
            sources[source.id] = source
    return sources, active


def _decide(source, item, listings):
    uncertainty = "The source establishes the reported facts. Financial impact requires further evidence."
    if source.kind in {"filing", "issuer","edgar"}:
        cik = item.get("cik") or source.cik
        hits = [row for row in listings if cik and row.get("cik") == cik]
        reason = "A watched issuer published an official announcement."
        if source.kind in {"filing","edgar"}:
            reason = "A watched issuer filed a periodic or current report."
            uncertainty = "The SEC index establishes the form and accession. The filing's terms require the actual document."
    elif source.kind == "halt":
        hits = [row for row in listings if row.get("ticker") == item.get("symbol") and
                row.get("resolution_status") in {"resolved","identified_listing"} and row.get("currency")=="USD"]
        if not hits or len({(r["listing_exchange"], r["security_type"]) for r in hits}) != 1:
            return None
        reason = "An exchange trading halt or resumption affects a watched listing."
    elif source.kind in {"macro", "calendar","regulation"}:
        return ("The agency published a release or updated its official schedule.", uncertainty, [])
    else:
        return None
    return (reason, uncertainty, hits) if hits else None


def record(db, source, item, raw, received_at, listings, *, baseline=False, recovery=None):
    """Save a source edition and its effects in the caller's checkpoint transaction."""
    if not db.in_transaction:
        raise ValueError("An active source transaction is required.")
    external = str(item["external_id"])
    url = item.get("url") or source.url
    key = json.dumps([source.id, external], ensure_ascii=False)
    if source.kind=="edgar" and item.get("cik"):
        key = json.dumps(["sec:"+item["cik"], external])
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
    decision = None if baseline or (published and published > received_at) else _decide(source, item, listings)
    reason, uncertainty, hits = decision or ("", "", [])
    aliases = listing_groups(hits)
    subjects = set(aliases.values())
    instrument_id = subjects.pop() if len(subjects) == 1 else None
    issuer_cik = source.cik if source.kind in {"filing","issuer"} else item.get("cik")
    title, excerpt = item["title"], item["text"]
    public_feed = source.kind in {"filing","macro","calendar","regulation","edgar"} or source.id in monitor_feeds.SOURCES
    retain = public_feed and bool(db.execute("PRAGMA database_list").fetchone()[2])
    capture = evidence.capture(db, source_url=source.url, title=title, raw=raw,
                               passages=[{"text": excerpt, "locator": external}], published_at=published,
                               received_at=received_at, instrument_id=instrument_id, issuer_cik=issuer_cik, origin=source.id,
                               retention="full" if retain else "excerpt")
    passages = capture["passage_ids"]
    lane, admission_reason = None, "baseline"
    if not baseline:
        if published and published > received_at:
            lane, admission_reason = "archive","future_publication"
        else:
            lane, admission_reason = routing.admission(db,source,item,listings,decision,received_at)
            if recovery and lane=="fast":
                lane, admission_reason = "batch","catch_up_official"
    promote = prior and (
        prior["lane"]=="archive" and lane in {"fast","batch"}
        or decision and (prior["kind"]=="news" and source.kind=="issuer"
                         or prior["lane"] in (None,"batch") and source.kind in {"edgar","filing"}))
    if prior and prior["source_id"] != source.id and not promote:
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
                      published_at=published, publication_date=item.get("publication_date"),
                      occurred_at=item.get("occurred_at"), observed_at=received_at)
    db.execute("""INSERT INTO event_versions
        (event_id,version,source_id,external_id,digest,published_at,occurred_at,received_at,title,summary,url,kind,
         qualification,structured_facts,sequence,updated_at,lane,recovery,source_symbols,admission_reason,publication_date)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (event_id,version,source.id,external,digest,published,item.get("occurred_at"),received_at,title,
         excerpt,url,source.kind,"baseline" if baseline else "candidate",json.dumps(report,ensure_ascii=False) if report else None,
         item.get("sequence"),item.get("updated_at"),lane,recovery if lane in ("fast","batch") else None,
         json.dumps(item.get("symbols",[])),admission_reason,item.get("publication_date")))
    db.executemany("INSERT INTO event_evidence VALUES(?,?,?,?,?,?)", [(event_id,version,p,source.id,external,digest) for p in passages])
    return True


def tick(db, *, at=None, fetch=None, lane=None):
    stamp = instant(at or now())
    with write(db):
        sources, listings = _sources(db)
        adapters = {key: (interval, read, apply) for key, interval, read, apply in watch_sources.sources()}
        if market_feeds.alpaca_headers():
            adapters["alpaca_iex"] = (60,market_feeds.latest_trades,market_feeds.save_trades)
        intervals = {key: source.interval for key, source in sources.items()}
        intervals.update({key: settings[0] for key, settings in adapters.items()})
        existing = {r["source_id"]: r["active"] for r in db.execute("SELECT source_id,active FROM feed_state")}
        for key in set(existing) - set(intervals):
            if existing[key]:
                db.execute("UPDATE feed_state SET active=0,lease=NULL,lease_until=NULL WHERE source_id=?", (key,))
        for key in set(intervals) - {key for key, active in existing.items() if active}:
            db.execute("""INSERT INTO feed_state(source_id,next_due) VALUES(?,?)
                          ON CONFLICT(source_id) DO UPDATE SET active=1,next_due=excluded.next_due,coverage='pending',
                          last_success=NULL,watermark=NULL,cursor=NULL,etag=NULL,last_modified=NULL,failures=0,detail=NULL""", (key, stamp))
        fast_ids = [key for key,interval in intervals.items() if interval<=90]
        row = db.execute("""SELECT * FROM feed_state WHERE active AND next_due<=?
            AND (? IS NULL OR (source_id IN (SELECT value FROM json_each(?)))=?)
            AND (source_id NOT GLOB 'finnhub_*' OR NOT EXISTS
                 (SELECT 1 FROM feed_state WHERE source_id GLOB 'finnhub_*' AND last_attempt>?))
            AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_due,source_id LIMIT 1""",
            (stamp,lane,json.dumps(fast_ids),lane=="fast",_shift(stamp,-1.1),stamp)).fetchone()
        if not row:
            return None
        key, token = row["source_id"], uid("poll")
        db.execute("UPDATE feed_state SET lease=?,lease_until=?,last_attempt=? WHERE source_id=?",
                   (token, _shift(stamp, 150), stamp, key))
    try:
        packet = adapters[key][1](db) if key in adapters else (fetch or monitor_feeds.fetch)(sources[key], dict(row) | {'poll_at':stamp})
        finished = instant(at or now())
        with write(db):
            if not db.execute("SELECT 1 FROM feed_state WHERE source_id=? AND lease=?", (key, token)).fetchone():
                return key
            observed = 0
            coverage, detail = "ok", None
            etag, modified = None, None
            watermark, cursor, lag = finished, None, 0
            interval = intervals[key]
            if key in adapters:
                adapters[key][2](db, packet)
                if row["last_success"] and row["last_success"]<_shift(stamp,-max(300,3*interval)):
                    db.execute("INSERT OR IGNORE INTO feed_gaps VALUES(?,?,?,?)",
                               (key,row["last_success"],stamp,"Only the latest snapshot is available."))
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
                elif (status == 200 and not packet["items"] and not packet.get("window_verified")
                      and sources[key].kind in ("issuer","macro","calendar","news")):
                    coverage, detail = "empty", "The publisher returned a valid feed with no entries."
                last = row["watermark"] or row["last_success"]
                # Planned entitlement delay is not an outage.
                offline = bool(row["last_success"] and row["last_success"] < _shift(stamp,-max(300,3*interval)))
                continuing = json.loads(row["cursor"]) if row["cursor"] else {}
                group = continuing.get("recovery")
                if offline or group:
                    group = routing.recovery(db,received)
                window_ok = packet.get("window_verified") or sources[key].kind == "halt"
                if sources[key].kind == "filing" and status == 200 and offline:
                    recent = json.loads(packet["raw"])["filings"]["recent"]
                    dates = recent.get("filingDate",[])
                    window_ok = bool(dates and min(dates)<=last[:10])
                gap = packet.get("gap") or ("Source has no verified historical window." if offline and not window_ok else None)
                if gap:
                    db.execute("INSERT OR IGNORE INTO feed_gaps VALUES(?,?,?,?)",(key,last,stamp,gap))
                for item in packet["items"]:
                    event_time = item.get("updated_at") or item.get("published_at")
                    if sources[key].kind=="halt":
                        event_time = item.get("occurred_at")
                    fresh = event_time and _shift(received,-120) <= instant(event_time) <= received
                    observed += record(db, sources[key], item, packet["raw"], received, listings,
                                       baseline=last is None and not fresh, recovery=None if fresh else group)
                etag, modified = packet.get("etag"), packet.get("last_modified")
                watermark = packet.get("watermark",stamp)
                lag = packet.get("provider_delay",0)
                if lag:
                    coverage,detail = "delayed",f"News account window ends {lag} seconds before polling."
                following = packet.get("cursor")
                if following:
                    cursor = json.dumps({**following,"recovery":group})
                    interval = 60 if sources[key].kind=="halt" else 1
                elif sources[key].kind=="halt" and watermark<stamp and group:
                    cursor = json.dumps({"recovery":group})
                if sources[key].kind=="halt" and packet.get("window_verified"):
                    etag, modified = None,None
            db.execute("""UPDATE feed_state SET coverage=?,detail=?,last_success=?,next_due=?,failures=0,
                etag=?,last_modified=?,watermark=?,cursor=?,provider_delay=?,lease=NULL,lease_until=NULL WHERE source_id=?""",
                (coverage,detail,finished, _shift(finished, interval), etag, modified, watermark, cursor, lag, key))
            db.execute("INSERT INTO feed_checks(source_id,attempted_at,finished_at,result,observed) VALUES(?,?,?,?,?)",
                       (key, stamp, finished, coverage, observed))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError,
            OSError, sqlite3.Error, http.client.HTTPException) as exc:
        finished = instant(at or now())
        # The only messages exposed by the scheduler are known public feed errors.
        message = str(exc)[:180] if isinstance(exc, ValueError) and key in sources else type(exc).__name__
        delay = min(21600, 60 * 2 ** min(9, row["failures"]))
        with write(db):
            changed = db.execute("""UPDATE feed_state SET coverage='degraded',detail=?,gap_at=?,failures=failures+1,
                next_due=?,lease=NULL,lease_until=NULL WHERE source_id=? AND lease=?""",
                (message, finished, _shift(finished, delay), key, token)).rowcount
            if changed:
                if row["failures"] == 2:
                    routing.health_alert(db,key,finished)
                db.execute("INSERT INTO feed_checks(source_id,attempted_at,finished_at,result) VALUES(?,?,?,'degraded')",
                           (key, stamp, finished))
    return key


def _worker(path, stop, action):
    with closing(connect(path)) as conn:
        while not stop.is_set():
            try:
                active = action(conn)
            except Exception:  # Supervise each long-lived loop; failed operations roll back their own transaction.
                logging.getLogger(__name__).exception("Scheduler operation failed")
                active = False
            stop.wait(0.25 if active else 2)


def run_foreground(path, stop):
    """Under a single process lock, network callbacks run independently from slow feed requests."""
    sender = threading.Thread(target=_worker, args=(path, stop, assistant_events.tick), name="mcp-delivery")
    analysis = threading.Thread(target=_worker, args=(path, stop, routing.maintain), name="triage-router")
    slow = threading.Thread(target=_worker,args=(path,stop,partial(tick,lane="reference")),name="reference-feeds")
    slow.start()
    analysis.start()
    sender.start()
    try:
        _worker(path, stop, partial(tick,lane="fast"))
    finally:
        stop.set()
        sender.join()
        analysis.join()
        slow.join()


def edition(db, event_id, version):
    row = db.execute("SELECT * FROM event_versions WHERE event_id=? AND version=?", (event_id, version)).fetchone()
    if not row:
        raise ValueError("Unknown event edition.")
    result = dict(row)
    result["report"] = json.loads(result["report"]) if result["report"] else None
    result["source_symbols"] = json.loads(result["source_symbols"] or "[]")
    result.pop("structured_facts")
    result["passage_ids"] = [r[0] for r in db.execute("""SELECT e.passage_id FROM event_evidence e
        JOIN passages p ON p.id=e.passage_id JOIN documents d ON d.id=p.document_id
        WHERE e.event_id=? AND e.version=? AND e.witness_source=? AND e.witness_id=? AND d.received_at<=?
        ORDER BY e.passage_id""", (event_id, version, row["source_id"], row["external_id"], row["received_at"]))]
    return result


def investigate(db,event_id,version):
    """Open the same issuer case on explicit drill-down, including revisions."""
    from . import research
    with write(db):
        item = edition(db,event_id,version)
        refs = item["passage_ids"]
        doc = evidence.passage(db,refs[0],cutoff=item["received_at"])
        key = f"event:{event_id}.{version}"
        if item["case_id"]:
            return {"case_id":item["case_id"]}
        previous = db.execute("""SELECT case_id FROM event_versions WHERE event_id=? AND case_id IS NOT NULL
                              ORDER BY version DESC LIMIT 1""",(event_id,)).fetchone()
        question = "What changed and why does it matter? " + item["title"]
        if previous:
            result = research.follow_up(db,previous[0],question,key,cutoff=item["received_at"],passage_ids=refs)
        else:
            result = research.ask(db,question,instrument_id=doc["instrument_id"],issuer_cik=doc["issuer_cik"],
                                  request_key=key,cutoff=item["received_at"],passage_ids=refs)
        db.execute("UPDATE event_versions SET case_id=? WHERE event_id=? AND version=?",(result["case_id"],event_id,version))
        return result


def get_alert(db, alert_id):
    return routing.report(db,alert_id)


def coverage(db):
    sources = [dict(r) for r in db.execute("""SELECT f.*,e.published_at AS latest_published_at,
        e.received_at AS latest_received_at FROM feed_state f LEFT JOIN event_versions e ON e.rowid=(
          SELECT v.rowid FROM event_versions v WHERE v.source_id=f.source_id AND v.published_at<=v.received_at
          ORDER BY v.received_at DESC,v.published_at DESC LIMIT 1) WHERE f.active ORDER BY f.source_id""")]
    for source in sources:
        published,received = source["latest_published_at"],source["latest_received_at"]
        source["latest_publication_lag_seconds"] = (
            (datetime.fromisoformat(received)-datetime.fromisoformat(published)).total_seconds() if published else None
        )
        source.pop("lease")
        source["replaying"] = bool(source.pop("cursor"))
    gaps = [{"source_id": r["source_id"], "detail": r["detail"] or r["coverage"]} for r in sources if r["coverage"] != "ok"]
    gaps.extend({"source_id": "listing:" + row["id"], "detail": f"No verified SEC issuer for {row.get('ticker') or row['id']}."}
                for row in universe.active_instruments(db) if not row.get("cik") and row.get("security_type") != "ETF")
    gaps.extend(dict(row) for row in db.execute("SELECT * FROM feed_gaps ORDER BY end_at DESC LIMIT 100"))
    if not market_feeds.alpaca_headers():
        gaps.append({"source_id":"alpaca","detail":"Optional market news and IEX trade credentials unavailable."})
    if not market_feeds.configured().get("finnhub_general"):
        gaps.append({"source_id":"finnhub_general","detail":"Optional redundant market wire is unconfigured."})
    queue = [dict(r) for r in db.execute("""SELECT lane,state,count(*) AS tasks,min(created_at) AS oldest
               FROM agent_tasks WHERE scope='public' GROUP BY lane,state""")]
    stamp = now()
    activity = db.execute("""SELECT
        (SELECT max(claimed_at) FROM agent_claims WHERE scope='public') AS last_claim,
        (SELECT count(*) FROM agent_tasks WHERE scope='public' AND state='expired'
          AND deadline BETWEEN ? AND ?) AS expired_last_hour""", (_shift(stamp,-3600),stamp)).fetchone()
    return {"sources": sources, "gaps": gaps,"worker":queue,"worker_activity":dict(activity),
            "latency":routing.latency(db,stamp)}


def dashboard(db):
    events = db.execute("SELECT event_id,version FROM event_versions ORDER BY received_at DESC,rowid DESC LIMIT 100")
    return {"events": [edition(db, *r) for r in events], **coverage(db), **assistant_events.status(db)}

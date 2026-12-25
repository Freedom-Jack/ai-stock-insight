"""One scheduler for watchlist reconciliation, source polling and durable delivery."""

import hashlib
import http.client
import json
import logging
import sqlite3
import threading
import time
import zlib
from collections import defaultdict
from contextlib import closing
from functools import partial
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import agent_tasks, assistant_events, continuity, evidence, macro, monitor_catalog, monitor_feeds
from . import funds, news_screen, observations, preferences, reviews, routing, session_prices, universe, watch_sources
from .agent_tasks import shift as _shift
from .db import connect, instant, now, uid, write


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


def source_plan(db):
    rows = universe.active_instruments(db)
    aliases = listing_groups(rows)
    active = [row for row in rows if row["id"] == aliases[row["id"]]]
    issuers = [r[0] for r in db.execute("""SELECT DISTINCT issuer_cik FROM review_rules
        WHERE kind='periodic_filing' AND state='active'
        UNION SELECT t.issuer_cik FROM study_targets t JOIN review_rules r USING(origin_job)
        WHERE r.state='active' AND r.due_at>?""",(now(),))]
    return monitor_catalog.resolve(preferences.profile(db), active, review_issuers=issuers), active


def _sources(db):
    plan, active = source_plan(db)
    return plan.sources, active


def _decide(source, item, listings):
    uncertainty = "仅确认来源已披露的事实，财务影响仍需核对。"
    if source.kind in {"filing", "issuer","edgar"}:
        cik = item.get("cik") or source.cik
        hits = [row for row in listings if cik and row.get("cik") == cik]
        reason = "关注的公司发布了公告，需核对是否改变原有判断。"
        if source.kind in {"filing","edgar"}:
            reason = "关注的公司提交了新申报，需对照原有判断检查变化。"
            uncertainty = "SEC 索引只确认申报类别和编号，具体条款、金额及影响须查原文。"
    elif source.kind == "halt":
        hits = [row for row in listings if monitor_catalog.us_listing(row) and row["ticker"] == item.get("symbol")]
        if not hits or len({(r["listing_exchange"], r["security_type"]) for r in hits}) != 1:
            return None
        reason = "关注证券有停复牌记录，核对交易所给出的原因与生效时间。"
    elif source.id == "bls_series":
        return ("新一期官方指标可能改变通胀、就业与利率预期。先对照同期公告和事前预期。",
                "序列可能晚于新闻稿或包含修订，缺少市场预期时不能认定超预期或推断股价方向。", [])
    elif source.kind == "calendar":
        return ("已知发布窗口出现变化，可提前核对预期。", "日程可能调整，不能据此确认已发布或实际数值。", [])
    elif source.kind in {"macro","regulation"}:
        return ("官方发布有更新，核对实际内容、适用对象和生效日。", uncertainty, [])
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
    ownership = source.kind == "edgar" and item.get("form") in ("4", "4/A")
    if source.kind=="edgar" and item.get("cik") and not ownership:
        key = json.dumps(["sec:"+item["cik"], external])
    if source.kind in {"issuer","news"} and url != source.url:
        link = urlsplit(url)
        key = urlunsplit((link.scheme.lower(),link.netloc.lower(),link.path,link.query,""))
    event_id = hashlib.sha256(key.encode()).hexdigest()[:32]
    guide = monitor_feeds.filing_guide(item) if source.kind=="filing" else {}
    if source.kind == "filing":
        # The research index needs the row position. It changes on every insertion.
        # The original monitoring projection already includes SEC item codes in text.
        item = {k: v for k, v in item.items() if k not in ("recent_index", "items")}
    projection = dict(item, cik=None) if ownership else item
    digest = hashlib.sha256(json.dumps(projection, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    witness = db.execute("""SELECT event_id,version,passage_id,witness_digest FROM event_evidence WHERE witness_source=? AND witness_id=?
                         ORDER BY rowid DESC LIMIT 1""", (source.id,external)).fetchone()
    if witness:
        event_id = witness["event_id"]
        # A rolling page can lose or gain roles. Form 4 amendments have new accessions.
        if ownership or witness["witness_digest"] == digest:
            return False
        # Some existing digests included the old index. Check the frozen accession
        # without rewriting it. A secondary witness has its own text and timestamp,
        # but the event URL and filing date belong to the primary feed.
        if source.kind == "filing" and db.execute("""SELECT 1 FROM event_versions v
                JOIN passages p ON p.id=? JOIN documents d ON d.id=p.document_id
                WHERE v.event_id=? AND v.version=? AND d.title=? AND p.text=? AND d.published_at IS ?
                AND (v.source_id<>? OR (v.url=? AND v.occurred_at IS ?))""",
                (witness["passage_id"], event_id, witness["version"], item["title"], item["text"],
                 item.get("published_at"), source.id, url, item.get("occurred_at"))).fetchone():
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
    decision = None if ownership or baseline or (published and published > received_at) else _decide(source, item, listings)
    reason, uncertainty, hits = decision or ("", "", [])
    if ownership:
        hits = [r for r in listings if item.get("cik") and r.get("cik") == item["cik"] and r.get("ticker")
                and r.get("resolution_status") in ("resolved","issuer_matched") and not r.get("identity_conflict")]
        item = dict(item, symbols=sorted({r["ticker"] for r in hits}))
    aliases = listing_groups(hits)
    subjects = set(aliases.values())
    instrument_id = subjects.pop() if len(subjects) == 1 else None
    issuer_cik = source.cik if source.kind in {"filing","issuer"} else item.get("cik")
    title, excerpt = item["title"], item["text"]
    if ownership and issuer_cik and title != excerpt:
        excerpt = title + "\n" + excerpt
    public_feed = source.kind in {"filing","macro","calendar","regulation","edgar"} or source.id in monitor_feeds.SOURCES
    retain = public_feed and bool(db.execute("PRAGMA database_list").fetchone()[2])
    evidence_url = url if source.id == "nyfed_schedule" else source.url
    capture = evidence.capture(db, source_url=evidence_url, title=title, raw=raw,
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
            if source.id == "bls_series" and prior:
                lane, admission_reason = "batch","series_revision"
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
    alert_id = f"alert_{event_id}.{version}" if decision and source.policy.timeout_tier is not None else None
    report = None
    if alert_id:
        report = dict(alert_id=alert_id, event_id=event_id, version=version, headline=title, detail=excerpt,
                      timeout_tier=source.policy.timeout_tier,
                      impact=reason, why_it_matters=reason, affected=sorted({row["ticker"] for row in hits}),
                      uncertainty=uncertainty, previous_alert_id=prior["alert_id"] if prior else None,
                      evidence_status="publisher_report" if source.kind=="news" else "primary",
                      source=source.id, source_url=url, evidence_url=evidence_url, passage_ids=passages, issuer_cik=issuer_cik,
                      published_at=published, publication_date=item.get("publication_date"),
                      occurred_at=item.get("occurred_at"), observed_at=received_at)
        report.update(guide)
    db.execute("""INSERT INTO event_versions
        (event_id,version,source_id,external_id,digest,published_at,occurred_at,received_at,title,summary,url,kind,
         qualification,structured_facts,sequence,updated_at,lane,recovery,source_symbols,admission_reason,publication_date)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (event_id,version,source.id,external,digest,published,item.get("occurred_at"),received_at,title,
         excerpt,url,source.kind,"baseline" if baseline else "candidate",json.dumps(report,ensure_ascii=False) if report else None,
         item.get("sequence"),item.get("updated_at"),lane,recovery if lane in ("fast","batch") else None,
         json.dumps(item.get("symbols",[])),admission_reason,item.get("publication_date")))
    db.executemany("INSERT INTO event_evidence VALUES(?,?,?,?,?,?)", [(event_id,version,p,source.id,external,digest) for p in passages])
    if source.kind == "filing" and item.get("form") in ("10-Q", "10-K"):
        reviews.on_filing(db, issuer_cik, external, published, received_at, passages, event_id, version)
    return True


def recover_baseline(db, since, *, at=None):
    """Bridge a confirmed cutover gap without re-importing foreign keys or replaying stale alerts."""
    stamp = instant(at or now())
    start = instant(since)
    with write(db):
        first = db.execute("SELECT min(started_at) FROM service_windows").fetchone()[0]
        if not first or not _shift(first, -14*86400) <= start < first <= stamp:
            raise ValueError("Choose the last verified check within 14 days before this workspace's first check.")
        sources, listings = _sources(db)
        by_cik = defaultdict(set)
        for item in listings:
            if item.get("cik") and item.get("ticker") and not item.get("identity_conflict"):
                by_cik[item["cik"]].add(item["ticker"])
        restored = []
        group = None
        retrospective = {r["observation"]["event_id"] for r in continuity.release_checks(db,stamp)
                         if r["status"]=="retrospective" and r["observation"] and start<=r["scheduled_at"]<=first}
        for row in db.execute("""SELECT * FROM event_versions e WHERE qualification='baseline'
                AND kind IN ('macro','filing','issuer','halt') AND received_at<=? AND task_id IS NULL
                AND (published_at BETWEEN ? AND ? OR source_id='bls_series'
                     OR (kind='halt' AND occurred_at BETWEEN ? AND ?))
                AND NOT EXISTS (SELECT 1 FROM event_versions v WHERE v.event_id=e.event_id AND v.version<>e.version)
                ORDER BY received_at""", (stamp,start,first,start,first)).fetchall():
            source = sources.get(row["source_id"])
            if not source or source.policy.timeout_tier!=1:
                continue
            affected = []
            if source.kind in ("issuer","filing"):
                affected = sorted(by_cik[source.cik])
                if not affected:
                    continue
            if source.kind=="halt":
                if not row["occurred_at"] or not start<=row["occurred_at"]<=first:
                    continue
                symbol = row["external_id"].partition("|")[0]
                if not _decide(source,dict(symbol=symbol),listings):
                    continue
                affected = [symbol]
            if source.id=="bls_series" and row["event_id"] not in retrospective:
                continue
            event = edition(db,row["event_id"],row["version"])
            if not event["passage_ids"]:
                continue
            group = group or routing.recovery(db,stamp)
            facts = dict(alert_id=f"alert_{row['event_id']}.{row['version']}",event_id=row["event_id"],
                         version=row["version"],headline=row["title"],detail=row["summary"],timeout_tier=2,
                         affected=affected,source=source.id,source_url=row["url"],evidence_url=source.url,
                         issuer_cik=source.cik,passage_ids=event["passage_ids"],published_at=row["published_at"],
                         observed_at=row["received_at"],occurred_at=row["occurred_at"],restored_at=stamp,
                         impact="停机期间的正式披露在初始化后补查，可能改变当时的研究依据。",
                         uncertainty="事后补查。请核对期间、修订和此后变化，不作实时信号。")
            db.execute("""UPDATE event_versions SET lane='batch',qualification='candidate',
                       admission_reason='restored_baseline',recovery=?,structured_facts=?
                       WHERE event_id=? AND version=?""",
                       (group,agent_tasks.encoded(facts),row["event_id"],row["version"]))
            continuity.recovered(db,group,source.id,start,first,"历史快照仅证实已收录的披露，无法证明区间完整。")
            restored.append(dict(source=source.id,external_id=row["external_id"]))
        db.execute("""INSERT OR IGNORE INTO feed_gaps VALUES('workspace',?,?,
                   '上个工作区最后一次检查至本工作区首次检查。已核对存量硬事件，其他来源未证明完整。')""",
                   (start,first))
        return dict(start_at=start,end_at=first,restored=restored)


def tick(db, *, at=None, fetch=None, lane=None):
    stamp = instant(at or now())
    with write(db):
        continuity.pulse(db, stamp)
        reviews.expire(db, stamp)
        sources, listings = _sources(db)
        adapters = {key: (interval, read, apply) for key, interval, read, apply in watch_sources.sources(listings)}
        intervals = {key: source.interval for key, source in sources.items()}
        intervals.update({key: settings[0] for key, settings in adapters.items()})
        existing = {r["source_id"]: r["active"] for r in db.execute("SELECT source_id,active FROM feed_state")}
        for key in set(existing) - set(intervals):
            if existing[key]:
                db.execute("UPDATE feed_state SET active=0,lease=NULL,lease_until=NULL WHERE source_id=?", (key,))
        for key in set(intervals) - {key for key, active in existing.items() if active}:
            db.execute("""INSERT INTO feed_state(source_id,next_due) VALUES(?,?)
                          ON CONFLICT(source_id) DO UPDATE SET active=1,next_due=excluded.next_due,coverage='pending',
                          last_success=NULL,watermark=NULL,cursor=NULL,etag=NULL,last_modified=NULL,filing_hash=NULL,failures=0,detail=NULL""", (key, stamp))
        fast_ids = [key for key,interval in intervals.items() if interval<=90]
        if lane!="fast" and session_prices.KEY in adapters:
            session_prices.check_additions(db,stamp,listings)
        if lane!="fast" and funds.DIRECTORY_KEY in adapters:
            funds.prompt_directory(db,stamp,listings)
        row = db.execute("""SELECT * FROM feed_state WHERE active AND next_due<=?
            AND (? IS NULL OR (source_id IN (SELECT value FROM json_each(?)))=?)
            AND (source_id NOT GLOB 'finnhub_*' OR NOT EXISTS
                 (SELECT 1 FROM feed_state WHERE source_id GLOB 'finnhub_*' AND last_attempt>?))
            AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_due,source_id LIMIT 1""",
            (stamp,lane,json.dumps(fast_ids),lane=="fast",_shift(stamp,-1.1),stamp)).fetchone()
        if not row:
            return None
        key, token = row["source_id"], uid("poll")
        if key == "bls_series" and (resume := macro.reserve(db, stamp)):
            db.execute("""UPDATE feed_state SET next_due=?,coverage='degraded',detail='已到本机 BLS 查询上限'
                          WHERE source_id=?""", (resume,key))
            return key
        db.execute("UPDATE feed_state SET lease=?,lease_until=?,last_attempt=? WHERE source_id=?",
                   (token, _shift(stamp, 150), stamp, key))
    try:
        last = row["watermark"] or row["last_success"]
        first_gap = None
        if key not in adapters and not last and row["failures"]:
            # Anchor at this activation's first failed check, even for an existing
            # installation where gap_at was overwritten on every retry.
            first = db.execute("""SELECT attempted_at FROM feed_checks WHERE source_id=?
                    ORDER BY finished_at DESC,id DESC LIMIT 1 OFFSET ?""", (key,row["failures"]-1)).fetchone()
            first_gap = first[0] if first else row["gap_at"]
        state = dict(row) | {"poll_at":stamp,"watermark":last or first_gap}
        packet = adapters[key][1](db) if key in adapters else (fetch or monitor_feeds.fetch)(sources[key], state)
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
                result = adapters[key][2](db, packet)
                if key==session_prices.KEY:
                    observed,missing = result
                    watermark = packet["close_at"]
                    if missing:
                        coverage,detail = "partial",f"{missing} 只证券缺少相邻交易日记录。"
                    if row["watermark"] and row["watermark"][:10]<str(packet["days"][0]):
                        db.execute("INSERT OR IGNORE INTO feed_gaps VALUES(?,?,?,?)",
                                   (key,row["watermark"],watermark,"收盘样本有中断，仅核对最新相邻交易日。"))
                elif key.startswith(funds.PREFIX):
                    observed,detail = result
                    interval = packet["interval"]
                    if detail:
                        coverage = "partial"
                elif row["last_success"] and row["last_success"]<_shift(stamp,-max(300,3*interval)):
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
                # Planned entitlement delay is not an outage.
                variable = key=="bls_series" or sources[key].kind in ("filing","edgar")
                missed_window = (row["next_due"] < _shift(stamp,-300) or row["failures"]) if variable else (
                    row["last_success"] and row["last_success"] < _shift(stamp,-max(300,3*interval)))
                offline = bool(first_gap or (row["last_success"] and missed_window))
                continuing = json.loads(row["cursor"]) if row["cursor"] else {}
                group = continuing.get("recovery")
                if offline or group:
                    group = routing.recovery(db,received)
                window_ok = packet.get("window_verified") or sources[key].kind == "halt"
                if sources[key].kind == "filing" and status == 200 and offline:
                    recent = json.loads(packet["raw"])["filings"]["recent"]
                    dates = recent.get("filingDate",[])
                    window_ok = bool(dates and min(dates)<=state["watermark"][:10])
                gap = packet.get("gap") or ("Source has no verified historical window." if offline and not window_ok else None)
                if gap:
                    db.execute("INSERT OR IGNORE INTO feed_gaps VALUES(?,?,?,?)",(key,state["watermark"] or stamp,stamp,gap))
                if group:
                    continuity.recovered(db, group, key, state["watermark"] or stamp, stamp, gap)
                body = evidence.SourceBody(packet["raw"]) if packet["items"] else None
                if key=="fed_calendar" and status==200:
                    macro.record_meetings(db,packet["items"],received)
                for item in packet["items"]:
                    if key=="fed_calendar":
                        # A later link to the statement corroborates the Fed feed, not a revised meeting date.
                        item = {k:v for k,v in item.items() if k!="statement"}
                    event_time = item.get("updated_at") or item.get("published_at")
                    if sources[key].kind=="halt":
                        event_time = item.get("occurred_at")
                    at_source = instant(event_time) if event_time else None
                    fresh = at_source and _shift(received,-120) <= at_source <= received
                    missed = first_gap and at_source and first_gap <= at_source <= received
                    new_baseline = last is None and not (fresh or missed)
                    if key == "bls_series" and not new_baseline:
                        # A temporarily missing pair gets its own baseline, never a false release.
                        new_baseline = not db.execute("""SELECT 1 FROM event_versions
                            WHERE source_id=? AND external_id GLOB ? LIMIT 1""",
                            (key, item["indicator"]+":*")).fetchone()
                    observed += record(db, sources[key], item, body, received, listings,
                                       baseline=new_baseline, recovery=None if fresh else group)
                if sources[key].kind=="filing" and status==200 and packet.get("raw") and (
                        body or packet.get("filing_hash")!=row["filing_hash"] or db.execute(
                        "SELECT 1 FROM study_activity WHERE issuer_cik=? AND issue IS NOT NULL",
                        (sources[key].cik,)).fetchone()):
                    observations.index(db,sources[key],body or evidence.SourceBody(packet["raw"]),received)
                etag, modified = packet.get("etag"), packet.get("last_modified")
                watermark = packet.get("watermark",stamp)
                lag = packet.get("provider_delay",0)
                if lag:
                    coverage,detail = "delayed",f"News account window ends {lag} seconds before polling."
                if packet.get("partial"):
                    coverage,detail = "partial",packet["partial"]
                following = packet.get("cursor")
                if following:
                    cursor = json.dumps({**following,"recovery":group})
                    interval = 60 if sources[key].kind=="halt" else 1
                elif sources[key].kind=="halt" and watermark<stamp and group:
                    cursor = json.dumps({"recovery":group})
                if sources[key].kind=="halt" and packet.get("window_verified"):
                    etag, modified = None,None
            due = macro.next_poll(finished) if key=="bls_series" else _shift(finished, interval)
            if key==session_prices.KEY:
                due = packet["due"]
            filing_hash = None
            if key in sources and sources[key].kind in ("filing","edgar"):
                due = monitor_feeds.sec_due(finished)
                filing_hash = packet.get("filing_hash") if status==200 else row["filing_hash"]
            db.execute("""UPDATE feed_state SET coverage=?,detail=?,last_success=?,next_due=?,failures=0,
                etag=?,last_modified=?,watermark=?,cursor=?,provider_delay=?,filing_hash=?,lease=NULL,lease_until=NULL WHERE source_id=?""",
                (coverage,detail,finished, due, etag, modified, watermark, cursor, lag, filing_hash, key))
            db.execute("INSERT INTO feed_checks(source_id,attempted_at,finished_at,result,observed) VALUES(?,?,?,?,?)",
                       (key, stamp, finished, coverage, observed))
            if key==session_prices.KEY:
                session_prices.recheck(db,finished)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError,
            OSError, EOFError, zlib.error, sqlite3.Error, http.client.HTTPException) as exc:
        finished = instant(at or now())
        # The only messages exposed by the scheduler are known public feed errors.
        message = str(exc)[:180] if isinstance(exc, ValueError) and key in sources else type(exc).__name__
        delay = min(21600, 60 * 2 ** min(9, row["failures"]))
        if key==session_prices.KEY or key.startswith(funds.PREFIX):
            delay = min(21600,1800 * 2 ** min(row["failures"],4))
        due = macro.next_poll(finished, failed=True) if key=="bls_series" else _shift(finished, delay)
        with write(db):
            changed = db.execute("""UPDATE feed_state SET coverage='degraded',detail=?,gap_at=?,failures=failures+1,
                next_due=?,lease=NULL,lease_until=NULL WHERE source_id=? AND lease=?""",
                (message, finished, due, key, token)).rowcount
            if changed:
                if row["failures"] == 2 and not key.startswith(funds.PREFIX):
                    routing.health_alert(db,key,finished)
                db.execute("INSERT INTO feed_checks(source_id,attempted_at,finished_at,result) VALUES(?,?,?,'degraded')",
                           (key, stamp, finished))
    return key


def _worker(path, stop, lane, action, *, once=False, interval=None):
    """Reconnect a failed loop independently, even if the first connection failed."""
    backoff = 2
    while not stop.is_set():
        try:
            with closing(connect(path)) as conn:
                next_check = 0
                while not stop.is_set():
                    active = action(conn)
                    if once:
                        return
                    if time.monotonic()>=next_check:
                        continuity.progress(conn,lane,now())
                        next_check = time.monotonic()+30
                    backoff = 2
                    stop.wait(interval or (0.25 if active else 2))
        except Exception:
            logging.getLogger(__name__).exception("Scheduler loop %s will reconnect",lane)
            stop.wait(backoff)
            backoff = min(30,backoff*2)


def _reference(db):
    from . import fundamentals
    return tick(db,lane="reference") or fundamentals.refresh(db)


def _prepare(conn):
    with write(conn):
        stamp = now()
        continuity.channel(conn,"stopped",stamp)
        continuity.start_lanes(conn,stamp)
    try:
        with write(conn):
            universe.reconcile_directory(conn)
            session_prices.recheck(conn,stamp)
    except ValueError:
        logging.getLogger(__name__).exception("Directory reconciliation deferred until the next refresh")


def run_foreground(path, stop):
    """Under a single process lock, network callbacks run independently from slow feed requests."""
    from . import paper_prices
    _worker(path,stop,"initialization",_prepare,once=True)
    if stop.is_set():
        return
    screen = partial(news_screen.run,directory=Path(path).parent / "models" / news_screen.MODEL,stop=stop)
    loops = [
        ("sender",assistant_events.tick,{}),
        ("router",routing.maintain,{}),
        ("reference",_reference,{}),
        ("observations",partial(paper_prices.check,stop=stop),dict(interval=300)),
        ("news-screen",screen,dict(once=True)),
    ]
    workers = []
    try:
        for name,action,options in loops:
            thread = threading.Thread(target=_worker,args=(path,stop,name,action),kwargs=options,name=name)
            thread.start()
            workers.append(thread)
        _worker(path,stop,"fast",partial(tick,lane="fast"))
    finally:
        stop.set()
        for thread in workers:
            thread.join()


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


def _intake(db, stamp):
    start = _shift(stamp, -86400)
    counts = dict(baseline=0, archive=0, fast=0, batch=0, unclassified=0)
    reasons = {}
    for lane, reason, count in db.execute("""SELECT CASE WHEN qualification='baseline' THEN 'baseline'
            ELSE coalesce(lane,'unclassified') END AS path,admission_reason,count(*)
            FROM event_versions WHERE received_at BETWEEN ? AND ? GROUP BY path,admission_reason""", (start,stamp)):
        counts[lane] = counts.get(lane,0) + count
        if lane == "archive":
            reasons[reason or "unknown"] = count
    waiting = dict(db.execute("""SELECT lane,count(*) FROM event_versions WHERE lane IN ('fast','batch')
                                 AND task_id IS NULL GROUP BY lane"""))
    return dict(received_from=start,total=sum(counts.values()),**counts,archive_reasons=reasons,not_queued=waiting)


def _worker_activity(db, stamp, calls):
    # agent_claims is a rolling budget, not a permanent presence log.
    last = db.execute("""SELECT max(claimed) FROM (
            SELECT max(claimed_at) AS claimed FROM agent_claims WHERE scope='public'
            UNION ALL SELECT max(first_claimed_at) FROM agent_tasks WHERE scope='public'
            UNION ALL SELECT ?)""",(calls.get("claim_task",{}).get("last_nonempty_at"),)).fetchone()[0]
    expired = db.execute("""SELECT count(*) FROM agent_tasks WHERE scope='public' AND state='expired'
                            AND coalesce(expired_at,deadline) BETWEEN ? AND ?""", (_shift(stamp,-3600),stamp)).fetchone()[0]
    ready = [dict(row) for row in db.execute("""SELECT lane,count(*) AS tasks,min(created_at) AS oldest,
                sum(attempts=0) AS unclaimed,
                min(deadline) AS next_deadline FROM agent_tasks WHERE scope='public' AND attempts<3 AND deadline>?
                AND ready_at<=? AND (state='ready' OR (state='leased' AND lease_until<=?)) GROUP BY lane""",
                (stamp,stamp,stamp))]
    wakes = dict(db.execute("""SELECT json_extract(o.payload,'$.lane'),max(d.accepted_at)
             FROM outbox o JOIN deliveries d ON o.id=d.event_id
             WHERE o.name='agent.requested' AND o.active=1 AND d.state='accepted' GROUP BY 1"""))
    for row in ready:
        row["remaining"] = agent_tasks.remaining(db,"public",row["lane"],stamp)
        row["lane_wake_accepted_at"] = wakes.get(row["lane"])
    state = db.execute("""SELECT count(*) FILTER (WHERE state='ready' AND ready_at>? AND attempts<3) AS retrying,
             count(*) FILTER (WHERE state='leased' AND lease_until>?) AS in_progress,
             count(*) FILTER (WHERE deadline<=?) AS overdue
             FROM agent_tasks WHERE scope='public' AND state IN ('ready','leased')""",(stamp,stamp,stamp)).fetchone()
    decisions = db.execute("""SELECT count(*) AS findings,count(*) FILTER (WHERE tier=3) AS silent
            FROM analysis_reports WHERE kind='analysis' AND created_at BETWEEN ? AND ?
            AND json_extract(body,'$.evidence_status')='assistant_analysis'""",(_shift(stamp,-86400),stamp)).fetchone()
    return dict(last_claim=last,expired_last_hour=expired,ready=ready,batch_budget=agent_tasks.batch_budget(),
                decisions_24h=dict(decisions),**state)


def coverage(db):
    stamp = now()
    lease_floor = _shift(stamp,-150)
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
        source.pop("filing_hash")
        source["replaying"] = bool(source.pop("cursor"))
        source["overdue"] = source["next_due"] < lease_floor
    gaps = [{"source_id": r["source_id"], "detail": r["detail"] or r["coverage"]} for r in sources if r["coverage"] != "ok"]
    gaps.extend({"source_id":r["source_id"],"detail":"检查已逾期，请核查采集调度与来源积压。"}
                for r in sources if r["overdue"])
    plan, listings = source_plan(db)
    labels = {funds.DIRECTORY_KEY:"SEC 基金目录",session_prices.KEY:"美国市场隔夜收盘",
              "bls_calendar":"BLS 公告日程","bls_latest":"BLS 最新公告","bls_series":"BLS 经济数据",
              "nyfed_schedule":"纽约联储经济日程","nasdaq-listings":"美国上市证券目录","sec-directory":"SEC 发行人目录"}
    issuers = defaultdict(set)
    for row in listings:
        if funds.eligible(row):
            labels[funds.key(row)] = row["ticker"]+" · 基金披露"
        if row.get("cik") and row.get("ticker"):
            issuers["sec:"+row["cik"]].add(row["ticker"])
    labels.update({key:" / ".join(sorted(names))+" · 公司披露" for key,names in issuers.items()})
    for source in sources:
        source["label"] = labels.get(source["source_id"],source["source_id"])
    healthy = {row["source_id"] for row in sources if row["coverage"] == "ok" and not row["overdue"]}
    for pack in plan.packs:
        pack["healthy_count"] = len(healthy.intersection(pack["sources"]))
    gaps.extend(plan.gaps)
    gaps.extend(dict(row) for row in db.execute("SELECT * FROM feed_gaps ORDER BY end_at DESC LIMIT 100"))
    for gap in gaps:
        if gap["source_id"] in labels:
            gap["label"] = labels[gap["source_id"]]
    queue = [dict(r) for r in db.execute("""SELECT lane,state,count(*) AS tasks,min(created_at) AS oldest
               FROM agent_tasks WHERE scope='public' GROUP BY lane,state""")]
    calls = {op:dict(last_at=at,last_nonempty_at=hit,age_seconds=int(
                (datetime.fromisoformat(stamp)-datetime.fromisoformat(at)).total_seconds()))
             for op,at,hit in db.execute("SELECT * FROM assistant_activity WHERE operation NOT LIKE 'report_view:%'")}
    due = db.execute("""SELECT min(due_at) FROM analysis_reports WHERE delivered IS NULL AND recovery IS NULL
                        AND tier=2 AND due_at IS NOT NULL""").fetchone()[0]
    return {"sources":sources,"source_packs":plan.packs,"gaps":gaps,"worker":queue,
            "pending_digest_at":due,"continuity":continuity.summary(db,stamp),"news_screen":news_screen.summary(db,stamp),
            "worker_activity":_worker_activity(db,stamp,calls),"assistant_activity":calls,
            "intake":_intake(db,stamp),"latency":routing.latency(db,stamp),**assistant_events.summary(db)}


def dashboard(db, *, before=None, pending_only=False):
    desk = coverage(db)
    return {**desk, **assistant_events.status(db,health=desk,before=before,pending_only=pending_only)}

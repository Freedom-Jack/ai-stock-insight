"""Foreground checks of watchlist sources and operator-selected schedules."""

import json
import logging
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta

from . import events, evidence, issuer_news, market_statements, providers, sec_directory, sources_calendar, supplier, universe
from .db import connect, instant, is_fixture, now, uid, write

SCHEMA = """
CREATE TABLE monitor_schedules(
    id INTEGER PRIMARY KEY, instrument_id TEXT NOT NULL REFERENCES instruments, provider TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), interval_minutes INTEGER NOT NULL,
    start_at TEXT NOT NULL, expand_from TEXT NOT NULL, superseded_at TEXT,
    commit_seq INTEGER NOT NULL REFERENCES commits
);
CREATE UNIQUE INDEX monitor_current ON monitor_schedules(instrument_id,provider) WHERE superseded_at IS NULL;
CREATE TABLE monitor_occurrences(
    id TEXT PRIMARY KEY, schedule_id INTEGER NOT NULL REFERENCES monitor_schedules, scheduled_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('scheduled','catch_up')), slot_count INTEGER NOT NULL DEFAULT 1,
    last_slot TEXT, recovery_group TEXT, status TEXT NOT NULL CHECK(status IN ('pending','running','completed','failed','missed','cancelled')),
    started_at TEXT, finished_at TEXT, lease_until TEXT, detail TEXT, source_status TEXT,
    source_check_id TEXT REFERENCES source_checks, document_id TEXT REFERENCES documents, cached INTEGER,
    UNIQUE(schedule_id,scheduled_at,kind)
);
CREATE INDEX monitor_due ON monitor_occurrences(status,scheduled_at);
CREATE UNIQUE INDEX monitor_one_running ON monitor_occurrences(status) WHERE status='running';
CREATE TABLE monitor_plans(
    id TEXT PRIMARY KEY, instrument_id TEXT NOT NULL REFERENCES instruments, title TEXT NOT NULL,
    scheduled_day TEXT NOT NULL, relevance TEXT NOT NULL, created_at TEXT NOT NULL,
    commit_seq INTEGER NOT NULL REFERENCES commits, UNIQUE(instrument_id,title,scheduled_day,relevance)
);
"""

HORIZON = timedelta(days=14)
DISPATCH_GRACE = timedelta(minutes=10)
LEASE = timedelta(minutes=3)
INTERVALS = (60, 240, 720, 1440, 10080)


def intervals(provider):
    return (market_statements.INTERVAL_MINUTES, *INTERVALS) if provider in market_statements.ROUTES else INTERVALS


def _stamp(value, delta=timedelta()):
    return instant((datetime.fromisoformat(value) + delta).isoformat())


def _expand(db, schedule, stamp):
    """Keep fourteen days ahead; preserve long absences as counted, exact cadence ranges."""
    step = timedelta(minutes=schedule["interval_minutes"])
    next_slot = datetime.fromisoformat(schedule["expand_from"])
    clock = datetime.fromisoformat(stamp)
    cutoff = clock - DISPATCH_GRACE
    if next_slot < cutoff:
        count = (cutoff - next_slot - timedelta(microseconds=1)) // step + 1
        last = next_slot + (count - 1) * step
        db.execute(
            """INSERT INTO monitor_occurrences(id,schedule_id,scheduled_at,last_slot,slot_count,kind,status,finished_at,detail)
               VALUES(?,?,?,?,?,'scheduled','missed',?,'Foreground scheduler was unavailable at dispatch time.')""",
            (
                uid("occ"),
                schedule["id"],
                instant(next_slot.isoformat()),
                instant(last.isoformat()),
                count,
                stamp,
            ),
        )
        next_slot += count * step
    slots = []
    while next_slot <= clock + HORIZON:
        slots.append((uid("occ"), schedule["id"], instant(next_slot.isoformat())))
        next_slot += step
    db.executemany(
        """INSERT INTO monitor_occurrences(id,schedule_id,scheduled_at,kind,status)
           VALUES(?,?,?,'scheduled','pending')""",
        slots,
    )
    db.execute(
        "UPDATE monitor_schedules SET expand_from=? WHERE id=?",
        (instant(next_slot.isoformat()), schedule["id"]),
    )


def _age(db, schedule, stamp, *, catch_up):
    db.execute(
        """UPDATE monitor_occurrences SET status='missed',finished_at=?,detail='Foreground check missed its dispatch window.'
           WHERE schedule_id=? AND status='pending' AND kind='scheduled' AND scheduled_at<?""",
        (stamp, schedule["id"], _stamp(stamp, -DISPATCH_GRACE)),
    )
    if not catch_up:
        return
    if not db.execute(
        "SELECT 1 FROM monitor_occurrences WHERE schedule_id=? AND status='missed' AND recovery_group IS NULL LIMIT 1",
        (schedule["id"],),
    ).fetchone():
        return
    # A due scheduled check can catch up the same source. An existing pending
    # catch-up can absorb another interruption; original misses remain visible.
    due = db.execute(
        """SELECT id FROM monitor_occurrences WHERE schedule_id=? AND status='pending' AND scheduled_at<=?
           ORDER BY scheduled_at LIMIT 1""",
        (schedule["id"], stamp),
    ).fetchone()
    recovery = due[0] if due else uid("occ")
    if not due:
        db.execute(
            "INSERT INTO monitor_occurrences(id,schedule_id,scheduled_at,kind,status) VALUES(?,?,?,'catch_up','pending')",
            (recovery, schedule["id"], stamp),
        )
    db.execute(
        "UPDATE monitor_occurrences SET recovery_group=? WHERE schedule_id=? AND status='missed' AND recovery_group IS NULL",
        (recovery, schedule["id"]),
    )


_ANY_SCHEDULE = object()


def configure(db, instrument_id, provider, interval_minutes, enabled, *, at=None, expected_id=_ANY_SCHEDULE, goal_managed=False):
    if (
        provider not in sources_calendar.ROUTE_LABELS
        or type(enabled) is not bool
        or type(goal_managed) is not bool
        or interval_minutes not in intervals(provider)
    ):
        raise ValueError("Choose a named source and supported interval.")
    stamp = instant(at or now())
    with write(db) as seq:
        listing = universe.instrument(db, instrument_id, active=enabled)
        if enabled and not is_fixture(db) and not sources_calendar.eligible(listing, provider):
            raise ValueError("Choose a resolved issuer with this source route.")
        old = db.execute(
            "SELECT * FROM monitor_schedules WHERE instrument_id=? AND provider=? AND superseded_at IS NULL",
            (instrument_id, provider),
        ).fetchone()
        if expected_id is not _ANY_SCHEDULE and expected_id != (old["id"] if old else None):
            raise ValueError("The active source schedule changed.")
        if old:
            managed=bool(db.execute("SELECT 1 FROM goal_auto_sources WHERE schedule_id=?", (old["id"],)).fetchone())
            if goal_managed and not managed:
                raise ValueError("This source schedule belongs to the operator.")
            if (old["interval_minutes"], bool(old["enabled"])) == (
                interval_minutes,
                enabled,
            ) and managed==goal_managed:
                return old["id"]
            if old["enabled"]:
                _expand(db, old, stamp)
                _age(db, old, stamp, catch_up=False)
                db.execute(
                    """UPDATE monitor_occurrences SET status='cancelled',finished_at=?,detail='Schedule changed.'
                       WHERE schedule_id=? AND status='pending'""",
                    (stamp, old["id"]),
                )
            db.execute(
                "UPDATE monitor_schedules SET superseded_at=? WHERE id=?",
                (stamp, old["id"]),
            )
        version = db.execute(
            """INSERT INTO monitor_schedules(instrument_id,provider,interval_minutes,enabled,start_at,expand_from,commit_seq)
               VALUES(?,?,?,?,?,?,?)""",
            (
                instrument_id,
                provider,
                interval_minutes,
                int(enabled),
                stamp,
                stamp,
                seq,
            ),
        ).lastrowid
        if goal_managed:
            db.execute("INSERT INTO goal_auto_sources(schedule_id) VALUES(?)",(version,))
        if enabled:
            _expand(
                db,
                db.execute(
                    "SELECT * FROM monitor_schedules WHERE id=?", (version,)
                ).fetchone(),
                stamp,
            )
        return version


ACTIVE_SCHEDULES = f"""SELECT s.* FROM monitor_schedules s WHERE s.enabled AND s.superseded_at IS NULL
                      AND (s.instrument_id='{universe.MARKET_SUBJECT}' OR EXISTS(SELECT 1 FROM source_memberships m
                                 WHERE m.instrument_id=s.instrument_id AND m.status='active'))"""


def _due(db, stamp):
    return db.execute(
        f"""WITH active AS ({ACTIVE_SCHEDULES})
               SELECT EXISTS(SELECT 1 FROM monitor_occurrences o JOIN active s ON s.id=o.schedule_id
                             WHERE o.status='pending' AND o.scheduled_at<=?)
               OR EXISTS(SELECT 1 FROM monitor_occurrences WHERE status='running' AND lease_until<=?)
               OR EXISTS(SELECT 1 FROM active WHERE expand_from<=?)""",
        (stamp, stamp, _stamp(stamp, HORIZON - timedelta(days=1))),
    ).fetchone()[0]


def _claim(db, stamp):
    if not _due(db, stamp):
        return None
    with write(db):
        db.execute(
            """UPDATE monitor_occurrences SET status='failed', finished_at=?, detail='Foreground check interrupted; source outcome unconfirmed.'
               WHERE status='running' AND lease_until<=?""",
            (stamp, stamp),
        )
        for schedule in db.execute(ACTIVE_SCHEDULES):
            if schedule["expand_from"] <= _stamp(stamp, HORIZON - timedelta(days=1)):
                _expand(db, schedule, stamp)
            _age(db, schedule, stamp, catch_up=True)
        if db.execute(
            "SELECT 1 FROM monitor_occurrences WHERE status='running'"
        ).fetchone():
            return None
        occurrence = db.execute(
            f"""SELECT o.id,s.instrument_id,s.provider,a.schedule_id AS managed
               FROM monitor_occurrences o JOIN ({ACTIVE_SCHEDULES}) s ON s.id=o.schedule_id
               LEFT JOIN goal_auto_sources a ON a.schedule_id=s.id
               WHERE o.status='pending' AND o.scheduled_at<=?
               ORDER BY o.scheduled_at,o.id LIMIT 1""",
            (stamp,),
        ).fetchone()
        if occurrence:
            if occurrence["managed"]:
                from . import goals
                item = universe.instrument(db, occurrence["instrument_id"])
                recommended = sources_calendar.recommended(item, fixture=is_fixture(db))
                if (occurrence["provider"] not in recommended
                        and (item["id"], occurrence["provider"]) not in goals.desired_sources(db, goals.active(db))):
                    db.execute("""UPDATE monitor_occurrences SET status='cancelled',finished_at=?,detail='Watchlist source coverage changed.'
                                  WHERE id=?""",(stamp,occurrence["id"]))
                    return None
            db.execute(
                "UPDATE monitor_occurrences SET status='running',started_at=?,lease_until=? WHERE id=?",
                (stamp, _stamp(stamp, LEASE), occurrence["id"]),
            )
        return occurrence


def _capture(db, listing, provider):
    if not is_fixture(db):
        return evidence.capture_public(db, listing, provider=provider)
    rows = evidence.search(
        db, listing["id"], fixture=True, origin=provider if provider in sources_calendar.ROUTES or provider=="sec_filing" else None
    )
    return {
        "status": "ok" if rows else "unavailable",
        "document_id": rows[0]["document_id"] if rows else None,
        "message": "Read saved synthetic passages."
        if rows
        else "No synthetic observations for this listing.",
    }


def _observe(db, listing, provider, doc_id, *, checked_at=None):
    """Record only explicit occurred dates supplied by these known source adapters."""
    if provider in ("sec_index","sec_operating","cma_cases","amd_ir"):
        return  # Accessions were published atomically with the successful source receipt.
    if provider == "issuer_news":
        issuer_news.observe(db, listing["id"], doc_id)
        return
    if provider in sources_calendar.PROJECTED_ROUTES:
        sources_calendar.observe(db, listing["id"], provider, doc_id, checked_at=checked_at)
        return
    rows = db.execute(
        """SELECT p.id,p.text,p.financial,p.locator,d.origin,d.published_at,d.source_url FROM evidence_passages p
           JOIN documents d ON d.id=p.document_id WHERE d.id=? AND d.instrument_id=? ORDER BY p.locator,p.id""",
        (doc_id, listing["id"]),
    )
    groups = {}
    for row in rows:
        if row["origin"] == provider and provider == "sec_filing":
            kind, day, accession = "filed_disclosure", row["published_at"], None
        elif row["origin"] == provider and provider in ("issuer", "msft_release"):
            kind, day, accession = "earnings_release", row["published_at"], None
        elif row["origin"] == "sec" and provider == "sec":
            fact = json.loads(row["financial"] or "{}")
            kind, day, accession = (
                "financial_filing",
                fact.get("filed"),
                fact.get("accession"),
            )
            if not accession:
                continue
        else:
            continue
        if day:
            groups.setdefault((kind, day, accession, row["source_url"]), []).append(row)
    for (kind, day, accession, url), current in groups.items():
        previous = db.execute(
            """SELECT e.id,e.occurred_at,p.document_id FROM event_versions e
               JOIN evidence_passages p ON p.id=e.source_ref JOIN documents d ON d.id=p.document_id
               WHERE e.instrument_id=? AND e.kind=? AND e.state='occurred' AND d.origin=? AND d.source_url=?
                 AND json_extract(p.financial,'$.accession') IS ?
               ORDER BY e.commit_seq DESC LIMIT 1""",
            (listing["id"], kind, provider, url, accession),
        ).fetchone()
        if previous and previous["document_id"] == doc_id:
            continue
        changed = current
        if previous:
            older = db.execute(
                """SELECT text,financial,locator FROM evidence_passages WHERE document_id=?
                   AND json_extract(financial,'$.accession') IS ?""",
                (previous["document_id"], accession),
            )
            prior_values = {_event_value(provider, p) for p in older}
            changed = [p for p in current if _event_value(provider, p) not in prior_values]
            if not changed and previous["occurred_at"] == day:
                # The SEC projection rolls older quarters out of its bounded window.
                if provider == "sec" or prior_values == {_event_value(provider, p) for p in current}:
                    continue
        with write(db) as seq:
            latest = db.execute(
                """SELECT id FROM documents WHERE instrument_id=? AND origin=? AND source_url=?
                   ORDER BY commit_seq DESC LIMIT 1""", (listing["id"], provider, url),
            ).fetchone()
            if latest[0] != doc_id:
                continue
            # The release concerns its latest retained reporting period. Its earlier cells
            # remain available as comparison inputs, including a correction to a baseline.
            source = max(current, key=lambda p: json.loads(p["financial"] or "{}").get("period_end", ""))
            prior = previous["id"] if previous else None
            if prior is None and kind == "earnings_release":
                from . import methods
                prior = methods.prepared_release(db, listing, source["id"], day)
            events.append_event(
                db,
                listing["id"],
                kind=kind,
                state="occurred",
                source_ref=source["id"],
                precision="day",
                occurred_at=day,
                supersedes=prior,
                _commit_seq=seq,
            )


def _event_value(provider, passage):
    # A byte hash or XBRL array index may change while the cited financials stay identical.
    if passage["financial"]:
        return passage["financial"], passage["text"]
    locator = passage["locator"]
    if provider == "sec_filing":
        locator = json.loads(locator)["item"]
    return locator, passage["text"]


def _retry_check(db, occurrence, finished, result):
    schedule = db.execute(
        """SELECT s.id FROM monitor_schedules s JOIN monitor_occurrences o ON s.id=o.schedule_id
                            WHERE o.id=? AND s.enabled=1 AND s.superseded_at IS NULL""",
        (occurrence["id"],),
    ).fetchone()
    if not schedule:
        return
    previous = db.execute(
        "SELECT original_id,attempt FROM source_retries WHERE occurrence_id=?", (occurrence["id"],)
    ).fetchone()
    root, attempt = (previous[0], previous[1] + 1) if previous else (occurrence["id"], 1)
    if attempt > 2:
        return
    when = max(
        instant(result["retry_at"]) if result.get("retry_at") else _stamp(finished, timedelta(minutes=1)),
        _stamp(finished, timedelta(seconds=1)),
    )
    scheduled = db.execute(
        """SELECT min(scheduled_at) FROM monitor_occurrences WHERE schedule_id=?
                          AND status='pending' AND kind='scheduled'""",
        (schedule["id"],),
    ).fetchone()[0]
    if scheduled and scheduled <= when:
        return
    retry = uid("occ")
    created = db.execute(
        """INSERT INTO monitor_occurrences(id,schedule_id,scheduled_at,kind,status,detail)
                         VALUES(?,?,?,'catch_up','pending','Retry after source cooldown.') ON CONFLICT DO NOTHING""",
        (retry, schedule["id"], when),
    ).rowcount
    if created:
        db.execute("INSERT INTO source_retries VALUES(?,?,?)", (retry, root, attempt))


def tick(db, *, at=None, detail=False):
    from . import backup
    if backup.inspecting(db):
        return None
    stamp = instant(at or now())
    occurrence = _claim(db, stamp)
    if not occurrence:
        return None
    try:
        listing = universe.instrument(db, occurrence["instrument_id"])
        result = _capture(db, listing, occurrence["provider"])
        if result.get("status") == "ok" and result.get("document_id"):
            _observe(db, listing, occurrence["provider"], result["document_id"], checked_at=instant(at or now()))
    except (ValueError, OSError, sqlite3.Error):
        result = {
            "status": "unavailable",
            "message": "Listing or source check unavailable; see current membership and source status.",
        }
    finished = instant(at or now())
    state = "completed" if result["status"] == "ok" else "failed"
    with write(db):
        changed = db.execute(
            """UPDATE monitor_occurrences SET status=?,finished_at=?,detail=?,source_status=?,source_check_id=?,document_id=?,cached=?
               WHERE id=? AND status='running' AND lease_until>?""",
            (
                state,
                finished,
                result.get("message", ""),
                result["status"],
                result.get("receipt_id"),
                result.get("document_id"),
                int(bool(result.get("cached"))),
                occurrence["id"],
                finished,
            ),
        ).rowcount
        if changed and (result["status"] == "rate_limited" or result.get("retry_at")):
            _retry_check(db, occurrence, finished, result)
    if not changed:
        return None
    if detail:
        row = db.execute(
            """SELECT o.*,s.instrument_id,s.provider FROM monitor_occurrences o JOIN monitor_schedules s
                          ON s.id=o.schedule_id WHERE o.id=?""",
            (occurrence["id"],),
        ).fetchone()
        return dict(row)
    return state


def run_foreground(path, stop_event, *, independent_delivery=False):
    """Run bounded source, investigation and notification operations on the foreground owner's connection."""
    from . import agenda, assistant, assistant_events, backup, customer_research, delivery, forecast_review, forecast_sources, impact_watch, listing_directory, memory, proactive, question_sync, question_worker, server_profile

    with closing(connect(path)) as db:
        while not stop_event.is_set():
            if backup.inspecting(db):
                stop_event.wait(1)
                continue
            busy = False
            tasks = (delivery.tick, forecast_review.tick, question_worker.tick, assistant_events.tick) if assistant.profile(db)["replay_clock"] else (
                *((delivery.tick,) if not independent_delivery else ()), listing_directory.tick, sec_directory.tick, tick, supplier.tick, proactive.tick, assistant_events.tick,
                impact_watch.tick, customer_research.tick, forecast_review.tick, forecast_sources.tick, question_worker.tick, memory.tick, agenda.tick, question_sync.tick)
            for task in tasks:
                if stop_event.is_set():
                    break
                try:
                    busy = bool(task(db)) or busy
                except (OSError, sqlite3.Error, ValueError):
                    logging.getLogger(__name__).error("Foreground operation failed: %s.%s", task.__module__,task.__name__)
            server_profile.pulse(db)
            stop_event.wait(2 if busy else 10)


def _text(data, key, limit):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Complete the event fields within their limits.")
    return value.strip()


def action(db, action, data):
    if action == "monitor-relate":
        sources_calendar.compare_reports(
            db, data.get("left", ""), data.get("right", ""), data.get("judgment"), data.get("reason")
        )
    elif action == "monitor-supplier":
        if data.get("enabled") not in ("0", "1"):
            raise ValueError("Choose whether to run supplier checks.")
        supplier.set_enabled(db, data["enabled"] == "1")
    elif action == "monitor-supplier-review":
        supplier.review(db, data)
    elif action == "monitor-configure":
        if data.get("enabled") not in ("0", "1"):
            raise ValueError("Choose whether to enable the schedule.")
        configure(
            db,
            _text(data, "instrument_id", 96),
            _text(data, "provider", 16),
            int(_text(data, "interval_minutes", 5)),
            data["enabled"] == "1",
        )
    elif action == "monitor-event":
        day = _text(data, "day", 10)
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("Enter a calendar date.")
        listing_id = _text(data, "instrument_id", 96)
        title, relevance = _text(data, "title", 100), _text(data, "relevance", 350)
        with write(db) as seq:
            universe.instrument(db, listing_id)
            db.execute(
                """INSERT INTO monitor_plans VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(instrument_id,title,scheduled_day,relevance) DO NOTHING""",
                (uid("plan"), listing_id, title, day, relevance, now(), seq),
            )
    else:
        raise ValueError("Unknown monitoring action.")
    return "/monitor"


def dashboard(db, *, at=None):
    stamp = instant(at or now())

    def rows(sql, args=()):
        return [dict(row) for row in db.execute(sql, args)]

    schedules = rows(
        """SELECT s.*,i.ticker,i.raw_label,i.listing_exchange,a.schedule_id IS NOT NULL AS automatic,
           EXISTS(SELECT 1 FROM source_memberships m WHERE m.instrument_id=i.id AND m.status='active') AS active_listing
           FROM monitor_schedules s JOIN instruments i ON i.id=s.instrument_id
           LEFT JOIN goal_auto_sources a ON a.schedule_id=s.id WHERE s.superseded_at IS NULL
           ORDER BY i.raw_label,s.provider"""
    )
    next_checks = rows(
        f"""SELECT s.instrument_id,s.provider,i.ticker,i.raw_label,min(o.scheduled_at) AS scheduled_at FROM monitor_occurrences o
           JOIN ({ACTIVE_SCHEDULES}) s ON s.id=o.schedule_id JOIN instruments i ON i.id=s.instrument_id
           WHERE o.status='pending' GROUP BY s.id ORDER BY scheduled_at LIMIT 100"""
    )
    history = rows(
        """SELECT o.*, s.instrument_id,s.provider,i.ticker,i.raw_label,c.finished_at AS source_checked_at,
                 c.retry_at,d.title AS document_title,d.source_url FROM monitor_occurrences o
           JOIN monitor_schedules s ON s.id=o.schedule_id JOIN instruments i ON i.id=s.instrument_id
           LEFT JOIN source_checks c ON c.id=o.source_check_id LEFT JOIN documents d ON d.id=o.document_id
           WHERE o.status IN ('running','completed','failed','missed')
           ORDER BY coalesce(o.finished_at,o.started_at) DESC,o.scheduled_at DESC,o.id LIMIT 60"""
    )
    plans = rows(
        """SELECT p.id,p.instrument_id,i.ticker,i.raw_label,p.title,p.scheduled_day AS day,p.relevance,
           'operator plan' AS provenance FROM monitor_plans p JOIN instruments i ON i.id=p.instrument_id
           WHERE EXISTS(SELECT 1 FROM source_memberships m WHERE m.instrument_id=i.id AND m.status='active')
           ORDER BY p.scheduled_day DESC,p.id"""
    )
    sourced = f"""SELECT e.event_id AS id,e.id AS version_id,e.instrument_id,i.ticker,i.raw_label,
           CASE WHEN d.origin='issuer_news' THEN p.text WHEN r.title IS NOT NULL THEN r.title
                WHEN d.origin IN ('usgs_earthquake','tsmc_earthquake_disclosure') THEN d.title
                WHEN d.origin='supplier_operator_assessment' THEN 'TSMC operational assessment'
                ELSE e.kind END AS title,e.kind,e.state,
           e.scheduled_start,e.scheduled_end,e.occurred_at,e.precision,e.source_ref,d.title AS provenance,
           CASE WHEN r.provider IN ('cisa_news','openai_news') THEN r.subject
                WHEN d.origin IN ('issuer_news','cma_news') THEN json_extract(p.locator,'$.link') ELSE d.source_url END AS source_url,
           r.relevance AS source_relevance,e.source_timezone,d.version_hash,p.text AS excerpt,d.received_at FROM event_versions e
           JOIN instruments i ON i.id=e.instrument_id JOIN evidence_passages p ON p.id=e.source_ref
           JOIN documents d ON d.id=p.document_id LEFT JOIN calendar_reports r ON r.source_ref=e.source_ref WHERE NOT EXISTS(
               SELECT 1 FROM event_versions newer WHERE newer.event_id=e.event_id AND newer.commit_seq>e.commit_seq)
           AND (i.id='{universe.MARKET_SUBJECT}' OR EXISTS(SELECT 1 FROM source_memberships m WHERE m.instrument_id=i.id AND m.status='active'))"""
    upcoming = [p for p in plans if p["day"] >= stamp[:10]]
    upcoming.extend(
        rows(
            sourced
            + """ AND e.state IN ('confirmed','tentative','postponed') AND
            (e.scheduled_start IS NULL OR substr(coalesce(e.scheduled_end,e.scheduled_start),1,10)>=?)
            ORDER BY e.scheduled_start,e.event_id LIMIT 100""",
            (stamp[:10],),
        )
    )
    for observation in upcoming:
        if "day" not in observation:
            observation["day"] = observation["scheduled_start"]
            observation["relevance"] = observation["source_relevance"] or (
                f"Named source for {observation['ticker'] or observation['raw_label']}."
            )
    upcoming.sort(key=lambda v: (v["day"] is None, v["day"] or "", v["id"]))
    recent = rows(
        sourced
        + """ ORDER BY coalesce(e.occurred_at,e.scheduled_start,
                  CASE WHEN d.origin='usgs_earthquake' THEN d.received_at END,
                  '') DESC,e.commit_seq DESC LIMIT 60"""
    )
    active_listings = universe.active_instruments(db)
    fixture = is_fixture(db)
    sec_ready = bool(providers.sec_contact())
    directory = sec_directory.last_check(db)
    gaps = []
    for item in active_listings:
        reason = sec_directory.issuer_gap(item, sec_ready, directory) if not fixture else None
        if reason:
            gaps.append({"instrument_id": item["id"], "label": item["raw_label"], "reason": reason})
    publications = rows(
        """SELECT p.id,p.text,i.ticker,d.title FROM evidence_passages p JOIN documents d ON d.id=p.document_id
                      JOIN instruments i ON i.id=d.instrument_id WHERE d.fixture=? AND EXISTS(SELECT 1 FROM source_memberships m
                      WHERE m.instrument_id=i.id AND m.status='active') ORDER BY d.commit_seq DESC,p.locator LIMIT 100""",
        (fixture,),
    )
    return {
        "schedules": schedules,
        "next_checks": next_checks,
        "history": history,
        "upcoming": upcoming[:100],
        "events": recent,
        "past_plans": [p for p in plans if p["day"] < stamp[:10]][:30],
        "intervals": INTERVALS,
        "sec_ready": sec_ready,
        "issuer_gaps": gaps,
        "directory": dict(directory) if directory else None,
        "directory_url": sec_directory.URL,
        "route_labels": sources_calendar.ROUTE_LABELS,
        "reports": sources_calendar.coverage(db),
        "publications": publications,
        "supplier": None if fixture else supplier.dashboard(db, stamp),
        "comparisons": sources_calendar.report_comparisons(db),
        "routes": [
            {
                "id": k,
                "label": label,
                "intervals": intervals(k),
                "items": [i for i in active_listings if fixture or sources_calendar.eligible(i, k)],
            }
            for k, label in sources_calendar.ROUTE_LABELS.items()
        ],
    }

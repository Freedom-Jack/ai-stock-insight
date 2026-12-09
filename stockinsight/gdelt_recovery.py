"""Replay public GDELT minute inventories following a recorded coverage gap."""

import gzip
import io
import json
from datetime import datetime, timedelta

from . import monitor_alerts, monitor_feeds, monitor_market, providers
from .db import instant, now, write


SCHEMA = """
CREATE TABLE gdelt_archive_runs(start TEXT NOT NULL,finish TEXT NOT NULL,cursor TEXT NOT NULL,
    retry_at TEXT NOT NULL,files INTEGER NOT NULL DEFAULT 0,matched INTEGER NOT NULL DEFAULT 0,
    missing INTEGER NOT NULL DEFAULT 0,attempts INTEGER NOT NULL DEFAULT 0,last_error TEXT,PRIMARY KEY(start,finish));
CREATE TABLE gdelt_archive_missing(start TEXT NOT NULL,finish TEXT NOT NULL,minute TEXT NOT NULL,
    reason TEXT NOT NULL,PRIMARY KEY(start,finish,minute));
"""


def inventory(minute):
    key = datetime.fromisoformat(minute).strftime("%Y%m%d%H%M00")
    raw = providers._fetch("data.gdeltproject.org", "/gdeltv3/gal/" + key + ".gal.json.gz", limit=8_000_000)
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        data = stream.read(32_000_001)
    if len(data) > 32_000_000:
        raise ValueError("GDELT archive exceeds the parse limit.")
    items = []
    for line in data.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError("Invalid GDELT archive entry.")
        if any(value is not None and not isinstance(value, str)
               for value in (row.get("url"), row.get("title"), row.get("desc"))):
            continue
        url = monitor_feeds._public_link(row.get("url"))
        title = monitor_feeds._text(row.get("title"))
        if url and title:
            items.append(monitor_feeds._item(monitor_feeds.SOURCES["gdelt"], url, title, url=url,
                         summary=monitor_feeds._text(row.get("desc")), indexed_at=minute))
    return items


def tick(db, *, at=None, fetch=inventory):
    from . import monitor_stream
    stamp = instant(at or now())
    gap = db.execute("""SELECT from_at,to_at FROM feed_coverage_gaps g WHERE source_id='gdelt'
        AND NOT EXISTS(SELECT 1 FROM gdelt_archive_runs r WHERE r.start=g.from_at AND r.finish=g.to_at)
        ORDER BY from_at DESC LIMIT 1""").fetchone()
    if gap:
        first = datetime.fromisoformat(gap[0]).replace(second=0, microsecond=0)
        with write(db):
            db.execute("INSERT OR IGNORE INTO gdelt_archive_runs(start,finish,cursor,retry_at) VALUES(?,?,?,?)",
                       (*gap, instant(first.isoformat()), stamp))
    run = db.execute("""SELECT * FROM gdelt_archive_runs WHERE cursor<=finish AND retry_at<=?
                      ORDER BY start DESC LIMIT 1""", (stamp,)).fetchone()
    if not run:
        return
    minute = run["cursor"]
    owner = run["start"], run["finish"], minute
    available = monitor_stream._shift(minute, 3600)
    missing = None
    try:
        items = fetch(minute)
        scope = monitor_market.scope(db)
        items = monitor_alerts.verified_items(db, monitor_feeds.SOURCES["gdelt"], items, scope, stamp)
    except (ValueError, OSError, EOFError) as exc:
        if isinstance(exc, providers.SourceError) and exc.status == "unsupported" and available <= stamp:
            missing = "No public archive file for this minute (HTTP 404)."
        elif not isinstance(exc, providers.SourceError) and isinstance(exc, (ValueError, gzip.BadGzipFile, EOFError)) and run["attempts"] >= 2:
            missing = "Public archive could not be decoded after three attempts."
        elif isinstance(exc, providers.SourceError) and str(exc) == "Source exceeded the response size limit." and run["attempts"] >= 2:
            missing = "Public archive exceeds the supported compressed size."
        else:
            retry = max(monitor_stream._shift(stamp, 300), getattr(exc, "retry_at", None) or "")
            if isinstance(exc, providers.SourceError) and exc.status == "unsupported":
                retry = max(retry, available)
            with write(db):
                db.execute("""UPDATE gdelt_archive_runs SET retry_at=?,attempts=attempts+1,last_error=?
                    WHERE start=? AND finish=? AND cursor=?""", (retry, str(exc)[:200], *owner))
            return
        items = []
    with write(db):
        # Parallel resumes may read the same file. Only one owns its observations and advancement.
        changed = db.execute("""UPDATE gdelt_archive_runs SET cursor=?,retry_at=?,files=files+?,
            matched=matched+?,missing=missing+?,attempts=0,last_error=NULL WHERE start=? AND finish=? AND cursor=?""",
            (monitor_stream._shift(minute, 60), stamp, int(not missing), len(items), int(bool(missing)), *owner))
        if not changed.rowcount:
            return
        if missing:
            db.execute("INSERT INTO gdelt_archive_missing VALUES(?,?,?,?)", (*owner, missing))
        else:
            scope = monitor_market.scope(db)
            for item in items:
                if db.execute("SELECT 1 FROM feed_observations WHERE source_id='gdelt' AND external_id=?",
                              (item["external_id"],)).fetchone():
                    continue
                source_time = item.get("published_at") or minute
                current = monitor_stream._shift(stamp, -48 * 3600) <= source_time <= stamp
                decision = monitor_alerts.assess("gdelt", item, scope) if current else None
                monitor_stream.record(db, "gdelt", item, received_at=stamp, reason=decision[0] if decision else
                    "Recovered from the public GDELT minute archive.", attention="alert" if decision else "candidate",
                    qualification=decision)
    return True

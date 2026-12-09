"""Read models and explicit user choices for the desktop monitoring workspace."""

from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from . import impact_research, impact_watch, monitor, monitor_market, monitor_stream, priorities
from .db import instant, now, write


TABS = {"signals": "Signals", "leads": "Leads", "tracking": "Tracking", "archive": "Dismissed"}
VIEWS = {"activity", "calendar", "coverage", "disclosures"}


def url(tab, event=None, version=None, page=0):
    args = {"tab": tab}
    if page:
        args["page_index"] = page
    if event:
        args.update(event=event, version=version)
    return "/today?" + urlencode(args)


def preference(db, data):
    event_id, version = data.get("event_id", ""), int(data.get("version", "0"))
    command = data.get("choice")
    tab = data.get("tab", "signals")
    page = int(data.get("page", 0))
    if tab not in TABS or not 0 <= page <= 100000 or command not in {"follow", "unfollow", "dismiss", "restore"}:
        raise ValueError("Unknown monitoring choice.")
    with write(db):
        monitor_stream.edition(db, event_id, version)
        follow = command in {"follow", "unfollow"}
        key = ("monitor-follow:" + event_id if follow else f"monitor-dismiss:{event_id}:{version}")
        if command in {"unfollow", "restore"}:
            db.execute("DELETE FROM question_settings WHERE key=?", (key,))
        else:
            db.execute("INSERT OR IGNORE INTO question_settings(key,value) VALUES(?,?)", (key, str(version)))
    return url(tab, event_id, version, page) if command == "follow" else url(tab, page=page)


def event_feed(db, tab, event_id, version, page):
    if tab not in TABS or bool(event_id) != (version is not None) or not 0 <= page <= 100000:
        raise ValueError("Choose a valid event view and edition.")
    queue = """WITH candidates AS (
        SELECT e.*,o.source_id,o.received_at,o.payload, f.value AS followed,d.key IS NOT NULL AS dismissed,
               coalesce(e.version>CAST(f.value AS INTEGER),0) AS new_revision
        FROM feed_editions e JOIN feed_observations o ON o.id=e.observation_id
        LEFT JOIN question_settings f ON f.key='monitor-follow:'||e.event_id
        LEFT JOIN question_settings d ON d.key='monitor-dismiss:'||e.event_id||':'||e.version
        WHERE (d.key IS NOT NULL OR (e.attention IN ('alert','candidate') OR f.key IS NOT NULL)
          AND NOT EXISTS(SELECT 1 FROM feed_editions n WHERE n.event_id=e.event_id AND n.version>e.version))),
        queue AS (SELECT *, dismissed AS archive, NOT dismissed AND followed IS NOT NULL AS tracking,
          NOT dismissed AND (new_revision OR attention='alert' AND json_extract(payload,'$.kind')!='source_health') AS signals,
          NOT dismissed AND NOT new_revision AND attention='candidate' AS leads FROM candidates) """
    counts = dict(db.execute(queue + "SELECT count(*) FILTER (WHERE signals) signals, count(*) FILTER (WHERE leads) leads,"
                             "count(*) FILTER (WHERE tracking) tracking, count(*) FILTER (WHERE archive) archive FROM queue").fetchone())
    page = min(page, max(0, (counts[tab]-1)//40))
    listing = [monitor_stream._view(row) for row in db.execute(queue + f"SELECT * FROM queue WHERE {tab} "
               "ORDER BY received_at DESC,observation_id DESC LIMIT 40 OFFSET ?", (page*40,))]
    if not event_id and listing:
        event_id, version = listing[0]["event_id"], listing[0]["version"]
    detail = monitor_stream.edition(db, event_id, version) if event_id else None
    if detail:
        settings = dict(db.execute("SELECT key,value FROM question_settings WHERE key IN (?,?)",
                        ("monitor-follow:" + event_id, f"monitor-dismiss:{event_id}:{version}")))
        detail["followed"] = settings.get("monitor-follow:" + event_id)
        detail["dismissed"] = f"monitor-dismiss:{event_id}:{version}" in settings
        detail["relation"] = monitor_stream._listing_relation(detail["item"], monitor_market.scope(db))
        detail["preview"] = impact_research.preview(db, detail)
        detail["reports"] = [report for entry in impact_research.prior(db, event_id)
                             if (report := impact_research.read(db, entry["edition"]))["version"] == version]
    return dict(rows=listing, counts=counts, detail=detail, page=page, has_next=(page+1)*40<counts[tab])


def activity(db, stamp):
    # Twelve ten-minute intervals, oldest first. Empty intervals have zero height.
    end = datetime.fromisoformat(stamp)
    start = end - timedelta(hours=2)
    buckets = [0] * 12
    for row in db.execute("SELECT attempted_at FROM feed_checks WHERE attempted_at>? AND attempted_at<=?",
                          (instant(start.isoformat()), stamp)):
        index = int((datetime.fromisoformat(row[0]) - start).total_seconds() // 600)
        buckets[min(11, index)] += 1
    return buckets


def dashboard(db, tab, event_id, version, mode, pane, page):
    if mode not in VIEWS or pane not in {"auto", "list"}:
        raise ValueError("Unknown monitor view.")
    stream = monitor_stream.dashboard(db)
    personal = monitor.dashboard(db)
    reviews = priorities.dashboard(db)
    health = sorted(stream["health"], key=lambda h: (h["status"] in ("ok", "empty"), h["source_id"]))
    feed = event_feed(db, tab, event_id, version, page) if mode == "activity" else {}
    detail = feed.get("detail")
    if detail:
        sources = {detail["source_id"], "sec:" + str(detail["item"].get("cik", ""))}
        detail["coverage_gaps"] = [h for h in health if h["source_id"] in sources and h["status"] not in ("ok","empty")]
    buckets = activity(db, now())
    notices = []
    if mode == "activity" and tab == "signals" and not page:
        notices = [dict(r) for r in db.execute("""SELECT title, report_path FROM delivery_notices
            WHERE state!='expired' AND expires_at>? AND (notice_key GLOB 'monitor:ntfy:statement-*'
            OR report_path GLOB '/monitor/impact/edition_*') ORDER BY created_at DESC,rowid DESC LIMIT 5""", (now(),))]
    return dict(**feed, tabs=TABS, tab=tab, mode=mode, explicit=bool(event_id) and pane != "list", health=health,
                research_watches=impact_watch.tracked(db) if mode == "activity" and tab == "tracking" else [],
                impact_notices=notices,
                buckets=buckets, check_count=sum(buckets), check_peak=max(buckets) or 1,
                checked=sum(h["status"] in ("ok", "empty") for h in health),
                latest_check=max((h["last_attempt"] for h in health if h["last_attempt"]), default=None),
                calendar=stream["calendar"], upcoming=personal["upcoming"], disclosures=personal["events"],
                reviews=reviews["cards"], commitments=reviews["commitments"], event_url=url)


def latest_quarter(today=None):
    today = today or date.today()
    start = today.replace(month=((today.month - 1) // 3) * 3 + 1, day=1)
    return (start - timedelta(days=1)).isoformat()


def company_events(db, instrument):
    symbol = instrument.get("ticker")
    matches = [r for r in monitor_market.scope(db) if symbol and r["symbol"] == symbol]
    unique = len(matches) == 1 and matches[0]["id"] == instrument["id"] and matches[0]["verified_listing"]
    rows = db.execute(monitor_stream._EDITIONS + """
        WHERE (json_extract(o.payload,'$.cik')=? OR
            (json_extract(o.payload,'$.cik') IS NULL AND json_extract(o.payload,'$.symbol')=?))
        AND NOT EXISTS(SELECT 1 FROM feed_editions n WHERE n.event_id=e.event_id AND n.version>e.version)
        ORDER BY o.received_at DESC,e.observation_id DESC LIMIT 6""",
        (instrument.get("cik"), symbol if unique else None))
    return [monitor_stream._view(row) for row in rows]

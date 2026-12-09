"""Listing-scoped original disclosures and coverage from named, bounded sources."""

import json
import re
from datetime import date, datetime, time, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from . import providers, sec_directory, sources_calendar
from .db import instant, now, write


SCHEMA = """
CREATE TABLE disclosure_versions(
    instrument_id TEXT NOT NULL REFERENCES instruments, route TEXT NOT NULL, external_id TEXT NOT NULL,
    passage_id TEXT PRIMARY KEY REFERENCES evidence_passages, check_id TEXT NOT NULL REFERENCES source_checks,
    original_url TEXT NOT NULL, published TEXT NOT NULL, precision TEXT NOT NULL, form TEXT,
    title TEXT NOT NULL, first_seen TEXT NOT NULL
);
CREATE INDEX disclosure_identity ON disclosure_versions(instrument_id,route,external_id);
WITH saved AS (
    SELECT d.instrument_id,p.id,p.text,d.received_at,
           json_extract(p.locator,'$.link') AS url,json_extract(p.locator,'$.published_at') AS published,
           (SELECT c.id FROM source_checks c WHERE c.document_id=d.id AND c.status='ok'
            ORDER BY c.finished_at LIMIT 1) AS receipt
    FROM documents d JOIN evidence_passages p ON p.document_id=d.id
    WHERE d.origin='issuer_news' AND d.fixture=0 AND json_valid(p.locator)
), versions AS (
    SELECT *,lag(text) OVER w AS prior_title,lag(published) OVER w AS prior_date FROM saved
    WHERE receipt IS NOT NULL AND url IS NOT NULL AND published IS NOT NULL
    WINDOW w AS (PARTITION BY instrument_id,url ORDER BY received_at,id)
)
INSERT INTO disclosure_versions
SELECT instrument_id,'issuer_news',url,id,receipt,url,published,'instant',NULL,text,received_at
FROM versions WHERE prior_title IS NOT text OR prior_date IS NOT published;
"""

LATE_FORMS = {"NT 10-Q", "NT 10-K", "NT 10-Q/A", "NT 10-K/A"}
FORMS = {"8-K", "10-Q", "10-K", "8-K/A", "10-Q/A", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A", *LATE_FORMS}

WITNESSES = """
CREATE TABLE disclosure_witnesses(
    passage_id TEXT NOT NULL REFERENCES disclosure_versions(passage_id), observed_at TEXT NOT NULL,
    reference TEXT NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY(passage_id,observed_at,reference)
);
"""


def record_witness(db, listing, passage, observed, reference):
    stamp = instant(observed)
    reference = reference.strip()
    if not 1 <= len(reference) <= 400 or stamp > now():
        raise ValueError("Supply a dated observation and a reference for the independent check.")
    with write(db):
        if not db.execute("SELECT 1 FROM disclosure_versions WHERE instrument_id=? AND passage_id=?",
                          (listing,passage)).fetchone():
            raise ValueError("Select an original disclosure for this listing.")
        db.execute("INSERT OR IGNORE INTO disclosure_witnesses VALUES(?,?,?,?)", (passage,stamp,reference,now()))


def index_rows(raw, received, cik):
    body = json.loads(raw)
    if str(body["cik"]).zfill(10) != cik:
        raise ValueError("Unexpected SEC submissions issuer.")
    recent = body["filings"]["recent"]
    fields = ("form", "filingDate", "accessionNumber", "primaryDocument")
    count = len(recent["form"])
    for key in (*fields, "acceptanceDateTime", "items", "reportDate"):
        if key not in recent and key not in fields:
            continue
        if not isinstance(recent[key], list) or len(recent[key]) != count:
            raise ValueError("Incomplete SEC submissions columns.")
    seen = {}
    for index, form in enumerate(recent["form"]):
        if form not in FORMS:
            continue
        day, accession, primary = (recent[k][index] for k in fields[1:])
        if not (re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) and date.fromisoformat(day).isoformat() == day):
            raise ValueError("Invalid SEC accession or filing date.")
        if primary == accession + ".paper":
            continue  # EDGAR retains a paper-filing placeholder without an electronic primary document.
        if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,180}\.(?:html?|txt|xml)", primary, re.I):
            raise ValueError("Invalid SEC accession, filing date or primary document.")
        accepted = recent["acceptanceDateTime"][index] if "acceptanceDateTime" in recent else None
        published = instant(accepted) if accepted else day
        if published > received:
            continue
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{primary}"
        meta = {"accession": accession, "filing_date": day, "published": published,
                "precision": "instant" if accepted else "day", "form": form, "link": url,
                "items": recent["items"][index] if "items" in recent else ""}
        if "reportDate" in recent and re.fullmatch(r"\d{4}-\d{2}-\d{2}",recent["reportDate"][index] or ""):
            meta["report_period"]=recent["reportDate"][index]
        if accession in seen and seen[accession] != meta:
            raise ValueError("Conflicting entries for one SEC accession.")
        seen[accession] = meta
    return [(json.dumps(item, sort_keys=True), f"{item['form']} · {key}", received, None)
            for key, item in seen.items()]


def observe(db, listing, route, document, check, received):
    changes = 0
    for row in db.execute("SELECT id,locator,text FROM evidence_passages WHERE document_id=?", (document,)):
        meta = json.loads(row["locator"])
        external_id = meta.get("accession") or meta["link"]
        published = meta.get("published") or meta["published_at"]
        latest = db.execute("""SELECT * FROM disclosure_versions WHERE instrument_id=? AND route=? AND external_id=?
             ORDER BY rowid DESC LIMIT 1""", (listing, route, external_id)).fetchone()
        version = (meta["link"], published, meta.get("precision", "instant"), meta.get("form"), row["text"])
        if latest and version == tuple(latest[k] for k in ("original_url","published","precision","form","title")):
            continue
        changes += db.execute("INSERT OR IGNORE INTO disclosure_versions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                              (listing, route, external_id, row["id"], check, *version, received)).rowcount
    return changes


class _ExhibitLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.add(href)


def associate_release(db, listing, seq, stamp):
    """Link the issuer headline only when the filed primary document references its specific release."""
    from . import evidence, issuer_news
    if listing["cik"] != sources_calendar.NVIDIA:
        return
    pairs = db.execute("""SELECT f.passage_id AS filing,n.passage_id AS news,n.title,n.original_url,
            f.original_url AS primary_url,f.external_id,d.id AS primary_id FROM disclosure_versions f
            JOIN evidence_passages p ON p.id=f.passage_id
            JOIN documents d ON d.instrument_id=f.instrument_id AND d.source_url=f.original_url AND d.origin='sec_filing'
            JOIN disclosure_versions n ON n.instrument_id=f.instrument_id AND n.route='issuer_news'
            WHERE f.instrument_id=? AND f.route='sec_index' AND f.form='8-K'
            AND abs(julianday(substr(n.published,1,10))-julianday(json_extract(p.locator,'$.filing_date')))<=2
            AND NOT EXISTS(SELECT 1 FROM source_comparisons c WHERE c.judgment='same_account' AND
                c.left_ref=min(f.passage_id,n.passage_id) AND c.right_ref=max(f.passage_id,n.passage_id))""",
                       (listing["id"],))
    for pair in pairs:
        period = issuer_news._result_period({"kind":"issuer_announcement","origin":"issuer_news","supersedes":None,
                                            "text":pair["title"],"article_link":pair["original_url"]})
        if not period:
            continue
        year, quarter = period
        exhibit = urljoin(pair["primary_url"],f"q{quarter}fy{year[-2:]}pr.htm")
        links = _ExhibitLinks()
        try:
            links.feed(evidence.document_bytes(db,listing["id"],pair["primary_id"]).decode("utf-8-sig"))
        except (ValueError, OSError):
            continue
        if exhibit not in {urljoin(pair["primary_url"],href) for href in links.links}:
            continue
        left,right = sorted((pair["filing"],pair["news"]))
        reason = f"The filed 8-K links the issuer's FY{year} Q{quarter} press-release exhibit: {exhibit}"
        db.execute("""INSERT OR IGNORE INTO source_comparisons(instrument_id,left_ref,right_ref,judgment,reason,
                      observed_at,commit_seq) VALUES(?,?,?,'same_account',?,?,?)""",
                   (listing["id"],left,right,reason,stamp,seq))


def time_range(value, precision):
    if precision != "day":
        return value
    day = date.fromisoformat(value)
    zone = ZoneInfo("America/New_York")
    start = datetime.combine(day, time.min, zone)
    return f"[{instant(start.isoformat())}, {instant((start + timedelta(days=1)).isoformat())})"


GROUPS = (
    ("Regulatory and exchange disclosures", ("sec_index", "sec_filing", "sec", "sec_operating", "cma_cases"), "No separate exchange feed."),
    ("Company investor relations", ("issuer_news", "amd_ir", "msft_release", "msft_calendar", "msft_calendar_faq"),
     "No general IR feed for this issuer."),
    ("Independent news", (), "No independent newsroom feed registered."),
    ("Industry and supply chain", (), "No general industry feed registered."),
    ("Policy and calendars", ("fed_calendar", "bls_calendar", "cma_news"), "Only named releases are covered."),
)


def coverage(db, listing):
    key = listing["id"]
    groups = []
    for name, routes, gap in GROUPS:
        feeds = []
        for route in routes:
            schedule = db.execute("""SELECT s.*,
                  (SELECT min(scheduled_at) FROM monitor_occurrences WHERE schedule_id=s.id AND status='pending') AS due
                  FROM monitor_schedules s WHERE instrument_id=? AND provider=? AND superseded_at IS NULL""",
                                  (key, route)).fetchone()
            if not schedule and not sources_calendar.eligible(listing, route):
                continue
            last = db.execute("""SELECT status,detail,retry_at,finished_at FROM source_checks WHERE
                instrument_id=? AND provider=? ORDER BY commit_seq DESC LIMIT 1""", (key, route)).fetchone()
            success = db.execute("""SELECT max(finished_at) FROM source_checks WHERE instrument_id=?
                AND provider=? AND status='ok'""", (key, route)).fetchone()[0]
            feed = dict(schedule) if schedule else {}
            feed.update(label=sources_calendar.ROUTE_LABELS[route], route=route, success=success, check=last)
            if schedule and schedule["enabled"]:
                limit = datetime.fromisoformat(now()) - timedelta(minutes=schedule["interval_minutes"]+5)
                if not success:
                    feed["freshness"] = "Awaiting first successful check"
                elif datetime.fromisoformat(success) < limit:
                    feed["freshness"] = "Past the scheduled freshness window"
                else:
                    feed["freshness"] = "Checked within the scheduled window"
            if route.startswith("sec") and not providers.sec_contact():
                feed["gap"] = "SEC contact missing"
            feeds.append(feed)
        if name.startswith("Regulatory"):
            reason = sec_directory.issuer_gap(listing, bool(providers.sec_contact()), sec_directory.last_check(db))
            if reason:
                gap += " " + reason
        if name.startswith("Industry"):
            from . import supplier
            if listing["id"] in supplier._scope(db).get(listing["ticker"], []):
                state = supplier.dashboard(db, now())
                gap += " TSMC earthquake watch: " + ("enabled" if state["enabled"] else "disabled") + "."
                for channel in state["sources"]:
                    feeds.append({"label":channel["name"],"id":channel["name"],"enabled":state["enabled"],
                                  "success":channel["last_ok"], "due":channel["due_at"],
                                  "interval_minutes":supplier.INTERVALS[channel["name"]] / 60,
                                  "gap":channel["error"] or ""})
        if name.startswith("Company") and any(f["route"] in ("issuer_news","amd_ir") for f in feeds):
            gap = ("AMD official releases and identifiable originals from its acquisition archive."
                   if any(f["route"]=="amd_ir" for f in feeds) else "Coverage is limited to official releases in the publisher's rolling feed.")
        groups.append({"name": name, "feeds": feeds, "gap": gap})
    events = []
    witnesses = {}
    for w in db.execute("""SELECT w.* FROM disclosure_witnesses w JOIN disclosure_versions v USING(passage_id)
                        WHERE v.instrument_id=? ORDER BY w.observed_at,w.reference""", (key,)):
        witnesses.setdefault(w["passage_id"], []).append(dict(w))
    for row in db.execute("""SELECT v.*,coalesce(c.finished_at,v.first_seen) AS readable,d.version_hash,d.id AS document_id FROM disclosure_versions v
            JOIN source_checks c ON c.id=v.check_id JOIN evidence_passages p ON p.id=v.passage_id
            JOIN documents d ON d.id=p.document_id WHERE v.instrument_id=?
            ORDER BY v.published DESC,v.rowid DESC""", (key,)):
        observed = witnesses.get(row["passage_id"], [])
        for w in observed:
            w["seconds_to_readable"] = round((datetime.fromisoformat(row["readable"])
                                             - datetime.fromisoformat(w["observed_at"])).total_seconds(), 3)
        events.append({**dict(row), "published_range": time_range(row["published"], row["precision"]),
                       "witnesses":observed})
    history = db.execute("""SELECT s.provider,o.status,o.scheduled_at,o.finished_at,o.detail,o.cached,
          c.finished_at AS checked,c.retry_at FROM monitor_occurrences o JOIN monitor_schedules s ON s.id=o.schedule_id
          LEFT JOIN source_checks c ON c.id=o.source_check_id WHERE s.instrument_id=? AND
          o.status IN ('failed','missed','completed','running') ORDER BY o.scheduled_at DESC LIMIT 30""", (key,))
    return {"groups": groups, "events": events, "history": list(history),
            "relations": sources_calendar.report_comparisons(db, instrument_id=key)}

"""Follow an explicitly selected impact edition using incoming local evidence."""

import hashlib
import json
import re

from . import customer_filings, delivery, impact_legacy, impact_research as research, monitor_stream
from .db import instant, is_fixture, now, write


SCHEMA = """
ALTER TABLE feed_editions ADD COLUMN is_baseline INTEGER NOT NULL DEFAULT 0 CHECK(is_baseline IN (0,1));
CREATE INDEX impact_feed_observation ON feed_editions(observation_id);
CREATE TABLE impact_watches(
    topic TEXT PRIMARY KEY, active INTEGER NOT NULL CHECK(active IN (0,1)),
    baseline_edition TEXT NOT NULL REFERENCES question_editions(edition),
    edition TEXT NOT NULL REFERENCES question_editions(edition),
    checked_at TEXT NOT NULL, notice_id TEXT REFERENCES delivery_notices
);
CREATE TABLE impact_watch_pending(
    topic TEXT NOT NULL REFERENCES impact_watches, kind TEXT NOT NULL, ref TEXT NOT NULL,
    ready_at TEXT NOT NULL, PRIMARY KEY(topic,kind,ref)
);
CREATE INDEX impact_watch_ready ON impact_watch_pending(ready_at,topic);
CREATE TABLE impact_watch_seen(
    topic TEXT NOT NULL REFERENCES impact_watches, digest TEXT NOT NULL, PRIMARY KEY(topic,digest)
);
CREATE TABLE impact_watch_citations(
    topic TEXT NOT NULL REFERENCES impact_watches, publication TEXT NOT NULL, source_id TEXT NOT NULL,
    title TEXT NOT NULL, digest TEXT NOT NULL, edition TEXT NOT NULL REFERENCES question_editions(edition),
    PRIMARY KEY(topic,publication)
);
CREATE TRIGGER impact_watch_observation AFTER INSERT ON feed_editions WHEN NEW.is_baseline=0 BEGIN
    INSERT INTO impact_watch_pending
    SELECT w.topic,'feed',CAST(o.id AS TEXT),max(o.received_at,coalesce(NEW.created_at,o.received_at))
    FROM impact_watches w JOIN feed_observations o ON o.id=NEW.observation_id WHERE w.active=1
    AND json_extract(o.payload,'$.kind') NOT IN ('source_health','market_anomaly');
END;
CREATE TRIGGER impact_watch_passage AFTER INSERT ON evidence_passages BEGIN
    INSERT INTO impact_watch_pending
    SELECT w.topic,'passage',NEW.id,max(NEW.available_at,d.received_at) FROM impact_watches w
    JOIN documents d ON d.id=NEW.document_id WHERE w.active=1 AND d.source_url LIKE 'https://%';
END;
CREATE TRIGGER impact_watch_legacy_event AFTER INSERT ON event_versions BEGIN
    INSERT INTO impact_watch_pending SELECT topic,'event',NEW.id,c.committed_at FROM impact_watches
    JOIN commits c ON c.seq=NEW.commit_seq WHERE active=1 AND topic='legacy-'||NEW.event_id;
END;
"""

_BATCH = 32
_CORRECTION = re.compile(r"\b(?:correct(?:ion|ed)|withdraw(?:n|al)|retract(?:ion|ed)|cancel(?:led|ed|lation))\b", re.I)


def _topic(db, event_id):
    if event_id.startswith("legacy-"):
        row = db.execute("SELECT event_id FROM event_versions WHERE id=?", (event_id[7:],)).fetchone()
        if not row:
            raise ValueError("Unknown original event.")
        return "legacy-" + row[0]
    return event_id


def _digest(doc):
    # Reprints often have different titles, URLs and transport timestamps.
    value = doc.get("text") or doc["title"]
    return hashlib.sha256(" ".join(value.casefold().split()).encode()).hexdigest()


def status(db, edition, *, report=None):
    if report is None:
        report = research.read(db, edition)
    row = db.execute("SELECT * FROM impact_watches WHERE topic=?", (_topic(db, report["event_id"]),)).fetchone()
    return dict(row) if row else None


def tracked(db):
    return [dict(row) for row in db.execute("""SELECT w.*,e.title FROM impact_watches w
        JOIN question_editions e ON e.edition=w.edition WHERE w.active=1 ORDER BY w.checked_at DESC,w.topic""")]


def configure(db, edition, *, enabled=True, at=None):
    stamp = instant(at or now())
    with write(db):
        report = research.read(db, edition)
        if report["cutoff"] > stamp:
            raise ValueError("The selected research edition was unavailable at this cutoff.")
        topic = _topic(db, report["event_id"])
        row = db.execute("SELECT * FROM impact_watches WHERE topic=?", (topic,)).fetchone()
        if row and bool(row["active"]) == enabled:
            return dict(row)
        if enabled:
            db.execute("""INSERT INTO impact_watches VALUES(?,1,?,?,?,NULL)
                ON CONFLICT(topic) DO UPDATE SET active=1,baseline_edition=excluded.baseline_edition,
                edition=excluded.edition,checked_at=excluded.checked_at,notice_id=NULL""",
                (topic, edition, edition, stamp))
            _remember(db, topic, edition, report)
        elif row:
            db.execute("UPDATE impact_watches SET active=0 WHERE topic=?", (topic,))
            db.execute("DELETE FROM impact_watch_pending WHERE topic=?", (topic,))
            db.execute("DELETE FROM question_settings WHERE key=?", ("impact-issuer:" + topic,))
        return status(db, edition, report=report)


def _load(db, item, stamp):
    """Return the exact public passage, and identify updates to the watched trigger."""
    if item["kind"] == "feed":
        row = db.execute("""SELECT o.*,e.version FROM feed_observations o JOIN feed_editions e
            ON e.observation_id=o.id WHERE o.id=?""", (item["ref"],)).fetchone()
        if row:
            # An earlier, embargoed or late-committed version can become eligible
            # after its publisher has already issued another eligible correction.
            superseding = db.execute("""SELECT o.* FROM feed_editions e JOIN feed_observations o
                ON o.id=e.observation_id WHERE e.event_id=? AND e.version>? AND e.created_at<=?
                AND o.received_at<=? ORDER BY e.version DESC""", (row["event_id"], row["version"], stamp, stamp))
            if any(research._admit(research._observation(r), stamp) for r in superseding):
                return None
            return research._observation(row), row["event_id"], row["version"]
    elif item["kind"] == "event":
        try:
            seed = impact_legacy.seed(db, item["ref"], 1)
        except ValueError:
            return None
        return seed, "legacy-" + item["ref"], 1
    else:
        row = db.execute("""SELECT p.id,p.locator,p.text,d.source_url url,d.published_at,
            d.received_at,d.title,d.origin source,d.retention FROM evidence_passages p
            JOIN documents d ON d.id=p.document_id WHERE p.id=? AND d.fixture=?""",
            (item["ref"], is_fixture(db))).fetchone()
        if row:
            doc = dict(row)
            if doc["source"] in impact_legacy.HOSTS:
                try:
                    doc.update(impact_legacy.article(doc["source"], doc["locator"], doc["text"]))
                except (ValueError, TypeError, AttributeError):
                    return None
            if doc["published_at"] and len(doc["published_at"]) == 10:
                doc["published_at"] += "T00:00:00Z"
            return doc, None, None
    return None


def _publication(db, doc):
    # The feed's external ID survives changes to the publisher's permalink.
    if doc["id"].startswith("observation:"):
        row = db.execute("SELECT external_id FROM feed_observations WHERE id=?",
                         (doc["id"].partition(":")[2],)).fetchone()
        if row:
            return (doc["source"], "feed", row[0])
    link = monitor_stream._article_key(doc["url"])
    if doc["source"] not in impact_legacy.HOSTS:
        # Different passages in a single filing need not correct one another.
        row = db.execute("SELECT locator FROM evidence_passages WHERE id=?", (doc["id"],)).fetchone()
        if row:
            return (doc["source"], link, row[0])
    return (doc["source"], link)


def _remember(db, topic, edition, report):
    db.executemany("INSERT OR IGNORE INTO impact_watch_seen VALUES(?,?)",
                   [(topic, _digest(d)) for d in [report["seed"], *report["findings"]]])
    db.executemany("""INSERT INTO impact_watch_citations VALUES(?,?,?,?,?,?) ON CONFLICT(topic,publication)
        DO UPDATE SET source_id=excluded.source_id,title=excluded.title,digest=excluded.digest,edition=excluded.edition
        WHERE (SELECT seq FROM question_editions WHERE edition=excluded.edition)
            >= (SELECT seq FROM question_editions WHERE edition=impact_watch_citations.edition)""",
        [(topic, json.dumps(_publication(db, d)), d["id"], d["title"], _digest(d), edition) for d in report["findings"]])


def _legacy_sequence(db, event):
    return db.execute("SELECT commit_seq FROM event_versions WHERE id=?", (event[7:],)).fetchone()[0]


def _support(doc, issuer_checks):
    """Return the source sentence supporting a new lead and the type of evidence."""
    anchors = set(doc["shared_terms"]) - research.GENERIC_LINK
    if not anchors or len(doc["text"].split()) < 4:
        return None
    check = issuer_checks.get(doc["id"])
    if check:
        return check["kind"], check["passage"]
    signals = {"counterevidence": research.QUALIFIER, "commercial": research.SALES, "product": research.PRODUCT}
    for sentence in customer_filings._SENTENCE.split(doc["text"]):
        if not anchors.intersection(research.words(sentence)):
            continue
        for kind, signal in signals.items():
            if signal.search(sentence):
                return kind, sentence.strip()[:600]
    return None


def _changed(db, watch, before, pending, stamp):
    seed = before["seed"]
    event_id, version = before["event_id"], before["version"]
    fresh = {}
    for row in pending:
        key = (watch["topic"], row["kind"], row["ref"])
        loaded = _load(db, row, stamp)
        if loaded:
            raw, event, rev = loaded
            try:
                available = max(instant(raw[k]) for k in ("received_at","eligible_at","published_at") if raw.get(k))
            except ValueError:
                available = None
            if available and available > stamp:
                db.execute("UPDATE impact_watch_pending SET ready_at=? WHERE topic=? AND kind=? AND ref=?",
                           (available, *key))
                continue
            doc = research._admit(raw, stamp)
            if doc:
                if event and _topic(db, event) == watch["topic"]:
                    if (_legacy_sequence(db, event) > _legacy_sequence(db, event_id) if event.startswith("legacy-")
                            else rev > version):
                        seed, event_id, version = doc, event, rev
                else:
                    publication = _publication(db, doc)
                    earlier = fresh.get(publication)
                    order = (doc["received_at"], int(row["ref"]) if row["kind"] == "feed" else 0)
                    if earlier is None or order >= earlier[0]:
                        fresh[publication] = (order, doc)
        db.execute("DELETE FROM impact_watch_pending WHERE topic=? AND kind=? AND ref=?", key)

    original = before["seed"]
    old_facts = original.get("event_facts")
    if old_facts is None and original["id"].startswith("observation:"):
        row = db.execute("SELECT * FROM feed_observations WHERE id=?", (original["id"].partition(":")[2],)).fetchone()
        old_facts = research._observation(row)["event_facts"] if row else {}
    revised = seed["id"] != original["id"] and (
        seed["title"] != original["title"] or _digest(seed) != _digest(original)
        or seed.get("event_facts", {}) != (old_facts or {}))
    if not revised and not fresh:
        return
    new_docs = [doc for _, doc in fresh.values()]
    old = {_publication(db, d): d for d in before["findings"]}
    revisions = {}
    superseded_editions = {}
    for key, (_, doc) in fresh.items():
        previous = db.execute("SELECT * FROM impact_watch_citations WHERE topic=? AND publication=?",
                              (watch["topic"], json.dumps(key))).fetchone()
        if previous and ((doc["text"].strip() and _digest(doc) != previous["digest"])
                         or (_CORRECTION.search(doc["title"]) and doc["title"] != previous["title"])):
            revisions[doc["id"]] = previous["source_id"]
            superseded_editions[doc["id"]] = previous["edition"]
    prior = [d for key, d in old.items() if key not in fresh]
    # A prior batch may have delivered a bridge without any material change of its own.
    # Admit local history for linkage, but only fresh receipts can qualify for a notice.
    local, truncated = research._local(db, event_id, stamp)
    saved, listing_keys = research._acquisitions(db, before["event_id"], stamp)
    directory = research._directory(db, stamp) + listing_keys
    # Preserve the original report's issuer identity even when a live directory is offline.
    directory += [dict(c) for c in before["candidates"]]
    superseded = set(revisions.values())
    history = [d for d in [*local, *saved] if d["id"] not in superseded]
    membership = research.watch_symbols_at(db, stamp)
    report = research.explore(seed, [*new_docs, *prior, *history], cutoff=stamp,
                              budget=before["budget"], directory=directory, watch_symbols=membership,
                              terms=before["terms"], revisions=revisions)
    if membership is None:
        known = {(c["ticker"], c["cik"] or c["listing_key"]): c["scope"] for c in before["candidates"]}
        for c in report["candidates"]:
            c["scope"] = known.get((c["ticker"], c["cik"] or c["listing_key"]), "unassessed")
    issuer_checks = {}
    for candidate in report["candidates"]:
        for check in candidate["evidence_checks"]:
            if check["kind"] != "name only":
                issuer_checks.setdefault(check["source_id"], check)
    changes = []
    if revised:
        changes.append(dict(kind="trigger revision", id=seed["id"], title=seed["title"], url=seed["url"],
                            published_at=seed["published_at"], received_at=seed["received_at"]))
    fresh_ids = {d["id"] for d in new_docs}
    via = {}
    seen_in_batch = set()
    for doc in report["findings"]:
        # A new bridge can also connect a previously received issuer disclosure.
        parent = doc["parent"]
        incoming = doc["id"] in fresh_ids
        digest = _digest(doc)
        seen = digest in seen_in_batch or db.execute("SELECT 1 FROM impact_watch_seen WHERE topic=? AND digest=?",
                                                     (watch["topic"], digest)).fetchone()
        if incoming and not seen and doc["text"] and set(doc["shared_terms"]) - research.GENERIC_LINK:
            via[doc["id"]] = doc["id"]
        elif parent in via:
            via[doc["id"]] = via[parent]
        if not (incoming or parent in via):
            continue
        if doc["id"] in revisions:
            kind, passage = "source revision", (doc["text"] or doc["title"])[:600]
        else:
            supported = _support(doc, issuer_checks)
            if not supported:
                continue
            kind, passage = supported
        if not seen or doc["id"] in revisions:
            changes.append({"kind":kind, "id":doc["id"], "title":doc["title"], "url":doc["url"],
                            "passage":passage,
                            "published_at":doc["published_at"], "received_at":doc["received_at"]})
            if not incoming:
                changes[-1]["via"] = via[parent]
            if doc["id"] in revisions:
                changes[-1]["superseded_edition"] = superseded_editions[doc["id"]]
            seen_in_batch.add(digest)
    if not changes:
        return
    report.update(event_id=event_id, version=int(version), requests=[], cost_usd=0, public_lookup=False,
                  previous_edition=before["edition"], watch_changes=changes)
    report["gaps"].append("Automatic follow-up uses sources already collected by the desk. A missing path in a bounded edition does not withdraw earlier evidence.")
    if truncated:
        report["gaps"].append("Historical linkage searched the newest 600 local monitoring items and 400 eligible passages.")
    if membership is None:
        report["gaps"].append("No accepted watchlist snapshot was available at this cutoff. Previously recorded scope is carried forward and other issuers are unassessed.")
    edition = research._save(db, report, [], [])
    notice = delivery.enqueue_monitor(db, event_id=edition, version=1, title=("Impact research · " + seed["title"])[:200],
        message=" · ".join(c["kind"] + ": " + c["title"] for c in changes)[:2000],
        report_path="/monitor/impact/" + edition, at=stamp)
    _remember(db, watch["topic"], edition, report)
    db.execute("UPDATE impact_watches SET edition=?,notice_id=? WHERE topic=?", (edition, notice, watch["topic"]))


def tick(db, *, at=None):
    """Atomically consume one bounded batch, publishing the follow-up and notice together."""
    stamp = instant(at or now())
    due = """SELECT w.* FROM impact_watches w WHERE active=1 AND w.checked_at<=? AND EXISTS (
        SELECT 1 FROM impact_watch_pending p WHERE p.topic=w.topic AND p.ready_at<=?)
        ORDER BY checked_at,topic LIMIT 1"""
    if not db.execute(due, (stamp, stamp)).fetchone():
        return False
    with write(db):
        watch = db.execute(due, (stamp, stamp)).fetchone()
        if not watch:
            return False
        pending = db.execute("""SELECT * FROM impact_watch_pending WHERE topic=? AND ready_at<=?
            ORDER BY ready_at,rowid LIMIT ?""", (watch["topic"], stamp, _BATCH)).fetchall()
        before = research.read(db, watch["edition"])
        _changed(db, watch, before, pending, stamp)
        db.execute("UPDATE impact_watches SET checked_at=? WHERE topic=?", (stamp, watch["topic"]))
    return True

"""A private file binding observed by the foreground owner of one workspace."""

import json
import logging
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from . import universe
from .backup import _local_path
from .db import connect, instant, is_fixture, now, uid, write


SCHEMA = """
CREATE TABLE accepted_members(
    snapshot_id TEXT NOT NULL REFERENCES watchlist_snapshots, position INTEGER NOT NULL,
    instrument_id TEXT REFERENCES instruments, label TEXT NOT NULL,
    PRIMARY KEY(snapshot_id,position)
);
INSERT INTO accepted_members
SELECT s.id,CAST(e.key AS INTEGER),
       coalesce((SELECT m.instrument_id FROM source_memberships m WHERE m.snapshot_id=s.id
                 AND m.status='active' AND m.display_order=CAST(e.key AS INTEGER)),
                (SELECT CASE WHEN count(*)=1 THEN min(i.id) END FROM instruments i
                 JOIN source_memberships m ON m.instrument_id=i.id AND m.source_id=s.source_id
                 WHERE i.conid=json_extract(e.value,'$.conid') OR
                       (json_extract(e.value,'$.conid') IS NULL AND i.ticker=json_extract(e.value,'$.ticker')
                        AND i.listing_exchange IS json_extract(e.value,'$.listing_exchange')
                        AND i.security_type IS json_extract(e.value,'$.security_type')
                        AND i.currency IS json_extract(e.value,'$.currency')))),
       coalesce(json_extract(e.value,'$.ticker'),json_extract(e.value,'$.conid'))
FROM watchlist_snapshots s, json_each(s.entries) e WHERE s.state='complete';
CREATE TABLE listing_issuer_history(
    instrument_id TEXT NOT NULL REFERENCES instruments, commit_seq INTEGER NOT NULL REFERENCES commits,
    observed_at TEXT NOT NULL, cik TEXT, PRIMARY KEY(instrument_id,commit_seq)
);
INSERT INTO listing_issuer_history
SELECT i.id,i.commit_seq,i.updated_at,CASE WHEN i.resolution_status='resolved' THEN c.cik END
FROM instruments i LEFT JOIN companies c ON c.id=i.company_id;
CREATE TRIGGER issuer_history_insert AFTER INSERT ON instruments BEGIN
    INSERT INTO listing_issuer_history VALUES(NEW.id,NEW.commit_seq,NEW.updated_at,
      (SELECT cik FROM companies WHERE id=NEW.company_id AND NEW.resolution_status='resolved'));
END;
CREATE TRIGGER issuer_history_change AFTER UPDATE OF company_id,resolution_status ON instruments
WHEN NEW.company_id IS NOT OLD.company_id OR NEW.resolution_status!=OLD.resolution_status BEGIN
    INSERT OR REPLACE INTO listing_issuer_history VALUES(NEW.id,NEW.commit_seq,NEW.updated_at,
      (SELECT cik FROM companies WHERE id=NEW.company_id AND NEW.resolution_status='resolved'));
END;
CREATE TABLE watched_file(
    slot INTEGER PRIMARY KEY CHECK(slot=1), token TEXT NOT NULL, source_id TEXT NOT NULL REFERENCES watchlist_sources,
    signature TEXT, modified_at TEXT, checked_at TEXT, baseline_id TEXT REFERENCES watchlist_snapshots,
    status TEXT NOT NULL
);
CREATE TABLE file_observations(
    snapshot_id TEXT PRIMARY KEY REFERENCES watchlist_snapshots, modified_at TEXT, first_checked_at TEXT NOT NULL,
    is_baseline INTEGER NOT NULL
);
"""


OBSERVATION_WINDOWS = """
CREATE TABLE file_observation_windows(snapshot_id TEXT PRIMARY KEY REFERENCES watchlist_snapshots,
    previous_check TEXT NOT NULL, discovered_at TEXT NOT NULL);
"""


def _settings(db):
    database = db.execute("PRAGMA database_list").fetchone()["file"]
    if not database:
        raise ValueError("Select a persistent local workspace.")
    return Path(database).with_suffix(".watch-file.json")


def bind(db, source, filename):
    if is_fixture(db):
        raise ValueError("Select a personal workspace for a local file binding.")
    path = _local_path(filename)
    if path.suffix.lower() not in (".txt", ".csv") or not path.is_file():
        raise ValueError("Select an existing instrument-only CSV or text file.")
    settings = _settings(db)
    token = uid("binding")
    with write(db) as seq:
        previous=universe._source(db, source, "file", seq)
        old=db.execute("SELECT * FROM watched_file WHERE source_id=?",(source,)).fetchone()
        checked=previous["last_success_at"]
        if old and old["status"].startswith("Accepted") and old["checked_at"]:
            checked=max(checked or "",old["checked_at"])
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=settings.parent, delete=False) as out:
            json.dump({"token": token, "path": str(path)}, out)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.replace(out.name, settings)
        finally:
            Path(out.name).unlink(missing_ok=True)
        db.execute("""INSERT OR REPLACE INTO watched_file(slot,token,source_id,status,baseline_id,checked_at)
                      VALUES(1,?,?,'Waiting for stable file',?,?)""", (token,source,previous["active_snapshot_id"],checked))
    tick(db)
    return status(db)


def status(db):
    row=db.execute("""SELECT w.*,s.last_success_at FROM watched_file w JOIN watchlist_sources s ON s.id=w.source_id""").fetchone()
    if not row:
        return None
    value={k:row[k] for k in ("source_id","modified_at","checked_at","status","baseline_id","last_success_at")}
    if row["status"].startswith("Accepted") and row["checked_at"]:
        value["last_success_at"]=max(row["last_success_at"] or "",row["checked_at"])
    try:
        config=json.loads(_settings(db).read_text(encoding="utf-8"))
        connected=(config.get("token")==row["token"] and bool(config.get("path"))
                   and _local_path(config["path"]).is_file())
    except (OSError,ValueError,AttributeError,TypeError):
        connected=False
    value["connected"]=connected
    if not connected:
        value["status"]="Reconnect this named source on this host"
    return value


def tick(db):
    from . import backup
    binding = db.execute("SELECT * FROM watched_file").fetchone()
    if not binding or backup.inspecting(db) or not _settings(db).exists():
        return
    checked = now()
    modified = signature = None
    problem, entries, unavailable = "", [], False
    try:
        settings = json.loads(_settings(db).read_text(encoding="utf-8"))
        if settings["token"] != binding["token"]:
            raise ValueError("Local binding changed.")
        path = _local_path(settings["path"])
        initial = path.stat()
        signature = repr((initial.st_dev, initial.st_ino, initial.st_size, initial.st_mtime_ns, initial.st_ctime_ns))
        modified = instant(datetime.fromtimestamp(initial.st_mtime, UTC).isoformat())
        if signature != binding["signature"]:
            raw = universe.read_file(path, wait_for_writer=True)
            final = path.stat()
            if (initial.st_ino, initial.st_size, initial.st_mtime_ns, initial.st_ctime_ns) != (
                    final.st_ino, final.st_size, final.st_mtime_ns, final.st_ctime_ns):
                raise universe.SnapshotInProgress("File changed during observation.")
            try:
                entries = universe._parse(raw)
            except ValueError as exc:
                problem = str(exc)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, universe.SnapshotInProgress) or getattr(exc, "winerror", None) in (32, 33):
            db.execute("""UPDATE watched_file SET checked_at=?,modified_at=?,signature=NULL,
                          status='Waiting for the upstream writer or file replacement to finish'
                          WHERE token=? AND checked_at IS ?""",
                       (checked,modified,binding["token"],binding["checked_at"]))
            return False
        signature, unavailable = None, True
        problem = "Selected file unavailable or changing. Check the local binding and supply a stable replacement."
    checked=now()
    if signature is not None and signature == binding["signature"]:
        db.execute("UPDATE watched_file SET checked_at=? WHERE token=? AND checked_at IS ?",
                   (checked,binding["token"],binding["checked_at"]))
        return False
    with write(db) as seq:
        current = db.execute("SELECT * FROM watched_file WHERE token=?", (binding["token"],)).fetchone()
        if not current or current["checked_at"] != binding["checked_at"]:
            return
        description, baseline = current["status"], current["baseline_id"]
        if unavailable or signature != current["signature"]:
            previous=db.execute("SELECT active_snapshot_id,last_success_at FROM watchlist_sources WHERE id=?",(current["source_id"],)).fetchone()
            snap = universe._store_snapshot(db, entries, current["source_id"], "file", True, problem,
                                            unavailable=unavailable, commit_seq=seq)
            description = snap["reason"] or "Accepted stable file"
            first = baseline is None and snap["state"] == "complete"
            if first:
                baseline = snap["id"]
            db.execute("INSERT OR IGNORE INTO file_observations VALUES(?,?,?,?)",
                       (snap["id"], modified, checked, int(first)))
            if snap["base_snapshot_id"] and snap["state"] in ("candidate","complete") and snap["id"]!=snap["base_snapshot_id"]:
                prior_check=current["checked_at"] if current["status"].startswith(("Accepted","Waiting for stable file")) else None
                prior_check=max(prior_check or "",previous["last_success_at"] or "")
                if prior_check and prior_check<=checked and snap["id"]!=previous["active_snapshot_id"]:
                    db.execute("INSERT OR IGNORE INTO file_observation_windows VALUES(?,?,?)",(snap["id"],prior_check,checked))
        db.execute("""UPDATE watched_file SET checked_at=?,signature=?,modified_at=?,status=?,baseline_id=?
                      WHERE slot=1""", (checked, signature, modified, description, baseline))
    return signature != binding["signature"]


def run_foreground(path, stop):
    with closing(connect(path)) as db:
        while not stop.is_set():
            try:
                tick(db)
            except (OSError, ValueError, sqlite3.Error):
                logging.getLogger(__name__).exception("File watch check failed")
            stop.wait(10)


def history(db, source, limit=15, *, before=None):
    snapshots = db.execute("""SELECT s.id,s.base_snapshot_id,s.observed_at,s.accepted_at,s.added,s.removed,s.commit_seq,
           f.modified_at,f.first_checked_at,f.is_baseline,w.previous_check,w.discovered_at FROM watchlist_snapshots s
           LEFT JOIN file_observations f ON f.snapshot_id=s.id LEFT JOIN file_observation_windows w ON w.snapshot_id=s.id
           WHERE s.source_id=? AND s.state='complete'
           AND (? IS NULL OR s.commit_seq<?) ORDER BY s.commit_seq DESC LIMIT ?""", (source,before,before,limit))
    result = []
    for snap in snapshots:
        members = db.execute("""SELECT m.*,membership.first_seen_at,NOT EXISTS(SELECT 1 FROM accepted_members p
              WHERE p.snapshot_id=? AND p.instrument_id=m.instrument_id) AS added FROM accepted_members m
              LEFT JOIN source_memberships membership ON membership.instrument_id=m.instrument_id AND membership.source_id=?
              WHERE m.snapshot_id=? ORDER BY position""", (snap["base_snapshot_id"],source,snap["id"]))
        removed=db.execute("""SELECT m.label FROM accepted_members m WHERE m.snapshot_id=? AND m.instrument_id IS NOT NULL
                AND NOT EXISTS(SELECT 1 FROM accepted_members n WHERE n.snapshot_id=? AND n.instrument_id=m.instrument_id)
                ORDER BY m.position""",(snap["base_snapshot_id"],snap["id"]))
        result.append({**dict(snap),"is_baseline":bool(snap["is_baseline"] and not snap["base_snapshot_id"]),
                       "members":[dict(member) for member in members],"removed_labels":[r[0] for r in removed]})
    return result

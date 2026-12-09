"""Verified, restorable backups of a running private Stock Insight workspace."""

import ctypes
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from . import db, evidence

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace_snapshot(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), cutoff_seq INTEGER NOT NULL, last_commit TEXT,
 snapshot_at TEXT, copied_at TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('inspect','active')),
 activated_at TEXT);
"""


def snapshot_info(conn):
    if not conn.execute("SELECT 1 FROM sqlite_schema WHERE name='workspace_snapshot'").fetchone():
        return None
    cursor=conn.execute("SELECT cutoff_seq,last_commit,snapshot_at,copied_at,mode,activated_at FROM workspace_snapshot WHERE singleton=1")
    row=cursor.fetchone()
    return dict(zip((c[0] for c in cursor.description),row)) if row else None


def inspecting(conn):
    info=snapshot_info(conn)
    return bool(info and info["mode"]=="inspect")


def inspection_path(path):
    if not Path(path).is_file():
        return False
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        return inspecting(conn)


def activate(conn):
    with db.write(conn):
        if not conn.execute("""UPDATE workspace_snapshot SET mode='active',activated_at=? WHERE singleton=1 AND mode='inspect'""",
                            (db.now(),)).rowcount and not snapshot_info(conn):
            raise ValueError("This workspace already owns its scheduling.")


def inventory(conn):
    tables={r[0] for r in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    categories=(("Named lists","watchlist_sources"),
        ("Frozen peer comparisons","selection_editions"),("Question editions","question_editions"),("Private Journal entries","journal_entries"),
        ("Standing goal versions","goal_plans"),("Quarterly review conditions","selection_reviews"),("Reading postponements","today_postponements"),
        ("Delivery notices","delivery_notices"),("Delivery attempts","delivery_attempts"))
    counts={label:conn.execute("SELECT count(*) FROM "+table).fetchone()[0] if table in tables else 0 for label,table in categories}
    list_states=dict(conn.execute("SELECT state,count(*) FROM watchlist_snapshots GROUP BY state")) if "watchlist_snapshots" in tables else {}
    counts["Accepted list versions"]=list_states.get("complete",0)
    for state,label in (("candidate","List versions awaiting acceptance"),("rejected","Rejected list observations")):
        if state in list_states:
            counts[label]=list_states[state]
    retentions=dict(conn.execute("SELECT retention,count(*) FROM documents GROUP BY retention"))
    delivery_states=dict(conn.execute("SELECT state,count(*) FROM delivery_notices GROUP BY state")) if "delivery_notices" in tables else {}
    deadlines=dict(conn.execute("SELECT state,count(*) FROM goal_deadlines GROUP BY state")) if "goal_deadlines" in tables else {}
    return {"counts":counts,"retentions":retentions,"snapshot":snapshot_info(conn),"delivery_states":delivery_states,"deadlines":deadlines}


def _local_path(value):
    # Resolve '..' only after checking the caller's path components. A junction
    # at any level must not turn a private backup into an unrelated file copy.
    path = Path(value).absolute()
    if os.name == "nt" and (
        path.drive.startswith("\\\\")
        or ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 4
    ):
        raise ValueError("Choose a local source and destination drive.")
    for part in (*reversed(path.parents), path):
        try:
            metadata = part.lstat()
        except FileNotFoundError:
            continue
        if evidence._is_link(metadata):
            raise ValueError(
                "Backup paths must be regular local files and directories."
            )
    return path.resolve(strict=False)


def _validate(snapshot):
    tables = {
        row[0]
        for row in snapshot.execute("SELECT name FROM sqlite_schema WHERE type='table'")
    }
    if (
        not {"migrations", "installation", "documents", "instruments", "commits"}
        <= tables
    ):
        raise ValueError("Choose an existing Stock Insight research database.")
    applied = list(
        snapshot.execute("SELECT version,sha256 FROM migrations ORDER BY version")
    )
    scripts = db.migrations()
    expected = [
        (i, hashlib.sha256(sql.encode()).hexdigest())
        for i, sql in enumerate(scripts[: len(applied)], 1)
    ]
    if not applied or list(map(tuple, applied)) != expected:
        raise ValueError("Unrecognized research database migration history.")
    if [r[0] for r in snapshot.execute("PRAGMA integrity_check")] != [
        "ok"
    ] or snapshot.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Research database failed its SQLite integrity check.")


def _copy_documents(snapshot, source_directory):
    """Use only immutable digests enumerated by the SQLite backup's own frozen read-set."""
    rows = snapshot.execute(
        """SELECT id,instrument_id,version_hash,origin,body IS NULL AS external,length(body) AS bytes
           FROM documents WHERE retention='full' ORDER BY id"""
    ).fetchall()
    copied = set()
    for doc in rows:
        digest = doc["version_hash"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid referenced document digest.")
        if doc["external"] and digest not in copied:
            try:
                payload = evidence._read_blob(_local_path(source_directory / "documents" / digest),evidence.document_limit(doc["origin"]))
            except OSError:
                raise ValueError(f"Retained original document {digest} is missing or unreadable.") from None
            if hashlib.sha256(payload).hexdigest() != digest:
                raise ValueError(
                    "Referenced document failed its SHA-256 integrity check."
                )
            evidence._stage(snapshot, "full", payload,origin=doc["origin"])
            copied.add(digest)
        if doc["bytes"] and doc["bytes"] > evidence.document_limit(doc["origin"]):
            raise ValueError("Embedded document exceeds the permitted size.")
        # Reopen the copy, including bodies embedded by older releases.
        evidence.document_bytes(snapshot, doc["instrument_id"], doc["id"])


def _publish_new(staging, destination):
    """Atomically rename the complete directory without replacing a racing caller's destination."""
    if os.name == "nt":
        os.rename(staging, destination)  # Windows refuses an existing destination.
    else:
        libc = ctypes.CDLL(None, use_errno=True)
        old, new = os.fsencode(staging), os.fsencode(destination)
        if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
            # AT_FDCWD, RENAME_NOREPLACE
            result = libc.renameat2(-100, old, -100, new, 1)
        elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
            result = libc.renamex_np(old, new, 4)  # RENAME_EXCL
        else:
            raise ValueError(
                "This filesystem platform lacks exclusive directory publication."
            )
        if result:
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number), destination)
    evidence._flush_directory(destination.parent)


def _portfolio_names(source):
    from . import portfolio
    root=_local_path(source / "portfolio")
    return {kind:{p.stem for p in _local_path(root/kind).glob("*.json") if portfolio.REFERENCE.fullmatch(p.stem)}
            for kind in ("reports","snapshots")}


def _portfolio(snapshot, source, target=None, *, names=None):
    from . import portfolio
    root=_local_path(source / "portfolio")
    names=_portfolio_names(source) if names is None else names
    required={"reports":set(),"snapshots":set()}
    if snapshot.execute("SELECT 1 FROM sqlite_master WHERE name='portfolio_funding_records'").fetchone():
        for ref,report in snapshot.execute("SELECT snapshot,report FROM portfolio_funding_records"):
            required["snapshots"].add(ref)
            if report:
                required["reports"].add(report)
    if snapshot.execute("SELECT 1 FROM sqlite_master WHERE name='question_editions'").fetchone():
        for (body,) in snapshot.execute("SELECT record FROM question_editions WHERE kind='portfolio'"):
            for section in json.loads(body)["sections"].values():
                if section["type"]=="scenario":
                    required["reports"].add(section["ref"])
                    required["snapshots"].add(section["snapshot"])
    for kind in ("reports","snapshots"):
        folder=_local_path(root / kind)
        keys=required[kind] | names[kind]
        for key in keys:
            if not portfolio.REFERENCE.fullmatch(key):
                raise ValueError("Invalid portfolio reference in backup.")
            src=_local_path(folder / f"{key}.json")
            if target is not None:
                dest=target / "portfolio" / kind / src.name
                dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                shutil.copyfile(src,dest)
                with dest.open("rb+") as copied:
                    os.fsync(copied.fileno())
            store=target/"portfolio" if target is not None else root
            if kind=="reports":
                result=portfolio.read_report(store,key)
                required["snapshots"].add(result["snapshot_ref"])
            else:
                portfolio.load_snapshot(store,key)
        if keys and target is not None:
            evidence._flush_directory(target / "portfolio" / kind)


def verify(directory):
    directory=_local_path(directory)
    path=_local_path(directory/"research.sqlite3")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
        conn.row_factory=sqlite3.Row
        conn.execute("BEGIN")
        _validate(conn)
        for row in conn.execute("SELECT id,instrument_id FROM documents WHERE retention='full'"):
            evidence.document_bytes(conn,row["instrument_id"],row["id"])
        names=_portfolio_names(directory)
        _portfolio(conn,directory,names=names)
        result=inventory(conn)
        docs={r[0] for r in conn.execute("SELECT version_hash FROM documents WHERE retention='full' AND body IS NULL")}
        size=path.stat().st_size+sum((_local_path(directory/"documents"/d)).stat().st_size for d in docs)
        for kind,items in names.items():
            size+=sum((_local_path(directory/"portfolio"/kind/(key+".json"))).stat().st_size for key in items)
        result.update(bytes=size,fixture=db.is_fixture(conn),portfolio_reports=len(names["reports"]),portfolio_snapshots=len(names["snapshots"]))
        return result


def last_receipt(workspace):
    try:
        with (_local_path(Path(workspace)/"last-recovery.json")).open(encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError,ValueError):
        return None


def remember(workspace,operation,directory,result):
    receipt={"operation":operation,"directory":str(directory),"at":db.now(),**result}
    filename=None
    try:
        with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=workspace,delete=False) as stream:
            filename=stream.name
            json.dump(receipt,stream,ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(filename,_local_path(Path(workspace)/"last-recovery.json"))
    finally:
        if filename:
            Path(filename).unlink(missing_ok=True)
    return receipt


def create(source_db_path, new_destination_dir, *, restoring=False) -> Path:
    """Return a new workspace directory; use this same function to restore into another location."""
    source, destination = _local_path(source_db_path), _local_path(new_destination_dir)
    if destination.is_relative_to(source.parent) or source.parent.is_relative_to(
        destination
    ):
        raise ValueError("Choose a backup directory outside the source workspace.")
    if not source.is_file() or not destination.parent.is_dir():
        raise ValueError(
            "Choose an existing source database and an existing destination parent."
        )
    if destination.exists():
        raise FileExistsError("Backup destination already exists.")
    # A private staging parent remains in our exclusive ownership even after the
    # child directory is renamed. Cleanup cannot delete an unrelated destination.
    with tempfile.TemporaryDirectory(
        prefix=".stockinsight-backup-", dir=destination.parent
    ) as holding:
        staging = Path(holding) / "workspace"
        staging.mkdir(mode=0o700)
        target = staging / "research.sqlite3"
        target.touch(mode=0o600, exist_ok=False)
        with (
            closing(
                sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)
            ) as live,
            closing(sqlite3.connect(target, isolation_level=None)) as snapshot,
        ):
            live.execute("PRAGMA query_only=ON")
            deadline = time.monotonic() + 180

            def progress(_status, _remaining, _total):
                if time.monotonic() > deadline:
                    raise TimeoutError(
                        "Database backup timed out. Retry when the workspace is quieter."
                    )

            names=_portfolio_names(source.parent)
            live.execute("BEGIN")
            live.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            frozen=db.now()
            live.backup(snapshot, pages=256, sleep=0.05, progress=progress)
            live.rollback()
            snapshot.row_factory = sqlite3.Row
            # The archive is self-contained even when the original used WAL.
            snapshot.execute("PRAGMA journal_mode=DELETE")
            _validate(snapshot)
            _copy_documents(snapshot, source.parent)
            _portfolio(snapshot,source.parent,staging,names=names)
            original=snapshot_info(snapshot)
            seq,last=snapshot.execute("SELECT coalesce(max(seq),0),committed_at FROM commits").fetchone()
            if original and original["mode"]=="inspect":
                seq,last,frozen=original["cutoff_seq"],original["last_commit"],original["snapshot_at"]
            elif restoring and not original:
                frozen=None
            snapshot.executescript(SCHEMA)
            snapshot.execute("INSERT OR REPLACE INTO workspace_snapshot VALUES(1,?,?,?,?,'inspect',NULL)",(seq,last,frozen,db.now()))
        with target.open("rb+") as stream:
            os.fsync(stream.fileno())
        evidence._flush_directory(staging)
        _publish_new(staging, destination)
    return destination

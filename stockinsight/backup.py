"""Consistent SQLite snapshots with their immutable evidence and private portfolio files."""

import ctypes
from datetime import UTC, datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from . import db, portfolio
from .config import ensure_workspace, local_path


DIGEST = re.compile("[a-f0-9]{64}")


def _sha(path):
    with local_path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _read_db(path):
    return sqlite3.connect(local_path(path).as_uri() + "?mode=ro", uri=True)


def _objects(conn, root):
    files = {Path("research.sqlite3")}
    for (digest,) in conn.execute("SELECT DISTINCT version_hash FROM documents WHERE retention='full'"):
        if not DIGEST.fullmatch(digest) or _sha(root / "documents" / digest) != digest:
            raise ValueError("Source document checksum mismatch")
        files.add(Path("documents", digest))
    store = root / "portfolio"
    # Reports are published after their snapshots. Enumerate them first.
    for name in ("reports", "snapshots"):
        for path in local_path(store / name).glob("*.json"):
            local_path(path)
            if not DIGEST.fullmatch(path.stem):
                raise ValueError("Invalid portfolio file reference")
            if name == "reports":
                report = portfolio.read_report(store, path.stem)
                local_path(store / "snapshots" / (report["snapshot_ref"] + ".json"))
                portfolio.load_snapshot(store, report["snapshot_ref"])
            else:
                portfolio.load_snapshot(store, path.stem)
            files.add(path.relative_to(root))
    return files


def _validate(conn):
    db.schema_version(conn)  # verifies every applied checksum, including older supported backups
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or conn.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Backup failed SQLite integrity checks")


def _manifest(root):
    with closing(_read_db(root / "research.sqlite3")) as conn:
        _validate(conn)
        files = _objects(conn, root)
    return {p.as_posix(): _sha(root / p) for p in sorted(files)}


def verify(directory):
    root = local_path(directory)
    expected = json.loads(local_path(root / "manifest.json").read_text(encoding="utf-8"))
    files = _manifest(root)
    if expected != {"format": 1, "files": files}:
        raise ValueError("Backup manifest checksum mismatch")
    with closing(_read_db(root / "research.sqlite3")) as conn:
        return {"files": len(files), "schema": db.schema_version(conn)}


def _sync(path):
    if path.is_dir() and os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY if os.name != "nt" else os.O_RDWR | os.O_BINARY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(staging, destination):
    """Only a fully verified directory may acquire a previously unused name."""
    if os.name == "nt":
        os.rename(staging, destination)
    else:
        libc = ctypes.CDLL(None, use_errno=True)
        old, new = os.fsencode(staging), os.fsencode(destination)
        if sys.platform == "darwin":
            result = libc.renamex_np(old, new, 4)  # RENAME_EXCL
        else:
            result = libc.renameat2(-100, old, -100, new, 1)  # RENAME_NOREPLACE
        if result:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), destination)
    _sync(destination.parent)


def _destination(source_root, target):
    target = local_path(target)
    if target.exists():
        raise FileExistsError("Choose a new destination.")
    if target.is_relative_to(source_root) or source_root.is_relative_to(target):
        raise ValueError("Choose a destination outside the source workspace.")
    if not target.parent.is_dir():
        raise ValueError("Destination parent directory is missing.")
    return target


def _copy(root, target, names):
    for name in names:
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(local_path(root / name), dest)
        _sync(dest)


def create(source_db_path, new_destination_dir):
    source = local_path(source_db_path)
    destination = _destination(source.parent, new_destination_dir)
    db._guard_file(source)
    with tempfile.TemporaryDirectory(prefix=".stockinsight-", dir=destination.parent) as holding:
        staging = Path(holding) / "workspace"
        staging.mkdir(mode=0o700)
        path = staging / "research.sqlite3"
        with closing(_read_db(source)) as live, closing(sqlite3.connect(path)) as snapshot:
            live.backup(snapshot, pages=256, sleep=0.05)
            snapshot.execute("PRAGMA journal_mode=DELETE")
            _validate(snapshot)
            files = _objects(snapshot, source.parent) - {Path("research.sqlite3")}
            with snapshot:
                snapshot.execute("UPDATE subscriptions SET destination='',expires=?", (db.now(),))
                snapshot.execute("UPDATE deliveries SET state='retired' WHERE state IN ('pending','sending')")
                # Resume incomplete research only after a new subscription is verified.
                snapshot.execute("""UPDATE deliveries SET state='retired' WHERE event_id IN
                    (SELECT id FROM research_jobs WHERE state IN ('pending','running'))""")
                snapshot.execute("""DELETE FROM financial_calculations WHERE job_id IN
                    (SELECT id FROM research_jobs WHERE state='running')""")
                snapshot.execute("""UPDATE job_passages SET was_read=0 WHERE job_id IN
                    (SELECT id FROM research_jobs WHERE state='running')""")
                snapshot.execute("""UPDATE research_jobs SET state='pending', owner=NULL, lease_until=NULL
                    WHERE state='running'""")
                if db.schema_version(snapshot)>=2:
                    snapshot.execute("UPDATE agent_tasks SET state='ready',lease=NULL,lease_until=NULL WHERE state='leased'")
                    snapshot.execute("UPDATE outbox SET active=0 WHERE name='agent.requested'")
                snapshot.execute("UPDATE feed_state SET lease=NULL,lease_until=NULL")
                snapshot.execute("UPDATE outbox SET active=0 WHERE name='alert.qualified'")
        _copy(source.parent, staging, files)
        manifest = {"format": 1, "files": _manifest(staging)}
        (staging / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        for name in ("research.sqlite3", "manifest.json"):
            _sync(staging / name)
        verify(staging)
        _sync(staging)
        _publish(staging, destination)
    return destination


def restore(backup_dir, new_directory):
    source = local_path(backup_dir)
    destination = _destination(source, new_directory)
    verify(source)
    with tempfile.TemporaryDirectory(prefix=".stockinsight-", dir=destination.parent) as holding:
        staging = Path(holding) / "workspace"
        staging.mkdir(mode=0o700)
        with closing(_read_db(source / "research.sqlite3")) as conn:
            names = _objects(conn, source)
        _copy(source, staging, names | {Path("manifest.json")})
        verify(staging)
        (staging / "manifest.json").unlink()
        _sync(staging)
        _publish(staging, destination)
    return destination

def checkpoint(source_db_path):
    """Keep three verified development snapshots, separate from manual backups."""
    source = local_path(source_db_path)
    parent = ensure_workspace(source.parent.with_name(source.parent.name + "-checkpoints"))
    stamp = datetime.now(UTC).strftime("auto-%Y%m%dT%H%M%S%fZ")
    saved = create(source, parent / stamp)
    snapshots = sorted((p for p in parent.iterdir()
                        if re.fullmatch(r"auto-[0-9]{8}T[0-9]{12}Z", p.name)), reverse=True)
    if len(snapshots) <= 3:
        return saved
    for folder in snapshots[:3]:
        verify(folder)
    for folder in snapshots[3:]:
        if folder == saved:
            continue
        verify(folder)
        # Remove only the exact manifest files. Never recursively discard unrelated content.
        manifest = local_path(folder / "manifest.json")
        names = set(json.loads(manifest.read_text(encoding="utf-8"))["files"]) | {"manifest.json"}
        dirs = {p.as_posix() for name in names for p in Path(name).parents if p != Path(".")}
        entries = [local_path(p) for p in folder.rglob("*")]
        if {p.relative_to(folder).as_posix() for p in entries} != names | dirs:
            continue
        for name in names:
            local_path(folder / name).unlink()
        for name in sorted(dirs, key=lambda n: n.count("/"), reverse=True):
            local_path(folder / name).rmdir()
        folder.rmdir()
    return saved

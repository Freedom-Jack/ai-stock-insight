"""SQLite connections and checksummed migrations for the v1 workspace."""

import hashlib
import os
import secrets
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
from functools import cache
from pathlib import Path

from . import config, ownership


APPLICATION_ID = 0x53494E31  # SIN1


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def instant(value):
    if not isinstance(value, str):
        raise ValueError("Expected a timestamp with a timezone")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Expected a timestamp with a timezone")
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def uid(prefix):
    return f"{prefix}_{secrets.token_hex(12)}"


@contextmanager
def write(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


@cache
def migrations():
    folder = Path(__file__).with_name("sql")
    base = "CREATE TABLE migrations(version INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, applied_at TEXT NOT NULL);"
    parts = [base] + [(folder / (name + ".sql")).read_text(encoding="utf-8")
                      for name in ("watchlists", "research", "monitor", "delivery")]
    return ("\n".join(parts), *((folder / name).read_text(encoding="utf-8")
                                 for name in ("analysis.sql", "research_tasks.sql", "external_tools.sql",
                                              "research_reviews.sql", "assistant_activity.sql", "continuity.sql",
                                              "news_screen.sql", "judgments.sql", "studies.sql", "observations.sql",
                                              "catchup.sql", "verification.sql", "session_prices.sql",
                                              "inline.sql", "channels.sql", "funds.sql", "splits.sql",
                                              "close_recovery.sql", "report_reads.sql", "scheduler.sql")))


def _apply(conn, script):
    # executescript implicitly commits. Keep DDL and the migration stamp atomic.
    statement = []
    for char in script:
        statement.append(char)
        if char == ";" and sqlite3.complete_statement("".join(statement)):
            conn.execute("".join(statement))
            statement.clear()
    if "".join(statement).strip():
        raise ValueError("Incomplete schema migration")


def _legacy():
    return ValueError("Unrecognized Stock Insight database. Choose a new v1 data directory.")


def _guard_file(path):
    # Reject an old personal DB before SQLite can open it or create WAL sidecars.
    try:
        with path.open("rb") as source:
            header = source.read(100)
    except FileNotFoundError:
        return
    if header and (header[:16] != b"SQLite format 3\x00" or
                   int.from_bytes(header[68:72], "big") != APPLICATION_ID):
        raise _legacy()


@cache
def _checksum(script):
    return hashlib.sha256(script.encode("utf-8")).hexdigest()


def schema_version(conn):
    if conn.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
        raise _legacy()
    rows = conn.execute("SELECT version,sha256 FROM migrations ORDER BY version").fetchall()
    scripts = migrations()
    if not rows or len(rows) > len(scripts):
        raise _legacy()
    for index, (version, digest) in enumerate(rows, 1):
        if version != index or digest != _checksum(scripts[index - 1]):
            raise ValueError("Stock Insight schema checksum mismatch")
    return len(rows)


def credential_workspace(path):
    """Key lookup must not upgrade a database owned by an older running service."""
    path = config.local_path(path)
    config.ensure_workspace(path.parent)
    if path.exists():
        _guard_file(path)
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
            schema_version(conn)


def connect(path):
    memory = str(path) == ":memory:"
    if not memory:
        path = config.local_path(path)
        _guard_file(path)
        config.ensure_workspace(path.parent)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    conn = sqlite3.connect(path, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        identifier = conn.execute("PRAGMA application_id").fetchone()[0]
        current = schema_version(conn) if identifier else 0
        scripts = migrations()
        if current < len(scripts):
            # An already-running service validates migration checksums on every request.
            # Do not make its workspace unreadable by opening it from a newer CLI.
            with (ownership.scheduler(path) if current and not memory else nullcontext()), write(conn):
                if conn.execute("PRAGMA application_id").fetchone()[0]:
                    current = schema_version(conn)
                elif conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                    raise _legacy()
                conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
                for index, script in enumerate(scripts[current:], current + 1):
                    _apply(conn, script)
                    conn.execute("INSERT INTO migrations VALUES(?,?,?)", (index, _checksum(script), now()))
        if not memory and conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise ValueError("The workspace filesystem must support SQLite WAL")
        return conn
    except BaseException:
        conn.close()
        raise

"""Read-only mirrors of named watchlists. Only instrument projections enter storage."""

import csv
import hashlib
import io
import json
import os
import re
import stat
from contextlib import nullcontext
from itertools import chain
from pathlib import Path

from .db import instant, now, uid, write

MAX_BYTES = 1024 * 1024
MAX_ROWS = 5000
FIELDS = ("ticker", "conid", "security_type", "listing_exchange", "routing_exchange", "currency")
LISTING = ("ticker", "listing_exchange", "security_type", "currency")
_FIELDS_RX = {
    "ticker": r"[A-Z0-9]{1,10}(?:[.-][A-Z0-9]{1,4})?",
    "conid": r"[0-9]{1,20}",
    "security_type": r"[A-Z]{2,8}",
    "listing_exchange": r"[A-Z][A-Z0-9.]{0,14}",
    "routing_exchange": r"[A-Z][A-Z0-9.]{0,14}",
    "currency": r"[A-Z]{3}",
}
_ACCOUNT = re.compile(r"(?:[UFD]|DU|DF|FA|I|FAM|UAM|UAF)[0-9]{4,}", re.IGNORECASE)
# A single-column paste lacks an explicit schema. These first-line labels may
# introduce a private report. A ticker column explicitly declares symbol data.
_PRIVATE_REPORT_FIELDS = {
    "ACCOUNT",
    "ACCOUNTS",
    "ACCOUNTID",
    "BALANCE",
    "PASSWORD",
    "POSITIONS",
    "POSITION",
    "QUANTITY",
    "HOLDINGS",
    "PORTFOLIO",
}
_REPORT_COLUMNS = _PRIVATE_REPORT_FIELDS | {"CASH", "PNL"}


def _project(fields):
    entry = {}
    for field in FIELDS:
        original = fields.get(field, "").strip()
        value = original.upper()
        if value and (
            not original.isascii()
            or not re.fullmatch(_FIELDS_RX[field], value, re.ASCII)
            or _ACCOUNT.search(value)
        ):
            raise ValueError("An instrument field contains an unsupported identifier.")
        entry[field] = value or None
    # A report heading in a venue, currency or asset-type field cannot describe
    # that metadata. The symbol field has its own grammar.
    if any(entry[f] in _PRIVATE_REPORT_FIELDS for f in FIELDS if f != "ticker"):
        raise ValueError("Embedded report header. Use instrument rows only.")
    if not entry["conid"] and not entry["ticker"]:
        raise ValueError("Each row needs an instrument symbol or contract ID.")
    if entry["ticker"] and entry["ticker"].isdigit() and not entry["listing_exchange"]:
        raise ValueError("A numeric symbol requires a listing exchange.")
    if entry["listing_exchange"] == "SMART":
        raise ValueError("SMART is a routing exchange. Supply it in routing_exchange.")
    return entry


def _parse(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ValueError("The snapshot exceeds the supported input size.")
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Use UTF-8 instrument text or CSV.") from None
    if not content.strip():
        return []
    reader = csv.reader(io.StringIO(content, newline=""), strict=True)
    try:
        first = next(reader)
        header = [cell.strip().lower() for cell in first]
        if len(header) == 1 and header[0].upper() in _REPORT_COLUMNS:
            raise ValueError(
                "Ambiguous report header. For an instrument symbol, use a CSV with a ticker column."
            )
        if len(first) > 1 or (len(header) == 1 and header[0] in FIELDS):
            if (
                len(header) != len(set(header))
                or not set(header) <= set(FIELDS)
                or not {"ticker", "conid"}.intersection(header)
            ):
                raise ValueError("Unsupported header. Use an instrument-only CSV.")
            rows = reader
        else:
            header = ["ticker"]
            rows = chain([first], reader)
        entries = []
        for number, row in enumerate(rows, 1):
            if number > MAX_ROWS:
                raise ValueError("The snapshot exceeds the instrument row limit.")
            if len(row) != len(header):
                raise ValueError("Incomplete row or unexpected columns in instrument input.")
            entries.append(_project(dict(zip(header, row))))
        return _deduplicate(entries)
    except csv.Error:
        raise ValueError("Malformed instrument CSV.") from None


def _key(entry, source_id):
    if entry["conid"]:
        return "ibkr:" + entry["conid"]
    listing = tuple(entry[k] for k in ("ticker", "listing_exchange", "security_type", "currency"))
    if all(listing) and listing[2] in {"STK", "ADR", "ETF"}:
        return "listing:" + ":".join(listing)
    return "provisional:" + source_id + ":" + json.dumps(entry, sort_keys=True)


def _deduplicate(entries):
    """Coalesce compatible repeated rows without merging two distinct contracts."""
    contracts = {}
    for entry in entries:
        if entry["conid"]:
            listing = _key({**entry, "conid": None}, "")
            if listing.startswith("listing:"):
                contracts.setdefault(listing, set()).add(entry["conid"])
    unique = {}
    for entry in entries:
        key = _key(entry, "")
        if key in contracts:
            if len(contracts[key]) > 1:
                raise ValueError("A listing matches several contract IDs. Clarify the ambiguous row.")
            entry = {**entry, "conid": next(iter(contracts[key]))}
            key = _key(entry, "")
        previous = unique.get(key)
        if previous:
            if any(entry[f] and previous[f] and entry[f] != previous[f] for f in FIELDS):
                raise ValueError("Conflicting metadata for a repeated instrument identity.")
            entry = {f: entry[f] or previous[f] for f in FIELDS}
        unique[key] = entry
    return list(unique.values())


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _identity(conn, entry, source):
    # Directory matches enrich a submitted listing only where it has one unambiguous venue/class.
    key = _key(entry, source)
    existing = conn.execute("SELECT * FROM instruments WHERE identity_key=?", (key,)).fetchone()
    if existing and any(existing[f] and entry[f] and existing[f] != entry[f] for f in LISTING):
        raise ValueError("Conflicting security identity. Review the original listing.")
    values = dict(entry)
    if existing and entry["conid"]:
        for field in FIELDS:
            values[field] = values[field] or existing[field]
    matches = []
    if values["ticker"] and values["currency"] in (None, "USD"):
        matches = conn.execute(
            """SELECT venue,name,security_type FROM listing_directory
            WHERE source='nasdaq' AND ticker=? AND (? IS NULL OR venue=?)""",
            (values["ticker"], values["listing_exchange"], values["listing_exchange"]),
        ).fetchall()
    if len(matches) == 1:
        item = matches[0]
        if values["security_type"] in (None, item["security_type"]):
            values["listing_exchange"] = item["venue"]
            values["security_type"] = item["security_type"]
            values["currency"] = "USD"
    cik = name = None
    if values["security_type"] in ("STK", "ADR") and values["currency"] == "USD":
        matches = conn.execute(
            "SELECT cik,name FROM listing_directory WHERE source='sec' AND ticker=? AND venue=?",
            (values["ticker"], values["listing_exchange"]),
        ).fetchall()
        if len({r["cik"] for r in matches}) == 1:
            cik, name = matches[0]
    if existing and existing["cik"] and existing["cik"] != cik:
        # A changed issuer cannot take ownership of a historical listing's cases.
        return key, values, existing["cik"], existing["issuer_name"], "issuer_unverified"
    state = "resolved" if cik else "identified_listing" if all(values[f] for f in LISTING) else "provisional"
    return key, values, cik, name, state


def _save_instrument(conn, binding):
    key, values, cik, name, status = binding
    source = "sec" if cik else "nasdaq" if values["listing_exchange"] else None
    item = conn.execute("SELECT id FROM instruments WHERE identity_key=?", (key,)).fetchone()
    fields = (*FIELDS, "cik", "issuer_name", "resolution_status", "identity_source")
    data = [values[f] for f in FIELDS] + [cik, name, status, source]
    if item:
        conn.execute(
            "UPDATE instruments SET " + ",".join(f + "=?" for f in fields) + " WHERE id=?", (*data, item[0])
        )
        return item[0]
    ident = uid("instrument")
    conn.execute(
        "INSERT INTO instruments(id,identity_key,"
        + ",".join(fields)
        + ") VALUES("
        + ",".join("?" for _ in range(2 + len(fields)))
        + ")",
        (ident, key, *data),
    )
    return ident


def _members(conn, snapshot):
    return [
        _visible(r)
        for r in conn.execute(
            """SELECT i.*,m.position FROM watchlist_members m
        JOIN instruments i ON i.id=m.instrument_id WHERE m.snapshot_id=? ORDER BY m.position""",
            (snapshot,),
        )
    ]


def _visible(row):
    item = dict(row)
    if item["resolution_status"] == "issuer_unverified":
        item["cik"] = None
    return item


def _snapshot(conn, ident):
    if not ident:
        return None
    row = conn.execute(
        """SELECT id,watchlist_id,base_snapshot_id,received_at,accepted_at,complete,
        state,reason,content_hash FROM watchlist_snapshots WHERE id=?""",
        (ident,),
    ).fetchone()
    return dict(row) if row else None


def _activate(conn, ident, source_id, old, bindings):
    for pos, item in enumerate(bindings, 1):
        instrument_id = _save_instrument(conn, item)
        row = conn.execute("SELECT * FROM instruments WHERE id=?", (instrument_id,)).fetchone()
        conn.execute(
            "INSERT INTO watchlist_members VALUES(?,?,?,?)",
            (ident, pos, instrument_id, json.dumps(_visible(row), sort_keys=True)),
        )
    if old:
        conn.execute("UPDATE watchlist_snapshots SET state='superseded' WHERE id=?", (old,))
    conn.execute("UPDATE watchlist_snapshots SET state='active',accepted_at=? WHERE id=?", (now(), ident))
    conn.execute("UPDATE watchlists SET active_snapshot_id=? WHERE id=?", (ident, source_id))


def import_snapshot(conn, raw, *, complete, source_id="personal", name=None):
    if (
        not isinstance(source_id, str)
        or not 1 <= len(source_id) <= 100
        or any(ord(c) < 32 for c in source_id)
        or (name is not None and (not isinstance(name, str) or not 1 <= len(name.strip()) <= 160))
        or type(complete) is not bool
    ):
        raise ValueError("Invalid list name, source or completeness.")
    try:
        rows = _parse(raw)
        problem = ""
    except ValueError as exc:
        rows, problem = [], str(exc)
    with nullcontext() if conn.in_transaction else write(conn):
        conn.execute(
            """INSERT INTO watchlists(id,name) VALUES(?,?) ON CONFLICT(id)
            DO UPDATE SET name=coalesce(?,watchlists.name)""",
            (source_id, name or source_id, name),
        )
        source = conn.execute("SELECT * FROM watchlists WHERE id=?", (source_id,)).fetchone()
        old = source["active_snapshot_id"]
        digest = _hash(rows) if not problem else None
        try:
            bindings = [_identity(conn, e, source_id) for e in rows]
        except ValueError as exc:
            rows, bindings, problem, digest = [], [], str(exc), None
        binding_hash = _hash(bindings)
        previous = conn.execute(
            "SELECT * FROM watchlist_snapshots WHERE id=?", (source["last_snapshot_id"],)
        ).fetchone()
        if (
            previous
            and previous["content_hash"] == digest
            and previous["complete"] == int(complete)
            and previous["bindings_hash"] == binding_hash
            and (not problem or previous["reason"] == problem)
        ):
            return _snapshot(conn, previous["id"])
        prior = _members(conn, old)
        old_keys, new_keys = {i["identity_key"] for i in prior}, {b[0] for b in bindings}
        removed = old_keys - new_keys
        by_ticker = {}
        for _, values, *_ in bindings:
            by_ticker.setdefault(values["ticker"], []).append(values)
        weak = any(
            i["identity_key"] in removed and i["ticker"] and any(i[f] and not v[f] for f in ("conid", *LISTING))
            for i in prior
            for v in by_ticker.get(i["ticker"], [])
        )
        if problem:
            reason, state = problem, "rejected"
        elif not complete:
            reason, state = "Partial snapshot. Supply a complete list.", "candidate"
        elif not rows:
            reason, state = "Empty replacement requires confirmation.", "candidate"
        elif weak or any(b[-1] == "issuer_unverified" for b in bindings):
            reason, state = "The proposed identity binding changed. Review this snapshot.", "candidate"
        elif removed and len(removed) * 2 >= len(old_keys):
            reason, state = "Replacement removes at least half of active membership.", "candidate"
        else:
            reason, state = "", "active"
        ident = uid("snapshot")
        conn.execute(
            """INSERT INTO watchlist_snapshots(id,watchlist_id,base_snapshot_id,received_at,
            complete,state,reason,content_hash,bindings_hash,projected) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                ident,
                source_id,
                old,
                now(),
                int(complete),
                state,
                reason,
                digest,
                binding_hash,
                json.dumps(rows),
            ),
        )
        conn.execute("UPDATE watchlists SET last_snapshot_id=? WHERE id=?", (ident, source_id))
        if state == "active":
            _activate(conn, ident, source_id, old, bindings)
        return _snapshot(conn, ident)


def read_file(path):
    path = Path(path)
    with path.open("rb") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
            raise ValueError("Select a regular instrument file of at most 1 MiB.")
        raw = handle.read(MAX_BYTES + 1)
        after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ) or len(raw) != before.st_size:
        raise ValueError("The selected file changed during import.")
    return raw


def import_file(conn, path, *, complete, source_id="personal", name=None):
    return import_snapshot(conn, read_file(path), complete=complete, source_id=source_id, name=name)


def accept_candidate(conn, snapshot_id):
    with nullcontext() if conn.in_transaction else write(conn):
        row = conn.execute(
            """SELECT s.*,w.active_snapshot_id,w.last_snapshot_id FROM watchlist_snapshots s
            JOIN watchlists w ON w.id=s.watchlist_id WHERE s.id=?""",
            (snapshot_id,),
        ).fetchone()
        if not row:
            raise ValueError("Unknown snapshot.")
        if row["active_snapshot_id"] == snapshot_id:
            return _snapshot(conn, snapshot_id)
        if (
            not row["complete"]
            or row["state"] != "candidate"
            or row["last_snapshot_id"] != snapshot_id
            or row["active_snapshot_id"] != row["base_snapshot_id"]
        ):
            raise ValueError("Only the latest complete replacement can be confirmed.")
        bindings = [_identity(conn, e, row["watchlist_id"]) for e in json.loads(row["projected"])]
        if _hash(bindings) != row["bindings_hash"]:
            raise ValueError("Identity bindings changed. Import a fresh snapshot.")
        _activate(conn, snapshot_id, row["watchlist_id"], row["active_snapshot_id"], bindings)
        return _snapshot(conn, snapshot_id)


def reconcile_directory(conn):
    for row in conn.execute("""SELECT s.*,w.last_snapshot_id FROM watchlists w JOIN watchlist_snapshots s
            ON s.id=w.active_snapshot_id""").fetchall():
        bindings = [_identity(conn, e, row["watchlist_id"]) for e in json.loads(row["projected"])]
        signature = _hash(bindings)
        if signature == row["bindings_hash"]:
            continue
        ident = uid("snapshot")
        conn.execute(
            """INSERT INTO watchlist_snapshots(id,watchlist_id,base_snapshot_id,received_at,
            complete,state,reason,content_hash,bindings_hash,projected) VALUES(?,?,?,?,1,'active',?,?,?,?)""",
            (
                ident,
                row["watchlist_id"],
                row["id"],
                now(),
                "Listing directory updated.",
                row["content_hash"],
                signature,
                row["projected"],
            ),
        )
        _activate(conn, ident, row["watchlist_id"], row["id"], bindings)
        if row["last_snapshot_id"] == row["id"]:
            conn.execute("UPDATE watchlists SET last_snapshot_id=? WHERE id=?", (ident, row["watchlist_id"]))


def accepted_watchlist(conn, source_id, as_of):
    """Return the membership and listing identities actually accepted by this cutoff."""
    rows = conn.execute("SELECT id,name FROM watchlists WHERE id=?", (source_id,)).fetchall()
    if not rows:
        rows = conn.execute("SELECT id,name FROM watchlists WHERE name=?", (source_id,)).fetchall()
    if len(rows) != 1:
        raise ValueError("Choose an unambiguous named watchlist.")
    source = rows[0]
    snap = conn.execute(
        """SELECT id,accepted_at FROM watchlist_snapshots WHERE watchlist_id=?
        AND accepted_at<=? ORDER BY accepted_at DESC,rowid DESC LIMIT 1""",
        (source["id"], instant(as_of)),
    ).fetchone()
    if not snap:
        raise ValueError("No accepted watchlist snapshot at this cutoff.")
    members = [
        {**json.loads(r["identity_at_acceptance"]), "position": r["position"]}
        for r in conn.execute(
            "SELECT position,identity_at_acceptance FROM watchlist_members WHERE snapshot_id=? ORDER BY position",
            (snap["id"],),
        )
    ]
    return {**dict(source), "snapshot_id": snap["id"], "accepted_at": snap["accepted_at"], "members": members}


def watchlist(conn):
    result = []
    for row in conn.execute("SELECT * FROM watchlists ORDER BY rowid"):
        members = _members(conn, row["active_snapshot_id"])
        result.append(
            {**dict(row), "last_snapshot": _snapshot(conn, row["last_snapshot_id"]), "members": members}
        )
    return {"watchlists": result}


def active_instruments(conn):
    return [
        _visible(r)
        for r in conn.execute("""SELECT DISTINCT i.* FROM instruments i
        JOIN watchlist_members m ON m.instrument_id=i.id JOIN watchlists w ON w.active_snapshot_id=m.snapshot_id
        ORDER BY i.id""")
    ]

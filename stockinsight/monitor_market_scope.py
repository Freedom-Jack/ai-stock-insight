"""Read-only Client Portal mirror and source health for phase-one monitoring."""

import hashlib
import json
import math
import os
import re
import ssl
from datetime import datetime, timedelta
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlencode

from . import universe
from .db import instant, uid, write
from .providers import SourceError, _retry_at


SCHEMA = """
CREATE TABLE monitor_market_sources (
 source TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL, attempted_at TEXT,
 successful_at TEXT, next_due TEXT NOT NULL, lease TEXT, failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE monitor_held_contracts (
 conid TEXT PRIMARY KEY, ticker TEXT, listing_exchange TEXT, security_type TEXT, currency TEXT
);
CREATE TABLE monitor_position_snapshot (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), account_ref TEXT NOT NULL, observed_at TEXT NOT NULL
);
"""


def _later(stamp, seconds):
    return instant((datetime.fromisoformat(stamp) + timedelta(seconds=seconds)).isoformat())


def request_json(host, path, headers=None, *, local=False):
    # No redirects or proxy. Credential headers only go to the fixed origin.
    context = ssl.create_default_context(cafile=os.getenv("STOCKINSIGHT_IBKR_CA_FILE") if local else None)
    con = HTTPSConnection(host, port=5000 if local else 443, timeout=6, context=context)
    try:
        con.request("GET", path, headers={"Accept": "application/json", **(headers or {})})
        response = con.getresponse()
        if response.status != 200:
            status = {401: "reauth_required", 403: "access_denied", 429: "rate_limited"}.get(response.status, "unavailable")
            raise SourceError(status, f"HTTP {response.status}", _retry_at(response.getheader("Retry-After"))
                              if response.status in (429, 503) else None)
        body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise ValueError("Response exceeds limit.")
        return json.loads(body)
    except (OSError, HTTPException):
        raise SourceError("unavailable", "Verified HTTPS request failed.") from None
    finally:
        con.close()


def _claim(db, source, stamp):
    row = db.execute("SELECT next_due FROM monitor_market_sources WHERE source=?", (source,)).fetchone()
    if row and row[0] > stamp:
        return None
    token = uid("lease")
    with write(db):
        changed = db.execute("""INSERT INTO monitor_market_sources
            (source,state,detail,attempted_at,next_due,lease) VALUES (?,'starting','',?,?,?)
            ON CONFLICT(source) DO UPDATE SET attempted_at=excluded.attempted_at,
            next_due=excluded.next_due,lease=excluded.lease WHERE monitor_market_sources.next_due<=excluded.attempted_at""",
            (source, stamp, _later(stamp, 180), token)).rowcount
    return token if changed else None


def run_source(db, source, stamp, interval, fetch, save):
    """Perform HTTP outside the write transaction. A late worker cannot replace fresher results."""
    token = _claim(db, source, stamp)
    if not token:
        return
    failure = None
    try:
        packet = fetch()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        failure = exc
    with write(db) as seq:
        previous = db.execute("SELECT * FROM monitor_market_sources WHERE source=? AND lease=?", (source, token)).fetchone()
        if previous is None:
            return
        retry_at = None
        if failure is None:
            db.execute("SAVEPOINT market_payload")
            try:
                state, detail, *retry = save(packet, seq)
                retry_at = retry[0] if retry else None
            except (KeyError, ValueError, TypeError, OverflowError) as exc:
                db.execute("ROLLBACK TO market_payload")
                failure = exc
            finally:
                db.execute("RELEASE market_payload")
        failures = previous["failures"] + 1 if failure else 0
        delay = interval if not failure else min(3600, interval * 2 ** min(failures, 5))
        due = max(_later(stamp, delay), retry_at or "")
        if failure:
            state, detail = "invalid_response", "Incomplete or invalid source data. Last complete snapshot retained."
            if isinstance(failure, SourceError):
                state, detail = failure.status, str(failure)
                due = max(due, failure.retry_at or due)
            if source.startswith("ibkr-watch-"):
                db.execute("UPDATE watchlist_sources SET status=? WHERE id=? AND mode='ibkr_web_api'",
                           ("reauth_required" if state == "reauth_required" else "stale", source))
        successful = stamp if state in {"ok", "partial_coverage", "needs_review"} else previous["successful_at"]
        db.execute("""UPDATE monitor_market_sources SET state=?,detail=?,successful_at=?,next_due=?,lease=NULL,
                   failures=? WHERE source=?""", (state, detail, successful, due, failures, source))
        quiet = {"starting", "unconfigured", "outside_regular_session", "empty_scope", "ok"}
        if previous["state"] != state and (state not in quiet or
                state == "ok" and previous["state"] not in quiet):
            from .monitor_stream import record
            record(db, source, {"external_id": "health", "kind": "source_health",
                   "title": f"{source}: {state}", "summary": detail, "url": None, "status": state},
                   received_at=stamp, reason="Monitoring source health transition")


def _broker_get(path):
    return request_json("localhost", "/v1/api" + path, local=True)


def _ref(text):
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def _empty_or_fields(raw):
    if not isinstance(raw, dict):
        raise ValueError("Invalid instrument row.")
    conid = raw.get("conid") or raw.get("C")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", str(conid)):
        raise ValueError("Missing contract identity.")
    if raw.get("C") is not None and str(raw["C"]) != str(conid):
        raise ValueError("Conflicting contract identifiers.")
    mapped = {"ticker": raw.get("ticker"), "conid": str(conid),
              "security_type": raw.get("assetClass") or raw.get("ST"),
              "listing_exchange": raw.get("listingExchange"), "currency": raw.get("currency")}
    # Derivative localSymbols can exceed the stock ticker grammar. Keep their exact
    # contract IDs visible, but never route them to a US equity feed by a guessed symbol.
    if mapped["security_type"] not in {"STK", "ADR", "ETF", None}:
        mapped["ticker"] = None
    if any(v is not None and not isinstance(v, str) for v in mapped.values()):
        raise ValueError("Invalid contract metadata.")
    result = universe._project({"conid": str(conid)})
    for key, value in mapped.items():
        if key != "conid" and value:
            try:
                result[key] = universe._project({"conid": str(conid), key: value})[key]
            except ValueError:
                # Keep the broker's exact contract in scope. Unrepresentable
                # symbols or venues cannot be used for a US stock price lookup.
                continue
    return result


def read_watchlist(list_id, get, db, stamp):
    packet = get("/iserver/watchlist?" + urlencode({"id": list_id}))
    if (not isinstance(packet, dict) or str(packet.get("id")) != list_id or
            not isinstance(packet.get("instruments"), list) or len(packet["instruments"]) > universe.MAX_ROWS or
            packet.get("error") or packet.get("truncated") or packet.get("hasMore") or packet.get("nextPage")):
        raise ValueError("Incomplete selected watchlist.")
    rows = universe._deduplicate([_empty_or_fields(row) for row in packet["instruments"]])
    pending = []
    for entry in rows:
        if all(entry[k] for k in universe.LISTING):
            continue
        stored = db.execute("SELECT * FROM instruments WHERE provider_namespace='ibkr' AND conid=?",
                            (entry["conid"],)).fetchone()
        if stored and all(not entry[k] or entry[k] == stored[k] for k in universe.LISTING):
            for k in universe.LISTING:
                entry[k] = entry[k] or stored[k]
        if entry["security_type"] in (None, "STK", "ETF", "ADR") and not all(entry[k] for k in universe.LISTING):
            pending.append(entry)
    if pending:
        # Initial list requests can contain only contract IDs. Resolve a bounded
        # rotating group on each refresh through exact, read-only contract lookup.
        start = int(datetime.fromisoformat(stamp).timestamp() // 900) * 4 % len(pending)
        for entry in (pending[start:] + pending[:start])[:4]:
            info = get(f"/iserver/contract/{entry['conid']}/info")
            if not isinstance(info, dict) or str(info.get("con_id")) != entry["conid"]:
                raise ValueError("Incomplete contract lookup.")
            venue = info.get("exchange")
            projected = _empty_or_fields({"conid": info["con_id"], "ticker": info.get("local_symbol") or info.get("symbol"),
                "assetClass": info.get("instrument_type"), "currency": info.get("currency"),
                "listingExchange": venue if venue != "SMART" else None})
            for k in universe.LISTING:
                if entry[k] and projected[k] and entry[k] != projected[k]:
                    raise ValueError("Conflicting broker contract details.")
                entry[k] = entry[k] or projected[k]
    return rows


def read_positions(account, get):
    if not re.fullmatch(r"[A-Za-z0-9]{2,30}", account):
        raise ValueError("Invalid private account selector.")
    accounts = get("/portfolio/accounts")
    if not isinstance(accounts, list) or not any(isinstance(a, dict) and a.get("id") == account for a in accounts):
        raise SourceError("access_denied", "Selected account unavailable. Last snapshot retained.")
    result, seen = [], set()
    for page in range(universe.MAX_ROWS // 100 + 1):
        rows = get(f"/portfolio/{account}/positions/{page}")
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("Invalid positions page.")
        for row in rows:
            entry = _empty_or_fields(row)
            amount = row.get("position")
            if (row.get("acctId", account) != account or entry["conid"] in seen or
                    type(amount) not in (float, int) or not math.isfinite(amount)):
                raise ValueError("Incomplete positions or account mismatch.")
            seen.add(entry["conid"])
            if amount:
                result.append(entry)
        if len(rows) < 100 and len(seen) <= universe.MAX_ROWS:
            return result
    raise ValueError("Position snapshot exceeded capacity.")


def sync(db, stamp, *, get=_broker_get):
    selected = os.getenv("STOCKINSIGHT_IBKR_WATCHLIST_IDS", "")
    for list_id in dict.fromkeys(value.strip() for value in selected.split(",") if value.strip()):
        source = "ibkr-watch-" + _ref(list_id)

        def save_list(rows, seq):
            snap = universe._store_snapshot(db, rows, source, "ibkr_web_api", True, "", commit_seq=seq)
            db.execute("UPDATE watchlist_sources SET external_list_id=? WHERE id=?", (list_id, source))
            if snap["state"] == "rejected":
                raise ValueError("Invalid membership.")
            if snap["state"] == "complete":
                db.execute("UPDATE watchlist_sources SET status='ready' WHERE id=?", (source,))
            return ("ok", "Complete watchlist mirror.") if snap["state"] == "complete" else ("needs_review", snap["reason"])

        run_source(db, source, stamp, 900, lambda: read_watchlist(list_id, get, db, stamp), save_list)
    account = os.getenv("STOCKINSIGHT_IBKR_POSITIONS_ACCOUNT")
    if account:
        def save_positions(rows, seq):
            db.execute("DELETE FROM monitor_held_contracts")
            keys = ("conid", "ticker", "listing_exchange", "security_type", "currency")
            db.executemany("INSERT INTO monitor_held_contracts VALUES(?,?,?,?,?)",
                           [tuple(entry[k] for k in keys) for entry in rows])
            db.execute("INSERT OR REPLACE INTO monitor_position_snapshot VALUES(1,?,?)", (_ref(account), stamp))
            return "ok", "Complete broker positions. Only instrument identities retained."

        run_source(db, "ibkr-positions", stamp, 900, lambda: read_positions(account, get), save_positions)


def scope(db):
    """Keep instrument-level identity and role even when the symbol cannot be routed."""
    watched = universe.active_instruments(db)
    output = [{**r, "symbol": r["ticker"], "roles": ["watchlist"]} for r in watched]
    account = os.getenv("STOCKINSIGHT_IBKR_POSITIONS_ACCOUNT")
    if not account or not db.execute("SELECT 1 FROM monitor_position_snapshot WHERE account_ref=?", (_ref(account),)).fetchone():
        return output
    by_contract = {r["conid"]: r for r in output if r["conid"]}
    for row in db.execute("SELECT * FROM monitor_held_contracts ORDER BY conid"):
        entry = dict(row)
        existing = by_contract.get(entry["conid"])
        if existing and any(existing[k] and entry[k] and existing[k] != entry[k] for k in universe.LISTING):
            # Conflicting listing metadata for one broker contract invalidates price routing.
            existing["roles"].append("holding")
            existing["identity_conflict"] = True
            existing["cik"] = None
            continue
        if not existing:
            matches = [r for r in output if not r["conid"] and all(
                r[k] and r[k] == entry[k] for k in universe.LISTING)]
            existing = matches[0] if len(matches) == 1 else None
        if existing:
            existing["roles"].append("holding")
            for key in ("conid", *universe.LISTING):
                existing[key] = existing[key] or entry[key]
            existing["symbol"] = existing["ticker"]
            continue
        prior = db.execute("""SELECT resolution_status FROM instruments WHERE provider_namespace='ibkr'
                              AND conid=?""", (entry["conid"],)).fetchone()
        issuer = universe._issuer(entry)
        mapped = db.execute("SELECT cik FROM sec_directory_listings WHERE ticker=? AND exchange=?",
                            (entry["ticker"], entry["listing_exchange"])).fetchone() if (
                                entry["security_type"] == "STK" and entry["currency"] == "USD") else None
        cik = mapped[0] if mapped else issuer[1] if issuer else None
        if prior and prior[0] == "issuer_unverified":
            cik = None
        output.append({**entry, "id": "ibkr:" + entry["conid"], "symbol": entry["ticker"],
                       "cik": cik, "roles": ["holding"]})
    return output

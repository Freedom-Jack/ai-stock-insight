"""Match watched US common stocks to issuer-specific EDGAR routes."""

import hashlib
import json
from datetime import datetime, timedelta

from . import evidence, providers, sources_calendar
from .db import is_fixture, now, uid, write
from .filing_passages import ARCHIVE_HOST

PATH = "/files/company_tickers_exchange.json"
URL = "https://" + ARCHIVE_HOST + PATH
SCHEMA = """
CREATE TABLE sec_directory_listings(
    exchange TEXT NOT NULL, ticker TEXT NOT NULL, cik TEXT NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY(exchange,ticker)
);
CREATE TABLE sec_directory_bindings(
    instrument_id TEXT PRIMARY KEY REFERENCES instruments, check_id TEXT NOT NULL REFERENCES source_checks
);
"""

_VENUE = "coalesce(i.listing_exchange,i.directory_exchange)"
_WATCHED = f"""coalesce(i.security_type,i.directory_security) IN ('STK','ADR','UNCLASSIFIED') AND
              (i.currency='USD' OR (i.currency IS NULL AND i.directory_exchange IS NOT NULL))
              AND {_VENUE} IN ('NASDAQ','NYSE')
              AND i.ticker IS NOT NULL AND EXISTS(SELECT 1 FROM source_memberships m
              WHERE m.instrument_id=i.id AND m.status='active')"""
_MATCHES = f"""SELECT i.id,d.name,d.cik FROM instruments i JOIN sec_directory_listings d
              ON d.exchange={_VENUE} AND d.ticker=i.ticker
              WHERE (i.company_id IS NULL OR (i.resolution_status='issuer_unverified' AND EXISTS
              (SELECT 1 FROM companies c WHERE c.id=i.company_id AND c.cik=d.cik))) AND """ + _WATCHED


def _parse(raw):
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("fields") != ["cik", "name", "ticker", "exchange"]:
        raise ValueError("Unexpected SEC directory fields.")
    rows = data.get("data")
    if not isinstance(rows, list) or len(rows) > 50_000:
        raise ValueError("Unexpected SEC directory size.")
    matches = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("Invalid SEC directory row.")
        cik, name, ticker, exchange = row
        if exchange not in ("Nasdaq", "NYSE"):
            continue
        if (
            type(cik) is not int or not 0 < cik < 10**10
            or not isinstance(name, str) or not name.strip()
            or not isinstance(ticker, str) or not ticker
        ):
            raise ValueError("Incomplete SEC directory identity.")
        key = (exchange.upper(), ticker)
        identity = (f"{cik:010d}", name)
        if key not in matches:
            matches[key] = identity
        elif matches[key] is not None and matches[key][0] != identity[0]:
            matches[key] = None
    if not matches:
        raise ValueError("No identifiable SEC listings.")
    return [(*key, *identity) for key, identity in matches.items() if identity is not None]


def last_check(db):
    return db.execute(
        """SELECT id,status,started_at,finished_at,retry_at,detail FROM source_checks WHERE provider='sec_directory'
           ORDER BY started_at DESC,rowid DESC LIMIT 1"""
    ).fetchone()


def _due(check, stamp):
    if check is None:
        return True
    if check["retry_at"] and check["retry_at"] > stamp:
        return False
    delay = timedelta(days=1) if check["status"] == "ok" else timedelta(minutes=15)
    previous = datetime.fromisoformat(check["finished_at"] or check["started_at"])
    return datetime.fromisoformat(stamp) >= previous + delay


def issuer_gap(item, sec_ready, check):
    if item["resolution_status"] == "issuer_unverified":
        return "The SEC directory no longer confirms the saved issuer for this listing. Issuer checks are paused."
    if item["cik"]:
        company_sources = sources_calendar.recommended(item).keys() - {"fed_calendar", "bls_calendar"}
        if company_sources:
            return None
    if not all(item[k] for k in ("ticker", "listing_exchange", "security_type", "currency")):
        fields = [k for k in ("ticker","listing_exchange","security_type","currency") if not item[k]]
        return "No unique supported directory match. Supply " + ", ".join(fields) + " in a complete watchlist snapshot."
    if item["security_type"] == "ETF" and item.get("directory_name"):
        return "Exchange-listed fund verified. Fund-specific issuer filings are outside current EDGAR coverage."
    if not item["cik"] and (
        item["security_type"] not in {"STK","ADR","UNCLASSIFIED"} or item["currency"] != "USD"
        or item["listing_exchange"] not in ("NASDAQ", "NYSE")
    ):
        return "Issuer lookup needs a supported US listing and a unique SEC ticker and venue match."
    if not sec_ready:
        return "Configure STOCKINSIGHT_SEC_CONTACT to enable issuer checks through EDGAR."
    if check and check["status"] not in ("running", "ok"):
        return "SEC directory lookup is unavailable. The desk will retry."
    return "Awaiting a unique ticker and exchange match in the SEC directory."


def _bind(db, seq, check_id, stamp):
    # Only first-time matches can assign a company. Later directory changes may
    # withdraw its routes, but cannot transfer the listing's dossier to a new CIK.
    for item in db.execute(_MATCHES).fetchall():
        db.execute(
            "INSERT INTO companies VALUES(?,?,?,?,?) ON CONFLICT(cik) DO NOTHING",
            (uid("company"), item["name"], item["cik"], URL, seq),
        )
        db.execute(
            """UPDATE instruments SET company_id=(SELECT id FROM companies WHERE cik=?),
               resolution_status='resolved',updated_at=?,commit_seq=? WHERE id=?""",
            (item["cik"], stamp, seq, item["id"]),
        )
        db.execute("INSERT OR REPLACE INTO sec_directory_bindings VALUES(?,?)", (item["id"], check_id))


def tick(db):
    contact = providers.sec_contact()
    if not contact or is_fixture(db):
        return
    candidate = db.execute(
        """SELECT i.id FROM instruments i LEFT JOIN sec_directory_bindings b ON b.instrument_id=i.id
           WHERE (i.company_id IS NULL OR b.instrument_id IS NOT NULL) AND """ + _WATCHED + " LIMIT 1"
    ).fetchone()
    if not candidate:
        from . import customer_research, goals
        candidate=next((listing for p in customer_research._plans(db) for listing in goals.listings(db,p["scope"]) if listing["cik"]),None)
        if not candidate:
            return
    check = last_check(db)
    if not _due(check, now()):
        if check["status"] == "ok" and db.execute(_MATCHES + " LIMIT 1").fetchone():
            with write(db) as seq:
                current = last_check(db)
                if current["status"] == "ok" and not _due(current, now()):
                    _bind(db, seq, current["id"], now())
                    return True
        return
    claim = evidence.claim_public(
        db, candidate["id"], "sec_directory", ARCHIVE_HOST,
        if_due=lambda stamp: _due(last_check(db), stamp),
    )
    if "receipt_id" not in claim:
        return
    check_id = claim["receipt_id"]
    status, retry_at = "ok", None
    try:
        raw = providers._fetch(ARCHIVE_HOST, PATH, headers={"User-Agent": "StockInsight/1.0 " + contact})
        listings = _parse(raw)
        detail = f"{len(listings)} unique Nasdaq/NYSE listings. SHA-256 {hashlib.sha256(raw).hexdigest()}"
    except providers.SourceError as exc:
        status, detail, retry_at = exc.status, str(exc), exc.retry_at
    except (ValueError, RecursionError):
        status, detail = "error", "The SEC directory failed identity or schema validation."
    with write(db) as seq:
        stamp = now()
        if last_check(db)["id"] != check_id:
            status, detail = "unavailable", "Superseded by a newer SEC directory check."
        if status == "ok":
            db.execute("DELETE FROM sec_directory_listings")
            db.executemany("INSERT INTO sec_directory_listings VALUES(?,?,?,?)", listings)
            db.execute(
                f"""WITH verified AS (
                       SELECT i.id, CASE WHEN d.cik IS NULL THEN 'issuer_unverified' ELSE 'resolved' END AS status
                       FROM sec_directory_bindings b JOIN instruments i ON i.id=b.instrument_id
                       JOIN companies c ON c.id=i.company_id LEFT JOIN sec_directory_listings d
                       ON d.exchange={_VENUE} AND d.ticker=i.ticker AND d.cik=c.cik)
                   UPDATE instruments SET resolution_status=v.status,updated_at=?,commit_seq=?
                   FROM verified v WHERE instruments.id=v.id AND instruments.resolution_status<>v.status""",
                (stamp, seq),
            )
            _bind(db, seq, check_id, stamp)
        db.execute(
            """UPDATE source_checks SET status=?,detail=?,finished_at=?,retry_at=?,commit_seq=? WHERE id=?""",
            (status, detail, stamp, retry_at, seq, check_id),
        )
    return True

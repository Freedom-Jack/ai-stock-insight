"""Source adapters for public listing directories and selected read-only watchlists."""

import csv
import hashlib
import io
import json
import os
import re
import ssl
from datetime import datetime
from functools import partial
from http.client import HTTPSConnection
from urllib.parse import urlencode, urlsplit

from . import market_feeds, monitor_catalog, session_prices, universe
from .db import now

NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt"
SEC_URL = "https://www.sec.gov/files/company_tickers_exchange.json"


class SourceHTTPError(ValueError):
    def __init__(self, status, retry_after=None):
        super().__init__(f"Source HTTP {status}")
        self.status = status
        self.retry_after = retry_after


class MissingSECContact(ValueError):
    pass


def get_bytes(url, *, local=False, limit=3_000_000, accept_gzip=False):
    target = urlsplit(url)
    if target.scheme != "https" or target.hostname not in {
        "www.sec.gov",
        "data.sec.gov",
        "api.crossref.org",
        "www.nasdaqtrader.com",
        "localhost",
    }:
        raise ValueError("Unrecognized source host.")
    is_sec = target.hostname in ("www.sec.gov", "data.sec.gov")
    contact = os.getenv("STOCKINSIGHT_SEC_CONTACT", "")
    if is_sec and not re.fullmatch(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}", contact):
        raise MissingSECContact("Configure STOCKINSIGHT_SEC_CONTACT for EDGAR.")
    headers = {"User-Agent": "StockInsight/1.0" + (" " + contact if is_sec else "")}
    if accept_gzip:
        # Keep the exact encoded response for archival. The recipient bounds decoding separately.
        headers["Accept-Encoding"] = "gzip"
    context = ssl.create_default_context(cafile=os.getenv("STOCKINSIGHT_IBKR_CA_FILE") if local else None)
    conn = HTTPSConnection(target.hostname, target.port or 443, timeout=8, context=context)
    try:
        conn.request("GET", target.path + ("?" + target.query if target.query else ""), headers=headers)
        reply = conn.getresponse()
        if reply.status != 200:
            raise SourceHTTPError(reply.status, reply.getheader("Retry-After"))
        raw = reply.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Source exceeds the configured size limit.")
        return raw
    finally:
        conn.close()


def _broker_get(path):
    return json.loads(get_bytes("https://localhost:5000/v1/api" + path, local=True))


VENUES = {"Q": "NASDAQ", "N": "NYSE", "P": "ARCA", "A": "AMEX", "Z": "BATS", "V": "IEX"}


def nasdaq_rows(raw):
    lines = raw.decode("utf-8-sig").splitlines()
    if len(lines) < 3 or not lines[-1].startswith("File Creation Time:"):
        raise ValueError("Incomplete Nasdaq Trader directory.")
    rows = csv.DictReader(lines[:-1], delimiter="|")
    required = {"Nasdaq Traded", "Test Issue", "Symbol", "Listing Exchange", "Security Name", "ETF"}
    if not required.issubset(rows.fieldnames or ()):
        raise ValueError("Unexpected exchange directory columns.")
    result = []
    for r in rows:
        if r["Test Issue"] != "N" or r["Nasdaq Traded"] != "Y":
            continue
        name = r["Security Name"].strip()
        security = None
        if r["ETF"] == "Y":
            security = "ETF"
        elif re.search(r"\b(?:depositary (?:receipts?|shares)|ADS|ADR)\b", name, re.I):
            security = "ADR"
        elif re.search(
            r"\b(?:common (?:stock|shares|units)|ordinary shares|shares of beneficial interest)\b", name, re.I
        ):
            security = "STK"
        result.append((r["Symbol"], VENUES.get(r["Listing Exchange"], r["Listing Exchange"]), security, name))
    if not result:
        raise ValueError("Empty exchange directory.")
    return result


def sec_rows(raw):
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
            type(cik) is not int
            or not 0 < cik < 10**10
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(ticker, str)
            or not ticker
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


def _empty_or_fields(raw):
    if not isinstance(raw, dict):
        raise ValueError("Invalid instrument row.")
    conid = raw.get("conid") or raw.get("C")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", str(conid)):
        raise ValueError("Missing contract identity.")
    if raw.get("C") is not None and str(raw["C"]) != str(conid):
        raise ValueError("Conflicting contract identifiers.")
    mapped = {
        "ticker": raw.get("ticker"),
        "conid": str(conid),
        "security_type": raw.get("assetClass") or raw.get("ST"),
        "listing_exchange": raw.get("listingExchange"),
        "currency": raw.get("currency"),
    }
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
    if (
        not isinstance(packet, dict)
        or str(packet.get("id")) != list_id
        or not isinstance(packet.get("instruments"), list)
        or len(packet["instruments"]) > universe.MAX_ROWS
        or packet.get("error")
        or packet.get("truncated")
        or packet.get("hasMore")
        or packet.get("nextPage")
    ):
        raise ValueError("Incomplete selected watchlist.")
    rows = universe._deduplicate([_empty_or_fields(row) for row in packet["instruments"]])
    pending = []
    for entry in rows:
        if all(entry[k] for k in universe.LISTING):
            continue
        stored = db.execute("SELECT * FROM instruments WHERE conid=?", (entry["conid"],)).fetchone()
        if stored and all(not entry[k] or entry[k] == stored[k] for k in universe.LISTING):
            for k in universe.LISTING:
                entry[k] = entry[k] or stored[k]
        if entry["security_type"] in (None, "STK", "ETF", "ADR") and not all(
            entry[k] for k in universe.LISTING
        ):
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
            projected = _empty_or_fields(
                {
                    "conid": info["con_id"],
                    "ticker": info.get("local_symbol") or info.get("symbol"),
                    "assetClass": info.get("instrument_type"),
                    "currency": info.get("currency"),
                    "listingExchange": venue if venue != "SMART" else None,
                }
            )
            for k in universe.LISTING:
                if entry[k] and projected[k] and entry[k] != projected[k]:
                    raise ValueError("Conflicting broker contract details.")
                entry[k] = entry[k] or projected[k]
    return rows


def _fetch_directory(db, kind):
    return nasdaq_rows(get_bytes(NASDAQ_URL)) if kind == "nasdaq" else sec_rows(get_bytes(SEC_URL))


def _apply_directory(db, rows, kind):
    stamp = now()
    if kind == "sec":
        entries = [(kind, ticker, venue, name, None, cik, stamp) for venue, ticker, cik, name in rows]
    else:
        entries = [(kind, ticker, venue, name, security, None, stamp) for ticker, venue, security, name in rows]
    if not entries:
        raise ValueError("Empty issuer directory.")
    db.execute("DELETE FROM listing_directory WHERE source=?", (kind,))
    db.executemany("INSERT OR IGNORE INTO listing_directory VALUES(?,?,?,?,?,?,?)", entries)
    universe.reconcile_directory(db)


def _fetch_ibkr(db, list_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", list_id):
        raise ValueError("Invalid IBKR watchlist selector.")
    return read_watchlist(list_id, _broker_get, db, now())


def _apply_ibkr(db, entries, source, list_id):
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=universe.FIELDS)
    writer.writeheader()
    writer.writerows(entries)
    outcome = universe.import_snapshot(
        db, text.getvalue().encode(), complete=True, source_id=source, name="IBKR " + list_id
    )
    if outcome["state"] == "rejected":
        raise ValueError(outcome["reason"])
    return outcome


def _fetch_file(db, path):
    return universe.read_file(path)


def _apply_file(db, raw, source):
    outcome = universe.import_snapshot(db, raw, complete=True, source_id=source)
    if outcome["state"] == "rejected":
        raise ValueError(outcome["reason"])
    return outcome


def sources(listings=None):
    from . import funds
    need_directory = listings is None or any(
        row.get("currency") in (None, "USD") and
        (not row.get("listing_exchange") or monitor_catalog.VENUE_REGION.get(row["listing_exchange"]) == "US")
        for row in listings)
    result = [
        (
            "nasdaq-listings",
            86400,
            partial(_fetch_directory, kind="nasdaq"),
            partial(_apply_directory, kind="nasdaq"),
        )
    ] if need_directory else []
    if listings and market_feeds.alpaca_headers() and any(monitor_catalog.us_listing(row) for row in listings):
        result.append(("alpaca_iex", 60, market_feeds.latest_trades, market_feeds.save_trades))
    if listings and session_prices.enabled() and any(session_prices.eligible(row) for row in listings):
        result.append((session_prices.KEY,session_prices.SOURCE.interval,session_prices.fetch,session_prices.save))
    if need_directory and os.getenv("STOCKINSIGHT_SEC_CONTACT", "").strip():
        result.append(
            (
                "sec-directory",
                86400,
                partial(_fetch_directory, kind="sec"),
                partial(_apply_directory, kind="sec"),
            )
        )
    if listings:
        result.extend(funds.checks(listings))
    for ident in dict.fromkeys(
        k.strip() for k in os.getenv("STOCKINSIGHT_IBKR_WATCHLIST_IDS", "").split(",") if k.strip()
    ):
        source = "ibkr-watch-" + hashlib.sha256(ident.encode()).hexdigest()[:20]
        result.append(
            (
                source,
                900,
                partial(_fetch_ibkr, list_id=ident),
                partial(_apply_ibkr, source=source, list_id=ident),
            )
        )
    filename = os.getenv("STOCKINSIGHT_WATCHLIST_FILE")
    if filename:
        source = os.getenv("STOCKINSIGHT_WATCHLIST_NAME") or "file-watchlist"
        result.append(
            ("watchlist-file", 60, partial(_fetch_file, path=filename), partial(_apply_file, source=source))
        )
    return result

"""Resolve ticker-only watch entries locally against the US consolidated exchange directory."""

import csv
import re

from . import impact_listings, monitor_market_scope, providers
from .db import is_fixture, now

SCHEMA = """
CREATE TABLE exchange_listings(symbol TEXT NOT NULL, venue TEXT NOT NULL, security TEXT, name TEXT NOT NULL,
    PRIMARY KEY(symbol,venue,name));
ALTER TABLE instruments ADD COLUMN directory_exchange TEXT;
ALTER TABLE instruments ADD COLUMN directory_security TEXT;
ALTER TABLE instruments ADD COLUMN directory_name TEXT;
"""
VENUES = {"Q": "NASDAQ", "N": "NYSE", "P": "ARCA", "A": "AMEX", "Z": "BATS", "V": "IEX"}


def parse(raw):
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
        elif re.search(r"\b(?:common (?:stock|shares|units)|ordinary shares|shares of beneficial interest)\b", name, re.I):
            security = "STK"
        result.append((r["Symbol"], VENUES.get(r["Listing Exchange"], r["Listing Exchange"]), security, name))
    if not result:
        raise ValueError("Empty exchange directory.")
    return result


def reconcile(db, seq, stamp):
    """Keep original snapshot identity keys intact when the user reimports a ticker."""
    for row in db.execute("""SELECT i.* FROM instruments i WHERE i.ticker IS NOT NULL
            AND (i.listing_exchange IS NULL OR i.security_type IS NULL OR i.currency IS NULL)
            AND EXISTS(SELECT 1 FROM source_memberships m WHERE m.instrument_id=i.id AND m.status='active')""").fetchall():
        matches = db.execute("""SELECT * FROM exchange_listings WHERE symbol=? AND (? IS NULL OR venue=?)""",
                             (row["ticker"], row["listing_exchange"], row["listing_exchange"])).fetchall()
        match = matches[0] if len(matches) == 1 else None
        security = (row["security_type"] or match["security"] or "UNCLASSIFIED") if match else None
        if (not match or row["currency"] not in (None, "USD")
                or (match["security"] and match["security"] != security)):
            venue, security, name = None, None, None
        else:
            venue, name = match["venue"], match["name"]
        if (venue, security, name) != (row["directory_exchange"], row["directory_security"], row["directory_name"]):
            db.execute("""UPDATE instruments SET directory_exchange=?,directory_security=?,directory_name=?,
                       resolution_status=?,updated_at=?,commit_seq=? WHERE id=?""",
                       (venue, security, name, "issuer_unverified" if row["company_id"] else
                        ("identified_listing" if venue else "provisional"), stamp, seq, row["id"]))


def tick(db):
    if is_fixture(db) or not db.execute("""SELECT 1 FROM instruments i JOIN source_memberships m
            ON m.instrument_id=i.id WHERE m.status='active' AND i.ticker IS NOT NULL
            AND (i.listing_exchange IS NULL OR i.security_type IS NULL OR i.currency IS NULL) LIMIT 1""").fetchone():
        return
    stamp = now()

    def save(rows, seq):
        db.execute("DELETE FROM exchange_listings")
        db.executemany("INSERT OR IGNORE INTO exchange_listings VALUES(?,?,?,?)", rows)
        reconcile(db, seq, stamp)
        return "ok", f"Checked {len(rows)} exchange-listed securities."

    return monitor_market_scope.run_source(db, "us-listing-directory", stamp, 86400,
        lambda: parse(providers._fetch(impact_listings.HOST, impact_listings.PATH, limit=2_200_000)), save)

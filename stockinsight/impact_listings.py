"""Match names against the current public US equity directory without transmitting names."""

import csv
import re
import time

from . import providers
from .db import now
from .portfolio_bulk import EXCHANGE_NAMES


HOST = "www.nasdaqtrader.com"
PATH = "/dynamic/SymDir/nasdaqtraded.txt"
URL = "https://" + HOST + PATH
_cached = None
_COMMON = re.compile(r"\s+(?:-\s+)?(?:Class\s+[A-Z0-9]+\s+)?(?:Voting\s+|Non[- ]Voting\s+)?"
                     r"(?:Common (?:Stock|Shares)|Ordinary Shares)(?:,?\s+\$[\d.]+\s+par value.*?)?\.?$", re.I)


def load(fetch, deadline):
    global _cached
    if fetch is providers._fetch_response and _cached and time.monotonic() < _cached[0]:
        return _cached[1], True
    _, _, raw = fetch(HOST, PATH, limit=2_200_000, deadline=deadline)
    lines = raw.decode("utf-8-sig").splitlines()
    if (len(lines) < 3 or not lines[-1].startswith("File Creation Time:")
            or not lines[0].startswith("Nasdaq Traded|Symbol|Security Name|Listing Exchange|")):
        raise ValueError("Incomplete Nasdaq Trader listing directory.")
    batch = lines[-1].split("|")[0]
    received = now()
    listings = []
    for row in csv.DictReader(lines[:-1], delimiter="|"):
        if row.get("Nasdaq Traded") != "Y" or row.get("Test Issue") != "N" or row.get("ETF") != "N":
            continue
        name, symbol = row["Security Name"], row["Symbol"]
        suffix = _COMMON.search(name)
        exchange = EXCHANGE_NAMES.get(row["Listing Exchange"])
        if not suffix or not exchange or not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,15}", symbol):
            continue
        name = name[:suffix.start()].removesuffix(" (The)").strip()
        name = re.sub(r"\b(N)\.(V)\.|\b(S)\.(A)\.", lambda m: "".join(x or "" for x in m.groups()), name)
        listings.append(dict(name=name, ticker=symbol, cik=None, listing_key=f"{exchange}:{symbol}",
                             identity_source=f"Nasdaq Trader {exchange} · {batch}", identity_url=URL,
                             identity_seen=received))
    if not listings:
        raise ValueError("No supported common equity listings in directory.")
    if fetch is providers._fetch_response:
        _cached = (time.monotonic() + 3600, listings)
    return listings, False

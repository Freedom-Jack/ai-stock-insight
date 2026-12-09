"""Freeze daily USD-listed watchlist marks without sending account data to a quote vendor."""

import hashlib
import json
import math
import os
import re
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path


SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.\-^=]{0,23}\Z")
EXCHANGE = {"NASDAQ": "XNAS", "NYSE": "XNYS", "NYSE ARCA": "ARCX", "AMEX": "XASE"}


def utc_stamp():
    return datetime.now(UTC).isoformat(timespec="seconds")


def instant(value):
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            raise ValueError
        return dt.astimezone(UTC)
    except (ValueError, TypeError) as exc:
        raise ValueError("Use an ISO timestamp with a UTC offset.") from exc


def digest(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            json.dump(value, out, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
        except BaseException:
            out.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def sessions(as_of, window):
    import exchange_calendars as xcals

    cutoff = instant(as_of)
    if not 1 <= window <= 1260 or cutoff > datetime.now(UTC):
        raise ValueError("Choose 1–1260 sessions and a cutoff in the past.")
    last = cutoff.date()
    start = last - timedelta(days=window * 2 + 30)
    cal = xcals.get_calendar("XNYS", start=start, end=last + timedelta(days=2))
    eligible = [s for s in cal.sessions if cal.session_close(s) <= cutoff]
    if len(eligible) < window + 1:
        raise ValueError("The exchange calendar cannot cover this window.")
    return [s.date().isoformat() for s in eligible[-(window + 1):]]


def freeze_watchlist(rows, *, as_of, window, capital, benchmarks, archive, aliases=None, membership_as_of=None):
    from .portfolio_bulk import from_bulk

    if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise ValueError("Select a watchlist of 1–500 listings.")
    if isinstance(capital, bool) or not isinstance(capital, (int, float)) or not math.isfinite(capital) or capital <= 0:
        raise ValueError("Model capital must be finite and positive.")
    if not all(isinstance(r, dict) and isinstance(r.get("ticker"), str) for r in rows):
        raise ValueError("A watchlist row must include its listing symbol.")
    tickers = [r["ticker"] for r in rows]
    if len(set(tickers)) != len(tickers) or any(not SYMBOL.fullmatch(t) or t == "CASH" for t in tickers):
        raise ValueError("Disambiguate repeated or invalid listing symbols before freezing the watchlist.")
    aliases = aliases or {}
    symbols = sorted(set(tickers) | set(benchmarks))
    if not set(aliases) <= set(symbols) or any(not SYMBOL.fullmatch(s) for s in symbols):
        raise ValueError("Check the requested benchmark and listing aliases.")
    days = sessions(as_of, window)
    if membership_as_of:
        instant(membership_as_of)
    started = time.monotonic()
    series, sources, manifest = from_bulk(archive, rows, days, benchmarks, aliases)
    basis = "USD close-to-close price returns, adjusted for splits; cash distributions excluded"
    acquisition = {"requests": 0, "market_archive": manifest, "cache_hits": 1, "billable_calls": 0}
    return {
        "version": 1, "kind": "equal_weight_watchlist", "as_of": as_of,
        "position_source": "Active watchlist membership; equal model weights applied retrospectively",
        "membership_as_of": membership_as_of or utc_stamp(),
        "currency": "USD", "return_basis": basis,
        "calendar_name": "XNYS", "calendar": days,
        "positions": {s: capital / len(rows) for s in sorted(tickers)},
        "series": series, "sources": sources,
        "memberships": {r["ticker"]: r.get("watchlists", []) for r in rows},
        "acquisition": {**acquisition, "elapsed_seconds": round(time.monotonic() - started, 3)},
    }

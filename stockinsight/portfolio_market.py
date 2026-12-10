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
    return datetime.now(UTC).isoformat(timespec="microseconds")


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
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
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


def freeze_watchlist(rows, *, as_of, window, capital, benchmarks, archive, membership_as_of, aliases=None):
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
    if instant(membership_as_of) > instant(as_of):
        raise ValueError("Watchlist membership was not accepted by the valuation cutoff.")
    started = time.monotonic()
    if archive:
        series, sources, manifest = from_bulk(archive, rows, days, benchmarks, aliases)
        if instant(manifest["retrieved_at"]) > instant(as_of):
            raise ValueError("The price archive was received after the valuation cutoff.")
        basis = "USD close-to-close price returns, adjusted for splits; cash distributions excluded"
        acquisition = {"requests": 0, "market_archive": manifest, "cache_hits": 1, "billable_calls": 0}
    else:
        series = {}
        sources = {s: {"gap": "No local price archive selected."} for s in symbols}
        basis = "Price history unavailable"
        acquisition = {"requests": 0, "billable_calls": 0}
    return {
        "version": 1, "kind": "equal_weight_watchlist", "as_of": as_of,
        "position_source": "Accepted watchlist at the valuation cutoff; hypothetical equal model weights",
        "membership_as_of": membership_as_of,
        "currency": "USD", "return_basis": basis,
        "calendar_name": "XNYS", "calendar": days,
        "positions": {s: capital / len(rows) for s in tickers},
        "series": series, "sources": sources,
        "memberships": {r["ticker"]: r.get("watchlists", []) for r in rows},
        "acquisition": {**acquisition, "elapsed_seconds": round(time.monotonic() - started, 3)},
    }


def named_model(conn, source_id, **params):
    from . import universe
    source = universe.accepted_watchlist(conn, source_id, params["as_of"])
    members = [{**row, "watchlists": [{"name": source["name"], "position": row["position"]}]}
               for row in source["members"]]
    packet = freeze_watchlist(members, membership_as_of=source["accepted_at"], **params)
    identity_fields = ("position", "id", "ticker", "listing_exchange", "security_type", "currency", "cik", "resolution_status")
    return {**packet, "watchlist": source["id"], "watchlist_snapshot": source["snapshot_id"],
            "model_members": [{k: row.get(k) for k in identity_fields} for row in members]}

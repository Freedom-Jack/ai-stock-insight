"""Zero-subscription IEX minute monitoring over the accepted personal scope."""

import math
import os
import re
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
from statistics import median
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import monitor_market_scope as broker
from .db import instant, is_fixture, now
from .portfolio_market import EXCHANGE
from .providers import SourceError


BASE = "https://data.alpaca.markets/v2/stocks/bars"
SOURCE = "alpaca-iex"
BENCHMARK = "SPY"
ET = ZoneInfo("America/New_York")
SCHEMA = broker.SCHEMA + """
CREATE TABLE monitor_market_bars (
 instrument TEXT NOT NULL, exchange_at TEXT NOT NULL, received_at TEXT NOT NULL, day TEXT NOT NULL,
 price REAL NOT NULL, volume REAL NOT NULL, open REAL NOT NULL,
 PRIMARY KEY(instrument,exchange_at)
);
CREATE TABLE monitor_market_quality (
 instrument TEXT PRIMARY KEY, symbol TEXT, status TEXT NOT NULL, checked_at TEXT NOT NULL,
 exchange_at TEXT, age_seconds REAL
);
CREATE TABLE monitor_market_cooldowns (
 instrument TEXT NOT NULL, rule TEXT NOT NULL, direction INTEGER NOT NULL, alerted_at TEXT NOT NULL,
 PRIMARY KEY(instrument,rule,direction)
);
"""


@lru_cache(maxsize=4)
def _calendar(year):
    import exchange_calendars as xcals
    return xcals.get_calendar("XNYS", start=f"{year-1}-12-01", end=f"{year+1}-01-31")


def session(stamp):
    """The UTC opening and exclusive closing instants reflect DST and early closes."""
    dt = datetime.fromisoformat(instant(stamp))
    day = dt.astimezone(ET).date().isoformat()
    cal = _calendar(dt.year)
    if not cal.is_session(day):
        return None
    return cal.session_open(day).to_pydatetime(), cal.session_close(day).to_pydatetime()


def scope(db):
    rows = broker.scope(db)
    for r in rows:
        if r.get("identity_conflict") or r.get("resolution_status") == "issuer_unverified":
            r["cik"] = None
        r["verified_listing"] = bool(not r.get("identity_conflict") and r.get("ticker") and re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", r["ticker"])
            and r["listing_exchange"] in {*EXCHANGE, "ARCA", "NYSEARCA", "BATS", "CBOE"}
            and r["security_type"] in {"STK", "ETF", "ADR"} and r["currency"] == "USD")
    counts = Counter(r["symbol"] for r in rows if r["verified_listing"])
    for r in rows:
        if counts[r["symbol"]] > 1:
            r["verified_listing"] = False
    return rows


def _config(key, default):
    value = float(os.getenv("STOCKINSIGHT_MARKET_" + key, default))
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Invalid monitoring rule configuration.")
    return value


def _credentials():
    key, secret = os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret} if key and secret else None


def _api(path, headers):
    return broker.request_json("data.alpaca.markets", path, headers)


def _quality(db, row, state, received, exchange=None, age=None):
    db.execute("INSERT OR REPLACE INTO monitor_market_quality VALUES(?,?,?,?,?,?)",
               (row["id"], row["symbol"], state, received, exchange, age))
    return state


def _number(raw, *, zero=False):
    return type(raw) in (float, int) and math.isfinite(raw) and (raw >= 0 if zero else raw > 0)


def observe(db, listing, bar, stamp, *, thresholds, opening_basis=None, benchmark_opening=None):
    """Validate a finished one-minute trade aggregate before updating comparable baselines."""
    from .monitor_stream import halted, record
    stamp = instant(stamp)
    dt = datetime.fromisoformat(stamp)
    if not bar:
        return _quality(db, listing, "no_bar", stamp)
    if not isinstance(bar, dict) or not _number(bar.get("c")) or not _number(bar.get("o")) or not _number(bar.get("v"), zero=True):
        return _quality(db, listing, "invalid_trade_bar", stamp)
    try:
        exchange = instant(bar.get("t"))
    except (TypeError, ValueError):
        return _quality(db, listing, "invalid_exchange_time", stamp)
    at = datetime.fromisoformat(exchange)
    age = (dt - at).total_seconds()
    def quality(state):
        return _quality(db, listing, state, stamp, exchange, age)

    if halted(db, listing["symbol"], at=stamp):
        return quality("halted")
    if at.second or at.microsecond or age < 0:
        return quality("invalid_exchange_time")
    if age < 60 or age > 180:
        return quality("unfinished_bar" if age < 60 else "stale_or_frozen")
    bounds = session(stamp)
    if not bounds or not bounds[0] <= at < dt < bounds[1]:
        return quality("outside_regular_session")
    day = at.astimezone(ET).date().isoformat()
    inst = listing["id"]
    previous = db.execute("""SELECT * FROM monitor_market_bars WHERE instrument=? AND day=?
                          ORDER BY exchange_at DESC LIMIT 11""", (inst, day)).fetchall()
    if previous and exchange <= previous[0]["exchange_at"]:
        return quality("no_new_bar" if exchange == previous[0]["exchange_at"] else "out_of_order")
    db.execute("INSERT INTO monitor_market_bars VALUES(?,?,?,?,?,?,?)",
               (inst, exchange, stamp, day, bar["c"], bar["v"], bar["o"]))
    info = {"provider": "Alpaca", "feed": "iex", "price_kind": "minute_trade_bar_close", "market_session": "regular",
            "adjustment_basis": "raw_intraday", "exchange_at": exchange, "received_at": stamp,
            "delay_seconds_from_bar_start": age, "close": bar["c"], "open": bar["o"], "iex_volume": bar["v"]}
    cutoff = float(thresholds["price_pct"])
    cooldown = thresholds["cooldown_seconds"]
    signals = []
    def alert(rule, direction, title, evidence):
        prior = db.execute("""SELECT alerted_at FROM monitor_market_cooldowns WHERE instrument=?
                           AND rule=? AND direction=?""", (inst, rule, direction)).fetchone()
        if prior and broker._later(prior[0], cooldown) > stamp:
            return
        signals.append({"rule": rule, "title": title, **evidence})
        db.execute("INSERT OR REPLACE INTO monitor_market_cooldowns VALUES(?,?,?,?)",
                   (inst, rule, direction, stamp))

    def compare(rule, value, base, threshold, metadata):
        change_pct = (value / base - 1) * 100
        if abs(change_pct) >= threshold:
            reference = db.execute("""SELECT open,price FROM monitor_market_bars WHERE instrument='context:SPY'
                                   AND exchange_at=?""", (exchange,)).fetchone()
            if rule == "opening gap":
                basis = benchmark_opening["close"] if benchmark_opening and benchmark_opening["at"] == metadata["basis_at"] else None
            else:
                old = db.execute("""SELECT open,price FROM monitor_market_bars WHERE instrument='context:SPY'
                                  AND exchange_at=?""", (metadata["basis_at"],)).fetchone()
                basis = old["open" if rule == "from opening minute" else "price"] if old else None
            market_move = None
            if reference and basis:
                market_move = (reference["open" if rule == "opening gap" else "price"] / basis - 1) * 100
            title = f"{listing['symbol']} {rule}: {change_pct:+.2f}% on IEX"
            if market_move is not None:
                title += f" (SPY {market_move:+.2f}% over the same interval)"
            alert(rule, 1 if change_pct > 0 else -1, title, {"basis_price": base, "change_pct": change_pct,
                  "benchmark": BENCHMARK, "benchmark_change_pct": market_move, **metadata})

    if previous and (at - datetime.fromisoformat(previous[0]["exchange_at"])).total_seconds() <= 180:
        compare("short move", bar["c"], previous[0]["price"], cutoff, {"basis_at": previous[0]["exchange_at"]})
    opening = instant(bounds[0].isoformat())
    if exchange == opening and opening_basis:
        compare("opening gap", bar["o"], opening_basis["close"], thresholds["gap_pct"],
                {"basis_at": opening_basis["at"], "basis_adjustment": "all_to_current_session",
                 "observation_price_kind": "first_regular_minute_open"})
    elif exchange != opening:
        first = db.execute("SELECT open FROM monitor_market_bars WHERE instrument=? AND exchange_at=?", (inst, opening)).fetchone()
        if first:
            compare("from opening minute", bar["c"], first[0], thresholds["gap_pct"], {"basis_at": opening})
    if len(previous) >= 10 and previous[9]["exchange_at"] == broker._later(exchange, -600):
        typical = median(r["volume"] for r in previous[:10])
        if typical > 0 and bar["v"] >= typical * thresholds["volume_ratio"]:
            ratio = bar["v"] / typical
            alert("volume", 1, f"{listing['symbol']} IEX minute volume {ratio:.1f}× prior 10-minute median",
                  {"basis_volume": typical, "volume_ratio": ratio,
                   "basis_start": previous[9]["exchange_at"], "basis_end": previous[0]["exchange_at"]})
    if signals:
        symbol = listing["symbol"]
        record(db, SOURCE, {"external_id": f"{inst}/{exchange}", "title": signals[0]["title"],
               "kind": "market_anomaly", "symbol": symbol, "event_at": exchange, "status": "observed",
               "summary": " · ".join(s["title"] for s in signals) + ". Scope: " + ", ".join(listing["roles"]),
               "url": BASE + "/latest?feed=iex&" + urlencode({"symbols": symbol}), "roles": listing["roles"],
               "market": dict(info, signals=signals)}, received_at=stamp, reason="Regular-session IEX minute bars.",
               qualification=("Regular-session IEX prices or trading volume crossed the monitored threshold.",
                              [symbol],"primary"))
    return quality("fresh")


def _gap_prices(day, symbols, headers, api):
    cal = _calendar(int(day[:4]))
    close = cal.session_close(cal.previous_session(day)).to_pydatetime()
    last = instant((close - timedelta(minutes=1)).isoformat())
    params = {"timeframe": "1Min", "symbols": ",".join(symbols), "start": last, "end": last,
              "feed": "iex", "adjustment": "all", "asof": day, "limit": 1000}
    packet = api("/v2/stocks/bars?" + urlencode(params), headers)
    if not isinstance(packet, dict) or not isinstance(packet.get("bars"), dict) or packet.get("next_page_token"):
        raise ValueError("Incomplete previous close response.")
    found = {}
    for symbol in symbols:
        bars = packet["bars"].get(symbol)
        if not bars:
            continue
        if (not isinstance(bars, list) or len(bars) != 1 or not isinstance(bars[0], dict)
                or instant(bars[0].get("t")) != last or not _number(bars[0].get("c"))):
            raise ValueError("Invalid previous closing minute.")
        found[symbol] = {"at": last, "close": bars[0]["c"]}
    return found


def tick(db, *, at=None, api=None, broker_get=None):
    if is_fixture(db) and api is None and broker_get is None:
        return
    stamp = instant(at or now())
    broker.sync(db, stamp, get=broker_get or broker._broker_get)
    api = api or _api

    def fetch():
        rows = scope(db)
        eligible = [r for r in rows if r["verified_listing"]]
        skipped = len(rows) - len(eligible)
        credentials = _credentials()
        if not eligible:
            return "empty_scope", f"0 verified US listings; {skipped} unresolved or unsupported.", []
        if not credentials:
            return "unconfigured", f"Alpaca IEX credentials missing. {len(eligible)} eligible; {skipped} unresolved or unsupported.", []
        dt = datetime.fromisoformat(stamp)
        bounds = session(stamp)
        if not bounds or not bounds[0] <= dt < bounds[1]:
            return "outside_regular_session", f"Regular US session only. {skipped} unresolved or unsupported.", []
        if len(eligible) > 5000:
            raise SourceError("capacity_exceeded", "Selected scope exceeds the 5000-symbol REST capacity.")
        batches, errors = [], []
        failure = None
        # Reuse the first request for the market context when SPY is outside the
        # personal scope. It consumes one batch slot and never becomes a holding.
        chunks = []
        pending = eligible
        include_benchmark = all(r["symbol"] != BENCHMARK for r in eligible)
        while pending:
            size = 99 if not chunks and include_benchmark else 100
            chunks.append(pending[:size])
            pending = pending[size:]
        for index, batch in enumerate(chunks):
            symbols = [r["symbol"] for r in batch]
            if index == 0 and include_benchmark:
                symbols.append(BENCHMARK)
            if failure and failure.status in {"rate_limited", "reauth_required", "access_denied"}:
                errors.append((batch, "batch_deferred"))
                continue
            try:
                packet = api("/v2/stocks/bars/latest?" + urlencode({"feed": "iex", "symbols": ",".join(symbols)}), credentials)
                if not isinstance(packet, dict) or not isinstance(packet.get("bars"), dict):
                    raise SourceError("invalid_response", "Invalid IEX latest bars response.")
            except (OSError, ValueError) as exc:
                failure = exc if isinstance(exc, SourceError) else SourceError("unavailable", "IEX batch failed.")
                errors.append((batch, failure.status))
                continue
            openings = {}
            if bounds[0] + timedelta(minutes=1) <= dt < bounds[0] + timedelta(minutes=3):
                try:
                    openings = _gap_prices(dt.astimezone(ET).date().isoformat(), symbols, credentials, api)
                except (ValueError, OSError, TypeError):
                    # Latest prices still work if adjusted historical bars are unavailable.
                    pass
            batches.append((batch, packet["bars"], openings))
        if not batches and failure:
            raise failure
        return "ok", f"{skipped} unresolved or unsupported.", batches, errors, failure.retry_at if failure else None

    def save(result, seq):
        state, detail, batches, *partial = result
        if not batches:
            return state, detail
        thresholds = {"price_pct": _config("PRICE_PCT", 3), "gap_pct": _config("GAP_PCT", 5),
                      "volume_ratio": _config("VOLUME_RATIO", 5), "cooldown_seconds": _config("COOLDOWN_SECONDS", 1800)}
        receipt = instant(at or now())
        states = Counter()
        missing_opening_basis = 0
        current = {r["id"]: r for r in scope(db) if r["verified_listing"]}
        def still_monitored(at_request):
            active = current.get(at_request["id"])
            if active and all(active.get(k) == at_request.get(k) for k in ("symbol", "listing_exchange", "conid", "currency", "security_type")):
                return active
            return None

        errors, retry_at = partial
        benchmark_opening = None
        bounds = session(receipt)
        from .monitor_stream import halted
        for _, bars, openings in batches:
            b = bars.get(BENCHMARK)
            if not isinstance(b, dict) or not bounds or not all(_number(b.get(k)) for k in ("o", "c")):
                continue
            try:
                exchange = instant(b.get("t"))
            except ValueError:
                continue
            t, seen = datetime.fromisoformat(exchange), datetime.fromisoformat(receipt)
            if (bounds[0] <= t < seen < bounds[1] and not (t.second or t.microsecond) and
                    60 <= (seen-t).total_seconds() <= 180 and not halted(db, BENCHMARK, at=receipt)):
                db.execute("""INSERT OR IGNORE INTO monitor_market_bars VALUES('context:SPY',?,?,?,?,?,?)""",
                           (exchange, receipt, t.astimezone(ET).date().isoformat(), b["c"], 0, b["o"]))
                benchmark_opening = openings.get(BENCHMARK)
        for batch, problem in errors:
            for r in batch:
                listing = still_monitored(r)
                if listing:
                    states[_quality(db, listing, problem, receipt)] += 1
        for batch, bars, openings in batches:
            for r in batch:
                listing = still_monitored(r)
                if not listing:
                    continue
                bar = bars.get(listing["symbol"])
                baseline = openings.get(listing["symbol"])
                observed = observe(db, listing, bar, receipt, thresholds=thresholds, opening_basis=baseline,
                                   benchmark_opening=benchmark_opening)
                states[observed] += 1
                if observed == "fresh" and not baseline and instant(bar["t"]) == instant(session(receipt)[0].isoformat()):
                    missing_opening_basis += 1
        # Alerts retain the as-observed inputs. Bound the working minute history.
        db.execute("DELETE FROM monitor_market_bars WHERE day<?", ((datetime.fromisoformat(receipt) - timedelta(days=7)).date().isoformat(),))
        ok = states.keys() <= {"fresh", "no_new_bar"} and not missing_opening_basis
        return ("ok" if ok else "partial_coverage"), (
            f"{dict(sorted(states.items()))}. Missing adjusted opening-gap baselines: {missing_opening_basis}. {detail}"), retry_at

    broker.run_source(db, SOURCE, stamp, 60, fetch, save)


def status(db):
    rows = scope(db)
    active = {r["id"] for r in rows}
    sources = [dict(r) for r in db.execute("""SELECT source,state,detail,attempted_at,successful_at,
               next_due,failures FROM monitor_market_sources ORDER BY source""")]
    return {"provider": "Alpaca", "feed": "iex", "interval_seconds": 60,
            "price_kind": "minute_trade_bar_close", "session": "XNYS regular", "adjustment_basis": "raw_intraday",
            "iex_credentials_configured": bool(_credentials()), "ibkr_watchlist_configured": bool(os.getenv("STOCKINSIGHT_IBKR_WATCHLIST_IDS")),
            "ibkr_positions_configured": bool(os.getenv("STOCKINSIGHT_IBKR_POSITIONS_ACCOUNT")),
            "eligible": sum(r["verified_listing"] for r in rows), "scope_size": len(rows),
            "unresolved": [r["symbol"] or r["id"] for r in rows if not r["verified_listing"]], "sources": sources,
            "quality": [dict(r) for r in db.execute("SELECT * FROM monitor_market_quality ORDER BY symbol") if r["instrument"] in active]}

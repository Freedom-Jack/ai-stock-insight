"""Date-only bulk market reads. Match private holdings to listings after download."""

import csv
import io
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .portfolio_market import EXCHANGE, digest, save_json, utc_stamp


DATABASE = "https://www.dolthub.com/repositories/post-no-preference/stocks"
API = "https://www.dolthub.com/api/v1alpha1/post-no-preference/stocks"


def query(sql, revision=None, on_request=None):
    if revision:
        sql = re.sub(r"\bFROM (ohlcv|symbol|split)\b", lambda m: m[0] + f" AS OF '{revision}'", sql)
    url = API + "?q=" + quote(sql)
    for attempt in range(3):
        try:
            if on_request:
                on_request()
            with urlopen(Request(url, headers={"User-Agent": "StockInsight-MarketArchive/1.0"}), timeout=75) as r:
                obj = json.load(r)
            if obj.get("query_execution_status") == "Success":
                return obj["rows"]
            if attempt == 2:
                raise ValueError("Market archive read failed: " + str(obj.get("query_execution_message", ""))[:180])
        except HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(2 ** attempt)


def entries(row):
    data = row["entries"]
    return json.loads(data) if isinstance(data, str) else data


def fetch_market(cache, days, *, statistics=None):
    """A versioned archive for all US listings, reusable across users and strategies."""
    started = time.monotonic()
    calls = 0
    lock = Lock()
    def count():
        nonlocal calls
        with lock:
            calls += 1
    revision = query("SELECT DOLT_HASHOF('HEAD') AS revision", on_request=count)[0]["revision"]
    if not re.fullmatch("[0-9a-v]{32}", revision):
        raise ValueError("Invalid public market revision.")
    folder = cache / revision
    folder.mkdir(parents=True, exist_ok=True)
    reused = sum((folder / (d + ".json")).is_file() for d in days)
    def cached(name, sql, transform):
        path = folder / (name + ".json")
        if not path.exists():
            save_json(path, transform(query(sql, revision, count)))
        return path
    directory = folder / "listing-directory.json"
    if not directory.exists():
        listings, editions = {}, {}
        for fname in ("nasdaqlisted.txt", "otherlisted.txt"):
            count()
            with urlopen("https://www.nasdaqtrader.com/dynamic/SymDir/" + fname, timeout=25) as stream:
                raw = stream.read().decode("utf-8-sig")
            if not raw.startswith(("Symbol|", "ACT Symbol|")):
                raise ValueError("Invalid Nasdaq listing directory.")
            editions[fname] = raw.splitlines()[-1].split("|")[0]
            for row in csv.DictReader(io.StringIO(raw), delimiter="|"):
                if row.get("Test Issue") != "N":
                    continue
                symbol = row.get("Symbol") or row["ACT Symbol"]
                exchange = "NASDAQ" if fname == "nasdaqlisted.txt" else row["Exchange"]
                listings[symbol] = [symbol, row["Security Name"], exchange, row["ETF"] == "Y"]
        save_json(directory, {"symbols": listings, "editions": editions, "retrieved_at": utc_stamp()})
    first, last = days[0], days[-1]
    split_name = f"splits-{first}-{last}"
    cached(split_name, "SELECT ex_date, JSON_ARRAYAGG(JSON_ARRAY(act_symbol,to_factor,for_factor)) AS entries "
           f"FROM split WHERE ex_date BETWEEN '{first}' AND '{last}' GROUP BY ex_date",
           lambda rows: {str(r["ex_date"]): entries(r) for r in rows})
    def batch(chunk):
        need = [d for d in chunk if not (folder / (d + ".json")).exists()]
        if not need:
            return
        try:
            rows = query("SELECT date, COUNT(*) AS n, JSON_ARRAYAGG(JSON_ARRAY(act_symbol,close)) AS entries "
                         f"FROM ohlcv WHERE date BETWEEN '{need[0]}' AND '{need[-1]}' GROUP BY date", revision, count)
        except (ValueError, URLError, TimeoutError):
            if len(need) == 1:
                raise
            mid = len(need) // 2
            batch(need[:mid])
            batch(need[mid:])
            return
        for r in rows:
            day = r["date"]
            bars = dict(entries(r))
            if day not in chunk or len(bars) != int(r["n"]):
                raise ValueError("Market archive date or row count did not reconcile.")
            save_json(folder / (day + ".json"), bars)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(batch, [days[i:i+4] for i in range(0, len(days), 4)]))
    available = [d for d in days if (folder / (d + ".json")).exists()]
    manifest = {"provider": "DoltHub US stocks", "revision": revision, "data_url": f"{DATABASE}/data/{revision}",
                "directory_url": "https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs",
                "retrieved_at": utc_stamp(), "days": available, "requested_days": days, "split_file": split_name + ".json"}
    path = folder / ("manifest-" + digest(days)[:16] + ".json")
    if not path.exists():
        save_json(path, manifest)
    if statistics is not None:
        statistics.update(requests=calls, cached_market_days=reused, billable_calls=0,
                          elapsed_seconds=round(time.monotonic()-started, 3))
    return path


EXCHANGE_NAMES = {"NASDAQ": "XNAS", "Q": "XNAS", "NYSE": "XNYS", "N": "XNYS", "NYSE ARCA": "ARCX",
                  "P": "ARCX", "NYSE AMERICAN": "XASE", "NYSE MKT": "XASE", "A": "XASE",
                  "CBOE BZX": "BATS", "BATS": "BATS", "Z": "BATS", "IEX": "IEXG", "V": "IEXG",
                  "NASDAQ GLOBAL SELECT MARKET": "XNAS", "NASDAQ GLOBAL MARKET": "XNAS", "NASDAQ CAPITAL MARKET": "XNAS"}


def from_bulk(manifest_file, rows, days, benchmarks, aliases):
    root = manifest_file.parent
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    if not set(days) <= set(manifest["requested_days"]):
        raise ValueError("The selected market archive was prepared for a different date range.")
    directory = json.loads((root / "listing-directory.json").read_text(encoding="utf-8"))
    listings = directory["symbols"]
    members = {r["ticker"]: r for r in rows}
    rules = {}
    for s in sorted(set(members) | set(benchmarks)):
        rule = aliases.get(s, s)
        if isinstance(rule, str):
            rule = {"symbol": rule}
        if not isinstance(rule, dict) or not isinstance(rule.get("symbol"), str):
            raise ValueError("Invalid listing alias.")
        if "first_session" in rule:
            date.fromisoformat(rule["first_session"])
            if not rule.get("source"):
                raise ValueError("Provide a source for the first session of a reused ticker.")
        rules[s] = rule
    if len({r["symbol"] for r in rules.values()}) != len(rules):
        raise ValueError("Two input listings resolve to the same archive symbol.")
    split_data = json.loads((root / manifest["split_file"]).read_text(encoding="utf-8"))
    splits = {day: {s: (to, fr) for s, to, fr in items} for day, items in split_data.items()}
    sources, series, factors = {}, {}, {}
    for s, rule in rules.items():
        vendor = rule["symbol"]
        row = listings.get(vendor)
        identity = members.get(s, {})
        expected = identity.get("listing_exchange")
        meta = {"provider_symbol": vendor, "listing_id": identity.get("id"), "listing_status": identity.get("resolution_status"),
                "currency": "USD", **{k: v for k, v in rule.items() if k != "symbol"}}
        if row is None:
            meta["gap"] = "No exact US listing identity in the market directory."
        else:
            mic = EXCHANGE_NAMES.get(str(row[2]).upper())
            meta.update(name=row[1], exchange_mic=mic, instrument_type="ETF" if row[3] else "listed security")
            if (not mic or identity.get("currency") not in (None, "", "USD") or
                    (expected and EXCHANGE.get(expected, expected) != mic)):
                meta["gap"] = "Unverified listing exchange or incompatible quote currency."
        sources[s], series[s], factors[s] = meta, {}, 1.0
    for day in reversed(days):
        values = {}
        if day in manifest["days"]:
            values = json.loads((root / (day + ".json")).read_text(encoding="utf-8"))
        for s, rule in rules.items():
            if sources[s].get("gap") or day < rule.get("first_session", ""):
                continue
            vendor = rule["symbol"]
            raw = values.get(vendor)
            if raw is not None and math.isfinite(float(raw)) and float(raw) > 0:
                series[s][day] = float(raw) * factors[s]
            if vendor in splits.get(day, {}):
                to, fr = splits[day][vendor]
                if not to or not fr or float(to) <= 0 or float(fr) <= 0:
                    sources[s]["gap"] = "Split terms are incomplete."
                    series[s] = {}
                else:
                    factors[s] *= float(fr) / float(to)
                    sources[s].setdefault("split_adjustments", {})[day] = [to, fr]
    for s in series:
        if not series[s] and not sources[s].get("gap"):
            sources[s]["gap"] = "No closes in the requested sessions."
    return series, sources, {k: manifest[k] for k in ("provider", "revision", "data_url", "retrieved_at")} | {
        "directory_url": "https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs", "directory_editions": directory["editions"]}

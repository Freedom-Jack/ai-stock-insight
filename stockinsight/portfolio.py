"""Private, deterministic fixed-position portfolio comparisons over one frozen input."""

import json
import math
import re
import statistics as stats
from datetime import UTC, date, datetime
from itertools import combinations, pairwise
from pathlib import Path
from urllib.parse import urlsplit

from .portfolio_market import SYMBOL, digest, instant, save_json


METHOD = "fixed-positions-v1"
REFERENCE = re.compile(r"[0-9a-f]{64}\Z")


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Amounts and returns must be finite numbers.")
    return float(value)


def amounts(values):
    if not isinstance(values, dict) or len(values) > 600:
        raise ValueError("Expected a mapping from listing symbol to amount.")
    if any(not isinstance(key, str) or not SYMBOL.fullmatch(key) for key in values):
        raise ValueError("Invalid listing symbol.")
    return {k: number(v) for k, v in values.items()}


def validate(packet, *, check_exchange_calendar=True):
    required = ("as_of", "positions", "series", "calendar", "return_basis", "currency", "kind", "position_source")
    if not isinstance(packet, dict) or packet.get("version") != 1 or any(k not in packet for k in required):
        raise ValueError("Expected a version 1 portfolio snapshot.")
    cutoff = instant(packet["as_of"])
    if cutoff > datetime.now(UTC):
        raise ValueError("A frozen portfolio cutoff must be in the past.")
    positions = amounts(packet["positions"])
    if not positions or min(positions.values()) < 0 or math.fsum(positions.values()) <= 0:
        raise ValueError("Supply positive capital and long-only holdings.")
    unit = packet.get("unit", "amount")
    if unit not in ("amount", "weight") or (unit == "weight" and not math.isclose(math.fsum(positions.values()), 1)):
        raise ValueError("Weight-only snapshots must sum to one.")
    if (not isinstance(packet["currency"], str) or not re.fullmatch(r"[A-Z]{3}", packet["currency"])
        or any(not isinstance(packet[k], str) or not packet[k].strip() for k in ("return_basis", "position_source", "kind"))):
        raise ValueError("Specify the reporting currency, valuation source and return basis.")
    days = packet["calendar"]
    if (not isinstance(days, list) or not 2 <= len(days) <= 1261 or not all(isinstance(d, str) for d in days)
            or days != sorted(set(days))):
        raise ValueError("Supply ordered, distinct closed sessions including the preceding close.")
    if any(date.fromisoformat(d).isoformat() != d or date.fromisoformat(d) > cutoff.date() for d in days):
        raise ValueError("A session lies after the cutoff or has an invalid date.")
    if check_exchange_calendar and packet.get("calendar_name") == "XNYS":
        from .portfolio_market import sessions
        if sessions(packet["as_of"], len(days) - 1) != days:
            raise ValueError("Dates do not match the completed exchange sessions for this cutoff.")
    allowed = set(days)
    if not isinstance(packet["series"], dict) or len(packet["series"]) > 600:
        raise ValueError("Invalid price series.")
    for s, quotes in packet["series"].items():
        if not isinstance(s, str) or not SYMBOL.fullmatch(s) or s == "CASH" or not isinstance(quotes, dict) or quotes.keys() - allowed:
            raise ValueError("Prices must identify a listing and a frozen calendar session.")
        if any(number(v) <= 0 for v in quotes.values()):
            raise ValueError("Frozen prices must be strictly positive.")
    notes = packet.get("source_notes", [])
    if not isinstance(notes, list) or len(notes) > 100:
        raise ValueError("Use a list of up to 100 dated source notes.")
    for note in notes:
        if (not isinstance(note, dict) or set(note) != {"symbols", "published", "url", "observation"}
            or not isinstance(note["symbols"], list) or not note["symbols"]
            or any(s not in positions and s not in packet["series"] for s in note["symbols"])
            or not isinstance(note["observation"], str) or not 1 <= len(note["observation"]) <= 2000
            or not isinstance(note["url"], str) or urlsplit(note["url"]).scheme != "https" or not urlsplit(note["url"]).hostname
            or date.fromisoformat(note["published"]) > cutoff.date()):
            raise ValueError("A source note needs selected listings, an observation, an HTTPS source and an eligible publication date.")
    return positions


def changes_for(positions, alternatives):
    if not isinstance(alternatives, list) or len(alternatives) > 12:
        raise ValueError("Use up to twelve alternatives.")
    results = []
    names = set()
    for alt in alternatives:
        if not isinstance(alt, dict) or set(alt) != {"name", "changes"}:
            raise ValueError("Each alternative needs a name and changes.")
        name = alt["name"]
        if not isinstance(name, str) or not name.strip() or len(name) > 120 or name in names:
            raise ValueError("Use a distinct name for each alternative.")
        names.add(name)
        delta = amounts(alt["changes"])
        if not delta or abs(math.fsum(delta.values())) > max(1e-12, math.fsum(abs(v) for v in delta.values()) * 1e-12):
            raise ValueError("Each alternative must identify its funding source and sum to zero.")
        updated = dict(positions)
        for s, change in delta.items():
            value = updated.get(s, 0) + change
            if value < -max(1e-13, abs(change) * 1e-13):
                raise ValueError(f"The sale or cash draw for {s} exceeds its available balance.")
            updated[s] = max(value, 0)
        results.append((name, updated, delta))
    return results


def returns_for(packet, days):
    returns = {}
    for s, prices in packet["series"].items():
        returns[s] = {d: prices[d] / prices[prev] - 1 for prev, d in pairwise(days)
                      if prev in prices and d in prices}
    returns["CASH"] = dict.fromkeys(days[1:], 0.0)
    return returns


def loss(positions, returns, days):
    contributions, missing, daily = {}, {}, dict.fromkeys(days, 0.0)
    covered = []
    for s, amount in positions.items():
        if not amount:
            continue
        series = returns.get(s, {})
        gaps = [d for d in days if d not in series]
        if gaps:
            missing[s] = gaps
            continue
        covered.append(s)
        losses = [-amount * series[d] for d in days]
        contributions[s] = stats.fmean(losses)
        for d, val in zip(days, losses):
            daily[d] += val
    part = math.fsum(contributions.values())
    return {"loss": None if missing else part, "covered_loss": part if covered else None,
            "covered_amount": math.fsum(positions[s] for s in covered), "covered_symbols": covered,
            "contributions": contributions, "missing": missing,
            "daily_covered_loss": daily if covered else {}, "daily_loss": daily if not missing else None}


def window_size(scenario, days):
    value = scenario.get("window", len(days) - 1)
    if type(value) is not int or not 1 <= value < len(days):
        raise ValueError("Window exceeds the frozen trading calendar.")
    return value


def price_risk(positions, returns, days, focus, benchmark):
    total = math.fsum(positions.values())
    covered = {s: v for s, v in positions.items() if v and all(d in returns.get(s, {}) for d in days)}
    capital = math.fsum(covered.values())
    result = {"sessions": len(days), "first": days[0], "last": days[-1],
              "complete": math.isclose(capital, total, rel_tol=1e-13),
              "covered_fraction": capital / total, "covered_amount": capital, "covered_symbols": sorted(covered),
              "excluded": sorted(s for s, v in positions.items() if v and s not in covered)}
    if len(days) < 2 or not capital:
        return result
    relevant = set(covered) | set(focus) | {benchmark}
    vectors = {s: [r[d] for d in days] for s, r in returns.items() if s in relevant and all(d in r for d in days)}
    sleeve = [math.fsum(covered[s] * vectors[s][i] for s in covered) / capital for i in range(len(days))]
    variance = stats.variance(sleeve)
    result["covered_annualized_volatility"] = math.sqrt(252 * variance)
    result["annualized_volatility"] = result["covered_annualized_volatility"] if result["complete"] else None
    result["variance_shares"] = {
        s: covered[s] / capital * stats.covariance(vectors[s], sleeve) / variance for s in covered
    } if variance else {}
    dispersions = {s: stats.stdev(v) for s, v in vectors.items()}
    corr = {}
    for s, t in combinations(sorted(s for s in vectors if dispersions[s] > 0), 2):
        corr[(s, t)] = stats.correlation(vectors[s], vectors[t])
    result["strongest_pairs"] = [{"a": a, "b": b, "pearson": v}
        for (a, b), v in sorted(((k, c) for k, c in corr.items() if all(s in covered for s in k)),
                               key=lambda x: -x[1])[:10]]
    result["focus_pairs"] = [{"a": a, "b": b, "pearson": corr.get(tuple(sorted((a, b))))}
                             for a, b in combinations(focus, 2)]
    result["benchmark"] = benchmark
    if benchmark in vectors and dispersions[benchmark] > 0:
        b = vectors[benchmark]
        result["covered_benchmark_beta"] = stats.covariance(sleeve, b) / dispersions[benchmark] ** 2
        if len(focus) >= 2 and all(s in covered for s in focus):
            focus_capital = math.fsum(covered[s] for s in focus)
            basket = [math.fsum(covered[s] * vectors[s][i] for s in focus) / focus_capital for i in range(len(days))]
            result["focus_basket"] = {"symbols": focus, "amount": focus_capital,
                "annualized_volatility": stats.stdev(basket) * math.sqrt(252),
                "benchmark_volatility": dispersions[benchmark] * math.sqrt(252),
                "benchmark_correlation": stats.correlation(basket, b) if stats.stdev(basket) else None,
                "annualized_tracking_error": stats.stdev([x-y for x, y in zip(basket, b)]) * math.sqrt(252)}
        betas = {s: stats.covariance(vectors[s], b) / dispersions[benchmark] ** 2 for s in focus if s in vectors}
        result["focus_betas"] = betas
        residuals = {s: [x - betas[s] * y for x, y in zip(vectors[s], b)]
                     for s in betas if s != benchmark}
        for pair in result["focus_pairs"]:
            x, y = residuals.get(pair["a"]), residuals.get(pair["b"])
            if x and y and stats.stdev(x) > 1e-12 and stats.stdev(y) > 1e-12:
                pair["benchmark_residual_pearson"] = stats.correlation(x, y)
    return result


def historical(packet, positions, proposals, scenario):
    valid = {"kind", "benchmark", "window", "count", "focus"}
    if set(scenario) - valid:
        raise ValueError("Unknown historical scenario parameter.")
    benchmark = scenario.get("benchmark")
    if not isinstance(benchmark, str) or not SYMBOL.fullmatch(benchmark) or benchmark == "CASH":
        raise ValueError("Specify a traded benchmark symbol.")
    full = packet["calendar"]
    window = window_size(scenario, full)
    count = scenario.get("count", min(25, window))
    if type(count) is not int or not 1 <= count <= window:
        raise ValueError("The stress-day count must fit the requested window.")
    focus = scenario.get("focus", [])
    if (not isinstance(focus, list) or len(focus) > 12 or
        any(not isinstance(x, str) or not SYMBOL.fullmatch(x) for x in focus) or len(set(focus)) != len(focus)):
        raise ValueError("Choose up to twelve distinct focus listings.")
    days = full[-(window + 1):]
    returns = returns_for(packet, days)
    short = min(63, window)
    risks = [price_risk(positions, returns, days[-period:], focus, benchmark) for period in dict.fromkeys((window, short))]
    bench = returns.get(benchmark, {})
    gaps = [d for d in days[1:] if d not in bench]
    if gaps:
        return {"status": "benchmark_gap", "benchmark_missing": gaps, "selected_dates": [],
                "baseline": None, "alternatives": [], "risk": risks}
    dates = sorted(days[1:], key=lambda d: (bench[d], d))[:count]
    baseline = loss(positions, returns, dates)
    comparisons = [{"name": name, "after": loss(updated, returns, dates),
                    "incremental": loss(delta, returns, dates)} for name, updated, delta in proposals]
    return {"status": "partial" if baseline["missing"] or any(x["after"]["missing"] for x in comparisons) else "complete",
            "selected_dates": dates, "benchmark_returns": {d: bench[d] for d in dates},
            "baseline": baseline, "alternatives": comparisons, "risk": risks}


def shock_loss(positions, bounds):
    terms, missing = {}, []
    for s, amount in positions.items():
        if not amount:
            continue
        if s not in bounds:
            missing.append(s)
            continue
        terms[s] = sorted(-amount * r for r in bounds[s])
    interval = [math.fsum(v[i] for v in terms.values()) for i in (0, 1)]
    return {"loss_range": None if missing else interval, "covered_loss_range": interval if terms else None,
            "covered_amount": math.fsum(positions[s] for s in terms), "contributions": terms, "missing": missing}


def forward_shock(positions, proposals, scenario):
    if set(scenario) != {"kind", "shocks", "assumption", "horizon"}:
        raise ValueError("Provide shocks, a stated assumption or source, and a horizon.")
    if not all(isinstance(scenario[k], str) and 0 < len(scenario[k].strip()) <= 2000 for k in ("assumption", "horizon")):
        raise ValueError("Describe the shock assumption and horizon.")
    shocks = scenario["shocks"]
    if not isinstance(shocks, dict) or len(shocks) > 600:
        raise ValueError("Shocks must map listings to fractional returns or [low, high].")
    bounds = {"CASH": (0.0, 0.0)}
    for s, value in shocks.items():
        if not isinstance(s, str) or not SYMBOL.fullmatch(s) or s == "CASH":
            raise ValueError("Invalid shock listing. Base cash has zero return.")
        pair = value if isinstance(value, list) else [value, value]
        if len(pair) != 2:
            raise ValueError("Use two endpoints for a shock interval.")
        low, high = map(number, pair)
        if not -1 <= low <= high:
            raise ValueError("Shock lower bound must be at least -100% and no greater than the upper bound.")
        bounds[s] = (low, high)
    baseline = shock_loss(positions, bounds)
    comparisons = [{"name": name, "after": shock_loss(updated, bounds), "incremental": shock_loss(delta, bounds)}
                   for name, updated, delta in proposals]
    return {"status": "partial" if baseline["missing"] or any(x["after"]["missing"] for x in comparisons) else "complete",
            "baseline": baseline, "alternatives": comparisons}


def analyze(packet, alternatives, scenario, as_of, *, calendar_verified=False):
    positions = validate(packet, check_exchange_calendar=not calendar_verified)
    if instant(as_of) != instant(packet["as_of"]):
        raise ValueError("The requested cutoff must match the frozen position and price snapshot.")
    if not isinstance(scenario, dict):
        raise ValueError("Specify a portfolio scenario.")
    proposals = changes_for(positions, alternatives)
    if scenario.get("kind") == "historical_worst":
        result = historical(packet, positions, proposals, scenario)
    elif scenario.get("kind") == "shock":
        result = forward_shock(positions, proposals, scenario)
    else:
        raise ValueError("Choose historical_worst or shock.")
    symbols = set(positions) | set(packet["series"]) | {s for _, _, delta in proposals for s in delta}
    gaps = {}
    for s in sorted(symbols - {"CASH"}):
        quotes = packet["series"].get(s, {})
        if len(quotes) != len(packet["calendar"]):
            meta = packet.get("sources", {}).get(s, {})
            gaps[s] = {"available_closes": len(quotes), "first": min(quotes, default=None), "last": max(quotes, default=None),
                       "reason": meta.get("gap") or ("Listing first session " + meta["first_session"]
                               if meta.get("first_session") else "Incomplete daily history in the frozen window.")}
    return {"method": METHOD, "as_of": packet["as_of"], "currency": packet["currency"],
            "unit": packet.get("unit", "amount"), "kind": packet["kind"], "return_basis": packet["return_basis"],
            "position_source": packet["position_source"], "calendar": packet.get("calendar_name", "user-supplied"),
            "capital": math.fsum(positions.values()), "position_count": sum(v > 0 for v in positions.values()),
            "provenance": {"membership_as_of": packet.get("membership_as_of"), "expected_closes": len(packet["calendar"]),
                           "first_close": packet["calendar"][0], "last_session": packet["calendar"][-1],
                           "market_archive": packet.get("acquisition", {}).get("market_archive")},
            "coverage_notes": gaps,
            "scenario": scenario, "requested_alternatives": alternatives, "source_notes": packet.get("source_notes", []),
            "relationships": packet.get("relationships", []), **result}


def store_root(db):
    location = db.execute("PRAGMA database_list").fetchone()[2]
    if not location:
        raise ValueError("Portfolio snapshots require a local desk directory.")
    return Path(location).parent / "portfolio"


def snapshot_path(root, ref):
    if not isinstance(ref, str) or not REFERENCE.fullmatch(ref):
        raise ValueError("Invalid portfolio snapshot reference.")
    return root / "snapshots" / f"{ref}.json"


def register(root, packet):
    validate(packet)
    ref = digest(packet)
    path = snapshot_path(root, ref)
    if not path.exists():
        save_json(path, packet)
    return ref


def load_snapshot(root, ref):
    path = snapshot_path(root, ref)
    if not path.is_file():
        raise ValueError("Portfolio snapshot unavailable in this desk.")
    frozen = json.loads(path.read_text(encoding="utf-8"))
    if digest(frozen) != ref:
        raise ValueError("Frozen portfolio checksum did not match.")
    return frozen


def compare(root, snapshot_ref, alternatives, scenario, as_of):
    packet = load_snapshot(root, snapshot_ref)
    if instant(as_of) != instant(packet["as_of"]):
        raise ValueError("The requested cutoff must match the frozen snapshot.")
    as_of = packet["as_of"]
    if isinstance(scenario, dict) and scenario.get("kind") == "historical_worst":
        scenario = dict(scenario)
        window = window_size(scenario, packet["calendar"])
        scenario.setdefault("window", window)
        scenario.setdefault("count", min(25, window))
        scenario.setdefault("focus", [])
    key = digest([METHOD, snapshot_ref, alternatives, scenario, as_of])
    result_file = root / "reports" / (key + ".json")
    if result_file.is_file():
        return read_report(root, key)
    # Registration checked the exchange calendar. Its exact dates are covered by the snapshot digest.
    result = analyze(packet, alternatives, scenario, as_of, calendar_verified=True)
    result.update(snapshot_ref=snapshot_ref, report_ref=key)
    result["integrity_sha256"] = digest(result)
    save_json(result_file, result)
    return result


def read_report(root, reference):
    if not isinstance(reference, str) or not REFERENCE.fullmatch(reference):
        raise ValueError("Invalid portfolio report reference.")
    path = root / "reports" / (reference + ".json")
    if not path.is_file():
        raise ValueError("Portfolio report unavailable in this desk.")
    result = json.loads(path.read_text(encoding="utf-8"))
    checksum = result.pop("integrity_sha256", None)
    if result.get("report_ref") != reference or digest(result) != checksum:
        raise ValueError("Saved comparison checksum did not match.")
    result["integrity_sha256"] = checksum
    return result


def compare_for_desk(db, snapshot_ref, alternatives, scenario, as_of):
    from .db import write
    from .question_sources import from_portfolio
    result = compare(store_root(db), snapshot_ref, alternatives, scenario, as_of)
    with write(db):
        from_portfolio(db, result)
    return result


def recheck(root, previous_report, snapshot_ref):
    before = read_report(root, previous_report)
    current = load_snapshot(root, snapshot_ref)
    if instant(current["as_of"]) < instant(before["as_of"]):
        raise ValueError("Choose a snapshot at or after the original market cutoff.")
    if (before["currency"], before["unit"], before["return_basis"], before["kind"]) != (
            current["currency"], current.get("unit", "amount"), current["return_basis"], current["kind"]):
        raise ValueError("Rechecks require the same currency, units, position type and return definition.")
    prior_packet = load_snapshot(root, before["snapshot_ref"])
    old_scenario = dict(before["scenario"])
    if old_scenario["kind"] == "historical_worst":
        old_scenario.setdefault("window", len(prior_packet["calendar"]) - 1)
    after = compare(root, snapshot_ref, before["requested_alternatives"], old_scenario, current["as_of"])
    original, updated = prior_packet["positions"], current["positions"]
    def edges(rows):
        return {(row["symbol"], row["relation"], row["entity"], row["version"]) for row in rows}
    old_edges, new_edges = edges(before["relationships"]), edges(after["relationships"])
    return {"previous_report": previous_report, "current_report": after["report_ref"],
            "previous_cutoff": before["as_of"], "current_cutoff": after["as_of"],
            "previous_status": before["status"], "current_status": after["status"],
            "positions_changed": sorted(s for s in original.keys() | updated.keys() if original.get(s, 0) != updated.get(s, 0)),
            "new_or_revised_evidence": sorted(new_edges - old_edges), "retired_evidence": sorted(old_edges - new_edges),
            "previous_baseline": before["baseline"], "current_baseline": after["baseline"]}


def reviewed_relationships(db, symbols, as_of):
    """Freeze only reviewed evidence available at the cutoff, including historical revocations."""
    from . import exposure

    ids = {r["id"] for r in symbols if r.get("id")}
    if not ids:
        return []
    stamp = instant(as_of).isoformat()
    rows = db.execute("""
        SELECT p.*, i.ticker, a.observed_at AS approved_at FROM exposure_proposals p
        JOIN instruments i ON i.id=p.instrument_id
        JOIN evidence_passages ep ON ep.id=p.passage_id
        JOIN exposure_decisions a ON a.proposal_id=p.id AND a.state='approved'
        LEFT JOIN exposures old ON old.id=p.legacy_id
        WHERE julianday(a.observed_at)<=julianday(?) AND julianday(ep.available_at)<=julianday(?)
        AND (p.expires_on IS NULL OR p.expires_on>=?)
        AND (p.legacy_id IS NULL OR ((old.valid_from IS NULL OR julianday(old.valid_from)<=julianday(?))
              AND (old.valid_until IS NULL OR julianday(old.valid_until)>julianday(?))))
        AND NOT EXISTS(SELECT 1 FROM exposure_decisions r WHERE r.proposal_id=p.id AND r.state='revoked'
                       AND julianday(r.observed_at)<=julianday(?))
        ORDER BY p.id""", (stamp, stamp, stamp[:10], stamp, stamp, stamp))
    result = []
    for row in rows:
        if row["instrument_id"] not in ids and row["counterparty_id"] not in ids:
            continue
        passage = exposure._passage(db, row["instrument_id"], row["passage_id"])
        if passage and instant(passage["received_at"]) <= instant(as_of):
            result.append({"symbol": row["ticker"], "entity": row["entity"], "relation": row["relation"],
                           "source_url": passage["publisher_url"], "passage_id": row["passage_id"],
                           "quotation": row["quotation"], "received_at": passage["received_at"],
                           "approved_at": row["approved_at"], "version": passage["version_hash"]})
    return result


def tool_spec():
    symbol = {"type": "string", "pattern": "^" + SYMBOL.pattern.replace(r"\Z", "$")}
    value_map = {"type": "object", "propertyNames": symbol, "additionalProperties": {"type": "number"}}
    def object_schema(properties, required=None):
        return {"type": "object", "properties": properties, "additionalProperties": False,
                "required": list(properties) if required is None else required}
    text = {"type": "string"}
    historical_schema = object_schema({"kind": {"const": "historical_worst"}, "benchmark": symbol,
        "window": {"type": "integer", "minimum": 1, "maximum": 1260}, "count": {"type": "integer", "minimum": 1},
        "focus": {"type": "array", "items": symbol, "uniqueItems": True, "maxItems": 12}}, ["kind", "benchmark"])
    pair = {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}
    shock = object_schema({"kind": {"const": "shock"}, "horizon": text, "assumption": text,
        "shocks": {**value_map, "additionalProperties": {"oneOf": [{"type": "number"}, pair]}}})
    return {"name": "analyze_portfolio_change",
        "description": "Replay self-funded changes on a private frozen snapshot. Pass its reference and exact cutoff from the local Portfolio page. Positive incremental loss means more loss. Empty alternatives analyze the base alone.",
        "inputSchema": object_schema({"snapshot_ref": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
            "as_of": text, "alternatives": {"type": "array", "maxItems": 12,
                "items": object_schema({"name": text, "changes": value_map})},
            "scenario": {"oneOf": [historical_schema, shock]}})}

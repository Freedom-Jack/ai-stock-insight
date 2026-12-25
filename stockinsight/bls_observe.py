"""Take one BLS release/API sample, or summarize saved samples offline."""

import argparse
import hashlib
import json
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from http.client import HTTPException
from pathlib import Path

from . import macro, market_feeds, monitor_feeds
from .db import instant, now


# Keep the diagnostic series and endpoint comparable to prior manual samples.
API = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
RELEASES = {
    "cpi": ("Consumer Price Index", macro.SERIES["cpi"][2:]),
    "empsit": ("The Employment Situation", macro.SERIES["jobs"][1:]),
}


def release_snapshot(raw, headline, target):
    # The recurring heading identifies the reported month. Next month's schedule also appears in the body.
    text = monitor_feeds._text(raw.decode("utf-8-sig", errors="replace"))
    match = re.search(re.escape(headline) + r"\s*[-–—]\s*([A-Z]+) (\d{4})\b", text, re.I)
    if not match or not re.search(r"\bUSDL-\d{2}-\d+\b", text):
        raise ValueError("Unrecognized release body.")
    month = macro.MONTHS.index(match[1].title()) + 1
    period = f"{match[2]}-{month:02}"
    status = "visible" if period == target else "previous" if period < target else "superseded"
    return {"state": status, "reported_period": period, "excerpt": text[match.start():match.end()+450]}


def api_snapshot(raw, series_ids, target):
    series = macro.series_rows(raw)
    if set(series) != set(series_ids):
        raise ValueError("Missing or unexpected series.")
    result = {}
    for sid, rows in series.items():
        periods = macro.monthly_values(rows)
        latest = max(periods, default=None)
        value = periods.get(target)
        if value is not None:
            state = "visible"
        elif latest and latest < target and periods[latest] is not None:
            state = "previous"
        else:
            state = "unknown"
        result[sid] = {"state": state, "value": str(value) if value is not None else None, "latest_period": latest}
    states = {entry["state"] for entry in result.values()}
    return {"state": states.pop() if len(states) == 1 else "mixed", "series": result}


def _sample(kind, url, body, parse, directory):
    record = {"url": url, "started_at": now(), "state": "unknown"}
    if body:
        record["request"] = body
    try:
        raw = market_feeds.request(url, {}, {}, json_body=body)
    except (ValueError, OSError, HTTPException) as exc:
        return {**record, "finished_at": now(), "http_status": getattr(exc, "status", None), "error": str(exc)}
    record.update(received_at=now(), http_status=200, sha256=hashlib.sha256(raw).hexdigest())
    (directory / kind).write_bytes(raw)
    try:
        record.update(parse(raw))
    except (ValueError, KeyError, TypeError) as exc:
        record["error"] = str(exc)
    return record


def _month(period):
    target = date.fromisoformat(period + "-01")
    if target.isoformat()[:7] != period:
        raise ValueError("Use YYYY-MM for the reference month.")
    return target


def observe(release, period, output):
    target = _month(period)
    headline, series = RELEASES[release]
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=f"{release}-{period}-{now()[:19].replace(':','')}-", dir=output))
    body = {"seriesid": list(series), "startyear": str(target.year-1), "endyear": str(target.year)}
    release_url = f"https://www.bls.gov/news.release/{release}.nr0.htm"
    with ThreadPoolExecutor(max_workers=2) as pool:
        page = pool.submit(_sample, "release.html", release_url, None,
                           lambda raw: release_snapshot(raw, headline, period), directory)
        api = pool.submit(_sample, "series.json", API, body, lambda raw: api_snapshot(raw, series, period), directory)
        record = {"release": release, "period": period, "page": page.result(), "api": api.result()}
    path = directory / "sample.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path, record


def _window(observations):
    first = min((end for state, start, end in observations if state == "visible"), default=None)
    previous = max((start for state, start, end in observations
                    if state == "previous" and (first is None or end <= first)), default=None)
    return {"last_previous_request_at": previous, "first_visible_received_at": first}


def _seconds(left, right):
    if left is not None and right is not None:
        return (datetime.fromisoformat(left) - datetime.fromisoformat(right)).total_seconds()
    return None


def summarize(release, period, directory):
    _month(period)
    paths = sorted(directory.glob(f"{release}-{period}-*/sample.json"))
    if not paths:
        raise ValueError(f"No {release} samples for {period} in {directory}.")
    series = RELEASES[release][1]
    observations = {key: [] for key in ("page", "api", *series)}
    for path in paths:
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record["release"], record["period"]) != (release, period):
            raise ValueError(f"Sample release or period mismatch: {path}")
        for key in ("page", "api"):
            item = record[key]
            if item["http_status"] != 200 or "error" in item:
                continue
            start, end = instant(item["started_at"]), instant(item["received_at"])
            if end < start:
                raise ValueError(f"Receipt precedes request: {path}")
            state = item["state"]
            if key == "api":
                details = item["series"]
                for sid in series:
                    observations[sid].append((details[sid]["state"], start, end))
                # One series still showing an earlier month rules out a complete new release.
                if any(details[sid]["state"] == "previous" for sid in series):
                    state = "previous"
            observations[key].append((state, start, end))
    windows = {key: _window(rows) for key, rows in observations.items()}
    page = windows["page"]
    differences = {}
    for key in ("api", *series):
        window = windows[key]
        differences[key] = {
            "lower": _seconds(window["last_previous_request_at"], page["first_visible_received_at"]),
            "upper": _seconds(window["first_visible_received_at"], page["last_previous_request_at"]),
        }
    return {"release": release, "period": period, "samples": len(paths), "windows": windows,
            "api_minus_page_seconds": differences}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", choices=RELEASES)
    parser.add_argument("period", help="Reference month YYYY-MM")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="Parent directory for a new observation")
    mode.add_argument("--summarize", type=Path, metavar="DIR", help="Summarize observations offline")
    args = parser.parse_args()
    try:
        if args.summarize is not None:
            print(json.dumps(summarize(args.release, args.period, args.summarize), indent=2))
            return
        path, record = observe(args.release, args.period, args.output)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"{path}  page={record['page']['state']} api={record['api']['state']}")


if __name__ == "__main__":
    main()

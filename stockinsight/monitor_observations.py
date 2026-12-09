"""Employment releases and NVDA price moves from named public publishers."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from zoneinfo import ZoneInfo

from .db import instant

BLS_HOST = "api.bls.gov"
BLS_PATH = "/publicAPI/v2/timeseries/data/"
PAYROLL = "CES0000000001"
UNEMPLOYMENT = "LNS14000000"
BLS_RELEASE = "https://www.bls.gov/news.release/empsit.htm"
NASDAQ_CHART = "https://api.nasdaq.com/api/quote/NVDA/chart?assetclass=stocks"
NASDAQ_QUOTE = "https://www.nasdaq.com/market-activity/stocks/nvda"
EMPLOYMENT = "employment_report"
PRICE = "market_anomaly"
ET = ZoneInfo("America/New_York")


def fresh_first_poll(item, stamp):
    if item["kind"] == PRICE and item.get("published_at"):
        return timedelta(0) <= datetime.fromisoformat(stamp) - datetime.fromisoformat(item["published_at"]) <= timedelta(hours=30)
    if item["kind"] != EMPLOYMENT:
        return False
    today = datetime.fromisoformat(stamp).astimezone(ET).date()
    previous = today.replace(day=1) - timedelta(days=1)
    return today.day <= 10 and item["period"] == previous.strftime("%Y-%m")


def next_check(source_id, stamp, interval):
    clock = datetime.fromisoformat(stamp)
    due = clock + timedelta(seconds=interval)
    local = clock.astimezone(ET)
    if source_id == "bls_employment":
        if local.weekday() < 5:
            due = min([due] + [candidate for hour, minute in ((8, 35), (9, 5), (12, 5))
                               if (candidate := local.replace(hour=hour, minute=minute, second=0, microsecond=0)) > local])
        return instant(due.isoformat())
    from .monitor_market import session

    today = session(stamp)
    if today and today[0] <= due <= today[1] + timedelta(minutes=20):
        return instant(due.isoformat())
    for delta in range(8):
        day = local + timedelta(days=delta)
        bounds = session(instant(day.isoformat()))
        if bounds and bounds[0] > clock:
            return instant((bounds[0] + timedelta(minutes=5)).isoformat())
    return instant(due.isoformat())


def _series(raw, expected):
    answer = json.loads(raw)
    if answer["status"] != "REQUEST_SUCCEEDED":
        raise ValueError("BLS did not return a successful series response.")
    series, = answer["Results"]["series"]
    if series["seriesID"] != expected:
        raise ValueError("BLS returned a different series.")
    points = {}
    for value in series["data"]:
        period = value["period"]
        if not re.fullmatch(r"M(?:0[1-9]|1[0-2])", period):
            continue
        key = (int(value["year"]), int(period[1:]))
        if key in points:
            raise ValueError("BLS returned a duplicate month.")
        points[key] = value["value"]
    if not points:
        raise ValueError("BLS did not return usable monthly observations.")
    return points


def employment(payroll_raw, unemployment_raw, received):
    try:
        payroll = _series(payroll_raw, PAYROLL)
        unemployment = _series(unemployment_raw, UNEMPLOYMENT)
        year, month = period = max(payroll)
        if period != max(unemployment):
            raise ValueError("BLS payroll and unemployment release months do not yet agree.")
        prior = (year, month - 1) if month > 1 else (year - 1, 12)
        current, previous, rate = map(Decimal, (payroll[period], payroll[prior], unemployment[period]))
        clock = datetime.fromisoformat(received).astimezone(ET)
        if not (all(value.is_finite() for value in (current, previous, rate))
                and current >= 0 and previous >= 0 and 0 <= rate <= 100
                and (year, month) < (clock.year, clock.month)
                and current == int(current) and previous == int(previous)):
            raise ValueError("BLS employment observations are outside their expected units or period.")
    except (KeyError, TypeError, InvalidOperation) as err:
        raise ValueError("BLS employment response is incomplete.") from err
    label = f"{year:04d}-{month:02d}"
    change = int(current - previous) * 1000
    summary = (
        f"BLS U.S. Employment Situation for {label}. Seasonally adjusted total nonfarm payrolls "
        f"changed {change:+,} from the previous month ({int(previous)*1000:,} to {int(current)*1000:,}). "
        f"The seasonally adjusted unemployment rate was {rate:.1f}%. "
        "BLS data series are subject to revision. The feed records when these values were observed."
    )
    return {
        "external_id": label, "kind": EMPLOYMENT, "title": f"U.S. Employment Situation · {label}",
        "summary": summary, "url": BLS_RELEASE, "status": "published",
        "period": label, "payroll_change": change, "unemployment_rate": str(rate),
        "source_series": [f"https://{BLS_HOST}{BLS_PATH}{series}" for series in (PAYROLL, UNEMPLOYMENT)],
    }


def _price(value):
    if isinstance(value, bool):
        raise ValueError("Invalid Nasdaq price.")
    price = Decimal(str(value).replace("$", "").replace(",", ""))
    if not price.is_finite() or price <= 0:
        raise ValueError("Invalid Nasdaq price.")
    return price


def nasdaq_moves(raw, received):
    from . import monitor_market

    try:
        response = json.loads(raw)["data"]
        if response["symbol"] != "NVDA" or response["exchange"] != "NASDAQ-GS":
            raise ValueError("Nasdaq returned a different listing.")
        previous = _price(response["previousClose"])
        chart = response["chart"]
        if not isinstance(chart, list) or not 1 <= len(chart) <= 1500:
            raise ValueError("Nasdaq did not return a bounded session chart.")
        # Nasdaq's chart x encodes an Eastern wall time. The labeled time and all
        # quote points must agree with that representation before treating it as ET.
        as_of = re.fullmatch(r"([A-Za-z]{3} \d{1,2}, \d{4})(?: \d{1,2}:\d{2} [AP]M ET)?", response["timeAsOf"])
        if not as_of:
            raise ValueError("Nasdaq did not identify the chart's trading date.")
        reported_day = datetime.strptime(as_of[1], "%b %d, %Y").date()
        session_day_start = datetime.combine(reported_day, datetime.min.time(), UTC)
        overnight_start = session_day_start - timedelta(hours=3)
        next_day_start = session_day_start + timedelta(days=1)
        clock = datetime.fromisoformat(received)
        bounds = monitor_market.session(instant(datetime.combine(
            reported_day, datetime.min.time(), monitor_market.ET).isoformat()))
        if not bounds:
            raise ValueError("Nasdaq quote date was not a regular trading session.")
        threshold = Decimal(str(monitor_market._config("GAP_PCT", 5)))
        earliest = {}
        last_minute = None
        for point in sorted(chart, key=lambda item: item["x"]):
            wall = datetime.fromtimestamp(point["x"] / 1000, UTC)
            label = datetime.strptime(point["z"]["dateTime"], "%I:%M %p ET").time()
            if wall.time() != label or not overnight_start <= wall < next_day_start:
                raise ValueError("Nasdaq chart time disagrees with its trading-date label.")
            # Nasdaq's expanded trading-day chart can start the evening before.
            # Those points are valid chart data, but this alert uses regular-session prices.
            if wall < session_day_start:
                continue
            at = wall.replace(tzinfo=monitor_market.ET)
            if not bounds[0] <= at < bounds[1] or at + timedelta(minutes=1) > clock:
                continue
            if last_minute == at:
                raise ValueError("Nasdaq returned duplicate price minutes.")
            last_minute = at
            price = _price(point["y"])
            if price != _price(point["z"]["value"]):
                raise ValueError("Nasdaq chart price disagrees with its value label.")
            move = (price / previous - 1) * 100
            if abs(move) >= threshold and clock - at <= timedelta(hours=30):
                earliest.setdefault("up" if move > 0 else "down", (at, price, move))
    except (KeyError, TypeError, InvalidOperation, OverflowError) as err:
        raise ValueError("Nasdaq price chart is incomplete.") from err
    return [{
        "external_id": f"NVDA/{reported_day}/{direction}", "kind": PRICE,
        "title": f"NVDA {move:+.2f}% versus previous close",
        "summary": (
            f"Nasdaq's public last-sale chart recorded NVIDIA (NVDA) at USD {price} at "
            f"{at:%Y-%m-%d %H:%M %Z}, {move:+.2f}% from the chart's USD {previous} previous close. "
            "This is an observed regular-session price move. The chart does not identify its cause."
        ),
        "url": NASDAQ_QUOTE, "symbol": "NVDA", "status": "observed",
        "event_at": instant(at.isoformat()), "published_at": instant(at.isoformat()), "price": str(price),
        "previous_close": str(previous), "change_pct": str(round(move, 4)), "threshold_pct": str(threshold),
    } for direction, (at, price, move) in earliest.items()]


def fetch_employment(fetch, received):
    raw = [fetch(BLS_HOST, BLS_PATH + series, limit=150_000) for series in (PAYROLL, UNEMPLOYMENT)]
    stamp = received()
    item = employment(*raw, stamp)
    item["response_hashes"] = [hashlib.sha256(body).hexdigest() for body in raw]
    return item, stamp

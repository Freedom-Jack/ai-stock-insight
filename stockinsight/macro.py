"""Independent release calendar and low-volume BLS observations. A schedule is never a release."""

import json
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html.parser import HTMLParser
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .db import instant, now


ET = ZoneInfo("America/New_York")
MONTHS = "January February March April May June July August September October November December".split()
SERIES = {
    "cpi": ("CPI", "CUSR0000SA0", "CUUR0000SA0"),
    "ppi": ("PPI 最终需求", "WPSFD4", "WPUFD4"),
    "jobs": ("非农就业与失业率", "CES0000000001", "LNS14000000"),
}
RELEASE_LINKS = {
    "/news.release/cpi.toc.htm": "cpi",
    "/news.release/ppi.toc.htm": "ppi",
    "/ppi/": "ppi",
    "/news.release/empsit.toc.htm": "jobs",
}
DAY_LIMIT = 18  # Leave headroom below the unregistered BLS limit of 25 queries/day.


def _month(day, distance):
    year, index = divmod(day.year * 12 + day.month - 1 - distance, 12)
    return f"{year:04}-{index+1:02}"


class _Calendar(HTMLParser):
    """Recognize the dated NY Fed table, BLS release links and their adjacent ET times."""

    def __init__(self, day):
        super().__init__()
        self.month = day.replace(day=1)
        self.header = f"{MONTHS[day.month-1]} {day.year}"
        self.verified = False
        self.cells = {}
        self.in_cell = self.in_link = False
        self.day = self.key = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "td":
            self.in_cell = "somatdR" in (attrs.get("class") or "").split()
            self.day = self.key = None
        elif tag == "a" and self.in_cell:
            self.in_link = True
            link = urlsplit(attrs.get("href") or "")
            self.key = (RELEASE_LINKS.get(link.path.lower())
                        if link.hostname in {"bls.gov", "www.bls.gov"} else None)

    def handle_endtag(self, tag):
        if tag == "td":
            self.in_cell = self.in_link = False
        if tag == "a":
            self.in_link = False

    def handle_data(self, text):
        text = " ".join(text.split())
        if text == self.header:
            self.verified = True
        if not self.in_cell or self.in_link or not text:
            return
        if not self.day and re.fullmatch(r"\d{1,2}", text):
            self.day = self.month.replace(day=int(text))
        elif self.key and self.day:
            # An unexpected layout must not borrow a time from a different indicator.
            local = datetime.strptime(text, "(%H:%M)").time()
            stamp = instant(datetime.combine(self.day, local, ET).isoformat())
            if self.key in self.cells and self.cells[self.key] != stamp:
                raise ValueError("Ambiguous economic schedule.")
            self.cells[self.key] = stamp
            self.key = None


def schedule(raw, day, url):
    parser = _Calendar(day)
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    if not parser.verified or not parser.cells:
        raise ValueError("Unconfirmed month or missing NY Fed economic schedule.")
    items = []
    for key, at in parser.cells.items():
        title = f"{SERIES[key][0]} · 预定发布"
        local = datetime.fromisoformat(at).astimezone(ET)
        items.append(dict(external_id=key + ":" + _month(day, 0), title=title, occurred_at=at,
                          text=f"{title} {local:%Y-%m-%d %H:%M} 美东时间，日期可能调整。", url=url))
    return items, sorted(SERIES.keys() - parser.cells.keys())


class _FOMC(HTMLParser):
    """Keep each meeting's month, day range and exact statement link in its own table row."""
    def __init__(self,year):
        super().__init__()
        self.year = None
        self.required = {year-1,year,year+1}
        self.header = False
        self.field = self.row = None
        self.depth = 0
        self.rows = []

    def handle_starttag(self,tag,attrs):
        attrs = dict(attrs)
        if tag=="h4":
            self.header = True
        if tag=="div":
            names = (attrs.get("class") or "").split()
            if "fomc-meeting" in names and self.year in self.required:
                if self.row:
                    raise ValueError("Incomplete meeting.")
                self.row = dict(year=self.year,month="",dates="",strategy=False,links=set())
            if self.row:
                self.depth += 1
                if "fomc-meeting__month" in names:
                    self.field = "month"
                if "fomc-meeting__date" in names:
                    self.field = "dates"
        if self.row and tag=="a":
            self.row["links"].add(attrs.get("href"))

    def handle_data(self,data):
        value = " ".join(data.split())
        if self.header and (hit:=re.fullmatch(r"(\d{4}) FOMC Meetings",value)):
            self.year=int(hit[1])
        if self.row and self.field:
            self.row[self.field]+=value
        if self.row and value=="Monetary Policy Strategy Meeting":
            self.row["strategy"]=True

    def handle_endtag(self,tag):
        if tag=="h4":
            self.header = False
        if tag=="div" and self.row:
            self.field = None
            self.depth -= 1
            if not self.depth:
                self.rows.append(self.row)
                self.row = None


def fomc(raw,day,url):
    parser = _FOMC(day.year)
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    months = {label.lower():n for n,name in enumerate(MONTHS,1) for label in (name,name[:3])}
    months["sept"] = 9
    meetings = {}
    for r in parser.rows:
        # A notation vote or a conference call is not a scheduled two-day meeting.
        match = re.fullmatch(r"(\d{1,2})[-–](\d{1,2})\*?",r["dates"])
        if not match:
            if "-" in r["dates"] or "–" in r["dates"]:
                raise ValueError("Unrecognized meeting range.")
            continue
        names = [months[m.strip(". ").lower()] for m in r["month"].split("/")]
        start = date(r["year"],names[0],int(match[1]))
        end = date(r["year"],names[-1],int(match[2]))
        if (end-start).days!=1 or end in meetings:
            raise ValueError("Conflicting meeting dates.")
        if end<day-timedelta(days=42):
            continue
        path = f"/newsevents/pressreleases/monetary{end:%Y%m%d}a.htm"
        href = "https://www.federalreserve.gov"+path
        title = "FOMC 货币政策战略会议" if r["strategy"] else "FOMC 预定会议"
        meetings[end] = dict(external_id="fomc:"+str(end),occurred_at=str(end),starting=str(start),
             strategy=r["strategy"],title=f"{title} · {start} 至 {end}",url=url,
             text=f"{title}，美东日期 {start} 至 {end}。会议安排可能修订，尚须核对正式声明。",
             statement=href if {href,path}&r["links"] else None)
    if parser.row or not any(key>=day for key in meetings):
        raise ValueError("No upcoming dated FOMC meetings.")
    return [meetings[d] for d in sorted(meetings)]


def record_meetings(db,items,stamp):
    if not items:
        raise ValueError("Missing meeting calendar.")
    today = datetime.fromisoformat(stamp).astimezone(ET).date().isoformat()
    for item in items:
        db.execute("""INSERT INTO policy_meetings VALUES(?,?,?,?,?,1,?) ON CONFLICT(ending)
            DO UPDATE SET starting=excluded.starting,strategy=excluded.strategy,
            first_seen=CASE WHEN NOT active OR starting<>excluded.starting OR strategy<>excluded.strategy
                       THEN excluded.first_seen ELSE first_seen END,checked_at=excluded.checked_at,
            active=1,statement=excluded.statement""",
            (item["occurred_at"],item["starting"],item["strategy"],stamp,stamp,item["statement"]))
    db.execute("UPDATE policy_meetings SET active=0 WHERE ending>=? AND checked_at<?",(today,stamp))


def monthly_values(rows):
    result = {}
    for entry in rows:
        marker = entry["period"]
        if marker == "M13":  # Annual average
            continue
        if not re.fullmatch(r"M(0[1-9]|1[0-2])", marker):
            raise ValueError("Unexpected BLS frequency.")
        period = date(int(entry["year"]), int(marker[1:]), 1).isoformat()[:7]
        if period in result:
            raise ValueError("Duplicate BLS reference month.")
        raw = entry["value"]
        if raw in ("-", ""):
            result[period] = None
            continue
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,12}(\.[0-9]{1,6})?", raw):
            raise ValueError("Invalid BLS value.")
        result[period] = Decimal(raw)
    return result


def _percent(current, base):
    if current is None or not base:
        return "缺可比值"
    result = ((current / base - 1) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{result:+.1f}%"


def _indicator(key, series, day):
    title, left, right = SERIES[key]
    first, second = monthly_values(series[left]), monthly_values(series[right])
    month = max(first)
    if month != max(second) or month >= _month(day, 0) or month < _month(day, 2):
        raise ValueError("BLS series have an unexpected or stale period.")
    a, b = first[month], second[month]
    if a is None or b is None:
        raise ValueError("Missing current BLS observation.")
    start = date.fromisoformat(month + "-01")
    prev = first.get(_month(start, 1))
    if key == "jobs":
        if b > 100 or a != int(a):
            raise ValueError("Invalid employment figures.")
        delta = f"{a-prev:+,} 千人" if prev is not None else "缺上月值"
        fact = f"季调非农就业 {a:,} 千人，月变动 {delta}，季调失业率 {b}%"
        method = f"{left} 本月 {a}，上月 {prev if prev is not None else '缺失'}，{right} 本月 {b}"
    else:
        year = second.get(_month(start, 12))
        fact = f"季调环比 {_percent(a, prev)}，未季调同比 {_percent(b, year)}"
        method = (f"{left} 本月 {a}，上月 {prev if prev is not None else '缺失'}，"
                  f"{right} 本月 {b}，上年同月 {year if year is not None else '缺失'}")
    return dict(external_id=key + ":" + month, title=f"美国 {month} {title} · {fact}",
                text=f"美国 {month} {title}，{fact}。按 BLS 最新可见序列复算，可能修订。{method}。"
                     "首次获取时间不代表公告时刻。", indicator=key, period=month)


def series_rows(raw):
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("status") != "REQUEST_SUCCEEDED":
        raise ValueError("BLS API unavailable or quota exhausted.")
    series = {}
    for row in data["Results"]["series"]:
        if row["seriesID"] in series:
            raise ValueError("Ambiguous BLS series.")
        series[row["seriesID"]] = row.get("data", [])
    return series


def indicators(raw, day):
    series = series_rows(raw)
    items, missing = [], []
    for key in SERIES:
        try:
            items.append(_indicator(key, series, day))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            missing.append(key)
    if not items:
        raise ValueError("No usable BLS series pairs.")
    return items, missing


def fetch(source, stamp):
    from .market_feeds import request
    day = datetime.fromisoformat(stamp).astimezone(ET).date()
    if source.id == "nyfed_schedule":
        month = MONTHS[day.month-1][:3].lower() + f"{day.year % 100:02}"
        url = f"{source.url}/i-{month}.html"
        raw = request(url, {}, {})
        items, missing = schedule(raw, day, url)
    else:
        body = {"seriesid": [s for _, a, b in SERIES.values() for s in (a, b)]}
        raw = request(source.url, {}, {}, json_body=body)
        items, missing = indicators(raw, day)
    partial = "缺失或不可比较的指标 " + ", ".join(missing) if missing else None
    return dict(raw=raw, status=200, received_at=now(), items=items, partial=partial)


def next_poll(stamp, *, failed=False):
    """Fixed ET probes cover common release windows even when the calendar itself fails."""
    local = datetime.fromisoformat(stamp).astimezone(ET)
    earliest = local + timedelta(seconds=60 if failed else 0)
    for delta in range(3):
        day = local.date() + timedelta(days=delta)
        slots = [(7, 45), (12, 15), (18, 15)]
        if day.weekday() < 5:
            slots += [(8, 30, 10), (8, 31, 15), (8, 33), (8, 36), (8, 41), (8, 48),
                      (8, 55), (9, 15), (10, 15), (15, 15)]
        for clock in sorted(slots):
            moment = datetime.combine(day, time(*clock), ET)
            if moment > earliest:
                return instant(moment.isoformat())
    raise ValueError("No BLS probe window.")


def reserve(db, stamp):
    """Charge before I/O, including timeouts, restarts and interrupted leases."""
    since = instant((datetime.fromisoformat(stamp) - timedelta(days=1)).isoformat())
    db.execute("DELETE FROM bls_probes WHERE at<=?", (since,))
    count, oldest = db.execute("SELECT count(*),min(at) FROM bls_probes").fetchone()
    if count >= DAY_LIMIT:
        return instant((datetime.fromisoformat(oldest) + timedelta(days=1, seconds=1)).isoformat())
    db.execute("INSERT INTO bls_probes VALUES(?)", (stamp,))
    return None

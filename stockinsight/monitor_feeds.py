"""Bounded, read-only adapters for named public feeds and watched SEC issuers."""

import calendar
import http.client
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from . import bls_calendar
from .db import instant, now


@dataclass(frozen=True)
class Source:
    id: str
    url: str
    kind: str
    interval: int
    cik: str | None = None
    symbol: str | None = None
    general: bool = False


FR_AGENCIES = ("industry-and-security-bureau", "trade-representative-office-of-united-states")
FR_URL = "https://www.federalregister.gov/api/v1/documents.json?" + urlencode(
    {"conditions[agencies][]": FR_AGENCIES, "order":"newest", "per_page":100}, doseq=True)


SOURCES = {s.id: s for s in (
    Source("fed_monetary", "https://www.federalreserve.gov/feeds/press_monetary.xml", "macro", 60),
    Source("fed_calendar", "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", "calendar", 86400),
    Source("bls_latest", "https://www.bls.gov/feed/bls_latest.rss", "macro", 120),
    Source("bea_release", "https://apps.bea.gov/rss/rss.xml", "macro", 120),
    Source("bls_calendar", "https://www.bls.gov/schedule/news_release/bls.ics", "calendar", 21600),
    Source("bea_calendar", "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics", "calendar", 21600),
    Source("nasdaq_halts", "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts", "halt", 60),
    Source("cnbc", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114", "news", 90,general=True),
    Source("bbc_world", "https://feeds.bbci.co.uk/news/world/rss.xml", "news", 90,general=True),
    Source("bbc_technology", "https://feeds.bbci.co.uk/news/technology/rss.xml", "news", 90,general=True),
    Source("federal_register", FR_URL, "regulation", 600),
    *(Source("edgar_" + name, "https://www.sec.gov/cgi-bin/browse-edgar?" + urlencode(
        dict(action="getcurrent",type=form,owner="only" if form=="4" else "include",count=100,output="atom")), "edgar", 60)
      for name,form in (("8k","8-K"), ("form4","4"), ("13d","SCHEDULE 13D"))),
    Source("issuer_news", "https://nvidianews.nvidia.com/cats/press_release.xml", "issuer", 600, "0001045810"),
    Source("nvda_events", "https://investor.nvidia.com/rss/event.aspx", "issuer", 3600, "0001045810"),
    Source("anthropic_ir", "https://investor.anthropic.com/rss/PressRelease.aspx", "issuer", 600, "0002130357"),
    Source("amd_ir_news", "https://ir.amd.com/news-events/press-releases/rss", "issuer", 600, "0000002488"),
)}
SEC_FORMS = {"8-K", "10-Q", "10-K", "NT 10-Q", "NT 10-K", "20-F", "40-F", "6-K"}


def source_for_issuer(cik):
    if not isinstance(cik, str) or not re.fullmatch(r"[0-9]{10}", cik):
        raise ValueError("Invalid SEC CIK.")
    return Source("sec:" + cik, f"https://data.sec.gov/submissions/CIK{cik}.json", "filing", 60, cik)


def _url(value, fallback):
    try:
        u = urlsplit(value or "")
        if u.scheme in ("https", "http") and u.hostname and not u.username and not u.password:
            return value
    except ValueError:
        pass
    return fallback


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _text(value):
    parser = _Text()
    parser.feed(value)
    return " ".join(" ".join(parser.parts).split())


def _halt(node):
    fields = {el.tag.rsplit("}", 1)[-1]: (el.text or "").strip() for el in node if el.tag.startswith("{")}
    symbol = fields["IssueSymbol"]
    def timestamp(day, clock):
        dt = datetime.strptime(day + " " + clock.split(".")[0], "%m/%d/%Y %H:%M:%S")
        zone = ZoneInfo("America/New_York")
        at = dt.replace(tzinfo=zone)
        if at.utcoffset() != at.replace(fold=1).utcoffset() or at.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != dt:
            raise ValueError("Ambiguous exchange time.")
        return instant(at.isoformat())
    start = timestamp(fields["HaltDate"], fields["HaltTime"])
    resumed = fields.get("ResumptionTradeTime")
    occurred = timestamp(fields["ResumptionDate"], resumed) if resumed else start
    return {"external_id": symbol + "|" + start, "occurred_at": occurred, "symbol": symbol,
            "text": " ".join(filter(None, [symbol, fields.get("ReasonCode"), fields["HaltDate"], fields["HaltTime"], resumed])),
            "title": symbol + (" · trade resumption" if resumed else " · trading halt")}


def _xml(raw):
    if b"\x00" in raw or re.search(rb"<!\s*(DOCTYPE|ENTITY)\b", raw, re.I):
        raise ValueError("Unsupported RSS declarations.")
    return ElementTree.fromstring(raw)


def _rss(source, raw):
    root = _xml(raw)
    channel = root.find("channel")
    if root.tag != "rss" or channel is None or channel.find("title") is None:
        raise ValueError("Unrecognized RSS channel.")
    for node in channel.findall("item"):
        title = _text(node.findtext("title") or "")
        summary = _text(node.findtext("description") or "")
        link = _url((node.findtext("link") or "").strip(), source.url)
        identity = node.findtext("guid") or (link if link != source.url else title)
        if not title or not identity:
            raise ValueError("Incomplete RSS item.")
        published = node.findtext("pubDate") or node.findtext("{*}date")
        if published:
            try:
                published = instant(published.strip())
            except ValueError:
                published = instant(parsedate_to_datetime(published.strip()).isoformat())
        item = dict(external_id=identity, title=title, text=summary or title, url=link, published_at=published)
        categories = [el.text.strip() for el in node.findall("category") if el.text and el.text.strip()]
        if categories:
            item["categories"] = categories
        if source.kind == "halt":
            item.update(_halt(node))
        yield item


def _edgar_page(raw):
    root = _xml(raw)
    ns = "{http://www.w3.org/2005/Atom}"
    if root.tag != ns + "feed":
        raise ValueError("Expected an EDGAR Atom feed.")
    entries = root.findall(ns+"entry")
    items = {}
    oldest = None
    for entry in entries:
        updated = instant(entry.findtext(ns+"updated"))
        oldest = min(oldest,updated) if oldest else updated
        form = entry.find(ns+"category").attrib["term"]
        if form.removesuffix("/A") not in {"8-K","4","SCHEDULE 13D"}:
            continue
        ident = entry.findtext(ns+"id","").rsplit("=",1)[-1]
        link = entry.find(ns+"link").attrib["href"]
        path = urlsplit(link)
        parts = path.path.split("/")
        if (not re.fullmatch(r"\d{10}-\d{2}-\d{6}", ident) or path.hostname != "www.sec.gov"
                or parts[1:4] != ["Archives","edgar","data"] or len(parts)<7 or not parts[4].isdigit()):
            raise ValueError("Invalid EDGAR filing identity.")
        title = entry.findtext(ns+"title","").strip()
        if not title:
            raise ValueError("EDGAR filing lacks a title.")
        published = entry.findtext(ns+"published")
        item = dict(external_id=ident,title=title,text=_text(entry.findtext(ns+"summary","")) or title,
                    url=link,form=form,cik=parts[4].zfill(10) if form.removesuffix("/A")=="8-K" else None,
                    updated_at=updated,published_at=instant(published) if published else None)
        # Ownership filings can list both reporting and subject entities under one accession.
        if ident not in items or title<items[ident]["title"]:
            items[ident] = item
    return list(items.values()), oldest if len(entries)>=100 else None


def _register(source, raw):
    rows = json.loads(raw)["results"]
    if not isinstance(rows,list):
        raise ValueError("Expected Federal Register documents.")
    for row in rows:
        if not set(FR_AGENCIES).intersection(a.get("slug") for a in row["agencies"]):
            raise ValueError("Federal Register returned a document outside the agency filter.")
        url = _url(row["html_url"],None)
        if not url or not row["document_number"] or not row["title"]:
            raise ValueError("Incomplete Federal Register document.")
        yield dict(external_id=row["document_number"],title=row["title"],text=row["abstract"] or row["title"],
                   url=url,publication_date=date.fromisoformat(row["publication_date"]).isoformat(),document_type=row["type"])


def _calendar(source, raw):
    for fields, zone in bls_calendar.event_fields(raw.decode("utf-8-sig")):
        ident = fields["UID"][1]
        title = fields["SUMMARY"][1].replace(r"\,", ",")
        status = fields.get("STATUS", ({}, "CONFIRMED"))[1]
        occurred = bls_calendar._time(fields["DTSTART"], zone)[0] if "DTSTART" in fields else None
        updated = bls_calendar._time(fields["LAST-MODIFIED"], zone)[0] if "LAST-MODIFIED" in fields else None
        if not title or not ident or (not occurred and status != "CANCELLED"):
            raise ValueError("Incomplete calendar entry.")
        yield dict(external_id=ident, title=title, text=title, status=status, occurred_at=occurred, updated_at=updated,
                   sequence=int(fields.get("SEQUENCE", ({}, "0"))[1]), url=_url(fields.get("URL", ({}, ""))[1], source.url))


def _filings(source, raw):
    data = json.loads(raw)
    if int(data["cik"]) != int(source.cik):
        raise ValueError("SEC submissions issuer mismatch.")
    recent = data["filings"]["recent"]
    keys = ["accessionNumber", "form", "filingDate", "primaryDocument"]
    optional = [k for k in ("acceptanceDateTime", "items") if k in recent]
    for values in zip(*(recent[k] for k in keys + optional), strict=True):
        row = dict(zip(keys + optional, values))
        form, ident, primary = row["form"], row["accessionNumber"], row["primaryDocument"]
        if form.removesuffix("/A") not in SEC_FORMS or primary == ident + ".paper":
            continue
        if not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", ident) or not re.fullmatch(r"[\w.-]+\.(?:html?|txt|xml)", primary, re.I):
            raise ValueError("Invalid SEC accession or primary document.")
        published = instant(row["acceptanceDateTime"]) if row.get("acceptanceDateTime") else None
        yield dict(external_id=ident, title=f"{form} · {data['name']}", text=" · ".join(filter(None, [form, ident, row.get("items")])),
                   url=f"https://www.sec.gov/Archives/edgar/data/{int(source.cik)}/{ident.replace('-', '')}/{primary}",
                   cik=source.cik, published_at=published, occurred_at=row["filingDate"], form=form)


def _fed_calendar(raw, received_at):
    text = raw.decode("utf-8")
    sections = re.split(r"\b(20\d{2}) FOMC Meetings\s*</a>", text, flags=re.I)
    months = {m.casefold(): i for names in (calendar.month_name, calendar.month_abbr)
              for i, m in enumerate(names) if i}
    year_now = int(received_at[:4])
    output = []
    for year_text, section in zip(sections[1::2], sections[2::2]):
        year = int(year_text)
        if year not in (year_now, year_now + 1):
            continue
        dates = re.findall(r'class="[^"]*\bfomc-meeting__month\b[^"]*"[^>]*>(.*?)</div>\s*'
                           r'<div class="[^"]*\bfomc-meeting__date\b[^"]*"[^>]*>(.*?)</div>', section, re.I | re.S)
        periods = []
        for month, day in dates:
            month, day = _text(month), _text(day).strip("* ")
            if "unscheduled" in (month + day).lower() or "conference call" in day.lower():
                continue
            names = [m.strip().lower() for m in re.split(r"[/–-]", month)]
            span = re.fullmatch(r"(\d{1,2})(?:\s*[-–]\s*(\d{1,2}))?", day)
            if not span or len(names) > 2:
                raise ValueError("Unrecognized FOMC meeting dates.")
            start = date(year, months[names[0]], int(span[1]))
            end = date(year, months[names[-1]], int(span[2] or span[1]))
            if not 0 <= (end - start).days <= 3:
                raise ValueError("Invalid regular FOMC meeting span.")
            periods.append((start, end, month + " " + day))
        if len(periods) != 8 or periods != sorted(periods):
            raise ValueError("Incomplete regular FOMC calendar.")
        for number, (start, end, quoted) in enumerate(periods, 1):
            output.append(dict(external_id=f"fomc:{year}:{number}", title="FOMC meeting schedule",
                               text=quoted, occurred_at=start.isoformat(), end=end.isoformat(), status="scheduled"))
    if not output:
        raise ValueError("Official calendar has no current FOMC meeting schedule.")
    return output


def parse(source, raw, received_at=None):
    parser = {"calendar": _calendar, "filing": _filings, "regulation":_register}.get(source.kind, _rss)
    try:
        if source.id == "fed_calendar":
            return _fed_calendar(raw, received_at or now())
        if source.kind == "edgar":
            return _edgar_page(raw)[0]
        return list(parser(source, raw))
    except (KeyError, TypeError, AttributeError, OverflowError, IndexError, ElementTree.ParseError) as exc:
        raise ValueError("Unrecognized public source data.") from exc


def fetch(source, state):
    from . import market_feeds
    stamp = state.get("poll_at") or now()
    if source.symbol and source == market_feeds.company(source.symbol):
        return market_feeds.company_news(source,state,stamp)
    if source in (market_feeds.ALPACA,market_feeds.FINNHUB,market_feeds.MERGERS):
        return market_feeds.news(source,state,stamp)
    expected = source_for_issuer(source.cik) if source.kind == "filing" else SOURCES.get(source.id)
    if source != expected:
        raise ValueError("Unregistered public feed.")
    halt_resume = None
    if source.kind=="halt" and state.get("last_success"):
        last = state.get("watermark") or state["last_success"]
        zone = market_feeds.ET
        if datetime.fromisoformat(last).astimezone(zone).date()<datetime.fromisoformat(stamp).astimezone(zone).date():
            cursor = json.loads(state.get("cursor") or "{}")
            if cursor.get("historical_next"):
                return market_feeds.halt_history(source,state,stamp)
            halt_resume = {"watermark":last,"cursor":{"historical_next":True},"window_verified":True}
    headers = {"User-Agent": "StockInsight/1.0"}
    if source.kind in {"filing","edgar"}:
        contact = os.getenv("STOCKINSIGHT_SEC_CONTACT", "").strip()
        if not contact:
            raise ValueError("Configure STOCKINSIGHT_SEC_CONTACT for SEC coverage.")
        headers["User-Agent"] += " " + contact
    for field, name in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
        value = state.get(field)
        if value and re.fullmatch(r"[\x20-\x7e]{1,512}", value):
            headers[name] = value
    target = urlsplit(source.url)
    con = http.client.HTTPSConnection(target.hostname, timeout=8)
    try:
        con.request("GET", target.path + ("?" + target.query if target.query else ""), headers=headers)
        response = con.getresponse()
        if response.status not in (200, 304):
            raise ValueError(f"Public feed HTTP {response.status}.")
        raw = response.read(4_000_001)
        if len(raw) > 4_000_000:
            raise ValueError("Public feed exceeded size limit.")
        if response.status == 304 and not any(name.startswith("If-") for name in headers):
            raise ValueError("Unexpected unconditional 304.")
        received = now()
        extra = halt_resume or {}
        if response.status == 200 and source.kind=="edgar":
            items, oldest = _edgar_page(raw)
            last = state.get("watermark")
            if oldest and last and oldest>last:
                extra["gap"] = "EDGAR latest page does not reach the previous poll."
        else:
            items = parse(source,raw,received) if response.status==200 else []
        return dict(**extra,status=response.status, raw=raw, received_at=received,items=items,
                    etag=response.getheader("ETag") or (state.get("etag") if response.status == 304 else None),
                    last_modified=response.getheader("Last-Modified") or (state.get("last_modified") if response.status == 304 else None))
    finally:
        con.close()

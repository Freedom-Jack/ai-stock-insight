"""Named, read-only public sources for the personal monitoring worker."""

from dataclasses import dataclass, replace
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import hashlib
from html import unescape
from html.parser import HTMLParser
import ipaddress
import json
import re
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from . import bls_calendar, disclosures, issuer_news, monitor_observations, providers, sources_calendar
from . import market_statements
from .db import instant, now

SEC_CONTACT_REQUIRED = "Configure STOCKINSIGHT_SEC_CONTACT for SEC public access."


@dataclass(frozen=True)
class Source:
    id: str
    url: str
    kind: str
    interval_seconds: int
    symbol: str | None = None
    cik: str | None = None


def _existing(route):
    host, path, _ = sources_calendar.ROUTES[route]
    return "https://" + host + path


SOURCES = {s.id: s for s in (
    Source("fed_monetary", "https://www.federalreserve.gov/feeds/press_monetary.xml", "macro", 600),
    Source("fed_calendar", _existing("fed_calendar"), "calendar", 86400),
    Source("bls_latest", "https://www.bls.gov/feed/bls_latest.rss", "macro", 600),
    Source("bls_calendar", _existing("bls_calendar"), "calendar", 21600),
    Source("bls_employment", "https://" + monitor_observations.BLS_HOST + monitor_observations.BLS_PATH
           + monitor_observations.PAYROLL, monitor_observations.EMPLOYMENT, 21600),
    Source("bea_release", "https://apps.bea.gov/rss/rss.xml", "macro", 600),
    Source("bea_calendar", "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics", "calendar", 21600),
    Source("nasdaq_halts", "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts", "halt", 60),
    Source("nasdaq_nvda_chart", monitor_observations.NASDAQ_CHART, monitor_observations.PRICE,
           300, "NVDA", sources_calendar.NVIDIA),
    Source("issuer_news", "https://" + issuer_news.HOST + issuer_news.PATH, "issuer", 600, "NVDA", sources_calendar.NVIDIA),
    Source("anthropic_ir", "https://investor.anthropic.com/rss/PressRelease.aspx", "issuer", 600, "ANT", "0002130357"),
    Source("anthropic_news", "https://www.anthropic.com/news", "issuer", 600, "ANT", "0002130357"),
    Source("amd_ir_news", "https://ir.amd.com/news-events/press-releases/rss", "issuer", 600, "AMD", "0000002488"),
    Source("nvda_events", "https://investor.nvidia.com/rss/event.aspx", "calendar", 3600, "NVDA", sources_calendar.NVIDIA),
    Source("msft_blog", "https://blogs.microsoft.com/feed/", "issuer", 1800, "MSFT", sources_calendar.MICROSOFT),
    Source("msft_calendar", _existing("msft_calendar"), "calendar", 86400, "MSFT", sources_calendar.MICROSOFT),
    Source("cnbc", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114", "news", 3600),
    Source("eu_commission", "https://ec.europa.eu/commission/presscorner/api/rss?language=en", "news", 300),
    Source("gdelt", "https://data.gdeltproject.org/gdeltv3/gal/feed.rss", "news", 300),
    *(Source(key, "https://" + host + path, "statement", 900)
      for key,(host,path,_) in market_statements.ROUTES.items()),
    Source("register", "https://www.theregister.com/?lab_viewport=rss", "technology", 1800),
    Source("hacker_news", "https://hacker-news.firebaseio.com/v0/topstories.json", "technology", 900),
)}
PUBLIC_HOSTS = frozenset(urlsplit(s.url).hostname for s in SOURCES.values())


def source_for_issuer(cik, symbol):
    if not isinstance(cik, str) or not re.fullmatch(r"[0-9]{10}", cik):
        raise ValueError("SEC monitoring requires a verified ten-digit CIK.")
    return Source("sec:" + cik, f"https://data.sec.gov/submissions/CIK{cik}.json", "disclosure", 300, symbol, cik)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _text(value):
    parser = _Text()
    parser.feed(value or "")
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def _public_link(value):
    """Admit display links only. Article links never become HTTP request targets."""
    if not value or len(value) > 2048 or re.search(r"[\x00-\x20\\\x7f]", value):
        return None
    try:
        u = urlsplit(value)
        host = u.hostname or ""
        if u.scheme not in ("http", "https") or u.username is not None or u.password is not None:
            return None
        if not re.fullmatch(r"[A-Za-z0-9.-]+", host) or "." not in host or u.port not in (None, 80, 443):
            return None
        if host.endswith((".internal", ".localhost", ".local", ".home.arpa")):
            return None
        if re.fullmatch(r"[0-9.]+", host) and not ipaddress.ip_address(host).is_global:
            return None
    except ValueError:
        return None
    return value


def _stamp(value, flags, field):
    if not value:
        return None
    try:
        try:
            return instant(value)
        except ValueError:
            date = parsedate_to_datetime(value)
            return instant(date.isoformat())
    except (TypeError, ValueError, OverflowError):
        flags.append("invalid_" + field)
        return None


def _item(source, identity, title, *, summary=None, url=None, **fields):
    if not identity or len(identity) > 2048 or not title:
        raise ValueError("Missing or invalid publisher item identity or title.")
    return dict(external_id=identity, title=title[:640], summary=summary[:2400] if summary else None, article_permalink=bool(url),
                content_kind="publisher_summary" if summary else "headline", url=url or source.url,
                **({"kind": source.kind, "symbol": source.symbol, "status": "published",
                                      "published_at": None, "updated_at": None, "event_at": None}
                   | ({"cik": source.cik} if source.cik else {}) | fields))


def _halt_time(day, clock):
    if not (day and clock):
        return None
    form = "%m/%d/%Y %H:%M:%S" + (".%f" if "." in clock else "")
    dt = datetime.strptime(day + " " + clock, form)
    zone = ZoneInfo("America/New_York")
    et = dt.replace(tzinfo=zone)
    if et.utcoffset() != et.replace(fold=1).utcoffset() or et.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != dt:
        raise ValueError("Unrecognized Nasdaq local time during a clock transition.")
    return instant(et.isoformat())


def _halt(source, node, received):
    fields = {x.tag.rsplit("}", 1)[-1]: (x.text or "").strip() for x in node
              if x.tag.startswith("{http://www.nasdaqtrader.com/}")}
    symbol = fields.get("IssueSymbol")
    halt = _halt_time(fields.get("HaltDate"), fields.get("HaltTime"))
    if not symbol or not halt:
        raise ValueError("Missing Nasdaq halt identity.")
    day = fields.get("ResumptionDate")
    quote = _halt_time(day, fields.get("ResumptionQuoteTime"))
    trade = _halt_time(day, fields.get("ResumptionTradeTime"))
    if not day and (fields.get("ResumptionTradeTime") or fields.get("ResumptionQuoteTime")):
        raise ValueError("Missing Nasdaq resumption date.")
    if trade:
        state = "resumed" if trade <= received else "resumption_scheduled"
    elif quote:
        state = "quotes_only" if quote <= received else "quotes_scheduled"
    else:
        state = "halted"
    reason = fields.get("ReasonCode") or None
    flags = []
    return _item(source, symbol + "|" + halt, f"{symbol} · {state.replace('_',' ')}",
                 symbol=symbol, status=state, event_at=trade or quote or halt, halt_at=halt, trade_at=trade,
                 quote_at=quote, reason_code=reason, market=fields.get("Market"), name=fields.get("IssueName"),
                 published_at=_stamp(node.findtext("pubDate"), flags, "published_at"), quality=flags)


def _nvda_call(title, summary, published):
    """An issuer-announced call time, separately from the results release time."""
    if not published or not re.fullmatch(r"NVIDIA Sets Conference Call for (?:First|Second|Third|Fourth)[ -]Quarter Financial Results",
                                         title, re.I):
        return {}
    stamp = re.search(r"\bwill host a conference call on ([A-Za-z]+), ([A-Za-z]+ \d{1,2}),"
                      r"(?: (20\d{2}),)? at (\d{1,2})(?::(\d{2}))? ([ap])\.m\. PT"
                      r" \((\d{1,2})(?::(\d{2}))? ([ap])\.m\. ET\)", summary, re.I)
    if not stamp:
        return {}
    announcement = datetime.fromisoformat(published)
    west = ZoneInfo("America/Los_Angeles")
    east = ZoneInfo("America/New_York")
    year = int(stamp[3]) if stamp[3] else announcement.astimezone(west).year
    for candidate in (year, year + 1) if not stamp[3] else (year,):
        try:
            day = datetime.strptime(f"{candidate} {stamp[2]}", "%Y %B %d").date()
            scheduled = sources_calendar._pacific_time(day, int(stamp[4]), int(stamp[5] or 0), stamp[6].lower() + "m")
        except ValueError:
            continue
        et = datetime.fromisoformat(scheduled).astimezone(east)
        difference = et - announcement
        if (day.strftime("%A").lower() == stamp[1].lower() and timedelta(0) <= difference <= timedelta(days=120)
                and et.strftime("%I:%M %p").lower() == f"{int(stamp[7]):02}:{int(stamp[8] or 0):02} {stamp[9].lower()}m"):
            return dict(kind="calendar", status="confirmed", event_at=scheduled, precision="instant",
                        timezone=west.key, subject="earnings_conference_call")
    return {}


def _rss(source, body, received):
    if b"\x00" in body or re.search(rb"<!\s*(DOCTYPE|ENTITY)\b", body, re.I):
        raise ValueError("Unsupported feed XML declarations.")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as exc:
        raise ValueError("Incomplete or malformed feed XML.") from exc
    atom = root.tag == "{http://www.w3.org/2005/Atom}feed"
    channel = root if atom else root.find("channel")
    if (not atom and root.tag != "rss") or channel is None or channel.find("{*}title") is None:
        raise ValueError("Expected an RSS channel or an Atom feed.")
    nodes = channel.findall("{*}entry" if atom else "item")
    if len(nodes) > (40000 if source.id == "gdelt" else 3000):
        raise ValueError("Feed exceeded the item limit.")
    ttl_text = channel.findtext("ttl") or ""
    ttl_seconds = int(ttl_text.strip()) * 60 if re.fullmatch(r"\s*[0-9]{1,6}\s*", ttl_text) else 0
    result = []
    if source.id in {"issuer_news","amd_ir_news"}:
        valid_links = {json.loads(row[0])["link"] for row in issuer_news.rows(body, received,
                       publisher="amd" if source.id=="amd_ir_news" else "nvidia")}
    if source.id == "anthropic_ir" and (channel.findtext("title") or "").strip() != "Anthropic Press Releases":
        raise ValueError("Unexpected Anthropic investor relations feed.")
    for node in nodes:
        if source.kind == "halt":
            result.append(_halt(source, node, received))
            continue
        if atom:
            url = next((x.get("href") for x in node.findall("{*}link") if x.get("rel", "alternate") == "alternate"), None)
            guid = node.findtext("{*}id")
        else:
            url, guid = node.findtext("link"), node.findtext("guid")
        link = _public_link((url or "").strip())
        if source.id in {"issuer_news","amd_ir_news"} and link not in valid_links:
            continue
        if source.id=="anthropic_ir" and (not link or urlsplit(link).netloc not in {"investor.anthropic.com","www.anthropic.com"}):
            continue
        flags = []
        if url and not link:
            flags.append("invalid_link")
        title = _text(node.findtext("{*}title"))
        if source.id == "gdelt" and (not title or not link):
            continue
        identity = (guid or link or "").strip()
        # BLS republishes a single collection at a fixed endpoint, including without GUID/link.
        if not identity and source.id == "bls_latest" and len(nodes) == 1:
            identity = "latest-indicators"
        summary = _text(node.findtext("{*}summary" if atom else "description"))
        published = _stamp(node.findtext("{*}published" if atom else "pubDate")
                           or node.findtext("{http://purl.org/dc/elements/1.1/}date"), flags, "published_at")
        updated = _stamp(node.findtext("{*}updated") or node.findtext("modDate"), flags, "updated_at")
        if any(t and t > received for t in (published, updated)):
            flags.append("future_source_time")
        fields = _nvda_call(title, summary, published) if source.id == "issuer_news" else {}
        if source.id == "gdelt":
            fields["indexed_at"], published = published, None
        if source.kind == "calendar":
            # Event RSS commonly dates the posting; only an explicit event date can schedule a reminder.
            start = node.findtext("{*}eventDate") or node.findtext("{*}startDate")
            at = _stamp(start, flags, "event_at")
            fields.update(event_at=at, precision="instant" if at else "unknown", status="confirmed" if at else "unknown")
        if len(summary) > 2400 or len(title) > 640:
            fields["publisher_text_hash"] = hashlib.sha256((title + "\n" + summary).encode()).hexdigest()
        result.append(_item(source, identity, title, summary=summary, url=link, published_at=published,
                            updated_at=updated, quality=flags, **fields))
    return result, ttl_seconds


def _calendar(source, body, received):
    if source.id != "bea_calendar":
        rows = sources_calendar.rows(source.id, body, received)
        if not rows and source.id in ("msft_calendar", "fed_calendar"):
            raise ValueError("Official HTML page has no recognized calendar structure.")
        result = []
        for locator, _, _, _ in rows:
            meta = json.loads(locator)
            result.append(_item(source, meta.get("uid") or meta["subject"], meta["title"],
                                status=meta["state"], precision=meta["precision"], event_at=meta["start"],
                                end=meta["end"], timezone=meta["timezone"] or "America/New_York",
                                sequence=meta.get("sequence"), subject=meta["subject"]))
        return result
    items = []
    for fields, default_zone in bls_calendar.event_fields(body.decode("utf-8-sig")):
        uid = fields.get("UID", ({}, ""))[1]
        title = re.sub(r"\\([nN,;\\])", lambda m: " " if m[1].lower() == "n" else m[1],
                       fields.get("SUMMARY", ({}, ""))[1]).strip()
        status = fields.get("STATUS", ({}, "CONFIRMED"))[1].lower()
        if status not in ("tentative", "confirmed", "cancelled"):
            raise ValueError("Unrecognized BEA scheduled release status.")
        start, precision, zone = None, "unknown", default_zone
        if "DTSTART" in fields:
            start, precision, zone = bls_calendar._time(fields["DTSTART"], default_zone)
        elif status != "cancelled":
            raise ValueError("A BEA release is missing its scheduled date.")
        sequence = int(fields.get("SEQUENCE", ({}, "0"))[1])
        if not 0 <= sequence <= 2**31 - 1:
            raise ValueError("Invalid BEA calendar version.")
        updated = bls_calendar._time(fields["LAST-MODIFIED"], default_zone)[0] if "LAST-MODIFIED" in fields else None
        items.append(_item(source, uid, title, status=status, event_at=start, precision=precision, updated_at=updated,
                           sequence=sequence, timezone=zone or "America/New_York",
                           url=_public_link(fields.get("URL", ({}, ""))[1])))
    return items


def _sec(source, body, received):
    result = []
    for locator, title, _, _ in disclosures.index_rows(body, received, source.cik):
        meta = json.loads(locator)
        result.append(_item(source, meta["accession"], title, url=meta["link"], published_at=meta["published"],
                            precision=meta["precision"], form=meta["form"], filing_items=meta.get("items"),
                            report_period=meta.get("report_period"), cik=source.cik))
    return result


def _hn(source, body, cursor, deadline):
    ranked = json.loads(body)
    if not isinstance(ranked, list) or len(ranked) > 1000 or any(type(i) != int or i <= 0 for i in ranked):
        raise ValueError("Unrecognized Hacker News ranking.")
    seen = json.loads(cursor) if cursor else []
    active = list(dict.fromkeys(ranked[:30]))
    # Revisit the leading two stories for title/link corrections even with unchanged rankings.
    read_ids = [i for n, i in enumerate(active) if n < 2 or i not in seen]

    def read(story):
        if time.monotonic() >= deadline:
            raise providers.SourceError("unavailable", "Hacker News item batch exceeded its time budget.")
        _, _, raw = providers._fetch_response("hacker-news.firebaseio.com", f"/v0/item/{story}.json",
                                               limit=65536, deadline=deadline)
        record = json.loads(raw)
        # HN returns null for some inaccessible item IDs. Do not advance on malformed structures.
        if record is None:
            return None
        if not isinstance(record, dict) or record.get("id") != story:
            raise ValueError("Unexpected Hacker News item identity.")
        if record.get("deleted") or record.get("dead") or record.get("type") != "story":
            return None
        url = _public_link(record.get("url"))
        if not url:
            return None
        published = instant(datetime.fromtimestamp(record["time"], UTC).isoformat())
        return _item(source, str(story), unescape(record["title"]).strip(), url=url, published_at=published,
                     discussion_url=f"https://news.ycombinator.com/item?id={story}", status="unverified")

    pool = ThreadPoolExecutor(max_workers=2)
    try:
        futures = [pool.submit(read, ident) for ident in read_ids]
        _, pending = wait(futures, timeout=max(0, deadline - time.monotonic()))
        if pending:
            raise providers.SourceError("unavailable", "Hacker News item batch exceeded its time budget.")
        items = [item for future in futures if (item := future.result())]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return items, json.dumps(list(dict.fromkeys(active + seen))[:500], separators=(",", ":"))


class _AnthropicNewsroom(HTMLParser):
    """Read dated newsroom listings and their linked publisher summaries."""

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.items = []
        self.row = None
        self.link = self.field = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "li" and "data-listing-row" in attrs:
            self.row = {}
        if self.row is None:
            return
        if tag == "a":
            self.link = attrs.get("href") or ""
        elif tag in ("h3", "p") and self.link and re.fullmatch(r"/news/[a-z0-9-]+", self.link):
            if tag == "h3":
                self.row.setdefault("path", self.link)
            if self.link == self.row.get("path") and tag not in self.row:
                self.field = tag
                self.row[tag] = []
        elif tag == "time" and tag not in self.row:
            self.field = tag
            self.row[tag] = []

    def handle_data(self, data):
        if self.row is not None and self.field:
            self.row[self.field].append(data)

    def handle_endtag(self, tag):
        if tag == self.field:
            self.field = None
        if tag == "a":
            self.link = None
        if tag != "li" or self.row is None:
            return
        row = self.row
        self.row = self.field = self.link = None
        if "path" not in row:
            return
        date = datetime.strptime("".join(row["time"]).strip(), "%b %d, %Y").date().isoformat()
        url = "https://www.anthropic.com" + row["path"]
        title = " ".join("".join(row["h3"]).split())
        summary = " ".join("".join(row.get("p", [])).split())
        self.items.append(_item(self.source, url, title, summary=summary, url=url, published_at=date))


def parse(source, body, received_at):
    """Parse a captured public response without network I/O (HN also needs bounded item reads)."""
    received = instant(received_at)
    if source.id.startswith("sec:"):
        items, ttl = _sec(source, body, received), 0
    elif source.id == "anthropic_news":
        newsroom = _AnthropicNewsroom(source)
        newsroom.feed(body.decode("utf-8-sig"))
        newsroom.close()
        if not newsroom.items:
            raise ValueError("No dated Anthropic newsroom listings found.")
        items, ttl = newsroom.items, 0
    elif source.id in market_statements.ROUTES:
        entries = market_statements.rows(source.id,body,received)
        items, ttl = [], 0
        for locator, *_ in entries:
            meta = json.loads(locator)
            items.append(_item(source,meta["subject"],meta["title"],summary=meta["description"],
                               url=meta["link"],published_at=meta["reported"],kind=meta["kind"]))
    elif source.id == "nasdaq_nvda_chart":
        items, ttl = monitor_observations.nasdaq_moves(body, received), 0
    elif source.id in ("bea_calendar", "bls_calendar", "fed_calendar", "msft_calendar"):
        items, ttl = _calendar(source, body, received), 0
    else:
        items, ttl = _rss(source, body, received)
    latest = {}
    for item in items:
        identity = item["external_id"]
        if old := latest.get(identity):
            if source.id == "gdelt":
                if (item.get("indexed_at") or "") > (old.get("indexed_at") or ""):
                    latest[identity] = item
                continue
            if old == item:
                continue
            previous, current = old.get("sequence"), item.get("sequence")
            if previous is None or current is None or current == previous:
                raise ValueError("Conflicting publisher entries for one identity.")
            if current < previous:
                continue
        latest[identity] = item
    return list(latest.values()), ttl


def fetch(source, state, *, received_at=None):
    """Run a single bounded conditional poll. A caller commits validators/cursor only after ingestion."""
    headers = {}
    if source.id.startswith("sec:"):
        expected = source_for_issuer(source.cik, source.symbol)
        if replace(source, interval_seconds=expected.interval_seconds) != expected:
            raise ValueError("Invalid SEC monitoring endpoint.")
        contact = providers.sec_contact()
        if not contact:
            raise providers.SourceError("unavailable", SEC_CONTACT_REQUIRED)
        headers["User-Agent"] = "StockInsight/1.0 " + contact
    else:
        expected = SOURCES.get(source.id)
        if not expected or replace(source, interval_seconds=expected.interval_seconds) != expected:
            raise ValueError("Unregistered named monitoring source.")
    if source.id == "bls_employment":
        item, received = monitor_observations.fetch_employment(
            providers._fetch, (lambda: instant(received_at)) if received_at else now)
        return dict(status=200, items=[item], received_at=received, ttl_seconds=0)
    if source.id == "nasdaq_nvda_chart":
        headers.update({"Accept": "application/json", "Origin": "https://www.nasdaq.com"})
    for field, header in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
        value = state.get(field)
        if source.id != "hacker_news" and value and re.fullmatch(r"[\x20-\x7E]{1,512}", value):
            headers[header] = value
    u = urlsplit(source.url)
    path = u.path + ("?" + u.query if u.query else "")
    limit = issuer_news.MAX_BYTES if source.id == "issuer_news" else 2_000_000
    if source.id == "gdelt":
        limit = 10_000_000
    deadline = time.monotonic() + 24 if source.id == "hacker_news" else None
    status, response, body = providers._fetch_response(u.hostname, path, headers=headers, conditional=True,
                                                       limit=limit, deadline=deadline)
    received = instant(received_at) if received_at else now()
    cursor, items, ttl = state.get("cursor"), [], 0
    try:
        if status == 304:
            if "If-None-Match" not in headers and "If-Modified-Since" not in headers:
                raise ValueError("Unexpected 304 on an unconditional public request.")
        elif source.id == "hacker_news":
            items, cursor = _hn(source, body, cursor, deadline)
            received = instant(received_at) if received_at else now()
        else:
            items, ttl = parse(source, body, received)
            if source.id == "nasdaq_nvda_chart":
                for item in items:
                    item["response_hashes"] = [hashlib.sha256(body).hexdigest()]
    except (KeyError, IndexError, TypeError, OverflowError, UnicodeError) as err:
        raise ValueError("Unrecognized public source fields.") from err
    freshness = re.search(r"(?:^|,)\s*max-age\s*=\s*(\d{1,9})\b", response.get("Cache-Control") or "", re.I)
    if freshness:
        ttl = max(ttl, int(freshness[1]))
    return dict(status=status, items=items, cursor=cursor, received_at=received, ttl_seconds=ttl,
                cached=bool(response.get("StockInsight-Cached")),
                etag=response.get("ETag") or (state.get("etag") if status == 304 else None),
                last_modified=response.get("Last-Modified") or (state.get("last_modified") if status == 304 else None))

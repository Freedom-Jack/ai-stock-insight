"""Bounded, read-only adapters for named public feeds and watched SEC issuers."""

import gzip
import hashlib
import http.client
import io
import json
import os
import re
import ssl
from datetime import UTC, date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import certifi

from . import bls_calendar
from .db import instant, now
from .monitor_catalog import FR_AGENCIES, SOURCES, Source, source_for_issuer


SEC_FORMS = {"8-K", "10-Q", "10-K", "NT 10-Q", "NT 10-K", "20-F", "40-F", "6-K"}

# Official https://www.sec.gov/files/form8-k.pdf item numbers, in review priority order.
# Index entries are classifications. They cannot establish contractual terms or a price impact.
_ITEMS = {
    "4.02":("已发报表或相关审计意见的可靠性","先暂停沿用受影响的财务数据，核对期间、更正范围和后续重列。"),
    "1.03":("破产或接管","核对法律程序、债权顺序、现金和持续经营安排。"),
    "3.01":("上市规则或退市事项","核对交易所通知、整改期限及证券当前状态。"),
    "2.04":("偿债义务加速或增加","查触发条件、最近偿付日和可用资金。"),
    "1.05":("重大网络安全事件","核对业务中断、已确认损失和后续披露。"),
    "2.06":("重大减值","查资产类别、计提区间和现金影响。"),
    "2.02":("经营业绩与财务状况","先看业绩附件，对照上期指引和事前预期，再核对利润与现金流。"),
    "1.02":("终止重大协议","核对终止条款、补偿和未来现金流。"),
    "1.01":("签订重大协议","核对生效条件、最低承诺、取消权和付款节点。"),
    "2.01":("完成收购或资产处置","核对对价、融资方式和并表时间。"),
    "2.03":("新增直接或表外财务义务","核对规模、到期日、利率与约束条款。"),
    "2.05":("退出或处置成本","核对一次性费用、现金支出和实施时间。"),
    "3.02":("非注册股权发售","核对数量、定价与潜在稀释。"),
    "4.01":("审计机构变化","核对变更原因和会计分歧。"),
    "5.01":("控制权变化","核对持有比例和控制安排。"),
    "5.02":("董事、高管或薪酬事项","核对变动对象、生效时间和职责安排。"),
    "5.07":("股东表决","核对议案内容、结果和执行条件。"),
    "7.01":("公平披露","查看附件，区分新信息与重复说明。"),
    "8.01":("其他事项","核对公告要点和发生日期。"),
    "9.01":("财务报表与附件","核对附件原文及所属申报。"),
}


def filing_guide(item):
    form = (item.get("form") or "").removesuffix("/A")
    if form=="8-K":
        codes = {c.strip() for c in (item.get("items") or "").split(",")} - {""}
        entries = [code for code in _ITEMS if code in codes]
        if not entries:
            return {}
        names = "、".join(_ITEMS[k][0] for k in entries[:2] if k!="9.01" or len(entries)==1)
        result = dict(headline=item["title"]+" · "+names,item_codes=sorted(codes),
                      next_check=_ITEMS[entries[0]][1])
        if codes<={"5.07","9.01"} and "5.07" in codes:
            result["timeout_tier"] = 2
        return result
    if form in ("NT 10-K","NT 10-Q"):
        return dict(next_check="核对延期原因、预计提交日期和是否披露重大财务变化。")
    if form in ("10-K","10-Q","20-F","40-F"):
        return dict(next_check="核对单期业绩、现金流和附注，对照前次判断的失效条件。")
    return {}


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
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def _halt(node):
    fields = {el.tag.rsplit("}", 1)[-1]: (el.text or "").strip() for el in node if el.tag.startswith("{")}
    symbol = fields["IssueSymbol"]
    def timestamp(day, clock):
        # Nasdaq's archive pads the seconds column before the fractional part.
        # Keep the existing second-resolution event key across live and historical feeds.
        seconds, sep, fraction = clock.partition(".")
        if sep and not (fraction.isascii() and fraction.isdigit()):
            raise ValueError("Invalid exchange time fraction.")
        dt = datetime.strptime(day + " " + seconds.rstrip(), "%m/%d/%Y %H:%M:%S")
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
        publication_date = None
        if published:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", published.strip()):
                publication_date = date.fromisoformat(published.strip()).isoformat()
                published = None
            elif source.timezone:
                local = datetime.fromisoformat(published.strip())
                if local.tzinfo is None:
                    local = local.replace(tzinfo=ZoneInfo(source.timezone))
                published = instant(local.isoformat())
            else:
                try:
                    published = instant(published.strip())
                except ValueError:
                    published = instant(parsedate_to_datetime(published.strip()).isoformat())
        item = dict(external_id=identity, title=title, text=summary or title, url=link, published_at=published)
        if publication_date:
            item["publication_date"] = publication_date
        categories = [el.text.strip() for el in node.findall("category") if el.text and el.text.strip()]
        if categories:
            item["categories"] = categories
        if source.kind == "halt":
            item.update(_halt(node))
            # The historical feed uses midnight Eastern for the trading date.
            # It is not the time the halt/resumption was announced.
            if item["published_at"]:
                local = datetime.fromisoformat(item["published_at"]).astimezone(ZoneInfo("America/New_York"))
                if local.time() == datetime.min.time():
                    item.update(published_at=None, publication_date=local.date().isoformat())
        yield item


def _hkma(source, raw):
    body = json.loads(raw)
    if body["header"]["success"] is not True:
        raise ValueError("HKMA did not return a successful release page.")
    result = body["result"]
    rows = result["records"]
    if not isinstance(rows, list) or result["datasize"] != len(rows):
        raise ValueError("Incomplete HKMA release page.")
    for row in rows:
        link = _url(row["link"], None)
        title = row["title"].strip()
        if not link or not title:
            raise ValueError("Incomplete HKMA release.")
        yield dict(external_id=link, title=title, text=title, url=link,
                   publication_date=date.fromisoformat(row["date"]).isoformat())


def _edgar_page(raw):
    root = _xml(raw)
    ns = "{http://www.w3.org/2005/Atom}"
    if root.tag != ns + "feed":
        raise ValueError("Expected an EDGAR Atom feed.")
    entries = root.findall(ns+"entry")
    items = {}
    issuers = {}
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
        # Reporting owners and issuers have separate Atom entries for one accession.
        # An invalid Issuer entry makes the identity ambiguous even if another matches.
        if form in ("4", "4/A") and title.endswith("(Issuer)"):
            role = re.search(r"\(([0-9]{10})\)\s+\(Issuer\)$", title)
            confirmed = (role and role[1] == parts[4].zfill(10) and role[1] != "0000000000"
                         and path.scheme == "https" and len(parts) == 7 and parts[5] == ident.replace("-", "")
                         and parts[6] in (ident+"-index.htm", ident+"-index.html"))
            issuers.setdefault(ident, {})[role[1] if confirmed else None] = item
        if ident not in items or title<items[ident]["title"]:
            items[ident] = item
    for ident, candidates in issuers.items():
        if len(candidates) == 1 and None not in candidates:
            cik, issuer = next(iter(candidates.items()))
            items[ident] = dict(issuer, cik=cik)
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


def filing_rows(source, raw, *, forms=SEC_FORMS):
    data = json.loads(raw)
    if int(data["cik"]) != int(source.cik):
        raise ValueError("SEC submissions issuer mismatch.")
    recent = data["filings"]["recent"]
    keys = ["accessionNumber", "form", "filingDate", "primaryDocument"]
    optional = [k for k in ("acceptanceDateTime", "items") if k in recent]
    for index, values in enumerate(zip(*(recent[k] for k in keys + optional), strict=True)):
        row = dict(zip(keys + optional, values))
        form, ident, primary = row["form"], row["accessionNumber"], row["primaryDocument"]
        family = form.removesuffix("/A")
        if family not in forms or primary == ident + ".paper":
            continue
        if family == "4":
            # EDGAR's xslF345Xnn directory renders HTML. The sibling XML is the signed submission.
            match = re.fullmatch(r"(?:xslF345X[0-9]+/)?([a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.xml)", primary)
            if not match:
                raise ValueError("Unrecognized ownership document path.")
            primary = match[1]
        if not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", ident) or not re.fullmatch(r"[\w.-]+\.(?:html?|txt|xml)", primary, re.I):
            raise ValueError("Invalid SEC accession or primary document.")
        published = instant(row["acceptanceDateTime"]) if row.get("acceptanceDateTime") else None
        yield dict(external_id=ident, title=f"{form} · {data['name']}", text=" · ".join(filter(None, [form, ident, row.get("items")])),
                   url=f"https://www.sec.gov/Archives/edgar/data/{int(source.cik)}/{ident.replace('-', '')}/{primary}",
                   cik=source.cik, published_at=published, occurred_at=row["filingDate"], form=form,
                   recent_index=index, items=row.get("items"))


def parse(source, raw, received_at=None):
    parsers = {"calendar": _calendar, "filing": filing_rows, "regulation": _register, "hkma": _hkma, "rss": _rss}
    try:
        if source.format=="fomc":
            from . import macro
            return macro.fomc(raw,datetime.fromisoformat(received_at or now()).astimezone(macro.ET).date(),source.url)
        if source.kind == "edgar":
            return _edgar_page(raw)[0]
        parser = parsers[source.format] if source.format else parsers.get(source.kind, _rss)
        return list(parser(source, raw))
    except (KeyError, TypeError, AttributeError, OverflowError, IndexError, ElementTree.ParseError) as exc:
        raise ValueError("Unrecognized public source data.") from exc


def _rolling_window(source, items, previous):
    """A retained publication older than the checkpoint anchors this snapshot's lookback."""
    if not items or not previous:
        return {}
    local_day = datetime.fromisoformat(previous).astimezone(ZoneInfo(source.timezone or "UTC")).date().isoformat()
    for item in items:
        published, day = item.get("published_at"), item.get("publication_date")
        # Equal instants/dates may straddle the end of a publisher's finite page.
        if (published and published < previous) or (day and day < local_day):
            return {"window_verified": True}
    return {"gap": "The retained release page does not establish coverage back to the previous poll."}


def sec_due(stamp):
    local = datetime.fromisoformat(stamp).astimezone(ZoneInfo("America/New_York"))
    active = local.weekday() < 5 and time(6) <= local.time() < time(22, 15)
    due = local + timedelta(seconds=60 if active else 600)
    if local.weekday()<5 and local.hour<6:
        due = min(due,local.replace(hour=6,minute=0,second=0,microsecond=0))
    return instant(due.isoformat())


def _read_response(response, limit):
    raw = response.read(limit+1)
    encoding = (response.getheader("Content-Encoding") or "identity").lower()
    if encoding == "gzip" and raw and len(raw)<=limit:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(limit+1)
    elif encoding not in ("identity","gzip"):
        raise ValueError("Unexpected public feed encoding.")
    if len(raw)>limit:
        raise ValueError("Public feed exceeded size limit.")
    return raw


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
    if source.id in ("bls_series", "nyfed_schedule"):
        from . import macro
        return macro.fetch(source, stamp)
    halt_resume = None
    if source.kind=="halt" and (state.get("watermark") or state.get("last_success")):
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
        headers["Accept-Encoding"] = "gzip"
    for field, name in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
        value = state.get(field)
        if value and re.fullmatch(r"[\x20-\x7e]{1,512}", value):
            headers[name] = value
    target = urlsplit(source.url)
    options = {}
    if target.hostname=="www.whitehouse.gov":
        # Use the bundled public CA set for these public feeds. Keep normal chain and hostname checks.
        options["context"] = ssl.create_default_context(cafile=certifi.where())
        headers["Accept-Encoding"] = "gzip"
    con = http.client.HTTPSConnection(target.hostname, timeout=8, **options)
    try:
        con.request("GET", target.path + ("?" + target.query if target.query else ""), headers=headers)
        response = con.getresponse()
        if response.status not in (200, 304):
            raise ValueError(f"Public feed HTTP {response.status}.")
        raw = _read_response(response, source.byte_limit)
        if response.status == 304 and not any(name.startswith("If-") for name in headers):
            raise ValueError("Unexpected unconditional 304.")
        received = now()
        extra = halt_resume or {}
        if response.status==200 and source.kind=="filing":
            extra["filing_hash"] = hashlib.sha256(raw).hexdigest()
            if state.get("last_success") and extra["filing_hash"] == state.get("filing_hash"):
                return dict(**extra,status=200,raw=raw,received_at=received,items=[])
        if response.status == 200 and source.kind=="edgar":
            items, oldest = _edgar_page(raw)
            last = state.get("watermark")
            if oldest and last and oldest>last:
                extra["gap"] = "EDGAR latest page does not reach the previous poll."
        else:
            items = parse(source,raw,received) if response.status==200 else []
            if target.hostname=="www.whitehouse.gov" and any(not item["published_at"] or
                    not item["url"].startswith(source.url.removesuffix("feed/")) or item["url"]==source.url
                    for item in items):
                raise ValueError("Unverified executive publication stream.")
            if source.rolling_feed and response.status == 200:
                extra.update(_rolling_window(source, items, state.get("watermark") or state.get("last_success")))
        return dict(**extra,status=response.status, raw=raw, received_at=received,items=items,
                    etag=response.getheader("ETag") or (state.get("etag") if response.status == 304 else None),
                    last_modified=response.getheader("Last-Modified") or (state.get("last_modified") if response.status == 304 else None))
    finally:
        con.close()

"""Bounded projections of official SEC and Crossref responses into citable passages."""

import json
import re
from io import BytesIO
from xml.etree import ElementTree as ET
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from urllib.parse import quote

from . import evidence, monitor_feeds, watch_sources
from .db import now


SEC_TAG = "RevenueFromContractWithCustomerExcludingAssessedTax"


class CoverageGap(ValueError):
    pass


def _sec_rows(raw, received, cik, *, tag=SEC_TAG):
    body = json.loads(raw, parse_float=Decimal)
    if (
        not isinstance(body, dict)
        or str(body.get("cik")).zfill(10) != cik
        or body.get("taxonomy") != "us-gaap"
        or tag not in (SEC_TAG, "OperatingIncomeLoss")
        or body.get("tag") != tag
    ):
        raise ValueError("Unexpected EDGAR entity, taxonomy or concept.")
    units = body.get("units")
    if not isinstance(units, dict) or not isinstance(units.get("USD"), list):
        raise ValueError("Missing USD facts.")
    latest = {}
    histories = {}
    for index, row in enumerate(units["USD"]):
        if not isinstance(row, dict):
            raise ValueError("Invalid XBRL fact shape.")
        if row.get("form") not in ("10-Q", "10-K", "10-Q/A", "10-K/A"):
            continue
        start, end, filed = (date.fromisoformat(row[k]) for k in ("start", "end", "filed"))
        if not 80 <= (end - start).days + 1 <= 100:
            continue
        if not re.fullmatch(
            r"[0-9]{10}-[0-9]{2}-[0-9]{6}", row.get("accn", "")
        ) or not end <= filed <= date.fromisoformat(received[:10]):
            raise ValueError("Invalid accession or filing chronology.")
        value = row["val"]
        if not isinstance(value, (int, Decimal)) or isinstance(value, bool):
            raise ValueError("Invalid XBRL numeric value.")
        number = str(evidence._number(str(value)))
        fact = evidence.revenue("CIK" + cik, f"{start} to {end}", str(start), str(end), number, unit="USD")
        fact.update(
            {
                "filed": str(filed),
                "filed_precision": "day",
                "accession": row["accn"],
                "tag": tag,
                "scope": "consolidated",
                "metric": "operating_income" if tag == "OperatingIncomeLoss" else "revenue",
            }
        )
        item = (filed, row["accn"], index, fact)
        key = (start, end)
        histories.setdefault(key, []).append((filed, row["accn"], Decimal(number)))
        if key not in latest or item[:2] > latest[key][:2]:
            latest[key] = item
        elif item[:2] == latest[key][:2] and number != latest[key][3]["value"]:
            raise ValueError("Conflicting values for the same filing period.")
    rows = []
    for key in sorted(latest, reverse=True)[:12]:
        _, _, index, fact = latest[key]
        amount = Decimal(fact["value"])
        first, accession = fact["filed"], fact["accession"]
        for filed, matching_accession, value in sorted(histories[key], reverse=True):
            if value != amount:
                break
            first, accession = filed.isoformat(), matching_accession
        fact["first_matching_filed"] = first
        fact["first_matching_accession"] = accession
        # The cited cell is retrievable from the exact stored JSON bytes.
        rows.append(dict(locator=f"/units/USD/{index}/val", text=fact["value"], financial=fact))
    return rows


def quarterly(issuer, cutoff, reference):
    tag = {"revenue": SEC_TAG, "operating_income": "OperatingIncomeLoss"}[reference]
    url = f"https://data.sec.gov/api/xbrl/companyconcept/CIK{issuer}/us-gaap/{tag}.json"
    raw = watch_sources.get_bytes(url, limit=8_000_000)
    received = now()
    rows = _sec_rows(raw, received, issuer, tag=tag)
    if not rows:
        raise CoverageGap("No comparable standalone-quarter filings were available.")
    return dict(issuer_cik=issuer, source_url=url, raw=raw, received_at=received,
                title=f"EDGAR {tag} for CIK {issuer}", passages=rows)


class FilingText(HTMLParser):
    """Read visible primary-document text in order, keeping table cells and rows apart."""

    omitted = {"head", "ix:header", "script", "style"}
    fields = {"dei:entitycentralindexkey", "dei:documenttype"}

    def __init__(self):
        super().__init__()
        self.body = False
        self.omitting = 0
        self.parts = []
        self.field = None
        self.field_text = []
        self.identity = {field: set() for field in self.fields}

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.body = True
        if tag in self.omitted:
            self.omitting += 1
        if tag == "ix:nonnumeric":
            field = (dict(attrs).get("name") or "").lower()
            if field in self.fields:
                self.field = field
                self.field_text = []
        if self.body and not self.omitting and tag in ("p", "div", "tr", "br", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "ix:nonnumeric" and self.field:
            self.identity[self.field].add("".join(self.field_text).strip())
            self.field = None
        if tag in self.omitted:
            self.omitting = max(0, self.omitting - 1)
        if tag == "body":
            self.body = False
        if self.body and not self.omitting and tag in ("td", "th"):
            self.parts.append("\t")

    def handle_data(self, data):
        if self.field:
            self.field_text.append(data)
        if self.body and not self.omitting:
            self.parts.append(data)

    def passages(self, issuer, form):
        ciks = {c.zfill(10) for c in self.identity["dei:entitycentralindexkey"] if c.isascii() and c.isdigit()}
        if issuer not in ciks or form not in self.identity["dei:documenttype"]:
            raise CoverageGap("The primary document does not confirm the requested inline XBRL issuer and form.")
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        body = "\n".join(line for line in lines if line)
        # Deterministic offsets into this version of the text projection. Archive all original HTML bytes.
        size = min(100_000, max(4800, (len(body) + 149) // 150))
        rows = []
        start = 0
        while start < len(body):
            end = min(start + size, len(body))
            if end < len(body):
                boundary = body.rfind("\n", start + size // 2, end)
                if boundary >= 0:
                    end = boundary + 1
            rows.append(dict(locator=f"visible-text-v1[{start}:{end}]", text=body[start:end]))
            start = end
        if not rows:
            raise ValueError("Empty primary filing.")
        return rows


def _balance_passages(raw, issuer, published, limit):
    """Project only unambiguous, undimensioned monetary instants. Preserve original bytes for all others."""
    if b"<!ENTITY" in raw or limit <= 0:
        return []
    namespaces = {}
    try:
        parser = ET.iterparse(BytesIO(raw), events=("start-ns", "end"))
        for event, node in parser:
            if event == "start-ns":
                prefix, uri = node
                if namespaces.setdefault(prefix, uri) != uri:
                    return []  # A prefix is rebound inside this filing.
        root = parser.root
    except ET.ParseError:
        return []  # HTML text remains usable.
    x = "{http://www.xbrl.org/2003/instance}"
    units = {u.get("id") for u in root.iter(x + "unit") if len(u) == 1 and u[0].tag == x + "measure"
             and (u[0].text or "").partition(":")[2] == "USD"
             and namespaces.get(u[0].text.partition(":")[0]) == "http://www.xbrl.org/2003/iso4217"}
    periods = {}
    for ctx in root.iter(x + "context"):
        entity = ctx.find(x + "entity")
        end = ctx.findtext(x + "period/" + x + "instant", "")
        if (entity is None or len(entity) != 1 or ctx.find(x + "scenario") is not None or
                not re.fullmatch(r"\d{4}-\d\d-\d\d", end) or end > published[:10]):
            continue
        ident = entity.find(x + "identifier")
        if ident is not None and ident.get("scheme") == "http://www.sec.gov/CIK" and (ident.text or "").zfill(10) == issuer:
            periods[ctx.get("id")] = end
    facts = {}
    conflicts = set()
    for tag in root.iter("{http://www.xbrl.org/2013/inlineXBRL}nonFraction"):
        period = periods.get(tag.get("contextRef"))
        metric = tag.get("name", "")
        prefix, _, local = metric.partition(":")
        transform = tag.get("format")
        fmt_prefix, _, fmt = (transform or "").partition(":")
        if (not period or not local or prefix not in namespaces or tag.get("unitRef") not in units
                or not tag.get("id") or tag.get("sign", "") not in ("", "-") or len(tag)
                or tag.get("{http://www.w3.org/2001/XMLSchema-instance}nil") in ("true","1")
                or (transform and (fmt not in ("num-dot-decimal","numdotdecimal") or
                                   not namespaces.get(fmt_prefix,"").startswith("http://www.xbrl.org/inlineXBRL/transformation/")))):
            continue
        raw_value = (tag.text or "").strip()
        if (not transform and "," in raw_value or
                not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", raw_value)):
            continue
        try:
            scale = int(tag.get("scale", 0))
            if abs(scale) > 12:
                continue
            value = evidence._number(tag.get("sign", "") + raw_value.replace(",", "") + "e" + str(scale))
        except ValueError:
            continue
        # Taxonomy versions commonly use a date as the final namespace component.
        family = re.sub(r"/(?:[0-9]{4}(?:-?[0-9]{2}-?[0-9]{2})?)/?$", "", namespaces[prefix])
        key = (period, family, metric)
        if key in facts and facts[key][0] != value:
            conflicts.add(key)
        facts[key] = (value, tag.get("id"))
    rows = []
    for key in sorted(facts.keys() - conflicts, reverse=True)[:limit]:
        period, family, metric = key
        value, ident = facts[key]
        amount = format(value, "f")
        fact = dict(company="CIK" + issuer, metric=metric, period_label=period, period_start=period,
                    period_end=period, duration="instant", basis=family, unit="USD", currency="USD",
                    share_basis="total", role="actual", value=amount)
        rows.append(dict(locator="#" + ident, text=f"{metric} · {period} · USD {amount}", financial=fact))
    return rows


def filing(issuer, cutoff, reference):
    source = monitor_feeds.source_for_issuer(issuer)
    rows = monitor_feeds.parse(source, watch_sources.get_bytes(source.url))
    candidates = [row for row in rows if row["form"] in ("10-K", "10-Q") and
                  row["published_at"] and row["published_at"] <= cutoff and
                  (reference is None or row["external_id"] == reference)]
    if not candidates:
        raise CoverageGap("No timestamped periodic filing in recent SEC submissions at this cutoff.")
    item = max(candidates, key=lambda row: (row["published_at"], row["external_id"]))
    raw = watch_sources.get_bytes(item["url"], limit=25_000_000)
    received = now()
    parser = FilingText()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    rows = parser.passages(issuer, item["form"])
    rows.extend(_balance_passages(raw, issuer, item["published_at"], 500 - len(rows)))
    return dict(issuer_cik=issuer, source_url=item["url"], raw=raw, title=item["title"] + " · " + item["external_id"],
                published_at=item["published_at"], received_at=received, passages=rows)


def crossref(issuer, cutoff, reference):
    url = "https://api.crossref.org/works/" + quote(reference, safe="")
    raw = watch_sources.get_bytes(url, limit=2_000_000)
    received = now()
    packet = json.loads(raw)
    work = packet["message"]
    if (packet.get("status") != "ok" or packet.get("message-type") != "work" or
            work["DOI"].lower() != reference or not isinstance(work["title"], list) or not work["title"]):
        raise ValueError("Crossref did not confirm the requested work.")
    title = work["title"][0]
    if not isinstance(title, str) or not title.strip() or len(title) > 100_000:
        raise ValueError("Invalid work title.")
    rows = [dict(locator="/message/title/0", text=title)]
    for key in ("DOI", "author", "container-title", "published", "type", "update-to"):
        if key in work:
            text = json.dumps(work[key], ensure_ascii=False)
            if len(text) <= 100_000:
                rows.append(dict(locator="/message/" + key, text=text))
    # Paper publication dates describe the work, not when this mutable metadata edition was public.
    return dict(source_url=url, raw=raw, received_at=received, title=title[:1500], passages=rows)

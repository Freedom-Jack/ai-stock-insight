"""Bounded projections of official SEC and Crossref responses into citable passages."""

import json
import re
from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass
from xml.etree import ElementTree as ET
from datetime import date
from decimal import Decimal
from functools import partial
from html.parser import HTMLParser
from urllib.parse import quote, urlencode

from . import evidence, monitor_feeds, watch_sources
from .db import now


SEC_TAG = "RevenueFromContractWithCustomerExcludingAssessedTax"


class CoverageGap(ValueError):
    pass


@dataclass(frozen=True)
class IndexedRead:
    """A checked selection index can be retained even when its primary document is unavailable."""
    index: dict
    read: Callable[[], "dict | IndexedRead"]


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
        return self.visible_passages()

    def visible_passages(self):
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
            raise CoverageGap("The document has no readable HTML body text.")
        return rows


def _balance_passages(raw, issuer, published, limit):
    """Project only unambiguous, undimensioned monetary instants. Preserve original bytes for all others."""
    from .inline_xbrl import Instance, X, IX
    if limit<=0:
        return []
    try:
        data = Instance(raw, issuer)
    except ValueError:
        return []  # Plain filing text remains available.
    periods = {}
    for ref,(ctx,whole) in data.contexts.items():
        end = ctx.findtext(X+"period/"+X+"instant", "")
        if whole and re.fullmatch(r"\d{4}-\d\d-\d\d",end) and end<=published[:10]:
            periods[ref] = end
    facts = {}
    conflicts = set()
    for tag in data.root.iter(IX+"nonFraction"):
        period = periods.get(tag.get("contextRef"))
        metric = tag.get("name","")
        prefix,_,local = metric.partition(":")
        if not period or not local or prefix not in data.ns or data.units.get(tag.get("unitRef"))!="USD":
            continue
        value = data.number(tag)
        if value is None:
            continue
        # Taxonomy versions commonly use a date as the final namespace component.
        family = re.sub(r"/(?:[0-9]{4}(?:-?[0-9]{2}-?[0-9]{2})?)/?$", "", data.ns[prefix])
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


def crossref_search(issuer, cutoff, query):
    term = query.topic if query.focus == "general" else f"{query.topic} {query.focus}"
    last_day = min(f"{query.to_year}-12-31", cutoff[:10])
    url = "https://api.crossref.org/works?" + urlencode({
        "query.bibliographic": term, "filter": f"from-pub-date:{query.from_year}-01-01,until-pub-date:{last_day}",
        "rows": 5, "select": "DOI,title,author,published,container-title,type"})
    raw = watch_sources.get_bytes(url, limit=1_000_000)
    received = now()
    packet = json.loads(raw)
    items = packet["message"]["items"]
    if packet["status"] != "ok" or packet["message-type"] != "work-list" or not isinstance(items, list) or len(items) > 5:
        raise ValueError("Unexpected Crossref search response.")
    rows = []
    for i, item in enumerate(items):
        parts = item["published"]["date-parts"][0]
        if not isinstance(parts, list) or not 1 <= len(parts) <= 3 or any(type(n) is not int for n in parts):
            raise ValueError("Invalid Crossref publication date.")
        year = parts[0]
        month = parts[1] if len(parts) >= 2 else 12
        day = parts[2] if len(parts) == 3 else monthrange(year, month)[1]
        # Partial dates retain their original precision. Exclude ambiguous boundary-year matches.
        if year < query.from_year or date(year, month, day).isoformat() > last_day:
            continue
        if (not isinstance(item["title"], list) or not item["title"] or not isinstance(item["title"][0], str)
                or not item["title"][0].strip() or not isinstance(item["DOI"], str) or not item["DOI"].strip()):
            raise ValueError("Incomplete bibliographic record.")
        text = json.dumps(item, ensure_ascii=False)
        if len(text) > 100_000:
            raise CoverageGap("Bibliographic record exceeds the passage budget.")
        rows.append(dict(locator=f"/message/items/{i}", text=text))
    if not rows:
        raise CoverageGap("No eligible dated bibliographic matches in the first five results.")
    return dict(source_url=url, raw=raw, received_at=received, title=f"Crossref · {term} · {query.from_year}–{last_day}",
                passages=rows)


def _ownership_document(issuer, matches, position):
    if position > len(matches):
        raise CoverageGap("Selected ownership filing is outside the matching recent index rows.")
    item = matches[position - 1]
    raw = watch_sources.get_bytes(item["url"], limit=3_000_000)
    received = now()
    return ownership_document(issuer,item,raw,received)


def ownership_root(issuer,form,raw):
    if not 0<len(raw)<=3_000_000:
        raise ValueError("Invalid XML size.")
    xml = raw.decode("utf-8-sig")
    if "<!DOCTYPE" in xml or "\x00" in xml:
        raise ValueError("Unsupported ownership XML.")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError("Invalid ownership XML.") from exc
    cik = root.findtext("issuer/issuerCik", "")
    if (root.tag != "ownershipDocument" or not re.fullmatch(r"[0-9]{1,10}", cik) or cik.zfill(10) != issuer
            or root.findtext("documentType") != form or root.find("reportingOwner") is None):
        raise ValueError("Ownership XML did not confirm issuer, owner and form.")
    return root


def ownership_document(issuer,item,raw,received):
    root = ownership_root(issuer,item["form"],raw)
    # Keep table entries and footnotes together with their field names and cross-references.
    rows = []
    for path in ("documentType", "periodOfReport", "issuer", "reportingOwner", "aff10b5One",
                 "nonDerivativeTable/nonDerivativeTransaction", "nonDerivativeTable/nonDerivativeHolding",
                 "derivativeTable/derivativeTransaction", "derivativeTable/derivativeHolding",
                 "footnotes/footnote", "remarks"):
        for i, node in enumerate(root.findall(path), 1):
            text = ET.tostring(node, encoding="unicode").strip()
            if len(text) > 100_000 or len(rows) == 500:
                raise CoverageGap("Ownership filing exceeds the bounded XML projection.")
            rows.append(dict(locator=f"/ownershipDocument/{path}[{i}]", text=text))
    return dict(issuer_cik=issuer, source_url=item["url"], raw=raw, title=item["title"] + " · " + item["external_id"],
                published_at=item["published_at"], received_at=received, passages=rows)


class FilingDirectory(HTMLParser):
    """Read EDGAR filing identity and the Document Format Files table."""

    def __init__(self):
        super().__init__()
        self.in_title = self.in_table = False
        self.title = ""
        self.filer_text = None
        self.filers = set()
        self.cells = []
        self.cell_text = None
        self.hrefs = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "title":
            self.in_title = True
        elif tag == "span" and attrs.get("class") == "companyName":
            self.filer_text = ""
        elif tag == "table":
            self.in_table = attrs.get("summary") == "Document Format Files"
        elif self.in_table:
            if tag == "tr":
                self.cells, self.hrefs = [], []
            elif tag == "td":
                self.cell_text = ""
            elif tag == "a" and len(self.cells) == 2 and self.cell_text is not None:
                # EDGAR's inline viewer can wrap either the primary filing or an exhibit.
                self.hrefs.append((attrs.get("href") or "").removeprefix("/ix?doc="))

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.filer_text is not None:
            self.filer_text += data
        if self.cell_text is not None:
            self.cell_text += data

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "span" and self.filer_text is not None:
            match = re.search(r"\(Filer\)\s*CIK:\s*([0-9]{10})\b", self.filer_text)
            if match:
                self.filers.add(match[1])
            self.filer_text = None
        elif tag == "table":
            self.in_table = False
        elif self.in_table and tag == "td" and self.cell_text is not None:
            self.cells.append(self.cell_text.strip())
            self.cell_text = None
        elif self.in_table and tag == "tr" and len(self.cells) == 5 and len(self.hrefs) == 1:
            self.rows.append((self.cells[0], self.cells[3], self.hrefs[0]))


def _exhibit_directory(issuer, matches, accession, exhibit):
    items = [item for item in matches if item["external_id"] == accession]
    if len(items) != 1:
        raise CoverageGap("The requested accession is not unique in the returned 8-K window.")
    item = items[0]
    source_dir, _, primary = item["url"].rpartition("/")
    url = f"{source_dir}/{accession}-index.htm"
    raw = watch_sources.get_bytes(url)
    received = now()
    directory = FilingDirectory()
    directory.feed(raw.decode("utf-8-sig"))
    directory.close()
    if directory.title.strip() != f"EDGAR Filing Documents for {accession}" or issuer not in directory.filers:
        raise CoverageGap("The filing directory does not confirm the accession and issuer.")
    primary_paths = [href for _, kind, href in directory.rows if kind == item["form"]]
    # A jointly filed 8-K can use a co-filer's directory. Bind every exhibit to the primary row.
    allowed_dirs = {f"/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/" for cik in directory.filers}
    if len(primary_paths) != 1 or primary_paths[0] not in {path + primary for path in allowed_dirs}:
        raise CoverageGap("The filing directory does not confirm the indexed primary document and form.")
    prefix = primary_paths[0].removesuffix(primary)
    entries = []
    for seq, kind, href in directory.rows:
        if (re.fullmatch(r"EX-99\.[0-9]{1,3}", kind) and href.startswith(prefix)
                and re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.html?", href[len(prefix):], re.I | re.ASCII)):
            entries.append(dict(sequence=seq, exhibit=kind, url="https://www.sec.gov" + href))
    if not entries or len(entries) > 500:
        raise CoverageGap("No bounded list of eligible HTML EX-99 exhibits in the filing directory.")
    index = dict(issuer_cik=issuer, source_url=url, raw=raw, received_at=received,
                 title=f"{item['form']} · {accession} · HTML exhibits",
                 passages=[dict(locator=f"document-format-files[seq={e['sequence']}]", text=json.dumps(e))
                           for e in entries])
    if not exhibit:
        return index

    def read():
        selected = [e["url"] for e in entries if e["exhibit"] == exhibit]
        if len(selected) != 1:
            raise CoverageGap("Requested HTML exhibit is absent or ambiguous in the filing directory.")
        try:
            body = watch_sources.get_bytes(selected[0], limit=8_000_000)
        except ValueError as exc:
            if str(exc) == "Source exceeds the configured size limit.":
                raise CoverageGap("HTML exhibit exceeds the 8 MB acquisition limit.") from exc
            raise
        checked = now()
        parser = FilingText()
        parser.feed(body.decode("utf-8-sig"))
        parser.close()
        return dict(issuer_cik=issuer, source_url=selected[0], raw=body, received_at=checked,
                    published_at=item["published_at"], title=f"{item['title']} · {accession} · {exhibit}",
                    passages=parser.visible_passages())

    return IndexedRead(index, read)


def disclosures(issuer, cutoff, query):
    source = monitor_feeds.source_for_issuer(issuer)
    raw = watch_sources.get_bytes(source.url)
    return disclosure_selection(issuer,cutoff,query,raw,now())


def disclosure_selection(issuer,cutoff,query,raw,received):
    index, matches = disclosure_index(issuer,cutoff,query,raw,received)
    if query.accession:
        return IndexedRead(index, partial(_exhibit_directory, issuer, matches[:20], query.accession, query.exhibit))
    if query.ownership_position is None:
        return index
    return IndexedRead(index, partial(_ownership_document, issuer, matches, query.ownership_position))


def disclosure_index(issuer,cutoff,query,raw,received):
    source = monitor_feeds.source_for_issuer(issuer)
    matches = sorted((r for r in monitor_feeds.filing_rows(source, raw, forms={query.form}) if r["published_at"]
                      and query.start_date <= r["published_at"][:10] <= query.end_date and r["published_at"] <= cutoff),
                     key=lambda r: (r["published_at"], r["external_id"]), reverse=True)
    if not matches:
        raise CoverageGap("No matching timestamped filing in the recent index. Older index files are excluded.")
    rows = []
    for row in matches[:20]:
        entry = dict(accession=row["external_id"], form=row["form"], accepted_at=row["published_at"],
                     filing_date=row["occurred_at"], items=row["items"], primary_url=row["url"])
        rows.append(dict(locator=f"recent-columns-v1[{row['recent_index']}]", text=json.dumps(entry)))
    index = dict(issuer_cik=issuer, source_url=source.url, raw=raw, received_at=received, passages=rows,
                 title=f"SEC CIK {issuer} · Form {query.form} · {query.start_date} to {query.end_date} UTC · "
                       f"{len(rows)} of {len(matches)} recent matches")
    return index, matches

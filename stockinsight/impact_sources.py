"""Keyless public catalogs. Only public source text is used to form outbound queries."""

import json
import re
import time
from datetime import date
from urllib.parse import urlencode

from . import customer_filings, filing_passages, impact_awards, providers
from .db import now
from .impact_research import GENERIC_LINK, QUALIFIER, explore, query_words, words


CROSSREF = "api.crossref.org"
REGISTER = "www.federalregister.gov"
WIKIDATA = "query.wikidata.org"
SEC_SEARCH = "efts.sec.gov"
HOSTS = {CROSSREF, REGISTER, WIKIDATA, SEC_SEARCH}


def _published(parts):
    try:
        if len(parts) != 3:
            return None
        return date(*parts).isoformat() + "T00:00:00Z"
    except (TypeError, ValueError):
        return None


def _lookup(host, query, deadline, fetch):
    if host == REGISTER:
        path = "/api/v1/documents.json?" + urlencode({"conditions[term]": query, "per_page": 8,
                                                       "order": "relevance"})
    else:
        path = "/works?" + urlencode({"query.bibliographic": query, "rows": 8, "select": "DOI,title,published,URL"})
    _, _, raw = fetch(host, path, headers={"Accept": "application/json"}, limit=350000, deadline=deadline)
    data, received = json.loads(raw), now()
    docs = []
    if host == REGISTER:
        rows = data["results"]
        for row in rows:
            if not row.get("document_number") or not row.get("html_url") or not row.get("title"):
                continue
            docs.append(dict(id="fr:" + row["document_number"], title=row["title"], text=row.get("abstract") or "",
                             url=row["html_url"], published_at=row["publication_date"] + "T00:00:00Z",
                             retention="Federal Register title and agency abstract"))
    else:
        rows = data["message"]["items"]
        for row in rows:
            if not row.get("DOI") or not row.get("URL") or not row.get("title"):
                continue
            docs.append(dict(id="doi:" + row["DOI"], title=row["title"][0], text="", url=row["URL"],
                             published_at=_published(row.get("published", {}).get("date-parts", [[]])[0]),
                             retention="Crossref bibliographic metadata only"))
    return [dict(d, source=host, received_at=received) for d in docs]


def _topic(title):
    compounds = re.findall(r"\b[A-Za-z]{2,}(?:[-‑–][A-Za-z]{2,})+\b", title)
    labels = re.findall(r"\b[A-Z][A-Z0-9]{1,10}\b", title)
    ranked = words(" ".join(compounds + labels)) + query_words(title, 24)
    distinctive = [t for t in ranked if t not in GENERIC_LINK]
    return list(dict.fromkeys(distinctive or ranked))[:6]


def _names(material):
    result = []
    for d in material:
        for _, _, name, _ in customer_filings._mentions(d["title"] + ". " + d["text"], {}, None):
            name = name.strip()
            if 2 < len(name) < 90 and name not in result:
                result.append(name)
    return result[:8]


def _listings(names, deadline, fetch):
    labels = " ".join(json.dumps(n) + "@en" for n in names)
    sparql = ("SELECT DISTINCT ?entity ?name ?ticker ?cik WHERE { VALUES ?name { " + labels +
              " } ?entity rdfs:label ?name ; wdt:P5531 ?cik ; p:P414 ?listing . "
              "?listing pq:P249 ?ticker . FILTER NOT EXISTS { ?listing pq:P582 ?ended } } LIMIT 32")
    path = "/sparql?" + urlencode({"format": "json", "query": sparql})
    _, _, raw = fetch(WIKIDATA, path, headers={"Accept": "application/sparql-results+json"},
                      limit=80000, deadline=deadline)
    rows = []
    for b in json.loads(raw)["results"]["bindings"]:
        row = {k: b[k]["value"] for k in ("entity", "name", "ticker", "cik")}
        if (row["name"] in names and re.fullmatch(r"[A-Za-z0-9.\-]{1,16}", row["ticker"])
                and re.fullmatch(r"\d{1,10}", row["cik"]) and
                re.fullmatch(r"https?://www.wikidata.org/entity/Q\d+", row["entity"])):
            rows.append(dict(name=row["name"], ticker=row["ticker"], cik=row["cik"].zfill(10),
                             identity_url=row["entity"], identity_source="Wikidata listing claim",
                             identity_seen=now()))
    return rows


def _filings(query, end, fetch, headers):
    path = "/LATEST/search-index?" + urlencode({"q": query, "forms": "10-K,10-Q,20-F", "from": 0, "size": 8})
    _, _, raw = fetch(SEC_SEARCH, path, headers=headers, limit=350000, deadline=end)
    rows, seen = [], set()
    for hit in json.loads(raw)["hits"]["hits"]:
        data = hit["_source"]
        identity = data.get("ciks") or []
        accession, sep, name = hit["_id"].partition(":")
        if (len(identity) != 1 or not re.fullmatch(r"\d{1,10}", str(identity[0])) or not sep
                or data.get("form") not in ("10-K", "10-Q", "20-F") or accession != data.get("adsh")):
            continue
        cik = str(identity[0]).zfill(10)
        url = f"https://{filing_passages.ARCHIVE_HOST}/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{name}"
        try:
            path = customer_filings.url_path(url, cik, accession)
            date.fromisoformat(data["file_date"])
        except (ValueError, KeyError):
            continue
        if cik not in seen:
            rows.append(dict(cik=cik, url=url, path=path, accession=accession, date=data["file_date"], form=data["form"]))
            seen.add(cik)
        if len(rows) == 2:
            break
    return rows


def _filing_excerpt(hit, search_terms, end, fetch, headers):
    _, _, raw = fetch(filing_passages.ARCHIVE_HOST, hit["path"], headers=headers, limit=4000000, deadline=end)
    filing = customer_filings.read(raw, hit["cik"])
    name = filing.fields.get("dei:entityregistrantname", "").strip()
    ticker = filing.fields.get("dei:tradingsymbol", "").strip()
    if (not name or len(name) > 180 or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", ticker)
            or filing.fields.get("dei:documenttype", "").strip().upper() != hit["form"]):
        raise ValueError("The filing did not identify one verifiable listed issuer and form.")
    candidates = []
    for block in filing.blocks:
        if 45 <= len(block) <= 4000 and set(search_terms) <= set(words(block)):
            candidates.append(block)
    if not candidates:
        raise ValueError("No bounded filing passage contained the actual research terms.")
    # A filing result proves only the quoted passage and issuer identity. Do not convert a keyword hit to exposure.
    block = max(candidates, key=lambda s: (bool(QUALIFIER.search(s)), -len(s)))
    seen = now()
    return (dict(id="filing:" + hit["accession"], title=name + " · " + hit["form"], text=block, url=hit["url"],
                 source=filing_passages.ARCHIVE_HOST, received_at=seen, published_at=hit["date"] + "T00:00:00Z",
                 retention="SEC filing excerpt with matching CIK and inline reporting fields"),
            dict(name=name, ticker=ticker, cik=hit["cik"], identity_source="SEC filing cover page",
                 identity_url=hit["url"], identity_seen=seen))


def collect(seed, *, fetch=None, budget=8, award_request=None):
    """Two opening lookups; two queries can be changed by a selected result; one optional identity lookup."""
    network_awards = fetch is None or award_request is not None
    fetch = fetch or providers._fetch_response
    deadline = time.monotonic() + 24
    docs, log, listings = [], [], []
    seed_terms = _topic(seed["title"])
    query = " ".join(seed_terms)
    if not query:
        return docs, log, listings

    contact = providers.sec_contact()
    headers = {"User-Agent": "StockInsight/1.0 " + contact} if contact else {}

    def read(host, query, parent, intent, filing=None, search_terms=()):
        item = dict(source=host, query=query, parent=parent, intent=intent, at=now(), count=0)
        rows = []
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError("Run time budget reached.")
            end = min(deadline, time.monotonic() + 5)
            if host == impact_awards.HOST:
                rows = impact_awards.lookup(seed["title"], end, request=award_request)
                docs.extend(rows)
            elif host == SEC_SEARCH:
                rows = _filings(query, end, fetch, headers)
            elif filing:
                doc, listing = _filing_excerpt(filing, search_terms, end, fetch, headers)
                docs.append(doc)
                listings.append(listing)
                rows = [doc]
            elif host == WIKIDATA:
                rows = _listings(query, end, fetch)
                listings.extend(rows)
            else:
                rows = _lookup(host, query, end, fetch)
                docs.extend(rows)
            item.update(count=len(rows), status="ok")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError) as exc:
            item.update(status=getattr(exc, "status", "unavailable"), detail=str(exc)[:180])
        item["finished"] = now()
        log.append(item)
        return rows

    for host in (REGISTER, CROSSREF):
        read(host, query, seed["id"], "seed")
    phrase = impact_awards.search_phrase(seed["title"])
    if network_awards and phrase:
        read(impact_awards.HOST, phrase, seed["id"], "search federal prime contracts")
    material = explore(seed, docs, cutoff=now(), budget=budget)["findings"]
    for f in material:
        new = [w for w in query_words(f["title"] + " " + f["text"], 16) if w not in seed_terms and w not in GENERIC_LINK]
        if new:
            anchor = seed_terms[:2]
            expansion = " ".join(dict.fromkeys(anchor + new[:3]))
            read(REGISTER, expansion, f["id"], "follow evidence")
            read(CROSSREF, " ".join(dict.fromkeys(anchor + new[:2] + ["limitations", "alternatives"])), f["id"], "seek qualifications")
            break
    else:
        read(CROSSREF, query + " limitations alternatives", seed["id"], "seek qualifications")
    material = explore(seed, docs, cutoff=now(), budget=budget)["findings"]
    if contact:
        parent = material[0] if material else seed
        shared = set(words(parent["title"] + " " + parent["text"]))
        search_terms = [w for w in seed_terms if w in shared][:2] or seed_terms[:2]
        if search_terms:
            for hit in read(SEC_SEARCH, " ".join(search_terms), parent["id"], "search issuer filings"):
                read(filing_passages.ARCHIVE_HOST, hit["url"], parent["id"], "verify issuer filing", hit, search_terms)
    names = _names([seed, *material])
    if names:
        read(WIKIDATA, names, seed["id"], "resolve named issuers")
    # Retrieve the directory in bulk and match names locally. Freeze only
    # listings actually named in this run's public material.
    from . import impact_listings
    from .impact_research import _identity
    entry = dict(source=impact_listings.HOST, query="US common equity directory", parent=seed["id"],
                 intent="resolve public listing names locally", at=now(), count=0)
    try:
        if time.monotonic() >= deadline:
            raise TimeoutError("Run time budget reached.")
        directory, cached = impact_listings.load(fetch, min(deadline, time.monotonic() + 5))
        matches = {c["listing_key"] for c in _identity([seed, *docs], directory, None)}
        listings.extend(row for row in directory if row["listing_key"] in matches)
        entry.update(status="ok", count=len(matches), listings_checked=len(directory), cached=cached)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        entry.update(status=getattr(exc, "status", "unavailable"), detail=str(exc)[:180])
    log.append(dict(entry, finished=now()))
    return docs, log, listings

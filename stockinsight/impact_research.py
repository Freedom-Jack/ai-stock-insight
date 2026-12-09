"""Bounded, evidence-led research from a particular monitoring event edition."""

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from contextlib import nullcontext
from urllib.parse import urlsplit

from . import customer_filings, impact_legacy, impact_review, monitor_feeds, monitor_stream, questions
from .db import instant, is_fixture, now, write


STOP = set("""a an and are as at be been being by can co company corp corporation could did do
does during for from had has have he her here his how if in inc including into is it its llc may
more most new no of on one or other our out over per report reports research said says should some
such than that the their them then there these they this those through to under up us was we were
what when where which while who will with would year years about after also announced announces
before first following industry market press public release statement update using use""".split())
QUALIFIER = re.compile(r"\b(?:no|not|without|uncertain\w*|instead|"
                       r"limited|however|but|offset\w*|substitut\w*|declin\w*|exempt\w*|delay\w*|"
                       r"oversuppl\w*|surplus|downward pressure|excess (?:capacity|supply)|revers\w*|"
                       r"falling prices|lower prices|price weakness)\b", re.I)
GENERIC_LINK = set("""guidance guideline guidelines reported reporting published issues issue impacts impact
analysis business businesses financial economic economy sector risk risks price prices sales revenue revenues
results forecast expected growth year quarter policy official joint annual final preliminary changes changed
source statement standards standard federal state national international market markets release public costs
money systems system product products service services news technology demand supply action information
plan plans approach future global general data cost major date response significant provide provides
provided request notice management group investment million billion percent increases decrease""".split())
SALES = re.compile(r"\b(?:revenue|sales|order book|backlog|contract value|shipments|margin)\b", re.I)
PRODUCT = re.compile(r"\b(?:product|service|equipment|suppli\w*|manufactur\w*|operat\w*|produce\w*)\b", re.I)


def words(value):
    return [w for w in re.findall(r"[a-z][a-z0-9]{1,34}", value.lower()) if w not in STOP]


def query_words(value, limit=6):
    return [w for w, _ in Counter(words(value)).most_common(limit)]


def _link_passages(doc):
    # Public award packets contain desk-generated amount labels and a standard caveat.
    # Only the Treasury recipient and description can establish a topic link.
    if doc["source"] == "api.usaspending.gov" and doc["id"].startswith("usaspending:"):
        scope = doc.get("source_description")
        if scope is None:
            # Editions saved before source_description retained the same excerpt between these labels.
            scope = doc["text"].partition("Reported scope: ")[2].partition(" Award obligations document ")[0]
        return [doc.get("recipient", ""), scope]
    text = re.sub(r"\s+The post\s+" + re.escape(doc["title"]) + r"\s+appeared first on\b.{1,200}\s*\Z",
                  "", doc["text"], flags=re.I)
    return [doc["title"], *customer_filings._SENTENCE.split(text)]


def _link_anchors(passages):
    """Record a phrase and its nearby wording separately for each heading or sentence."""
    phrases = defaultdict(set)
    identifiers = set()
    names = set()
    for passage in passages:
        tokens = words(passage)
        for i, (a, b) in enumerate(zip(tokens, tokens[1:])):
            if a != b and (a not in GENERIC_LINK or b not in GENERIC_LINK):
                # Prefixes provide local corroboration across inflections. They cannot create an edge.
                nearby = tokens[max(i-4, 0):i] + tokens[i+2:i+6]
                phrases[a, b].update(t[:8] for t in nearby if t not in GENERIC_LINK and t not in (a, b))
        # A fully capitalized contract description is prose, not a list of identifiers.
        if passage.isupper():
            continue
        names.update((a.lower(), b.lower()) for a, b in re.findall(r"(?=\b([A-Z][a-z]+)\s+([A-Z][a-z]+)\b)", passage))
        identifiers.update(w.lower() for w in re.findall(r"\b[A-Z][A-Z0-9]{2,12}\b", passage)
                           if w.lower() not in STOP and w.lower() not in GENERIC_LINK)
    return phrases, identifiers, names


def _article_url(url):
    parts = urlsplit(monitor_stream._article_key(url))
    return parts._replace(path=parts.path.rstrip("/"), fragment="").geturl()


def _public_url(raw):
    return monitor_feeds._public_link(raw) if isinstance(raw, str) else ""


def _admit(doc, cutoff):
    """Both the timestamp reported by the publisher and the local receipt constrain replay."""
    if not doc.get("id") or not doc.get("title") or not _public_url(doc.get("url")):
        return None
    try:
        seen = instant(doc["received_at"])
        published = instant(doc["published_at"]) if doc.get("published_at") else None
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    if seen > cutoff or (published and published > cutoff):
        return None
    result = dict(id=str(doc["id"]), title=str(doc["title"])[:800], text=str(doc.get("text") or "")[:4000],
                url=_public_url(doc["url"]), published_at=published, received_at=seen,
                source=str(doc.get("source") or urlsplit(doc["url"]).hostname),
                retention=str(doc.get("retention") or "source excerpt"))
    for field in ("recipient", "source_description", "award_date", "award_amount", "event_facts"):
        if field in doc:
            result[field] = doc[field]
    return result


def _identity(evidence, directory, watch_symbols):
    listings = defaultdict(list)
    verified = {row.get("ticker") for row in directory if row.get("cik")}
    for row in directory:
        identity = row.get("cik") or row.get("listing_key")
        if identity and row.get("ticker") and row.get("name") and (row.get("cik") or row["ticker"] not in verified):
            listings[str(identity)].append(row)
    index = customer_filings.directory([dict(r[0], cik=key) for key, r in listings.items()])
    found = {}
    for n, doc in enumerate(evidence):
        parts = [doc["title"], *customer_filings._SENTENCE.split(doc["text"])]
        mentions = ((part[end:], ids) for part in parts
                    for _, end, _, ids in customer_filings._mentions(part, index, None))
        for following, ids in mentions:
            if len(ids) != 1:
                continue
            for listing in listings[next(iter(ids))]:
                # A single ordinary word (e.g. "Quantum") is too ambiguous for a full-market name search.
                # Require its corporate suffix or an explicit ticker for directory-only single-name matches.
                if not listing.get("cik") and len(customer_filings._base_name(listing["name"])) == 1:
                    symbol = re.escape(listing["ticker"])
                    if not re.match(rf"^[,\s]+(?:Corp(?:oration)?|Inc(?:orporated)?|Ltd|plc|Company)\b|"
                                    rf"^\s*\((?:(?:NASDAQ|NYSE)\s*:\s*)?{symbol}\)", following, re.I):
                        continue
                key = (next(iter(ids)), listing["ticker"])
                item = found.setdefault(key, dict(cik=str(listing["cik"]) if listing.get("cik") else None,
                     listing_key=listing.get("listing_key"), ticker=key[1], name=listing["name"],
                     first_seen_in="trigger" if n == 0 else "linked evidence",
                     scope="unassessed" if watch_symbols is None else (
                         "watchlist" if key[1] in watch_symbols else "outside_watchlist"), source_ids=[],
                     identity_source=listing.get("identity_source", "supplied listing directory"),
                     identity_url=listing.get("identity_url", ""),
                     claim="Named issuer; exposure, incremental sales and price effects require verification."))
                if doc["id"] not in item["source_ids"]:
                    item["source_ids"].append(doc["id"])
    return sorted(found.values(), key=lambda x: (x["ticker"], x["cik"] or x["listing_key"]))


def explore(seed, documents, *, cutoff, budget=8, directory=(), watch_symbols=(), terms=(), expand=True, revisions=None):
    """Repeatable lexical exploration; discoveries, scores and counter-searches depend on the admitted corpus."""
    cutoff = instant(cutoff)
    if isinstance(budget, bool) or not isinstance(budget, int) or not 1 <= budget <= 16:
        raise ValueError("Select a finding budget between 1 and 16.")
    seed = _admit(seed, cutoff)
    if not seed:
        raise ValueError("A public seed with an eligible receipt is required at the selected cutoff.")
    terms = list(terms)
    revisions = revisions or {}
    if len(terms) > 8 or not all(isinstance(t, str) and len(t) <= 100 for t in terms):
        raise ValueError("Enter up to eight research terms of at most 100 characters.")
    accepted = {}
    seed_url = _article_url(seed["url"])
    for raw in documents:
        doc = _admit(raw, cutoff)
        if doc and doc["id"] != seed["id"] and _article_url(doc["url"]) != seed_url:
            accepted.setdefault(doc["id"], doc)
    passages = {key: _link_passages(doc) for key, doc in accepted.items()}
    tokens = {key: set(words(" ".join(spans))) for key, spans in passages.items()}
    counts = Counter(t for ts in tokens.values() for t in ts)
    idf = {t: 1 + math.log((1 + len(tokens)) / (1 + n)) for t, n in counts.items()}
    seed_words = set(words(" ".join([seed["title"], seed["text"], *terms])))
    anchors = {key: _link_anchors(spans) for key, spans in passages.items()}
    anchors[seed["id"]] = _link_anchors([*_link_passages(seed), *terms])
    occurrences = Counter(phrase for phrases, _, _ in anchors.values() for phrase in phrases)
    counts.update(seed_words)
    urls = {key: _article_url(doc["url"]) for key, doc in accepted.items()}
    def content(doc):
        return " ".join((doc["text"] or doc["title"]).casefold().split())
    copies = {key: content(doc) for key, doc in accepted.items()}
    frontier = [(seed["id"], seed_words, 0)]
    findings, trace, used = [], [], set()
    cited_content = {content(seed)}
    publishers = Counter()
    while len(findings) < budget:
        best = None
        # Give explicit disconfirmation a search turn even if the previous search found none.
        counter = len(findings) % 3 == 2
        for key in sorted(accepted):
            d = accepted[key]
            if urls[key] in used or (copies[key] in cited_content and key not in revisions):
                continue
            qualification = len(d["text"].split()) >= 4 and bool(QUALIFIER.search(d["text"]))
            for parent, reference, depth in frontier:
                shared = sorted(tokens[key] & reference, key=lambda t: (-idf[t], t))
                correction = key in revisions and depth == 0
                # Several scattered words in two articles are insufficient to extend a path.
                # Require an expression with the same word order, or a shared explicit identifier.
                origin, target = anchors[parent][0], anchors[key][0]
                # A phrase on its own must identify a specific subject in this corpus. A term is
                # diagnostic when at least half the documents using it use this exact expression.
                # Reused phrases also need matching nearby wording or a consistently named entity.
                phrases = {p for p in origin.keys() & target.keys()
                           if origin[p] & target[p] or (
                               2 * occurrences[p] >= min(counts[w] for w in p)
                               and (occurrences[p] <= 2 or p in anchors[parent][2] & anchors[key][2]))}
                identifiers = anchors[parent][1] & anchors[key][1]
                if not correction and not (phrases or identifiers):
                    continue
                score = sum(idf[t] ** 2 * (0.35 if t in GENERIC_LINK else 1) for t in shared[:6]) / math.sqrt(1 + depth)
                score *= 1 + (0.18 if any(t in words(d["title"]) for t in shared[:3]) else 0)
                # Prefer inspectable passages and independent sources over repeated bibliographic hits.
                score *= (1.35 if d["text"] else 0.7) / math.sqrt(1 + publishers[d["source"]])
                rank = (int(correction), int(counter and qualification), score, -depth)
                if best is None or rank > best[0]:
                    options = [*phrases, *((word,) for word in identifiers)]
                    anchor = max(options, key=lambda pair: (sum(idf.get(w, 0) for w in pair), pair), default=())
                    best = (rank, key, parent, depth, shared, qualification, " ".join(anchor))
        if best is None:
            break
        _, key, parent, depth, shared, qualification, anchor = best
        d = accepted[key]
        role = "counterevidence" if qualification else "commercial" if SALES.search(d["text"]) else (
            "product" if PRODUCT.search(d["text"]) else "context" if d["text"] else "bibliographic lead")
        findings.append(dict(d, role=role, parent=parent, shared_terms=shared[:6], link_anchor=anchor, depth=depth + 1))
        trace.append(dict(parent=parent, selected=key, shared_terms=shared[:6],
                          link_anchor=anchor, intent="seek qualifications" if counter else "follow evidence", depth=depth + 1))
        if key in revisions:
            findings[-1]["supersedes"] = revisions[key]
            trace[-1].update(intent="publisher revised a cited source", supersedes=revisions[key])
        used.add(urls[key])
        cited_content.add(copies[key])
        publishers[d["source"]] += 1
        if expand and depth < 3 and d["text"]:
            frontier.append((key, tokens[key], depth + 1))
    candidates = _identity([seed, *findings], directory, set(watch_symbols) if watch_symbols is not None else None)
    impact_review.annotate(candidates, [seed, *findings])
    gaps = ["Price response and event-attributable incremental earnings have not been established."]
    if not candidates:
        gaps.append("No issuer identity was resolved from the selected material and available listing directory.")
    if not any(d["role"] == "counterevidence" for d in findings):
        gaps.append("The selected material contains no detected qualification. Independent counterevidence remains open.")
    return dict(seed=seed, cutoff=cutoff, budget=budget, terms=terms, findings=findings, candidates=candidates,
                trace=trace, stop="budget" if len(findings) == budget else "no_new_linked_source",
                examined=len(accepted), gaps=gaps,
                next_check="Recheck for new issuer disclosures, quantified orders, revenue or evidence contradicting the proposed exposure.")


def _observation(row):
    value = json.loads(row["payload"])
    published = value.get("published_at")
    if published and len(published) == 10:
        published += "T00:00:00Z"
    return dict(id="observation:" + str(row["id"]), title=value["title"], text=value.get("summary") or "",
                url=value.get("url"), published_at=published, received_at=row["received_at"],
                event_facts={k: value[k] for k in ("status", "event_at", "halt_at", "quote_at", "trade_at")
                             if value.get(k) is not None},
                source=row["source_id"], retention="monitoring feed projection")


def _local(db, event_id, cutoff):
    # A corrected story replaces the earlier version in new research. Frozen reports retain their citations.
    rows = db.execute("""SELECT o.* FROM feed_observations o LEFT JOIN feed_editions e ON e.observation_id=o.id
        WHERE o.received_at<=:cutoff AND coalesce(e.created_at,o.received_at)<=:cutoff AND o.event_id<>:event
        AND NOT EXISTS(SELECT 1 FROM feed_observations n LEFT JOIN feed_editions v ON v.observation_id=n.id
        WHERE n.source_id=o.source_id AND n.external_id=o.external_id AND n.id>o.id
        AND n.received_at<=:cutoff AND coalesce(v.created_at,n.received_at)<=:cutoff)
        ORDER BY o.id DESC LIMIT 601""", {"cutoff":cutoff, "event":event_id}).fetchall()
    docs = [_observation(row) for row in rows[:600]]
    passages = db.execute("""SELECT p.id,p.locator,d.title,p.text,d.source_url url,d.published_at,d.received_at,
        d.origin source,d.retention FROM documents d JOIN evidence_passages p ON p.document_id=d.id
        WHERE d.fixture=? AND d.received_at<=? AND p.available_at<=? AND d.source_url LIKE 'https://%'
        AND NOT EXISTS (SELECT 1 FROM documents n WHERE n.instrument_id=d.instrument_id AND n.origin=d.origin
        AND n.source_url=d.source_url AND n.commit_seq>d.commit_seq AND n.received_at<=?)
        ORDER BY d.commit_seq DESC,p.id LIMIT 401""", (is_fixture(db), cutoff, cutoff, cutoff)).fetchall()
    for row in passages[:400]:
        d = dict(row)
        if d["source"] in impact_legacy.HOSTS:
            try:
                d.update(impact_legacy.article(d["source"], d["locator"], d["text"]))
            except (ValueError, AttributeError):
                continue
        # Day-level publisher dates remain day-level. The local receipt is the replay eligibility boundary.
        if d["published_at"] and len(d["published_at"]) == 10:
            d["published_at"] += "T00:00:00Z"
        docs.append(d)
    return docs, len(rows) > 600 or len(passages) > 400


def _directory(db, cutoff):
    # Only reuse the current local binding if both it and its issuer record
    # already existed at the cutoff. A later correction cannot enter a replay.
    bindings = [dict(row, identity_source="Verified desk issuer binding",
                     identity_url="https://www.sec.gov/edgar/browse/?CIK=" + row["cik"])
                for row in db.execute("""SELECT DISTINCT c.name,c.cik,i.ticker FROM instruments i
                    JOIN companies c ON c.id=i.company_id JOIN commits k ON k.seq=c.commit_seq
                    JOIN commits v ON v.seq=i.commit_seq WHERE i.resolution_status='resolved'
                    AND i.ticker IS NOT NULL AND i.updated_at<=? AND k.committed_at<=? AND v.committed_at<=?
                    ORDER BY c.cik,i.ticker""", (cutoff, cutoff, cutoff))]
    last = db.execute("""SELECT max(finished_at) FROM source_checks WHERE provider='sec_directory'
                         AND status='ok'""").fetchone()[0]
    if not last or last > cutoff:
        return bindings
    return [dict(r, identity_source="SEC exchange listing directory", identity_url="https://www.sec.gov/files/company_tickers_exchange.json")
            for r in db.execute("SELECT DISTINCT name,ticker,cik FROM sec_directory_listings ORDER BY cik,ticker")] + bindings


def _acquisitions(db, event_id, cutoff):
    family = questions.ref("question", "desk", "event_impact", event_id)
    sources, listings = [], []
    for row in db.execute("""SELECT json_extract(record,'$.sections.public_search') FROM question_editions
        WHERE question=? AND finished<=? AND json_type(record,'$.sections.public_search')='object'
        ORDER BY finished DESC,seq DESC LIMIT 3""", (family, cutoff)):
        saved = json.loads(row[0])
        sources.extend(saved["documents"])
        listings.extend(saved["listings"])
    return sources, listings


def _save(db, report, external, listings):
    # Source passages use the same immutable content-addressed bodies as the existing questions reader.
    seed, findings = report["seed"], report["findings"]
    summary = f"{len(findings)} linked sources, {len(report['candidates'])} named issuer candidates."
    sections = {}
    for i, doc in enumerate([seed, *findings]):
        sections[f"source_{i}"] = dict(type="passage", id=doc["id"], title=doc["title"], text=doc["text"],
            url=doc["url"], locator=doc["retention"], origin=doc["source"], published=doc["published_at"],
            version=hashlib.sha256(questions.encode(doc).encode()).hexdigest())
    brief = dict(report)
    for key in ("seed", "findings"):
        brief.pop(key)
    # Preserve roles, links and receipt times in the manifest; never re-read mutable material to display an edition.
    brief["references"] = [{k: v for k, v in d.items() if k not in ("title","text","url")}
                           for d in [seed, *findings]]
    sections["impact"] = dict(type="event_impact", report=brief)
    if external or listings:
        sections["public_search"] = dict(type="catalog_snapshot", documents=external, listings=listings)
    topic = report["event_id"]
    item = questions.packet(questions.ref("run", sections), topic, kind="event_impact", scope="desk",
        title="Impact research · " + seed["title"], subjects=[], as_of=report["cutoff"], finished=report["cutoff"],
        attention="lead" if report["candidates"] else "open", reason="Bounded evidence search from a monitoring event.",
        summary=summary, sections=sections, next_check=report["next_check"], label="Event impact")
    with nullcontext() if db.in_transaction else write(db):
        questions.publish(db, item, trial=False)
    return item["edition"]


def read(db, edition_id):
    row = db.execute("SELECT record FROM question_editions WHERE edition=? AND kind='event_impact' AND scope='desk'",
                     (edition_id,)).fetchone()
    if not row:
        raise ValueError("Unknown event impact research edition.")
    sections = questions.unpack(db, row[0])["sections"]
    report = sections["impact"]["report"]
    material = []
    for i, meta in enumerate(report.pop("references")):
        p = sections[f"source_{i}"]
        material.append(dict(meta, title=p["title"], text=p["text"], url=p["url"]))
    return dict(report, seed=material[0], findings=material[1:], edition=edition_id)


def prior(db, event_id):
    family = questions.ref("question", "desk", "event_impact", event_id)
    return [dict(row) for row in db.execute("""SELECT edition,finished FROM question_editions
                             WHERE question=? ORDER BY seq DESC LIMIT 12""", (family,))]


def watch_symbols_at(db, stamp):
    """Use the latest accepted snapshot of each list that was available at the cutoff."""
    rows = db.execute("""WITH snapshots AS (
        SELECT s.entries,row_number() OVER (PARTITION BY s.source_id ORDER BY s.commit_seq DESC) n
        FROM watchlist_snapshots s JOIN commits c ON c.seq=s.commit_seq
        WHERE s.state='complete' AND s.accepted_at<=? AND c.committed_at<=?)
        SELECT e.key,json_extract(e.value,'$.ticker') FROM snapshots LEFT JOIN json_each(entries) e WHERE n=1""",
        (stamp, stamp)).fetchall()
    if not rows or any(index is not None and not symbol for index, symbol in rows):
        return None  # A contract-only member cannot rule out the named issuer by ticker.
    return {symbol for _, symbol in rows if symbol}


def preview(db, event):
    """Show locally held evidence available when the selected feed version first appeared."""
    item = event["item"]
    if item["kind"] in {"market_anomaly", "source_health", "employment_report"}:
        return None
    cutoff = max(event.get("created_at") or event["received_at"], event["received_at"])
    seed = _observation(dict(event, id=event["observation_id"]))
    if not _admit(seed, cutoff):
        return None
    local, _ = _local(db, event["event_id"], cutoff)
    return explore(seed, local, cutoff=cutoff, budget=4, directory=_directory(db, cutoff),
                   watch_symbols=watch_symbols_at(db, now()))


def run(db, event_id, version, *, cutoff=None, budget=8, terms=(), public=True, fetch=None):
    from . import impact_sources
    historical = cutoff is not None
    cutoff = instant(cutoff or now())
    if cutoff > now():
        raise ValueError("Choose a cutoff at or before the current time.")
    if event_id.startswith("legacy-"):
        seed = impact_legacy.seed(db, event_id[7:], version)
        if instant(seed["eligible_at"]) > cutoff:
            raise ValueError("The event or supporting passage was unavailable at the selected cutoff.")
        trusted = True
    else:
        event = monitor_stream.edition(db, event_id, version)
        if (event.get("created_at") or event["received_at"]) > cutoff:
            raise ValueError("The monitoring event version was created after the cutoff.")
        seed = _observation(dict(id=event["observation_id"], payload=event["payload"], received_at=event["received_at"],
                                 source_id=event["source_id"]))
        trusted = event["source_id"] in monitor_feeds.SOURCES or event["source_id"].startswith("sec:")
    # Check seed, budget and user terms before any network request.
    explore(seed, [], cutoff=cutoff, budget=budget, terms=terms)
    logs, external, keys = [], [], []
    live = public and not historical and trusted and (not is_fixture(db) or fetch is not None)
    if live:
        external, logs, keys = impact_sources.collect(seed, fetch=fetch, budget=budget)
        cutoff = now()
    local, truncated = _local(db, event_id, cutoff)
    saved, saved_keys = _acquisitions(db, event_id, cutoff)
    watch = watch_symbols_at(db, cutoff)
    directory = _directory(db, cutoff) + keys + saved_keys
    report = explore(seed, [*local, *external, *saved], cutoff=cutoff, budget=budget, directory=directory,
                     watch_symbols=watch, terms=terms)
    report.update(event_id=event_id, version=int(version), requests=logs, cost_usd=0, public_lookup=bool(live))
    if watch is None:
        report["gaps"].append("No accepted watchlist snapshot was available at the cutoff.")
    if not live:
        report["gaps"].append("Public lookups were disabled for this run; only locally held materials were eligible.")
    elif not impact_sources.providers.sec_contact():
        report["gaps"].append("SEC full-text filing discovery needs a configured SEC contact. Keyless catalogs were used.")
    if truncated:
        report["gaps"].append("Local search used the newest 600 monitoring items and 400 eligible passages.")
    if not directory:
        report["gaps"].append("No timestamp-eligible SEC directory or usable public issuer identity was available.")
    if any(q["status"] != "ok" for q in logs):
        report["gaps"].append("Some public searches failed; completed requests and local evidence are preserved.")
    report["edition"] = _save(db, report, [d for value in external if (d := _admit(value, cutoff))], keys)
    return report

"""First-party statements and directives with a bounded market-wide scope."""

import hashlib
import json
import re
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import urlsplit
from xml.etree import ElementTree

from . import delivery
from .db import instant

ROUTES = {
    "cisa_news": ("www.cisa.gov", "/news.xml", "CISA News"),
    "openai_news": ("openai.com", "/news/rss.xml", "OpenAI News"),
}
INTERVAL_MINUTES = 15
KIND = "market_cryptography_statement"
PUBLIC_KIND = "market_public_statement"
KINDS = (KIND, PUBLIC_KIND)
_TOPIC = re.compile(
    r"\bcryptograph\w*|\bencryption\b|\bpost[- ]quantum\b|(?<![a-z0-9])(?:PQC|RSA)(?![a-z0-9])|后量子|密码学|加密(?:安全|技术|标准|系统)",
    re.I,
)
_ANNOUNCEMENT = re.compile(
    r"\bjoint (?:statement|advisory|guidance|announcement)\b|"
    r"\b(?:urge[sd]?|advise[sd]?|directs?|requires?)\b.{0,70}\b(?:transition|migrat\w*|adopt\w*)\b", re.I
)
_DIRECTIVE = re.compile(
    r"\bjoint (?:statement|advisory|guidance)\b|"
    r"\b(?:issues?|issued|adopts?|adopted|announces?|announced) (?:an? |new )?"
    r"(?:emergency directive|binding (?:operational )?directive|mandatory (?:standard|order))\b|"
    r"^(?:emergency|binding operational) directive \d", re.I,
)
_BROAD_SCOPE = re.compile(
    r"\b(?:critical infrastructure|all federal (?:civilian |executive )?(?:agencies|departments)|"
    r"industry[- ]wide|cross[- ]sector|nationwide|across (?:all |multiple )?(?:industries|sectors)|"
    r"global supply chains?)\b", re.I,
)
_NONFINAL = re.compile(
    r"\b(?:unconfirmed|rumou?r\w*|draft|forthcoming|speculation|propos(?:al|ed|es)|"
    r"webinar|simulation|tabletop|exercise|workshop|consultation)\b|\b(?:plans? to|seeks? comments?)\b", re.I,
)
_MARKET_GOAL = re.compile(
    r"\b(?:(?:cross[- ]market|market[- ]wide) (?:news|events|actions|statements|announcements)|"
    r"major (?:public|official) (?:events|actions|statements|announcements))\b|"
    r"(?:跨市场|全市场)(?:事件|公告|新闻|声明)|重大(?:政策|公告|声明)", re.I,
)


def requested(objective, kind=KIND):
    return bool(_MARKET_GOAL.search(objective) or (kind == KIND and _TOPIC.search(objective)))


def scope_listing(listings):
    """Select one representative listing from matching share classes."""
    return min(listings, key=lambda i: (i["resolution_status"] != "resolved", i["ticker"] or "", i["id"]), default=None)


def prior_dispatch(conn, plan_id, source_ref, active_ids):
    """A change of the listing used for storage must not duplicate one market edition."""
    for row in conn.execute("""
        SELECT d.state,r.instrument_id FROM calendar_reports current
        JOIN calendar_reports old ON old.provider=current.provider AND old.subject=current.subject
            AND old.signature=current.signature AND old.instrument_id<>current.instrument_id
        JOIN event_versions e ON e.source_ref=old.source_ref
        JOIN goal_relevance r ON r.plan_id=? AND r.event_version_id=e.id
        JOIN goal_dispatch d ON d.decision_id=r.id
        WHERE current.source_ref=? AND d.state IN ('ready','running','awaiting_assistant','complete')
        ORDER BY (d.state='complete') DESC""", (plan_id, source_ref)):
        if row["state"] == "complete" or row["instrument_id"] in active_ids:
            return row["state"]
    return None


def notify_observation(db, event, stamp):
    """Queue recent, verified first-party evidence independently of research availability."""
    since = instant((datetime.fromisoformat(stamp) - timedelta(hours=48)).isoformat())
    if event["occurred_at"] > stamp:
        return
    current = db.execute("""SELECT c.provider,c.subject,c.signature,p.locator FROM calendar_reports c
        JOIN evidence_passages p ON p.id=c.source_ref WHERE c.source_ref=?""", (event["source_ref"],)).fetchone()
    if not current or current["provider"] not in ROUTES:
        return
    latest = db.execute("""SELECT c.signature FROM calendar_reports c
        JOIN evidence_passages p ON p.id=c.source_ref JOIN documents d ON d.id=p.document_id
        WHERE c.provider=? AND c.subject=? AND d.received_at<=? AND p.available_at<=?
        ORDER BY c.document_seq DESC LIMIT 1""", (current["provider"], current["subject"], stamp, stamp)).fetchone()
    if not latest or latest["signature"] != current["signature"]:
        return  # An older watchlist storage anchor may still have its own latest event.
    meta = json.loads(current["locator"])
    group = "statement-" + hashlib.sha256(current["subject"].encode()).hexdigest()
    prior = db.execute("""SELECT id,title,message,report_path FROM delivery_notices WHERE notice_key GLOB ?
        ORDER BY rowid DESC LIMIT 1""", ("monitor:ntfy:" + group + ":*",)).fetchone()
    path = "/events/" + event["id"]
    if (not prior and event["occurred_at"] < since) or (prior and prior["report_path"] == path):
        return
    title = meta["title"][:200]
    message = f'{ROUTES[current["provider"]][2]} · {meta["reported"]}\n{meta["title"]}'
    if meta.get("description"):
        message += "\n" + meta["description"]
    message += ("\nWhy it matters: the statement concerns a shared technology standard or security capability."
                if meta["kind"] == KIND else
                "\nWhy it matters: the publisher describes a formal action affecting multiple operators or sectors.")
    message += " Check the scope, deadlines and named companies in the source before attributing company impact."
    if prior and (prior["title"], prior["message"]) == (title, message):
        return
    if not prior and meta.get("description") and db.execute("""
        SELECT 1 FROM delivery_notices n JOIN event_versions v ON v.id=substr(n.report_path,9)
        JOIN calendar_reports c ON c.source_ref=v.source_ref JOIN evidence_passages p ON p.id=c.source_ref
        WHERE n.notice_key GLOB 'monitor:ntfy:statement-*' AND n.created_at>=? AND n.title=?
          AND c.provider<>? AND c.title=? AND substr(json_extract(p.locator,'$.reported'),1,10)=?
          AND json_extract(p.locator,'$.description')=? LIMIT 1""",
        (since, title, current["provider"], meta["title"], meta["reported"][:10], meta["description"])).fetchone():
        return  # Two publishers reproduced the same dated statement verbatim.
    if prior:
        db.execute("""UPDATE delivery_notices SET state='expired' WHERE id=?
            AND state IN ('pending','failed','uncertain')""", (prior["id"],))
    delivery.enqueue_monitor(db, event_id=group, version=event["commit_seq"], title=title, message=message,
                             report_path=path, at=stamp)


def citation(source):
    meta = json.loads(source["locator"])
    return {"title": meta["title"], "source_url": meta["link"], "published_at": meta["reported"]}


# Trading names tied to the verified registrant, independent of exchange ticker reuse.
ISSUER_ALIASES = {"0001181412": ("SpaceX",), "0002130357": ("Anthropic",)}


def named_listings(listings, text):
    from .mergers import party_key

    terms = " " + party_key(text) + " "
    matches = []
    for listing in listings:
        identified_fund = listing.get("verified_listing") and listing.get("security_type") == "ETF"
        if (listing.get("resolution_status") == "resolved" or identified_fund) and listing.get("company_name"):
            names = (listing["company_name"], *ISSUER_ALIASES.get(listing.get("cik"), ()))
            if any(len(name) >= 4 and " " + name + " " in terms for name in map(party_key, names)):
                matches.append(listing["ticker"])
    return sorted(set(matches))


def _agency_assessment(link, fetch):
    """None denotes an unavailable page. An empty dict denotes a page with no qualifying passage."""
    from .sources_calendar import _Paragraphs

    try:
        body = fetch(ROUTES["cisa_news"][0], urlsplit(link).path, limit=250_000)
        main = re.search(r"<main\b[^>]*>(.*?)</main\s*>", body.decode("utf-8"), re.I | re.S)
        paragraphs = _Paragraphs()
        if main:
            paragraphs.feed(main[1])
    except (ValueError, OSError):
        return None
    if not paragraphs.paragraphs:
        return None
    for paragraph in paragraphs.paragraphs:
        if len(paragraph) <= 1200 and re.search(
            r"\b(?:our (?:current )?assessment|we (?:assess|recommend)|(?:urge|urges) organizations)\b",
            paragraph, re.I,
        ):
            return {"description": paragraph, "article_sha256": hashlib.sha256(body).hexdigest()}
    return {}


def with_assessment(conn, instrument_id, rows, observed, fetch):
    """Retain the agency's qualification when the RSS headline has no summary."""
    result = []
    since = datetime.fromisoformat(observed) - timedelta(days=7)
    remaining = 3
    for locator, text, _, financial in rows:
        meta = json.loads(locator)
        if not meta["description"]:
            assessment = None
            if remaining and datetime.fromisoformat(meta["reported"]) >= since:
                remaining -= 1
                assessment = _agency_assessment(meta["link"], fetch)
            if assessment is None:
                old = conn.execute("""SELECT p.locator FROM calendar_reports c JOIN evidence_passages p
                    ON p.id=c.source_ref WHERE c.instrument_id=? AND c.provider='cisa_news'
                    AND c.subject=? ORDER BY c.document_seq DESC LIMIT 1""", (instrument_id, meta["link"])).fetchone()
                prior = json.loads(old[0]) if old else {}
                if (prior.get("article_sha256") and prior["reported"] == meta["reported"]
                        and prior["title"] == meta["title"]):
                    assessment = {"description": prior["description"], "article_sha256": prior["article_sha256"]}
            meta.update(assessment or {})
            if meta["description"]:
                text = meta["title"] + " " + meta["description"]
        result.append((json.dumps(meta, sort_keys=True), text, observed, financial))
    return result


def rows(provider, raw, received):
    host, _, publisher = ROUTES[provider]
    if len(raw) > 2_000_000 or b"\x00" in raw or re.search(rb"<!\s*(DOCTYPE|ENTITY)\b", raw, re.I):
        raise ValueError("Unsupported public news feed.")
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        raise ValueError("Invalid public news feed XML.") from None
    channel = root.find("channel")
    if (root.tag != "rss" or channel is None or channel.findtext("title") != publisher
            or urlsplit(channel.findtext("link") or "").netloc != host or not channel.findall("item")):
        raise ValueError("Missing or unrecognized public news channel.")
    path = r"/news-events/(?:news|alerts)/[a-z0-9/-]+" if provider == "cisa_news" else r"/index/[a-z0-9-]+/?"
    records = {}
    for item in channel.findall("item")[:100]:
        title = " ".join((item.findtext("title") or "").split())
        description = unescape(re.sub(r"<[^>]+>", " ", item.findtext("description") or ""))
        description = " ".join(description.split())[:800]
        if _NONFINAL.search(title):
            continue
        if _ANNOUNCEMENT.search(title) and _TOPIC.search(title):
            kind = KIND
        elif _DIRECTIVE.search(title) and _BROAD_SCOPE.search(title + " " + description):
            kind = PUBLIC_KIND
        else:
            continue
        url = urlsplit((item.findtext("link") or "").strip())
        if (url.scheme != "https" or url.netloc != host or not re.fullmatch(path, url.path)
                or url.query or url.fragment or len(title) > 512 or len(url.path) > 500):
            continue
        try:
            date = parsedate_to_datetime(item.findtext("pubDate") or "")
            if date.tzinfo is None:
                raise ValueError
            published = instant(date.isoformat())
        except (TypeError, ValueError, OverflowError):
            raise ValueError("A news item needs a valid publication date and offset.") from None
        if published > received:
            continue
        link = f"https://{host}{url.path.rstrip('/')}"
        meta = {
            "subject": link, "link": link, "title": title, "description": description,
            "kind": kind, "state": "occurred", "precision": "instant", "reported": published,
            "start": None, "end": None, "timezone": "UTC", "origin": publisher,
            "relevance": "A formal public statement with market-wide scope. "
                         "Issuer exposure and price effects require separate evidence.",
        }
        row = (json.dumps(meta, sort_keys=True), " ".join(filter(None, (title, description))), received, None)
        if link in records and records[link] != row:
            raise ValueError("Conflicting editions of one statement in the same news feed.")
        records[link] = row
    return list(records.values())

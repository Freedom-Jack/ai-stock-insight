"""Project material, sourced monitoring editions into standing-goal research."""

from datetime import datetime, timedelta
import json
import re

from . import disclosures, evidence, events, goals, market_statements, monitor_observations, providers, universe
from .db import instant, is_fixture, write

ORIGIN = "monitor_public"
EMPLOYMENT = monitor_observations.EMPLOYMENT
PRICE = monitor_observations.PRICE
HALT = "trading_halt"
POLICY = "monetary_policy_release"
ECONOMIC = "economic_data_release"
DISCLOSURE = "material_company_disclosure"
NEWS = "material_company_news"
MARKET_ACTION = "material_market_action"
MARKET_WIDE = (EMPLOYMENT, POLICY, ECONOMIC, MARKET_ACTION)
KINDS = (*MARKET_WIDE, PRICE, HALT, DISCLOSURE, NEWS)

_FEEDS = {
    "bls_employment": ("employment_report", EMPLOYMENT),
    "nasdaq_nvda_chart": ("market_anomaly", PRICE),
    "alpaca-iex": ("market_anomaly", PRICE),
    "nasdaq_halts": ("halt", HALT),
    "fed_monetary": ("macro", POLICY),
    "bea_release": ("macro", ECONOMIC),
    "bls_latest": ("macro", ECONOMIC),
    "cnbc": ("news", NEWS),
    "issuer_news": ("issuer", DISCLOSURE),
    "msft_blog": ("issuer", DISCLOSURE),
}
_MACRO = re.compile(r"monetary|macro|fomc|employment|nonfarm|inflation|\bcpi\b|\bpce\b|\bgdp\b|非农|就业|宏观|美联储|货币政策|通胀", re.I)
_MARKET = re.compile(r"market|price|unusual|material|major|significant|行情|异动|波动|重大|重要|涨跌", re.I)
_COMPANY = re.compile(r"earnings|disclos|filing|guidance|watchlist news|company news|material news|财报|披露|公告|指引|重大新闻", re.I)
_COMPANY_EVENT = re.compile(
    r"\b(?:10-[qk]|8-k|restat\w*|material weakness(?:es)?|internal control(?:s)?|"
    r"(?:quarterly|annual|financial) (?:results|report|filing)|"
    r"(?:rais\w*|cut\w*|withdraw\w*|suspend\w*|lower\w*) (?:\w+ ){0,3}(?:guidance|outlook)|"
    r"files? for bankruptcy|chapter 11)\b", re.I,
)
_MACRO_RELEASE = re.compile(r"\b(?:consumer price index|producer price index|gross domestic product|"
                            r"personal income and outlays|personal consumption expenditures|"
                            r"international trade in goods and services)\b", re.I)
_MATERIAL_8K = {"1.01", "1.02", "1.03", "2.01", "2.02", "2.04", "2.05", "2.06",
                "3.01", "4.01", "4.02", "5.02"}
_REPORT_FORM = re.compile(r"\b10-[QK]\b", re.I)
_LATE_REPORT = re.compile(r"\b(?:delay\w*|late|(?:miss\w*|extend\w*)\b.{0,30}\bdeadline)\b", re.I)
_TRANSACTION = re.compile(r"\b(?:merger|acquisition|takeover|buyout|business combination)\b", re.I)
_MILESTONE = re.compile(r"\b(?:scrap\w*|call(?:s|ed)? off|walk(?:s|ed)? away|end(?:s|ed)?|abandon\w*|"
                        r"terminat\w*|approv\w*|reject\w*|agree[ds]?|sign(?:s|ed)?|complet\w*|block(?:s|ed)?)\b", re.I)
_REGULATORY = re.compile(r"\b(?:export controls?|sales (?:ban|block)|subpoena\w*|antitrust (?:suit|ruling|"
                         r"investigation)|(?:SEC|DOJ|Congress) (?:probe|investigat)\w*|"
                         r"(?:order\w*|requir\w*) to comply with [^.!?]{0,60}gatekeeper rules|"
                         r"designat\w* [^.!?]{0,90}\bgatekeepers?|"
                         r"(?:charged|indicted) (?:with|for|over) [^.!?]{0,80}\b(?:divert\w*|smuggl\w*)\b)\b", re.I)


def _news_clauses(item):
    # A separate company in the market-roundup clause is not a party to the deal.
    clauses = re.split(r"[,;:]\s+|\s+[|–—]\s+", item["title"])
    summary = item.get("summary") or ""
    return [text for text in [*clauses, *re.split(r"(?<=[.!?])\s+", summary)]
            if _COMPANY_EVENT.search(text) or _REGULATORY.search(text)
            or (_TRANSACTION.search(text) and _MILESTONE.search(text))]


def _other_events(item):
    return item.get("form") in ("8-K", "8-K/A") and "8.01" in re.findall(r"\b\d\.\d\d\b", item.get("filing_items") or "")


def repeats_deal_headline(db, plan_id, event, stamp):
    """An ended-talks recap for the same two named parties adds no new filing fact."""
    parties = re.search(r"\b([A-Z][\w.-]*) and ([A-Z][\w.-]*) "
                        r"(?:scrap|end|abandon|call off) (?:their )?(?:merger|takeover|acquisition) talks\b",
                        event["title"])
    if not parties or re.search(r"\b(?:fee|suit|lawsuit|penalty|counterbid|offer)\b|\$\d", event["text"], re.I):
        return False
    since = instant((datetime.fromisoformat(stamp) - timedelta(hours=48)).isoformat())
    filings = db.execute("""SELECT p.text FROM goal_dispatch d JOIN goal_relevance r ON r.id=d.decision_id
        JOIN event_versions v ON v.id=r.event_version_id JOIN evidence_passages p ON p.id=v.source_ref
        WHERE d.plan_id=? AND v.instrument_id=? AND v.kind=? AND p.available_at BETWEEN ? AND ?
        AND d.state IN ('ready','running','awaiting_assistant','complete') AND p.text LIKE 'SEC Item 8.01:%'""",
        (plan_id, event["instrument_id"], DISCLOSURE, since, stamp))
    for row in filings:
        for paragraph in row["text"].split("\n\n"):
            if (all(re.search(r"\b" + re.escape(name) + r"\b", paragraph, re.I) for name in parties.groups())
                    and re.search(r"\b(?:discontinu\w*|terminat\w*|abandon\w*|end(?:ed)?)\b.{0,100}"
                                  r"\b(?:combination|merger|acquisition|talks)\b", paragraph, re.I)):
                return True
    return False


def repeats_filing_delay(db, plan_id, event, stamp):
    """Group repeat coverage for one watched listing without suppressing the primary filing."""
    form = _REPORT_FORM.search(event["title"])
    if not form or not _LATE_REPORT.search(event["title"]):
        return False
    cutoff = instant((datetime.fromisoformat(stamp) - timedelta(hours=48)).isoformat())
    prior = db.execute("""SELECT d.title,p.text FROM goal_dispatch g
        JOIN goal_relevance r ON r.id=g.decision_id JOIN event_versions v ON v.id=r.event_version_id
        JOIN evidence_passages p ON p.id=v.source_ref JOIN documents d ON d.id=p.document_id
        WHERE g.plan_id=? AND v.instrument_id=? AND v.event_id<>? AND v.kind IN (?,?)
          AND r.observed_at>=? AND g.state IN ('ready','running','awaiting_assistant','complete')""",
        (plan_id, event["instrument_id"], event["event_id"], NEWS, DISCLOSURE, cutoff))
    material = r"\b(?:material weakness\w*|restat\w*|internal control\w*|export control\w*|auditor\w*|investigat\w*)\b"
    facts = set(re.findall(material, event["text"].casefold()))
    for row in prior:
        previous_form = _REPORT_FORM.search(row["title"])
        prior_is_delay = _LATE_REPORT.search(row["title"]) or row["text"].startswith("SEC late-filing notice:")
        if (previous_form and previous_form[0].upper() == form[0].upper() and prior_is_delay
                and facts.issubset(re.findall(material, row["text"].casefold()))):
            return True
    return False


def relevant(plan, kind):
    if kind == MARKET_ACTION:
        return bool(_MARKET.search(plan["objective"]) or market_statements.requested(plan["objective"]))
    topic = _MACRO if kind in MARKET_WIDE else _COMPANY if kind in (DISCLOSURE, NEWS) else _MARKET
    return bool(topic.search(plan["objective"]))


def _kind(source, item):
    if source.startswith("sec:"):
        form = item.get("form", "")
        if (item["kind"] != "disclosure" or not item.get("cik") or source != "sec:" + item["cik"]
                or form not in disclosures.FORMS):
            return None
        if form in ("8-K", "8-K/A") and not _other_events(item) and not _MATERIAL_8K.intersection(
                re.findall(r"\d\.\d\d", item.get("filing_items") or "")):
            return None
        return DISCLOSURE
    source_kind, kind = _FEEDS[source]
    if item["kind"] != source_kind:
        return None
    if kind in (DISCLOSURE, NEWS) and not (_COMPANY_EVENT.search(item["title"]) or _news_clauses(item)):
        return None
    if kind == ECONOMIC and not _MACRO_RELEASE.search(item["title"]):
        return None
    if kind == HALT and item.get("status") not in ("halted", "resumed"):
        return None
    return kind


def _targets(listings, item, kind):
    if kind in MARKET_WIDE:
        return [universe.MARKET_SUBJECT]
    verified = [listing for listing in listings if listing["resolution_status"] == "resolved"]
    if kind == NEWS:
        clauses = _news_clauses(item)
        # Keep the previous whole-title rule for filing descriptions split across punctuation.
        if _COMPANY_EVENT.search(item["title"]):
            clauses.append(item["title"])
        names = set()
        for clause in clauses:
            names.update(market_statements.named_listings(verified, clause))
        return [listing["id"] for listing in verified if listing["ticker"] in names]
    if kind == DISCLOSURE:
        matches = [listing for listing in verified if item.get("cik") and listing["cik"] == item["cik"]]
        anchor = market_statements.scope_listing(matches)
        return [anchor["id"]] if anchor else []
    matches = [listing["id"] for listing in verified if listing["ticker"] == item.get("symbol")
               and (not item.get("cik") or listing["cik"] == item["cik"])]
    return matches if len(matches) == 1 else []


def publish(db, plans, stamp, *, read_filing=None):
    cutoff = instant((datetime.fromisoformat(stamp) - timedelta(hours=48)).isoformat())
    placeholders = ",".join("?" for _ in _FEEDS)
    rows = db.execute(f"""SELECT f.event_id,f.version,o.source_id,o.payload,o.received_at,
            json_extract(a.report,'$.scope') AS alert_scope,
            json_extract(a.report,'$.evidence_status') AS evidence_status
        FROM feed_editions f JOIN feed_observations o ON o.id=f.observation_id
        LEFT JOIN qualified_alerts a ON a.event_id=f.event_id AND a.version=f.version
        WHERE f.attention='alert' AND o.received_at BETWEEN ? AND ?
          AND (o.source_id IN ({placeholders}) OR o.source_id GLOB 'sec:*' OR a.alert_id IS NOT NULL)
          AND NOT EXISTS (SELECT 1 FROM feed_editions n WHERE n.event_id=f.event_id AND n.version>f.version)
        ORDER BY o.received_at""", (cutoff, stamp, *_FEEDS)).fetchall()
    if not rows:
        return
    scopes = [(plan, goals.listings(db, plan["scope"])) for plan in plans]
    pending = []
    for row in rows:
        item = json.loads(row["payload"])
        source = row["source_id"]
        if row["alert_scope"] == "market" and item["kind"] in {"news", "technology", "issuer"}:
            kind = MARKET_ACTION
        elif source in _FEEDS or source.startswith("sec:"):
            kind = _kind(source, item)
        elif row["alert_scope"] == "company" and item["kind"] in {"issuer", "news", "technology"}:
            kind = DISCLOSURE if item["kind"] == "issuer" else NEWS
        else:
            continue
        if not kind or not item.get("url"):
            continue
        occurred = (item.get("halt_at") if kind == HALT and item["status"] == "halted"
                    else item.get("event_at")) or item.get("published_at")
        occurred = occurred or (row["received_at"] if kind == EMPLOYMENT else None)
        if not occurred or not (cutoff[:10] <= occurred <= stamp[:10] if len(occurred) == 10 else cutoff <= occurred <= stamp):
            continue
        targets = set()
        for plan, listings in scopes:
            if not relevant(plan, kind) or (not listings and plan["scope"] != "watchlist"):
                continue
            targets.update(_targets(listings, item, kind))
        locator = json.dumps({"monitor_event_id": row["event_id"], "version": row["version"]}, sort_keys=True)
        for target in sorted(targets):
            if not _existing(db, target, locator):
                pending.append((target, locator, row, item, kind, occurred))
    if not pending:
        return
    if any(target == universe.MARKET_SUBJECT for target, *_ in pending):
        universe.ensure_market_subject(db)
    filings = {}
    if read_filing:
        # Network reads occur outside the writer transaction and only for unprojected editions.
        for _, _, _, item, _, _ in pending:
            if _other_events(item) and item["url"] not in filings:
                try:
                    filings[item["url"]] = read_filing(item)
                except (ValueError, providers.SourceError, OSError) as exc:
                    filings[item["url"]] = {"error": str(exc)}
    with write(db) as seq:
        for target, locator, row, item, kind, occurred in pending:
            if _existing(db, target, locator):
                continue
            if db.execute("SELECT 1 FROM feed_editions WHERE event_id=? AND version>?",
                          (row["event_id"], row["version"])).fetchone():
                continue
            filing = filings.get(item["url"], {})
            raw = json.dumps({"edition": json.loads(locator), "observation": item, **({"filing": filing} if filing else {})},
                             sort_keys=True).encode()
            received = filing.get("received_at", row["received_at"])
            text = item.get("summary") or item["title"]
            title = item["title"]
            if _other_events(item):
                title = f"SEC {item['form']} Item 8.01 · {item['external_id']}"
                text = ("SEC Item 8.01: " + "\n\n".join(filing["passages"]) if filing.get("passages") else
                        f"SEC submissions index: {title}. Verify the linked primary filing before reporting a change.")
            if kind == NEWS:
                text = "Media report requiring original-source verification: " + item["title"]
                if item.get("summary"):
                    text += "\n" + item["summary"]
            if item.get("form") in disclosures.LATE_FORMS:
                text = "SEC late-filing notice: " + text
            if kind == HALT:
                text += f" · Nasdaq Trader, {occurred}. Halt reason code: {item.get('reason_code') or 'unavailable'}."
            precision = "day" if len(occurred) == 10 else "instant"
            doc = evidence._save(
                db, seq, target, ORIGIN, item["url"], title, evidence._stage(db, "projection", raw),
                [(locator, text, received, None)], received,
                published=item.get("published_at"), precision=precision, retention="projection", fixture=is_fixture(db),
            )
            ref = db.execute("SELECT id FROM evidence_passages WHERE document_id=? AND locator=?",
                             (doc, locator)).fetchone()[0]
            previous = db.execute("""SELECT v.id FROM event_versions v JOIN evidence_passages p ON p.id=v.source_ref
                JOIN documents d ON d.id=p.document_id
                WHERE v.instrument_id=? AND d.origin=?
                AND CASE WHEN json_valid(p.locator) THEN json_extract(p.locator,'$.monitor_event_id') END=?
                AND NOT EXISTS (SELECT 1 FROM event_versions n WHERE n.supersedes=v.id)
                ORDER BY v.commit_seq DESC LIMIT 1""", (target, ORIGIN, row["event_id"])).fetchone()
            events.append_event(db, target, kind=kind, state="occurred", source_ref=ref,
                                occurred_at=occurred, precision=precision,
                                supersedes=previous[0] if previous else None, _commit_seq=seq)


def _existing(db, target, locator):
    return db.execute("""SELECT 1 FROM documents d JOIN evidence_passages p ON p.document_id=d.id
        WHERE d.instrument_id=? AND d.origin=? AND p.locator=?""", (target, ORIGIN, locator)).fetchone()


def already_dispatched(db, plan_id, source_ref):
    """A changing watchlist anchor must not notify twice for one market edition."""
    return db.execute("""SELECT 1 FROM evidence_passages current
        JOIN evidence_passages p ON p.locator=current.locator AND p.id<>current.id
        JOIN event_versions v ON v.source_ref=p.id
        JOIN goal_relevance r ON r.event_version_id=v.id
        JOIN goal_dispatch d ON d.decision_id=r.id
        WHERE current.id=? AND r.plan_id=? AND d.state IN ('ready','running','awaiting_assistant','complete')""",
        (source_ref, plan_id)).fetchone()

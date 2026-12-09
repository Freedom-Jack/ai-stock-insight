"""Frozen first reports and their durable, research-independent MCP delivery queue."""

import hashlib
import http.client
import json
import re
from urllib.parse import urlsplit
from html.parser import HTMLParser

from . import market_statements, monitor_research
from .db import now, write

EVENT = "alert.qualified"
SCHEMA = """
CREATE TABLE alert_subscriptions(id TEXT PRIMARY KEY,destination BLOB NOT NULL,expires TEXT NOT NULL,verified_at TEXT NOT NULL);
CREATE TABLE qualified_alerts(alert_id TEXT PRIMARY KEY,event_id TEXT NOT NULL,version INTEGER NOT NULL,
    story TEXT NOT NULL,created_at TEXT NOT NULL,report TEXT NOT NULL,UNIQUE(event_id,version));
CREATE INDEX qualified_story ON qualified_alerts(story,created_at);
CREATE TABLE alert_callbacks(alert_id TEXT NOT NULL REFERENCES qualified_alerts,sub_id TEXT NOT NULL REFERENCES alert_subscriptions,
    state TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,next_at TEXT NOT NULL,accepted_at TEXT,
    PRIMARY KEY(alert_id,sub_id));
CREATE INDEX alert_callback_due ON alert_callbacks(state,next_at);
ALTER TABLE feed_state ADD COLUMN newest_source_at TEXT;
CREATE TABLE feed_coverage_gaps(source_id TEXT NOT NULL,from_at TEXT NOT NULL,to_at TEXT NOT NULL,
    detail TEXT NOT NULL,PRIMARY KEY(source_id,from_at,to_at));
"""
RECEIPTS = """
CREATE TABLE alert_observed_receipts(alert_id TEXT NOT NULL REFERENCES qualified_alerts,
    surface TEXT NOT NULL CHECK(surface IN ('main_dot','phone_lock_screen','scheduled_run')),
    observed_at TEXT NOT NULL,reference TEXT NOT NULL,PRIMARY KEY(alert_id,surface));
"""
WITNESSES = """
CREATE TABLE alert_witnesses(event_id TEXT PRIMARY KEY,alert_id TEXT NOT NULL REFERENCES qualified_alerts);
CREATE TABLE alert_shared_facts(digest TEXT PRIMARY KEY,alert_id TEXT NOT NULL REFERENCES qualified_alerts);
INSERT INTO alert_witnesses SELECT event_id,alert_id FROM qualified_alerts a
WHERE NOT EXISTS(SELECT 1 FROM qualified_alerts n WHERE n.event_id=a.event_id AND n.version>a.version);
"""
ACTION = re.compile(r"\b(?:imposes?|imposed|adopts?|adopted|approves?|approved|blocks?|blocked|"
                    r"designates?|designated|orders?|ordered|bans?|banned|suspends?|suspended|"
                    r"halts?|halted|shuts? down|shut down|closes?|closed|disrupts?|disrupted|"
                    r"cuts? off|restricts?|restricted|restricting|bars?|barred|barring|lifts?|lifted|withdraws?|withdrew)\b", re.I)
SCOPE = re.compile(r"\b(?:export (?:controls?|licen[cs]es?|restrictions?)|tariffs?|sanctions?|imports?|"
                   r"gatekeepers?|antitrust|digital markets act|cross[- ]border trade|oil exports?|"
                   r"supply chains?|chip (?:production|supply)|shipping lanes?|strait of \w+|"
                   r"national grid|nationwide|industry[- ]wide|across (?:the )?(?:industry|sector)|"
                   r"global (?:supply|production|shipments?))\b", re.I)
TECHNOLOGY_POLICY = re.compile(r"\b(?:cryptograph\w*|encryption)\b", re.I)
DEPLOYED_TECHNOLOGY = re.compile(r"\b(?:usage policy|use of (?:its |the )?\w* ?models|"
                                 r"widely used|real[- ]world systems|critical infrastructure)\b", re.I)
TENTATIVE = re.compile(r"\b(?:may|might|could|if|rumou?r\w*|plans? to|expected to|considers?|"
                       r"proposal|proposes?|calls? for|denies?|did not|does not|will not)\b", re.I)
REVISION = re.compile(r"\b(?:correction|corrected|retract\w*|withdrawn|rescinded|revised|reversal)\b", re.I)
MEDIA_HOSTS = {"www.cnbc.com","www.theregister.com","www.reuters.com","apnews.com","www.bbc.com","www.bbc.co.uk"}
INFRASTRUCTURE = re.compile(r"\b(?:data[- ]cent(?:er|re)(?:s| cooling)?|AI cooling|semiconductor fabrication|"
                            r"electri(?:c|city) grids?|power grids?|freight rail|telecom(?:munications)? networks?)\b", re.I)
DEAL_WORDS = re.compile(r"\b(?:acquir(?:e|es|ing)|acquisition|buyout|takeover|buy|purchase)\b", re.I)
BILLION_DOLLARS = re.compile(r"(?:US\s*)?\$\s*(\d+(?:\.\d+)?)\s*(?:billion|bn)\b", re.I)
PARTY = r"[A-Z][\w&'.-]*(?: [A-Z][\w&'.-]*){0,4}"
AGREEMENT = re.compile(rf"\b(?P<buyer>{PARTY})\s+(?i:(?:(?:said|announced)\s+"
                       r"(?:(?:on )?(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|today|yesterday)\s+)?"
                       r"(?:that\s+)?(?:it|they)\s+(?:will|agreed to|has agreed to)|(?:has |have )?agreed to|signed a definitive agreement to)"
                       r"\s+(?:buy|acquire))\s+(?P<target>[^;!?]{2,150}?)\s+(?i:for)\s+"
                       r"(?i:(?:around|about|approximately|roughly)\s+)?(?P<price>(?:US\s*)?\$\s*\d+(?:\.\d+)?\s*(?i:billion|bn))\b")


def acquisition_lead(item):
    text = item["title"] + " " + (item.get("summary") or "")
    return bool(DEAL_WORDS.search(text) and BILLION_DOLLARS.search(text) and INFRASTRUCTURE.search(text))


def infrastructure_agreement(paragraphs):
    """Require a priced, attributed agreement in the original lead and an infrastructure market it affects."""
    for paragraph in [p for p in paragraphs if len(p.split()) >= 8][:6]:
        if TENTATIVE.search(paragraph) or re.search(r"\b(?:in talks|last year|years ago|not agreed)\b", paragraph, re.I):
            continue
        agreement = AGREEMENT.search(paragraph)
        sector = INFRASTRUCTURE.search(paragraph)
        if not agreement or not sector:
            continue
        target = re.search(rf"\b({PARTY})$", agreement["target"].strip())
        amount = BILLION_DOLLARS.fullmatch(agreement["price"])
        if target and amount and float(amount[1]) >= 1:
            return dict(buyer=agreement["buyer"], target=target[1], price=amount[1], sector=sector[0].lower())


class ArticleMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}
        self.paragraphs = []
        self.pieces = None
        self.documents = []
        self.json_ld = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "p":
            self.pieces = []
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.json_ld = []
        if tag == "a":
            link = attrs.get("href") or ""
            if re.fullmatch(r"https://www\.justice\.gov/(?:opa/pr/[\w-]+|sites/default/files/[\w./-]+\.pdf)", link):
                self.documents.append(link)
        if tag == "meta":
            key = attrs.get("property") or attrs.get("name")
            if key in {"og:title","og:description","description","article:published_time","og:url"} and attrs.get("content"):
                self.fields[key] = " ".join(attrs["content"].split())[:2400]

    def handle_data(self, data):
        if self.pieces is not None:
            self.pieces.append(data)
        if self.json_ld is not None:
            self.json_ld.append(data)

    def handle_endtag(self, tag):
        if tag == "p" and self.pieces is not None:
            self.paragraphs.append(" ".join("".join(self.pieces).split()))
            self.pieces = None
        if tag == "script" and self.json_ld is not None:
            try:
                document = json.loads("".join(self.json_ld))
                records = document if isinstance(document, list) else [document]
                for record in records:
                    if isinstance(record, dict) and "NewsArticle" in str(record.get("@type")):
                        if isinstance(record.get("datePublished"), str):
                            self.fields.setdefault("article:published_time", record["datePublished"])
            except ValueError:
                pass
            self.json_ld = None


def charge_identity(title, paragraphs):
    """Only join reports of the same charge when the party and conduct are identifiable."""
    if not re.search(r"\b(?:charged|indicted|indictment)\b", title, re.I):
        return
    facts = " ".join([title, *paragraphs[:24]])
    if not re.search(r"\b(?:divert\w*|smuggl\w*|export control\w*)\b", facts, re.I):
        return
    country = re.search(r"\b(?:divert\w*|smuggl\w*|ship\w*)\b[^.!?]{0,120}\b(?:to|into)\s+(China|Russia|Iran|North Korea)\b", facts, re.I)
    if not country:
        return
    word = r"[A-Z][a-z][A-Za-z'-]*"
    defendants = set()
    # Later paragraphs often identify co-defendants or discuss other proceedings.
    # Only use an unambiguous named person in the lead and require the body to
    # refer to that person again in its account of the charge.
    lead = [p for p in paragraphs if len(p.split()) >= 8][:6]
    for paragraph in lead:
        for match in re.finditer(rf'\b({word})\s+["“]{word}["”]\s+({word})\b', paragraph):
            defendants.add(" ".join(match.groups()).casefold())
        for match in re.finditer(rf"\b({word})\s+({word})\s+(?:was|has been|is)\s+(?:charged|indicted)\b", paragraph):
            defendants.add(" ".join(match.groups()).casefold())
    if len(defendants) == 1:
        defendant = defendants.pop()
        surname = defendant.split()[-1]
        if len(re.findall(r"\b" + re.escape(surname) + r"\b", facts, re.I)) > 1:
            return "export charge|" + defendant + "|" + country[1].casefold()


def verify_article(item):
    """Look only at the named publisher's own article, outside the SQLite transaction."""
    from . import providers
    from .db import instant
    url = urlsplit(item["url"])
    if url.scheme != "https" or url.netloc not in MEDIA_HOSTS:
        return item
    try:
        from .providers import _fetch
        raw = _fetch(url.netloc,url.path + ("?"+url.query if url.query else ""),limit=3_000_000)
        parser = ArticleMetadata()
        parser.feed(raw.decode("utf-8","replace"))
        fields = parser.fields
        if "og:url" in fields and urlsplit(fields["og:url"]).path.rstrip("/") != url.path.rstrip("/"):
            return item
        title = fields.get("og:title")
        if not title:
            return item
        published = item.get("published_at")
        if fields.get("article:published_time"):
            published = instant(fields["article:published_time"])
        checked = dict(item,title=title[:640],summary=fields.get("og:description") or fields.get("description") or item.get("summary"),
                       published_at=published, original_checked=True)
        identity = charge_identity(title, parser.paragraphs)
        if identity:
            checked["reported_action"] = identity
            checked["cited_documents"] = list(dict.fromkeys(parser.documents))[:4]
        if acquisition_lead(checked) and not TENTATIVE.search(title):
            deal = infrastructure_agreement(parser.paragraphs)
            if deal:
                checked["infrastructure_agreement"] = deal
                checked["reported_action"] = "acquisition agreement|" + "|".join(
                    str(deal[key]).casefold() for key in ("buyer", "target", "price"))
                checked["summary"] = (f"{deal['buyer']} agreed to acquire {deal['target']} for approximately "
                                      f"${deal['price']} billion. The transaction concerns the {deal['sector']} market.")
        if item.get("published_at") and item["published_at"] != published:
            checked["feed_published_at"] = item["published_at"]
        return checked
    except (OSError,ValueError,providers.SourceError):
        return item


def broad_action(item):
    # The action and its breadth must be supported by the same published sentence.
    if TENTATIVE.search(item["title"]):
        return False
    if item.get("original_checked") and item.get("infrastructure_agreement"):
        return True
    sentences = [item["title"], *re.split(r"(?<=[.!?])\s+", item.get("summary") or "")]
    for sentence in sentences:
        if TENTATIVE.search(sentence) or not ACTION.search(sentence):
            continue
        if SCOPE.search(sentence):
            return True
        if TECHNOLOGY_POLICY.search(sentence) and DEPLOYED_TECHNOLOGY.search(" ".join(sentences)):
            return True
    return False


def local_news(items, scope):
    """Scan the full public batch once. Persist only locally relevant or broad leads."""
    terms = set()
    for r in scope:
        if not (r.get("verified_listing") or r.get("resolution_status") == "resolved") or r.get("identity_conflict"):
            continue
        names = [r.get("company_name") or "", *market_statements.ISSUER_ALIASES.get(r.get("cik"),())]
        for name in names:
            name = re.split(r"[,/]|\s+(?:Inc\.?|Corp(?:oration)?\.?|Plc|Ltd\.?|Co\.?)\b",name,flags=re.I)[0].strip()
            if len(name) >= 4:
                terms.add(re.escape(name))
        if r.get("symbol"):
            terms.add(r"\$" + re.escape(r["symbol"]))
    names = re.compile(r"(?<!\w)(?:"+"|".join(sorted(terms))+r")(?!\w)",re.I) if terms else None
    return [item for item in items if broad_action(item) or acquisition_lead(item) or REVISION.search(item["title"])
            or (names and names.search(item["title"]))]


def assess(source, item, scope):
    """The first report describes the facts supported by this particular source."""
    if not item.get("url") or item.get("article_permalink") is False:
        return
    kind = item["kind"]
    if kind in {"source_health","calendar"}:
        return
    text = item["title"] + " " + (item.get("summary") or "")
    verified = [r for r in scope if not r.get("identity_conflict") and
                (r.get("resolution_status") == "resolved" or
                 (r.get("verified_listing") and r.get("security_type") == "ETF"))]
    named = market_statements.named_listings(verified, text)
    direct = sorted({r["ticker"] for r in verified if item.get("cik") and r.get("cik") == item["cik"]})
    matched = direct or named
    evidence = "primary"
    if kind == "delivery_test" and source == "delivery_test":
        return "Explicit delivery test.", [], "test"
    if source.startswith("sec:") and direct and monitor_research._kind(source, item):
        if monitor_research._other_events(item) and not item.get("filing_passages"):
            return
        why = "A watched issuer disclosed " + (item.get("filing_items") or item.get("form") or "a report") + " in EDGAR."
        if "5.02" in (item.get("filing_items") or ""):
            why = "Item 5.02 concerns directors, officers or compensation. The filed terms determine whose responsibilities or incentives change."
    elif source in {"bls_employment","fed_monetary","bea_release","bls_latest"} and monitor_research._kind(source,item):
        why = ("The official release changes the evidence for employment, growth, inflation or monetary policy. "
               "A price response or surprise requires a separate market comparison.")
    elif kind in {"market_anomaly","halt"} and (direct or any(
            r.get("verified_listing") and r["symbol"] == item.get("symbol") for r in scope)):
        matched = [item["symbol"]]
        why = "The observed move or trading interruption changes trading conditions for the named security."
    elif source in {"issuer_news","msft_blog","amd_ir_news","anthropic_ir","anthropic_news"} and direct and (
            monitor_research._news_clauses(item) or broad_action(item)):
        why = "The issuer announced a change to its reporting, outlook, transaction or regulatory position."
    elif source in market_statements.ROUTES and kind in market_statements.KINDS:
        why = "The issuing organization announced an action affecting a shared technology standard or multiple operators."
    elif source in {"eu_commission","cnbc","register","gdelt","hacker_news"}:
        host = (urlsplit(item["url"]).hostname or "").lower()
        if source == "eu_commission" and host != "ec.europa.eu":
            return
        clauses = monitor_research._news_clauses(item)
        involved = set().union(*(market_statements.named_listings(verified,c) for c in clauses))
        if not broad_action(item) and not involved:
            return
        if source != "eu_commission":
            # Indexing and syndication are not additional independent witnesses.
            originals = ("cnbc.com","theregister.com","apnews.com","reuters.com","bbc.co.uk","bbc.com")
            if not any(host == h or host.endswith("." + h) for h in originals):
                return
            if source in {"gdelt","hacker_news"} and not item.get("original_checked"):
                return
            evidence = "publisher_report"
        if deal := item.get("infrastructure_agreement"):
            why = (f"The agreement would put {deal['target']} under {deal['buyer']}'s control, "
                   f"changing who owns a supplier in the {deal['sector']} market if the deal closes.")
        else:
            why = ("The action can change market access, compliance costs or supply for operators covered by it."
                   if broad_action(item) else "The reported development could change the named issuer's financial or regulatory position.")
    else:
        return
    return why, matched, evidence


def verified_items(db,source,items,scope,stamp):
    from . import filing_passages
    from .monitor_stream import _shift
    if source.id=="gdelt":
        items=local_news(items,scope)
    result=[]
    for item in items:
        published=item.get("updated_at") or item.get("published_at") or item.get("indexed_at")
        if not published or published < _shift(stamp,-48*3600)[:len(published)] or published>stamp:
            result.append(item)
            continue
        sections = set()
        if source.id.startswith("sec:") and item.get("form") in ("8-K", "8-K/A"):
            sections = set(re.findall(r"\b\d\.\d\d\b", item.get("filing_items") or "")) & (monitor_research._MATERIAL_8K | {"8.01"})
        if ((source.id in {"gdelt","cnbc","register","hacker_news"} and
             (broad_action(item) or acquisition_lead(item) or monitor_research._news_clauses(item)))
            or sections):
            prior=db.execute("""SELECT payload FROM feed_observations WHERE source_id=? AND external_id=?
                             ORDER BY id DESC LIMIT 1""",(source.id,item["external_id"])).fetchone()
            old=json.loads(prior[0]) if prior else {}
            if (old.get("feed_title") == item["title"] and old.get("feed_summary") == item.get("summary")
                    and old.get("updated_at") == item.get("updated_at")):
                item=old
            else:
                original=item
                if source.id.startswith("sec:"):
                    try:
                        filing=filing_passages.read_items(item, sections)
                        if filing["passages"]:
                            item=dict(item,summary="\n".join(filing["passages"])[:2400],filing_passages=True)
                    except (OSError,ValueError):
                        pass
                else:
                    item=verify_article(item)
                if item is not original:
                    item=dict(item,feed_title=original["title"],feed_summary=original.get("summary"))
        result.append(item)
    return result


def enqueue_test(db, reference):
    from . import monitor_stream
    if not re.fullmatch(r"[A-Za-z0-9-]{1,64}",reference):
        raise ValueError("Use an alphanumeric test reference.")
    stamp = now()
    item = {"kind":"delivery_test","external_id":reference,"title":"【投递测试】Stock Insight "+reference,
            "summary":"这是一条主 Dot 和手机锁屏投递测试，请单独显示此提醒的 alert_id。",
            "url":"https://developers.openai.com/plugins/build/mcp-events"}
    with write(db):
        monitor_stream.record(db,"delivery_test",item,received_at=stamp,reason="Operator-requested delivery test.",
                              qualification=assess("delivery_test",item,[]))
        return db.execute("""SELECT a.alert_id FROM qualified_alerts a JOIN feed_observations o USING(event_id)
                          WHERE o.source_id='delivery_test' AND o.external_id=?""",(reference,)).fetchone()[0]


def queue(db, source, event, version, item, stamp, decision):
    why, names, evidence = decision
    headline = " ".join(re.findall(r"\w+", item["title"].casefold()))
    facts = item["title"] + " " + (item.get("summary") or "")
    form = re.search(r"\b10-[KQ]\b",facts,re.I)
    if form and names and (item.get("form","").startswith("NT ") or monitor_research._LATE_REPORT.search(facts)):
        headline = "late " + form[0].upper() + " " + ",".join(sorted(names))
    if "gatekeeper" in facts.casefold() and re.search(r"digital markets act|gatekeeper rules",facts,re.I):
        parties = [n for n in ("Amazon","Microsoft","Google","Apple","Meta","ByteDance") if re.search(r"\b"+n+r"\b",facts,re.I)]
        if parties and re.search(r"designat\w*|must comply|orders? .{0,100}to comply",facts,re.I):
            headline = "DMA designation " + ",".join(parties)
    date = (item.get("published_at") or item.get("indexed_at") or stamp)[:10]
    if item.get("reported_action"):
        headline = item["reported_action"]
    # Filing indices often have only the form and accession. Time series carry
    # their own observation period. Neither should collapse to a generic title.
    # The signed stage, parties and transaction price survive syndication across UTC midnight.
    story_text = headline if item.get("infrastructure_agreement") else date + "|" + headline
    story = hashlib.sha256(story_text.encode()).hexdigest()
    # Different editors can headline the same dispatch differently. Only use a
    # substantial identical factual summary, bounded to the same publisher day.
    summary = " ".join(re.findall(r"\w+", (item.get("summary") or "").casefold()))
    fact = None
    if item.get("reported_action"):
        fact = story
    elif 12 <= len(summary.split()) <= 320 and (ACTION.search(summary) or monitor_research._news_clauses(item)):
        fact = hashlib.sha256((date + "|" + summary).encode()).hexdigest()
    prior = db.execute("""SELECT * FROM qualified_alerts WHERE alert_id=(
        SELECT alert_id FROM alert_witnesses WHERE event_id=?)""", (event,)).fetchone()
    if prior is None:
        prior = db.execute("""SELECT * FROM qualified_alerts WHERE story=? OR alert_id=(
            SELECT alert_id FROM alert_shared_facts WHERE digest=?) ORDER BY rowid DESC LIMIT 1""",
            (story, fact)).fetchone()
    if prior:
        old = json.loads(prior["report"])
        confirmation = old["evidence_status"] == "publisher_report" and evidence == "primary"
        if prior["event_id"] != event and not confirmation and not REVISION.search(item["title"]):
            db.execute("INSERT OR REPLACE INTO alert_witnesses VALUES(?,?)", (event, prior["alert_id"]))
            if fact:
                db.execute("INSERT OR REPLACE INTO alert_shared_facts VALUES(?,?)", (fact, prior["alert_id"]))
            return
        if (not confirmation and not REVISION.search(item["title"]) and item["title"] == old["headline"]
                and (item.get("summary") or "") == old["detail"]):
            return
    ident = f"alert_{event}.{version}"
    affected = list(names)
    if deal := item.get("infrastructure_agreement"):
        affected += [deal["buyer"], deal["target"], f"Customers and competing suppliers in the {deal['sector']} market"]
    elif re.search(r"\b(?:tariffs?|import dut(?:y|ies))\b",facts,re.I):
        why = "The duty changes the landed cost of the goods covered by the decision."
        affected += ["Importers of the covered goods and their customers"]
    elif re.search(r"digital markets act|gatekeeper rules",facts,re.I):
        why = "Designation imposes compliance obligations on the services named in the decision."
        affected += ["The designated services and businesses that rely on them"]
    elif broad_action(item) and TECHNOLOGY_POLICY.search(facts):
        why = "The announced restriction changes how affected customers may use the technology."
        affected += ["Users and providers covered by the policy"]
    elif re.search(r"employment situation|nonfarm payrolls",facts,re.I):
        why = "The release changes the measured pace of hiring and informs assessments of demand and monetary policy."
        affected += ["Employers and rate-sensitive sectors"]
    elif re.search(r"quarterly.{0,30}(?:filing|report)|10-[qk]",facts,re.I) and item.get("form","").startswith("NT "):
        why = "The late-filing notice changes when investors can verify the issuer's results."
    elif monitor_research._TRANSACTION.search(facts) and monitor_research._MILESTONE.search(facts):
        why = "The transaction milestone changes the likelihood or terms of a combination for its parties."
    uncertainty = "Company-specific financial effects have not been established."
    if evidence == "publisher_report":
        uncertainty = "The publisher reports this development. Primary confirmation and financial impact remain open."
    elif source.startswith("sec:") and item.get("form") in ("8-K", "8-K/A") and not item.get("filing_passages"):
        uncertainty = "EDGAR confirms the filing and item numbers. The underlying terms have not been verified from the filed document."
    report = dict(alert_id=ident, previous_alert_id=prior["alert_id"] if prior else None,
        headline=item["title"], detail=item.get("summary") or "", why_it_matters=why, named_watchlist=names,
        scope=("test" if evidence == "test" else "market" if source in {
            "bls_employment","fed_monetary","bea_release","bls_latest",*market_statements.ROUTES
        } or broad_action(item) else "company"),
        affected=affected or ["Operators covered by the cited action or release"], evidence_status=evidence,
        uncertainty=uncertainty,
        source=source, source_url=item["url"], cited_documents=item.get("cited_documents", []),
        original_article_checked=bool(item.get("original_checked")),
        feed_published_at=item.get("feed_published_at"), published_at=item.get("published_at"),
        indexed_at=item.get("indexed_at"), observed_at=stamp)
    db.execute("INSERT INTO qualified_alerts VALUES(?,?,?,?,?,?)",
               (ident,event,version,story,stamp,json.dumps(report,ensure_ascii=False)))
    if prior:
        db.execute("UPDATE alert_witnesses SET alert_id=? WHERE alert_id=?", (ident, prior["alert_id"]))
        db.execute("UPDATE alert_shared_facts SET alert_id=? WHERE alert_id=?", (ident, prior["alert_id"]))
    db.execute("INSERT OR REPLACE INTO alert_witnesses VALUES(?,?)", (event, ident))
    if fact:
        db.execute("INSERT OR REPLACE INTO alert_shared_facts VALUES(?,?)", (fact, ident))


def get_alert(db, alert_id):
    row = db.execute("SELECT report FROM qualified_alerts WHERE alert_id=?", (alert_id,)).fetchone()
    if not row:
        raise ValueError("Unknown alert ID.")
    return json.loads(row[0])


def record_receipt(db, alert_id, surface, reference, *, outcome="observed"):
    """Operator observation from a separate surface. No callback can generate this receipt."""
    if outcome not in ("observed", "not_received") or not reference.strip() or len(reference)>800:
        raise ValueError("Supply the observed message or run reference.")
    with write(db):
        db.execute("""INSERT INTO alert_observed_receipts(alert_id,surface,observed_at,reference,outcome) VALUES(?,?,?,?,?)
            ON CONFLICT(alert_id,surface) DO UPDATE SET observed_at=excluded.observed_at,reference=excluded.reference,
            outcome=excluded.outcome WHERE alert_observed_receipts.outcome='not_received' AND excluded.outcome='observed'""",
            (alert_id,surface,now(),reference,outcome))


def tick(db):
    from . import assistant_events as transport
    stamp = now()
    if not db.execute("""SELECT 1 FROM alert_subscriptions s CROSS JOIN assistant_profile p
            JOIN qualified_alerts a LEFT JOIN alert_callbacks e ON e.sub_id=s.id AND e.alert_id=a.alert_id
            WHERE p.enabled AND s.expires>? AND ((e.state IN ('pending','sending') AND e.next_at<=?) OR
            (e.alert_id IS NULL AND NOT EXISTS(SELECT 1 FROM alert_callbacks done
            WHERE done.alert_id=a.alert_id AND done.state='accepted'))) LIMIT 1""",(stamp,stamp)).fetchone():
        return
    with write(db):
        db.execute("""INSERT OR IGNORE INTO alert_callbacks(alert_id,sub_id,state,next_at)
            SELECT a.alert_id,s.id,'pending',a.created_at FROM qualified_alerts a CROSS JOIN alert_subscriptions s
            WHERE s.expires>? AND NOT EXISTS(SELECT 1 FROM alert_callbacks done
                WHERE done.alert_id=a.alert_id AND done.state='accepted')""",(stamp,))
        row = db.execute("""SELECT e.*,s.destination,a.created_at FROM alert_callbacks e
            JOIN alert_subscriptions s ON s.id=e.sub_id JOIN qualified_alerts a USING(alert_id)
            WHERE s.expires>? AND e.next_at<=? AND e.state IN ('pending','sending')
            ORDER BY e.next_at,a.rowid LIMIT 1""",(stamp,stamp)).fetchone()
        if not row:
            return
        key = row["alert_id"], row["sub_id"]
        db.execute("UPDATE alert_callbacks SET state='sending',next_at=?,attempts=attempts+1 WHERE alert_id=? AND sub_id=?",
                   (transport._after(60),*key))
    ident, sub = key
    state = "accepted"
    try:
        transport.send(row["destination"],sub,ident,EVENT,row["created_at"],{"alert_id":ident})
    except (ValueError,OSError,http.client.HTTPException) as exc:
        code = getattr(exc,"status",None)
        state = "retired" if code == 410 else "failed" if code == 413 else "pending"
    with write(db):
        if state == "retired" and not db.execute("""UPDATE alert_subscriptions SET expires=?,destination=x''
                WHERE id=? AND destination=?""",(now(),sub,row["destination"])).rowcount:
            state = "pending"
        db.execute("""UPDATE alert_callbacks SET state=?,accepted_at=?,next_at=? WHERE alert_id=? AND sub_id=?
                AND state='sending' AND attempts=?""",(state,now() if state=="accepted" else None,
                transport._after(min(3600,30 * 2**min(7,row["attempts"]))),*key,row["attempts"]+1))
    return ident

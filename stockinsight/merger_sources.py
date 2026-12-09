"""Discover CMA merger cases in a shared public catalogue and AMD releases at the issuer."""

import json
import re
import time
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from . import cma_announcements, disclosures, evidence, issuer_news, mergers, providers, universe
from .db import instant, now, uid, write


CMA = "www.gov.uk"
AMD = "ir.amd.com"
AMD_CIK = "0000002488"
RSS = "/news-events/press-releases/rss"
PAGE_SIZE = 500
CASE_PATH = re.compile(r"/cma-cases/(?=[a-z0-9-]*[a-z0-9])[a-z0-9-]{1,240}\Z")
AMD_PATH = re.compile(r"/news-events/press-releases/detail/[0-9]+/[a-z0-9-]+/?\Z")
ORG = "/government/organisations/competition-and-markets-authority"
LABELS = {"cma_cases":"UK CMA merger case catalogue", "amd_ir":"AMD Investor Relations releases and acquisition archive"}
SCHEMA = """
CREATE TABLE cma_catalog_runs(
    id TEXT PRIMARY KEY, started_at TEXT NOT NULL, next_offset INTEGER NOT NULL DEFAULT 0,
    total INTEGER, completed_at TEXT, invalid INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE cma_catalog_entries(
    run TEXT NOT NULL REFERENCES cma_catalog_runs ON DELETE CASCADE, path TEXT NOT NULL, title TEXT NOT NULL,
    description TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(run,path)
);
CREATE TABLE merger_source_versions(
    listing TEXT NOT NULL REFERENCES instruments, route TEXT NOT NULL, path TEXT NOT NULL,
    publisher_version TEXT NOT NULL, document_id TEXT REFERENCES documents, PRIMARY KEY(listing,route,path)
);
"""


def _later(stamp, minutes):
    return instant((datetime.fromisoformat(stamp)+timedelta(minutes=minutes)).isoformat())


def _publisher(host):
    started = time.monotonic()
    last = None
    def fetch(path):
        nonlocal last
        if time.monotonic()-started>35:
            raise providers.SourceError("partial","Publisher check time budget reached. The next check resumes retained progress.",_later(now(),1))
        if last is not None:
            time.sleep(max(0,1-(time.monotonic()-last)))
        last = time.monotonic()
        return providers._fetch(host,path,limit=evidence.MAX_DOCUMENT_BYTES)
    return fetch


def _catalog(db, fetch, stamp):
    old = db.execute("""SELECT id,completed_at FROM cma_catalog_runs WHERE completed_at IS NOT NULL
                        ORDER BY completed_at DESC LIMIT 1""").fetchone()
    if old and _later(old["completed_at"],10)>stamp:
        return old["id"]
    with write(db):
        run = db.execute("SELECT * FROM cma_catalog_runs WHERE completed_at IS NULL AND invalid=0 LIMIT 1").fetchone()
        if not run:
            key = uid("catalog")
            db.execute("INSERT INTO cma_catalog_runs(id,started_at) VALUES(?,?)",(key,stamp))
            run = db.execute("SELECT * FROM cma_catalog_runs WHERE id=?", (key,)).fetchone()
    key, offset, total = run["id"], run["next_offset"], run["total"]
    for _ in range(16):
        path = "/api/search.json?" + urlencode({"filter_format":"cma_case","order":"-public_timestamp",
                "fields":"title,link,description,public_timestamp","start":offset,"count":PAGE_SIZE})
        response = json.loads(fetch(path))
        rows, size = response["results"],response["total"]
        if not isinstance(rows,list) or type(size)!=int or size<0 or response["start"]!=offset or len(rows)>PAGE_SIZE:
            raise ValueError("Invalid CMA catalogue page.")
        entries = [(key,r["link"],r["title"],r.get("description") or "",instant(r["public_timestamp"])) for r in rows]
        if any(not CASE_PATH.fullmatch(e[1]) or not e[2] for e in entries):
            raise ValueError("Unexpected CMA case identifier.")
        with write(db):
            checkpoint = db.execute("SELECT next_offset FROM cma_catalog_runs WHERE id=? AND invalid=0 AND completed_at IS NULL",
                                    (key,)).fetchone()
            if checkpoint is None or checkpoint[0]!=offset:
                raise providers.SourceError("partial","CMA pagination advanced in another check.",_later(stamp,1))
            db.executemany("INSERT OR IGNORE INTO cma_catalog_entries VALUES(?,?,?,?,?)", entries)
            end = offset+len(entries)
            unique = db.execute("SELECT count(*) FROM cma_catalog_entries WHERE run=?",(key,)).fetchone()[0]
            changed = ((total is not None and total!=size) or unique!=end or end>size or (not entries and end<size))
            if changed:
                db.execute("UPDATE cma_catalog_runs SET invalid=1 WHERE id=?", (key,))
            else:
                db.execute("UPDATE cma_catalog_runs SET total=?,next_offset=?,completed_at=? WHERE id=?",
                           (size,end,now() if end==size else None,key))
                if end==size:
                    db.execute("DELETE FROM cma_catalog_runs WHERE id<>? AND (completed_at IS NOT NULL OR invalid=1)", (key,))
                    return key
        if changed:
            raise providers.SourceError("partial","CMA index changed during pagination; restarting the sweep.",_later(stamp,1))
        total,offset = size,end
    raise providers.SourceError("partial",f"CMA index checkpoint retained at {offset}/{total}.",_later(stamp,1))


def _parties(title, description, listing):
    name = mergers.party_key(listing["company_name"] or "")
    if len(name)<4:
        return
    heading = re.sub(r"\s+(?:merger (?:inquiry|investigation)|anticipated acquisition)\s*$","",title,flags=re.I)
    parties = re.split(r"\s*/\s*",heading)
    if len(parties)!=2 or any(not p.strip() for p in parties):
        return
    keys = [mergers.party_key(p) for p in parties]
    if keys.count(name)!=1:
        return
    i = keys.index(name)
    role = "named party"
    # The title establishes the parties. Only explicit acquisition wording establishes their roles.
    for pattern,order in ((r"acquisition\s+by\s+(.+?)\s+of\s+(.+)","buyer"),
                          (r"acquisition\s+of\s+(.+?)\s+by\s+(.+)","target")):
        match = re.search(pattern,description,re.I)
        if match:
            parts = [mergers.party_key(p.strip(" .")) for p in match.groups()]
            if sorted(parts)==sorted(keys):
                role = order if parts.index(name)==0 else ("target" if order=="buyer" else "buyer")
                break
    return parties[1-i].strip(),role,f"Verified issuer {listing['company_name']} matched the named CMA party {parties[i]}."


def _meta(key, stage, published, precision, authority, jurisdiction, role, basis, other, original, provenance, cma=None):
    return {"source_key":key,"stage":stage,"published":published,"precision":precision,"authority":authority,
            "jurisdiction":jurisdiction,"role":role,"match_basis":basis,"counterparty":other,"original":original,
            "provenance":provenance,"cma_path":cma}


class _Paragraphs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.current = None
        self.paragraphs = []

    def handle_starttag(self, tag, attrs):
        if tag=="p":
            self.current = []

    def handle_data(self, text):
        if self.current is not None:
            self.current.append(text)

    def handle_endtag(self, tag):
        if tag=="p" and self.current is not None:
            self.paragraphs.append(" ".join("".join(self.current).split()))
            self.current = None


def _decision_day(body, stage):
    verbs = {"uk_clearance":"cleared", "uk_prohibition":"prohibited",
             "uk_conditional_clearance":r"accepted (?:final undertakings|undertakings in lieu)"}
    paragraphs = _Paragraphs()
    paragraphs.feed(body)
    pattern = r"^(\d{1,2} [A-Za-z]+ \d{4}):\s*(?:the )?CMA (?:has )?"+verbs[stage]+r"\b"
    for paragraph in paragraphs.paragraphs:
        match = re.match(pattern,paragraph,re.I)
        if match:
            try:
                return datetime.strptime(match[1],"%d %B %Y").date().isoformat()
            except ValueError:
                continue


def cma_rows(raw, path, listing, received):
    item = json.loads(raw)
    if (item["base_path"]!=path or item["document_type"]!="cma_case" or not CASE_PATH.fullmatch(path)
            or not any(o.get("base_path")==ORG for o in item["links"].get("primary_publishing_organisation",[]))):
        raise ValueError("Unexpected case document or publishing authority.")
    version = instant(item["public_updated_at"])
    if version>received:
        raise ValueError("The retrieved case version was published after this observation.")
    details = item["details"]
    parties = _parties(item["title"],item.get("description",""),listing)
    if details["metadata"].get("case_type")!="mergers" or not parties:
        return []
    other,role,basis = parties
    names = [listing.get("ticker",""),mergers.party_key(listing["company_name"]),mergers.party_key(other)]
    speakers = r"(?:the )?(?:parties(?: to the merger)?|company|"+ "|".join(re.escape(n) for n in names if n)+r")"
    party_attribution = re.compile(r"\b(?:"+speakers+r"\s+(?:(?:has|have|had) )?(?:submitted|announced|claimed|confirmed|told|stated)|according to "+speakers+r")\b",re.I)
    original = "https://"+CMA+path
    outcome = details["metadata"].get("outcome_type","")
    outcome = outcome if isinstance(outcome,str) else ""
    authoritative = {"mergers-phase-1-clearance":"uk_clearance","mergers-phase-2-clearance":"uk_clearance",
                     "mergers-phase-2-clearance-with-remedies":"uk_conditional_clearance",
                     "mergers-phase-1-clearance-with-undertakings-in-lieu":"uk_conditional_clearance",
                     "mergers-phase-2-prohibition":"uk_prohibition"}.get(outcome)
    changes = list(details.get("change_history",[]))
    changes.append({"public_timestamp":item["first_published_at"],"note":"CMA first published this merger inquiry."})
    attachments = [a for a in details.get("attachments",[]) if isinstance(a.get("url"),str) and
                   urlsplit(a["url"]).hostname=="assets.publishing.service.gov.uk" and a["url"].startswith("https://")]
    rows = []
    provenance = "Reconstructed from the retained current case page and its public change history."
    decision_observed = False
    dated_outcome = _decision_day(details.get("body",""),authoritative) if authoritative else None
    for change in sorted(changes,key=lambda c:c["public_timestamp"]):
        published = instant(change["public_timestamp"])
        if published>version:
            raise ValueError("A change postdates the public case version.")
        note = " ".join(change["note"].split())
        if not note or len(note)>1500 or note.lower()=="first published.":
            continue
        derived_url = original
        stage = "regulator_update"
        authority = "Competition and Markets Authority"
        if note=="CMA first published this merger inquiry.":
            stage = "uk_open"
        elif party_attribution.search(note):
            authority = "Transaction parties, as reported by the CMA"
        elif re.search(r"\b(?:decision|clearance|prohibition)\b.{0,40}\b(?:withdrawn|quashed|revoked)\b",note,re.I):
            stage = "uk_withdrawal"
            decision_observed = True
        elif re.search(r"\b(?:withdrawn|correct(?:ion|ed))\b",note,re.I):
            stage = "correction"
        elif re.match(r"^(?:(?:notice|summary) of )?provisional findings\b|^(?:the )?CMA (?:has )?provisionally\b",note,re.I):
            stage = "uk_provisional"
        elif re.match(r"^summary of (?:the )?final report\b",note,re.I):
            stage = "final_summary"
        elif re.match(r"^(?:the )?final report\b.*\bpublished\b",note,re.I):
            stage = "full_text"
        elif re.search(r"\bfull text\b",note,re.I) and re.search(r"\bdecision\b",note,re.I):
            stage = "full_text"
            possible = [a for a in attachments if re.search(r"\bdecision\b",a.get("title",""),re.I)
                        and (a.get("updated_at") or "")[:10]==published[:10]]
            if len(possible)==1:
                derived_url = possible[0]["url"]
        elif authoritative=="uk_conditional_clearance" and re.match(
                r"^(?:(?:the )?CMA (?:has )?accepted (?:final undertakings|undertakings in lieu)|final undertakings accepted)\b",note,re.I):
            stage = authoritative
            decision_observed = True
        elif re.match(r"^(?:(?:the )?CMA (?:has )?(?:cleared|prohibited)\b|(?:phase [12] )?(?:clearance |prohibition |final )?decision (?:announced|published)\b)",note,re.I):
            explicit = re.search(r"\b(clearance|cleared|prohibition|prohibited)\b",note,re.I)
            claimed = None
            if explicit:
                claimed = "uk_clearance" if explicit[1].lower() in ("cleared","clearance") else "uk_prohibition"
            elif dated_outcome==published[:10]:
                claimed = authoritative
            if claimed and claimed==authoritative:
                stage = claimed
                decision_observed = True
        source_key = path+"#"+("opening" if stage=="uk_open" else published)
        meta = _meta(source_key,stage,published,"instant",authority,"UK",role,basis,
                     other,derived_url,provenance,path)
        rows.append((json.dumps(meta,sort_keys=True),note,received,None))
    if authoritative and not decision_observed and not item.get("withdrawn_notice") and details["metadata"].get("case_state")=="closed":
        day = dated_outcome
        if day and day>version[:10]:
            raise ValueError("The dated decision postdates the case record.")
        meta = _meta(path+"#structured-outcome",authoritative,day,"day" if day else "publication unknown",
                     "Competition and Markets Authority","UK",role,basis,other,original,provenance,path)
        rows.append((json.dumps(meta,sort_keys=True),"CMA recorded "+outcome+" in the case outcome.",received,None))
    if item.get("withdrawn_notice"):
        withdrawal = item["withdrawn_notice"]
        stamp = instant(withdrawal.get("withdrawn_at") or version)
        if stamp>version:
            raise ValueError("The withdrawal postdates the case version.")
        meta = _meta(path+"#withdrawn", "uk_withdrawal",stamp,"instant","Competition and Markets Authority","UK",
                     role,basis,other,original,provenance,path)
        rows.append((json.dumps(meta,sort_keys=True),"CMA marked this published case record as withdrawn.",received,None))
    return rows


def _stored(db, listing, route, path):
    return db.execute("SELECT * FROM merger_source_versions WHERE listing=? AND route=? AND path=?",
                      (listing["id"],route,path)).fetchone()


def _save(db, listing, route, path, published_version, raw, rows, title, original, stamp, *, retention, check):
    staged = evidence._stage(db,retention,raw)
    with write(db) as seq:
        if universe.instrument(db,listing["id"])["cik"] != listing["cik"]:
            raise ValueError("Listing identity changed during the check.")
        doc = evidence._save(db,seq,listing["id"],route,original,title,staged,rows,stamp,
                             published=None,precision="per source passage",retention=retention)
        if route=="amd_ir" and path==RSS:
            disclosures.observe(db,listing["id"],route,doc,check,stamp)
        for p in db.execute("SELECT id,locator,text FROM evidence_passages WHERE document_id=? ORDER BY rowid",(doc,)):
            info = json.loads(p["locator"])
            if "source_key" in info:
                mergers.record(db,listing,p["id"],p["text"],info,stamp)
        db.execute("""INSERT INTO merger_source_versions VALUES(?,?,?,?,?) ON CONFLICT(listing,route,path)
                   DO UPDATE SET publisher_version=excluded.publisher_version, document_id=excluded.document_id""",
                   (listing["id"],route,path,published_version,doc))
    return doc


def _review(db, doc, stamp, status, detail, *, retry=None, original=None):
    with write(db):
        db.execute("""INSERT INTO cma_citation_reviews VALUES(?,?,?,?,?,?) ON CONFLICT(case_document)
            DO UPDATE SET checked_at=excluded.checked_at,status=excluded.status,detail=excluded.detail,
                          retry_at=excluded.retry_at,announcement=excluded.announcement""",
                   (doc,stamp,status,detail,retry,original))


def _linked_decision(db, listing, raw, rows, doc, fetch, check):
    review = db.execute("SELECT * FROM cma_citation_reviews WHERE case_document=?", (doc,)).fetchone()
    if review and not review["retry_at"]:
        return
    if review and review["retry_at"]>now():
        if review["status"]=="unconfirmed":
            return
        raise providers.SourceError("partial",review["detail"],review["retry_at"])
    case = json.loads(raw)
    paths = cma_announcements.candidates(case)
    facts = [json.loads(row[0]) for row in rows]
    decisions = [m for m in facts if m["stage"] in cma_announcements.FINAL_STAGES]
    if not paths or not decisions or any(m["stage"]=="uk_withdrawal" for m in facts):
        _review(db,doc,now(),"case_only","No directly cited final announcement available for this decision.")
        return
    if len(paths)>6 or len({m["stage"] for m in decisions})!=1:
        _review(db,doc,now(),"unconfirmed","Multiple candidate decisions need review before their announcement can be timed.")
        return
    decision = decisions[-1]
    verified = []
    problems = []
    try:
        for path in paths:
            news = fetch("/api/content"+path)
            received = now()
            result,reason = cma_announcements.verify(news,path,listing,decision,received)
            if result:
                meta,title = result
                verified.append((meta,title,received,path,news))
            else:
                problems.append(reason)
    except (providers.SourceError,ValueError,KeyError,TypeError) as exc:
        retry = getattr(exc,"retry_at",None) or _later(now(),2)
        detail = "The CMA case is retained. Its directly cited final announcement awaits verification."
        _review(db,doc,now(),"pending",detail,retry=retry)
        raise providers.SourceError(getattr(exc,"status","partial"),detail,retry) from exc
    if not verified or len({(m["published"],m["precision"]) for m,*_ in verified})!=1:
        detail = problems[0] if not verified and problems else "The cited original publications disagree on the announcement time."
        no_clock = {cma_announcements.OTHER_CASE,cma_announcements.OTHER_SUBJECT,
                    cma_announcements.INTERIM_ONLY,cma_announcements.NO_PUBLICATION_DATE}
        if not verified and decision["published"] and problems and all(p in no_clock for p in problems):
            passage = db.execute("""SELECT id,text FROM evidence_passages WHERE document_id=?
                AND json_extract(locator,'$.source_key')=?""",(doc,decision["source_key"])).fetchone()
            if passage:
                meta = dict(decision,source_key=decision["cma_path"]+"#confirmed-case-publication",
                            provenance="The case's own dated decision establishes the publication window. The linked news supplies no verified clock for this outcome.")
                with write(db):
                    mergers.record(db,listing,passage["id"],passage["text"],meta,now())
                _review(db,doc,now(),"case_only","Publication time verified from the case's own dated decision.")
                return
        _review(db,doc,now(),"unconfirmed",detail,retry=_later(now(),240))
        return
    meta,title,received,path,news = verified[0]
    meta["source_key"] = meta["cma_path"]+"#linked-final-announcement"
    original = _save(db,listing,"cma_cases",path,meta["published"],news,[(json.dumps(meta,sort_keys=True),meta["supporting_statement"],received,None)],
                     title,meta["original"],received,retention="full",check=check)
    _review(db,doc,now(),"verified","The directly cited final announcement establishes the publication time.",
            original=original)


def _cma(db, listing, fetch, check, stamp):
    run = _catalog(db,fetch,stamp)
    candidates = db.execute("SELECT * FROM cma_catalog_entries WHERE run=? ORDER BY updated_at DESC,path", (run,)).fetchall()
    matched = [r for r in candidates if _parties(r["title"],r["description"],listing)]
    last = None
    reads = 0
    for item in matched:
        path = item["path"]
        prior = _stored(db,listing,"cma_cases",path)
        if prior and prior["publisher_version"]==item["updated_at"]:
            last = prior["document_id"]
            reviewed = db.execute("SELECT retry_at FROM cma_citation_reviews WHERE case_document=?",(last,)).fetchone()
            if reviewed and not reviewed["retry_at"]:
                continue
            raw = evidence.document_bytes(db,listing["id"],last)
            rows = cma_rows(raw,path,listing,now())
        else:
            if reads==16:
                raise providers.SourceError("partial","More matched CMA case pages await collection.",_later(stamp,1))
            raw = fetch("/api/content"+path)
            received = now()
            rows = cma_rows(raw,path,listing,received)
            case_rows = rows
            if cma_announcements.candidates(json.loads(raw)):
                case_rows = []
                for locator,text,available,financial in rows:
                    meta = json.loads(locator)
                    if meta["stage"] in cma_announcements.FINAL_STAGES:
                        meta.update(published=None,precision="publication unknown",
                                    provenance="Case outcome retained. The linked decision announcement requires its own publication clock.")
                    case_rows.append((json.dumps(meta,sort_keys=True),text,available,financial))
            last = _save(db,listing,"cma_cases",path,item["updated_at"],raw,case_rows,item["title"],
                         "https://"+CMA+path,received,retention="full",check=check)
            reads += 1
        _linked_decision(db,listing,raw,rows,last,fetch,check)
    return last,f"Shared CMA catalogue checked {len(candidates)} cases, with {len(matched)} named-party matches and {reads} updated pages."


def _amd_stage(title):
    clean = re.sub(r"^(?:correction|correcting and replacing)\s*[:-]\s*","",title,flags=re.I)
    match = re.match(r"^AMD\s+(to acquire|completes (?:the )?acquisition of|has completed (?:the )?acquisition of|acquires)\s+(.+)$",
                     clean,re.I)
    if not match:
        return
    other = re.split(r",\s+(?!(?:Inc\.|Ltd\.|Corp\.))|\s+(?:to (?:advance|expand|accelerate|enhance|strengthen)|in (?:an?|all-stock) |for \$)",
                     match[2],maxsplit=1,flags=re.I)[0].strip(" .")
    if not 2<=len(mergers.party_key(other))<=160:
        return
    stage = "proposed" if match[1].lower()=="to acquire" else "completed"
    return other,"correction" if clean!=title else stage


def _amd_meta(title, link, published, precision, provenance):
    parsed = _amd_stage(title)
    if not parsed:
        return {}
    other,stage = parsed
    return _meta(link,stage,published,precision,"AMD Investor Relations","Issuer","buyer",
                 "The registered AMD issuer source names AMD as the acting party in its own release.",
                 other,link,provenance)


class _Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = self.canonical = self.day = self.clock = ""
        self.in_clock = False
        self.clock_text = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag=="meta" and a.get("property")=="og:title": self.title=a.get("content","")
        if tag=="meta" and a.get("name")=="published_time": self.day=a.get("content","")
        if tag=="link" and a.get("rel")=="canonical": self.canonical=a.get("href","")
        if tag=="time" and "date" in a.get("class","").split():
            self.clock=a.get("datetime","")
            self.in_clock=True

    def handle_data(self, text):
        if self.in_clock:
            self.clock_text+=text

    def handle_endtag(self, tag):
        if tag=="time":
            self.in_clock=False


def amd_article(raw, link, received):
    article = _Article()
    article.feed(raw.decode("utf-8-sig"))
    if article.canonical.rstrip("/")!=link.rstrip("/") or not article.title:
        raise ValueError("AMD release did not confirm the requested canonical URL and headline.")
    published = date.fromisoformat(article.day).isoformat()
    precision = "day"
    if article.clock:
        local = datetime.fromisoformat(article.clock)
        zone = ZoneInfo("America/New_York")
        clock = local if local.tzinfo else local.replace(tzinfo=zone)
        if local.tzinfo or re.search(r"\b"+clock.tzname()+r"\b",article.clock_text):
            published,precision = instant(clock.isoformat()),"instant"
    if published>received:
        raise ValueError("The issuer release postdates this check.")
    meta = _amd_meta(article.title,link,published,precision,"Archived dated issuer original; retrieved by the desk.")
    return [(json.dumps(meta,sort_keys=True),article.title,received,None)] if meta else []


def _amd(db,listing,fetch,check,stamp):
    feed = fetch(RSS)
    received = now()
    rows = []
    for locator,text,available,financial in issuer_news.rows(feed,received,publisher="amd"):
        meta = json.loads(locator)
        meta.update(_amd_meta(text,meta["link"],meta["published_at"],"instant","Dated entry in the verified issuer RSS."))
        rows.append((json.dumps(meta,sort_keys=True),text,available,financial))
    if not rows:
        raise providers.SourceError("partial","The AMD feed has no validated issuer entries.")
    last = _save(db,listing,"amd_ir",RSS,received,feed,rows,"AMD Investor Relations press releases",
                 "https://"+AMD+RSS,received,retention="rss_metadata_and_hash",check=check)
    parties = [r[0].replace(" ","-") for r in db.execute("SELECT party_key FROM merger_topics WHERE instrument_id=?",
                                                         (listing["id"],))]
    if not parties:
        return last,f"{len(rows)} AMD official releases. Historical lookup starts when a transaction is identified."
    sitemap = fetch("/sitemap.xml")
    if re.search(rb"<!\s*(DOCTYPE|ENTITY)\b",sitemap,re.I):
        raise ValueError("Unsupported sitemap XML.")
    root = ElementTree.fromstring(sitemap)
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    if root.tag!=ns+"urlset":
        raise ValueError("Invalid issuer sitemap.")
    reads = 0
    for node in root.findall(ns+"url"):
        link = node.findtext(ns+"loc") or ""
        u = urlsplit(link)
        if u.scheme!="https" or u.netloc!=AMD or u.query or u.fragment or not AMD_PATH.fullmatch(u.path):
            continue
        slug = u.path.rstrip("/").rsplit("/",1)[-1]
        if not re.match(r"amd-(to-acquire-|completes-(?:the-)?acquisition-of-|acquires-)",slug):
            continue
        if not any(re.search(r"(?:^|-)"+re.escape(p)+r"(?:-|$)",slug) for p in parties):
            continue
        lastmod = node.findtext(ns+"lastmod") or stamp[:10]
        prior = _stored(db,listing,"amd_ir",u.path)
        if prior and prior["publisher_version"]==lastmod:
            continue
        if reads==12:
            raise providers.SourceError("partial","More matched AMD archive originals await collection.",_later(stamp,1))
        raw = fetch(u.path)
        acquired = now()
        records = amd_article(raw,link,acquired)
        _save(db,listing,"amd_ir",u.path,lastmod,raw,records,"AMD acquisition release",link,acquired,
              retention="selected_cells_and_hash",check=check)
        reads += 1
    return last,f"{len(rows)} AMD official releases; {reads} matched archive originals checked."


def capture(db, listing, route):
    host = CMA if route=="cma_cases" else AMD
    stamp = now()
    previous = db.execute("""SELECT * FROM source_checks WHERE instrument_id=? AND provider=?
            ORDER BY started_at DESC,rowid DESC LIMIT 1""",(listing["id"],route)).fetchone()
    awaiting_review = route=="cma_cases" and db.execute("""SELECT 1 FROM merger_source_versions v
        LEFT JOIN cma_citation_reviews r ON r.case_document=v.document_id WHERE v.listing=? AND v.route='cma_cases'
        AND v.path LIKE '/cma-cases/%' AND (r.case_document IS NULL OR r.retry_at<=?) LIMIT 1""",
        (listing["id"],stamp)).fetchone()
    if previous and previous["status"]=="ok" and not awaiting_review and _later(previous["finished_at"],10)>stamp:
        return {"status":"ok","cached":True,"checked_at":previous["finished_at"],"receipt_id":previous["id"],
                "document_id":previous["document_id"],"message":"Reused the previous successful publisher check."}
    claim = evidence.claim_public(db,listing["id"],route,host)
    if "receipt_id" not in claim:
        return claim
    check = claim["receipt_id"]
    doc,retry = None,None
    try:
        operation = _cma if route=="cma_cases" else _amd
        doc,detail = operation(db,listing,_publisher(host),check,stamp)
        status = "ok"
    except providers.SourceError as exc:
        status,detail,retry = exc.status,str(exc),exc.retry_at or _later(now(),2)
    except (ValueError,KeyError,TypeError,IndexError,ElementTree.ParseError,RecursionError):
        status,detail,retry = "error","Publisher page failed identity, chronology or schema checks.",_later(now(),2)
    if route=="cma_cases" and status!="ok":
        checkpoint = db.execute("SELECT next_offset,total FROM cma_catalog_runs WHERE invalid=0 AND completed_at IS NULL ORDER BY started_at DESC LIMIT 1").fetchone()
        if checkpoint:
            detail += f" Shared catalogue checkpoint {checkpoint['next_offset']} of {checkpoint['total'] if checkpoint['total'] is not None else 'unknown'}."
    with write(db) as seq:
        db.execute("""UPDATE source_checks SET status=?,detail=?,retry_at=?,document_id=?,finished_at=?,commit_seq=?
                      WHERE id=?""",(status,detail,retry,doc,now(),seq,check))
    return {"status":status,"message":detail,"receipt_id":check,"document_id":doc,"retry_at":retry,"cached":False}

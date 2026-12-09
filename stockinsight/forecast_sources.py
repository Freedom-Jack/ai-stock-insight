"""Read original SEC statements, attached earnings releases and registered issuer releases."""
import calendar
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from . import backup, customer_filings, disclosures, evidence, forecast_review, providers, universe
from .db import instant, write

HD = "0000354950"
MSFT = "0000789019"
NVDA = "0001045810"
HOSTS = {HD:"ir.homedepot.com",MSFT:"www.microsoft.com",NVDA:"nvidianews.nvidia.com"}
SALES = {"revenues","salesrevenuenet","revenuefromcontractwithcustomerexcludingassessedtax"}
HEAD = re.compile(r"(?:condensed\s+)?consolidated statements? of (?:operations|income|earnings)|^(?:consolidated )?income statements?$",re.I)
LABELS = {"net sales":"revenue","total net sales":"revenue","total revenue":"revenue","total revenues":"revenue","revenue":"revenue",
          "revenues":"revenue","operating income":"operating_income","operating loss":"operating_income",
          "income from operations":"operating_income","operating income (loss)":"operating_income"}
QUARTER = re.compile(r"(?:three months|(?:thirteen|13|fourteen|14) weeks|quarter) ended",re.I)
NUM = re.compile(r"^\s*\$?\s*(\(?-?[\d,]+(?:\.\d+)?\)?)\s*$")


class Statements(HTMLParser):
    """Preserve physical column positions and inline XBRL context/unit references."""
    def __init__(self):
        super().__init__()
        self.tables,self.stack,self.words = [],[],[]
        self.contexts,self.units,self.facts = {},{},[]
        self.ctx=self.unit=self.field=self.fact=None

    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        name=tag.split(":")[-1]
        if name=="context":
            self.ctx=self.contexts.setdefault(a.get("id"),{})
        elif name=="unit":
            self.unit=a.get("id")
        elif self.ctx is not None and name in ("segment","scenario","explicitmember","typedmember"):
            self.ctx["dimension"]=True
        if name in ("identifier","startdate","enddate","measure"):
            self.field=name
        if tag=="ix:nonfraction":
            self.fact=dict(a,text="")
        if tag=="table":
            self.stack.append({"before":" ".join(self.words[-12:]),"rows":[],"cell":None,"row":[],
                               "caption":[],"in_caption":False})
        elif self.stack:
            tab=self.stack[-1]
            if tag=="caption":
                tab["in_caption"]=True
            elif tag=="tr":
                tab["row"]=[]
            elif tag in ("td","th"):
                tab["cell"]=[]
                tab["span"]=min(128,int(a.get("colspan") or 1)) if str(a.get("colspan") or 1).isdigit() else 1

    def handle_data(self,data):
        word=" ".join(data.split())
        if not word:
            return
        self.words.append(word)
        if self.stack and self.stack[-1]["in_caption"]:
            self.stack[-1]["caption"].append(word)
        if self.stack and self.stack[-1]["cell"] is not None:
            self.stack[-1]["cell"].append(word)
        if self.ctx is not None and self.field:
            self.ctx[self.field]=self.ctx.get(self.field,"")+word
        if self.unit and self.field=="measure":
            self.units[self.unit]=self.units.get(self.unit,"")+word
        if self.fact is not None:
            self.fact["text"]+=word

    def handle_endtag(self,tag):
        name=tag.split(":")[-1]
        if name=="context":
            self.ctx=None
        if name=="unit":
            self.unit=None
        if name==self.field:
            self.field=None
        if tag=="ix:nonfraction" and self.fact is not None:
            self.facts.append(self.fact)
            self.fact=None
        if not self.stack:
            return
        tab=self.stack[-1]
        if tag=="caption":
            tab["in_caption"]=False
        elif tag in ("td","th") and tab["cell"] is not None:
            tab["row"].extend([" ".join(tab["cell"])]*tab["span"])
            tab["cell"]=None
        elif tag=="tr" and tab["row"]:
            tab["rows"].append(tab["row"])
            tab["row"]=[]
        elif tag=="table":
            self.tables.append(self.stack.pop())


def _inline(parser,cik):
    rows=[]
    for index,f in enumerate(parser.facts):
        ns,_,tag=f.get("name","").lower().partition(":")
        if ns!="us-gaap" or tag not in SALES|{"operatingincomeloss"}:
            continue
        c=parser.contexts.get(f.get("contextref"),{})
        if c.get("identifier","").zfill(10)!=cik or c.get("dimension") or parser.units.get(f.get("unitref"),"").lower()!="iso4217:usd":
            continue
        try:
            start,end=(date.fromisoformat(c[k]) for k in ("startdate","enddate"))
            if not 80 <= (end-start).days+1 <= 100:
                continue
            match=NUM.fullmatch(f["text"])
            if not match or not re.fullmatch(r"-?\d{1,2}",f.get("scale","0")) or f.get("sign","") not in ("","-"):
                continue
            value=Decimal(match[1].replace(",","").replace("(","-").replace(")","")).scaleb(int(f.get("scale","0")))
            if f.get("sign")=="-":
                value=-abs(value)
        except (KeyError,ValueError):
            continue
        fact=evidence.revenue("CIK"+cik,"Quarter ended "+str(end),str(start),str(end),format(value,"f"),"USD")
        fact.update(metric="operating_income" if tag=="operatingincomeloss" else "revenue",scope="consolidated")
        rows.append((f"inline XBRL fact {index+1} / {f['name']} / {f['contextref']}",fact))
    return rows


def _statement_heading(t):
    headers=[]
    for row in t["rows"][:8]:
        if row and (_metric(row[0]) or row[0].strip().lower() in ("net sales:","revenue:")):
            break
        headers.append(" ".join(dict.fromkeys(row)))
    prefix=" ".join(headers)
    caption=" ".join(t["caption"])
    title=next((m for word in t["caption"] if (m:=HEAD.fullmatch(word))),None) or HEAD.search(prefix) or HEAD.search(t["before"])
    if not title:
        return None,None
    heading=" ".join((caption,prefix)) if caption else " ".join((t["before"][title.start():],prefix)) if HEAD.search(t["before"]) else prefix
    if re.search(r"non.gaap|adjusted|segment|comprehensive income",heading,re.I):
        return None,None
    return title,re.search(r"\bin (millions|thousands|billions)\b",heading,re.I)


def _metric(label):
    return LABELS.get(re.sub(r"\s*\(\d+\)\s*$","",label).strip().casefold())


def _table_rows(parser,cik,start,end,prior_ends):
    until=date.fromisoformat(end)
    before=date.fromisoformat(start)-timedelta(days=1)
    month_end=until.day==calendar.monthrange(until.year,until.month)[1]
    calendar_quarter=month_end and before==forecast_review._month_shift(until,-3)
    dates=(until.strftime("%B")+" "+str(until.day)+", "+str(until.year),end)
    facts=[]
    for table_index,t in enumerate(parser.tables):
        rows=t["rows"]
        title,scale=_statement_heading(t)
        if not scale:
            continue
        header={}
        columns=set()
        for r in rows[:12]:
            for i,cell in enumerate(r):
                if QUARTER.search(cell):
                    header[i]=cell
                if i not in header:
                    continue
                context=" ".join([header[i],cell])
                if re.fullmatch(r"\d{4}",cell) and until.strftime("%B").lower() in header[i].lower():
                    context=header[i].rstrip(", ")+", "+cell
                if any(d.casefold() in context.casefold() for d in dates):
                    columns.add(i)
        seen=set()
        for i in sorted(columns):
            weeks=re.search(r"(13|thirteen|14|fourteen) weeks",header[i],re.I)
            exact_weeks=weeks and (until-before).days==(91 if weeks[1].lower() in ("13","thirteen") else 98)
            if not (calendar_quarter or str(before) in prior_ends or exact_weeks):
                continue
            for r in rows:
                if not r:
                    continue
                if re.search(r"by (?:reportable )?(?:segment|category)|earnings per share:",r[0],re.I):
                    break
                if i>=len(r):
                    continue
                metric=_metric(r[0])
                match=NUM.fullmatch(r[i])
                if not metric or not match:
                    continue
                val=match[1].replace(",","").replace("(","-").replace(")","")
                if (metric,val) in seen:
                    continue
                seen.add((metric,val))
                fact=evidence.revenue("CIK"+cik,header[i]+" "+end,start,end,val,"USD "+scale[1].lower()[:-1])
                fact.update(metric=metric,scope="consolidated")
                loc=f"statement table {table_index+1} / {title[0]} / {header[i]} / {end} / column {i+1} / {r[0]}"
                facts.append((loc,fact))
    return facts


def _quarter_ends(parser):
    ends=set()
    for t in parser.tables:
        rows=t["rows"]
        title,scale=_statement_heading(t)
        if not title or not scale:
            continue
        measures={_metric(r[0]) for r in rows if r}
        if not {"operating_income","revenue"}<=measures:
            continue
        quarters=set()
        for r in rows[:12]:
            for i,cell in enumerate(r):
                if QUARTER.search(cell):
                    quarters.add(i)
                if i in quarters:
                    match=re.search(r"\b([A-Za-z]+ \d{1,2}, \d{4})\b",cell)
                    if match:
                        try:
                            ends.add(datetime.strptime(match[1],"%B %d, %Y").date().isoformat())
                        except ValueError:
                            continue
    return ends


def _parse(raw):
    p=Statements()
    p.feed(raw.decode("utf-8-sig",errors="replace"))
    p.close()
    return p


def statement_rows(raw,cik,start,end,received,*,prior_ends=(),accession=None,parser=None):
    p=parser or _parse(raw)
    facts=_inline(p,cik)
    if not any(f["period_start"]==start and f["period_end"]==end for _,f in facts):
        facts+=_table_rows(p,cik,start,end,prior_ends)
    rows=[]
    for locator,f in facts:
        if accession:
            f["accession"]=accession
        rows.append((locator,f["value"]+" "+f["unit"],received,f))
    return rows


def _registered(url,cik):
    p=urlsplit(url)
    return (p.scheme=="https" and p.netloc==HOSTS.get(cik) and not p.query and not p.fragment
        and ((cik==HD and re.fullmatch(r"/news-releases/\d{4}(?:/[\d-]+)?",p.path))
        or (cik==MSFT and re.fullmatch(r"/en-us/investor/earnings/fy-\d{4}-q[1-4]/press-release-webcast",p.path,re.I))
        or (cik==NVDA and re.fullmatch(r"/news/[\w-]+",p.path))))


def _enqueue(db,event,listing,url,meta,stamp):
    db.execute("""INSERT INTO forecast_source_jobs(listing,url,event,due,state,detail,meta)
        VALUES(?,?,?,?,'queued','Waiting for original source.',?) ON CONFLICT(event,url) DO UPDATE SET meta=excluded.meta
        WHERE json_array_length(excluded.meta,'$.reported_quarters')>0 AND excluded.meta<>forecast_source_jobs.meta""",
        (listing,url,event,stamp,json.dumps(meta)))


def issuer_notice(cik,title,published):
    """Bind a confirmed issuer results headline to its named fiscal quarter, including 53-week years."""
    meta=dict(kind="release",title=title,published=published)
    if cik not in (HD,NVDA) or not re.search(r"\b(?:reports?|announces?)\b.*\bresults\b",title,re.I):
        return meta
    m=re.search(r"\b(first|second|third|fourth) quarter\s+(?:(?:and|of)\s+)?fiscal(?: year)?\s+(20\d\d)\b",title,re.I)
    if not m:
        return meta
    quarter=("first","second","third","fourth").index(m[1].lower())+1
    fiscal=int(m[2])
    def fiscal_end(year):
        # HD names the year in which its fiscal year begins; NVIDIA names its ending year.
        jan=date(year+int(cik==HD),1,31)
        offset=(6-jan.weekday())%7
        if offset>3 or cik==NVDA and offset:
            offset-=7
        return jan+timedelta(days=offset)
    end=fiscal_end(fiscal) if quarter==4 else fiscal_end(fiscal-1)+timedelta(weeks=13*quarter)
    meta["reported_quarters"]=[str(end)]
    return meta


def held_notice(db,job,cik):
    """Recover a previously discovered headline from retained evidence in pre-upgrade workspaces."""
    if cik==NVDA:
        row=db.execute("""SELECT title,published FROM disclosure_versions WHERE route='issuer_news'
            AND instrument_id=? AND original_url=? ORDER BY rowid DESC LIMIT 1""",(job["listing"],job["url"])).fetchone()
        if row:
            return issuer_notice(cik,row["title"],row["published"])
    if cik==HD and _registered(job["url"],cik):
        directory=job["url"].rsplit("/",1)[0]
        for row in db.execute("""SELECT id FROM documents WHERE instrument_id=? AND source_url=? AND retention='full'
                AND origin='forecast_release' ORDER BY commit_seq DESC""",(job["listing"],directory)):
            try:
                body=customer_filings.read(evidence.document_bytes(db,job["listing"],row["id"]),cik,exhibit=True)
            except (ValueError,OSError):
                continue
            for href,title in body.exhibits:
                if urljoin(directory,href)==job["url"]:
                    published=_publication(job["url"],body,{})
                    return issuer_notice(cik,title,published)
    return {}


def _seed(db,stamp):
    for e in db.execute("""SELECT e.*,min(m.listing) AS listing FROM forecast_events e JOIN forecast_members m ON m.event=e.id
            WHERE e.mode<>'controlled' AND e.end<=substr(?,1,10) GROUP BY e.id""",(stamp,)):
        cik=e["cik"]
        idx=f"https://data.sec.gov/submissions/CIK{cik}.json"
        _enqueue(db,e["id"],e["listing"],idx,{"kind":"index"},stamp)
        end=date.fromisoformat(e["end"])
        if cik==HD:
            for year in sorted({end.year,(end+timedelta(days=100)).year}):
                _enqueue(db,e["id"],e["listing"],f"https://ir.homedepot.com/news-releases/{year}",{"kind":"directory"},stamp)
        if cik==MSFT and end.month in (3,6,9,12):
            url=f"https://www.microsoft.com/en-us/investor/earnings/fy-{end.year+int(end.month>6)}-q{(end.month//3+1)%4+1}/press-release-webcast"
            _enqueue(db,e["id"],e["listing"],url,{"kind":"release"},stamp)
        if cik==NVDA:
            _enqueue(db,e["id"],e["listing"],"https://nvidianews.nvidia.com/cats/press_release.xml",{"kind":"news_index"},stamp)
        for v in db.execute("""SELECT p.locator,v.* FROM disclosure_versions v JOIN evidence_passages p ON p.id=v.passage_id
                JOIN source_checks c ON c.id=v.check_id WHERE v.instrument_id=? AND v.published<=? AND v.first_seen<=?
                AND c.status='ok' AND c.finished_at<=? AND substr(v.published,1,10)>=?""",
                (e["listing"],stamp,stamp,stamp,e["end"])):
            meta=json.loads(v["locator"])
            if v["route"]=="sec_index" and (meta["form"] in ("10-Q","10-Q/A","10-K","10-K/A") and meta.get("report_period")==e["end"]
                    or meta["form"].startswith("8-K") and "2.02" in meta.get("items","") and
                    v["published"][:10]<=str(end+timedelta(days=150))):
                _enqueue(db,e["id"],e["listing"],v["original_url"],dict(meta,kind="filing"),stamp)
            elif v["route"]=="issuer_news" and _registered(v["original_url"],cik) and "financial results" in v["title"].lower():
                _enqueue(db,e["id"],e["listing"],v["original_url"],issuer_notice(cik,v["title"],v["published"]),stamp)


def _publication(url,body,meta):
    if meta.get("published"):
        return meta["published"]
    p=urlsplit(url)
    if p.netloc==HOSTS[HD]:
        match=re.search(r"/(\d\d)-(\d\d)-(\d{4})-",p.path)
        if match:
            return str(date(int(match[3]),int(match[1]),int(match[2])))
    if p.netloc==HOSTS[MSFT]:
        m=re.search(r"Redmond,\s*Wash\.\s*[-–—,]?\s*([A-Za-z]+ \d{1,2}, \d{4})"," ".join(body.blocks),re.I)
        if m:
            return datetime.strptime(m[1],"%B %d, %Y").date().isoformat()


def release_period(body):
    """Match the period named by the issuer in the 8-K's earnings-release description."""
    periods=set()
    for paragraph in body.blocks:
        for m in re.finditer(r"(?:quarter|three months|(?:13|14|thirteen|fourteen) weeks)\s+(?:that\s+)?(?:ended|ending)\s+"
                             r"([A-Za-z]+\.?\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2})",paragraph,re.I):
            text=m[1].replace(".","").replace(",","")
            for fmt in ("%B %d %Y","%b %d %Y","%Y-%m-%d"):
                try:
                    periods.add(datetime.strptime(text,fmt).date().isoformat())
                    break
                except ValueError:
                    continue
    return sorted(periods)


def process(db,job,raw,received,*,prior_ends=()):
    """Validate a registered original, then atomically save bytes, facts and its source links."""
    meta=json.loads(job["meta"])
    kind=meta["kind"]
    cik,url=job["cik"],job["url"]
    archive=kind in ("filing","exhibit")
    if archive:
        customer_filings.url_path(url,cik,meta["accession"])
    elif not _registered(url,cik):
        raise ValueError("Unregistered issuer source.")
    body=customer_filings.read(raw,cik,exhibit=kind!="filing")
    pub=_publication(url,body,meta)
    origin="forecast_filing" if archive else "forecast_release"
    links=[]
    if kind=="directory":
        for href,title in body.exhibits:
            link=urljoin(url,href)
            release=_publication(link,body,{}) if _registered(link,cik) else None
            if release and job["start"]<=release<=str(date.fromisoformat(job["end"])+timedelta(days=150)) and re.search(r"(?:quarter.*results|results.*quarter)",title,re.I):
                links.append((link,issuer_notice(cik,title,release)))
    if kind=="filing" and meta["form"].startswith("8-K"):
        periods=release_period(body)
        for href,title in body.exhibits:
            if not re.search(r"99[._-]?0?1\b|earnings.{0,15}release|press.{0,8}release",href+" "+title,re.I):
                continue
            link=urljoin(url,href)
            try:
                customer_filings.url_path(link,cik,meta["accession"])
            except ValueError:
                continue
            links.append((link,dict(meta,kind="exhibit",reported_quarters=periods)))
    held=forecast_review._sources(db,[job["listing"]],cik,received)
    known=set(prior_ends)|{c["financial"]["period_end"] for c in held if evidence.supports_actual(c["financial"],cik)
                          and c["financial"]["duration"]=="standalone_quarter"}
    known.update(r[0] for r in db.execute("SELECT period_end FROM forecast_period_ends WHERE cik=?",(cik,)))
    parser=_parse(raw) if kind!="directory" else None
    ends=_quarter_ends(parser) if parser else set()
    rows=statement_rows(raw,cik,job["start"],job["end"],received,prior_ends=known,accession=meta.get("accession"),parser=parser) if parser else []
    staged=evidence._stage(db,"full",raw,origin=origin)
    with write(db) as seq:
        doc=evidence._save(db,seq,job["listing"],origin,url,meta.get("form","Official issuer release"),staged,rows,received,
            published=pub,precision="day" if pub and len(pub)==10 else "instant" if pub else "unknown",retention="full")
        for locator,excerpt,available,fact in rows:
            if db.execute("SELECT 1 FROM evidence_passages WHERE document_id=? AND locator=?",(doc,locator)).fetchone():
                continue
            passage=evidence.uid("passage")
            db.execute("INSERT INTO evidence_passages VALUES(?,?,?,?,?,?)",(passage,doc,locator,excerpt,available,json.dumps(fact)))
            db.execute("INSERT INTO passage_search(passage_id,text) VALUES(?,?)",(passage,excerpt))
        for end in ends:
            added=db.execute("INSERT OR IGNORE INTO forecast_period_ends VALUES(?,?,?)",(cik,end,doc)).rowcount
            if added:
                db.execute("""UPDATE forecast_source_jobs SET state='queued',due=? WHERE state='done' AND event IN
                    (SELECT id FROM forecast_events WHERE cik=? AND start=?)""",
                    (received,cik,str(date.fromisoformat(end)+timedelta(days=1))))
        for link,detail in links:
            _enqueue(db,job["event"],job["listing"],link,detail,received)
    return doc,len(rows),len(links)


def _dispatch(db,job,stamp):
    kind=json.loads(job["meta"])["kind"]
    if kind in ("index","news_index"):
        route="sec_index" if kind=="index" else "issuer_news"
        if kind=="index" and not providers.sec_contact():
            return "deferred","SEC contact has not been configured.",None
        res=evidence.capture_public(db,universe.instrument(db,job["listing"]),route)
        return res["status"],res.get("message",""),res.get("retry_at")
    doc=db.execute("""SELECT id,instrument_id FROM documents WHERE instrument_id=? AND source_url=? AND retention='full'
        AND (?<>'directory' OR origin NOT IN ('forecast_release','forecast_filing')) ORDER BY commit_seq DESC LIMIT 1""",(job["listing"],job["url"],kind)).fetchone()
    if doc:
        raw=evidence.document_bytes(db,doc["instrument_id"],doc["id"])
        _,n,links=process(db,job,raw,stamp)
        return "done",f"Read retained original, {n} raw cells and {links} linked releases.",None
    parsed=urlsplit(job["url"])
    archive=kind in ("filing","exhibit")
    if archive and not providers.sec_contact():
        return "deferred","SEC contact has not been configured.",None
    if archive:
        customer_filings.url_path(job["url"],job["cik"],json.loads(job["meta"])["accession"])
    elif not _registered(job["url"],job["cik"]):
        raise ValueError("Unregistered source.")
    route="forecast_filing" if archive else "forecast_release"
    receipt=evidence.claim_public(db,job["listing"],route,parsed.netloc,at=stamp)
    if not receipt.get("receipt_id"):
        return "deferred","Publisher cooldown.",receipt.get("retry_at")
    check=receipt["receipt_id"]
    doc=None
    status="error"
    try:
        headers={"User-Agent":"StockInsight/1.0 "+providers.sec_contact()} if archive else {}
        raw=providers._fetch(parsed.netloc,parsed.path,headers=headers,limit=customer_filings.MAX_FILING_BYTES)
        received=forecast_review.clocks(db)[0]
        doc,n,links=process(db,job,raw,received)
        status="ok"
        return "ok" if kind=="directory" else "done",f"Retained original, {n} raw cells and {links} source links.",None
    finally:
        with write(db):
            db.execute("UPDATE source_checks SET status=?,finished_at=?,document_id=?,detail=? WHERE id=?",
                       (status,forecast_review.clocks(db)[0],doc,"Forecast original document check.",check))


def tick(db):
    stamp,_,controlled=forecast_review.clocks(db)
    if controlled or backup.inspecting(db) or not db.execute("SELECT 1 FROM forecast_events WHERE end<=substr(?,1,10) LIMIT 1",(stamp,)).fetchone():
        return
    mark=json.dumps([stamp[:10],*db.execute("""SELECT (SELECT max(rowid) FROM forecast_members),
        (SELECT max(rowid) FROM disclosure_versions WHERE first_seen<=?)""",(stamp,)).fetchone()])
    prior=db.execute("SELECT watermark FROM forecast_discovery").fetchone()
    if not prior or mark!=prior[0]:
        with write(db):
            _seed(db,stamp)
            db.execute("INSERT OR REPLACE INTO forecast_discovery VALUES(1,?)",(mark,))
    job=db.execute("""SELECT j.*,e.start,e.end,e.cik FROM forecast_source_jobs j JOIN forecast_events e ON e.id=j.event
        WHERE j.state<>'done' AND j.due<=? ORDER BY j.due,j.rowid LIMIT 1""",(stamp,)).fetchone()
    if not job:
        return
    with write(db):
        lease=instant((datetime.fromisoformat(stamp)+timedelta(minutes=5)).isoformat())
        if not db.execute("UPDATE forecast_source_jobs SET state='reading',due=? WHERE event=? AND url=? AND due<=? AND state<>'done'",
                          (lease,job["event"],job["url"],stamp)).rowcount:
            return
    try:
        state,detail,retry=_dispatch(db,job,stamp)
    except (OSError,ValueError,providers.SourceError) as exc:
        state,detail,retry="deferred",str(exc),getattr(exc,"retry_at",None)
    due=retry or instant((datetime.fromisoformat(stamp)+timedelta(hours=4)).isoformat())
    with write(db):
        db.execute("UPDATE forecast_source_jobs SET state=?,detail=?,due=? WHERE event=? AND url=? AND due=?",
                   (state,detail,due,job["event"],job["url"],lease))
    return True

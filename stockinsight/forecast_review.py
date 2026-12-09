"""Private, fixed-quarter operating hypotheses and their point-in-time Brier review."""
import calendar
import json
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from zoneinfo import ZoneInfo

from . import backup, evidence, selection
from .db import instant, is_fixture, now, uid, write

SCHEMA = """
CREATE TABLE forecast_cohorts(
 id TEXT PRIMARY KEY, edition TEXT NOT NULL REFERENCES selection_editions, scope TEXT NOT NULL,
 mode TEXT NOT NULL, author TEXT NOT NULL, formed TEXT NOT NULL, recorded TEXT NOT NULL, request_key TEXT UNIQUE NOT NULL);
CREATE TABLE forecast_events(
 id TEXT PRIMARY KEY, cik TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, threshold TEXT NOT NULL,
 deadline TEXT NOT NULL, mode TEXT NOT NULL, author TEXT NOT NULL, formed TEXT NOT NULL, baseline TEXT NOT NULL,
 UNIQUE(cik,start,end,threshold,mode,author));
CREATE TABLE forecast_members(
 cohort TEXT NOT NULL REFERENCES forecast_cohorts, listing TEXT NOT NULL REFERENCES instruments, label TEXT NOT NULL,
 position INTEGER NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, threshold TEXT NOT NULL, deadline TEXT NOT NULL,
 event TEXT REFERENCES forecast_events, gap TEXT, PRIMARY KEY(cohort,listing));
CREATE INDEX forecast_members_event ON forecast_members(event);
CREATE TABLE forecast_notes(
 id TEXT PRIMARY KEY, event TEXT NOT NULL REFERENCES forecast_events, author TEXT NOT NULL, kind TEXT NOT NULL,
 probability TEXT, reason TEXT NOT NULL, next_evidence TEXT NOT NULL, entered TEXT NOT NULL, recorded TEXT NOT NULL,
 request_key TEXT UNIQUE NOT NULL);
CREATE TABLE forecast_verdicts(
 id TEXT PRIMARY KEY, event TEXT NOT NULL REFERENCES forecast_events, stamp TEXT NOT NULL, recorded TEXT NOT NULL,
 body TEXT NOT NULL);
CREATE INDEX forecast_verdict_event ON forecast_verdicts(event);
CREATE TABLE forecast_source_jobs(
 listing TEXT NOT NULL REFERENCES instruments, url TEXT NOT NULL, event TEXT NOT NULL REFERENCES forecast_events,
 due TEXT NOT NULL, state TEXT NOT NULL, detail TEXT NOT NULL, meta TEXT NOT NULL, PRIMARY KEY(event,url));
CREATE TABLE forecast_period_ends(cik TEXT NOT NULL, period_end TEXT NOT NULL, document TEXT NOT NULL REFERENCES documents,
 PRIMARY KEY(cik,period_end,document));
CREATE TABLE forecast_scans(event TEXT PRIMARY KEY REFERENCES forecast_events, watermark TEXT NOT NULL);
CREATE TABLE forecast_discovery(singleton INTEGER PRIMARY KEY, watermark TEXT NOT NULL);
"""
RECHECK_RETAINED = """
UPDATE forecast_source_jobs SET state='queued',due='0001-01-01T00:00:00.000000Z',
 detail='Recheck the retained original for a table caption, units and footnoted consolidated totals.'
 WHERE state='done' AND json_extract(meta,'$.kind') IN ('release','exhibit','filing')
 AND EXISTS(SELECT 1 FROM documents d WHERE d.instrument_id=forecast_source_jobs.listing
 AND d.source_url=forecast_source_jobs.url AND d.retention='full')
 AND NOT EXISTS(SELECT 1 FROM documents d JOIN evidence_passages p ON p.document_id=d.id JOIN forecast_events e
 ON e.id=forecast_source_jobs.event WHERE d.instrument_id=forecast_source_jobs.listing AND d.source_url=forecast_source_jobs.url
 AND json_extract(p.financial,'$.period_start')=e.start AND json_extract(p.financial,'$.period_end')=e.end
 GROUP BY d.id HAVING count(DISTINCT json_extract(p.financial,'$.metric'))>=2);
"""
ZONE = ZoneInfo("America/New_York")
DAY = timedelta(days=1)
MODES = ("prospective", "controlled", "retrospective")


def clocks(db):
    wall = instant(now())
    replay = db.execute("SELECT replay_clock FROM assistant_profile WHERE singleton=1").fetchone()[0]
    return instant(replay) if replay else wall, wall, bool(replay) or is_fixture(db)


def number(value, *, probability=False):
    if not re.fullmatch(r"-?\d{1,4}(?:\.\d{1,8})?", str(value)):
        raise ValueError("Enter a decimal number with up to eight decimal places.")
    value = Decimal(value)
    if probability and not 0 <= value <= 1:
        raise ValueError("Enter a probability between 0 and 1.")
    return format(value.normalize(), "f") if value else "0"


def decimal_display(value, digits=8):
    value = Fraction(value)
    with localcontext() as ctx:
        ctx.prec = 96
        text = format(Decimal(value.numerator) / Decimal(value.denominator), f".{digits}f")
        return text.rstrip("0").rstrip(".") or "0"


def bounds(public):
    if not public:
        return None, None
    if len(public) != 10:
        stamp = instant(public)
        return stamp, stamp
    start = datetime.combine(date.fromisoformat(public), time.min, ZONE)
    return instant(start.isoformat()), instant((start + DAY).isoformat())


def _month_shift(end, delta):
    y, m = divmod(end.year * 12 + end.month - 1 + delta, 12)
    last = calendar.monthrange(y, m + 1)[1]
    day = last if end.day == calendar.monthrange(end.year,end.month)[1] else min(last,end.day)
    return date(y,m+1,day)


def fiscal_slots(start, stamp):
    end = date.fromisoformat(start) - DAY
    formed = datetime.fromisoformat(stamp).astimezone(ZONE).date()
    week_based = (end + DAY).day != 1
    slots = []
    for i in range(800):
        anchor = end - timedelta(weeks=13*i) if week_based else _month_shift(end,-3*i)
        if anchor < formed:
            slots.append(anchor)
        if len(slots) == 8:
            return slots
    raise ValueError("The fiscal period is outside the supported observation horizon.")


def _financial(cells):
    return any(str(c["financial"].get("sic","")).startswith("6") and len(str(c["financial"]["sic"])) == 4
               or c["financial"].get("sector","").lower() in ("financial","financials","financial services")
               for c in cells)


def _statements(cells, cik):
    grouped = defaultdict(lambda: defaultdict(list))
    seen_periods = set()
    for cell in cells:
        f = cell["financial"]
        key = f.get("period_start"), f.get("period_end")
        if all(key):
            seen_periods.add(key)
        if f.get("metric") not in ("operating_income","revenue") or not evidence.supports_actual(f,cik):
            continue
        if (f["duration"], f["basis"], f["share_basis"], f.get("currency")) != ("standalone_quarter","US GAAP","total","USD"):
            continue
        if (f.get("scope","consolidated") not in ("consolidated","company","entity","total") or
                any(f.get(k) for k in ("dimensions","segment","segment_id")) or f.get("consolidated") is False):
            continue
        start,end = evidence._period(f)
        if not 80 <= (end-start).days+1 <= 100:
            continue
        doc = f.get("accession") if cell["origin"] in ("sec","sec_operating") else cell["document_id"]
        pub = cell["filing_public_at"]
        if pub and pub[:10] < key[1]:
            continue
        grouped[key,doc,pub][f["metric"]].append(cell)
    results = defaultdict(list)
    for (period,_,pub), measures in grouped.items():
        if set(measures) != {"revenue","operating_income"}:
            continue
        revenue, income = measures["revenue"], measures["operating_income"]
        for sales in revenue:
            den = selection._amount(sales["financial"])
            if den <= 0:
                continue
            for profit in income:
                rate = 100 * selection._amount(profit["financial"]) / den
                inputs = []
                for c in (profit,sales):
                    source = selection._disclosure(c)
                    source["listing"] = c["listing"]
                    inputs.append(source)
                low,high = bounds(pub)
                results[period].append(dict(rate=str(rate), public=pub, low=low, high=high, inputs=inputs,
                    received=max(sales["received_at"],profit["received_at"])))
    return results,seen_periods


def _sources(db, listings, cik, stamp):
    cells = []
    for listing in sorted(set(listings)):
        try:
            identity,held = selection.held(db,listing,stamp,all_versions=True)
        except ValueError:
            continue
        if identity == cik:
            cells.extend(dict(c,listing=listing) for c in held)
    return cells


def _order(reports, *, latest=False):
    if not reports or any(not r["low"] for r in reports):
        return None
    if latest:
        boundary = max(r["low"] for r in reports)
        possibilities = [r for r in reports if r["high"]>boundary or r["low"]==r["high"]==boundary]
    else:
        boundary = min(r["high"] for r in reports)
        possibilities = [r for r in reports if r["low"]<boundary or r["low"]==boundary and
                         any(x["low"]==x["high"]==boundary for x in reports)]
    if not possibilities:
        return None
    def amounts(r):
        return tuple(Fraction(c["normalized_value"]) for c in r["inputs"])
    if len({amounts(r) for r in possibilities}) != 1:
        return None
    chosen = min(possibilities,key=lambda r:(r["low"],r["received"],r["inputs"][0]["id"]))
    return {**chosen,"low":min(r["low"] for r in possibilities),
            "high":(max if latest else min)(r["high"] for r in possibilities)}


def baseline(cells,cik,start,stamp,threshold):
    statements,_ = _statements(cells,cik)
    slots = []
    n = k = 0
    for anchor in fiscal_slots(start,stamp):
        options = [p for p in statements if abs((date.fromisoformat(p[1])-anchor).days)<=7 and p[1]<start
                   and p[1]<datetime.fromisoformat(stamp).astimezone(ZONE).date().isoformat()]
        report = _order(statements[options[0]],latest=True) if len(options)==1 else None
        if report:
            n += 1
            k += Fraction(report["rate"]) >= Fraction(threshold)
        slots.append(dict(anchor=str(anchor),report=report,period=options[0] if len(options)==1 else None))
    return dict(slots=slots,n=n,k=k,probability=str(Fraction(k+1,n+2)),formed=stamp,author="System · historical frequency")


def _key(data):
    key = data.get("key","")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}",key):
        raise ValueError("Open a fresh form and try again.")
    return key


def draft(db,edition,scope):
    comparison = selection.read(db,edition)
    rows = [dict(r) for r in comparison["rows"] if scope in ("all",r["instrument_id"])]
    if not rows:
        raise ValueError("Choose a member of the frozen comparison.")
    for row in rows:
        current = row.get("margin",{}).get("current") or row.get("current",{})
        last = date.fromisoformat(current.get("period_end",comparison["quarter_end"]))
        end = _month_shift(last,3) if (last+DAY).day==1 else last+timedelta(weeks=13)
        row.update(start=str(last+DAY),end=str(end),deadline=str(end)+"T23:59:59Z")
    return dict(edition=comparison,scope=scope,rows=rows,controlled=clocks(db)[2])


def enroll(db,data):
    with write(db):
        stamp,wall,controlled = clocks(db)
        key = _key(data)
        edition = selection.read(db,data.get("selection",""))
        scope = data.get("scope","all")
        rows = [r for r in edition["rows"] if scope in ("all",r["instrument_id"])]
        if not rows or edition["created_at"]>stamp:
            raise ValueError("Choose an existing frozen comparison and its original members.")
        existing = db.execute("SELECT * FROM forecast_cohorts WHERE request_key=?",(key,)).fetchone()
        if existing:
            if (existing["edition"],existing["scope"])!=(edition["id"],scope):
                raise ValueError("This form was used for another cohort.")
            return existing["id"]
        mode = "controlled" if controlled else "retrospective" if data.get("mode")=="retrospective" else "prospective"
        author = {"owner":"Workspace owner","verification":"Implementation / verification"}.get(data.get("author","owner"))
        if not author:
            raise ValueError("Choose the author of this observation.")
        group = uid("forecast")
        db.execute("INSERT INTO forecast_cohorts VALUES(?,?,?,?,?,?,?,?)",(group,edition["id"],scope,mode,author,stamp,wall,key))
        for row in rows:
            listing = row["instrument_id"]
            def field(name):
                return data.get(name+"_"+listing) or data.get(name,"")
            start,end = field("start"),field("end")
            if not 80 <= (date.fromisoformat(end)-date.fromisoformat(start)).days+1 <= 100:
                raise ValueError("Enter both dates of one standalone fiscal quarter.")
            threshold = number(field("threshold"))
            deadline = instant(field("deadline"))
            cik = row.get("cik")
            gap = None
            event = None
            if not cik:
                gap = "Missing verified issuer identity."
            else:
                cells = _sources(db,[listing],cik,stamp)
                if _financial(cells) or "nonfinancial issuers" in row.get("margin_gap",""):
                    gap = "Financial issuer outside this consolidated operating-margin protocol."
                else:
                    found = db.execute("""SELECT id,deadline FROM forecast_events WHERE
                        (cik,start,end,threshold,mode,author)=(?,?,?,?,?,?)""",(cik,start,end,threshold,mode,author)).fetchone()
                    if found:
                        if found["deadline"]!=deadline:
                            raise ValueError("This issuer and quarter already have a locked deadline for this threshold.")
                        event = found["id"]
                    else:
                        event = uid("event")
                        base = baseline(cells,cik,start,stamp,threshold)
                        db.execute("INSERT INTO forecast_events VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (event,cik,start,end,threshold,deadline,mode,author,stamp,json.dumps(base)))
            db.execute("INSERT INTO forecast_members VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (group,listing,row["label"],row["position"],start,end,threshold,deadline,event,gap))
    return group


def note(db,event,data):
    key = _key(data)
    kind = data.get("kind")
    if kind not in ("forecast","abstain","withdraw","reflection"):
        raise ValueError("Choose a forecast, abstention, withdrawal or reflection.")
    reason,follow = (data.get(k,"").strip() for k in ("reason","next_evidence"))
    if not reason or len(reason)>3000 or len(follow)>3000 or (kind=="forecast" and not follow):
        raise ValueError("Include your reason and, for a forecast, the evidence that would change your mind.")
    probability = number(data.get("probability"),probability=True) if kind=="forecast" else None
    with write(db):
        stamp,wall,controlled = clocks(db)
        row = db.execute("SELECT * FROM forecast_events WHERE id=?",(event,)).fetchone()
        if not row or (row["mode"]=="controlled") != controlled or stamp<row["formed"]:
            raise ValueError("Open an event in its original clock environment.")
        existing = db.execute("SELECT * FROM forecast_notes WHERE request_key=?",(key,)).fetchone()
        values = (event,row["author"],kind,probability,reason,follow)
        if existing:
            if tuple(existing[k] for k in ("event","author","kind","probability","reason","next_evidence"))!=values:
                raise ValueError("This form was previously used for a different note.")
            return existing["id"]
        ident = uid("note")
        db.execute("INSERT INTO forecast_notes VALUES(?,?,?,?,?,?,?,?,?,?)",(ident,*values,stamp,wall,key))
    return ident


def _verdict(event,cells):
    reports,seen = _statements(cells,event["cik"])
    period = (event["start"],event["end"])
    options = sorted(reports.get(period,[]),key=lambda r:(r["low"] or "", r["inputs"][0]["id"],r["inputs"][1]["id"]))
    first,latest = _order(options),_order(options,latest=True)
    state = ("closed" if first else "uncertain" if options else "gap" if period in seen else "pending")
    return dict(state=state,first=first,latest=latest,sources=options)


def _unverified_releases(db,event,verdict,jobs):
    from . import customer_filings, forecast_sources
    verified={c["accession"] for r in verdict["sources"] for c in r["inputs"] if c["accession"]}
    originals={c["source_url"] for r in verdict["sources"] for c in r["inputs"]}
    blocked=[]
    for job in jobs:
        meta=json.loads(job["meta"])
        if job["url"] in originals or meta.get("accession") in verified:
            continue
        if meta["kind"]=="release" and not meta.get("title"):
            meta.update(forecast_sources.held_notice(db,job,event["cik"]))
        if not meta.get("published"):
            continue
        low,_=bounds(meta["published"])
        first=verdict["first"]
        if first and low>first["high"]:
            continue
        periods=meta.get("reported_quarters")
        if periods is None and meta["kind"]=="exhibit":
            cover=db.execute("""SELECT d.id FROM documents d WHERE d.instrument_id=? AND d.source_url=? AND
                d.retention='full' ORDER BY d.commit_seq DESC LIMIT 1""",(job["listing"],meta.get("link"))).fetchone()
            if cover:
                try:
                    body=customer_filings.read(evidence.document_bytes(db,job["listing"],cover[0]),event["cik"])
                    periods=forecast_sources.release_period(body)
                except (ValueError,OSError):
                    pass
        if event["end"] in (periods or []) or meta.get("report_period")==event["end"] and not periods:
            blocked.append(dict(url=job["url"],public=meta["published"],accession=meta.get("accession"),
                                title=meta.get("title") or "Earnings exhibit "+meta.get("accession","")))
    return blocked


def tick(db):
    if backup.inspecting(db):
        return
    stamp,wall,controlled = clocks(db)
    changed = 0
    for event in db.execute("SELECT * FROM forecast_events WHERE (mode='controlled')=? ORDER BY rowid",(controlled,)).fetchall():
        listings = [r[0] for r in db.execute("SELECT DISTINCT listing FROM forecast_members WHERE event=?",(event["id"],))]
        mark=db.execute("""SELECT coalesce(max(d.commit_seq),0),count(DISTINCT d.id),max(p.available_at),max(s.finished_at)
            FROM forecast_members m JOIN documents d ON d.instrument_id=m.listing JOIN commits c ON c.seq=d.commit_seq
            LEFT JOIN evidence_passages p ON p.document_id=d.id AND p.available_at<=?
            LEFT JOIN source_checks s ON s.document_id=d.id AND s.finished_at<=?
            WHERE m.event=? AND d.received_at<=? AND c.committed_at<=?""",(stamp,stamp,event["id"],stamp,stamp)).fetchone()
        jobs=db.execute("""SELECT listing,url,meta,state FROM forecast_source_jobs WHERE event=?
            AND json_extract(meta,'$.kind') IN ('exhibit','release') ORDER BY url""",(event["id"],)).fetchall()
        watermark=json.dumps([list(mark),listings,stamp[:10],[list(j) for j in jobs]])
        scanned=db.execute("SELECT watermark FROM forecast_scans WHERE event=?",(event["id"],)).fetchone()
        if scanned and scanned[0]==watermark:
            continue
        result = _verdict(event,_sources(db,listings,event["cik"],stamp))
        missing=_unverified_releases(db,event,result,jobs)
        if missing:
            result.update(state="uncertain",first=None,unverified=missing)
        body = json.dumps(result,sort_keys=True)
        previous = db.execute("SELECT body FROM forecast_verdicts WHERE event=? ORDER BY rowid DESC LIMIT 1",(event["id"],)).fetchone()
        with write(db):
            db.execute("INSERT OR REPLACE INTO forecast_scans VALUES(?,?)",(event["id"],watermark))
            if (not previous and result["state"]=="pending") or previous and previous[0]==body:
                continue
            last = db.execute("SELECT body FROM forecast_verdicts WHERE event=? ORDER BY rowid DESC LIMIT 1",(event["id"],)).fetchone()
            if not last or last[0]!=body:
                db.execute("INSERT INTO forecast_verdicts VALUES(?,?,?,?,?)",(uid("verdict"),event["id"],stamp,wall,body))
                changed += 1
    return changed


def result(db,ident,revision=None):
    e = db.execute("SELECT * FROM forecast_events WHERE id=?",(ident,)).fetchone()
    if not e:
        raise ValueError("Unknown quarterly observation.")
    item = dict(e)
    base = item["baseline"] = json.loads(item["baseline"])
    history = list(db.execute("SELECT id,stamp,recorded FROM forecast_verdicts WHERE event=? ORDER BY rowid DESC",(ident,)))
    if revision and revision not in {r["id"] for r in history}:
        raise ValueError("Unknown verdict version.")
    ref = revision or (history[0]["id"] if history else None)
    v = json.loads(db.execute("SELECT body FROM forecast_verdicts WHERE id=?",(ref,)).fetchone()[0]) if ref else dict(state="pending",first=None,latest=None,sources=[])
    notes = [dict(r) for r in db.execute("SELECT * FROM forecast_notes WHERE event=? ORDER BY entered,rowid",(ident,))]
    first = v["first"]
    effective = None
    for n in notes:
        t = n["entered"]
        if n["kind"]!="forecast":
            continue
        if t>=e["deadline"] or first and (t >= first["high"] or t >=first["received"]):
            n["eligibility"] = "late"
        elif first and t>=first["low"] or v["state"]=="uncertain":
            n["eligibility"] = "publication order uncertain"
        elif effective:
            n["eligibility"] = "later version"
        else:
            n["eligibility"] = "first eligible"
            effective = n
    outcome = int(Fraction(first["rate"])>=Fraction(e["threshold"])) if first else None
    personal = (Fraction(effective["probability"])-outcome)**2 if first and effective else None
    reference = (Fraction(base["probability"])-outcome)**2 if first and base["n"]>=4 else None
    item.update(v,history=history,revision=ref,notes=notes,effective=effective,outcome=outcome,
        delta=str(Fraction(first["rate"])-Fraction(e["threshold"])) if first else None,
        personal_loss=personal,baseline_loss=reference,paired=personal is not None and reference is not None,
        links=db.execute("""SELECT m.*,g.edition FROM forecast_members m JOIN forecast_cohorts g ON g.id=m.cohort
            WHERE m.event=? ORDER BY g.rowid,m.position""",(ident,)).fetchall())
    item["coverage"] = db.execute("SELECT url,state,detail FROM forecast_source_jobs WHERE event=? ORDER BY url",(ident,)).fetchall()
    return item


def dashboard(db,cohort=None):
    groups = [dict(r) for r in db.execute("SELECT * FROM forecast_cohorts ORDER BY rowid DESC")]
    if cohort and not any(g["id"]==cohort for g in groups):
        raise ValueError("Unknown forecast group.")
    members = [dict(r) for r in db.execute("""SELECT m.*,g.mode,g.author FROM forecast_members m
        JOIN forecast_cohorts g ON g.id=m.cohort WHERE (? IS NULL OR m.cohort=?) ORDER BY g.rowid DESC,m.position""",(cohort,cohort))]
    events = {i:result(db,i) for i in dict.fromkeys(r["event"] for r in members if r["event"])}
    summaries = []
    for mode,author in dict.fromkeys((m["mode"],m["author"]) for m in members):
        enrolled = [m for m in members if (m["mode"],m["author"])==(mode,author)]
        items = [e for e in events.values() if (e["mode"],e["author"])==(mode,author)]
        pairs = [e for e in items if e["paired"]]
        stamp = clocks(db)[0]
        summaries.append(dict(mode=mode,author=author,listings=len(enrolled),events=len(items),
            abstained=sum(any(n["kind"]=="abstain" for n in e["notes"]) for e in items),
            late=sum(any(n.get("eligibility")=="late" for n in e["notes"]) for e in items),
            missed=sum(not e["notes"] and (e["deadline"]<=stamp or e["first"] is not None) for e in items),
            pending=sum(e["state"]=="pending" for e in items),
            gaps=sum(bool(m["gap"]) for m in enrolled)+sum(e["state"] in ("gap","uncertain") or e["baseline"]["n"]<4 for e in items),
            closed=sum(e["state"]=="closed" for e in items),paired=len(pairs),
            personal=sum(e["personal_loss"] for e in pairs)/len(pairs) if pairs else None,
            reference=sum(e["baseline_loss"] for e in pairs)/len(pairs) if pairs else None))
    return dict(groups=groups,members=members,events=events,summaries=summaries)

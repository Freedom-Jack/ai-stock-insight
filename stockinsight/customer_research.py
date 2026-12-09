"""Standing major-customer research, frozen disclosures and explicit local follow-up."""
import hashlib
import json
import re
import time
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import urljoin, urlsplit

from . import backup, customer_filings, disclosures, evidence, filing_passages, goals, proactive
from . import providers, question_sources, questions, sec_directory, universe
from .db import instant, is_fixture, now, uid, write


SCHEMA = """
CREATE TABLE customer_scope(plan TEXT PRIMARY KEY REFERENCES goal_plans, since TEXT NOT NULL);
CREATE TABLE customer_tasks(
 id TEXT PRIMARY KEY, plan TEXT NOT NULL REFERENCES goal_plans, listing TEXT NOT NULL REFERENCES instruments,
 cik TEXT NOT NULL, kind TEXT NOT NULL, accession TEXT NOT NULL, url TEXT NOT NULL, published TEXT NOT NULL,
 period TEXT, source TEXT, lead TEXT, state TEXT NOT NULL, due TEXT NOT NULL, detail TEXT NOT NULL,
 claim TEXT, attempts INTEGER NOT NULL DEFAULT 0, check_id TEXT REFERENCES source_checks,
 received TEXT, finished TEXT, document TEXT REFERENCES documents);
CREATE INDEX customer_task_due ON customer_tasks(state,due);
CREATE TABLE customer_leads(
 id TEXT PRIMARY KEY, listing TEXT NOT NULL REFERENCES instruments, subject TEXT NOT NULL, period TEXT NOT NULL,
 latest TEXT, decision TEXT NOT NULL DEFAULT 'open', dismissed_signature TEXT, adopted_at TEXT, next_check TEXT,
 UNIQUE(listing,subject,period));
CREATE TABLE customer_versions(
 id TEXT PRIMARY KEY, lead TEXT NOT NULL REFERENCES customer_leads, task TEXT NOT NULL REFERENCES customer_tasks,
 signature TEXT NOT NULL, facts TEXT NOT NULL, passage TEXT NOT NULL REFERENCES evidence_passages,
 edition TEXT REFERENCES question_editions(edition), made_at TEXT NOT NULL, UNIQUE(lead,task));
CREATE TABLE customer_followups(
 task TEXT PRIMARY KEY REFERENCES customer_tasks, version TEXT NOT NULL REFERENCES customer_versions,
 passage TEXT REFERENCES evidence_passages, published TEXT, received TEXT, detail TEXT NOT NULL);
"""
OBJECTIVE = "Look for major publicly listed customers named in these companies' annual filings."


def requested(objective):
    return bool(re.search(r"\b(?:major|largest|key|principal|significant|listed|public)\b.{0,65}\bcustomers?\b"
                          r"|\bcustomer concentration\b|(?:主要|重要|上市|最大).{0,12}客户",objective,re.I))


def _key(*parts):
    return questions.ref("customer", *parts)


def _shift(stamp,**delta):
    return instant((datetime.fromisoformat(stamp)+timedelta(**delta)).isoformat())


def _default_since(stamp):
    return _shift(stamp,days=-400)[:10]


def start(db,data,*,at=None):
    stamp=instant(at or now())
    since=data.get("since") or _default_since(stamp)
    if date.fromisoformat(since).isoformat()!=since or since>stamp[:10]:
        raise ValueError("Choose a filing start date on or before today.")
    plan=goals.save(db,{**data,"objective":data.get("objective") or OBJECTIVE},at=stamp)
    with write(db):
        db.execute("INSERT OR IGNORE INTO customer_scope VALUES(?,?)",(plan,since))
    return plan


def _plans(db):
    return [p for p in goals.active(db) if requested(p["objective"]) or
            db.execute("SELECT 1 FROM customer_scope WHERE plan=?",(p["id"],)).fetchone()]


def _queue(db,stamp):
    inserts=[]
    for p in _plans(db):
        setting=db.execute("SELECT since FROM customer_scope WHERE plan=?",(p["id"],)).fetchone()
        since=setting[0] if setting else _default_since(p["created_at"])
        for listing in goals.listings(db,p["scope"]):
            if not listing.get("cik"):
                continue
            for row in db.execute("""SELECT v.*,ep.locator FROM disclosure_versions v JOIN evidence_passages ep ON ep.id=v.passage_id
                JOIN source_checks sc ON sc.id=v.check_id WHERE v.instrument_id=? AND v.route='sec_index'
                AND v.form IN ('10-K','10-K/A') AND substr(v.published,1,10)>=? AND v.published<=? AND v.first_seen<=?
                AND sc.status='ok' AND sc.finished_at<=? AND NOT EXISTS(SELECT 1 FROM customer_tasks t WHERE
                t.kind='annual' AND t.listing=v.instrument_id AND t.accession=v.external_id AND t.state<>'closed')
                ORDER BY v.published,v.external_id""",(listing["id"],since,stamp,stamp,stamp)):
                meta=json.loads(row["locator"])
                inserts.append((_key("annual",listing["id"],row["external_id"]),p["id"],listing["id"],listing["cik"],"annual",
                    row["external_id"],row["original_url"],row["published"],meta.get("report_period"),row["passage_id"],None,stamp))
    if inserts:
        with write(db):
            db.executemany("""INSERT INTO customer_tasks(id,plan,listing,cik,kind,accession,url,published,period,source,lead,
                       state,due,detail) VALUES(?,?,?,?,?,?,?,?,?,?,?,'queued',?,'Awaiting the official filing body.')
                       ON CONFLICT(id) DO UPDATE SET state='queued',plan=excluded.plan,due=excluded.due,detail=excluded.detail
                       WHERE customer_tasks.state='closed'""",inserts)


def _eligible(db,task):
    plan=db.execute("SELECT * FROM goal_plans WHERE id=?",(task["plan"],)).fetchone()
    if not plan:
        return None
    if task["kind"]=="annual" and (plan["ended_at"] or task["listing"] not in {r["id"] for r in goals.listings(db,plan["scope"])}):
        return None
    if task["kind"]=="tracking" and not db.execute("SELECT 1 FROM customer_leads WHERE id=? AND decision='adopted'",(task["lead"],)).fetchone():
        return None
    return plan


def _pause(db,task,state,due,reason):
    db.execute("UPDATE customer_tasks SET state=?,due=?,detail=?,claim=NULL WHERE id=?",(state,due,reason,task["id"]))


def _reserve(db,task,stamp):
    _, next_allowance = proactive._budget_window(stamp)
    with write(db):
        row=db.execute("SELECT * FROM customer_tasks WHERE id=? AND due<=?",(task["id"],stamp)).fetchone()
        if not row or row["state"] in ("done","closed","waiting"):
            return
        if row["state"]=="reading" and row["check_id"]:
            db.execute("UPDATE source_checks SET status='unavailable',finished_at=?,detail='Interrupted source attempt.' WHERE id=? AND status='running'",
                       (stamp,row["check_id"]))
        plan=_eligible(db,row)
        if not plan and row["kind"]=="annual":
            plan=next((p for p in _plans(db) if row["listing"] in {i["id"] for i in goals.listings(db,p["scope"])}),None)
            if plan:
                db.execute("UPDATE customer_tasks SET plan=? WHERE id=?",(plan["id"],row["id"]))
        if not plan:
            _pause(db,task,"closed",stamp,"The standing instruction or its listing is no longer active.")
            return
        if not proactive.budget_available(db,plan["goal_id"],plan["daily_limit"],stamp):
            _pause(db,task,"deferred",next_allowance,"Daily research allowance reached. Retry after midnight Eastern time.")
            return
        token=uid("lease")
        db.execute("UPDATE customer_tasks SET state='reading',claim=?,due=?,detail='Reading the official source.' WHERE id=?",
                   (token,_shift(stamp,minutes=5),task["id"]))
    return token


def _receipt(db,task,claim,stamp):
    origin="sec_customer_filing" if task["kind"]=="annual" else "sec_customer_counterparty"
    result=evidence.claim_public(db,task["listing"],origin,filing_passages.ARCHIVE_HOST,at=stamp)
    with write(db):
        if not db.execute("SELECT 1 FROM customer_tasks WHERE id=? AND claim=?",(task["id"],claim)).fetchone():
            return
        if not result.get("receipt_id"):
            _pause(db,task,"deferred",result.get("retry_at") or _shift(stamp,seconds=5),result.get("message") or "Publisher retry window.")
            return
        check=result["receipt_id"]
        plan=_eligible(db,task)
        if not plan or not proactive.budget_available(db,plan["goal_id"],plan["daily_limit"],stamp):
            db.execute("UPDATE source_checks SET status='unavailable',finished_at=?,detail='Deferred before requesting source.' WHERE id=?",(stamp,check))
            _, next_allowance = proactive._budget_window(stamp)
            _pause(db,task,"deferred",next_allowance,"Research allowance or instruction changed.")
            return
        attempt=task["attempts"]+1
        dispatch=_key("dispatch",task["id"])
        db.execute("""INSERT INTO goal_dispatch(id,plan_id,trigger_key,kind,state,ready_at,attempts,detail)
                 VALUES(?,?,?,'customer_research','source_read',?,?,'Official customer research filing')
                 ON CONFLICT(id) DO UPDATE SET state='source_read',attempts=excluded.attempts""",(dispatch,plan["id"],dispatch,stamp,attempt))
        db.execute("INSERT INTO goal_runtime_usage VALUES(?,?,?,'official_filing')",(dispatch,attempt,stamp))
        db.execute("UPDATE customer_tasks SET attempts=?,check_id=? WHERE id=?",(attempt,check,task["id"]))
        return check


def _annual(task,headers,db,clock):
    raw=customer_filings.fetch(task["url"],task["cik"],task["accession"],headers)
    received=clock()
    body=customer_filings.read(raw,task["cik"],annual=True)
    period=customer_filings.report_period(body,task["period"])
    if not period:
        raise ValueError("The verified filing did not establish its fiscal period end.")
    directory_check=db.execute("""SELECT id,finished_at,detail FROM source_checks WHERE provider='sec_directory'
             AND status='ok' ORDER BY finished_at DESC,rowid DESC LIMIT 1""").fetchone()
    # The current directory is a dated identity observation, not a historical
    # listing. Never use a directory from after the clock of an archived replay.
    index=(db.execute("SELECT cik,name FROM sec_directory_listings ORDER BY cik,name").fetchall()
           if directory_check and directory_check["finished_at"]<=received else [])
    coverage={}
    items=customer_filings.customers(body,task["cik"],index,period,coverage=coverage)
    for item in items:
        if item["identities"] and directory_check:
            item["directory_at"]=directory_check["finished_at"]
            item["directory_check"]=directory_check["id"]
            item["directory_source"]=sec_directory.URL
    return raw,received,items,period,coverage


def _customer_report(task,headers,stamp,clock):
    raw=providers._fetch(providers.SEC_HOST,"/submissions/CIK"+task["cik"]+".json",headers=headers,limit=filing_passages.INDEX_LIMIT)
    rows=disclosures.index_rows(raw,stamp,task["cik"])
    filings=[json.loads(r[0]) for r in rows]
    after=task["published"]
    filings=sorted((m for m in filings if m["published"]>after and (m["form"] in ("10-Q","10-K") or
                   m["form"] in ("8-K","8-K/A") and "2.02" in m["items"])),key=lambda m:(m["published"],m["accession"]))
    if not filings:
        return None
    meta=filings[0]
    time.sleep(1.05)
    url=meta["link"]
    raw=customer_filings.fetch(url,task["cik"],meta["accession"],headers)
    body=customer_filings.read(raw,task["cik"])
    found=customer_filings.follow_passage(body)
    if not found and meta["form"].startswith("8-K"):
        for href,title in body.exhibits:
            if not re.search(r"99[._-]?0?1\b|earnings.{0,15}release|press.{0,8}release",href+" "+title,re.I):
                continue
            candidate=urljoin(url,href)
            try:
                customer_filings.url_path(candidate,task["cik"],meta["accession"])
            except ValueError:
                continue
            time.sleep(1.05)
            raw=customer_filings.fetch(candidate,task["cik"],meta["accession"],headers)
            url=candidate
            found=customer_filings.follow_passage(customer_filings.read(raw,task["cik"],exhibit=True))
            break
    return raw,url,meta,found,clock()


def _version(db,task,item,passage,locator,stamp):
    subject=item["cik"] or item["name"].casefold()
    lead=_key(task["listing"],subject,item["period"])
    facts=json.dumps(item,ensure_ascii=False,sort_keys=True)
    material=[item["kind"],subject,item["period"],item["rates"],item.get("rate_modifiers",{}),item["denominator"].casefold(),
              bool(re.search(r"\baffiliates\b|\bsubsidiar",item["quote"],re.I))]
    if not item["rates"]:
        material.append(" ".join(item["quote"].casefold().split()))
    signature=hashlib.sha256(json.dumps(material,sort_keys=True).encode()).hexdigest()
    db.execute("INSERT OR IGNORE INTO customer_leads(id,listing,subject,period) VALUES(?,?,?,?)",(lead,task["listing"],subject,item["period"]))
    old=db.execute("""SELECT v.signature,v.edition,t.published FROM customer_leads l JOIN customer_versions v ON v.id=l.latest
                      JOIN customer_tasks t ON t.id=v.task WHERE l.id=?""",(lead,)).fetchone()
    edition=old["edition"] if old else None
    current=not old or task["published"]>=old["published"]
    changed=not old or old["signature"]!=signature
    version=_key(lead,task["id"])
    if current and changed and item["kind"]=="confirmed":
        issuer=universe.instrument(db,task["listing"])["ticker"]
        name=item["identities"][item["cik"]]
        summary=describe(item,issuer)
        edition=question_sources.narrative(db,topic=lead,source=version,title=f"{issuer} named {name} as a major customer",
            subjects=[issuer,name],as_of=stamp,finished=stamp,summary=summary,
            citations=[dict(id=passage,title="Filed annual report",locator=locator,
                text=item["quote"],source_url=task["url"],published_at=task["published"])],
            checks=[f"What did {name} subsequently report about its own inventory or sales?"],
            gaps=["Customer-wide results do not establish orders from this supplier."],scope="desk",attention="lead",trial=False)
    db.execute("INSERT OR IGNORE INTO customer_versions VALUES(?,?,?,?,?,?,?,?)",(version,lead,task["id"],signature,facts,passage,edition,stamp))
    if current:
        db.execute("""UPDATE customer_leads SET latest=?,decision=CASE WHEN decision='dismissed' AND dismissed_signature<>?
                   THEN 'open' ELSE decision END WHERE id=?""",(version,signature,lead))


def describe(item,issuer):
    modifiers=item.get("rate_modifiers",{})
    rates=", ".join(f"{y}: {modifiers.get(y,'')} {p}%".replace(":  ",": ") for y,p in sorted(item["rates"].items(),reverse=True))
    name=item["name"] if item["kind"]!="anonymous" else "An unnamed customer"
    years=sorted(item["rates"],reverse=True)
    trend=""
    if (len(years)>=2 and int(years[0])-int(years[1])==1
            and all(modifiers.get(y,"") in ("","approximately","about","roughly") for y in years[:2])):
        difference=Decimal(item["rates"][years[0]])-Decimal(item["rates"][years[1]])
        trend=(f" The disclosed share was unchanged from {years[1]} to {years[0]}." if not difference else
               f" The share {'rose' if difference>0 else 'fell'} by {abs(difference)} percentage points from {years[1]} to {years[0]}.")
    return f"{name} buys from {issuer}. {issuer}'s {item['denominator']} attributable to this customer" + (
        " · "+rates+"."+trend if rates else " · the cited wording does not establish a separate percentage for this fiscal year.")


def _finish(db,task,claim,check,payload,stamp,error=None,staged=None):
    with write(db) as seq:
        if not db.execute("SELECT 1 FROM customer_tasks WHERE id=? AND claim=?",(task["id"],claim)).fetchone():
            return
        state,detail,due="done","Completed source review.",stamp
        doc=received=None
        if error:
            state="deferred"
            due=getattr(error,"retry_at",None) or _shift(stamp,minutes=min(360,15*2**min(task["attempts"],4)))
            detail=str(error)[:350]
        elif not _eligible(db,task):
            state,detail="closed","The research scope changed while reading."
        elif task["kind"]=="annual":
            raw,received,items,period,coverage=payload
            origin="sec_customer_filing"
            def locator(item):
                return (f"SEC {task['accession']} · paragraph {item['block']+1} · "
                        f"characters {item['start']+1}–{item['end']}")
            quotes={locator(item):item["quote"] for item in items}
            rows=[(location,quote,received,None) for location,quote in quotes.items()]
            doc=evidence._save(db,seq,task["listing"],origin,task["url"],"Filed annual report · "+task["accession"],
                staged,rows,received,published=task["published"],precision="SEC index",retention="full")
            passages={r["locator"]:r["id"] for r in db.execute("SELECT id,locator FROM evidence_passages WHERE document_id=?",(doc,))}
            duplicate=db.execute("""SELECT previous.accession FROM customer_tasks previous JOIN documents a ON a.id=previous.document
                    JOIN documents b ON b.id=? AND a.version_hash=b.version_hash WHERE previous.state='done'
                    AND previous.kind='annual' AND previous.listing=? LIMIT 1""",(doc,task["listing"])).fetchone()
            if duplicate:
                detail=f"Same original bytes as {duplicate[0]}. Counted once."
            else:
                for item in items:
                    location=locator(item)
                    _version(db,task,item,passages[location],location,stamp)
                detail=f"Read the full annual filing. Found {len(items)} customer observations for the period ending {period}."
                if coverage["unresolved_passages"]:
                    detail+=f" Review {coverage['unresolved_passages']} oversized or unallocated passages in the saved original."
        else:
            if payload:
                raw,url,meta,found,received=payload
                origin="sec_customer_counterparty"
                rows=[(f"SEC {meta['accession']} · paragraph {found[0]+1}",found[1],received,None)] if found else []
                doc=evidence._save(db,seq,task["listing"],origin,url,"Customer's own disclosure · "+meta["accession"],
                    staged,rows,received,published=meta["published"],precision=meta["precision"],retention="full")
                passage=db.execute("SELECT id FROM evidence_passages WHERE document_id=? LIMIT 1",(doc,)).fetchone()
                detail="Customer-wide inventory or sales; orders from the original issuer remain unknown." if found else "No separate inventory or sales passage established."
                db.execute("UPDATE customer_followups SET passage=?,published=?,received=?,detail=? WHERE task=?",
                           (passage[0] if passage else None,meta["published"],received,detail,task["id"]))
            else:
                state,detail="waiting","No later eligible customer disclosure in the SEC recent index as of this check. Recheck on request."
                db.execute("UPDATE customer_followups SET detail=? WHERE task=?",(detail,task["id"]))
            if task["kind"]=="tracking":
                db.execute("UPDATE customer_leads SET next_check=? WHERE id=?",(_shift(stamp,days=1),task["lead"]))
        status=getattr(error,"status","error") if error else "ok"
        db.execute("UPDATE source_checks SET status=?,detail=?,document_id=?,finished_at=?,retry_at=?,commit_seq=? WHERE id=?",
                   (status,detail,doc,stamp,due if error else None,seq,check))
        db.execute("UPDATE customer_tasks SET state=?,detail=?,due=?,received=?,finished=?,document=?,claim=NULL WHERE id=?",
                   (state,detail,due,received,stamp,doc,task["id"]))
        db.execute("UPDATE goal_dispatch SET state=?,ended_at=?,detail=? WHERE id=?",
                   ("source_error" if error else "source_checked",stamp,detail,_key("dispatch",task["id"])))


def tick(db,*,at=None):
    if is_fixture(db) or backup.inspecting(db):
        return
    stamp=instant(at or now())
    clock=(lambda:stamp) if at else now
    _queue(db,stamp)
    for lead in db.execute("""SELECT id FROM customer_leads WHERE decision='adopted' AND next_check<=?
        ORDER BY next_check LIMIT 1""",(stamp,)).fetchall():
        _follow(db,lead["id"],stamp,"tracking")
    task=db.execute("""SELECT * FROM customer_tasks WHERE state IN ('queued','deferred','reading') AND due<=?
        ORDER BY CASE kind WHEN 'once' THEN 0 ELSE 1 END,published,id LIMIT 1""",(stamp,)).fetchone()
    if not task:
        return
    contact=providers.sec_contact()
    if not contact:
        with write(db):
            _pause(db,task,"deferred",_shift(stamp,minutes=15),"The SEC source needs a configured contact on this host.")
        return
    claim=_reserve(db,task,stamp)
    if not claim:
        return
    task=db.execute("SELECT * FROM customer_tasks WHERE id=?",(task["id"],)).fetchone()
    check=_receipt(db,task,claim,stamp)
    if not check:
        return
    headers={"User-Agent":"StockInsight/1.0 "+contact}
    try:
        payload=(_annual(task,headers,db,clock) if task["kind"]=="annual" else _customer_report(task,headers,stamp,clock))
        origin="sec_customer_filing" if task["kind"]=="annual" else "sec_customer_counterparty"
        staged=evidence._stage(db,"full",payload[0],origin=origin) if payload else None
        _finish(db,task,claim,check,payload,clock(),staged=staged)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        _finish(db,task,claim,check,None,clock(),error=exc)
    return task["id"]


def _follow(db,lead,stamp,kind):
    with (nullcontext() if db.in_transaction else write(db)):
        row=db.execute("""SELECT l.latest,v.facts,t.* FROM customer_leads l JOIN customer_versions v ON v.id=l.latest
                   JOIN customer_tasks t ON t.id=v.task WHERE l.id=?""",(lead,)).fetchone()
        if not row or not (cik:=json.loads(row["facts"])["cik"]):
            raise ValueError("The customer's issuer identity must be resolved before checking its filings.")
        last=db.execute("""SELECT max(f.published) FROM customer_followups f JOIN customer_tasks t ON t.id=f.task
                       WHERE t.lead=?""",(lead,)).fetchone()[0]
        after=max(row["published"],last or "") if kind=="tracking" else row["published"]
        task=_key(kind,row["latest"],stamp[:10] if kind=="tracking" else "one")
        db.execute("""INSERT OR IGNORE INTO customer_tasks(id,plan,listing,cik,kind,accession,url,published,lead,state,due,detail)
            VALUES(?,?,?,?,?,'','',?,?,'queued',?,'Awaiting the customer filing index.')""",
            (task,row["plan"],row["listing"],cik,kind,after,lead,stamp))
        db.execute("INSERT OR IGNORE INTO customer_followups(task,version,detail) VALUES(?,?,'Requested customer disclosure.')",(task,row["latest"]))
        if kind=="once":
            db.execute("UPDATE customer_tasks SET state='queued',due=? WHERE id=? AND state='waiting'",(stamp,task))
        else:
            db.execute("UPDATE customer_leads SET next_check=? WHERE id=?",(_shift(stamp,days=1),lead))
        return task


def action(db,command,data,*,at=None):
    stamp=instant(at or now())
    if command=="customer-start":
        start(db,data,at=stamp)
        return "/discovery"
    lead=data.get("lead","")
    with write(db):
        item=db.execute("""SELECT l.*,v.signature,v.facts FROM customer_leads l JOIN customer_versions v ON v.id=l.latest WHERE l.id=?""",(lead,)).fetchone()
        if not item or item["latest"]!=data.get("version"):
            raise ValueError("This discovery changed. Review its current evidence first.")
        if command=="customer-follow":
            _follow(db,lead,stamp,"once")
        elif command=="customer-adopt":
            if not json.loads(item["facts"])["cik"]:
                raise ValueError("Resolve the issuer identity before adopting.")
            db.execute("UPDATE customer_leads SET decision='adopted',adopted_at=coalesce(adopted_at,?),next_check=coalesce(next_check,?) WHERE id=?",(stamp,stamp,lead))
        elif command=="customer-dismiss":
            db.execute("UPDATE customer_leads SET decision='dismissed',dismissed_signature=?,next_check=NULL WHERE id=?",(item["signature"],lead))
            edition=db.execute("SELECT edition FROM customer_versions WHERE id=?",(item["latest"],)).fetchone()[0]
            if edition:
                db.execute("""INSERT INTO question_reviews(question,through_seq) SELECT question,seq FROM question_editions
                           WHERE edition=? ON CONFLICT(question) DO UPDATE SET through_seq=max(through_seq,excluded.through_seq)""",(edition,))
        else:
            raise ValueError("Unknown customer discovery operation.")
    return "/discovery#"+lead


def dashboard(db):
    found=[]
    for row in db.execute("""SELECT l.*,v.facts,v.passage,v.edition,v.made_at,t.published,t.received,t.url,t.document,
             e.question,i.ticker FROM customer_leads l JOIN customer_versions v ON v.id=l.latest JOIN customer_tasks t ON t.id=v.task
             JOIN instruments i ON i.id=l.listing LEFT JOIN question_editions e ON e.edition=v.edition
             ORDER BY v.made_at DESC,l.id"""):
        item=dict(row)
        facts=json.loads(item["facts"])
        item.update(info=facts,summary=describe(facts,item["ticker"]),followers=[],versions=[])
        for f in db.execute("""SELECT f.*,t.state,t.finished,t.due,t.detail AS status,t.document,e.text,d.source_url
                FROM customer_followups f JOIN customer_tasks t ON t.id=f.task LEFT JOIN evidence_passages e ON e.id=f.passage
                LEFT JOIN documents d ON d.id=t.document WHERE t.lead=? ORDER BY t.rowid DESC""",(item["id"],)):
            item["followers"].append(dict(f))
        item["versions"]=[{**dict(v),"info":json.loads(v["facts"])} for v in db.execute("""SELECT v.id,v.made_at,t.accession,t.url,v.facts FROM customer_versions v
                         JOIN customer_tasks t ON t.id=v.task WHERE v.lead=? ORDER BY v.made_at DESC""",(item["id"],))]
        found.append(item)
    tasks=[dict(t) for t in db.execute("""SELECT t.*,i.ticker FROM customer_tasks t JOIN instruments i ON i.id=t.listing
                              ORDER BY coalesce(t.finished,t.due) DESC""")]
    plans=_plans(db)
    scope=[]
    for plan in plans:
        config=db.execute("SELECT since FROM customer_scope WHERE plan=?",(plan["id"],)).fetchone()
        for item in goals.listings(db,plan["scope"]):
            check=db.execute("""SELECT status,finished_at,retry_at,detail FROM source_checks WHERE provider='sec_index'
                               AND instrument_id=? ORDER BY started_at DESC LIMIT 1""",(item["id"],)).fetchone()
            scope.append(dict(name=item["ticker"],since=config[0] if config else _default_since(plan["created_at"]),
                              check=dict(check) if check else None,identified=bool(item.get("cik"))))
    annual=[t for t in tasks if t["kind"]=="annual"]
    counts=dict(indexed=len(annual),read=sum(t["document"] is not None for t in annual),
                extracted=len({v[0] for v in db.execute("SELECT DISTINCT task FROM customer_versions")}),
                pending=sum(t["state"] in ("queued","deferred","reading") for t in annual))
    replay=db.execute("SELECT value FROM question_settings WHERE key='customer_archive_replay'").fetchone()
    return dict(leads=found,tasks=tasks,scope=scope,plans=plans,counts=counts,replayed_at=replay[0] if replay else None,contact=bool(providers.sec_contact()),
                directory=sec_directory.last_check(db),listings=universe.active_instruments(db),
                lists=db.execute("SELECT id,alias FROM watchlist_sources ORDER BY alias").fetchall())

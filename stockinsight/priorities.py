"""The ordinary private desk's reading queue and explicit, reversible reading preferences."""

from datetime import datetime, timedelta
import re

from . import goal_schedule, proactive, questions
from .db import instant, now, write


SCHEMA = """
CREATE TABLE today_postponements(
 question TEXT PRIMARY KEY, edition TEXT NOT NULL REFERENCES question_editions(edition),
 until_at TEXT NOT NULL, timezone TEXT NOT NULL, recorded_at TEXT NOT NULL);
CREATE TABLE goal_reading_editions(
 edition TEXT PRIMARY KEY REFERENCES question_editions(edition), dispatch TEXT NOT NULL UNIQUE REFERENCES goal_dispatch);
CREATE TABLE goal_investigation_choices(
 dispatch TEXT NOT NULL REFERENCES goal_dispatch, attempt INTEGER NOT NULL, reason TEXT NOT NULL,
 competing INTEGER NOT NULL, deadline TEXT, PRIMARY KEY(dispatch,attempt));
"""


def index_existing(db):
    if db.execute("SELECT 1 FROM question_settings WHERE key='goal_reading_links'").fetchone():
        return
    with write(db):
        for row in db.execute("SELECT id FROM goal_dispatch WHERE state='complete'"):
            edition=questions.ref("edition","desk","timeline",row["id"])
            db.execute("""INSERT OR IGNORE INTO goal_reading_editions SELECT edition,? FROM question_editions
                WHERE edition=?""",(row["id"],edition))
        db.execute("INSERT OR IGNORE INTO question_settings VALUES('goal_reading_links','1')")


def local_time(stamp,zone):
    return datetime.fromisoformat(stamp).astimezone(goal_schedule.zone(zone)).strftime("%Y-%m-%d %H:%M %Z")+" ("+zone+")"


def preference(db,action,data,*,at=None):
    stamp=instant(at or now())
    with write(db):
        row=questions.edition(db,data.get("question",""),data.get("edition",""),personal=True)
        if action=="resume-reading":
            db.execute("DELETE FROM today_postponements WHERE question=?",(row["question"],))
            return
        zone=data.get("timezone","").strip()
        tz=goal_schedule.zone(zone)
        wall=datetime.fromisoformat(data.get("until",""))
        if wall.tzinfo is not None or wall.second or wall.microsecond:
            raise ValueError("Choose a local date and minute in the named timezone.")
        until=instant(goal_schedule.civil(wall.date(),wall.strftime("%H:%M"),tz).isoformat())
        if until<=stamp:
            raise ValueError("Choose a future time to revisit this question.")
        db.execute("""INSERT INTO today_postponements VALUES(?,?,?,?,?) ON CONFLICT(question) DO UPDATE SET
            edition=excluded.edition,until_at=excluded.until_at,timezone=excluded.timezone,recorded_at=excluded.recorded_at""",
            (row["question"],row["edition"],until,zone,stamp))


def _commitments(db,stamp):
    # Only the next unresolved occurrence of each active promise can compete for attention.
    return [dict(r) for r in db.execute("""WITH pending AS (
        SELECT g.*,p.objective,p.timezone,p.intent,p.cadence,row_number() OVER
        (PARTITION BY g.plan_id ORDER BY g.due_at) AS n FROM goal_deadlines g JOIN goal_plans p ON p.id=g.plan_id
        WHERE p.ended_at IS NULL AND p.created_at<=? AND g.state IN ('pending','started'))
        SELECT * FROM pending WHERE n=1 ORDER BY due_at,id""",(stamp,))]


def _reading(db,stamp):
    return db.execute("""WITH unseen AS (
        SELECT e.question,e.seq,e.title,e.overview,e.finished,e.attention,e.edition,
        row_number() OVER(PARTITION BY e.question ORDER BY e.finished DESC,e.seq DESC) AS n
        FROM question_editions e LEFT JOIN question_reviews r USING(question) LEFT JOIN question_editions seen ON seen.seq=r.through_seq
        WHERE e.attention<>'quiet' AND e.finished<=? AND (seen.seq IS NULL OR (e.finished,e.seq)>(seen.finished,seen.seq))
        AND e.question NOT IN (SELECT question FROM question_retired_cases))
        SELECT u.*,d.plan_id,link.objective,EXISTS (SELECT 1 FROM question_editions prev WHERE prev.question=u.question
            AND (prev.finished,prev.seq)<(u.finished,u.seq)) AS has_prior,w.id AS watch,w.selection_id,w.instrument_id,w.journal_id,w.label AS ticker,
        w.cancelled_at,w.first_period,pr.state AS watch_state,pr.reason AS watch_reason,
        old.finished AS postponed_at,old.seq AS postponed_seq,s.until_at,s.timezone
        FROM unseen u LEFT JOIN goal_reading_editions ge ON ge.edition=u.edition
        LEFT JOIN question_case_editions ce ON ce.edition=u.edition LEFT JOIN assistant_jobs aj ON aj.id=ce.job_id
        LEFT JOIN goal_dispatch d ON d.id=coalesce(ge.dispatch,aj.dispatch_id) LEFT JOIN goal_plans link ON link.id=d.plan_id
        LEFT JOIN question_editions latest ON latest.question=u.question AND latest.edition IN (SELECT latest_edition FROM selection_reviews)
        LEFT JOIN selection_reviews w ON w.latest_edition=latest.edition
        LEFT JOIN selection_period_reviews pr ON pr.watch=w.id AND pr.period_end=w.first_period
        LEFT JOIN today_postponements s ON s.question=u.question LEFT JOIN question_editions old ON old.edition=s.edition
        WHERE u.n=1 AND link.ended_at IS NULL AND w.cancelled_at IS NULL
        AND (w.id IS NULL OR w.first_period IS NOT NULL) ORDER BY u.finished DESC,u.seq DESC""",(stamp,)).fetchall()


_GENERIC_WORDS=set("""about adopted after also before business changed changes change checkpoint company companies confirm
current data disclosure earnings evidence explain filing financial first from have latest original prior question
release report reported reports research results review show source that their then these this time what when where which with would""".split())
_CHANGE=re.compile(r"\b(?:rose|fell|grew|increas\w*|decreas\w*|revis\w*|rais\w*|lower\w*|compared|"
                   r"previous\w*|earlier|formerly|instead|expected|forecast\w*|estimat\w*|postpon\w*|cancel\w*|resum\w*|suspend\w*)\b",re.I)
_FOLLOWING=re.compile(r"^(?:earlier|formerly|previous(?:ly)?|prior|this (?:compares|change|increase|decrease)|"
                      r"the (?:previous|prior|change|increase|decrease)|it (?:had|was)|(?:management|the company|the issuer) "
                      r"(?:had|previously|attribute\w*|explained)|because|due to)\b",re.I)
_ATTRIBUTION=re.compile(r"\b(?:attribut\w*|ascrib\w*)\s+(.{1,120}?)\s+to\b",re.I)
_CAUSE=re.compile(r"\b(?:because|due to|owing to|driven by|reflect(?:s|ed|ing)|attribut\w*|ascrib\w*|result(?:ed|ing) from|as a result of|"
                  r"as (?!of\b|at\b|compared\b|previously\b)(?:[\w-]+\s+){1,4}(?:were|was|had|have|are|fell|rose|grew|[a-z]+ed))\b",re.I)
_ESTIMATE=re.compile(r"\b(?:forecast\w*|guidance|budget(?:ed)?|outlook|estimat(?:e[ds]?|ion)|project(?:ed|ion))\b",re.I)
_MONEY=re.compile(r"[$€£¥]\s*[-(]?\d|\b\d[\d.,]*\s*(?:%|million|billion|thousand|percent|basis points)\b",re.I)
_FIGURE_END=re.compile(r"(?:[$€£¥]\s*-?[\d,.]+|\d[\d.,]*\s*(?:%|million|billion|thousand|percent|basis points))"
                       r"(?:\s+(?:(?:in|for|as of|at|during|through)\s+)?(?:the\s+)?"
                       r"(?:(?:same|this|last|current|prior|previous|preceding|first|second|third|fourth|fiscal|calendar)\s+)*"
                       r"(?:quarter|period|year|month|week|Q[1-4]|[12]\d{3})(?:[- ]end)?(?:\s+(?:of\s+)?[12]\d{3})?)?[.,;:)]*$",re.I)
_MEASURES=set("allowance asset backlog borrowing capital cash charge cost debt dividend earnings expense income inventory liability loss margin provision receivable reserve revenue sale volume warranty".split())


def _terms(text):
    words=set()
    for word in re.findall(r"[a-z]{3,}|[\u4e00-\u9fff]{2,}",text.casefold()):
        if word in _GENERIC_WORDS:
            continue
        words.add(word[:-3]+"y" if word.endswith("ies") else word[:-1] if word.endswith("s") else word)
    return words


def _same_item(anchor,other,topic):
    left,right=_terms(anchor),_terms(other)
    # A comparison without a named measure refers back to its subject. A named,
    # different measure needs its own evidence even when it immediately follows.
    measures=right & _MEASURES
    return not measures or bool(left & measures) or bool(topic & right & left)


def _comparison_sentence(sentence):
    return bool(_FOLLOWING.search(sentence) or (_ESTIMATE.search(sentence) and _MONEY.search(sentence)))


def _explains_item(anchor,sentence,topic):
    marker=_CAUSE.search(sentence)
    if not marker:
        return False
    # Identify what management explained before considering the cause. The
    # cause itself often names another account (e.g. parts cost for a reserve).
    attribution=_ATTRIBUTION.search(sentence)
    effect=attribution[1] if attribution else sentence[:marker.start()]
    if not effect.strip() or re.fullmatch(r"(?:it|(?:this|that|the) (?:change|increase|decrease|movement|difference|decline|rise))"
                                          r"(?:\s+(?:is|was|has been))?\s*",effect.strip(),re.I):
        return True
    return bool(_terms(effect) & _terms(anchor) & (_MEASURES | topic))


def _source_links(db,row,objective):
    earlier=db.execute("""SELECT edition FROM question_editions WHERE question=? AND (finished,seq)<(?,?)
        ORDER BY finished DESC,seq DESC LIMIT 1""",(row["question"],row["finished"],row["seq"])).fetchone()
    url="/questions/"+row["question"]+"/"
    prior=url+earlier[0] if earlier else None
    prior_sections={}
    if earlier:
        prior_sections=questions.unpack(db,questions.edition(db,row["question"],earlier[0],personal=True)["record"])["sections"]
    topic=_terms(objective or row["title"])
    best=None
    score=None
    for key,part in questions.unpack(db,row["record"])["sections"].items():
        if part["type"]!="passage" or not part.get("text","").strip():
            continue
        sentences=re.split(r"(?<=[.!?。！？])\s+|(?<=;)\s+",part["text"].strip())
        origin_terms=_terms(part["title"]+" "+part["locator"])
        for i,sentence in enumerate(sentences):
            tokens=_terms(sentence)
            value=(len(topic & tokens),len(topic & origin_terms),int(bool(_CHANGE.search(sentence))),
                   int(part!=prior_sections.get(key)),int(bool(_MONEY.search(sentence))))
            if score is not None and value<=score:
                continue
            start=i
            comparison=_comparison_sentence(sentence)
            if i and (comparison or _comparison_sentence(sentences[i-1])) and _same_item(sentence,sentences[i-1],topic):
                start-=1
            end=i+1
            if end<len(sentences):
                following=sentences[end]
                if (not _CAUSE.search(following) and (comparison or _comparison_sentence(following))
                        and _same_item(sentence,following,topic)):
                    end+=1
            if end<len(sentences) and _explains_item(sentence,sentences[end],topic):
                end+=1
            quote=" ".join(sentences[start:end])
            # Call an explanation missing only when the cited sentences stop at
            # figures. An unrecognised explanatory clause may be meaningful.
            figures_only=all(_FIGURE_END.search(s) for s in sentences[start:end])
            best=(key,part,quote,sentence,figures_only)
            score=value
    if not best:
        return prior,None,None
    key,part,quote,anchor,figures_only=best
    excerpt={"title":part["title"],"locator":part["locator"],"text":quote}
    if (figures_only and not _CAUSE.search(quote) and (_CHANGE.search(quote) or _ESTIMATE.search(quote) or
            re.search(r"\b(?:why|explain|reason|drivers?)\b",objective or row["title"],re.I))):
        subject=re.match(r"^(?:the\s+|our\s+)?(.{3,85}?)\s+(?:is|was|were|are|rose|fell|grew|increased|decreased|"
                         r"changed|reached|declined|totalled|totaled|remained)\b",anchor,re.I)
        name=subject[1].strip(" ,:") if subject else part["locator"] or part["title"]
        excerpt["gap"]="The cited figures do not explain the change in "+name+". The issuer's explanation is still needed."
    elif (not _MONEY.search(quote) and not _CHANGE.search(quote)
          and re.search(r"\b(?:announced|issued|released|posted|published|filed)\b",quote,re.I)
          and re.search(r"\b(?:earnings|results|filing|report)\b",quote,re.I)):
        excerpt["gap"]="This passage establishes publication. The underlying change and the issuer's explanation are still missing."
    return prior,key,excerpt


def dashboard(db,*,at=None):
    stamp=instant(at or now())
    index_existing(db)
    commitments=_commitments(db,stamp)
    urgent={}
    window=instant((datetime.fromisoformat(stamp)+timedelta(hours=2)).isoformat())
    for c in commitments:
        c["local_due"]=local_time(c["due_at"],"America/New_York" if c["cadence"] in ("closing","premarket") else c["timezone"])
        if c["due_at"]<=window:
            urgent[c["plan_id"]]=c
    ready=[]
    delayed=[]
    answered={}
    for answer in db.execute("""SELECT r.id,r.prompt,r.answer,r.answer_edition,e.question,r.created FROM question_requests r
        JOIN question_editions e ON e.edition=r.answer_edition
        LEFT JOIN question_settings seen ON seen.key='seen:'||r.id WHERE r.state='answered' AND seen.key IS NULL
        AND e.finished<=? AND e.question NOT IN (SELECT question FROM question_retired_cases) ORDER BY r.created,r.id""",(stamp,)):
        answered.setdefault(answer["answer_edition"],[]).append(dict(answer))
    represented=set()
    for row in _reading(db,stamp):
        item=questions.outline(row)
        lead=db.execute("SELECT lead FROM customer_versions WHERE edition=? LIMIT 1",(row["edition"],)).fetchone()
        if lead:
            item["customer_lead"]=lead[0]
        item["objective"]=row["objective"]
        hard=urgent.get(row["plan_id"])
        priority={"changed":2,"gap":4,"open":5,"lead":6}[row["attention"]]
        if row["attention"]=="changed" and row["has_prior"]:
            priority=1
        if row["watch"]:
            priority=1
            item["watch"]=dict(id=row["watch"],listing=row["instrument_id"],selection=row["selection_id"],journal=row["journal_id"],
                               label=row["ticker"],state=row["watch_state"])
        if hard:
            priority=0
            represented.add(hard["plan_id"])
        item["why_now"]=("Your agreed deadline is "+hard["local_due"]+"." if hard else
            row["watch_reason"] or {"changed":"The evidence for this question changed.","lead":"A new lead is ready to inspect.",
            "open":"The question still needs evidence.","gap":"A required source or investigation is missing."}[row["attention"]])
        item["until"]=None
        if row["until_at"] and row["until_at"]>stamp:
            item["timezone"]=row["timezone"]
            item["until"]=local_time(row["until_at"],row["timezone"])
            newer=(row["finished"],row["seq"])>(row["postponed_at"],row["postponed_seq"])
            if hard or row["attention"]=="changed" and newer:
                item["override"]="Shown before your chosen time because "+("your agreed deadline is near." if hard else "a newer edition materially changes the evidence.")
            else:
                delayed.append(item)
                answered.pop(row["edition"],None)
                continue
        replies=answered.pop(row["edition"],[])
        if replies:
            item["answers"]=replies
            priority=min(priority,3)
        ready.append((priority,hard["due_at"] if hard else "",item))
    for replies in answered.values():
        for reply in replies:
            row=questions.edition(db,reply["question"],reply["answer_edition"],personal=True)
            item=questions.outline(row)
            item.update(title=reply["prompt"],summary=reply["answer"],why_now="Your requested follow-up has an answer.",
                        url=item["url"]+"#followups")
            pref=db.execute("SELECT until_at,timezone FROM today_postponements WHERE question=? AND until_at>?",
                            (reply["question"],stamp)).fetchone()
            if pref:
                item["until"]=local_time(*pref)
                delayed.append(item)
            else:
                ready.append((3,"",item))
    visible={r[2]["question"] for r in ready}
    visible.update(r["question"] for r in delayed)
    for saved in db.execute("""SELECT e.overview,s.until_at,s.timezone FROM today_postponements s
        JOIN question_editions e ON e.edition=s.edition LEFT JOIN goal_reading_editions ge ON ge.edition=e.edition
        LEFT JOIN goal_dispatch d ON d.id=ge.dispatch LEFT JOIN goal_plans p ON p.id=d.plan_id
        WHERE s.until_at>? AND p.ended_at IS NULL AND s.question NOT IN (SELECT question FROM question_retired_cases)
        AND NOT EXISTS(SELECT 1 FROM selection_reviews w JOIN question_editions latest ON w.latest_edition=latest.edition
            WHERE latest.question=s.question AND w.cancelled_at IS NOT NULL) ORDER BY s.until_at""",(stamp,)):
        item=questions.outline(saved)
        if item["question"] not in visible:
            item["until"]=local_time(saved["until_at"],saved["timezone"])
            delayed.append(item)
    for c in urgent.values():
        if c["plan_id"] not in represented and c["start_at"]<=stamp:
            why=("The agreed time passed. The research host has not closed this occurrence." if c["due_at"]<stamp else
                 "The agreed work window is open and this commitment has no completed result yet.")
            ready.append((0,c["due_at"],dict(title=c["objective"],summary="Agreed "+c["intent"].replace("_"," ")+" · "+c["local_due"],
                         why_now=why,url="/goals",deadline=c["id"],attention="open")))
    # SQL supplies a stable, newest-first order for issues of the same consequence.
    ready.sort(key=lambda r:(r[0],r[1]))
    cards=[r[2] for r in ready]
    for item in cards[:3]:
        if "question" in item:
            row=questions.edition(db,item["question"],item["edition"],personal=True)
            item["previous"],item["citation"],item["source_excerpt"]=_source_links(db,row,item.get("objective"))
    checked=db.execute("""SELECT count(*) FROM question_editions WHERE attention='quiet' AND finished BETWEEN ? AND ?""",
        (instant((datetime.fromisoformat(stamp)-timedelta(days=1)).isoformat()),stamp)).fetchone()[0]
    return {"cards":cards,"delayed":delayed,"commitments":commitments,"activity":proactive.activity(db,stamp),"checked":checked}

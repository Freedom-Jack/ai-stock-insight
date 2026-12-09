"""Keep acquisition evidence, adopted questions and their distinct notification conditions together."""

import hashlib
import re
import unicodedata
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from . import delivery, question_sources, questions, research, universe
from .db import instant, now, uid, write


SCHEMA = """
CREATE TABLE merger_topics(
    id TEXT PRIMARY KEY, instrument_id TEXT NOT NULL REFERENCES instruments, party_key TEXT NOT NULL,
    counterparty TEXT NOT NULL, cma_path TEXT, case_id TEXT UNIQUE REFERENCES cases,
    UNIQUE(instrument_id,cma_path)
);
CREATE INDEX merger_parties ON merger_topics(instrument_id,party_key);
CREATE TABLE merger_facts(
    seq INTEGER PRIMARY KEY, topic TEXT NOT NULL REFERENCES merger_topics, source_key TEXT NOT NULL,
    signature TEXT NOT NULL, passage_id TEXT NOT NULL REFERENCES evidence_passages, stage TEXT NOT NULL,
    published TEXT, precision TEXT NOT NULL, provenance TEXT NOT NULL, authority TEXT NOT NULL,
    jurisdiction TEXT NOT NULL, role TEXT NOT NULL, match_basis TEXT NOT NULL, original TEXT NOT NULL,
    received_at TEXT NOT NULL, UNIQUE(topic,source_key,passage_id)
);
CREATE TABLE merger_watches(
    id TEXT PRIMARY KEY, topic TEXT NOT NULL REFERENCES merger_topics, condition TEXT NOT NULL,
    adopted_at TEXT NOT NULL, fulfilled_by INTEGER REFERENCES merger_facts, notice TEXT REFERENCES delivery_notices,
    UNIQUE(topic,condition)
);
CREATE TABLE merger_editions(
    edition TEXT PRIMARY KEY REFERENCES question_editions(edition), topic TEXT NOT NULL REFERENCES merger_topics,
    fact_seq INTEGER REFERENCES merger_facts, UNIQUE(topic,fact_seq)
);
"""

CONDITIONS = {"uk_clearance":"CMA grants UK clearance, including final clearance with remedies", "uk_decision":"CMA issues its UK clearance or prohibition",
              "completion":"Issuer announces the transaction has closed"}
STAGES = {"proposed":"Issuer proposed the acquisition", "uk_open":"UK merger case published",
          "uk_clearance":"UK clearance announced", "uk_prohibition":"UK prohibition announced",
          "uk_conditional_clearance":"UK clearance with remedies",
          "uk_provisional":"CMA published provisional findings", "final_summary":"CMA published its final report summary",
          "full_text":"CMA published the decision text", "regulator_update":"CMA case update",
          "completed":"Issuer confirmed closing", "issuer_update":"Issuer update",
          "uk_withdrawal":"CMA withdrew a case record or decision", "correction":"Publisher correction or withdrawal"}


def party_key(name):
    name = unicodedata.normalize("NFKC",name).casefold().replace("’","'").replace("&"," and ")
    parts = re.findall(r"[\w]+",name,flags=re.UNICODE)
    while parts and parts[-1] in {"inc","incorporated","corp","corporation","ltd","limited","llc","plc","co","company"}:
        parts.pop()
    return " ".join(parts)


def _topic(db, listing, counterparty, cma_path=None):
    key = party_key(counterparty)
    if not 2 <= len(key) <= 160:
        raise ValueError("Choose an identifiable transaction counterparty.")
    if cma_path:
        row = db.execute("SELECT * FROM merger_topics WHERE instrument_id=? AND cma_path=?", (listing,cma_path)).fetchone()
        if row:
            return row
    candidates = db.execute("SELECT * FROM merger_topics WHERE instrument_id=? AND party_key=?", (listing,key)).fetchall()
    if cma_path:
        candidates = [row for row in candidates if not row["cma_path"]]
    if len(candidates)==1:
        row = candidates[0]
        if cma_path:
            db.execute("UPDATE merger_topics SET cma_path=? WHERE id=?", (cma_path,row["id"]))
        return row
    if len(candidates)>1:
        return None  # An issuer headline cannot choose between two inquiries for the same parties.
    ident = uid("deal")
    db.execute("INSERT INTO merger_topics VALUES(?,?,?,?,?,NULL)", (ident,listing,key,counterparty,cma_path))
    return db.execute("SELECT * FROM merger_topics WHERE id=?", (ident,)).fetchone()


def _facts(db, topic):
    return [dict(row) for row in db.execute("""SELECT f.*,p.text,p.locator,d.title,d.origin,d.version_hash
        FROM merger_facts f JOIN evidence_passages p ON p.id=f.passage_id JOIN documents d ON d.id=p.document_id
        WHERE f.topic=? ORDER BY coalesce(f.published,f.received_at),f.seq""", (topic,))]


def _publication_window(fact):
    if not fact["published"]:
        return None,None
    if fact["precision"] == "instant":
        stamp = instant(fact["published"])
        return stamp,stamp
    zone = ZoneInfo("Europe/London" if fact["jurisdiction"]=="UK" else "America/New_York")
    start = datetime.combine(date.fromisoformat(fact["published"]),time.min,zone)
    return instant(start.isoformat()),instant((start+timedelta(days=1)).isoformat())


def _current(db, topic_id):
    saved = _facts(db,topic_id)
    current = {}
    for row in sorted(saved,key=lambda r:r["seq"]):
        current[row["source_key"]] = row
    passages = {}
    for row in current.values():
        prior = passages.get(row["passage_id"])
        if not prior or row["published"] or not prior["published"]:
            passages[row["passage_id"]] = row
    return sorted(passages.values(),key=lambda r:(r["published"] or r["received_at"],r["seq"]))


def _outcome(facts):
    decisions = [r for r in facts if r["stage"] in ("uk_prohibition","uk_clearance","uk_conditional_clearance","uk_withdrawal")]
    if not decisions:
        return None
    last = decisions[-1]
    if not last["published"]:
        dated = next((r for r in reversed(decisions) if r["published"]),None)
        if dated and dated["stage"]==last["stage"]:
            return dated
    return last


def _publish(db, listing, topic, fact=None, *, stamp):
    if not topic["case_id"]:
        return
    effective = _current(db,topic["id"])
    stages = {r["stage"] for r in effective}
    outcome = _outcome(effective)
    decision = outcome["stage"] if outcome else None
    uk = {"uk_prohibition":"CMA has recorded a UK prohibition.", "uk_clearance":"CMA has recorded UK clearance.",
          "uk_conditional_clearance":"CMA has recorded UK clearance with remedies.",
          "uk_withdrawal":"The CMA record or decision was withdrawn. Its current effect requires confirmation."}.get(
              decision,"A definitive UK decision is outstanding.")
    closing = ("The issuer has confirmed closing." if "completed" in stages else
               "Closing still needs an explicit issuer confirmation.")
    checks = []
    if decision not in ("uk_clearance","uk_conditional_clearance","uk_prohibition"):
        checks.append("Check the next CMA decision in the United Kingdom.")
    elif outcome and not outcome["published"]:
        checks.append("Verify the original final announcement and its publication time against the adoption time.")
    if "completed" not in stages:
        checks.append("Check the issuer's next completion announcement.")
    checks.append("Read the filed acquisition note for the consolidation date and reported revenue contribution.")
    case = db.execute("SELECT question FROM cases WHERE id=?", (topic["case_id"],)).fetchone()
    citations = [{"id":r["passage_id"],"title":STAGES[r["stage"]],
                  "locator":f"{r['authority']} · {r['jurisdiction']} · {listing['ticker']} is a {r['role']}. "
                            f"{r['match_basis']} {r['provenance']} Publication precision: {r['precision']}. First held {r['received_at']}.",
                  "text":r["text"],
                  "source_url":r["original"],"origin":r["authority"],"published_at":r["published"] or "Publisher date unknown",
                  "available_at":r["received_at"],"version_hash":r["version_hash"]} for r in effective]
    fact_seq = fact["seq"] if fact else None
    if fact:
        reason = STAGES[fact["stage"]] + " · " + fact["provenance"]
    else:
        reason = "Question adopted with the evidence already held in this desk."
    edition = question_sources.narrative(db,source=["merger",topic["id"],fact_seq],topic=topic["case_id"],
        title=case["question"],subjects=[listing["ticker"],topic["counterparty"]],as_of=stamp,finished=stamp,
        summary=uk+" "+closing,hypothesis=uk+" "+closing,
        alternative="Regulatory clearance alone leaves the commercial closing and its accounting consequences open.",
        gaps=["Revenue contribution and its consolidation date require a cited financial disclosure."],
        checks=checks,reason=reason,citations=citations,scope="desk",label="Acquisition research",
        attention="changed" if fact else "open",trial=False)
    db.execute("INSERT INTO merger_editions VALUES(?,?,?)", (edition,topic["id"],fact_seq))
    return edition


def record(db, listing, passage_id, text, meta, stamp):
    """Join the source transaction so a published fact, edition and fulfilled obligation commit together."""
    topic = _topic(db,listing["id"],meta["counterparty"],meta.get("cma_path"))
    if not topic:
        return
    signature_fields = ("stage","published","precision","authority","jurisdiction","role","original")
    signature = hashlib.sha256(questions.encode([text]+[meta[k] for k in signature_fields]).encode()).hexdigest()
    previous = db.execute("""SELECT signature FROM merger_facts WHERE topic=? AND source_key=?
                             ORDER BY seq DESC LIMIT 1""",(topic["id"],meta["source_key"])).fetchone()
    if previous and previous[0] == signature:
        return
    seq = db.execute("""INSERT INTO merger_facts(topic,source_key,signature,passage_id,stage,published,precision,
            provenance,authority,jurisdiction,role,match_basis,original,received_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (topic["id"],meta["source_key"],signature,passage_id,meta["stage"],meta["published"],meta["precision"],
             meta["provenance"],meta["authority"],meta["jurisdiction"],meta["role"],meta["match_basis"],
             meta["original"],stamp)).lastrowid
    fact = db.execute("SELECT * FROM merger_facts WHERE seq=?", (seq,)).fetchone()
    edition = _publish(db,listing,topic,fact,stamp=stamp)
    if not edition:
        return
    eligible = {"uk_clearance":("uk_clearance","uk_decision"),"uk_conditional_clearance":("uk_clearance","uk_decision"),"uk_prohibition":("uk_decision",),
                "completed":("completion",)}.get(meta["stage"], ())
    published,end = _publication_window(fact)
    for watch in db.execute("SELECT * FROM merger_watches WHERE topic=? AND fulfilled_by IS NULL", (topic["id"],)).fetchall():
        if watch["condition"] not in eligible or not published or published>stamp:
            continue
        if published<=watch["adopted_at"]:
            if end<=watch["adopted_at"]:
                db.execute("UPDATE merger_watches SET fulfilled_by=? WHERE id=?", (seq,watch["id"]))
            continue
        qid = db.execute("SELECT question FROM question_editions WHERE edition=?", (edition,)).fetchone()[0]
        notice = delivery.enqueue(db,key="merger:"+watch["id"],title=STAGES[meta["stage"]],
            message=f"{listing['ticker']} · {topic['counterparty']} · {STAGES[meta['stage']]}",
            report_path=f"/questions/{qid}/{edition}",at=stamp)
        db.execute("UPDATE merger_watches SET fulfilled_by=?,notice=? WHERE id=?", (seq,notice,watch["id"]))


def adopt(db, data, *, at=None):
    stamp = instant(at or now())
    condition = data.get("condition")
    if condition not in CONDITIONS:
        raise ValueError("Choose an explicit acquisition condition.")
    with write(db) as seq:
        listing = universe.instrument(db,data.get("listing",""))
        selected = data.get("topic") or None
        if selected:
            topic = db.execute("SELECT * FROM merger_topics WHERE instrument_id=? AND id=?",(listing["id"],selected)).fetchone()
        else:
            topic = _topic(db,listing["id"],data.get("counterparty","").strip())
        if not topic:
            raise ValueError("Select a specific transaction.")
        if not topic["case_id"]:
            prompt = data.get("question","").strip() or f"How far has the {listing['ticker']} / {topic['counterparty']} deal progressed, and what evidence would explain its revenue impact?"
            job = research.ask(db,listing["id"],prompt,request_key="merger:"+topic["id"],_commit_seq=seq)
            case = db.execute("SELECT case_id FROM jobs WHERE id=?", (job,)).fetchone()[0]
            db.execute("UPDATE merger_topics SET case_id=? WHERE id=?", (case,topic["id"]))
            topic = db.execute("SELECT * FROM merger_topics WHERE id=?", (topic["id"],)).fetchone()
            _publish(db,listing,topic,stamp=stamp)
        inserted = db.execute("""INSERT INTO merger_watches(id,topic,condition,adopted_at) VALUES(?,?,?,?)
                    ON CONFLICT(topic,condition) DO NOTHING""",(uid("watch"),topic["id"],condition,stamp)).rowcount
        if not inserted:
            return topic["id"]
        facts = _current(db,topic["id"])
        prior = (next((f for f in reversed(facts) if f["stage"]=="completed"),None)
                 if condition=="completion" else _outcome(facts))
        end = _publication_window(prior)[1] if prior else None
        if end and end<=stamp and (prior["stage"] in ("uk_clearance","uk_conditional_clearance","completed") or
                      (condition=="uk_decision" and prior["stage"]=="uk_prohibition")):
            db.execute("UPDATE merger_watches SET fulfilled_by=? WHERE topic=? AND condition=? AND fulfilled_by IS NULL",
                       (prior["seq"],topic["id"],condition))
    return topic["id"]


def topics(db, listing):
    results = []
    for t in db.execute("SELECT * FROM merger_topics WHERE instrument_id=? ORDER BY counterparty,id", (listing,)):
        latest = db.execute("""SELECT e.question,e.edition FROM merger_editions m JOIN question_editions e USING(edition)
                               WHERE m.topic=? ORDER BY e.seq DESC LIMIT 1""",(t["id"],)).fetchone()
        watches = [dict(w) for w in db.execute("SELECT * FROM merger_watches WHERE topic=?", (t["id"],))]
        review = db.execute("""SELECT r.status,r.detail,r.retry_at FROM merger_source_versions v
            JOIN cma_citation_reviews r ON r.case_document=v.document_id WHERE v.listing=? AND v.route='cma_cases'
            AND v.path=?""",(listing,t["cma_path"])).fetchone()
        facts = _facts(db,t["id"])
        for fact in facts:
            if fact["precision"]=="day":
                fact["publication_window"] = _publication_window(fact)
        results.append({**dict(t),"latest":latest,"facts":facts,"watches":watches,"review":review})
    return results

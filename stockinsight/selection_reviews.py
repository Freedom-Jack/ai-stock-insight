"""Local, explicitly adopted operating-margin reviews tied to an immutable peer comparison."""

import hashlib
import re
from datetime import date, datetime, time
from decimal import Decimal
from fractions import Fraction
from zoneinfo import ZoneInfo

from . import evidence, journal, question_sources, questions, research, selection
from .db import instant, now, uid, write


SCHEMA = """
CREATE TABLE selection_reviews(
 id TEXT PRIMARY KEY, selection_id TEXT NOT NULL REFERENCES selection_editions,
 instrument_id TEXT NOT NULL REFERENCES instruments, cik TEXT NOT NULL, label TEXT NOT NULL,
 case_id TEXT NOT NULL UNIQUE REFERENCES cases, journal_id TEXT REFERENCES journal_entries,
 threshold TEXT NOT NULL, after_period TEXT NOT NULL, adopted_at TEXT NOT NULL, cancelled_at TEXT,
 request_key TEXT NOT NULL UNIQUE, last_seq INTEGER NOT NULL, first_period TEXT,
 latest_edition TEXT REFERENCES question_editions(edition)
);
CREATE UNIQUE INDEX selection_review_active ON selection_reviews(selection_id,instrument_id,threshold) WHERE cancelled_at IS NULL;
CREATE TABLE selection_period_reviews(
 watch TEXT NOT NULL REFERENCES selection_reviews, period_end TEXT NOT NULL, signature TEXT NOT NULL,
 state TEXT NOT NULL, reason TEXT NOT NULL, edition TEXT NOT NULL REFERENCES question_editions(edition),
 PRIMARY KEY(watch,period_end)
);
"""


def _citations(inputs):
    return [{"id":c["id"],"title":c["metric"].replace("_"," ").title(),"locator":c["locator"],
             "text":f"{c['period_start']} through {c['period_end']} · {c['value']} {c['unit']}",
             "source_url":c["original_url"],"origin":c["provenance"],"published_at":c["public_at"],
             "available_at":c["received_at"],"version_hash":c["version_hash"]} for c in inputs]


def _publish(db,w,reason,inputs,stamp,*,attention):
    title=db.execute("SELECT question FROM cases WHERE id=?",(w["case_id"],)).fetchone()[0]
    edition=question_sources.narrative(db,source=["selection",w["id"],w["latest_edition"],reason],
        topic=w["case_id"],title=title,subjects=[w["label"]],as_of=stamp,finished=stamp,summary=reason,
        citations=_citations(inputs),checks=[f"Review the first comparable subsequent quarter at or above {w['threshold']}% operating margin."],
        reason=reason,gaps=["Valuation and portfolio exposure require additional inputs."],
        label="Operating margin follow-up",scope="desk",attention=attention,trial=False)
    db.execute("UPDATE selection_reviews SET latest_edition=? WHERE id=?",(edition,w["id"]))
    return edition


def adopt(db,data,*,at=None):
    stamp=instant(at or now())
    key=data.get("key","")
    number=data.get("threshold","").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}",key) or not re.fullmatch(r"-?\d{1,4}(?:\.\d{1,6})?",number):
        raise ValueError("Provide a threshold in percent, with up to six decimal places.")
    threshold=format(Decimal(number).normalize(),"f")
    with write(db) as seq:
        comparison=selection.read(db,data.get("selection",""))
        row=next((r for r in comparison["rows"] if r["instrument_id"]==data.get("listing")),None)
        if not row or not row.get("cik") or "margin_comparable" not in comparison:
            raise ValueError("Choose a verified company in this comparison.")
        existing=db.execute("""SELECT * FROM selection_reviews WHERE request_key=? OR
            (selection_id=? AND instrument_id=? AND threshold=? AND cancelled_at IS NULL)""",
            (key,comparison["id"],row["instrument_id"],threshold)).fetchone()
        if existing:
            if (existing["selection_id"],existing["instrument_id"],existing["threshold"])!=(comparison["id"],row["instrument_id"],threshold):
                raise ValueError("This request already belongs to a different comparison condition.")
            return existing["id"]
        ident=uid("review")
        prompt=data.get("question","").strip() or f"Will {row['label']}'s next comparable quarterly operating margin reach {threshold}%?"
        job=research.ask(db,row["instrument_id"],prompt,request_key="peer:"+ident,_commit_seq=seq)
        case=db.execute("SELECT case_id FROM jobs WHERE id=?",(job,)).fetchone()[0]
        note_id=None
        note=data.get("reason","").strip()
        if note:
            journal._new_entry(db,"journal-note",{"key":ident,"scope":"case:"+case,"kind":"judgment","body":note},_commit_seq=seq)
            note_id=db.execute("SELECT id FROM journal_entries WHERE request_key=?",("journal-note:"+ident,)).fetchone()[0]
        current=row.get("margin",{}).get("current") or row.get("current") or {}
        period=current.get("period_end",comparison["quarter_end"])
        db.execute("""INSERT INTO selection_reviews(id,selection_id,instrument_id,cik,label,case_id,journal_id,threshold,
             after_period,adopted_at,request_key,last_seq) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
             (ident,comparison["id"],row["instrument_id"],row["cik"],row["label"],case,note_id,threshold,period,stamp,key,seq))
        w=db.execute("SELECT * FROM selection_reviews WHERE id=?",(ident,)).fetchone()
        summary=f"Watching {row['label']} after the quarter ended {period} for a comparable operating margin of at least {threshold}%."
        inputs=[r for r in (row.get("current"),row.get("prior")) if r]
        for p in row.get("margin",{}).values():
            if isinstance(p,dict):
                inputs.extend(p["inputs"])
        _publish(db,w,summary,inputs,stamp,attention="open")
    return ident


def cancel(db,watch,*,at=None):
    with write(db):
        if not db.execute("SELECT 1 FROM selection_reviews WHERE id=?",(watch,)).fetchone():
            raise ValueError("Unknown comparison review.")
        db.execute("UPDATE selection_reviews SET cancelled_at=coalesce(cancelled_at,?) WHERE id=?",(instant(at or now()),watch))


def _public(cell):
    value=cell.get("effective_public_at") or cell.get("public_at")
    if not value:
        return None
    if len(value)==10:
        return instant(datetime.combine(date.fromisoformat(value),time.min,ZoneInfo("America/New_York")).isoformat())
    return instant(value)


def tick(db,*,at=None):
    stamp=instant(at or now())
    work=db.execute("""SELECT w.id,max(d.commit_seq) AS through_seq FROM selection_reviews w JOIN documents d
       ON d.instrument_id=w.instrument_id AND d.commit_seq>w.last_seq JOIN commits c ON c.seq=d.commit_seq
       WHERE w.cancelled_at IS NULL AND d.received_at<=? AND c.committed_at<=?
       AND (d.origin='sec_index' OR EXISTS(SELECT 1 FROM evidence_passages p WHERE p.document_id=d.id AND p.financial IS NOT NULL))
       GROUP BY w.id ORDER BY w.last_seq,w.id LIMIT 1""",(stamp,stamp)).fetchone()
    if not work:
        return
    with write(db):
        w=db.execute("SELECT * FROM selection_reviews WHERE id=? AND cancelled_at IS NULL AND last_seq<?",
                     (work["id"],work["through_seq"])).fetchone()
        if not w:
            return
        try:
            cik,cells=selection.held(db,w["instrument_id"],stamp)
        except ValueError:
            cik,cells=None,[]
        if cik==w["cik"]:
            _evaluate(db,w,cells,stamp)
        db.execute("UPDATE selection_reviews SET last_seq=? WHERE id=?",(work["through_seq"],w["id"]))
    return work["id"]


def _evaluate(db,w,cells,stamp):
    eligible=[c for c in cells if c["financial"].get("period_start","")>w["after_period"]
              and c["financial"].get("metric") in ("revenue","operating_income","operating_margin")]
    periods={c["financial"]["period_end"] for c in eligible}
    if w["first_period"]:
        periods.add(w["first_period"])
    adoption_cells=None
    threshold=Fraction(Decimal(w["threshold"]))
    for end in sorted(periods):
        if w["first_period"] and end>w["first_period"]:
            first=db.execute("SELECT state FROM selection_period_reviews WHERE watch=? AND period_end=?",(w["id"],w["first_period"])).fetchone()
            if first and first["state"]=="met":
                continue
        previous=db.execute("SELECT * FROM selection_period_reviews WHERE watch=? AND period_end=?",(w["id"],end)).fetchone()
        quarter=[c for c in eligible if c["financial"]["period_end"]==end]
        try:
            rate,period=selection.margin(quarter,w["cik"],date.fromisoformat(end))
            inputs=period["inputs"]
            clocks=[_public(c) for c in inputs]
            if not all(clocks) or max(clocks)<=w["adopted_at"]:
                continue
            state="met" if rate>=threshold else "below"
            if state=="met" and not previous:
                if adoption_cells is None:
                    _,adoption_cells=selection.held(db,w["instrument_id"],w["adopted_at"])
                baseline=[c for c in adoption_cells if c["financial"].get("period_end")==end]
                if baseline:
                    try:
                        known_rate,_=selection.margin(baseline,w["cik"],date.fromisoformat(end))
                    except ValueError:
                        pass
                    else:
                        if known_rate>=threshold:
                            continue
            reason=f"{w['label']} reported {period['percent']}% operating margin for the quarter ended {end}, "+(
                   f"meeting the {w['threshold']}% review condition." if state=="met" else f"below the {w['threshold']}% review threshold.")
            values=[(c["metric"],c["normalized_value"]) for c in inputs]
        except ValueError as exc:
            if not previous or previous["state"]=="gap":
                continue
            state,inputs,values="gap",[],[]
            reason=f"The quarter ended {end} needs new comparable evidence. {exc}"
        signature=hashlib.sha256(questions.encode([state,values]).encode()).hexdigest()
        if previous and previous["signature"]==signature:
            continue
        if previous:
            reason="Revised evidence. "+reason
        edition=_publish(db,w,reason,inputs,stamp,attention="changed" if state=="met" or w["first_period"] else "quiet")
        db.execute("""INSERT INTO selection_period_reviews VALUES(?,?,?,?,?,?) ON CONFLICT(watch,period_end)
            DO UPDATE SET signature=excluded.signature,state=excluded.state,reason=excluded.reason,edition=excluded.edition""",
            (w["id"],end,signature,state,reason,edition))
        if state=="met" and w["first_period"]!=end:
            db.execute("UPDATE selection_reviews SET first_period=? WHERE id=?",(end,w["id"]))
        w=db.execute("SELECT * FROM selection_reviews WHERE id=?",(w["id"],)).fetchone()


def list_reviews(db,*,selection_id=None,due=False):
    return list(db.execute("""SELECT w.*,e.question,e.edition,p.state,p.reason,j.body AS personal_reason FROM selection_reviews w
        JOIN question_editions e ON e.edition=w.latest_edition
        LEFT JOIN question_reviews seen ON seen.question=e.question
        LEFT JOIN selection_period_reviews p ON p.watch=w.id AND p.period_end=w.first_period
        LEFT JOIN journal_entries j ON j.id=w.journal_id WHERE (? IS NULL OR w.selection_id=?)
        AND (NOT ? OR (w.first_period IS NOT NULL AND w.cancelled_at IS NULL AND coalesce(seen.through_seq,0)<e.seq))
        ORDER BY w.adopted_at DESC,w.id""",
        (selection_id,selection_id,due)))

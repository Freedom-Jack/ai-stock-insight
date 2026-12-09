"""Read models shared by the private interface and local CLI."""

import json

from . import evidence, universe
from .db import is_fixture


def cases(db):
    return [
        dict(row)
        for row in db.execute("""
        SELECT c.*,i.ticker,(SELECT j.state FROM jobs j WHERE j.case_id=c.id
          ORDER BY j.created_at DESC,j.rowid DESC LIMIT 1) AS state
        FROM cases c JOIN instruments i ON i.id=c.instrument_id
        ORDER BY c.commit_seq DESC LIMIT 200""")
    ]


def case_detail(db, case_id):
    case = db.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if not case:
        raise ValueError("Unknown case")
    item = universe.instrument(db, case["instrument_id"], active=False)
    jobs = [
        {**dict(row), "guidance": json.loads(row["guidance"]) if row["guidance"] else None}
        for row in db.execute(
            "SELECT id,state,detail,created_at,guidance FROM jobs WHERE case_id=? ORDER BY created_at DESC,rowid DESC",
            (case_id,),
        )
    ]
    gaps = [dict(row) for row in db.execute("SELECT * FROM capability_gaps WHERE case_id=?", (case_id,))]
    briefs = []
    for row in db.execute(
        "SELECT b.*,i.reviewed_at FROM briefs b JOIN inbox i ON i.brief_id=b.id "
        "WHERE b.case_id=? ORDER BY b.revision DESC",
        (case_id,),
    ):
        manifest = json.loads(row["manifest"])
        body = json.loads(row["body"])
        accepted_calculations = set(body["calculations"])
        passages = {
            ref: evidence.get(db, item["id"], ref, case["cutoff"], fixture=is_fixture(db))
            for ref in manifest["passages"]
        }
        receipts = []
        for r in db.execute("SELECT * FROM receipts WHERE run_id=? ORDER BY commit_seq", (row["run_id"],)):
            receipts.append({**dict(r), "output": json.loads(r["output"])})
        event_ids = []
        for assertion in manifest.get("assertions", []):
            if assertion.get("event_version_id"):
                event = db.execute("SELECT event_id FROM event_versions WHERE id=?", (assertion["event_version_id"],)).fetchone()
                if event and event[0] not in event_ids:
                    event_ids.append(event[0])
        briefs.append(
            {
                **dict(row),
                "body": body,
                "manifest": manifest,
                "sources": passages,
                "receipts": receipts,
                "event_ids": event_ids,
                "comparisons": [r["output"]["data"].get("calculation",r["output"]["data"]) for r in receipts if r["id"] in accepted_calculations],
            }
        )
    return {
        **dict(case),
        "instrument": item,
        "jobs": jobs,
        "briefs": briefs,
        "gaps": gaps,
        "fixture": is_fixture(db),
    }

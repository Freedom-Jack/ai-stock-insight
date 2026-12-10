"""Durable pull-first work. Domain handlers supply context, validate results and apply fallbacks."""

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta
from typing import Callable, Protocol

from .db import instant, now, uid, write


def shift(stamp, seconds):
    return instant((datetime.fromisoformat(stamp) + timedelta(seconds=seconds)).isoformat())


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Executor(Protocol):
    """Optional consumer contract. The server never instantiates a billable client."""
    def __call__(self, kind: str, context: dict) -> dict: ...


def enqueue(db, kind, context, *, scope, lane, stamp, ttl):
    if not db.in_transaction:
        raise ValueError("Create the task in the originating transaction.")
    ident = uid("task")
    db.execute("""INSERT INTO agent_tasks(id,scope,lane,kind,context,created_at,ready_at,deadline)
               VALUES(?,?,?,?,?,?,?,?)""", (ident,scope,lane,kind,encoded(context),stamp,stamp,shift(stamp,ttl)))
    return ident


def claim(db, scope, *, at=None):
    stamp = instant(at or now())
    with write(db):
        db.execute("DELETE FROM agent_claims WHERE claimed_at<=?", (shift(stamp,-3600),))
        # Separate budgets prevent a flood of general news from consuming hard-event capacity.
        for lane, budget in (("fast",60), ("batch",12)):
            count = db.execute("SELECT count(*) FROM agent_claims WHERE scope=? AND lane=?", (scope,lane)).fetchone()[0]
            if count >= budget:
                continue
            row = db.execute("""SELECT * FROM agent_tasks WHERE scope=? AND lane=? AND ready_at<=?
                     AND deadline>? AND attempts<3 AND (state='ready' OR (state='leased' AND lease_until<=?))
                     ORDER BY created_at,rowid LIMIT 1""", (scope,lane,stamp,stamp,stamp)).fetchone()
            if row:
                token = secrets.token_urlsafe(32)
                until = min(shift(stamp,180), row["deadline"])
                db.execute("""UPDATE agent_tasks SET state='leased',lease=?,lease_until=?,attempts=attempts+1
                           WHERE id=?""", (digest(token),until,row["id"]))
                db.execute("INSERT INTO agent_claims VALUES(?,?,?)", (scope,lane,stamp))
                return dict(task_id=row["id"], kind=row["kind"], lease=token, lease_until=until)
    return {}


def _owned(db, scope, task_id, lease):
    row = db.execute("SELECT * FROM agent_tasks WHERE id=? AND scope=?", (task_id,scope)).fetchone()
    if not row or not row["lease"] or not hmac.compare_digest(row["lease"], digest(lease)):
        raise ValueError("Unknown task or lease.")
    return row


def _live(row, stamp):
    if row["state"] != "leased" or min(row["deadline"], row["lease_until"]) <= stamp:
        raise ValueError("Task lease expired.")


def context(db, scope, task_id, lease):
    row = _owned(db,scope,task_id,lease)
    _live(row,now())
    return json.loads(row["context"])


def submit(db, scope, task_id, lease, result, apply: Callable):
    signature = digest(encoded(result))
    with write(db):
        row = _owned(db,scope,task_id,lease)
        if row["state"] == "done" and row["result_hash"] == signature:
            return {"state":"done"}
        stamp = now()
        _live(row,stamp)
        apply(db,row,json.loads(row["context"]),result,stamp)
        db.execute("UPDATE agent_tasks SET state='done',lease_until=NULL,result_hash=? WHERE id=?", (signature,task_id))
    return {"state":"done"}


def fail(db, scope, task_id, lease):
    with write(db):
        row = _owned(db,scope,task_id,lease)
        stamp = now()
        _live(row,stamp)
        db.execute("UPDATE agent_tasks SET state='ready',ready_at=?,lease=NULL,lease_until=NULL WHERE id=?",
                   (shift(stamp,15), task_id))
    return {"state":"released"}


def run_one(db, scope, executor: Executor, apply: Callable):
    job = claim(db,scope)
    if not job:
        return None
    ident,lease = job["task_id"],job["lease"]
    try:
        result = executor(job["kind"],context(db,scope,ident,lease))
        submit(db,scope,ident,lease,result,apply)
    except Exception:
        try:
            fail(db,scope,ident,lease)
        except ValueError:
            pass  # An expired lease may already have been reclaimed.
        raise
    return ident


def expire(db, stamp, fallback):
    for row in db.execute("""SELECT * FROM agent_tasks WHERE state IN ('ready','leased') AND
             (deadline<=? OR (attempts>=3 AND (state='ready' OR lease_until<=?))) LIMIT 64""", (stamp,stamp)).fetchall():
        fallback(db,row,json.loads(row["context"]),stamp)
        db.execute("UPDATE agent_tasks SET state='expired',lease=NULL,lease_until=NULL WHERE id=?", (row["id"],))

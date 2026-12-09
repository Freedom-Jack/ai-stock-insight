"""Push compact editions and exchange selected follow-ups with the configured private reader."""

import http.client
import json
import os
import time
from urllib.parse import urlsplit

from . import question_mcp, question_sources, question_views, questions
from .db import is_fixture, uid
from .question_reader import MAX_EXCHANGE, origin_url


def transfer(origin, key, payload):
    url = urlsplit(origin_url(origin))
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = cls(url.hostname, url.port, timeout=8)
    try:
        raw = questions.encode(payload).encode()
        if len(raw) > MAX_EXCHANGE:
            raise ValueError("Publication exceeds the reader transfer limit.")
        conn.request(
            "POST",
            "/reader/exchange",
            raw,
            {"Content-Type": "application/json", "Authorization": "Bearer " + key},
        )
        res = conn.getresponse()
        if res.status != 200:
            raise ValueError(f"Reader declined publication (HTTP {res.status}).")
        data = res.read(MAX_EXCHANGE + 1)
        if len(data) > MAX_EXCHANGE:
            raise ValueError("Reader response too large.")
        return json.loads(data)
    finally:
        conn.close()


def sync(db, origin, key, *, personal=False, send=transfer):
    question_sources.index_existing(db)
    origin = origin_url(origin)
    setting = "sync:" + questions.ref("peer", origin, personal)
    with question_views.atomic(db):
        db.execute("INSERT OR IGNORE INTO question_settings VALUES('publisher_id',?)", (uid("desk"),))
        owner = db.execute("SELECT value FROM question_settings WHERE key='publisher_id'").fetchone()[0]
        record = db.execute("SELECT value FROM question_settings WHERE key=?", (setting,)).fetchone()
        before = json.loads(record[0]) if record else [0, 0, 0]
        pub, sent, received = before
        access = questions.visibility(db, personal)
        retired = [r[0] for r in db.execute("SELECT question FROM question_retired_cases ORDER BY question")]
        editions = db.execute(
            f"""SELECT seq,record,trial FROM question_editions e
            WHERE seq>? AND {access} ORDER BY seq LIMIT 1""",
            (pub,),
        ).fetchall()
        # Send dependent activity after all referenced editions have reached this reader.
        changes = (
            []
            if editions
            else db.execute(
                f"""SELECT c.seq,c.payload FROM question_changes c JOIN question_editions e
            USING(edition) WHERE c.seq>? AND {access} ORDER BY c.seq LIMIT 40""",
                (sent,),
            ).fetchall()
        )
    reply = send(
        origin,
        key,
        {
            "owner": owner,
            "editions": [{"item": questions.unpack(db, r["record"]), "trial": r["trial"]} for r in editions],
            "changes": [json.loads(r["payload"]) for r in changes],
            "cursor": received,
            "retired_cases": retired,
        },
    )
    with question_views.atomic(db):
        for change in reply["changes"]:
            if questions.accept_change(db, change) and change["type"] == "answer":
                question_mcp.notify_answer(db, change["id"])
        after = [
            editions[-1]["seq"] if editions else pub,
            changes[-1]["seq"] if changes else sent,
            reply["cursor"],
        ]
        current = db.execute("SELECT value FROM question_settings WHERE key=?", (setting,)).fetchone()
        if current:
            after = list(map(max, zip(after, json.loads(current[0]))))
        db.execute(
            "INSERT INTO question_settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (setting, questions.encode(after)),
        )
    return bool(editions or changes or reply["changes"])


def tick(db, *, force=False):
    origin = os.environ.get("STOCKINSIGHT_READER_URL")
    key = os.environ.get("STOCKINSIGHT_READER_PUBLISH_KEY")
    if not origin or not key or is_fixture(db):
        return False
    poll = "reader_poll:" + questions.ref("peer", origin)
    next_poll = db.execute("SELECT value FROM question_settings WHERE key=?", (poll,)).fetchone()
    if not force and next_poll and float(next_poll[0]) > time.time():
        return False
    delay = 60
    try:
        busy = sync(db, origin, key, personal=os.environ.get("STOCKINSIGHT_READER_PERSONAL") == "1")
        if busy:
            delay = 0
        return busy
    finally:
        db.execute(
            "INSERT INTO question_settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (poll, str(time.time() + delay)),
        )

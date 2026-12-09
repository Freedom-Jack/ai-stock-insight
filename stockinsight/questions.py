"""Immutable, portable reading editions and the user's follow-up work."""

import hashlib
import json
import re

from .db import instant, now

SCHEMA = """
CREATE TABLE question_editions(
 seq INTEGER PRIMARY KEY, edition TEXT NOT NULL UNIQUE, question TEXT NOT NULL, scope TEXT NOT NULL,
 kind TEXT NOT NULL, title TEXT NOT NULL, subjects TEXT NOT NULL, finished TEXT NOT NULL,
 attention TEXT NOT NULL, overview TEXT NOT NULL, record TEXT NOT NULL, trial INTEGER UNIQUE);
CREATE INDEX question_history ON question_editions(question,seq);
CREATE INDEX question_attention ON question_editions(scope,attention,seq);
CREATE TABLE question_reviews(question TEXT PRIMARY KEY, through_seq INTEGER NOT NULL);
CREATE TABLE question_feedback(edition TEXT PRIMARY KEY REFERENCES question_editions(edition),
 interruption TEXT NOT NULL, inspected TEXT NOT NULL, recorded TEXT NOT NULL);
CREATE TABLE question_requests(
 id TEXT PRIMARY KEY, edition TEXT NOT NULL REFERENCES question_editions(edition), section TEXT NOT NULL,
 prompt TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL, created TEXT NOT NULL,
 answer TEXT NOT NULL DEFAULT '', answer_edition TEXT REFERENCES question_editions(edition));
CREATE INDEX question_request_state ON question_requests(state,created);
CREATE TABLE question_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE question_changes(seq INTEGER PRIMARY KEY,token TEXT UNIQUE NOT NULL,edition TEXT NOT NULL
 REFERENCES question_editions(edition),payload TEXT NOT NULL);
"""

CASE_SCHEMA = """
CREATE TABLE question_case_editions(
 edition TEXT PRIMARY KEY REFERENCES question_editions(edition), job_id TEXT NOT NULL UNIQUE REFERENCES assistant_jobs(id));
CREATE TABLE question_case_requests(
 request_id TEXT PRIMARY KEY REFERENCES question_requests(id), job_id TEXT NOT NULL UNIQUE REFERENCES assistant_jobs(id));
CREATE VIEW question_retired_cases AS
 SELECT DISTINCT e.question FROM question_case_editions x
 JOIN question_editions e USING(edition) JOIN assistant_jobs j ON j.id=x.job_id
 JOIN goal_dispatch d ON d.id=j.dispatch_id JOIN goal_plans p ON p.id=d.plan_id
 JOIN instruments i ON i.id=j.instrument_id
 WHERE p.ended_at IS NOT NULL OR NOT EXISTS
 (SELECT 1 FROM source_memberships sm WHERE sm.instrument_id=i.id AND sm.status='active')
 OR NOT (p.scope='watchlist' OR p.scope='listing:'||i.id OR EXISTS
 (SELECT 1 FROM theme_memberships tm WHERE tm.status='accepted' AND p.scope='theme:'||tm.theme_id
 AND (tm.instrument_id=i.id OR tm.company_id=i.company_id)));
"""

PASSAGE_SCHEMA = "CREATE TABLE IF NOT EXISTS question_passages(key TEXT PRIMARY KEY, body TEXT NOT NULL);"

ATTENTION = {
    "changed": "What changed",
    "lead": "New lead",
    "open": "Still unresolved",
    "gap": "Coverage gap",
    "quiet": "Checked",
}
SCOPES = {"research", "desk", "portfolio"}
REF = re.compile(r"[A-Za-z0-9_-]{1,120}\Z")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def ref(prefix, *parts):
    return prefix + "_" + hashlib.sha256(encode(parts).encode()).hexdigest()[:32]


def packet(
    source,
    topic,
    *,
    kind,
    scope,
    title,
    subjects,
    as_of,
    finished,
    attention,
    reason,
    summary,
    sections,
    next_check="",
    label="",
):
    family = "published" if kind in ("finding", "trend") else kind
    return dict(
        version=1,
        edition=ref("edition", scope, kind, source),
        question=ref("question", scope, family, topic),
        kind=kind,
        scope=scope,
        title=title,
        subjects=subjects,
        as_of=instant(as_of),
        finished=instant(finished),
        attention=attention,
        reason=reason,
        summary=summary,
        sections=sections,
        next_check=next_check,
        label=label,
    )


def unpack(db, body, section=None):
    """Expand selected content from the portable edition, including older inline passages."""
    item = json.loads(body)
    for key, value in item["sections"].items():
        if (section is None or key == section) and value["type"] == "passage_ref":
            saved = db.execute("SELECT body FROM question_passages WHERE key=?", (value["key"],)).fetchone()
            if not saved:
                raise ValueError("A saved passage is unavailable.")
            item["sections"][key] = json.loads(saved[0])
    return item


def publish(db, item, *, trial=True):
    """Caller owns the transaction. Retry keys refer to exactly one immutable edition."""
    if (
        item.get("version") != 1
        or item.get("scope") not in SCOPES
        or item.get("attention") not in ATTENTION
        or not all(
            isinstance(item.get(k), str) and REF.fullmatch(item[k]) for k in ("edition", "question", "kind")
        )
        or not all(
            isinstance(item.get(k), str) for k in ("title", "summary", "reason", "next_check", "label")
        )
        or not isinstance(item.get("subjects"), list)
        or not all(isinstance(x, str) for x in item["subjects"])
        or not isinstance(item.get("sections"), dict)
    ):
        raise ValueError("Invalid reading edition.")
    instant(item["as_of"])
    instant(item["finished"])
    old = db.execute("SELECT record FROM question_editions WHERE edition=?", (item["edition"],)).fetchone()
    if old:
        if unpack(db, old[0]) != item:
            raise ValueError("Edition already published with different content.")
        return item["edition"]
    compact = {}
    for section, value in item["sections"].items():
        if not isinstance(value, dict) or not value.get("type") or value["type"] == "passage_ref":
            raise ValueError("Invalid reading section.")
        if value["type"] == "passage":
            key = ref("passage", value)
            db.execute("INSERT OR IGNORE INTO question_passages VALUES(?,?)", (key, encode(value)))
            compact[section] = {"type": "passage_ref", "key": key}
        else:
            compact[section] = value
    serialized = encode(item | {"sections": compact})
    trial_number = None
    if trial and not item["label"].startswith(("Historical replay", "Fixture", "Live integration test")):
        last = db.execute("SELECT coalesce(max(trial),0) FROM question_editions").fetchone()[0]
        if last < 10:
            trial_number = last + 1
    overview = encode(
        {k: v for k, v in item.items() if k != "sections"} | {"sections": list(item["sections"])}
    )
    db.execute(
        """INSERT INTO question_editions
        (edition,question,scope,kind,title,subjects,finished,attention,overview,record,trial)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            item["edition"],
            item["question"],
            item["scope"],
            item["kind"],
            item["title"],
            " ".join(item["subjects"]),
            item["finished"],
            item["attention"],
            overview,
            serialized,
            trial_number,
        ),
    )
    return item["edition"]


def visibility(db, personal):
    """Stock Insight's browser owner and personal assistant can see their saved library."""
    if personal:
        return "1"
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='question_retired_cases'").fetchone():
        return "e.scope='research' AND e.question NOT IN (SELECT question FROM question_retired_cases)"
    return """e.scope='research' AND e.question NOT IN (SELECT j.value FROM question_settings s,
        json_each(s.value) j WHERE s.key='retired_cases')"""


def edition(db, question, edition_id=None, *, personal=False):
    row = db.execute(
        f"""SELECT * FROM question_editions e WHERE question=? AND {visibility(db, personal)}
        AND (? IS NULL OR edition=?) ORDER BY finished DESC,seq DESC LIMIT 1""",
        (question, edition_id, edition_id),
    ).fetchone()
    if row is None:
        raise ValueError("Unknown research question or edition.")
    return row


def editions(db, row, *, full=False):
    columns = (
        "*" if full else "seq,edition,finished,title,attention,json_extract(overview,'$.as_of') AS as_of"
    )
    return db.execute(
        f"""SELECT {columns} FROM question_editions WHERE question=? AND (finished,seq)<=(?,?)
        AND json_extract(overview,'$.as_of')<=? ORDER BY json_extract(overview,'$.as_of') DESC,finished DESC,seq DESC""",
        (row["question"], row["finished"], row["seq"], json.loads(row["overview"])["as_of"]),
    ).fetchall()


def outline(row):
    item = json.loads(row["overview"])
    return item | {"url": f"/questions/{item['question']}/{item['edition']}"}


def read(db, question, edition_id=None, section=None, *, personal=False):
    row = edition(db, question, edition_id, personal=personal)
    result = outline(row)
    if section:
        result["selected"] = {section: selection(db, row, section)}
    else:
        result["history"] = [dict(e) for e in editions(db, row)[:40]]
    return result


def selection(db, row, section):
    key, _, index = section.partition("~")
    saved = unpack(db, row["record"], key)["sections"].get(key)
    if saved is None:
        raise ValueError("Unknown section of this edition.")
    if index:
        if (
            saved["type"] != "scenario"
            or not index.isascii()
            or not index.isdigit()
            or int(index) >= len(saved["trades"])
        ):
            raise ValueError("Unknown trade in this scenario.")
        i = int(index)
        return {k: v for k, v in saved.items() if k not in ("trades", "alternatives")} | {
            "trade": saved["trades"][i],
            "comparison": saved["alternatives"][i] if saved["alternatives"] else None,
        }
    return saved


def search(db, query="", *, personal=False, attention_only=False, limit=40, offset=0):
    terms = query.strip().split()[:10]
    if len(query) > 350 or not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Invalid question search.")
    where = [visibility(db, personal)]
    args = []
    for term in terms:
        where.append("""instr(lower(e.title||' '||e.subjects||' '||json_extract(e.overview,'$.summary')||' '||e.finished),
                              lower(?))>0""")
        args.append(term)
    if attention_only:
        where += ["e.attention<>'quiet'", "(seen.seq IS NULL OR (e.finished,e.seq)>(seen.finished,seen.seq))"]
    rows = db.execute(
        f"""WITH matches AS (SELECT e.seq,e.finished,e.overview,row_number() OVER (
        PARTITION BY e.question ORDER BY e.finished DESC,e.seq DESC) AS n FROM question_editions e
        LEFT JOIN question_reviews r USING(question) LEFT JOIN question_editions seen ON seen.seq=r.through_seq
        WHERE {" AND ".join(where)})
        SELECT * FROM matches WHERE n=1 ORDER BY finished DESC,seq DESC LIMIT ? OFFSET ?""",
        (*args, limit, offset),
    ).fetchall()
    return [outline(row) for row in rows]


def history(db, *, personal=False, offset=0, limit=40):
    rows = db.execute(
        f"""SELECT overview,trial FROM question_editions e WHERE {visibility(db, personal)}
        ORDER BY finished DESC,seq DESC LIMIT ? OFFSET ?""",
        (limit, offset),
    )
    return [outline(row) | {"trial": row["trial"]} for row in rows]


def review(db, row, answers=None):
    if answers is None:
        answers = [
            r[0]
            for r in db.execute(
                """SELECT r.id FROM question_requests r JOIN question_editions e
                ON e.edition=r.answer_edition WHERE r.state='answered' AND e.question=? AND (e.finished,e.seq)<=(?,?)
                AND json_extract(e.overview,'$.as_of')<=?""",
                (row["question"], row["finished"], row["seq"], json.loads(row["overview"])["as_of"]),
            )
        ]
    db.execute(
        """INSERT INTO question_reviews VALUES(?,?) ON CONFLICT(question) DO UPDATE
        SET through_seq=excluded.through_seq WHERE
        (SELECT finished,seq FROM question_editions WHERE seq=excluded.through_seq)>
        (SELECT finished,seq FROM question_editions WHERE seq=through_seq)""",
        (row["question"], row["seq"]),
    )
    for ident in answers:
        db.execute("INSERT OR IGNORE INTO question_settings VALUES(?, '1')", ("seen:" + ident,))
    record_change(db, {"type": "review", "edition": row["edition"], "answers": answers})


def feedback(db, row, interruption, inspected):
    if (
        interruption
        not in ("Wanted a notification", "Today was enough", "History was enough", "Should have surfaced")
        or len(inspected) > 500
    ):
        raise ValueError("Choose how you wanted to receive this outcome.")
    recorded = now()
    db.execute(
        """INSERT INTO question_feedback VALUES(?,?,?,?) ON CONFLICT(edition) DO UPDATE
        SET interruption=excluded.interruption,inspected=excluded.inspected,recorded=excluded.recorded""",
        (row["edition"], interruption, inspected, recorded),
    )
    record_change(
        db,
        {
            "type": "feedback",
            "edition": row["edition"],
            "interruption": interruption,
            "inspected": inspected,
            "at": recorded,
        },
    )


def request(db, row, section, prompt, key, kind="ask"):
    if (
        not isinstance(key, str)
        or not REF.fullmatch(key)
        or not 5 <= len(prompt.strip()) <= 1500
        or kind not in ("ask", "watch")
    ):
        raise ValueError("Supply a question and request key.")
    if section:
        selection(db, row, section)
    ident = ref("request", row["edition"], key)
    db.execute(
        """INSERT INTO question_requests(id,edition,section,prompt,kind,state,created)
        VALUES(?,?,?,?,?,'waiting',?) ON CONFLICT(id) DO NOTHING""",
        (ident, row["edition"], section, prompt.strip(), kind, now()),
    )
    saved = db.execute("SELECT * FROM question_requests WHERE id=?", (ident,)).fetchone()
    if (saved["section"], saved["prompt"], saved["kind"]) != (section, prompt.strip(), kind):
        raise ValueError("Request key already used for another question.")
    record_change(
        db,
        {
            "type": "request",
            "edition": row["edition"],
            "id": ident,
            "key": key,
            "kind": kind,
            "section": section,
            "prompt": prompt.strip(),
            "at": saved["created"],
        },
    )
    return dict(saved)


def pending(db, *, personal=False):
    return [
        dict(r)
        for r in db.execute(f"""SELECT r.*,e.question FROM question_requests r
        JOIN question_editions e USING(edition) WHERE state='waiting' AND {visibility(db, personal)}
        ORDER BY r.created,r.id LIMIT 30""")
    ]


def resolve(db, ident, answer, evidence_edition, *, personal=False):
    row = db.execute(
        f"""SELECT r.*,e.question FROM question_requests r JOIN question_editions e USING(edition)
        WHERE r.id=? AND {visibility(db, personal)}""",
        (ident,),
    ).fetchone()
    if not row or not 5 <= len(answer.strip()) <= 3000:
        raise ValueError("Unknown request or invalid answer.")
    cited = edition(db, row["question"], evidence_edition, personal=personal)
    if row["kind"] == "watch":
        original = edition(db, row["question"], row["edition"], personal=personal)
        sections = unpack(db, cited["record"])["sections"]
        original_sections = unpack(db, original["record"])["sections"]
        fresh = any(
            s["type"] in ("passage", "scenario") and original_sections.get(k) != s
            for k, s in sections.items()
        )
        older = (cited["finished"], cited["seq"]) <= (original["finished"], original["seq"])
        earlier_cutoff = json.loads(cited["overview"])["as_of"] < json.loads(original["overview"])["as_of"]
        if older or earlier_cutoff or cited["attention"] in ("quiet", "gap") or not fresh:
            raise ValueError("A watch needs later evidence for its condition.")
    if row["state"] == "answered" and (row["answer"], row["answer_edition"]) != (
        answer.strip(),
        cited["edition"],
    ):
        raise ValueError("Request already answered.")
    db.execute(
        "UPDATE question_requests SET state='answered',answer=?,answer_edition=? WHERE id=?",
        (answer.strip(), cited["edition"], ident),
    )
    record_change(
        db,
        {
            "type": "answer",
            "id": ident,
            "edition": row["edition"],
            "answer": answer.strip(),
            "answer_edition": cited["edition"],
        },
    )
    return {"id": ident, "state": "answered", "edition": cited["edition"]}


def record_change(db, change):
    db.execute(
        "INSERT OR IGNORE INTO question_changes(token,edition,payload) VALUES(?,?,?)",
        (ref("change", change), change["edition"], encode(change)),
    )


def accept_change(db, change):
    if db.execute("SELECT 1 FROM question_changes WHERE token=?", (ref("change", change),)).fetchone():
        return False
    row = db.execute("SELECT * FROM question_editions WHERE edition=?", (change["edition"],)).fetchone()
    if not row:
        raise ValueError("Edition must be published before its activity.")
    action = change["type"]
    if action == "review":
        review(db, row, change.get("answers", []))
    elif action == "feedback":
        db.execute(
            """INSERT INTO question_feedback VALUES(?,?,?,?) ON CONFLICT(edition) DO UPDATE
            SET interruption=excluded.interruption,inspected=excluded.inspected,recorded=excluded.recorded
            WHERE excluded.recorded>recorded""",
            (row["edition"], change["interruption"], change["inspected"], instant(change["at"])),
        )
    elif action == "request":
        if change["id"] != ref("request", row["edition"], change["key"]) or change["kind"] not in (
            "ask",
            "watch",
        ):
            raise ValueError("Invalid follow-up identity.")
        if change["section"]:
            selection(db, row, change["section"])
        db.execute(
            """INSERT INTO question_requests(id,edition,section,prompt,kind,state,created)
            VALUES(?,?,?,?,?,'waiting',?) ON CONFLICT(id) DO NOTHING""",
            (
                change["id"],
                row["edition"],
                change["section"],
                change["prompt"],
                change["kind"],
                instant(change["at"]),
            ),
        )
        saved = db.execute(
            "SELECT edition,section,prompt,kind FROM question_requests WHERE id=?", (change["id"],)
        ).fetchone()
        if tuple(saved) != (row["edition"], change["section"], change["prompt"], change["kind"]):
            raise ValueError("Conflicting follow-up request.")
    elif action == "answer":
        resolve(db, change["id"], change["answer"], change["answer_edition"], personal=True)
    else:
        raise ValueError("Unknown reader activity.")
    record_change(db, change)
    return True

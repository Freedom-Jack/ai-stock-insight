"""Assistant access to the same scoped editions and selections used by the reader."""

import json

from . import questions
from .question_views import atomic

TEXT = {"type": "string", "maxLength": 1500}
STRINGS = {"type": "array", "items": {"type": "string"}}
OBSERVATION = {
    "type": "object",
    "properties": {
        "company": TEXT,
        "period": TEXT,
        "state": {"enum": ["mentioned", "checked", "missing"]},
        "passage_id": {
            "type": "string",
            "description": "Saved passage for this company and quarter. Required for mentioned or checked.",
        },
    },
    "required": ["company", "period", "state"],
    "additionalProperties": False,
}
FINDING = {
    "type": "object",
    "properties": {
        "question_key": {
            "type": "string",
            "description": "Stable across later runs for this research question.",
        },
        "run_key": {"type": "string", "description": "Unique to the finished run. Reuse on retry."},
        "title": TEXT,
        "summary": {"type": "string", "maxLength": 3000},
        "reason": TEXT,
        "as_of": {"type": "string", "description": "Public information cutoff with UTC offset."},
        "finished": {"type": "string"},
        "attention": {"enum": list(questions.ATTENTION)},
        "subjects": STRINGS,
        "passage_ids": STRINGS,
        "next_check": TEXT,
        "trend": {
            "type": "object",
            "properties": {
                "companies": STRINGS,
                "periods": STRINGS,
                "observations": {"type": "array", "items": OBSERVATION},
            },
            "required": ["companies", "periods", "observations"],
            "additionalProperties": False,
        },
    },
    "required": ["question_key", "run_key", "title", "summary", "reason", "as_of", "attention"],
    "additionalProperties": False,
}
OPERATIONS = {
    "search_questions": ("Find saved research by company, subject or question.", {"query": TEXT}, []),
    "read_question": (
        "Read one immutable edition or its selected scenario, trade, or source passage.",
        {"question": TEXT, "edition": TEXT, "section": TEXT},
        ["question"],
    ),
    "ask_about_question": (
        "Queue a follow-up with its exact source section. Reuse request_key on retry.",
        {"question": TEXT, "edition": TEXT, "section": TEXT, "prompt": TEXT, "request_key": TEXT},
        ["question", "edition", "prompt", "request_key"],
    ),
    "list_question_requests": (
        "Read pending inquiries and evidence watches with their pinned edition and section.",
        {},
        [],
    ),
    "answer_question_request": (
        "Answer an inquiry using a saved edition of the same question. Fulfil a watch only when later evidence establishes its condition.",
        {"request_id": TEXT, "answer": TEXT, "evidence_edition": TEXT},
        ["request_id", "answer", "evidence_edition"],
    ),
    "publish_finding": (
        "Publish a private cited finding or company-by-quarter observations from saved passage IDs.",
        {"finding": FINDING},
        ["finding"],
    ),
}


def specs(personal, reader=False):
    return [
        {
            "name": name,
            "description": desc,
            "inputSchema": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        }
        for name, (desc, properties, required) in OPERATIONS.items()
        if (personal and not reader) or name != "publish_finding"
    ]


def call(db, name, args, personal, *, reader=False):
    _, properties, required = OPERATIONS[name]
    if (
        not isinstance(args, dict)
        or not set(required) <= args.keys() <= properties.keys()
        or any(not isinstance(v, str) or len(v) > 3000 for k, v in args.items() if k != "finding")
    ):
        raise ValueError("Invalid question tool arguments.")
    if name == "publish_finding":
        if not personal or reader:
            raise ValueError("Unknown tool.")
        from .question_findings import publish_finding

        return publish_finding(db, args["finding"])
    if name == "search_questions":
        return questions.search(db, args.get("query", ""), personal=personal)
    if name == "read_question":
        return questions.read(
            db, args["question"], args.get("edition"), args.get("section"), personal=personal
        )
    if name == "list_question_requests":
        return questions.pending(db, personal=personal)
    with atomic(db):
        if name == "ask_about_question":
            row = questions.edition(db, args["question"], args["edition"], personal=personal)
            return questions.request(db, row, args.get("section", ""), args["prompt"], args["request_key"])
        result = questions.resolve(
            db, args["request_id"], args["answer"], args["evidence_edition"], personal=personal
        )
        if not reader:
            notify_answer(db, args["request_id"])
        return result


def notify_answer(db, ident):
    from . import delivery

    r = db.execute(
        """SELECT e.question,r.answer_edition FROM question_requests r JOIN question_editions e
        ON e.edition=r.answer_edition WHERE r.id=? AND r.state='answered'""",
        (ident,),
    ).fetchone()
    if r:
        delivery.enqueue(
            db,
            key="question:" + ident,
            title="Stock Insight research update",
            message="A question or evidence condition you followed has an answer.",
            report_path=f"/questions/{r['question']}/{r['answer_edition']}",
        )


def response(db, name, args, personal, *, reader=False):
    try:
        data = call(db, name, args, personal, reader=reader)
        return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "isError": False}
    except (TypeError, ValueError) as exc:
        return {"content": [{"type": "text", "text": str(exc)[:260]}], "isError": True}

"""Server-rendered investigation views shared by the desk and the private reader."""

import json
import re
import sys
from contextlib import closing, contextmanager
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from . import questions, ui_language
from .db import uid

TEMPLATES = ui_language.templates(directory=Path(__file__).with_name("templates"))


@contextmanager
def atomic(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def amount(value, sample, units, signed=False):
    from .portfolio_report import format_loss
    return format_loss(value,sample["currency"],sample["capital"],units=="capital" or sample["unit"]=="weight",signed)


def scenarios(rows, item, selected, trade, units):
    latest = next(s for s in item["sections"].values() if s["type"] == "scenario")
    if trade < 0 or trade >= max(1, len(latest["trades"])) or units not in ("amount", "capital"):
        raise ValueError("Invalid comparison selection.")
    charts, chosen = [], None
    for r in rows:
        sample = next(s for s in json.loads(r["record"])["sections"].values() if s["type"] == "scenario")
        if (sample["snapshot"], sample["trades"]) != (latest["snapshot"], latest["trades"]):
            continue
        base = sample["baseline"]
        alt = sample["alternatives"][trade] if sample["alternatives"] else None
        measured = alt["incremental"] if alt else base
        val = measured.get("loss") if measured and sample["historical"] else None
        interval = measured.get("loss_range") if measured and not sample["historical"] else None
        label = amount(val, sample, units, bool(alt))
        if interval:
            label = " to ".join(amount(v, sample, units, bool(alt)) for v in interval)
        details = {
            "edition": r["edition"],
            "sample": sample,
            "value": val,
            "label": label,
            "trade": alt,
            "requested_trade": sample["trades"][trade] if sample["trades"] else None,
            "measured": measured,
            "key": sample["ref"] + (f"~{trade}" if sample["trades"] else ""),
        }
        charts.append(details)
        if r["edition"] == selected:
            chosen = details
    if selected and not chosen:
        raise ValueError("Unknown scenario for this edition.")
    denominator = max((abs(r["value"]) for r in charts if r["value"] is not None), default=0)
    for r in charts:
        r["width"] = 100 * abs(r["value"]) / denominator if denominator and r["value"] is not None else 0
    groups = {}
    for chart in charts:
        sample = chart["sample"]
        if sample["historical"]:
            scenario = sample["scenario"]
            groups.setdefault((scenario["window"], scenario["count"]), set()).add(scenario["benchmark"])

    def ordering(chart):
        sample = chart["sample"]
        if not sample["historical"]:
            return (1, 0, 0, "")
        scenario = sample["scenario"]
        return (
            0,
            -len(groups[(scenario["window"], scenario["count"])]),
            -scenario["window"],
            scenario["benchmark"],
        )

    charts.sort(key=ordering)
    if chosen is None and latest["status"] == "benchmark_gap":
        chosen = next(c for c in charts if c["edition"] == item["edition"])
    return charts, chosen or charts[0]


def timeline(db, rows):
    seen, prior, events = set(), {}, []
    for row in reversed(rows):
        item = questions.unpack(db, row["record"])
        passages = []
        for key, p in item["sections"].items():
            if p["type"] != "passage" or key in seen:
                continue
            seen.add(key)
            p = dict(p, section=key)
            identity = (p.get("origin"), p.get("url"), p.get("locator"))
            url = urlsplit(p.get("url") or "")
            issuer = re.match(r"/archives/edgar/data/(\d+)/", url.path, re.I)
            form = re.search(r"\b10-[QK]\b", p["title"] + " " + p["locator"], re.I)
            if url.hostname in ("www.sec.gov", "sec.gov") and issuer and form and p["locator"]:
                identity = ("SEC filing", issuer[1], form[0].upper(), p["locator"].strip().casefold())
            older = prior.get(identity) if all(identity) else None
            if older and p["text"] != older:
                a, b = older.split(), p["text"].split()
                changes = []
                for tag, i, j, k, l in SequenceMatcher(None, a, b).get_opcodes():
                    if tag in ("delete", "replace"):
                        changes.append(("del", " ".join(a[i:j])))
                    if tag in ("insert", "replace"):
                        changes.append(("ins", " ".join(b[k:l])))
                    if tag == "equal":
                        changes.append(("same", " ".join(b[k:l])))
                p["changes"] = changes
            prior[identity] = p["text"]
            passages.append(p)
        events.append({"item": item, "passages": passages})
    return events


def today(db):
    answers = db.execute("""SELECT r.prompt,r.answer,r.answer_edition,e.question FROM question_requests r
                JOIN question_editions e ON e.edition=r.answer_edition LEFT JOIN question_settings seen
                ON seen.key='seen:'||r.id WHERE r.state='answered' AND seen.key IS NULL
                ORDER BY e.finished DESC,r.created DESC LIMIT 20""").fetchall()
    cards = []
    answered = set()
    for answer in answers:
        if answer["answer_edition"] in answered:
            continue
        answered.add(answer["answer_edition"])
        cards.append({"title": answer["prompt"], "reason": answer["answer"],
                      "url": f"/questions/{answer['question']}/{answer['answer_edition']}#followups"})
    cards.extend(item for item in questions.search(db, personal=True, attention_only=True)
                 if item["edition"] not in answered)
    return {
        "cards": cards,
        "trial_count": db.execute("SELECT count(trial) FROM question_editions").fetchone()[0],
        "checked": db.execute("""SELECT count(*) FROM question_editions WHERE attention='quiet'
                AND finished>=strftime('%Y-%m-%dT%H:%M:%S','now','-1 day')""").fetchone()[0],
    }


def latest_portfolio(db):
    row = db.execute("""SELECT overview FROM question_editions
        WHERE kind='portfolio'
        ORDER BY finished DESC,seq DESC LIMIT 1""").fetchone()
    return questions.outline(row) if row else None


def portfolio_preview(db):
    item = latest_portfolio(db)
    if not item or not item.get("comparison"):
        return None
    row = questions.edition(db, item["question"], item["edition"], personal=True)
    trade = item.get("focus_trade", 0)
    charts, _ = scenarios(questions.editions(db, row, full=True), questions.unpack(db, row["record"]), "", trade, "amount")
    groups = {}
    for chart in charts:
        sample = chart["sample"]
        if sample["historical"] and chart["value"] is not None:
            scenario = sample["scenario"]
            group = groups.setdefault((scenario["window"], scenario["count"]), {})
            group.setdefault(scenario["benchmark"], chart)
    for (window, count), series in groups.items():
        if len(series) < 2:
            continue
        preview = []
        for benchmark, chart in list(series.items())[:3]:
            query = urlencode({"scenario": chart["edition"], "trade": trade})
            preview.append({
                "benchmark": benchmark, "value": chart["label"], "increase": chart["value"] > 0,
                "width": chart["width"], "url": f"{item['url']}?{query}#sample",
            })
        return dict(url=item["url"], summary=item["summary"], as_of=item["as_of"], comparison=preview,
                    model=next(iter(series.values()))["sample"]["model"], window=window, count=count)
    return None


def mount(app, connect_db, fields, csrf, *, reader=False, templates=TEMPLATES):
    def render(req, name, **values):
        return templates.TemplateResponse(
            request=req,
            name="questions.html",
            context={
                "screen": name,
                "reader": reader,
                "csrf": csrf,
                "key": uid("ask"),
                "labels": questions.ATTENTION,
                "money": amount,
                **values,
            },
        )

    if reader:

        @app.get("/")
        @app.get("/today")
        def remote_home(req: Request):
            with closing(connect_db()) as db:
                return render(req, "today", **today(db))

    @app.get("/questions")
    def library(req: Request, q: str = "", page: int = 0, collection: str = "all"):
        from . import selection
        if not 0 <= page <= 100000 or collection not in {"all","review","comparisons"} or len(q)>350:
            raise ValueError("Invalid page.")
        with closing(connect_db()) as db:
            return render(
                req,
                "library",
                q=q,
                page=page,
                collection=collection,
                comparisons=selection.library(db, q, page) if not reader and collection != "review" else [],
                items=[] if collection=="comparisons" else questions.search(db, q, personal=True,
                    attention_only=collection=="review", limit=30, offset=page * 30),
            )

    @app.get("/questions/history")
    def history(req: Request, page: int = 0):
        if not 0 <= page <= 100000:
            raise ValueError("Invalid page.")
        with closing(connect_db()) as db:
            return render(
                req,
                "history",
                q="",
                page=page,
                items=questions.history(db, personal=True, limit=30, offset=page * 30),
            )

    @app.get("/questions/trial")
    def trial(req: Request):
        with closing(connect_db()) as db:
            rows = db.execute("""SELECT e.overview,e.trial,f.interruption,f.inspected FROM question_editions e
                LEFT JOIN question_feedback f USING(edition) WHERE trial IS NOT NULL OR f.edition IS NOT NULL
                ORDER BY e.trial IS NULL,e.trial,e.seq""")
            return render(req, "trial", entries=[questions.outline(r) | dict(r) for r in rows])

    @app.get("/questions/{qid}")
    @app.get("/questions/{qid}/{eid}")
    def detail(
        req: Request,
        qid: str,
        eid: str | None = None,
        scenario: str = "",
        trade: int | None = None,
        units: str = "amount",
        section: str = "",
    ):
        with closing(connect_db()) as db:
            row = questions.edition(db, qid, eid, personal=True)
            rows = questions.editions(db, row, full=True)
            item = questions.unpack(db, row["record"])
            view = {
                "events": [],
                "charts": [],
                "selected": None,
                "context_edition": row["edition"],
                "section": section,
                "note": None,
            }
            if section:
                questions.selection(db, row, section)
            if item["kind"] == "portfolio":
                if section and item["sections"].get(section.partition("~")[0], {}).get("type") == "scenario":
                    scenario = row["edition"]
                    if "~" in section:
                        trade = int(section.partition("~")[2])
                trade = item.get("focus_trade", 0) if trade is None else trade
                charts, selected = scenarios(rows, item, scenario, trade, units)
                view.update(
                    charts=charts,
                    selected=selected,
                    context_edition=selected["edition"],
                    section=selected["key"],
                )
                view["note"] = next(
                    (
                        s["text"]
                        for r in rows
                        for s in json.loads(r["record"])["sections"].values()
                        if s["type"] == "note"
                    ),
                    None,
                )
            else:
                view["events"] = timeline(db, rows)
            view["local_read"] = ""
            if not reader:
                view["has_newer"] = questions.edition(db, qid, personal=True)["edition"] != row["edition"]
                view["selection_origin"] = db.execute("""SELECT w.selection_id,w.instrument_id FROM selection_reviews w
                    JOIN question_editions e ON e.edition=w.latest_edition WHERE e.question=?""",(qid,)).fetchone()
                view["acquisition_listing"] = db.execute("""SELECT t.instrument_id FROM merger_editions m
                    JOIN merger_topics t ON t.id=m.topic WHERE m.edition=?""",(row["edition"],)).fetchone()
                folder = Path(db.execute("PRAGMA database_list").fetchone()[2]).parent
                python = Path(sys.executable)
                if python.name.casefold() == "pythonw.exe":
                    python = python.with_name("python.exe")
                args = [
                    str(python),
                    "-m",
                    "stockinsight",
                    "--data-dir",
                    str(folder),
                    "questions",
                    "read",
                    qid,
                    "--edition",
                    view["context_edition"],
                ]
                if view["section"]:
                    args += ["--section", view["section"]]
                # The desk runs on Windows. Quote every argument for a pasted PowerShell command.
                view["local_read"] = "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in args)
            requests = db.execute(
                """SELECT r.* FROM question_requests r JOIN question_editions e USING(edition)
                LEFT JOIN question_editions answer ON answer.edition=r.answer_edition WHERE e.question=?
                AND (e.finished,e.seq)<=(?,?) AND json_extract(e.overview,'$.as_of')<=?
                AND (answer.seq IS NULL OR ((answer.finished,answer.seq)<=(?,?)
                    AND json_extract(answer.overview,'$.as_of')<=?)) ORDER BY r.created DESC LIMIT 20""",
                (qid, row["finished"], row["seq"], item["as_of"], row["finished"], row["seq"], item["as_of"]),
            ).fetchall()
            return render(
                req,
                "detail",
                item=item,
                editions=questions.editions(db, row),
                requests=requests,
                trade=trade,
                units=units,
                trial_number=row["trial"],
                feedback=db.execute(
                    "SELECT * FROM question_feedback WHERE edition=?", (row["edition"],)
                ).fetchone(),
                **view,
            )

    @app.post("/questions/{qid}/{eid}/{action}")
    async def act(req: Request, qid: str, eid: str, action: str):
        data = await fields(req)

        def save():
            with closing(connect_db()) as db, atomic(db):
                row = questions.edition(db, qid, eid, personal=True)
                if action == "feedback":
                    questions.feedback(db, row, data.get("interruption", ""), data.get("inspected", ""))
                elif action == "review":
                    questions.review(db, row)
                    return "/today"
                elif action in ("ask", "watch"):
                    questions.request(
                        db, row, data.get("section", ""), data.get("prompt", ""), data.get("key", ""), action
                    )
                    if row["kind"] == "portfolio" and data.get("reading_edition") and data.get("section"):
                        parent = questions.edition(db, qid, data["reading_edition"], personal=True)
                        trade = int(data["section"].partition("~")[2] or 0)
                        units = data.get("units", "amount")
                        scenarios(questions.editions(db, parent, full=True), questions.unpack(db, parent["record"]),
                                  eid, trade, units)
                        query = urlencode({"scenario": eid, "trade": trade, "units": units})
                        return f"/questions/{qid}/{parent['edition']}?{query}#followups"
                    if data.get("section"):
                        return (
                            f"/questions/{qid}/{eid}?"
                            + urlencode({"section": data["section"]})
                            + "#followups"
                        )
                else:
                    raise ValueError("Unknown question action.")
                return f"/questions/{qid}/{eid}#followups"

        return RedirectResponse(await run_in_threadpool(save), 303)

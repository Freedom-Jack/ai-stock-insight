"""Publication contract for new research tools and comparable company observations."""

import re

from . import evidence, questions
from .db import instant, is_fixture, write
from .question_sources import passage


def string(data, key, limit):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"Invalid {key}.")
    return value.strip()


def source(db, ident, cutoff):
    if not isinstance(ident, str):
        raise ValueError("Supply a saved passage ID.")
    r = db.execute(
        """SELECT d.instrument_id FROM evidence_passages p JOIN documents d ON d.id=p.document_id
        WHERE p.id=?""",
        (ident,),
    ).fetchone()
    if not r:
        raise ValueError("Unknown evidence passage.")
    return evidence.get(db, r[0], ident, cutoff, fixture=is_fixture(db))


def grid(db, data, cutoff):
    companies, periods, observations = (data.get(k) for k in ("companies", "periods", "observations"))
    if (
        not isinstance(companies, list)
        or not 2 <= len(companies) <= 80
        or not all(isinstance(x, str) and 1 <= len(x) <= 60 for x in companies)
        or len(set(companies)) != len(companies)
        or not isinstance(periods, list)
        or not 2 <= len(periods) <= 16
        or not all(isinstance(x, str) and re.fullmatch(r"[0-9]{4}-Q[1-4]", x) for x in periods)
        or sorted(set(periods)) != periods
        or not isinstance(observations, list)
        or len(observations) > len(companies) * len(periods)
    ):
        raise ValueError("Choose distinct companies and chronologically ordered comparable quarters.")
    cells, cited = {}, {}
    for obs in observations:
        if not isinstance(obs, dict):
            raise ValueError("Invalid observation.")
        c, p, state = (obs.get(k) for k in ("company", "period", "state"))
        if (
            c not in companies
            or p not in periods
            or (c, p) in cells
            or state not in ("mentioned", "checked", "missing")
        ):
            raise ValueError("Each company and quarter needs one valid observation.")
        cell = {"state": state}
        if state != "missing":
            saved = source(db, obs.get("passage_id"), cutoff)
            listings = [r[0] for r in db.execute("SELECT id FROM instruments WHERE ticker=? OR id=?", (c, c))]
            if listings != [saved["instrument_id"]]:
                raise ValueError("The observation must cite the selected company's evidence.")
            if state == "checked" and saved["retention"] != "full":
                raise ValueError("A negative check needs a fully retained source.")
            cell["passage"] = saved["id"]
            cited[saved["id"]] = {"type": "passage", **passage(saved)}
        cells[c, p] = cell
    rows = [
        {"company": c, "cells": [cells.get((c, p), {"state": "missing"}) for p in periods]} for c in companies
    ]
    counts = [
        {
            "mentioned": sum(r["cells"][i]["state"] == "mentioned" for r in rows),
            "checked": sum(r["cells"][i]["state"] != "missing" for r in rows),
        }
        for i in range(len(periods))
    ]
    return {"type": "trend", "companies": rows, "periods": periods, "counts": counts}, cited


def publish_finding(db, data):
    if not isinstance(data, dict):
        raise ValueError("Expected a finding object.")
    topic, run, title, summary, reason = [
        string(data, k, n)
        for k, n in (
            ("question_key", 120),
            ("run_key", 120),
            ("title", 500),
            ("summary", 3000),
            ("reason", 700),
        )
    ]
    as_of = instant(string(data, "as_of", 48))
    attention = data.get("attention")
    if attention not in questions.ATTENTION:
        raise ValueError("Choose a supported attention state.")
    refs = data.get("passage_ids", [])
    subjects = data.get("subjects", [])
    if (
        not isinstance(refs, list)
        or len(refs) > 30
        or not isinstance(subjects, list)
        or len(subjects) > 80
        or not all(isinstance(s, str) and 0 < len(s) <= 60 for s in subjects)
    ):
        raise ValueError("Invalid subjects or passages.")
    next_check = data.get("next_check", "")
    if not isinstance(next_check, str) or len(next_check) > 1500:
        raise ValueError("Invalid next check.")
    kind = "trend" if "trend" in data else "finding"
    sections = {}
    for ident in refs:
        p = source(db, ident, as_of)
        sections[p["id"]] = {"type": "passage", **passage(p)}
    if kind == "trend":
        if not isinstance(data["trend"], dict):
            raise ValueError("Invalid trend observations.")
        matrix, cited = grid(db, data["trend"], as_of)
        sections.update(cited)
        sections["trend"] = matrix
    if not any(x["type"] == "passage" for x in sections.values()) and attention not in ("open", "gap"):
        raise ValueError("A finding needs saved evidence.")
    item = questions.packet(
        run,
        topic,
        kind=kind,
        scope="desk",
        title=title,
        subjects=subjects,
        as_of=as_of,
        finished=instant(data.get("finished", as_of)),
        attention=attention,
        reason=reason,
        summary=summary,
        sections=sections,
        next_check=next_check,
        label="Fixture workspace" if is_fixture(db) else "",
    )
    item["edition"] = questions.ref("edition", "desk", "published", topic, run)
    with write(db):
        existing = db.execute(
            "SELECT record FROM question_editions WHERE edition=?", (item["edition"],)
        ).fetchone()
        previous = db.execute(
            """SELECT record FROM question_editions WHERE question=? AND finished<=?
                AND json_extract(overview,'$.as_of')<=? ORDER BY finished DESC,seq DESC LIMIT 1""",
            (item["question"], item["finished"], as_of),
        ).fetchone()
        if existing:
            stored = questions.unpack(db, existing[0])
            if (
                stored.get("source_attention", stored["attention"]) == attention
                and stored.get("source_reason", stored["reason"]) == reason
            ):
                for k in ("attention", "reason", "source_attention", "source_reason"):
                    if k in stored:
                        item[k] = stored[k]
        elif previous and attention != "quiet":
            old = questions.unpack(db, previous[0])
            if (old["sections"], old["summary"], old["next_check"]) == (sections, summary, next_check):
                item.update(
                    source_attention=attention,
                    source_reason=reason,
                    attention="quiet",
                    reason="The evidence, conclusion and next check are unchanged.",
                )
        questions.publish(db, item)
    return questions.read(db, item["question"], item["edition"], personal=True)

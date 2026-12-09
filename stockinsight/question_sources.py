"""Publish reading editions from completed desk work, including pre-library workspaces."""

import json
from datetime import datetime, timezone

from . import evidence, portfolio, questions
from .db import is_fixture, write


def passage(p):
    return {
        "id": p.get("id") or p.get("passage_id"),
        "title": p.get("title") or "Source passage",
        "locator": p.get("locator", ""),
        "text": p.get("text", ""),
        "url": p.get("source_url") or p.get("url", ""),
        "origin": p.get("origin", ""),
        "published": p.get("published_at") or p.get("available_at"),
        "version": p.get("version_hash", ""),
    }


def narrative(
    db,
    *,
    source,
    topic,
    title,
    subjects,
    as_of,
    finished,
    summary,
    citations,
    hypothesis="",
    alternative="",
    gaps=(),
    checks=(),
    reason="",
    label="",
    scope="research",
    attention="changed",
    coverage=None,
    research_queue=None,
    trial=True,
    prompt="",
):
    sections = {}
    for p in citations:
        saved = passage(p)
        key = saved["id"] or questions.ref("source", saved["url"], saved["locator"], saved["text"])
        sections[key] = {"type": "passage", **saved}
    sections["interpretation"] = {
        "type": "interpretation",
        "hypothesis": hypothesis,
        "alternative": alternative,
        "gaps": list(gaps),
        "checks": list(checks),
    }
    if prompt and prompt != title:
        sections["question"] = {"type": "prompt", "text": prompt}
    if coverage is not None:
        sections["coverage"] = {"type": "coverage", "checks": coverage}
        if research_queue and research_queue["count"]:
            sections["coverage"]["research_queue"] = research_queue
    item = questions.packet(
        source,
        topic,
        kind="timeline",
        scope=scope,
        title=title,
        subjects=subjects,
        as_of=as_of,
        finished=finished,
        attention=attention,
        reason=reason,
        summary=summary,
        sections=sections,
        next_check=next(iter(checks), ""),
        label=label,
    )
    prior = db.execute(
        """SELECT record FROM question_editions WHERE question=?
        AND (finished,seq)<(?,coalesce((SELECT seq FROM question_editions WHERE edition=?),9223372036854775807))
        AND json_extract(overview,'$.as_of')<=? ORDER BY finished DESC,seq DESC LIMIT 1""",
        (item["question"], item["finished"], item["edition"], item["as_of"]),
    ).fetchone()
    if prior and citations:
        then = json.loads(prior[0])
        added = [s for k, s in sections.items() if s["type"] == "passage" and k not in then["sections"]]
        if added:
            item["evidence_update"] = {
                "earlier": then["as_of"],
                "current": item["as_of"],
                "source": added[0]["title"],
            }
    if prior and attention != "quiet":
        old = questions.unpack(db, prior[0])
        if old["sections"] == sections and old["summary"] == summary:
            item.update(attention="quiet", reason="The saved evidence and interpretation are unchanged.")
    if prior and coverage is not None:
        prior_coverage = json.loads(prior[0])["sections"].get("coverage", {})
        previous = prior_coverage.get("checks", [])
        prior_queue = prior_coverage.get("research_queue", {}).get("signature")
        queue = (research_queue or {}).get("signature")

        def incomplete(checks):
            return {(c["ticker"], c["provider"], c["state"]) for c in checks if c["state"] != "ok"}

        if queue and queue != prior_queue:
            item.update(attention="gap", reason="The set of unfinished event investigations changed.")
        elif prior_queue and not queue and research_queue is not None:
            item.update(attention="changed" if attention == "quiet" else attention,
                        reason="The previous research queue has cleared. See the case records for outcomes.")
        elif queue and queue == prior_queue and incomplete(previous) == incomplete(coverage):
            item.update(attention="quiet", reason="The same investigations are still awaiting results.")
        elif incomplete(previous) and attention == "quiet":
            item.update(attention="changed", reason="The previously missing source coverage has recovered.")
        elif incomplete(previous) and incomplete(previous) == incomplete(coverage) and attention == "gap":
            item.update(attention="quiet", reason="The same source coverage gap remains open.")
    return questions.publish(db, item, trial=trial)


def from_assistant(db, job_id, *, trial=True, destination=None):
    row = db.execute(
        """SELECT j.*,i.ticker,r.reason FROM assistant_jobs j JOIN instruments i ON i.id=j.instrument_id
        JOIN goal_dispatch d ON d.id=j.dispatch_id LEFT JOIN goal_relevance r ON r.id=d.decision_id
        WHERE j.id=? AND j.state='accepted'""",
        (job_id,),
    ).fetchone()
    b = json.loads(row["result"])
    title = b["title"]
    if row["parent"]:
        first, mark, _ = b["question"].partition("?")
        title = first + mark
    summary = (b["hypothesis"] or b["summary"]) if row["parent"] else b["summary"]
    edition = narrative(
        destination if destination is not None else db,
        source=job_id,
        topic=row["case_id"],
        title=title,
        subjects=[row["ticker"] or ""],
        as_of=row["cutoff"],
        finished=row["accepted_at"],
        summary=summary,
        citations=b["citations"],
        hypothesis=b["hypothesis"],
        alternative=" ".join(filter(None, [b["alternative"], *(p["qualification"] for p in b.get("guidance", {}).get("premises", []))])),
        gaps=b["gaps"],
        checks=b["next_observations"],
        reason="A later source adds evidence to your question."
        if row["parent"]
        else row["reason"] or "New cited evidence for a followed question.",
        label=b["label"],
        trial=trial,
        prompt=b["question"] if row["parent"] else "",
    )
    if destination is None:
        db.execute("INSERT OR IGNORE INTO question_case_editions VALUES(?,?)", (edition, job_id))
    return edition


def from_brief(db, brief_id, *, trial=True):
    row = db.execute(
        """SELECT b.*,c.question,c.cutoff,c.instrument_id,i.ticker,n.created_at FROM briefs b
        JOIN cases c ON c.id=b.case_id JOIN instruments i ON i.id=c.instrument_id JOIN inbox n ON n.brief_id=b.id
        WHERE b.id=?""",
        (brief_id,),
    ).fetchone()
    b, manifest = json.loads(row["body"]), json.loads(row["manifest"])
    cited = [evidence.get(db, row["instrument_id"], p, fixture=is_fixture(db)) for p in manifest["passages"]]
    gaps = [
        r["impact"]
        for r in db.execute(
            "SELECT id,impact FROM capability_gaps WHERE case_id=? ORDER BY id", (row["case_id"],)
        )
        if r["id"] in b["gaps"]
    ]
    return narrative(
        db,
        source=brief_id,
        topic=row["case_id"],
        title=manifest.get("context", {}).get("question", row["question"]),
        subjects=[row["ticker"] or ""],
        as_of=row["cutoff"] or row["as_of"],
        finished=row["created_at"],
        summary=b["conclusion"],
        citations=cited,
        hypothesis=" ".join(b.get("changes", [])),
        alternative=" ".join(b["alternative_explanations"]),
        checks=b["next_steps"],
        gaps=gaps,
        scope="desk",
        reason="An investigation you requested is ready.",
        attention="open" if b["status"] == "partial" else "changed",
        label="Fixture workspace" if is_fixture(db) else "",
        trial=trial,
    )


def from_blocked(db, run_id, *, trial=True):
    row = db.execute(
        """SELECT c.id,coalesce(json_extract(r.context,'$.question'),c.question) AS question,c.cutoff,i.ticker,j.detail,k.committed_at FROM runs r
        JOIN jobs j ON j.id=r.job_id JOIN cases c ON c.id=j.case_id JOIN instruments i ON i.id=c.instrument_id
        JOIN commits k ON k.seq=r.commit_seq WHERE r.id=? AND r.state='blocked'""",
        (run_id,),
    ).fetchone()
    return narrative(
        db,
        source=run_id,
        topic=row["id"],
        scope="desk",
        title=row["question"],
        subjects=[row["ticker"] or ""],
        as_of=row["cutoff"] or row["committed_at"],
        finished=row["committed_at"],
        summary=row["detail"] or "Required evidence is unavailable.",
        citations=[],
        attention="gap",
        reason="This investigation could not establish an answer.",
        label="Fixture workspace" if is_fixture(db) else "",
        trial=trial,
    )


def from_goal(db, dispatch, *, trial=True):
    r = db.execute(
        """SELECT d.*,p.objective,p.goal_id,g.reason,i.ticker,v.event_id FROM goal_dispatch d
        JOIN goal_plans p ON p.id=d.plan_id LEFT JOIN goal_relevance g ON g.id=d.decision_id
        LEFT JOIN instruments i ON i.id=g.instrument_id LEFT JOIN event_versions v ON v.id=g.event_version_id
        WHERE d.id=? AND d.state='complete'""",
        (dispatch,),
    ).fetchone()
    b = json.loads(r["body"])
    coverage = b.get("coverage")
    attention = "changed"
    reason = r["reason"] or "A followed research goal produced new evidence."
    if (threshold := b.get("threshold")):
        if threshold["matched"]:
            reason = "The verified financial comparison meets the adopted alert threshold."
        elif threshold["revises_alert"]:
            reason = "A new edition requires a correction to the earlier threshold alert."
        else:
            attention, reason = "quiet", "No verified threshold crossing was established."
    elif coverage is not None:
        gaps = [c for c in coverage if c["state"] != "ok"]
        if b.get("research_queue", {}).get("count"):
            attention, reason = "gap", "A scheduled report found event investigations still awaiting results."
        elif gaps or not coverage or b.get("missed"):
            attention, reason = "gap", "A required check was missed or lacks successful source coverage."
        else:
            attention, reason = (
                "quiet",
                "Scheduled checks completed. Individual findings appear under their questions.",
            )
    elif b.get("followthrough") or (not b.get("citations") and b.get("gaps")):
        attention, reason = "open", "The observed event still needs confirmation."
    edition = narrative(
        db,
        source=dispatch,
        topic=[r["goal_id"], r["event_id"], r["ticker"]],
        title=b.get("title", r["objective"]) if r["decision_id"] else r["objective"],
        subjects=[r["ticker"]] if r["ticker"] else [],
        as_of=r["ended_at"],
        finished=r["ended_at"],
        summary=b["summary"],
        citations=b.get("citations", []),
        gaps=b.get("gaps", []),
        checks=b.get("next_observations", []),
        reason=reason,
        attention=attention,
        scope="desk",
        coverage=coverage,
        research_queue=b.get("research_queue"),
        label="Fixture workspace" if is_fixture(db) else "",
        trial=trial,
    )
    db.execute("INSERT OR IGNORE INTO goal_reading_editions VALUES(?,?)",(edition,dispatch))
    return edition


def portfolio_takeaway(db, item, sample):
    """Choose a trade for the first view from comparable saved samples on this snapshot."""
    from .portfolio_report import displayed_loss,format_loss
    def neutral(value):
        return value if displayed_loss(value,sample["capital"],sample["unit"]=="weight") else 0.0
    samples = [sample]
    for (body,) in db.execute(
        "SELECT record FROM question_editions WHERE question=? AND finished<=?",
        (item["question"], item["finished"]),
    ):
        for s in json.loads(body)["sections"].values():
            if (
                s["type"] == "scenario"
                and s["snapshot"] == sample["snapshot"]
                and s["trades"] == sample["trades"]
            ):
                samples.append(s)
    best = None
    for index, trade in enumerate(sample["trades"]):
        values = [
            neutral(s["alternatives"][index]["incremental"]["loss"])
            for s in samples
            if s["historical"]
            and s["alternatives"]
            and s["alternatives"][index]["incremental"]["loss"] is not None
        ]
        if not values:
            continue
        low, high = min(values), max(values)
        rank = (low < 0 < high, high - low, max(abs(low), abs(high)))
        if best is None or rank > best[0]:
            best = (rank, index, trade["name"], low, high)
    if best:
        _, index, name, low, high = best

        def display(x):
            return format_loss(x,sample["currency"],sample["capital"],sample["unit"]=="weight",signed=True)

        values = display(low) if low == high else f"{display(low)} to {display(high)}"
        item["summary"] = (
            f"{name} changes average one-day loss by {values} across the saved historical samples."
        )
        item["focus_trade"] = index
        historical = sorted(
            (s for s in samples if s["historical"]), key=lambda s: s["scenario"]["window"], reverse=True
        )
        comparable = {}
        for s in historical:
            if not s["alternatives"]:
                continue
            group = comparable.setdefault((s["scenario"]["count"], s["scenario"]["window"]), {})
            value = s["alternatives"][index]["incremental"]["loss"]
            if value is not None:
                group.setdefault(s["scenario"]["benchmark"], neutral(value))
        group = next((g for g in comparable.values() if len(g) > 1), None)
        if group:
            scale = max((abs(v) for v in group.values()), default=0)
            item["comparison"] = [
                {
                    "benchmark": k,
                    "value": display(v),
                    "increase": v > 0,
                    "width": 100 * abs(v) / scale if scale else 0,
                }
                for k, v in list(group.items())[:3]
            ]
            if min(group.values()) < 0 < max(group.values()):
                item["reason"] = (
                    "The same trade raises loss against one benchmark and lowers it against another."
                )
        if sample["status"] == "benchmark_gap":
            item["summary"] += " The newest benchmark sample is unavailable."
            item["reason"] = "Missing benchmark returns prevent this check from updating the comparison."


def from_portfolio(db, result, *, trial=True, previous=None, changes=None, finished=None, note=None):
    s = result["scenario"]
    historic = s["kind"] == "historical_worst"
    caption = (
        f"{s['benchmark']} · {s['count']} worst of {s['window']} sessions"
        if historic
        else f"Assumed shock · {s['horizon']}"
    )
    trades = result["requested_alternatives"]
    symbols = sorted({s for a in trades for s in a["changes"]} | set(s.get("focus", [])))
    title = (
        "How do the proposed trades change downside?"
        if trades
        else "Where is the downside in this portfolio?"
    )
    if symbols:
        title += " " + " / ".join(symbols[:8])
    sample = {
        "type": "scenario",
        "label": caption,
        "historical": historic,
        "scenario": s,
        "ref": result["report_ref"],
        "snapshot": result["snapshot_ref"],
        "method": result["method"],
        "unit": result["unit"],
        "currency": result["currency"],
        "capital": result["capital"],
        "positions": result["position_count"],
        "model": result["kind"],
        "return_basis": result["return_basis"],
        "status": result["status"],
        "baseline": result["baseline"],
        "alternatives": result["alternatives"],
        "trades": trades,
        "dates": result.get("selected_dates", []),
        "benchmark_returns": result.get("benchmark_returns", {}),
        "benchmark_missing": result.get("benchmark_missing", []),
        "coverage_notes": result.get("coverage_notes", {}),
    }
    key = result["report_ref"]
    if finished is None:
        path = portfolio.store_root(db) / "reports" / (key + ".json")
        finished = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    item = questions.packet(
        key,
        [result["snapshot_ref"], trades],
        kind="portfolio",
        scope="portfolio",
        title=title,
        subjects=symbols,
        as_of=result["as_of"],
        finished=finished,
        attention="gap" if result["status"] == "benchmark_gap" else "changed",
        reason="The benchmark has missing returns."
        if result["status"] == "benchmark_gap"
        else "A saved scenario is ready to compare.",
        summary=caption,
        sections={key: sample},
        label="Fixture workspace" if trial and is_fixture(db) else "",
    )
    if note:
        item["sections"]["original_report"] = {"type": "note", "title": "Original analysis", "text": note}
    prior = None
    if previous:
        prior = db.execute(
            """SELECT question,edition,record FROM question_editions WHERE kind='portfolio'
            AND EXISTS (SELECT 1 FROM json_each(json_extract(overview,'$.sections')) WHERE value=?)
            ORDER BY seq DESC LIMIT 1""",
            (previous,),
        ).fetchone()
        if prior:
            item["question"] = prior[0]
    existing = db.execute(
        "SELECT edition,question FROM question_editions WHERE edition=?", (item["edition"],)
    ).fetchone()
    if previous and existing and existing["question"] != item["question"]:
        item["edition"] = questions.ref("edition", "portfolio", "portfolio", [item["question"], key])
        existing = db.execute(
            "SELECT edition FROM question_editions WHERE edition=?", (item["edition"],)
        ).fetchone()
    if existing:
        return existing[0]
    portfolio_takeaway(db, item, sample)
    if prior:
        old = json.loads(prior["record"])["sections"][previous]
        changed_inputs = {
            k: v
            for k, v in (changes or {}).items()
            if v and k in ("positions_changed", "new_or_revised_evidence", "retired_evidence")
        }
        item["sections"]["recheck"] = {"type": "recheck", "edition": prior["edition"], **changed_inputs}
        metrics = (
            "status",
            "capital",
            "positions",
            "baseline",
            "alternatives",
            "dates",
            "benchmark_missing",
            "coverage_notes",
        )
        if not changed_inputs and all(old.get(k) == sample.get(k) for k in metrics):
            item.update(attention="quiet", reason="The recheck found the same sampled losses and coverage.")
    return questions.publish(db, item, trial=trial)


def index_existing(db, *, force=False):
    """Backfill accepted work once. Producer hooks publish subsequent outcomes on completion."""
    if not force and db.execute("SELECT 1 FROM question_settings WHERE key='indexed'").fetchone():
        return
    with write(db):
        if not force and db.execute("SELECT 1 FROM question_settings WHERE key='indexed'").fetchone():
            return
        pending = []
        for query, func in [
            ("SELECT b.id,n.created_at FROM briefs b JOIN inbox n ON n.brief_id=b.id", from_brief),
            (
                "SELECT r.id,c.committed_at FROM runs r JOIN commits c ON c.seq=r.commit_seq WHERE r.state='blocked'",
                from_blocked,
            ),
            ("SELECT id,accepted_at FROM assistant_jobs WHERE state='accepted'", from_assistant),
            (
                """SELECT id,ended_at FROM goal_dispatch d WHERE state='complete' AND NOT EXISTS
            (SELECT 1 FROM assistant_jobs a WHERE a.dispatch_id=d.id) ORDER BY ended_at""",
                from_goal,
            ),
        ]:
            pending.extend((stamp, source, func) for source, stamp in db.execute(query))
        for _, source, func in sorted(pending, key=lambda e: e[:2]):
            scope = "research" if func is from_assistant else "desk"
            ident = questions.ref("edition", scope, "timeline", source)
            if not db.execute("SELECT 1 FROM question_editions WHERE edition=?", (ident,)).fetchone():
                func(db, source, trial=False)
        root = portfolio.store_root(db)
        for path in sorted((root / "reports").glob("*.json"), key=lambda p: (p.stat().st_mtime, p.name)):
            if portfolio.REFERENCE.fullmatch(path.stem):
                try:
                    report = portfolio.read_report(root, path.stem)
                except (ValueError, OSError):
                    stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
                    gap = questions.packet(
                        ["unverified", path.stem],
                        path.stem,
                        kind="finding",
                        scope="portfolio",
                        title="Can the saved portfolio result be verified?",
                        subjects=[],
                        as_of=stamp,
                        finished=stamp,
                        summary="The saved comparison could not be verified. Its results are unavailable.",
                        attention="gap",
                        reason="A portfolio check has a source gap.",
                        sections={},
                        next_check="Restore the original receipt and index the workspace again.",
                    )
                    if not db.execute(
                        "SELECT 1 FROM question_editions WHERE edition=?", (gap["edition"],)
                    ).fetchone():
                        questions.publish(db, gap, trial=False)
                    continue
                from_portfolio(db, report, trial=False)
                gap_id = questions.ref("edition", "portfolio", "finding", ["unverified", path.stem])
                repaired = db.execute("SELECT * FROM question_editions WHERE edition=?", (gap_id,)).fetchone()
                if repaired:
                    questions.review(db, repaired)
        db.execute("INSERT OR IGNORE INTO question_settings VALUES('indexed','1')")

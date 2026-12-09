"""Foreground operator commands for the private Stock Insight research desk."""

import argparse
import json
import os
import socket
import sqlite3
import sys
import webbrowser
from contextlib import closing
from pathlib import Path

from . import delivery, evidence, executor, local_research, memory, proactive, providers, research, sources_calendar, universe, workspace
from .db import connect, is_fixture

EXAMPLE = Path(__file__).with_name("fixtures") / "training-list.csv"
DEMO_QUESTION = "NVIDIA has fallen. Does the available evidence support buying after the release?"
DEMO_CUTOFF = "2024-08-29T12:00:00Z"


def display(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=True))


def _scenario_file(path):
    if path is None:
        return None
    with path.open("rb") as stream:
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise ValueError("Hypothetical inputs exceed 16 KiB.")
    scenario = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(scenario, dict):
        raise ValueError("Use a JSON object for hypothetical inputs.")
    return scenario


def select(db, value):
    options = universe.universe(db)["instruments"]
    exact = [i for i in options if i["id"] == value]
    if exact:
        return exact[0]
    matches = [i for i in options if i["ticker"] == value.upper()]
    if len(matches) != 1:
        raise ValueError("Select a unique active listing by the ID shown in universe")
    return matches[0]


def print_case(record):
    print(record["question"])
    print(f"Case {record['id']} | {record['instrument']['ticker']} | {record['jobs'][0]['state']}")
    if record["cutoff"]:
        print("Public-information cutoff", record["cutoff"])
    guide = record["jobs"][0].get("guidance")
    if guide:
        print("Current request", guide["original_request"])
        print("Provisional scope", guide["interpreted_goal"])
        for text in (*guide["scope_notes"], *(p["qualification"] for p in guide["premises"]), *guide["next_checks"]):
            print(text)
        for url in guide["method_references"]:
            print(url)
        if record["jobs"][0]["state"] == "discussed":
            return
    if not record["briefs"]:
        print(record["jobs"][0]["detail"] or "No accepted interpretation")
        return
    brief = record["briefs"][0]
    body = brief["body"]
    print(f"Revision {brief['revision']} | {brief['as_of']} | {brief['method']}")
    print(body["conclusion"])
    for item in body["claims"]:
        print(f"  [{item['type']}] {item['text']}")
        for ref in item["evidence_refs"]:
            p = brief["sources"][ref]
            print(f"    {p['title']} | {p['locator']} | {p['version_hash'][:12]} | {p['source_url']}")
    for g in record["gaps"]:
        if g["id"] in body["gaps"]:
            print("Gap:", g["impact"])
    for item in body["alternative_explanations"]:
        print("Alternative:", item)
    for item in body["next_steps"]:
        print("Next check:", item)


def demo(db):
    snap = universe.import_snapshot(db, EXAMPLE.read_bytes(), complete=True, source_id="demo")
    if snap["state"] != "complete":
        raise ValueError("Example list requires review in the fixture workspace")
    item = select(db, "NVDA")
    evidence.seed_fixture(db, item["id"])
    job = research.ask(db, item["id"], DEMO_QUESTION, cutoff=DEMO_CUTOFF, request_key="nvidia-demo-v1")
    row = db.execute("SELECT state,case_id FROM jobs WHERE id=?", (job,)).fetchone()
    if row["state"] in ("ready", "leased"):
        research.run_job(db, job)
    record = workspace.case_detail(db, row["case_id"])
    print("Offline fixture investigation")
    print_case(record)
    return 0 if record["briefs"] else 1


def build_parser():
    app = argparse.ArgumentParser(description=__doc__)
    app.add_argument("--data-dir", type=Path, help="Private workspace directory")
    app.add_argument("--fixture", action="store_true", help="Use the isolated fixture workspace")
    actions = app.add_subparsers(required=True, dest="action")
    from .portfolio_cli import add_commands
    add_commands(actions)
    library=actions.add_parser("questions",help="Index, search, publish or sync saved research")
    commands=library.add_subparsers(dest="question_command",required=True)
    commands.add_parser("index")
    commands.add_parser("search").add_argument("query",nargs="?",default="")
    section=commands.add_parser("read",help="Read a saved question or an exact selection")
    section.add_argument("question")
    section.add_argument("--edition")
    section.add_argument("--section")
    commands.add_parser("pending",help="Read waiting inquiries and evidence watches for this desk")
    reply=commands.add_parser("answer",help="Answer a queued inquiry using a saved edition")
    reply.add_argument("request_id")
    reply.add_argument("--edition",required=True)
    reply.add_argument("--answer",required=True)
    commands.add_parser("publish").add_argument("finding",type=Path)
    commands.add_parser("sync")
    for name in ("demo", "doctor", "universe", "cases", "fiscal-discover"):
        actions.add_parser(name)
    actions.add_parser("monitor-status", help="Show public source health, current events and price coverage")
    impact = actions.add_parser("impact-research", help="Investigate one frozen monitoring event using free public catalogs")
    impact.add_argument("event_id")
    impact.add_argument("version", type=int)
    impact.add_argument("--as-of", help="Replay using only material received through this timestamp")
    impact.add_argument("--budget", type=int, default=8, help="Maximum linked sources, from 1 to 16")
    impact.add_argument("--term", action="append", default=[], help="Additional local search term")
    impact.add_argument("--local-only", action="store_true", help="Search only material already on this desk")
    watch = actions.add_parser("impact-watch", help="Follow new desk evidence for a saved impact report")
    watch.add_argument("edition")
    watch.add_argument("choice", choices=("status", "start", "stop"))
    hist = actions.add_parser("monitor-history", help="Read event versions available at an observation cutoff")
    hist.add_argument("--as-of", required=True, help="UTC or offset timestamp")
    poll = actions.add_parser("monitor-check", help="Run one due public source check in this workspace")
    poll.add_argument("--source", help="Select one eligible source ID from monitor-status")
    verify = actions.add_parser("verify-sources")
    verify.add_argument("--after", default="", help="Continue a previous page of verification")
    for name, field in (
        ("accept", "snapshot_id"),
        ("case", "case_id"),
        ("run-job", "job_id"),
        ("cancel-job", "job_id"),
        ("continue", "case_id"),
        ("review", "brief_id"),
        ("fiscal-probe", "listing"),
    ):
        command = actions.add_parser(name)
        command.add_argument(field)
        if name == "continue":
            command.add_argument("--question", help="Investigate a revised question on the same case")
            command.add_argument("--scenario-file", type=Path, help="Optional JSON with revised hypothetical inputs")
        if name in ("continue", "run-job"):
            command.add_argument("--engine", choices=("local", "device", "responses"))
    file = actions.add_parser("import-list")
    file.add_argument("file", type=Path)
    file.add_argument("--source", default="personal")
    file.add_argument("--complete", action="store_true", help="Declare this a full replacement snapshot")
    binding = actions.add_parser("watch-file", help="Watch the selected complete instrument file while the desk runs")
    binding.add_argument("file", type=Path)
    binding.add_argument("--source", required=True)
    cap = actions.add_parser("capture")
    cap.add_argument("listing")
    cap.add_argument("--provider", choices=tuple(sources_calendar.ROUTE_LABELS), default="issuer")
    archive=actions.add_parser("export-case")
    archive.add_argument("case_id")
    archive.add_argument("file",type=Path)
    history=actions.add_parser("import-research")
    history.add_argument("listing")
    history.add_argument("file",type=Path)
    history.add_argument("--kind",choices=("case","conversation"),required=True)
    history.add_argument("--title",default="")
    lookup = actions.add_parser("passages")
    lookup.add_argument("listing")
    lookup.add_argument("--query")
    lookup.add_argument("--cutoff")
    lookup.add_argument("--at-commit", type=int, help="System-state replay through this local commit")
    comparison = actions.add_parser("compare")
    comparison.add_argument("listing")
    comparison.add_argument("current", help="Exact passage ID or unique fiscal-period label")
    comparison.add_argument("baseline", help="Exact passage ID or unique fiscal-period label")
    ask = actions.add_parser("ask")
    ask.add_argument("listing")
    ask.add_argument("question")
    ask.add_argument("--engine", choices=("local", "device", "responses"))
    ask.add_argument("--cutoff", help="Historical public-information cutoff with UTC offset")
    ask.add_argument("--queue", action="store_true", help="Save for later execution")
    ask.add_argument("--scenario-file", type=Path, help="Optional JSON with hypothetical weights, returns or fill prices")
    server = actions.add_parser("serve", aliases=["run"])
    server.add_argument("--port", type=int, default=8765, choices=range(1024, 65536), metavar="PORT")
    server.add_argument("--open", action="store_true")
    server.add_argument("--background", action="store_true", help="Run in the Windows taskbar notification area")
    return app


def operate(db, args):
    name = args.action
    from . import backup
    if backup.inspecting(db) and not (name in ("doctor","universe","cases","case","passages","compare","verify-sources","export-case","monitor-status","monitor-history")
            or name=="questions" and args.question_command in ("read","search","pending")
            or name=="impact-watch" and args.choice=="status"):
        raise ValueError("This is an inspection copy. Open its private Backup & recovery page to take over before changing research.")
    if name == "impact-research":
        from . import impact_research
        display(impact_research.run(db, args.event_id, args.version, cutoff=args.as_of, budget=args.budget,
                                    terms=args.term, public=not args.local_only))
        return 0
    if name == "impact-watch":
        from . import impact_watch
        result = (impact_watch.status(db, args.edition) if args.choice == "status" else
                  impact_watch.configure(db, args.edition, enabled=args.choice == "start"))
        display(result)
        return 0
    if name in ("monitor-status", "monitor-history", "monitor-check"):
        from . import monitor_market, monitor_stream
        if name == "monitor-status":
            display(monitor_stream.dashboard(db))
        elif name == "monitor-history":
            display(monitor_stream.history(db, args.as_of))
        else:
            sources = monitor_stream._sources(db, monitor_market.scope(db))
            if args.source and args.source not in sources:
                raise ValueError("Select an enabled source in the current scope.")
            chosen = {args.source: sources[args.source]} if args.source else sources
            source = monitor_stream.tick(db, sources=chosen)
            receipt = db.execute("SELECT * FROM feed_checks WHERE source_id=? ORDER BY id DESC LIMIT 1",
                                 (source,)).fetchone() if source else None
            display({"checked": source, "receipt": dict(receipt) if receipt else None})
            return int(bool(receipt and receipt["result"] not in ("200", "304")))
        return 0
    if name=="questions":
        from . import question_findings, question_sources, question_sync, questions
        question_sources.index_existing(db,force=args.question_command=="index")
        if args.question_command=="publish":
            display(question_findings.publish_finding(db,json.loads(args.finding.read_text(encoding="utf-8-sig"))))
        elif args.question_command=="sync":
            if not os.environ.get("STOCKINSIGHT_READER_URL") or not os.environ.get("STOCKINSIGHT_READER_PUBLISH_KEY") or is_fixture(db):
                raise ValueError("Configure a private reader destination on the trial desk.")
            while question_sync.tick(db,force=True):
                pass
            display({"synchronized":True})
        elif args.question_command=="read":
            display(questions.read(db,args.question,args.edition,args.section,personal=True))
        elif args.question_command=="pending":
            display(questions.pending(db,personal=True))
        elif args.question_command=="answer":
            from . import question_mcp
            display(question_mcp.call(db,"answer_question_request",{"request_id":args.request_id,
                "answer":args.answer,"evidence_edition":args.edition},personal=True))
        else:
            display(questions.search(db,getattr(args,"query",""),personal=True))
        return 0
    if name == "portfolio":
        from .portfolio_cli import run
        display(run(db, args))
        return 0
    if name == "demo":
        return demo(db)
    if name=="export-case":
        data=json.dumps(memory.export_case(db,args.case_id),ensure_ascii=False,separators=(",",":"))
        with args.file.open("x",encoding="utf-8") as output:
            output.write(data)
        return 0
    if name=="import-research":
        if not args.file.is_file() or args.file.stat().st_size>memory.LIMIT:
            raise ValueError("Select a bounded JSON research file")
        print(memory.import_record(db,select(db,args.listing)["id"],args.file.read_text(encoding="utf-8-sig"),args.kind,args.title))
        return 0
    if name == "import-list":
        result = universe.import_file(db, args.file, complete=args.complete, source_id=args.source)
        display(result)
        return int(result["state"] == "rejected")
    if name == "watch-file":
        from . import watch_files
        display(watch_files.bind(db, args.source, args.file))
        return 0
    if name == "accept":
        candidate = universe.accept_candidate(db, args.snapshot_id)
        display(candidate)
        return int(candidate["state"] == "rejected")
    elif name == "verify-sources":
        result = evidence.verify_documents(db, after=args.after)
        display(result)
        return int(bool(result["problems"]))
    elif name == "doctor":
        channel=delivery.dashboard(db)
        display(
            {
                "profile": "fixture" if is_fixture(db) else "local_trial",
                "python": sys.version.split()[0],
                "sqlite": sqlite3.sqlite_version,
                "journal_mode": db.execute("PRAGMA journal_mode").fetchone()[0],
                "schema": db.execute("SELECT max(version) FROM migrations").fetchone()[0],
                "integrity": db.execute("PRAGMA quick_check").fetchone()[0],
                "runtime": {"local_financial_tools": True, "on_device_model": local_research.model_available(),
                            "hosted_responses": executor.preflight()},
                "providers": providers.capabilities(db),
                "monitoring": "foreground while serve is running",
                  "notification_route":{k:channel[k] for k in ("channel","enabled","available")},
                  "limits":{"autonomous_attempts_per_utc_day":proactive.GLOBAL_DAILY_LIMIT,
                            "active_goals":db.execute("SELECT count(*) FROM goal_plans WHERE ended_at IS NULL").fetchone()[0],
                            "auto_corrections_per_utc_day":memory.DAILY_LIMIT},
            }
        )
    elif name == "universe":
        display(universe.universe(db))
    elif name == "cases":
        display(workspace.cases(db))
    elif name == "case":
        print_case(workspace.case_detail(db, args.case_id))
    elif name == "passages":
        item = select(db, args.listing)
        display(
            evidence.search(
                db,
                item["id"],
                args.cutoff,
                query=args.query,
                commit_seq=args.at_commit,
                fixture=is_fixture(db),
            )
        )
    elif name == "capture":
        result = evidence.capture_public(db, select(db, args.listing), provider=args.provider)
        display(result)
        return int(result["status"] != "ok")
    elif name == "compare":
        item = select(db, args.listing)
        periods = evidence.search(db, item["id"], fixture=is_fixture(db))

        def observation(value):
            matches = [
                p
                for p in periods
                if p["financial"] and (p["id"] == value or p["financial"]["period_label"] == value)
            ]
            if len(matches) != 1:
                raise ValueError("Select a unique observation from passages for this listing")
            return matches[0]

        display(evidence.compare_current(observation(args.current), observation(args.baseline), "period_trend"))
    elif name in ("fiscal-discover", "fiscal-probe"):
        result = (
            providers.discover_fiscal(db)
            if name == "fiscal-discover"
            else providers.probe_fiscal(db, select(db, args.listing))
        )
        display(result)
        return int(result["status"] != "ok")
    elif name == "cancel-job":
        print("Cancelled assignment in case", research.cancel(db, args.job_id))
    elif name == "review":
        research.review(db, args.brief_id)
    elif name in ("run-job", "ask", "continue"):
        if name == "ask":
            job = research.ask(db, select(db, args.listing)["id"], args.question, cutoff=args.cutoff,
                               scenario=_scenario_file(args.scenario_file))
        elif name == "continue":
            job = research.continuation(db, args.case_id, question=args.question, scenario=_scenario_file(args.scenario_file))
        else:
            job = args.job_id
        row = db.execute("SELECT case_id FROM jobs WHERE id=?", (job,)).fetchone()
        if not row:
            raise ValueError("Unknown job")
        print("Saved case", row[0], "| Job", job)
        if name == "ask" and args.queue:
            return 0
        engine = args.engine or ("device" if not is_fixture(db) and local_research.model_available() else "local")
        brief = research.run_job(db, job, engine=engine)
        case = workspace.case_detail(db, row[0])
        print_case(case)
        return int(brief is None and not any(j["id"] == job and j["state"] == "discussed" for j in case["jobs"]))
    return 0


def serve_desk(path, port, code, *, browser=False, terminal=True, desktop=None, started=None, csrf=None):
    from .web import application
    import uvicorn

    url = f"http://127.0.0.1:{port}"
    with closing(socket.socket()) as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        def request_stop():
            server.should_exit = True

        app = application(path, port, code, request_stop=request_stop, desktop=desktop, started=started,csrf=csrf)
        config = uvicorn.Config(app, host="127.0.0.1", port=port, proxy_headers=False,
                                access_log=False, server_header=False)
        server = uvicorn.Server(config)
        if terminal:
            print(f"Open {url}\nUsername: research\nTerminal password: {code}\nCtrl+C stops the private desk.",
                  flush=True)
        if browser:
            webbrowser.open(url + "/today")
        server.run(sockets=[listener])
        if not server.started:
            raise OSError("The workspace could not start. Check its scheduler and port.")


def main(argv=None):
    args = build_parser().parse_args(argv)
    fixture = args.fixture or args.action == "demo"
    folder = args.data_dir or Path(".stockinsight-demo" if fixture else ".stockinsight")
    path = folder / "research.sqlite3"
    try:
        if args.action in ("serve", "run") and args.background and os.name != "nt":
            raise ValueError("The taskbar launcher requires a Windows desktop session.")
        if args.action in ("serve","run") and args.background:
            from .launcher import start_tray_desk
            start_tray_desk(folder.resolve(),args.port,fixture=fixture)
            return 0
        with closing(connect(path, fixture=fixture)) as db:
            if args.action not in ("serve", "run"):
                return operate(db, args)
        os.environ["STOCKINSIGHT_DESK_PORT"] = str(args.port)
        from .launcher import browser_login

        password, csrf = browser_login(folder)
        serve_desk(path, args.port, password, browser=args.open, csrf=csrf)
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

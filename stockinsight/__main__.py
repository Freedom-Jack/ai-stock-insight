"""Run the single local service and administer its workspace."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from . import backup, config, continuity, db, portfolio_cli, universe


def create_server(folder, port):
    """Build the same loopback service for foreground and desktop hosts."""
    import uvicorn
    from . import release_status
    from .web import application

    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    path = folder / "research.sqlite3"
    if release_status.BUILD:
        release_status.check_workspace(path)
    with closing(db.connect(path)):
        pass
    web_key = config.secret(folder, "web", create=True)
    server = uvicorn.Server(uvicorn.Config(
        application(path, port, web_key), host="127.0.0.1", port=port,
        proxy_headers=False, access_log=False, server_header=False,
        use_colors=bool(sys.stdout and sys.stdout.isatty()),
    ))
    release_status.supervise(server, path)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m stockinsight")
    parser.add_argument("--data-dir", type=Path)
    actions = parser.add_subparsers(dest="command", required=True)
    serve = actions.add_parser("serve", help="Start the workbench, HTTP MCP endpoint and scheduler")
    serve.add_argument("--port", type=int, default=8765)
    key = actions.add_parser("key", help="Retrieve or initialize a credential for this workspace")
    key.add_argument("name", choices=("web", "mcp", "portfolio"))
    watch = actions.add_parser("watchlist-import", help="Import one read-only watchlist snapshot")
    watch.add_argument("file", type=Path)
    watch.add_argument("--source", default="personal")
    watch.add_argument("--complete", action="store_true")
    actions.add_parser("health", help="Inspect the local scheduler, feeds and assistant without contacting the server")
    recover = actions.add_parser("recover-gap", help="Review retained baseline releases across a workspace cutover")
    recover.add_argument("--since", required=True, help="Last verified previous check with explicit time zone")
    mark = actions.add_parser("mark-assisted",help="Exclude a manually handled public task from autonomous trials")
    mark.add_argument("task_id")
    validation = actions.add_parser("observe-study",help="Start a time-limited, silent public study validation")
    validation.add_argument("job_id")
    validation.add_argument("--until",required=True)
    split = actions.add_parser("confirm-split",help="Check reviewed terms against the SEC primary document")
    split.add_argument("--reviewed-text",action="store_true",help="Offline import from stdin: SEC primary URL "
                       "on the first line, then reviewed UTF-8 page text including the form and CIK")
    for flag in ("ticker","accession","effective-day","terms","effective"):
        split.add_argument("--"+flag,required=True)
    for flag in ("new-units","old-units"):
        split.add_argument("--"+flag,required=True,type=int)
    cancel = actions.add_parser("withdraw-split",help="Retire a superseded share-split check")
    cancel.add_argument("accession")
    cancel.add_argument("--reason",required=True)
    listing = actions.add_parser("confirm-depositary", help="Corroborate a foreign listing with a reviewed SEC passage")
    for flag in ("accession","ticker","quote"):
        listing.add_argument("--"+flag,required=True)
    model = actions.add_parser("install-screen", help="Verify and activate an optional local English screening model")
    model.add_argument("directory", type=Path)
    copy = actions.add_parser("import-filing-copy",help="Archive a visually checked issuer PDF for an existing SEC accession")
    copy.add_argument("file",type=Path)
    for flag in ("issuer","accession","url","sha256"):
        copy.add_argument("--"+flag,required=True)
    history = actions.add_parser("import-earnings",help="Prepare an exploratory panel from checked excerpts and local prices")
    history.add_argument("archive",type=Path)
    history.add_argument("excerpts",type=Path,help="JSON array of dated forecast and result excerpts")
    for flag in ("start","end","sha256"):
        history.add_argument("--"+flag,required=True)
    history.add_argument("--ticker",action="append",required=True)
    actions.add_parser("checkpoint", help="Create a verified development backup and keep the latest three")
    save = actions.add_parser("backup")
    save.add_argument("destination", type=Path)
    save.add_argument("--daily", action="store_true", help="Create a timestamped child of the destination")
    restore = actions.add_parser("restore")
    restore.add_argument("backup_directory", type=Path)
    restore.add_argument("new_directory", type=Path)
    portfolio_cli.add_commands(actions)
    args = parser.parse_args(argv)
    try:
        folder = config.local_path(args.data_dir or config.data_dir())
        path = folder / "research.sqlite3"
        if args.command == "install-screen":
            from . import news_screen
            print(news_screen.install(folder,args.directory))
        elif args.command == "health":
            status = continuity.inspect(path)
            print(json.dumps(status))
            return 2 if status["issues"] else 0
        elif args.command == "key":
            db.credential_workspace(path)
            print(config.secret(folder, args.name, create=True))
        elif args.command == "serve":
            server = create_server(folder, args.port)
            server.run()
            if not server.started:
                return 1
        elif args.command == "checkpoint":
            print(backup.checkpoint(path))
        elif args.command == "backup":
            dest = args.destination
            if args.daily:
                config.local_path(dest).mkdir(mode=0o700, parents=True, exist_ok=True)
                dest = dest / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            print(backup.create(path, dest))
        elif args.command == "restore":
            print(backup.restore(args.backup_directory, args.new_directory))
        else:
            with closing(db.connect(path)) as conn:
                if args.command == "watchlist-import":
                    result = universe.import_file(conn, args.file, complete=args.complete, source_id=args.source)
                elif args.command == "recover-gap":
                    from . import monitor_stream
                    result = monitor_stream.recover_baseline(conn,args.since)
                elif args.command == "mark-assisted":
                    result = continuity.assist(conn,args.task_id)
                elif args.command == "observe-study":
                    from . import observations
                    result = observations.enroll(conn,args.job_id,args.until)
                elif args.command == "confirm-depositary":
                    from . import fundamentals
                    result = fundamentals.confirm_depositary(conn,args.accession,args.ticker,args.quote)
                elif args.command=="confirm-split":
                    from . import splits
                    result = splits.register(conn,args.ticker,args.accession,args.effective_day,
                        args.new_units,args.old_units,args.terms,args.effective,
                        rendering=sys.stdin.buffer.read(6_000_001) if args.reviewed_text else None)
                elif args.command=="withdraw-split":
                    from . import splits
                    result = splits.withdraw(conn,args.accession,args.reason)
                elif args.command == "import-filing-copy":
                    from . import filing_studies
                    result = filing_studies.import_copy(conn,args.file,args.issuer,args.accession,args.url,args.sha256)
                elif args.command == "import-earnings":
                    from . import event_studies
                    excerpts = json.loads(args.excerpts.read_text(encoding="utf-8"))
                    if not isinstance(excerpts,list):
                        raise ValueError("Supply an array of checked excerpts.")
                    result = event_studies.capture_panel(conn,args.archive,args.sha256,args.ticker,args.start,args.end,excerpts)
                else:
                    result = portfolio_cli.run(conn, args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

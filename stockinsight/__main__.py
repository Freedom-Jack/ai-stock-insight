"""Run the single local service and administer its workspace."""
import argparse
import json
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from . import backup, config, db, portfolio_cli, universe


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
        if args.command in ("serve", "key"):
            with closing(db.connect(path)):
                pass
        if args.command == "key":
            print(config.secret(folder, args.name, create=True))
        elif args.command == "serve":
            import uvicorn
            from .web import application
            if not 1 <= args.port <= 65535:
                raise ValueError("Port must be between 1 and 65535.")
            web_key = config.secret(folder, "web", create=True)
            server = uvicorn.Server(uvicorn.Config(application(path, args.port, web_key),
                host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False, server_header=False))
            server.run()
            if not server.started:
                return 1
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
                else:
                    result = portfolio_cli.run(conn, args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

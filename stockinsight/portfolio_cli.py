"""Portfolio preparation and analysis for the foreground desk."""

import asyncio
import json
from pathlib import Path

from . import portfolio
from .portfolio_market import freeze_watchlist, utc_stamp


def add_commands(actions):
    group = actions.add_parser("portfolio", help="Freeze and analyze private portfolio inputs")
    commands = group.add_subparsers(dest="portfolio_command", required=True)
    freeze = commands.add_parser("watchlist", help="Freeze all active listings as one equal-weight model")
    freeze.add_argument("--watchlist-file", type=Path, help="An exported Stock Insight watchlist, otherwise the active desk")
    freeze.add_argument("--archive", type=Path, required=True, help="Local whole-market manifest returned by fetch-market")
    freeze.add_argument("--membership-as-of", help="Timestamp of an exported watchlist (default now)")
    freeze.add_argument("--as-of", help="Cutoff with UTC offset (default now)")
    freeze.add_argument("--capital", type=float, default=100000)
    freeze.add_argument("--window", type=int, default=252)
    freeze.add_argument("--include", nargs="+", default=["SPY"], help="Additional benchmarks and candidates")
    freeze.add_argument("--aliases", type=Path, help="Reviewed mapping from watchlist labels to provider symbols")
    freeze.add_argument("--source-notes", type=Path, help="Dated disclosure notes to attach to this private snapshot")
    fetch = commands.add_parser("fetch-market", help="Cache complete US daily market files and listing identities")
    fetch.add_argument("--as-of", help="Requested market cutoff with UTC offset (default now)")
    fetch.add_argument("--window", type=int, default=252)
    load = commands.add_parser("import", help="Register a local frozen version 1 snapshot")
    load.add_argument("file", type=Path)
    wallet = commands.add_parser("wealthfolio", help="Freeze current Wealthfolio holdings, cash and stored quotes")
    wallet.add_argument("--account-id")
    wallet.add_argument("--quote-source", required=True)
    wallet.add_argument("--basis", choices=["split-adjusted-price", "total-return"], required=True)
    wallet.add_argument("--include", nargs="+", default=["SPY"])
    wallet.add_argument("--window", type=int, default=252)
    std = commands.add_parser("standard", help="Request one vendor-native standard report")
    std.add_argument("provider", choices=["wealthfolio", "portfolioslab"])
    std.add_argument("operation", choices=["get_performance", "get-correlations", "portfolio-analysis"])
    std.add_argument("arguments", type=Path, help="JSON arguments to send to the selected MCP")
    run = commands.add_parser("analyze", help="Analyze a frozen snapshot locally")
    run.add_argument("snapshot_ref")
    run.add_argument("--benchmark", default="SPY")
    run.add_argument("--window", type=int)
    run.add_argument("--count", type=int)
    run.add_argument("--focus", nargs="+", default=[])
    run.add_argument("--scenario", type=Path, help="Full historical or forward shock JSON scenario")
    run.add_argument("--alternatives", type=Path, help="JSON list of self-funded changes")
    run.add_argument("--markdown", type=Path, help="Write a readable report alongside the private JSON receipt")
    repeat = commands.add_parser("recheck", help="Replay a saved decision on a newer snapshot and compare evidence")
    repeat.add_argument("previous_report")
    repeat.add_argument("snapshot_ref")


def read(path):
    if not path.is_file() or path.stat().st_size > 40 * 1024**2:
        raise ValueError("Select a local portfolio input smaller than 40 MiB.")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def run(db, args):
    from .assistant_mcp import watchlist
    from .db import is_fixture
    root = portfolio.store_root(db)
    cmd = args.portfolio_command
    if is_fixture(db) and cmd in ("fetch-market", "wealthfolio", "standard"):
        raise ValueError("Use a live desk for external market or ledger reads.")
    if cmd == "fetch-market":
        from .portfolio_bulk import fetch_market
        from .portfolio_market import sessions
        statistics = {}
        manifest = fetch_market(root / "market", sessions(args.as_of or utc_stamp(), args.window), statistics=statistics)
        return {"archive": str(manifest), "acquisition": statistics}
    if cmd == "recheck":
        from .db import write
        from .question_sources import from_portfolio
        compared = portfolio.recheck(root, args.previous_report, args.snapshot_ref)
        with write(db):
            from_portfolio(db, portfolio.read_report(root, args.previous_report), trial=False)
            from_portfolio(db, portfolio.read_report(root, compared["current_report"]),
                           previous=args.previous_report, changes=compared)
        return compared
    if cmd == "import":
        packet = read(args.file)
    elif cmd == "watchlist":
        rows = read(args.watchlist_file) if args.watchlist_file else watchlist(db)
        packet = freeze_watchlist(rows, as_of=args.as_of or utc_stamp(), window=args.window,
                                  capital=args.capital, benchmarks=args.include, membership_as_of=args.membership_as_of,
                                  aliases=read(args.aliases) if args.aliases else {}, archive=args.archive)
        packet["relationships"] = portfolio.reviewed_relationships(db, rows, packet["as_of"])
        if args.source_notes:
            packet["source_notes"] = read(args.source_notes)
    elif cmd == "wealthfolio":
        from .portfolio_upstream import freeze_wallet
        packet = asyncio.run(freeze_wallet(args.window, args.quote_source, args.basis, args.include, args.account_id))
        rows = [r for r in watchlist(db) if r["ticker"] in packet["positions"] and r.get("listing_exchange")
                and packet["sources"].get(r["ticker"], {}).get("exchange_mic")]
        from .portfolio_market import EXCHANGE
        rows = [r for r in rows if EXCHANGE.get(r["listing_exchange"], r["listing_exchange"]) ==
                packet["sources"][r["ticker"]]["exchange_mic"]]
        packet["relationships"] = portfolio.reviewed_relationships(db, rows, packet["as_of"])
    elif cmd == "standard":
        from .portfolio_upstream import standard
        return asyncio.run(standard(args.provider, args.operation, read(args.arguments)))
    elif cmd == "analyze":
        packet = portfolio.load_snapshot(root, args.snapshot_ref)
        scenario = read(args.scenario) if args.scenario else {
            "kind": "historical_worst", "benchmark": args.benchmark, "focus": args.focus,
            **{k: v for k, v in (("window", args.window), ("count", args.count)) if v is not None}}
        result = portfolio.compare_for_desk(db, args.snapshot_ref, read(args.alternatives) if args.alternatives else [],
                                   scenario, packet["as_of"])
        if args.markdown:
            from .portfolio_report import markdown
            args.markdown.parent.mkdir(parents=True, exist_ok=True)
            args.markdown.write_text(markdown(packet, result), encoding="utf-8")
        return {"report_ref": result["report_ref"], "status": result["status"], "position_count": result["position_count"],
                "report_file": str(root / "reports" / (result["report_ref"] + ".json")), "markdown": str(args.markdown or "")}
    else:
        raise ValueError("Unknown portfolio command.")
    ref = portfolio.register(root, packet)
    return {"snapshot_ref": ref, "as_of": packet["as_of"], "positions": len(packet["positions"]),
            "snapshot_file": str(portfolio.snapshot_path(root, ref))}

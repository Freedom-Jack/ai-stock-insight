"""Private Streamable HTTP MCP endpoint for a single-user Stock Insight desk."""

import argparse
import hmac
import json
import os
import secrets
import sqlite3
import shutil
import re
import http.client
import subprocess
from contextlib import closing
from pathlib import Path

from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import assistant, assistant_events, backup, evidence, goals, market_statements, ownership, portfolio, sources_calendar, universe
from .db import connect, is_fixture, now
from . import monitor_alerts, question_mcp, question_sources, questions


def status(db):
    config = assistant.profile(db)
    states = {r[0]: r[1] for r in db.execute("SELECT state,count(*) FROM assistant_jobs GROUP BY state")}
    events = {r[0]: r[1] for r in db.execute("SELECT state,count(*) FROM assistant_events GROUP BY state")}
    active = db.execute("SELECT count(*) FROM assistant_subscriptions WHERE expires>?", (now(),)).fetchone()[
        0
    ]
    storage = db.execute("PRAGMA database_list").fetchone()[2]
    alerts = {}
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='alert_subscriptions'").fetchone():
        alerts = {"active_alert_subscriptions": db.execute("SELECT count(*) FROM alert_subscriptions WHERE expires>?",(now(),)).fetchone()[0],
                  "qualified_reports": db.execute("SELECT count(*) FROM qualified_alerts").fetchone()[0],
                  "alert_callbacks": dict(db.execute("SELECT state,count(*) FROM alert_callbacks GROUP BY state"))}
        alerts["last_alert_callback_accepted_at"] = db.execute("SELECT max(accepted_at) FROM alert_callbacks").fetchone()[0]
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='alert_observed_receipts'").fetchone():
        outcome = ("outcome" if any(r[1] == "outcome" for r in db.execute("PRAGMA table_info(alert_observed_receipts)"))
                   else "'observed' AS outcome")
        alerts["observed_alert_receipts"] = [dict(r) for r in db.execute(
            f"SELECT alert_id,surface,observed_at,{outcome} FROM alert_observed_receipts ORDER BY observed_at DESC LIMIT 12")]
        alerts["last_surface_receipts"] = {r["surface"]:dict(r) for r in db.execute(f"""SELECT
            alert_id,surface,observed_at,{outcome} FROM alert_observed_receipts a WHERE a.rowid=(
                SELECT b.rowid FROM alert_observed_receipts b WHERE b.surface=a.surface
                ORDER BY b.observed_at DESC,b.rowid DESC LIMIT 1)""")}
    last_surface = alerts.get("last_surface_receipts", {})
    prepared = bool(storage and Path(storage).with_name("assistant-key.dpapi").is_file())
    return {
        "enabled": bool(config["enabled"]),
        "prepared": prepared,
        "label": config["label"],
        "subscriptions": active,
        "jobs": states,
        "platform_events": events,
        "work_dot": {
            **alerts,
            "active_event_subscriptions": active,
            "last_event_callback_accepted_at": db.execute(
                "SELECT max(accepted_at) FROM assistant_events WHERE state='accepted'"
            ).fetchone()[0],
            "scheduled_run_receipt": last_surface.get("scheduled_run",{}).get("outcome","unknown"),
            "main_chat_delivery_receipt": last_surface.get("main_dot",{}).get("outcome","unknown"),
            "phone_lock_screen_receipt": last_surface.get("phone_lock_screen",{}).get("outcome","unknown"),
        },
        "presentation": "requires independent observation",
    }


def watchlist(db):
    resolved = {r["id"]: r for r in universe.active_instruments(db)}
    listings = {}
    for row in db.execute(
        """SELECT i.id, i.ticker, i.listing_exchange, i.currency, i.resolution_status,
                  s.alias, m.display_order
           FROM instruments i JOIN source_memberships m ON m.instrument_id=i.id
           JOIN watchlist_sources s ON s.id=m.source_id
           WHERE m.status='active' ORDER BY i.raw_label,i.id,s.id"""
    ):
        listing = listings.setdefault(row["id"], {
            k: resolved[row["id"]][k] for k in ("id", "ticker", "listing_exchange", "currency", "resolution_status")
        } | {"watchlists": []})
        listing["watchlists"].append(
            {"name": row["alias"], "position": row["display_order"] + 1}
        )
    return list(listings.values())


def health(db):
    from . import proactive
    result = status(db)
    result["operations"] = proactive.operational_receipts(db)
    result["sources"] = [
        dict(r)
        for r in db.execute(
            "SELECT provider,status,finished_at FROM source_checks ORDER BY rowid DESC LIMIT 12"
        )
    ]
    result["interrupted_attempts"] = db.execute("SELECT count(*) FROM assistant_interruptions").fetchone()[0]
    # Older personal desks may serve read-only diagnostics before their launcher
    # applies the upgrade. Public health does not reveal private broker positions.
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='feed_state'").fetchone():
        from .monitor_feeds import SOURCES
        public = {s.id for s in SOURCES.values() if not s.cik}
        result["public_feeds"] = [dict(r) for r in db.execute("""
            SELECT source_id,coverage,last_attempt,last_success,last_change,next_due,gap_at FROM feed_state
            ORDER BY source_id""") if r["source_id"] in public]
    if not is_fixture(db):
        from . import supplier
        result["sources"].extend(supplier.source_health(db))
    result["pending"] = []
    for row in db.execute("""
        SELECT j.id,j.case_id,j.cutoff,p.locator,p.available_at,d.origin,p.text,
               json_extract(m.body,'$.verified_watchlist_mentions') AS mentions
        FROM assistant_jobs j JOIN goal_dispatch w ON w.id=j.dispatch_id
        JOIN goal_plans g ON g.id=w.plan_id AND g.ended_at IS NULL
        LEFT JOIN goal_relevance r ON r.id=w.decision_id
        JOIN method_reports m ON m.id=j.method_id JOIN event_versions e ON e.id=m.event_version_id
        JOIN evidence_passages p ON p.id=e.source_ref JOIN documents d ON d.id=p.document_id
        WHERE j.state IN ('pending','running') AND NOT EXISTS (SELECT 1 FROM event_versions n WHERE n.supersedes=e.id)
        ORDER BY coalesce(r.priority,0) DESC,j.rowid"""):
        try:
            assistant._item(db, row["id"])
        except ValueError:
            continue
        pending = {"job_id": row["id"], "case_id": row["case_id"]}
        if row["origin"] in market_statements.ROUTES and row["available_at"] <= row["cutoff"]:
            pending["statement"] = {
                **market_statements.citation(row), "first_observed_at": row["available_at"],
                "evidence": row["text"], "scope": "market-wide", "publisher_feed": row["origin"],
                "verified_watchlist_mentions": json.loads(row["mentions"] or "[]"),
            }
        result["pending"].append(pending)
        if len(result["pending"]) == 40:
            break
    return result


def capture(db, job_id, worker_key, provider):
    job = assistant._authorize(db, job_id, worker_key)
    if is_fixture(db) or assistant.profile(db)["replay_clock"]:
        raise ValueError("Historical research can only read its frozen packet.")
    listing = universe.instrument(db, job["instrument_id"])
    if provider not in assistant.PUBLIC or not sources_calendar.eligible(listing, provider):
        raise ValueError("Source unavailable for this instrument.")
    receipt = evidence.capture_public(db, listing, provider)
    return {k: receipt.get(k) for k in ("status", "receipt_id", "document_id", "cached", "checked_at")} | {
        "next": "Newly acquired evidence is available to a subsequent same-case investigation."
    }


TOOLS = {
    "get_alert": (monitor_alerts.get_alert, ("alert_id",), "Read a frozen qualified news report by the exact alert ID from the event."),
    "watchlist": (watchlist, (), "Read active listing identities, watchlist names and display order."),
    "monitor_health": (health, (), "Read coverage, Work dot receipts and prioritized pending jobs. A statement includes the cited market-wide update and observation time."),
    "read_case": (assistant.case, ("case_id",), "Read accepted revisions, citations, gaps and open work."),
    "request_followup": (
        assistant.follow_up,
        ("case_id", "question", "request_key"),
        "Queue a deeper question on this case. Reuse the key on retry.",
    ),
    "claim_research": (
        assistant.claim,
        ("job_id", "worker_key"),
        "Begin or resume one research job using a random per-job key of at least 16 characters.",
    ),
    "list_evidence": (
        assistant.sources,
        ("job_id", "worker_key"),
        "Find passages at the assigned information cutoff.",
    ),
    "read_evidence": (
        assistant.read,
        ("job_id", "worker_key", "passage_id"),
        "Read a permitted passage with its source, time and hash.",
    ),
    "compare_financials": (
        assistant.compare,
        ("job_id", "worker_key", "current", "baseline"),
        "Calculate a period change from two reported observations or a comparison with an exact frozen expectation listed at claim.",
    ),
    "capture_public": (
        capture,
        ("job_id", "worker_key", "provider"),
        "Acquire a named eligible public source for later research on a live case.",
    ),
    "accept_research": (
        assistant.accept,
        ("job_id", "worker_key", "passage_ids", "calculation_ids", "hypothesis", "alternative", "next_check"),
        "Submit read citations and calculation receipts, a conditional mechanism and horizon, a competing interpretation, and the next check. Follow any returned main_chat_action in the subscribing Dot. For a narrow financial comparison follow-up with the matching receipt, the three narrative fields may all be empty.",
    ),
}


def schema(keys):
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(keys),
        "properties": {
            k: (
                {"type": "array", "items": {"type": "string"}, "maxItems": 8}
                if k in ("passage_ids", "calculation_ids")
                else {"type": "string"}
            )
            for k in keys
        },
    }


def rpc(db, method, params, *, portfolio_access=False):
    if not assistant.profile(db)["enabled"] and method not in (
        "initialize",
        "ping",
        "tools/list",
        "events/list",
    ):
        raise ValueError("Assistant research is awaiting local allowance verification and activation.")
    if method == "initialize":
        supported = ("2025-11-25", "2025-06-18", "2025-03-26")
        version = params.get("protocolVersion")
        if version not in supported:
            version = supported[0]
        server_info = {"name": "Stock Insight", "version": "1.0"}
        if version == "2025-11-25":
            server_info["description"] = (
                "Research watchlist and market events using saved sources, read case updates, "
                "and subscribe to new research jobs."
            )
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {}, "events": {}},
            "serverInfo": server_info,
            "instructions": "On alert.qualified, call get_alert for EACH alert_id in the trigger batch. Immediately post each new report in the subscribing main Dot with alert ID, facts, time, impact, uncertainty and source link. Preserve explicit test labels. On research.requested, claim the job, read the case and frozen evidence and submit a result. Complete any returned main_chat_action in the subscribing Dot. On a desk check, also inspect list_question_requests. Read its pinned edition and section before answering. Keep watches pending until later evidence establishes the requested condition.",
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {
            "tools": [
                {"name": n, "description": d, "inputSchema": schema(keys),
                 **({"annotations": {"readOnlyHint": True}} if n=="get_alert" else {})}
                for n, (_, keys, d) in TOOLS.items()
            ] + question_mcp.specs(portfolio_access) + ([portfolio.tool_spec()] if portfolio_access else [])
        }
    if method == "events/list":
        return {
            "events": [
                {
                    "name": assistant_events.EVENT,
                    "description": "An adopted goal or explicit follow-up needs one investigation.",
                    "delivery": ["webhook"],
                    "inputSchema": schema(()),
                    "payloadSchema": schema(("case_id", "job_id", "label")),
                },
                {
                    "name": monitor_alerts.EVENT,
                    "description": "Stock Agent verified a material first report or revision. Read and post every alert_id in the main Dot immediately.",
                    "delivery": ["webhook"], "inputSchema": schema(()),
                    "payloadSchema": schema(("alert_id",)),
                }
            ]
        }
    if method in ("events/subscribe", "events/unsubscribe"):
        return assistant_events.subscription(db, params, remove=method == "events/unsubscribe")
    if method != "tools/call":
        raise KeyError("Unknown method")
    if params.get("name") in question_mcp.OPERATIONS:
        question_sources.index_existing(db)
        return question_mcp.response(db,params["name"],params.get("arguments",{}),portfolio_access)
    if params.get("name") == "analyze_portfolio_change" and portfolio_access:
        args = params.get("arguments")
        if not isinstance(args, dict) or set(args) != {"snapshot_ref", "as_of", "scenario", "alternatives"}:
            raise ValueError("Invalid portfolio comparison arguments.")
        try:
            result = portfolio.compare_for_desk(db, **args)
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": False}
        except (ValueError, TypeError) as exc:
            return {"content": [{"type": "text", "text": str(exc)[:260]}], "isError": True}
    tool = TOOLS.get(params.get("name"))
    args = params.get("arguments", {})
    if tool is None or not isinstance(args, dict) or set(args) != set(tool[1]):
        raise ValueError("Unknown tool or arguments.")
    for k, v in args.items():
        if k not in ("passage_ids", "calculation_ids") and (not isinstance(v, str) or len(v) > 1800):
            raise ValueError("Invalid tool argument.")
    try:
        data = tool[0](db, **args)
        if params["name"] == "accept_research":
            edition = db.execute("""SELECT q.attention FROM question_case_editions e
                JOIN question_editions q USING(edition) JOIN assistant_jobs j ON j.id=e.job_id
                WHERE j.id=? AND j.id=j.dispatch_id""", (data["job_id"],)).fetchone()
            if (edition and edition["attention"] == "changed"
                    and any(p["origin"] == "monitor_public" for p in data["citations"])):
                data["main_chat_action"] = {
                    "destination": "subscribing Dot main chat", "job_id": data["job_id"],
                    "case_id": data["case_id"],
                    "instruction": "If the evidence verifies a new material development, post it now in the user's "
                                   "language, with its significance, source link and case ID. Check the main chat "
                                   "for the same development first. If it was already posted or the evidence only "
                                   "establishes that a filing exists, keep it quiet. Saving this report is not delivery.",
                }
        if params["name"]=="monitor_health":
            data["question_requests"]=questions.pending(db,personal=portfolio_access)
        return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "isError": False}
    except (ValueError, TypeError) as exc:
        return {"content": [{"type": "text", "text": str(exc)[:260]}], "isError": True}


def token(path, create=False):
    path = Path(path).with_name("assistant-key.dpapi")
    if create and not path.exists():
        protected = assistant_events._protect(secrets.token_urlsafe(36).encode())
        try:
            with path.open("xb") as stream:
                stream.write(protected)
        except FileExistsError:
            pass
    if not path.is_file():
        return None
    return assistant_events._protect(path.read_bytes(), decrypt=True).decode()


async def endpoint(req, path):
    if req.method != "POST":
        return Response(status_code=405, headers={"Allow": "POST"})
    supplied = req.headers.getlist("x-stockinsight-key")
    expected = token(path)
    if (
        req.headers.getlist("origin")
        or not expected
        or len(supplied) != 1
        or not hmac.compare_digest(expected.encode(), supplied[0].encode())
    ):
        return Response(status_code=403)
    if req.headers.get("content-type", "").split(";")[0] != "application/json":
        return Response(status_code=415)
    raw = bytearray()
    async for chunk in req.stream():
        if len(raw) + len(chunk) > 32768:
            return Response(status_code=413)
        raw.extend(chunk)
    ident = None
    msg = None
    try:
        msg = json.loads(raw)
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            raise ValueError("Invalid RPC envelope")
        ident = msg.get("id")
        if "id" not in msg:
            if msg["method"] == "notifications/initialized":
                return Response(status_code=202)
            raise ValueError("Request ID required")
        if type(ident) not in (int, str) or not isinstance(msg.get("params", {}), dict):
            raise ValueError("Invalid RPC request")

        def run():
            with closing(connect(path)) as db:
                secret = os.environ.get("STOCKINSIGHT_PORTFOLIO_KEY")
                keys = req.headers.getlist("x-stockinsight-portfolio-key")
                portfolio_access = bool(secret and len(keys) == 1 and hmac.compare_digest(secret.encode(), keys[0].encode())
                                        and not is_fixture(db) and not assistant.profile(db)["replay_clock"])
                return rpc(db, msg["method"], msg.get("params", {}), portfolio_access=portfolio_access)

        result = await run_in_threadpool(run)
        reply = {"result": result}
    except KeyError:
        reply = {"error": {"code": -32601, "message": "Unknown method"}}
    except (ValueError, TypeError, OSError, sqlite3.Error, http.client.HTTPException):
        callback = isinstance(msg, dict) and msg.get("method") == "events/subscribe"
        reply = (
            {
                "error": {
                    "code": -32015,
                    "message": "Callback verification failed",
                    "data": {"reason": "challenge_failed"},
                }
            }
            if callback
            else {"error": {"code": -32602, "message": "Invalid request"}}
        )
    return JSONResponse({"jsonrpc": "2.0", "id": ident, **reply}, headers={"Cache-Control": "no-store"})


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("prepare", "enable", "status", "tunnel"))
    p.add_argument("--directory", type=Path, required=True)
    p.add_argument("--client", help="Installed official tunnel-client executable")
    p.add_argument("--port", type=int, default=8765, help="Port of this running loopback desk")
    args = p.parse_args(argv)
    path = backup._local_path(args.directory / "research.sqlite3")
    if not path.is_file():
        p.error("Start the intended desk once before connecting it.")
    if args.action in ("prepare", "enable"):
        with ownership.scheduler(path):
            return setup(path, args.action)
    elif args.action == "status":
        return show_status(path)
    else:
        return tunnel(path, args, p)


def setup(path, action):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as old:
        version = old.execute("SELECT max(version) FROM migrations").fetchone()[0]
    from . import db as database

    if version < len(database.migrations()):
        backup.create(path, path.parent.parent / ("pre-assistant-" + database.uid("backup")))
    with closing(connect(path)) as db:
        token(path, create=True)
        if action == "enable":
            assistant.configure(db)
        elif not goals.active(db) and not is_fixture(db):
            goals.save(
                db,
                {
                    "key": "assistant-personal-monitoring",
                    "objective": "Prepare for material earnings disclosures and monetary policy events affecting my watchlist.",
                },
            )
        print(json.dumps(status(db)))
    return 0


def show_status(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='assistant_profile'").fetchone():
            print("Local investigator; assistant setup pending.")
        else:
            print(json.dumps(status(db)))
    return 0


def tunnel_process(path, port, tunnel_id, credential, *, client=None, health_file=None):
    """Start the official client for the authenticated MCP endpoint of this desk."""
    key = token(path)
    if not key or not credential or not valid_tunnel_id(tunnel_id):
        raise ValueError("Prepare this workspace and supply its authorized tunnel ID and runtime credential locally.")
    if not 1024 <= port <= 65535:
        raise ValueError("Choose this desk's loopback port.")
    local = (
        Path(__file__).resolve().parents[1] / ".stockinsight/tools/tunnel-client-v0.0.21/tunnel-client.exe"
    )
    client = client or (str(local) if local.is_file() else shutil.which("tunnel-client"))
    if not client:
        raise ValueError("Install the official OpenAI tunnel client.")
    # Verify desk identity before opening the outbound transport.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(
            "POST",
            "/mcp",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            {"Content-Type": "application/json", "X-StockInsight-Key": key},
        )
        reply = conn.getresponse()
        if (
            reply.status != 200
            or json.loads(reply.read(12000)).get("result", {}).get("serverInfo", {}).get("name")
            != "Stock Insight"
        ):
            raise ValueError("The selected desk is not serving its authenticated MCP endpoint on that port.")
    finally:
        conn.close()
    env = {
        **{
            n: v
            for n, v in os.environ.items()
            if not n.startswith(
                ("MCP_", "TUNNEL_CLIENT_", "CONTROL_PLANE_", "CLOUDFLARED_", "OPENAI_", "STOCKINSIGHT_", "HEALTH_")
            )
        },
        "CONTROL_PLANE_API_KEY": credential,
        "STOCKINSIGHT_TUNNEL_AUTH": key,
        "MCP_EXTRA_HEADERS": "X-StockInsight-Key: env:STOCKINSIGHT_TUNNEL_AUTH",
        "MCP_DISCOVERY_EXTRA_HEADERS": "X-StockInsight-Key: env:STOCKINSIGHT_TUNNEL_AUTH",
        "MCP_OAUTH_DISCOVERY": "disabled",
    }
    command = [client, "run", "--control-plane.tunnel-id", tunnel_id,
               "--mcp.server-url", f"http://127.0.0.1:{port}/mcp", "--mcp.oauth-discovery=disabled"]
    if health_file is None:
        return subprocess.Popen(command, env=env)
    command.extend(["--health.listen-addr", "127.0.0.1:0", "--health.url-file", str(health_file)])
    return subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def valid_tunnel_id(value):
    return isinstance(value, str) and re.fullmatch(r"tunnel_[A-Za-z0-9_-]{8,128}", value) is not None


def tunnel(path, args, p):
    try:
        process = tunnel_process(path, args.port, os.environ.get("CONTROL_PLANE_TUNNEL_ID", ""),
                                 os.environ.get("CONTROL_PLANE_API_KEY", ""), client=args.client)
    except (ValueError, OSError) as exc:
        p.error(str(exc))
    try:
        return process.wait()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()


if __name__ == "__main__":
    raise SystemExit(main())

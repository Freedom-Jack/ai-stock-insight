"""Stateless Streamable HTTP MCP for public research and separately authorized portfolio comparisons."""

import hmac
import http.client
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import assistant_events, config, monitor_stream, portfolio, research, universe
from .db import connect, now


def _health(db):
    desk = monitor_stream.coverage(db)
    status = assistant_events.status(db)
    status["receipts"] = [{k: r[k] for k in ("event_id","surface","outcome","observed_at")} for r in status["receipts"]]
    jobs = db.execute("""SELECT id AS job_id,case_id,cutoff,state FROM research_jobs
        WHERE state='pending' OR (state='running' AND lease_until<=?) ORDER BY created_at LIMIT 100""", (now(),))
    return {"sources": [{k: s[k] for k in ("source_id", "coverage", "last_success", "next_due")} for s in desk["sources"]],
            "gaps": desk["gaps"], "pending": [dict(r) for r in jobs], **status}


def _watchlist(db):
    # Preserve the original MCP listing response, including named membership positions.
    result = {}
    lists = universe.watchlist(db)["watchlists"]
    rows = {r["id"]: r for group in lists for r in group["members"]}
    aliases = monitor_stream.listing_groups(rows.values())
    for watchlist in lists:
        for pos, row in enumerate(watchlist["members"], 1):
            member = rows[aliases[row["id"]]]
            listing = result.setdefault(member["id"], {k: member.get(k) for k in
                ("id", "ticker", "listing_exchange", "currency", "resolution_status")} | {"watchlists": []})
            listing["watchlists"].append({"name": watchlist["name"], "position": pos})
    return list(result.values())


# The same definitions drive tool discovery and invocation on both transports.
def _tools():
    return {
        "get_alert": (monitor_stream.get_alert, ("alert_id",), "Read the frozen, cited report identified by the event."),
        "monitor_health": (_health, (), "Read public source coverage and callback/observed delivery status."),
        "watchlist": (_watchlist, (), "Read followed listings and ordered memberships."),
        "read_case": (research.case, ("case_id",), "Read a public research case, cited editions and pending work."),
        "request_followup": (research.follow_up, ("case_id", "question", "request_key"), "Request a follow-up using an idempotency key."),
        "claim_research": (research.claim, ("job_id", "worker_key"), "Claim or resume a job using a private per-job worker key."),
        "list_evidence": (research.sources, ("job_id", "worker_key"), "List original evidence within the case cutoff."),
        "read_evidence": (research.read, ("job_id", "worker_key", "passage_id"), "Read a frozen, cited source passage."),
        "compare_financials": (research.compare, ("job_id", "worker_key", "current", "baseline"), "Compare two frozen financial observations in code."),
        "capture_public": (research.capture_public, ("job_id", "worker_key", "provider"), "Acquire an eligible named public source for later research."),
        "close_research_gap": (research.close_gap, ("job_id", "worker_key", "reason", "next_check"),
                               "Close a frozen assignment that contains no citable passage; record the evidence gap and next check."),
        "accept_research": (research.accept, ("job_id", "worker_key", "passage_ids", "calculation_ids", "hypothesis", "alternative", "next_check"),
                            "Submit cited conclusions, alternatives and next checks.")
    }


def _schema(fields):
    kinds = {key: ({"type": "array", "items": {"type": "string"}, "maxItems": 32}
                   if key in ("passage_ids", "calculation_ids") else {"type": "string"}) for key in fields}
    return {"type": "object", "properties": kinds, "required": list(fields), "additionalProperties": False}


def rpc(db, method, params, *, portfolio_access=False):
    if method == "initialize":
        versions = ("2025-11-25", "2025-06-18", "2025-03-26")
        requested = params.get("protocolVersion")
        return {"protocolVersion": requested if requested in versions else versions[0],
                "capabilities": {"tools": {}, "events": {}}, "serverInfo": {"name": "Stock Insight", "version": "1.0"},
                "instructions": "On alert.qualified, read each get_alert and post the cited report and alert ID in the subscribing main Dot. On research.requested, claim the job, read its frozen evidence and submit cited findings. If list_evidence is empty, use close_research_gap with the reason and next check."}
    if method == "ping":
        return {}
    if method == "events/list":
        return {"events": [{"name": name, "description": description, "delivery": ["webhook"],
                            "inputSchema": _schema(()), "payloadSchema": _schema(keys)}
                            for name, keys, description in (
                                ("alert.qualified", ("alert_id",), "A qualified first report or revision is ready."),
                                ("research.requested", ("case_id", "job_id", "label"), "A research job needs investigation."))]}
    if method in ("events/subscribe", "events/unsubscribe"):
        return assistant_events.subscription(db, params, remove=method == "events/unsubscribe")
    tools = _tools()
    if method == "tools/list":
        items = [{"name": name, "description": desc, "inputSchema": _schema(keys)} for name, (_, keys, desc) in tools.items()]
        if portfolio_access:
            items.append(portfolio.tool_spec())
        return {"tools": items}
    if method != "tools/call":
        raise KeyError("Unknown method.")
    name, args = params.get("name"), params.get("arguments", {})
    try:
        if not isinstance(name, str) or not isinstance(args, dict):
            raise ValueError("Invalid tool request.")
        if name == "analyze_portfolio_change" and portfolio_access:
            if set(args) != {"snapshot_ref", "as_of", "scenario", "alternatives"}:
                raise ValueError("Invalid comparison arguments.")
            result = portfolio.compare_for_desk(db, **args)
        else:
            if name not in tools:
                raise ValueError("Unknown tool.")
            operation, keys, _ = tools[name]
            if args.keys() != set(keys):
                raise ValueError("Invalid tool arguments.")
            for key, value in args.items():
                if key in ("calculation_ids", "passage_ids"):
                    if not isinstance(value, list) or len(value) > 32 or any(not isinstance(v, str) or len(v) > 256 for v in value):
                        raise ValueError("Invalid reference list.")
                elif not isinstance(value, str) or len(value) > 4096:
                    raise ValueError("Invalid string argument.")
            result = operation(db, **args)
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": False}
    except (ValueError, TypeError) as exc:
        return {"content": [{"type": "text", "text": str(exc)[:240]}], "isError": True}


def _match(expected, supplied):
    return bool(expected and len(supplied) == 1 and hmac.compare_digest(expected.encode(), supplied[0].encode()))


async def endpoint(req, path):
    if req.method != "POST":
        return Response(status_code=405, headers={"Allow": "POST"})
    directory = Path(path).parent
    ordinary = req.headers.getlist("x-stockinsight-key")
    authorization = req.headers.getlist("authorization")
    if authorization:
        if ordinary or len(authorization) != 1 or not authorization[0].startswith("Bearer "):
            return Response(status_code=403)
        ordinary = [authorization[0][7:]]
    if req.headers.getlist("origin") or not _match(config.secret(directory, "mcp"), ordinary):
        return Response(status_code=403)
    if req.headers.get("content-type", "").split(";")[0] != "application/json":
        return Response(status_code=415)
    raw = bytearray()
    async for part in req.stream():
        if len(raw) + len(part) > 32768:
            return Response(status_code=413)
        raw.extend(part)
    ident, method = None, None
    try:
        msg = json.loads(raw)
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            raise ValueError("Invalid RPC envelope.")
        method, ident, params = msg["method"], msg.get("id"), msg.get("params", {})
        if "id" not in msg and method.startswith("notifications/"):
            return Response(status_code=202)
        if type(ident) not in (int, str) or not isinstance(params, dict):
            raise ValueError("Invalid request.")
        access = _match(config.secret(directory, "portfolio"), req.headers.getlist("x-stockinsight-portfolio-key"))
        def run():
            with closing(connect(path)) as db:
                return rpc(db, method, params, portfolio_access=access)
        reply = {"result": await run_in_threadpool(run)}
    except KeyError:
        reply = {"error": {"code": -32601, "message": "Unknown method"}}
    except (TypeError, OSError, ValueError, sqlite3.Error, RecursionError, http.client.HTTPException):
        reply = {"error": {"code": -32602, "message": "Invalid request"}}
        if method == "events/subscribe":
            reply = {"error": {"code": -32015, "message": "Callback verification failed", "data": {"reason": "challenge_failed"}}}
    return JSONResponse({"jsonrpc": "2.0", "id": ident, **reply}, headers={"Cache-Control": "no-store"})

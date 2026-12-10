"""Stateless Streamable HTTP MCP for public research and separately authorized portfolio comparisons."""

import hmac
import http.client
import json
import os
from functools import partial
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import agent_tasks, assistant_events, config, portfolio_xray, preferences, reviews, routing, monitor_stream, portfolio, research, universe
from .db import connect, now


def _health(db):
    desk = monitor_stream.coverage(db)
    status = assistant_events.status(db)
    status["receipts"] = [{k: r[k] for k in ("event_id","surface","outcome","observed_at")} for r in status["receipts"]]
    jobs = db.execute("""SELECT j.id AS job_id,j.case_id,j.cutoff,j.state FROM research_jobs j
        JOIN agent_tasks t ON t.id=j.id WHERE t.scope='public' AND t.deadline>? AND t.attempts<3
        AND (t.state='ready' OR (t.state='leased' AND t.lease_until<=?)) ORDER BY j.created_at LIMIT 100""", (now(),now()))
    return {"sources": [{k: s[k] for k in ("source_id","coverage","last_success","next_due","watermark","provider_delay","replaying")}
                        for s in desk["sources"]], "worker":desk["worker"],
            "source_packs":desk["source_packs"], "latency":desk["latency"], "gaps": desk["gaps"], "pending": [dict(r) for r in jobs], **status}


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
        "list_evidence": (research.sources, ("job_id", "worker_key", "query"), "List frozen evidence. An optional literal query searches local passages and returns matching excerpts."),
        "read_evidence": (research.read, ("job_id", "worker_key", "passage_id"), "Read a frozen, cited source passage."),
        "compare_financials": (research.compare, ("job_id", "worker_key", "current", "baseline"), "Compare two frozen financial observations in code."),
        "list_research_tools": (research.list_research_tools, ("job_id", "worker_key", "query", "after"),
                                "Discover eligible public sources. Optionally filter by name or coverage; pass next_after as after for another page."),
        "capture_public": (research.capture_public, ("job_id", "worker_key", "provider", "reference"), "Capture a source from list_research_tools for a follow-up. Select its name and optional reference."),
        "close_research_gap": (research.close_gap, ("job_id", "worker_key", "reason", "next_check"),
                               "Close a frozen assignment that contains no citable passage; record the evidence gap and next check."),
        "accept_research": (research.accept, ("job_id", "worker_key", "passage_ids", "calculation_ids", "hypothesis", "alternative", "next_check"),
                            "Submit cited conclusions, alternatives and next checks.")
    }


def _public_result(db,row,context,result,stamp):
    if row["kind"]=="research":
        return research.apply(db,row,context,result,stamp)
    if row["kind"]=="triage":
        return routing.apply(db,row,context,result,stamp)
    raise ValueError("Unknown public assignment.")


def _task_context(db,scope,task_id,lease):
    task = agent_tasks.authorize(db,scope,task_id,lease)
    ctx = json.loads(task["context"])
    return research.task_context(db,ctx) if scope=="public" and task["kind"]=="research" else ctx


def _agent_tools(scope):
    prefix = "portfolio_" if scope=="portfolio" else ""
    handler = portfolio_xray.apply if scope=="portfolio" else _public_result
    return {
        prefix+"claim_task": (partial(agent_tasks.claim,scope=scope),(), "Claim the next available job. An empty object means no work."),
        prefix+"task_context": (partial(_task_context,scope=scope),("task_id","lease"), "Read frozen evidence and result JSON schema."),
        prefix+"submit_task": (partial(agent_tasks.submit,scope=scope,apply=handler),("task_id","lease","result"), "Submit a structured result using the lease."),
        prefix+"fail_task": (partial(agent_tasks.fail,scope=scope),("task_id","lease"), "Release the lease for bounded retry.")
    }


OPTIONAL_ARGUMENTS = {"ask_research": {"instrument_id", "issuer_cik", "claim_type"}, "capture_public": {"reference"},
                      "list_evidence": {"query"}, "list_research_tools": {"query", "after"}}


def _schema(fields, optional=()):
    kinds = {key: ({"type": "array", "items": {"type": "string"}, "maxItems": 32}
                   if key in ("passage_ids", "calculation_ids") else {"type": "string"}) for key in fields}
    for key in ("result","changes","plan","condition"):
        if key in kinds:
            kinds[key] = {"type":"object"}
    return {"type": "object", "properties": kinds, "required": [k for k in fields if k not in optional],
            "additionalProperties": False}


def rpc(db, method, params, *, portfolio_access=False, role="combined"):
    events = [n for n in assistant_events.EVENTS if role=="combined" or (n=="alert.qualified")== (role=="main")]
    if method == "initialize":
        versions = ("2025-11-25", "2025-06-18", "2025-03-26")
        requested = params.get("protocolVersion")
        return {"protocolVersion": requested if requested in versions else versions[0],
                "capabilities": {"tools": {}, "events": {}}, "serverInfo": {"name": "Stock Insight", "version": "2.0"},
                "instructions": "Main: read each alert.qualified with get_alert or pull list_reports with a saved cursor. Worker: on a schedule, agent.requested or research.requested, use claim_task, task_context, submit_task or fail_task. Follow the task context for research preflight and evidence operations. Stop on an empty claim."}
    if method == "ping":
        return {}
    if method == "events/list":
        return {"events": [{"name": name, "description": description, "delivery": ["webhook"],
                            "inputSchema": _schema(()), "payloadSchema": _schema(keys)}
                            for name, keys, description in (
                                ("alert.qualified", ("alert_id",), "A qualified first report or revision is ready."),
                                ("research.requested", ("case_id", "job_id", "label"), "A research job needs investigation."),
                                ("agent.requested", ("lane",), "Pull pending background assignments.")) if name in events]}
    if method in ("events/subscribe", "events/unsubscribe"):
        if params.get("name") not in events:
            raise ValueError("Event is unavailable to this role.")
        return assistant_events.subscription(db, params, remove=method == "events/unsubscribe")
    tools = _tools()
    background = {"claim_research","list_evidence","read_evidence","compare_financials","capture_public","list_research_tools",
                  "close_research_gap","accept_research"}
    if role=="worker":
        tools = {k:v for k,v in tools.items() if k in background or k=="monitor_health"}
    else:
        tools.update(ask_research=(research.ask,("question","request_key","instrument_id","issuer_cik","claim_type"),
                                   "Commission a public research question, optionally bound to a verified listing or issuer."),
                     confirm_review=(reviews.confirm,("job_id","condition"),"Only on explicit user confirmation, monitor the accepted edition until its deadline. This requests research only."),
                     stop_review=(reviews.stop,("job_id","reason"),"Stop an origin edition's review condition and record why."),
                     calibrate_review=(reviews.calibrate,("job_id","outcome","reason"),"Assess a completed review run by its trigger job ID: useful, false_alarm, inconclusive or invalidated."),
                     list_reports=(routing.inbox,("after",),"Pull main reports after a decimal cursor, starting at 0."),
                     read_report_page=(routing.report,("ident","offset"),"Read additional digest or catch-up findings with next_offset."),
                     get_focus=(preferences.profile,(),"Read focus topics, priorities and category preferences."),
                     update_focus=(preferences.update_profile,("changes",),"Update the focus fields the user wants to change. Regions, topics and risk concerns select monitoring packs. Use monitor_health to inspect reasons and gaps."))
    if role=="main":
        tools = {k:v for k,v in tools.items() if k not in background}
    else:
        tools.update(_agent_tools("public"))
        tools["plan_research"] = (research.preflight,("task_id","lease","plan"),"Freeze claim type, competing explanation and falsifier before inspecting evidence.")
    if portfolio_access:
        tools.update(_agent_tools("portfolio"))
        tools["portfolio_xray"] = (portfolio_xray.prepare,("ref",),"Read overlap and request a private dependency graph for a snapshot.")
    if method == "tools/list":
        items = []
        for name, (_, keys, desc) in tools.items():
            if name in {"claim_research","close_research_gap","accept_research"}:
                continue
            if "worker_key" in keys:
                keys = tuple({"job_id":"task_id","worker_key":"lease"}.get(k,k) for k in keys)
            schema = _schema(keys, OPTIONAL_ARGUMENTS.get(name, ()))
            if name == "update_focus":
                schema["properties"]["changes"] = preferences.Profile.model_json_schema()
            if name == "confirm_review":
                schema["properties"]["condition"] = reviews.Condition.model_json_schema()
            if name == "ask_research":
                schema["properties"]["claim_type"]["enum"] = list(research.harness.REQUIRES)
            items.append({"name":name,"description":desc,"inputSchema":schema})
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
            if "worker_key" in keys and "task_id" in args and "lease" in args and not ({"job_id","worker_key"} & args.keys()):
                args = dict(args)
                args["job_id"],args["worker_key"] = args.pop("task_id"),args.pop("lease")
            required = set(keys) - OPTIONAL_ARGUMENTS.get(name, set())
            if not required <= args.keys() <= set(keys):
                raise ValueError("Invalid tool arguments.")
            for key, value in args.items():
                if key in ("calculation_ids", "passage_ids"):
                    if not isinstance(value, list) or len(value) > 32 or any(not isinstance(v, str) or len(v) > 256 for v in value):
                        raise ValueError("Invalid reference list.")
                elif key in ("changes","result","plan","condition"):
                    if not isinstance(value,dict):
                        raise ValueError("Expected a JSON object.")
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
    worker = os.getenv("STOCKINSIGHT_WORKER_KEY")
    role = "worker" if _match(worker,ordinary) else "main" if worker else "combined"
    if req.headers.getlist("origin") or not (role=="worker" or _match(config.secret(directory, "mcp"), ordinary)):
        return Response(status_code=403)
    if req.headers.get("content-type", "").split(";")[0] != "application/json":
        return Response(status_code=415)
    raw = bytearray()
    async for part in req.stream():
        if len(raw) + len(part) > 256 * 1024:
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
                return rpc(db, method, params, portfolio_access=access,role=role)
        reply = {"result": await run_in_threadpool(run)}
    except KeyError:
        reply = {"error": {"code": -32601, "message": "Unknown method"}}
    except (TypeError, OSError, ValueError, sqlite3.Error, RecursionError, http.client.HTTPException):
        reply = {"error": {"code": -32602, "message": "Invalid request"}}
        if method == "events/subscribe":
            reply = {"error": {"code": -32015, "message": "Callback verification failed", "data": {"reason": "challenge_failed"}}}
    return JSONResponse({"jsonrpc": "2.0", "id": ident, **reply}, headers={"Cache-Control": "no-store"})

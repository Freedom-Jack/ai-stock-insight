"""Private, independent reading service. Its database contains published editions only."""

import argparse
import base64
import hmac
import json
import os
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool

from . import question_mcp, question_views, questions, ui_language
from .db import _apply

MAX_EXCHANGE = 24 * 1024 * 1024


def connect(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=8)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(connect(path)) as db, question_views.atomic(db):
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables:
            _apply(db, questions.SCHEMA)
            db.execute("INSERT INTO question_settings VALUES('reader_version','1')")
        elif (
            "question_settings" not in tables
            or not db.execute(
                "SELECT 1 FROM question_settings WHERE key='reader_version' AND value='1'"
            ).fetchone()
        ):
            raise ValueError("Use a separate reader database.")
        db.execute(questions.PASSAGE_SCHEMA)


def origin_url(value):
    url = urlsplit(value)
    if (
        not url.hostname
        or url.username
        or url.password
        or url.path not in ("", "/")
        or url.query
        or url.fragment
        or (url.scheme != "https" and not (url.scheme == "http" and url.hostname == "127.0.0.1"))
    ):
        raise ValueError("Configure the reader's private HTTPS origin or an IPv4 loopback test origin.")
    return f"{url.scheme}://{url.netloc}"


def exchange(db, body):
    owner = body["owner"]
    if not isinstance(owner, str) or not questions.REF.fullmatch(owner):
        raise ValueError("Invalid publisher identity.")
    db.execute("INSERT OR IGNORE INTO question_settings VALUES('owner',?)", (owner,))
    if db.execute("SELECT value FROM question_settings WHERE key='owner'").fetchone()[0] != owner:
        raise ValueError("This reader belongs to a different research workspace.")
    if "retired_cases" in body:
        retired = body["retired_cases"]
        if not isinstance(retired, list) or not all(
            isinstance(q, str) and questions.REF.fullmatch(q) for q in retired
        ):
            raise ValueError("Invalid research scope.")
        db.execute(
            """INSERT INTO question_settings VALUES('retired_cases',?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (questions.encode(retired),),
        )
    for entry in body["editions"]:
        item = entry["item"]
        questions.publish(db, item, trial=False)
        number = entry["trial"]
        if number is not None:
            if type(number) is not int or not 1 <= number <= 10:
                raise ValueError("Invalid trial number.")
            db.execute(
                "UPDATE question_editions SET trial=? WHERE edition=? AND trial IS NULL",
                (number, item["edition"]),
            )
    for event in body["changes"]:
        questions.accept_change(db, event)
    cursor = body["cursor"]
    if type(cursor) is not int or cursor < 0:
        raise ValueError("Invalid activity cursor.")
    rows = db.execute(
        "SELECT seq,payload FROM question_changes WHERE seq>? ORDER BY seq LIMIT 40", (cursor,)
    ).fetchall()
    return {
        "changes": [json.loads(r["payload"]) for r in rows],
        "cursor": rows[-1]["seq"] if rows else cursor,
    }


async def limited(req, limit):
    data = bytearray()
    async for chunk in req.stream():
        if len(data) + len(chunk) > limit:
            raise ValueError("Request exceeds its size limit.")
        data.extend(chunk)
    return data


def application(path, origin, password, publisher, research_token=None, portfolio_token=None):
    origin = origin_url(origin)
    host = urlsplit(origin).netloc
    keys = [k for k in [password, publisher, research_token, portfolio_token] if k is not None]
    if not password or not publisher or any(len(k) < 16 for k in keys) or len(set(keys)) != len(keys):
        raise ValueError("Set distinct private reader credentials of at least 16 characters.")
    initialize(path)
    csrf = secrets.token_urlsafe(32)
    basic = "Basic " + base64.b64encode(f"research:{password}".encode()).decode()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def same(left, right):
        return (
            isinstance(left, str)
            and isinstance(right, str)
            and hmac.compare_digest(left.encode(), right.encode())
        )

    @app.middleware("http")
    async def authorize(req, call_next):
        auth = req.headers.getlist("authorization")
        credential = auth[0] if len(auth) == 1 else ""
        machine = req.url.path in ("/reader/exchange", "/mcp")
        if req.headers.getlist("host") != [host] or (machine and req.headers.getlist("origin")):
            response = PlainTextResponse("Unrecognized origin", 403)
        elif machine:
            allowed = [publisher] if req.url.path == "/reader/exchange" else [research_token, portfolio_token]
            if not any(k and same(credential, "Bearer " + k) for k in allowed):
                response = PlainTextResponse("Reader credential required", 401)
            else:
                req.state.personal = bool(portfolio_token and same(credential, "Bearer " + portfolio_token))
                response = await call_next(req)
        elif not same(credential, basic):
            response = PlainTextResponse(
                "Private Stock Insight reader",
                401,
                headers={"WWW-Authenticate": 'Basic realm="Stock Insight reader"'},
            )
        elif req.method == "POST" and req.headers.getlist("origin") != [origin]:
            response = PlainTextResponse("Unrecognized browser origin", 403)
        else:
            response = await call_next(req)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            }
        )
        return response

    @app.exception_handler(ValueError)
    async def invalid(req, exc):
        return PlainTextResponse(ui_language.translate(ui_language.language(req), "Invalid reader request."), 400)

    async def fields(req):
        if req.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            raise ValueError("Expected form.")
        pairs = parse_qsl((await limited(req, 8192)).decode(), keep_blank_values=True, max_num_fields=10)
        data = dict(pairs)
        if len(data) != len(pairs) or not same(data.pop("csrf", None), csrf):
            raise ValueError("Invalid form.")
        return data

    question_views.mount(app, lambda: connect(path), fields, csrf, reader=True)
    ui_language.mount(app, question_views.TEMPLATES, fields, csrf, reader=True, secure=origin.startswith("https://"))

    @app.post("/reader/exchange")
    async def receive(req: Request):
        payload = json.loads(await limited(req, MAX_EXCHANGE))

        def apply():
            with closing(connect(path)) as db, question_views.atomic(db):
                try:
                    return exchange(db, payload)
                except (KeyError, TypeError, sqlite3.IntegrityError) as exc:
                    raise ValueError("Invalid publication.") from exc

        return JSONResponse(await run_in_threadpool(apply))

    @app.post("/mcp")
    async def mcp(req: Request):
        msg = json.loads(await limited(req, 32768))
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            raise ValueError("Invalid MCP message.")
        if "id" not in msg:
            return Response(status_code=202)
        method = msg.get("method")
        params = msg.get("params", {})
        if not isinstance(params, dict):
            raise ValueError("Invalid MCP parameters.")
        if method == "initialize":
            versions = ("2025-11-25", "2025-06-18", "2025-03-26")
            requested = params.get("protocolVersion")
            result = {
                "protocolVersion": requested if requested in versions else versions[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "Stock Insight reader", "version": "1"},
                "instructions": "Search saved questions, then read the pinned edition and section. New research is queued for the worker.",
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": question_mcp.specs(req.state.personal, reader=True)}
        elif method == "tools/call" and params.get("name") in question_mcp.OPERATIONS:

            def read():
                with closing(connect(path)) as db:
                    return question_mcp.response(
                        db, params["name"], params.get("arguments", {}), req.state.personal, reader=True
                    )

            result = await run_in_threadpool(read)
        else:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "Unknown method"}}
            )
        return JSONResponse({"jsonrpc": "2.0", "id": msg["id"], "result": result})

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--origin", help="Private HTTPS origin, with Host preserved by the TLS proxy")
    args = parser.parse_args(argv)
    import uvicorn

    app = application(
        args.database,
        args.origin or f"http://127.0.0.1:{args.port}",
        os.environ.get("STOCKINSIGHT_READER_PASSWORD"),
        os.environ.get("STOCKINSIGHT_READER_PUBLISH_KEY"),
        os.environ.get("STOCKINSIGHT_READER_RESEARCH_KEY"),
        os.environ.get("STOCKINSIGHT_READER_PORTFOLIO_KEY"),
    )
    uvicorn.run(
        app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False, server_header=False
    )


if __name__ == "__main__":
    main()

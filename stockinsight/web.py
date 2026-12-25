"""Private HTTP workbench and MCP transport over one foreground scheduler."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread
from urllib.parse import parse_qsl, quote, urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import api, assistant_events, assistant_mcp, backup, config, continuity, db, evidence, monitor_stream, ownership, portfolio, release_status, research, reviews, routing, universe


def _same(left, right):
    return isinstance(left, str) and isinstance(right, str) and hmac.compare_digest(left.encode(), right.encode())


def _signature(key, value):
    return hmac.new(key.encode(), value.encode(), hashlib.sha256).hexdigest()


def _see(location):
    return RedirectResponse(location, status_code=303)


def application(path, port, login_code, *, csrf=None):
    path = Path(path)
    routing.digest_times()
    csrf = csrf or _signature(login_code, "workbench-csrf-v1")
    host = f"127.0.0.1:{port}"
    origins = {"http://" + host}
    hosts = {host}
    public_origin = config.web_origin()
    if public_origin:
        origins.add(public_origin)
        hosts.add(urlsplit(public_origin).netloc)
    basic = "Basic " + base64.b64encode(f"research:{login_code}".encode()).decode()
    templates = Jinja2Templates(directory=Path(__file__).with_name("templates"))
    backup_root = path.parent.with_name(path.parent.name + "-backups")

    @asynccontextmanager
    async def lifespan(app):
        with closing(db.connect(path)):
            pass
        with ownership.scheduler(path):
            stop = Event()
            worker = Thread(target=monitor_stream.run_foreground, args=(path, stop), name="monitor")
            worker.start()
            app.state.worker = worker
            try:
                yield
            finally:
                stop.set()
                await run_in_threadpool(worker.join)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def private(req, next_handler):
        def reject(message,status,headers=None):
            if req.url.path.startswith("/api/"):
                return JSONResponse({"detail":message},status_code=status,headers=headers)
            return PlainTextResponse(message,status,headers=headers)

        requested_hosts = req.headers.getlist("host")
        if len(requested_hosts) != 1 or requested_hosts[0] not in hosts:
            return reject("Unrecognized host", 403)
        if req.url.path == "/mcp":
            return await assistant_mcp.endpoint(req, path)
        credentials = req.headers.getlist("authorization")
        if len(credentials) != 1 or not _same(credentials[0], basic):
            return reject("Sign in as research using the web credential.", 401,
                headers={"WWW-Authenticate": 'Basic realm="Stock Insight"', "Cache-Control": "no-store"})
        if req.method not in ("GET", "POST"):
            return reject("Unsupported method", 405)
        if req.method == "POST":
            submitted = req.headers.getlist("origin")
            if len(submitted) != 1 or submitted[0] not in origins:
                return reject("Unrecognized browser origin", 403)
        if req.method=="POST" and req.url.path.startswith("/api/"):
            if req.headers.get("content-type","").split(";")[0]!="application/json":
                return JSONResponse({"detail":"Use application/json."},status_code=415)
            raw = bytearray()
            async for part in req.stream():
                if len(raw)+len(part)>4*1024*1024:
                    return JSONResponse({"detail":"Request too large."},status_code=413)
                raw.extend(part)
            # Starlette replays a buffered request body for downstream validation.
            req._body = bytes(raw)
        response = await next_handler(req)
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "same-origin",
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})
        return response

    async def fields(req):
        if req.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            raise HTTPException(415, "Use a browser form.")
        limit = 120 * 1024**2 if req.url.path == "/portfolio/import" else 3 * 1024**2 + 4096
        raw = bytearray()
        async for chunk in req.stream():
            if len(raw) + len(chunk) > limit:
                raise HTTPException(413, "Input exceeds the import limit.")
            raw.extend(chunk)
        pairs = parse_qsl(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=True, max_num_fields=15)
        form = dict(pairs)
        if len(pairs) != len(form) or not _same(form.pop("csrf", None), csrf):
            raise HTTPException(403, "Invalid form token.")
        return form

    @app.exception_handler(ValueError)
    async def invalid(req, exc):
        if req.url.path.startswith("/api/"):
            return JSONResponse({"detail":str(exc)[:800]},status_code=400)
        return PlainTextResponse(str(exc), status_code=400)

    def page(req, section, *, status_code=200, **context):
        return templates.TemplateResponse(request=req, name="workbench.html", status_code=status_code,
            context={"section": section, "csrf": csrf, "request_key": secrets.token_hex(16), **context})

    def private_portfolio(req: Request):
        key = config.secret(path.parent, "portfolio")
        token = req.cookies.get("portfolio_access", "")
        stamp, _, signature = token.partition(".")
        credentials = req.headers.getlist("x-stockinsight-portfolio-key")
        matching = len(credentials) == 1 and _same(credentials[0], key)
        if key and (matching or (
            stamp.isascii() and stamp.isdigit() and 0 < len(stamp) <= 12 and time.time() < int(stamp) <= time.time() + 3601 and
            _same(signature, _signature(key, csrf + ":" + stamp)))):
            return
        raise HTTPException(403, "Unlock Portfolio with its separate credential.")

    @app.get("/")
    def home():
        return _see("/monitor")

    @app.get("/monitor")
    def monitor(req: Request):
        return page(req, "Monitor")

    @app.get("/monitor/events/{event_id}/{version}")
    def event(req: Request, event_id: str, version: int):
        with closing(db.connect(path)) as conn:
            try:
                item = monitor_stream.edition(conn, event_id, version)
            except ValueError as exc:
                raise HTTPException(404, "Event version not found.") from exc
            return page(req, "Monitor", event=item)

    @app.get("/research")
    def cases(req: Request, instrument_id: str = ""):
        return page(req, "Research", selected=instrument_id)

    @app.post("/research")
    async def ask(req: Request):
        form = await fields(req)
        with closing(db.connect(path)) as conn:
            result = research.ask(conn, form.get("question", ""), instrument_id=form.get("instrument_id") or None,
                passage_ids=form.get("passages", "").split(), cutoff=form.get("cutoff") or None,
                request_key=form.get("request_key"))
        return _see("/research/cases/" + quote(result["case_id"], safe=""))

    @app.get("/research/cases/{case_id}")
    def case(req: Request, case_id: str):
        with closing(db.connect(path)) as conn:
            return page(req, "Research", case=research.case(conn, case_id))

    @app.post("/research/cases/{case_id}/follow-up")
    async def follow(req: Request, case_id: str):
        form = await fields(req)
        with closing(db.connect(path)) as conn:
            research.follow_up(conn, case_id, form.get("question", ""), form.get("request_key"))
        return _see("/research/cases/" + quote(case_id, safe=""))

    @app.post("/research/jobs/{job_id}/reviews/{action}")
    async def review(req: Request, job_id: str, action: str):
        form = await fields(req)
        with closing(db.connect(path)) as conn:
            if action == "confirm":
                reviews.confirm(conn, job_id, form)
            elif action == "calibrate":
                reviews.calibrate(conn, job_id, form.get("outcome"), form.get("reason"))
            elif action == "stop":
                reviews.stop(conn, job_id, form.get("reason"))
            else:
                raise HTTPException(404, "Unknown review action.")
            case_id = conn.execute("SELECT case_id FROM research_jobs WHERE id=?", (job_id,)).fetchone()[0]
        return _see("/research/cases/" + quote(case_id, safe=""))

    @app.get("/research/evidence/{passage_id}")
    def passage(req: Request, passage_id: str, cutoff: str | None = None):
        with closing(db.connect(path)) as conn:
            return page(req, "Research", passage=evidence.passage(conn, passage_id, cutoff=cutoff))

    @app.post("/research/compare")
    async def compare(req: Request):
        form = await fields(req)
        with closing(db.connect(path)) as conn:
            result = evidence.compare_passages(conn, form.get("current"), form.get("baseline"),
                cutoff=form.get("cutoff") or db.now(), kind="period_trend")
        return page(req, "Research", comparison=result)

    @app.get("/watchlists")
    def lists(req: Request):
        with closing(db.connect(path)) as conn:
            return page(req, "Watchlists", lists=universe.watchlist(conn)["watchlists"])

    @app.get("/portfolio")
    def portfolios(req: Request, unlock: bool = False):
        if unlock:
            return page(req, "Portfolio", locked=True)
        try:
            private_portfolio(req)
        except HTTPException:
            return page(req, "Portfolio", locked=True)
        root = path.parent / "portfolio"
        snapshots = []
        for p in sorted((root / "snapshots").glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True):
            packet = portfolio.load_snapshot(root, p.stem)
            snapshots.append({"ref": p.stem, "as_of": packet["as_of"], "kind": packet["kind"], "count": len(packet["positions"])})
        reports = sorted((root / "reports").glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        with closing(db.connect(path)) as conn:
            watchlists = [w for w in universe.watchlist(conn)["watchlists"] if w["active_snapshot_id"]]
        return page(req, "Portfolio", snapshots=snapshots, reports=[p.stem for p in reports], lists=watchlists,
                    archives=sorted(str(p.relative_to(root / "market")) for p in (root / "market").glob("*/manifest-*.json")))

    @app.post("/portfolio/unlock")
    async def unlock(req: Request):
        form = await fields(req)
        key = config.secret(path.parent, "portfolio")
        if not key or not _same(form.get("key"), key):
            error = "凭据不匹配，请重新输入。" if key else "请先在服务工作区运行 python -m stockinsight key portfolio 初始化组合凭据。"
            return page(req, "Portfolio", status_code=403, locked=True, unlock_error=error)
        stamp = str(int(time.time()) + 3600)
        res = _see("/portfolio")
        for scope in ("/portfolio", "/api/v1/portfolio"):
            res.set_cookie("portfolio_access", stamp + "." + _signature(key, csrf + ":" + stamp), max_age=3600,
                httponly=True, samesite="strict", path=scope, secure=req.headers["origin"].startswith("https://"))
        return res

    @app.post("/portfolio/watchlist")
    async def freeze_model(req: Request):
        from .portfolio_market import named_model, utc_stamp
        private_portfolio(req)
        form = await fields(req)
        root = path.parent / "portfolio"
        archives = {str(p.relative_to(root / "market")): p for p in (root / "market").glob("*/manifest-*.json")}
        selected = form.get("archive", "")
        if selected and selected not in archives:
            raise ValueError("Choose a local market archive.")
        def freeze():
            with closing(db.connect(path)) as conn:
                packet = named_model(conn, form.get("source", ""), as_of=form.get("as_of") or utc_stamp(),
                    window=int(form.get("window") or "20"), capital=float(form.get("capital") or "100000"),
                    benchmarks=["SPY"], archive=archives.get(selected))
                portfolio.register(root, packet)
        await run_in_threadpool(freeze)
        return _see("/portfolio")

    @app.post("/portfolio/import")
    async def register(req: Request):
        private_portfolio(req)
        form = await fields(req)
        await run_in_threadpool(portfolio.register, path.parent / "portfolio", json.loads(form.get("packet", "")))
        return _see("/portfolio")

    @app.post("/portfolio/compare")
    async def funding(req: Request):
        private_portfolio(req)
        form = await fields(req)
        root = path.parent / "portfolio"
        ref = form.get("snapshot", "")
        packet = portfolio.load_snapshot(root, ref)
        request = {"buy": form.get("buy", "").upper().strip(), "sell": form.get("sell", "").upper().strip(),
                   "amount": float(form.get("amount", "0"))}
        scenario = {"kind": "historical_worst", "benchmark": form.get("benchmark", "").upper().strip()}
        if form.get("count"):
            scenario["count"] = int(form["count"])
        report = await run_in_threadpool(portfolio.compare, root, ref, [], scenario, packet["as_of"], funding=request)
        return _see("/portfolio/reports/" + report["report_ref"])

    @app.get("/portfolio/snapshots/{ref}")
    def snapshot(req: Request, ref: str):
        private_portfolio(req)
        return page(req, "Portfolio", packet=portfolio.load_snapshot(path.parent / "portfolio", ref), snapshot_ref=ref)

    @app.get("/portfolio/reports/{ref}")
    def report(req: Request, ref: str):
        private_portfolio(req)
        return page(req, "Portfolio", report=portfolio.read_report(path.parent / "portfolio", ref))

    @app.get("/status")
    def status(req: Request, restored: str = "", before: int | None = Query(None,ge=1,lt=2**63), pending_only: bool = False):
        with closing(db.connect(path)) as conn:
            conn.execute("BEGIN")
            board = monitor_stream.dashboard(conn,before=before,pending_only=pending_only)
            board["release"] = release_status.status(conn)
            board["audit"] = monitor_stream.news_screen.audit(conn,db.now())
            if board.get("continuity"):
                board["latest_triage"] = continuity.latest_triage(conn,board["continuity"]["since"],db.now())
            from . import splits
            board["split_checks"] = splits.checks(conn,db.now())
        snapshots = sorted((p.name for p in backup_root.glob("*") if re.fullmatch(r"[0-9]{8}T[0-9]{12}Z", p.name)), reverse=True)
        worker = getattr(app.state, "worker", None)
        main_key = config.secret(path.parent, "mcp")
        worker_key = os.getenv("STOCKINSIGHT_WORKER_KEY")
        return page(req, "Status", board=board, snapshots=snapshots,
            restored=restored, running=bool(worker and worker.is_alive()),
            dot_phase=getattr(app.state, "dot_phase", None), dot_error=getattr(app.state, "dot_error", None),
            dot_last_ok=getattr(app.state,"dot_last_ok",None),
            before=before,pending_only=pending_only,worker_separate=bool(worker_key),
            report_links=bool(config.report_origin()),notification_instructions=assistant_mcp.MAIN_INSTRUCTIONS,
            key_conflict=bool(worker_key and _same(main_key,worker_key)),mcp_ready=bool(main_key))

    @app.post("/status/feedback")
    async def feedback(req: Request):
        form = await fields(req)
        with closing(db.connect(path)) as conn:
            continuity.feedback(conn, form.get("report_id"), form.get("outcome"))
        return _see("/status#trial")

    @app.post("/status/receipts")
    async def record_receipt(req: Request, before: int | None = Query(None,ge=1,lt=2**63), pending_only: bool = False):
        import sqlite3
        form = await fields(req)
        with closing(db.connect(path)) as conn:
            try:
                target = form.get("event_id")
                if "seen" in form:
                    surface = form["seen"]
                    if (surface not in ("main_assistant","phone_lock_screen")
                            or any(k in form for k in ("surface","outcome","reference"))):
                        raise ValueError("请分别确认主聊天和锁屏上的实际观察。")
                    assistant_events.record_receipt(conn,target,surface,
                        "用户在工作台对照本份报告，确认已看到。按实际点击时间登记。")
                else:
                    assistant_events.record_receipt(conn,target,form.get("surface"),
                        form.get("reference"),outcome=form.get("outcome"))
            except sqlite3.IntegrityError:
                raise ValueError("Choose an existing delivery event.") from None
        query = "pending_only=" + str(int(pending_only))
        if before is not None:
            query += "&before=" + str(before)
        return _see("/status?" + query + "#inbox")

    @app.post("/status/backup")
    async def save(req: Request):
        await fields(req)
        config.local_path(backup_root).mkdir(mode=0o700, exist_ok=True)
        dest = backup_root / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        await run_in_threadpool(backup.create, path, dest)
        return _see("/status")

    @app.post("/status/restore")
    async def restore(req: Request):
        form = await fields(req)
        name = form.get("snapshot", "")
        if not re.fullmatch(r"[0-9]{8}T[0-9]{12}Z", name):
            raise ValueError("Choose a managed backup.")
        dest = path.parent.with_name(path.parent.name + "-restored-" + secrets.token_hex(6))
        await run_in_threadpool(backup.restore, backup_root / name, dest)
        return _see("/status?restored=" + quote(dest.name, safe=""))

    app.include_router(api.routes(path,private_portfolio))
    app.mount("/assets", StaticFiles(directory=Path(__file__).with_name("static")), name="assets")
    return app

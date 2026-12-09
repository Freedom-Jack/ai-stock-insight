"""Private foreground browser UI. Workers reach the application through Bridge only."""

import csv
import hmac
import hashlib
import json
import os
import socket
import sqlite3
import sys
from base64 import b64encode
from contextlib import asynccontextmanager, closing, nullcontext
from datetime import datetime
from pathlib import Path
from threading import Event, Thread
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from jinja2 import DictLoader, Environment, select_autoescape
from starlette.concurrency import run_in_threadpool

from . import assistant_mcp, agenda, delivery, evidence, exposure, goals, journal, local_research, memory, methods, monitor, ownership, providers, research, sources_calendar, universe, workspace
from .db import connect, is_fixture, uid
from . import backup, disclosures, dot_connection, forecast_review, mergers, priorities, question_sources, question_views, questions, selection, selection_reviews, ui_language, watch_files, workbench

TEMPLATES = ui_language.templates(directory=Path(__file__).with_name("templates"))
MAX_FORM = 3 * universe.MAX_BYTES + 4096


def same(a, b):
    return isinstance(a, str) and hmac.compare_digest(a.encode(), b.encode())


def _scenario_form(data):
    kind = data.get("scenario_kind", "")
    raw = data.get("scenario_rows", "").strip()
    theme = data.get("scenario_theme", "").strip()
    if not any((kind, raw, theme)):
        return None
    if kind not in ("theme_weight", "weighted_return", "stop_fill"):
        raise ValueError("Choose the hypothetical calculation.")
    if len(raw) > 4096 or (theme and kind != "theme_weight"):
        raise ValueError("Check the scenario size and selected theme calculation.")
    try:
        rows = [[cell.strip() for cell in row] for row in csv.reader(raw.splitlines(), strict=True) if row]
    except csv.Error as exc:
        raise ValueError("Check the comma-separated scenario inputs.") from exc
    if any(len(row) > 3 for row in rows) or (kind == "stop_fill" and len(rows) > 1):
        raise ValueError("Supply three fields per line and a single price scenario.")
    if kind == "stop_fill":
        keys = ("entry_price", "stop_trigger", "fill_price")
        return {"kind": kind, **{k: v for k, v in zip(keys, rows[0] if rows else []) if v}}
    keys = ("label", "weight_percent", "theme" if kind == "theme_weight" else "return_percent")
    scenario = {"kind": kind, "members": [{k: v for k, v in zip(keys, row) if v} for row in rows]}
    if theme:
        scenario["theme"] = theme
    return scenario


def application(path, port, login_code, *, request_stop=None, desktop=None, started=None, csrf=None):
    passive=backup.inspection_path(path)
    dot = dot_connection.for_workspace(path, port)

    def inspection():
        nonlocal passive
        if passive:
            passive=backup.inspection_path(path)
        return passive
    @asynccontextmanager
    async def foreground(app):
        from . import monitor_stream
        stop = Event()
        worker = Thread(target=monitor.run_foreground, args=(path, stop), kwargs={"independent_delivery": True}, daemon=True)
        file_worker = Thread(target=watch_files.run_foreground, args=(path, stop), daemon=True)
        stream_workers = [Thread(target=monitor_stream.run_foreground, args=(path, stop, lane), daemon=True)
                          for lane in ("feeds", "market")]
        with ownership.scheduler(path), dot.running() if dot else nullcontext():
            file_worker.start()
            worker.start()
            for stream_worker in stream_workers:
                stream_worker.start()
            try:
                with started(request_stop) if started else nullcontext():
                    yield
            finally:
                stop.set()
                await run_in_threadpool(worker.join)
                await run_in_threadpool(file_worker.join)
                for stream_worker in stream_workers:
                    await run_in_threadpool(stream_worker.join)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=foreground)
    host = f"127.0.0.1:{port}"
    origin = f"http://{host}"
    # HTTP authentication is scoped to an origin (including its port).
    # Chromium performs the challenge/response in its native credential dialog.
    authorization = "Basic " + b64encode(f"research:{login_code}".encode()).decode("ascii")
    csrf = csrf or hmac.new(login_code.encode(),b"stockinsight/browser-forms/v1",hashlib.sha256).hexdigest()
    templates=TEMPLATES
    script_hash=None
    if desktop:
        # Keep HTML and code from the same running build during in-place source edits.
        directory=Path(__file__).with_name("templates")
        templates=ui_language.templates(env=Environment(loader=DictLoader({
            p.name:p.read_text(encoding="utf-8") for p in directory.iterdir() if p.is_file()
        }),autoescape=select_autoescape(),auto_reload=False))
        script=(directory/"app_update.js").read_bytes()
        script_hash="sha256-"+b64encode(hashlib.sha256(script).digest()).decode("ascii")

        @app.get("/desktop/app-update.js")
        def update_script():
            return Response(script,media_type="application/javascript")

        @app.get("/desktop/update")
        def update_status(check:bool=False):
            return desktop.updates.status(force=check) | {"instance":desktop.instance,"error":desktop.restart_error}

        @app.post("/desktop/update")
        async def apply_update(req:Request):
            await fields(req)
            status=await run_in_threadpool(desktop.updates.status,force=True)
            if not status["available"]:
                return JSONResponse({"restarting":False})
            desktop.request_restart()
            return JSONResponse({"restarting":True})

    def render(req, view, **values):
        return templates.TemplateResponse(
            request=req,
            name="desk.html",
            context={"view": view, "csrf": csrf, **values},
        )

    @app.middleware("http")
    async def private(req, call_next):
        if req.headers.getlist("host") != [host]:
            return PlainTextResponse("Unrecognized host", status_code=403)
        if req.url.path == "/mcp":
            if inspection():
                return PlainTextResponse("Inspection copy. Research assignments are paused.",status_code=423)
            return await assistant_mcp.endpoint(req, path)
        if req.method not in ("GET", "POST"):
            return PlainTextResponse("Unsupported method", status_code=405)
        if req.method == "POST" and req.headers.getlist("origin") != [origin]:
            return PlainTextResponse("Unrecognized browser origin", status_code=403)
        credentials = req.headers.getlist("authorization")
        if len(credentials) != 1 or not same(credentials[0], authorization):
            response = PlainTextResponse(
                "Enter username research and the password from this desk's terminal.",
                status_code=401,
                headers={"WWW-Authenticate": f'Basic realm="Stock Insight {port}"'},
            )
        else:
            if inspection() and ((req.method=="POST" and req.url.path not in
                   ("/settings/language","/actions/takeover","/actions/backup-create","/actions/backup-restore","/actions/backup-verify","/actions/backup-open","/actions/stop"))
                   or req.url.path=="/desktop/update"):
                return PlainTextResponse("Inspection copy. Open Backup & recovery to take over before changing research.",423)
            req.state.inspecting=passive
            req.state.update_script=script_hash
            req.state.desktop_instance=desktop.instance if desktop else None
            req.state.desktop_build=desktop.updates.running if desktop else None
            response = await call_next(req)
        script_policy=f"script-src '{script_hash}'; connect-src 'self'; " if desktop else ""
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "same-origin",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; "+script_policy+"style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            }
        )
        return response

    async def fields(req):
        if req.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            raise ValueError("Expected a browser form")
        raw = bytearray()
        async for chunk in req.stream():
            if len(raw) + len(chunk) > MAX_FORM:
                raise ValueError("Form exceeds the import limit")
            raw.extend(chunk)
        pairs = parse_qsl(
            raw.decode(), keep_blank_values=True, max_num_fields=(4*universe.MAX_ROWS+10 if req.url.path=="/actions/forecast-enroll"
                else 16 if req.url.path=="/portfolio/funding/compare" else 12),
            errors="strict", strict_parsing=True
        )
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("Repeated form field")
        if not same(data.pop("csrf", None), csrf):
            raise PermissionError
        return data

    @app.exception_handler(ValueError)
    async def invalid(req, exc):
        # Parsing errors may contain raw form fields. Render only a safe diagnostic.
        return PlainTextResponse(ui_language.translate(ui_language.language(req),
            "Invalid request. Check the instrument, question and form fields."), 400)

    @app.exception_handler(PermissionError)
    async def forbidden(req, exc):
        return PlainTextResponse(ui_language.translate(ui_language.language(req), "Browser session verification failed"), 403)

    def page(req, db, view, **kw):
        fixture = is_fixture(db)
        return render(req, view, fixture=fixture, device_ready=not fixture and local_research.model_available(),
                      request_key=uid("request"), **kw)

    def question_db():
        db = connect(path)
        try:
            question_sources.index_existing(db)
            return db
        except BaseException:
            db.close()
            raise

    question_views.mount(app,question_db,fields,csrf,templates=templates)
    ui_language.mount(app, templates, fields, csrf)

    @app.get("/research/new")
    def new_research(req: Request):
        with closing(connect(path)) as db:
            return page(req, db, "research", cases=workspace.cases(db), universe=universe.universe(db))

    @app.get("/")
    @app.get("/today")
    def monitor_home(req: Request, tab: str = "signals", event: str = "", version: int | None = None,
                     mode: str = "activity", pane: str = "auto", page_index: int = 0):
        with closing(question_db()) as db:
            return page(req, db, "workbench", **workbench.dashboard(db, tab, event, version, mode, pane, page_index))

    @app.get("/research/inbox")
    def research_inbox(req: Request):
        with closing(question_db()) as db:
            return page(req, db, "today", priorities=priorities.dashboard(db),
                        monitor=monitor.dashboard(db), universe=universe.universe(db),labels=questions.ATTENTION,
                        date_label=datetime.now(ZoneInfo("America/New_York")),
                        saved_portfolio=question_views.portfolio_preview(db))

    @app.get("/today/reading")
    def remaining_reading(req: Request, index: int = 0):
        if not 0<=index<=100000:
            raise ValueError("Invalid reading queue page.")
        with closing(question_db()) as db:
            return page(req,db,"reading_queue",priorities=priorities.dashboard(db),reading_page=index)

    @app.get("/monitor")
    def monitoring(req: Request):
        from . import monitor_stream
        with closing(connect(path)) as db:
            return page(req, db, "monitor", monitor=monitor.dashboard(db), stream=monitor_stream.dashboard(db),
                        universe=universe.universe(db))

    @app.get("/monitor/events/{event_id}/{version}")
    def monitoring_event(req: Request, event_id: str, version: int):
        from . import impact_research, monitor_stream
        with closing(connect(path)) as db:
            return page(req, db, "monitor_version", observation=monitor_stream.edition(db, event_id, version),
                        impact_event_id=event_id, impact_version=version, impact_prior=impact_research.prior(db, event_id))

    @app.get("/monitor/impact/{edition}")
    def monitoring_impact(req: Request, edition: str):
        from . import impact_issuer_watch, impact_research, impact_watch
        with closing(connect(path)) as db:
            report = impact_research.read(db, edition)
            return page(req, db, "impact_report", impact=report,
                        watch=impact_watch.status(db, edition, report=report),
                        issuer_watch=impact_issuer_watch.status(db, edition, report=report),
                        delivery_enabled=bool(db.execute("SELECT enabled FROM delivery_settings").fetchone()[0]))

    @app.get("/events/{version}")
    def event_observation(req:Request,version:str):
        from . import impact_legacy, impact_research
        with closing(connect(path)) as db:
            row=db.execute("SELECT * FROM event_versions WHERE id=?",(version,)).fetchone()
            if not row:
                raise ValueError("Unknown event edition")
            passage = evidence.get(db, row["instrument_id"], row["source_ref"], fixture=is_fixture(db))
            event_key = "legacy-" + version if passage["origin"] in impact_legacy.HOSTS else None
            notice = db.execute("""SELECT title,message FROM delivery_notices WHERE report_path=?
                AND notice_key GLOB 'monitor:ntfy:statement-*' ORDER BY rowid DESC LIMIT 1""", ("/events/" + version,)).fetchone()
            return page(req, db, "event", event=dict(row), source=passage,
                        statement_notice=notice,
                        impact_event_id=event_key, impact_version=1,
                        impact_prior=impact_research.prior(db, event_key) if event_key else [])

    @app.get("/goals")
    def standing(req: Request):
        with closing(connect(path)) as db:
            return page(req, db, "goals", goals=goals.dashboard(db), universe=universe.universe(db))

    @app.get("/agenda")
    def agenda_view(req:Request):
        with closing(connect(path)) as db:
            return page(req,db,"agenda",agenda=agenda.dashboard(db))

    @app.get("/exposures")
    def exposure_view(req:Request):
        with closing(connect(path)) as db:
            return page(req,db,"exposure",exposure=exposure.dashboard(db))

    @app.get("/discovery")
    def customer_discovery(req:Request):
        from . import customer_research
        with closing(connect(path)) as db:
            return page(req,db,"customer_discovery",discovery=customer_research.dashboard(db))

    @app.get("/portfolio")
    def portfolio_page(req: Request, report: str | None = None):
        from . import portfolio
        with closing(question_db()) as db:
            root = portfolio.store_root(db)
            snapshots = []
            for item in sorted((root / "snapshots").glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[:40]:
                packet = portfolio.load_snapshot(root, item.stem)
                snapshots.append({"ref": item.stem, "kind": packet["kind"], "as_of": packet["as_of"],
                                  "count": len(packet["positions"])})
            result = None
            if report is not None:
                result = portfolio.read_report(root, report)
            reports = []
            for item in sorted((root / "reports").glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[:12]:
                saved = json.loads(item.read_text(encoding="utf-8"))
                reports.append({"ref": item.stem, "as_of": saved["as_of"], "scenario": saved["scenario"]})
            edition = None
            if result:
                edition = db.execute("SELECT question,edition FROM question_editions WHERE edition=?",
                    (questions.ref("edition","portfolio","portfolio",report),)).fetchone()
            return page(req, db, "portfolio", snapshots=snapshots, result=result, reports=reports,edition=edition,
                        saved_portfolio=question_views.latest_portfolio(db))

    def funding_page(req,db,data,error=""):
        from . import portfolio, portfolio_funding as funding
        from .portfolio_report import format_loss
        refs=funding.snapshots(db)
        origin=funding.research(db,data.get("source",""))
        ref=data.get("snapshot_ref","")
        packet=portfolio.load_snapshot(portfolio.store_root(db),ref) if ref else None
        selected=next((t for t in origin["targets"] if t["key"]==data.get("subject")),None) if origin else None
        options=funding.listings(packet) if packet else []
        return page(req,db,"funding",origin=origin,selected=selected,refs=refs,packet=packet,form=data,error=error,format_loss=format_loss,
                    symbols=options,lists=db.execute("SELECT id,alias FROM watchlist_sources ORDER BY alias").fetchall(),
                    history=[json.loads(r[0]) for r in db.execute("SELECT record FROM portfolio_funding_records ORDER BY rowid DESC LIMIT 30")])

    @app.get("/portfolio/funding")
    def funding_open(req:Request,source:str="",subject:str="",snapshot_ref:str=""):
        with closing(connect(path)) as db:
            return funding_page(req,db,dict(source=source,subject=subject,snapshot_ref=snapshot_ref))

    @app.post("/portfolio/funding/model")
    async def funding_model(req:Request):
        from urllib.parse import urlencode
        from . import portfolio_funding
        data=await fields(req)
        def create():
            with closing(connect(path)) as db:
                ref=portfolio_funding.make_model(db,data.get("list",""),data.get("prices",""))
                return "/portfolio/funding?"+urlencode(dict(source=data.get("source",""),subject=data.get("subject",""),snapshot_ref=ref))
        return RedirectResponse(await run_in_threadpool(create),303)

    @app.post("/portfolio/funding/compare")
    async def funding_compare(req:Request):
        from . import portfolio_funding
        data=await fields(req)
        def run():
            with closing(connect(path)) as db:
                try:
                    ident=portfolio_funding.calculate(db,data)
                except ValueError as exc:
                    if data.get("previous"):
                        return funding_result(req,data["previous"],str(exc))
                    return funding_page(req,db,data,str(exc))
                return RedirectResponse("/portfolio/funding/results/"+ident,303)
        return await run_in_threadpool(run)

    @app.get("/portfolio/funding/results/{record_id}")
    def funding_result(req:Request,record_id:str,error:str=""):
        from . import portfolio_funding
        from .portfolio_report import format_loss
        with closing(connect(path)) as db:
            view=portfolio_funding.view(db,record_id)
            return page(req,db,"funding-result",**view,refs=portfolio_funding.snapshots(db),
                        symbols=portfolio_funding.listings(view["packet"]),error=error,format_loss=format_loss)

    @app.get("/portfolio/reports/{ref}")
    def portfolio_download(ref: str):
        from . import portfolio
        from .portfolio_report import markdown
        with closing(connect(path)) as db:
            root = portfolio.store_root(db)
            result = portfolio.read_report(root, ref)
            return PlainTextResponse(markdown(portfolio.load_snapshot(root, result["snapshot_ref"]), result),
                    headers={"Content-Disposition": f'attachment; filename="portfolio-{ref[:12]}.md"'})

    @app.post("/portfolio/import")
    async def portfolio_import(req: Request):
        from . import portfolio
        data = await fields(req)
        def register():
            with closing(connect(path)) as db:
                portfolio.register(portfolio.store_root(db), json.loads(data.get("packet", "")))
        await run_in_threadpool(register)
        return RedirectResponse("/portfolio", 303)

    @app.post("/portfolio/analyze")
    async def portfolio_compare(req: Request):
        from . import portfolio
        data = await fields(req)
        def calculate():
            with closing(connect(path)) as db:
                root = portfolio.store_root(db)
                ref = data.get("snapshot_ref")
                packet = portfolio.load_snapshot(root, ref)
                if data.get("scenario", "").strip():
                    scenario = json.loads(data["scenario"])
                else:
                    scenario = {"kind": "historical_worst", "benchmark": data.get("benchmark", "SPY").strip().upper(),
                                "focus": data.get("focus", "").upper().replace(",", " ").split()}
                    for k in ("window", "count"):
                        if data.get(k):
                            scenario[k] = int(data[k])
                alternatives = json.loads(data.get("alternatives") or "[]")
                if data.get("amount"):
                    sell, buy = (data.get(k, "").strip().upper() for k in ("sell", "buy"))
                    amount = float(data["amount"])
                    if sell == buy or amount <= 0 or not isinstance(alternatives, list):
                        raise ValueError("Choose distinct listings and a positive amount.")
                    alternatives.append({"name": f"{sell} → {buy}", "changes": {sell: -amount, buy: amount}})
                result = portfolio.compare_for_desk(db, ref, alternatives, scenario, packet["as_of"])
                return result["report_ref"]
        return RedirectResponse("/portfolio?report=" + await run_in_threadpool(calculate), 303)

    @app.get("/goals/reports/{report_id}")
    def alert_report(req: Request, report_id: str):
        with closing(connect(path)) as db:
            result = goals.report(db,report_id)
            method = methods.export(db,result["method_report"]) if result["method_report"] else None
            link = db.execute("SELECT case_id FROM assistant_jobs WHERE dispatch_id=? LIMIT 1",(report_id,)).fetchone()
            history = [json.loads(r[0]) for r in db.execute("SELECT result FROM assistant_jobs WHERE case_id=? AND state='accepted' ORDER BY rowid",(link[0],))] if link else []
            return page(req,db,"goal_report",report=result,method=method,assistant_history=history)

    @app.get("/methods")
    def research_methods(req: Request, instrument_id: str | None = None, event_id: str | None = None):
        with closing(connect(path)) as db:
            return page(req,db,"methods",methods=methods.dashboard(db,instrument_id,event_id=event_id),universe=universe.universe(db))

    @app.get("/methods/reports/{report_id}.json")
    def method_export(report_id: str):
        with closing(connect(path)) as db:
            return JSONResponse(methods.export(db,report_id),headers={"Content-Disposition":'attachment; filename="research-method.json"'})

    @app.get("/journal")
    @app.get("/upcoming")
    def notebook(req: Request):
        with closing(connect(path)) as db:
            return page(req, db, req.url.path[1:], journal=journal.dashboard(db),
                        forecast_groups=db.execute("SELECT id,formed,author FROM forecast_cohorts ORDER BY rowid DESC LIMIT 12").fetchall())

    @app.get("/forecast/new/{edition}")
    def new_forecast(req: Request,edition: str,scope: str="all"):
        with closing(connect(path)) as db:
            return page(req,db,"forecast-new",**forecast_review.draft(db,edition,scope))

    @app.get("/forecasts")
    def forecasts(req: Request,cohort: str | None=None):
        with closing(connect(path)) as db:
            return page(req,db,"forecasts",**forecast_review.dashboard(db,cohort),decimal=forecast_review.decimal_display)

    @app.get("/forecast/{event}")
    def forecast_event(req: Request,event: str,revision: str | None=None):
        with closing(connect(path)) as db:
            return page(req,db,"forecast-event",f=forecast_review.result(db,event,revision),decimal=forecast_review.decimal_display)

    @app.get("/universe")
    def lists(req: Request, source: str = ""):
        with closing(connect(path)) as db:
            lists = universe.universe(db)
            if source and not any(group["id"] == source for group in lists["sources"]):
                raise ValueError("Unknown watchlist.")
            return page(req, db, "universe", universe=lists, binding=watch_files.status(db),
                        focus_list=source, listings={item["id"]:item for item in lists["instruments"]},
                        saved_portfolio=question_views.latest_portfolio(db),
                        list_history={s["id"]: watch_files.history(db,s["id"],2) for s in lists["sources"]},
                        comparisons=db.execute("SELECT id,source_id,quarter_end,cutoff FROM selection_editions ORDER BY created_at DESC LIMIT 30").fetchall())

    @app.get("/research/compare")
    def compare_companies(req: Request, source: str = "", company: str = ""):
        with closing(connect(path)) as db:
            lists = universe.universe(db)["sources"]
            group = next((s for s in lists if s["id"] == source), None) if source else next(iter(lists), None)
            if source and not group:
                raise ValueError("Unknown watchlist.")
            members = list(db.execute("SELECT label FROM accepted_members WHERE snapshot_id=? ORDER BY position",
                                      (group["active_snapshot_id"],))) if group else []
            symbols = [m["label"] for m in members]
            first = company if company in symbols else next(iter(symbols), "")
            second = next((symbol for symbol in symbols if symbol != first), "")
            return page(req, db, "compare", lists=lists, group=group, members=members, first=first,
                        second=second, quarter=workbench.latest_quarter())

    @app.get("/selection/{edition}")
    def selected(req: Request, edition: str, metric: str="growth", selected: str=""):
        with closing(connect(path)) as db:
            result=selection.read(db,edition)
            if metric not in ("growth","margin"):
                raise ValueError("Choose a comparison measure.")
            rank_key="margin_rank" if metric=="margin" else "rank"
            ordered=sorted(result["rows"],key=lambda r:(r.get(rank_key,len(result["rows"])+1),r["position"]))
            focus=next((r for r in ordered if r["instrument_id"]==selected),None) if selected else next(iter(ordered),None)
            if selected and not focus:
                raise ValueError("That company is outside this frozen group.")
            return page(req,db,"selection",edition=result,metric=metric,ordered=ordered,focus=focus,
                        reviews=selection_reviews.list_reviews(db,selection_id=edition),
                        observations=db.execute("""SELECT DISTINCT m.event,m.label FROM forecast_members m JOIN forecast_cohorts g
                            ON g.id=m.cohort WHERE g.edition=? AND m.event IS NOT NULL ORDER BY m.position""",(edition,)).fetchall())

    @app.get("/watchlists/{source}/history")
    def list_history(req: Request, source: str, before: int | None = None):
        if before is not None and not 0 < before < 2**63:
            raise ValueError("Invalid snapshot boundary.")
        with closing(connect(path)) as db:
            history = watch_files.history(db,source,11,before=before)
            return page(req,db,"list-history",source=source,history=history[:10],
                        next_before=history[9]["commit_seq"] if len(history)>10 else None)

    @app.get("/companies/{instrument_id}")
    def company(req: Request, instrument_id: str):
        with closing(connect(path)) as db:
            item = universe.instrument(db, instrument_id, active=False)
            return page(
                req,
                db,
                "company",
                instrument=item,
                recent_events=workbench.company_events(db, item),
                waiting=[r for r in selection_reviews.list_reviews(db) if r["instrument_id"] == instrument_id and not r["cancelled_at"]],
                coverage=disclosures.coverage(db,item),
                deals=mergers.topics(db,instrument_id),merger_conditions=mergers.CONDITIONS,merger_stages=mergers.STAGES,
                imported=memory.recall(db,instrument_id)["imports"],
                public_routes={k:v for k,v in sources_calendar.ROUTE_LABELS.items() if sources_calendar.eligible(item,k)},
                passages=evidence.search(db, instrument_id, fixture=is_fixture(db)),
                cases=[c for c in workspace.cases(db) if c["instrument_id"] == instrument_id],
            )

    @app.get("/cases/{case_id}")
    def detail(req: Request, case_id: str):
        with closing(connect(path)) as db:
            case=workspace.case_detail(db,case_id)
            edition = db.execute("""SELECT e.question,e.edition FROM merger_topics t JOIN merger_editions m ON m.topic=t.id
                    JOIN question_editions e USING(edition) WHERE t.case_id=? ORDER BY e.seq DESC LIMIT 1""",(case_id,)).fetchone()
            return page(req, db, "case", case=case, memory=memory.case_context(db,case),
                        acquisition_edition=edition,
                        case_notes=journal.case_notes(db, case_id))

    @app.get("/cases/{case_id}/export")
    def export_case(case_id:str):
        with closing(connect(path)) as db:
            return JSONResponse(memory.export_case(db,case_id),headers={"Content-Disposition":'attachment; filename="stock-insight-case.json"'})

    @app.get("/memory/{record_id}")
    def selected_history(req:Request,record_id:str):
        with closing(connect(path)) as db:
            return page(req,db,"memory",record=memory.get_import(db,record_id))

    @app.get("/sources/{instrument_id}/{document_id}")
    def source(instrument_id: str, document_id: str):
        with closing(connect(path)) as db:
            payload = evidence.document_bytes(db, instrument_id, document_id)
        return Response(
            payload,
            media_type="application/octet-stream",
            headers={"Content-Disposition": 'attachment; filename="source.json"'},
        )

    @app.get("/status")
    def status(req: Request):
        with closing(connect(path)) as db:
            return page(
                req,
                db,
                "status",
                delivery=delivery.dashboard(db),
                assistant_state=assistant_mcp.status(db),
                dot_connection=dot.status() if dot else None,
                can_stop=request_stop is not None,
                providers=providers.capabilities(db),
                states=db.execute("SELECT state,count(*) AS n FROM jobs GROUP BY state").fetchall(),
            )

    @app.get("/recovery")
    def recovery(req: Request):
        with closing(connect(path)) as db:
            receipt=backup.last_receipt(Path(path).parent)
            command=None
            if receipt and isinstance(receipt.get("directory"),str):
                exe=Path(sys.executable)
                if exe.name.lower()=="pythonw.exe":
                    exe=exe.with_name("python.exe")
                def ps(value):
                    return "'"+str(value).replace("'","''")+"'"
                profile=" --fixture" if receipt.get("fixture") else ""
                command=f"& {ps(exe)} -m stockinsight --data-dir {ps(receipt['directory'])}{profile} serve --port {8879 if port!=8879 else 8880} --open"
            return page(req,db,"recovery",inventory=backup.inventory(db),folder=str(Path(path).resolve().parent),
                        binding=watch_files.status(db),receipt=receipt,open_command=command,windows=os.name=="nt")

    def mutate(action, data):
        with closing(connect(path)) as db:
            if action == "event-preference":
                return workbench.preference(db, data)
            if action in ("impact-watch", "impact-issuer-watch"):
                from . import impact_issuer_watch, impact_watch
                if data.get("enabled") not in ("0", "1"):
                    raise ValueError("Choose whether to follow this report.")
                edition = data.get("edition", "")
                follow = impact_issuer_watch if action == "impact-issuer-watch" else impact_watch
                follow.configure(db, edition, enabled=data["enabled"] == "1")
                return "/monitor/impact/" + edition
            if action == "impact-research":
                from . import impact_research
                result = impact_research.run(db, data["event_id"], int(data["version"]),
                    public=not data.get("local_only"), budget=int(data.get("budget", 8)),
                    terms=[data["term"]] if data.get("term") else [])
                return "/monitor/impact/" + result["edition"]
            if action == "impact-recheck":
                from . import impact_research
                prior = impact_research.read(db, data["edition"])
                result = impact_research.run(db, prior["event_id"], prior["version"], budget=prior["budget"],
                                             terms=prior["terms"], public=prior["public_lookup"])
                return "/monitor/impact/" + result["edition"]
            if action=="forecast-enroll":
                return "/forecasts?cohort="+forecast_review.enroll(db,data)
            if action=="forecast-note":
                forecast_review.note(db,data.get("event",""),data)
                return "/forecast/"+data["event"]
            if action in ("postpone-reading","resume-reading"):
                priorities.preference(db,action,data)
                return "/research/inbox"
            if action.startswith("agenda-"):
                return agenda.action(db,action,data)
            if action.startswith("exposure-"):
                return exposure.action(db,action,data)
            if action.startswith("memory-"):
                return memory.action(db,action,data)
            if action.startswith("goal-"):
                return goals.action(db,action,data)
            if action.startswith("customer-"):
                from . import customer_research
                return customer_research.action(db,action,data)
            if action.startswith("delivery-") and delivery._channel() == "ntfy":
                return delivery.action(db,action,data)
            if action.startswith("method-"):
                return methods.action(db,action,data)
            if action.startswith("monitor-"):
                return monitor.action(db, action, data)
            if action.startswith("journal-"):
                return journal.action(db, action, data)
            if action == "import":
                universe.import_snapshot(
                    db, data.get("entries", "").encode(), complete=data.get("complete") == "yes"
                )
                return "/universe"
            if action == "watch-file":
                watch_files.bind(db,data.get("source",""),data.get("path",""))
                return "/universe"
            if action == "merger-watch":
                mergers.adopt(db,data)
                return "/companies/"+data["listing"]+"#acquisitions"
            if action == "selection":
                if "left" in data or "right" in data:
                    left, right = data.get("left", ""), data.get("right", "")
                    if not left or not right or left.strip().upper() == right.strip().upper() or "," in left + right:
                        raise ValueError("Select two different companies.")
                    data["peers"] = left + "," + right
                edition = selection.freeze(db,data.get("source",""),data.get("quarter",""),
                                           data.get("cutoff") or None,data.get("peers",""))
                return "/selection/" + edition
            if action in ("adopt-selection","cancel-selection"):
                if action=="adopt-selection":
                    review_id=selection_reviews.adopt(db,data)
                else:
                    review_id=data.get("watch","")
                    selection_reviews.cancel(db,review_id)
                review=db.execute("SELECT selection_id,instrument_id FROM selection_reviews WHERE id=?",(review_id,)).fetchone()
                return f"/selection/{review[0]}?selected={review[1]}#review"
            if action == "link-disclosures":
                listing = universe.instrument(db,data.get("listing",""))
                left,right = data.get("left",""),data.get("right","")
                if db.execute("""SELECT count(DISTINCT route) FROM disclosure_versions WHERE instrument_id=?
                                 AND passage_id IN (?,?)""",(listing["id"],left,right)).fetchone()[0] != 2:
                    raise ValueError("Select one publication from each channel for this listing.")
                sources_calendar.compare_reports(db,left,right,"same_account",data.get("reason",""))
                return "/companies/" + listing["id"]
            if action == "disclosure-witness":
                listing = universe.instrument(db,data.get("listing",""),active=False)
                disclosures.record_witness(db,listing["id"],data.get("passage",""),data.get("observed",""),
                                           data.get("reference",""))
                return "/companies/" + listing["id"]
            if action == "accept":
                universe.accept_candidate(db, data.get("snapshot", ""))
                return "/universe"
            if action == "review":
                research.review(db, data.get("brief", ""))
                return (
                    "/cases/"
                    + db.execute("SELECT case_id FROM briefs WHERE id=?", (data["brief"],)).fetchone()[0]
                )
            if action == "cancel-job":
                return "/cases/" + research.cancel(db, data.get("job", ""))
            if action == "theme":
                universe.create_theme(db, data.get("name", ""), data.get("question", ""))
                return "/universe"
            if action == "link-theme":
                universe.link_theme(
                    db, data["theme"], instrument_id=data.get("instrument_id"), reason=data.get("reason", "")
                )
                return "/universe"
            if action == "capture":
                if is_fixture(db):
                    raise ValueError("Public capture requires a local trial workspace")
                item = universe.instrument(db, data.get("instrument_id", ""))
                result = evidence.capture_public(db, item, provider=data.get("provider", "issuer"))
                return (
                    "/companies/"
                    + item["id"]
                    + "?capture="
                    + ("ok" if result["status"] == "ok" else "unavailable")
                )
            engine = data.get("engine") or ("device" if not is_fixture(db) and local_research.model_available() else "local")
            if engine not in ("local", "device"):
                raise ValueError("Choose a local research method")
            if action == "ask":
                key = data.get("key", "")
                if not key.startswith("request_") or len(key) != 32:
                    raise ValueError("Invalid question form")
                job_id = research.ask(
                    db,
                    data.get("instrument_id", ""),
                    data.get("question", ""),
                    cutoff=data.get("cutoff"),
                    request_key=key,
                    scenario=_scenario_form(data),
                )
            elif action == "continue":
                key = data.get("key", "")
                if not key.startswith("request_") or len(key) != 32:
                    raise ValueError("Invalid continuation form")
                job_id = research.continuation(
                    db,
                    data.get("case", ""),
                    request_key=key,
                    expected_revision=int(data.get("base_revision", "")),
                    question=data.get("question") or None,
                    scenario=_scenario_form(data),
                )
            elif action == "run":
                job_id = data.get("job", "")
            else:
                raise ValueError("Unknown operation")
            row = db.execute("SELECT case_id FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise ValueError("Unknown job")
            try:
                research.run_job(db, job_id, engine=engine)
            except ValueError:
                # The durable case shows the execution outcome, including blocked and queued work.
                pass
            return "/cases/" + row["case_id"]

    @app.post("/actions/{action}")
    async def action(req: Request, action: str):
        data = await fields(req)
        if action in ("dot-connect", "dot-disconnect"):
            if dot is None:
                return PlainTextResponse("The DOT connection belongs to the Windows Personal desk.", 404)
            if action == "dot-connect":
                try:
                    await run_in_threadpool(dot.configure, data.get("tunnel_id", "").strip(), data.get("runtime_key", "").strip())
                except dot_connection.ConfigurationError as exc:
                    return PlainTextResponse(ui_language.translate(ui_language.language(req), str(exc)), 400)
            elif data.get("confirm") == "yes":
                await run_in_threadpool(dot.disconnect)
            else:
                raise ValueError("Confirm disconnecting this desk.")
            return RedirectResponse("/status#dot-alerts", 303)
        if action in ("backup-create","backup-restore","backup-verify","backup-open","takeover"):
            def recover():
                if action=="backup-open":
                    from . import launcher
                    receipt=backup.last_receipt(Path(path).parent)
                    if (os.name!="nt" or not receipt or receipt.get("operation")!="backup-restore" or
                            not backup.inspection_path(Path(receipt["directory"])/"research.sqlite3")):
                        raise ValueError("Restore a verified backup into a separate workspace first.")
                    folder=backup._local_path(receipt["directory"])
                    entry=launcher.existing_session(folder)
                    if not entry:
                        with socket.socket() as listener:
                            listener.bind(("127.0.0.1",0))
                            new_port=listener.getsockname()[1]
                        entry=launcher.start_tray_desk(folder,new_port,fixture=bool(receipt.get("fixture")))
                    return f"http://127.0.0.1:{int(entry['port'])}/recovery"
                if action=="takeover":
                    if data.get("confirm")!="yes":
                        raise ValueError("Confirm that the previous research host is stopped or unavailable.")
                    backup.verify(Path(path).parent)
                    with closing(connect(path)) as conn:
                        backup.activate(conn)
                    return
                origin_path=Path(path)
                if action!="backup-create":
                    if not data.get("archive","").strip():
                        raise ValueError("Choose an existing local backup folder.")
                    origin_path=backup._local_path(data["archive"])/"research.sqlite3"
                if action=="backup-verify":
                    directory=origin_path.parent
                else:
                    if not data.get("destination","").strip():
                        raise ValueError("Choose a new directory under an existing parent.")
                    directory=backup.create(origin_path,data["destination"],restoring=action=="backup-restore")
                receipt=backup.verify(directory)
                backup.remember(Path(path).parent,action,directory,receipt)
            try:
                location=await run_in_threadpool(recover)
            except FileExistsError:
                return PlainTextResponse("Destination already exists. Choose a new directory. The existing contents are preserved.",409)
            except (OSError,ValueError,sqlite3.Error) as exc:
                return PlainTextResponse("Recovery did not complete. "+str(exc),400)
            return RedirectResponse(location or "/recovery",303)
        if action == "stop" and request_stop and data.get("confirm") == "yes":
            request_stop()
            return PlainTextResponse("Stock Insight is stopping. Run the Windows launcher to reopen your workspace.")
        destination = await run_in_threadpool(mutate, action, data)
        return RedirectResponse(destination, 303)

    return app

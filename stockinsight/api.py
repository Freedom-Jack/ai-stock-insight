"""Versioned JSON workbench routes over the same service functions as MCP and HTML."""

import json
from contextlib import closing
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from . import continuity, db, evidence, judgments, monitor_catalog, monitor_stream, operating, portfolio_xray, preferences, research, research_harness, routing, universe, workbench


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True)


class Idea(Input):
    text: str = Field(min_length=1,max_length=4000)
    symbol: str | None = Field(None,max_length=24)


class Positions(Input):
    positions: dict[str,float] | list[str]
    window: int = Field(60,ge=3,le=252)
    refresh: bool | None = None
    source_notes: list[dict] = Field(default_factory=list,max_length=100)


class Question(Input):
    question: str
    claim_type: research_harness.Claim | None = None
    instrument_id: str | None = None
    cutoff: str | None = None
    request_key: str
    passage_ids: list[str] = Field(default_factory=list,max_length=32)
    public_keywords: research.research_queries.Keywords = Field(default_factory=list)


class Watchlist(Input):
    source_id: str
    csv: str = Field(max_length=3*1024*1024)
    complete: bool
    name: str | None = None
    base_snapshot_id: str | None = None


class TierPreference(Input):
    category: str = Field(min_length=1,max_length=80)
    tier: int = Field(ge=1,le=3)


class Listing(Input):
    ticker: str = Field(min_length=1,max_length=16)
    listing_exchange: str = Field(max_length=16)
    security_type: Literal["ADR","STK","ETF"]
    cik: str | None = Field(max_length=10)
    name: str = Field(max_length=1024)
    exchange_name: str = Field(max_length=1024)


class WatchIntent(Input):
    revision: int = Field(ge=0)
    intent: judgments.Intent


class Reuse(Input):
    source_job: str
    instrument_id: str
    question: str
    request_key: str


class Feedback(Input):
    outcome: Literal["useful","noise","duplicate","missed"]


def routes(path,private_portfolio):
    api = APIRouter(prefix="/api/v1")
    def use(fn,*args,**kwargs):
        with closing(db.connect(path)) as conn:
            return fn(conn,*args,**kwargs)

    @api.get("/monitor/events")
    def events(tier: Annotated[int | None,Query(ge=1,le=3)]=None,q: str="",before: int | None=None,story_id: str | None=None):
        with closing(db.connect(path)) as conn:
            rows = conn.execute("""SELECT rowid,event_id,version FROM event_versions WHERE (? IS NULL OR tier=?)
                            AND (? IS NULL OR rowid<?) AND (instr(lower(title),lower(?)) OR instr(lower(summary),lower(?)))
                            AND (? IS NULL OR json_extract(report,'$.story_id')=?)
                            ORDER BY rowid DESC LIMIT 100""",(tier,tier,before,before,q,q,story_id,story_id)).fetchall()
            return dict(items=[monitor_stream.edition(conn,r["event_id"],r["version"]) for r in rows],
                        next_before=rows[-1]["rowid"] if rows else None)

    @api.get("/monitor/health")
    def health():
        return use(monitor_stream.coverage)

    @api.get("/monitor/feed")
    def feed(kind: Literal["analysis","digest","catch_up"]="analysis", tier: Annotated[int | None,Query(ge=1,le=2)]=None,
             before: int | None=None, symbol: str=""):
        return use(workbench.feed,kind,tier,before,symbol)

    @api.get("/monitor/overview")
    def overview():
        return use(workbench.overview)

    @api.get("/monitor/reports")
    def reports(after: str="0"):
        return use(routing.inbox,after)

    @api.get("/monitor/reports/{report_id}")
    def report(report_id: str,offset: Annotated[int,Query(ge=0)]=0):
        with closing(db.connect(path)) as conn:
            item = routing.report(conn,report_id,offset)
            row = conn.execute("""SELECT f.outcome FROM analysis_reports r
                LEFT JOIN attention_feedback f ON f.report_id=r.id WHERE r.id=?
                AND r.kind IN ('analysis','digest','research_review','catch_up')""",(report_id,)).fetchone()
            if row:
                item["feedback"] = row[0]
            if verification := workbench.story_check(conn,item):
                item["current_check"] = verification
            return item

    @api.post("/monitor/reports/{report_id}/verify")
    def verify_report(report_id: str, extra: Annotated[str | None,Body(embed=True,max_length=128)]=None):
        return use(workbench.verify_story,report_id,extra)

    @api.post("/monitor/reports/{report_id}/feedback")
    def feedback(report_id: str, item: Feedback):
        return use(continuity.feedback, report_id, item.outcome)

    @api.get("/watchlists")
    def watchlists():
        with closing(db.connect(path)) as conn:
            lists = universe.watchlist(conn)
            plan, _ = monitor_stream.source_plan(conn)
            for group in lists["watchlists"]:
                for member in group["members"]:
                    member["source_ids"] = monitor_catalog.issuer_source_ids(member, plan.sources)
            symbols = {m["ticker"] for w in lists["watchlists"] for m in w["members"]}
            trades = [dict(r) for r in conn.execute("SELECT * FROM latest_trades") if r["symbol"] in symbols]
            return {**lists,"iex_trades":trades,"coverage":judgments.following(conn),"recent_signals":{
                k:v for k,v in workbench.watch_signals(conn).items() if k in symbols}}

    @api.get("/watchlists/{instrument_id}/judgment")
    def judgment(instrument_id: str):
        return use(judgments.company,instrument_id)

    @api.get("/watchlists/{instrument_id}/listings/{snapshot_id}")
    def listings(instrument_id: str, snapshot_id: str, q: Annotated[str, Query(max_length=80)]=""):
        return use(universe.listing_choices,instrument_id,snapshot_id,q)

    @api.post("/watchlists/{instrument_id}/listings/{snapshot_id}")
    def confirm_listing(instrument_id: str, snapshot_id: str, listing: Listing):
        return use(universe.confirm_listing,instrument_id,snapshot_id,listing.model_dump())

    @api.post("/watchlists/{instrument_id}/review")
    def review_statement(instrument_id: str, document_id: Annotated[str,Body(embed=True,max_length=128)]):
        return use(operating.investigate,instrument_id,document_id)

    @api.post("/watchlists/{instrument_id}/intent")
    def set_intent(instrument_id: str, item: WatchIntent):
        return use(judgments.set_intent,instrument_id,item.revision,item.intent.model_dump())

    @api.post("/watchlists")
    def import_watchlist(item: Watchlist):
        with closing(db.connect(path)) as conn, db.write(conn):
            if "base_snapshot_id" in item.model_fields_set:
                row = conn.execute("SELECT last_snapshot_id FROM watchlists WHERE id=?", (item.source_id,)).fetchone()
                if (row[0] if row else None) != item.base_snapshot_id:
                    raise ValueError("名单已更新，请刷新后再编辑。")
            return universe.import_snapshot(conn,item.csv.encode(),source_id=item.source_id,complete=item.complete,name=item.name)

    @api.get("/watchlists/snapshots/{snapshot_id}")
    def snapshot_rows(snapshot_id: str):
        with closing(db.connect(path)) as conn:
            row = conn.execute("SELECT projected FROM watchlist_snapshots WHERE id=?", (snapshot_id,)).fetchone()
            if row is None:
                raise ValueError("Unknown watchlist snapshot.")
            return json.loads(row[0])

    @api.post("/watchlists/{snapshot_id}/accept")
    def accept(snapshot_id: str):
        return use(universe.accept_candidate,snapshot_id)

    @api.get("/research")
    def cases():
        return use(research.list_cases)

    @api.get("/research/timeline")
    def timeline(instrument_id: str="", q: str=""):
        return use(workbench.timeline,instrument_id,q)

    @api.post("/research")
    def ask(item: Question):
        return use(research.ask,**item.model_dump())

    @api.get("/research/methods")
    def methods():
        return use(research.methods)

    @api.post("/research/reuse")
    def reuse(item: Reuse):
        return use(research.reuse_method,**item.model_dump())

    @api.get("/research/cases/{case_id}")
    def case(case_id: str):
        return use(research.case,case_id)

    @api.get("/research/evidence/{passage_id}")
    def passage(passage_id: str,cutoff: str | None=None):
        return use(evidence.passage,passage_id,cutoff=cutoff)

    @api.post("/research/events/{event_id}/{version}")
    def investigate(event_id: str,version: int):
        return use(monitor_stream.investigate,event_id,version)

    @api.get("/focus")
    def focus():
        return use(preferences.profile)

    @api.post("/focus")
    def update(changes: dict=Body(...)):
        return use(preferences.update_profile,changes)

    @api.post("/focus/tier")
    def set_tier(item: TierPreference):
        return use(preferences.set_tier,item.category,item.tier)

    @api.get("/memory")
    def notes(symbol: str="",q: str=""):
        return use(preferences.memory.search,symbol,q)

    @api.post("/memory")
    def add_note(item: Idea):
        return use(preferences.memory.record,item.text,item.symbol)

    private = [Depends(private_portfolio)]

    @api.post("/portfolio/xray",dependencies=private)
    def create(item: Positions):
        return use(portfolio_xray.create,**item.model_dump())

    @api.post("/portfolio/xray/{ref}",dependencies=private)
    def prepare(ref: str):
        return use(portfolio_xray.prepare,ref)

    @api.get("/portfolio/xray/{ref}",dependencies=private)
    def xray(ref: str):
        return use(portfolio_xray.read,ref)

    return api

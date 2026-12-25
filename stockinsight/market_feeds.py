"""Free-account market adapters. Checkpoint pagination and request times independently from publication."""

import http.client
import json
import math
import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from . import monitor_feeds as feeds
from .monitor_catalog import us_listing
from .agent_tasks import shift
from .db import instant, now

ALPACA = feeds.Source("alpaca_news","https://data.alpaca.markets/v1beta1/news","news",30,general=True)
FINNHUB = feeds.Source("finnhub_general","https://finnhub.io/api/v1/news","news",60,general=True)
MERGERS = feeds.Source("finnhub_mergers",FINNHUB.url,"news",120)
ET = ZoneInfo("America/New_York")


def alpaca_headers():
    key, secret = os.getenv("APCA_API_KEY_ID"), os.getenv("APCA_API_SECRET_KEY")
    return {"APCA-API-KEY-ID":key,"APCA-API-SECRET-KEY":secret} if key and secret else {}


def configured(listings=()):
    sources = {s.id:s for s, enabled in ((ALPACA,alpaca_headers()),(FINNHUB,os.getenv("FINNHUB_API_KEY"))) if enabled}
    if FINNHUB.id in sources:
        sources[MERGERS.id] = MERGERS
        for row in listings:
            if us_listing(row):
                source = company(row["ticker"])
                sources[source.id] = source
    return sources


def company(symbol):
    return feeds.Source("finnhub_company:"+symbol,"https://finnhub.io/api/v1/company-news","news",120,symbol=symbol)


def company_news(source,state,at):
    last = state.get("watermark") or state.get("last_success") or at
    start = datetime.fromisoformat(last).date()
    today = datetime.fromisoformat(at).date()
    first = max(start,today-timedelta(days=364))
    end = min(first+timedelta(days=1),today)
    params = {"symbol":source.symbol,"from":first.isoformat(),"to":end.isoformat()}
    raw = request(source.url,params,{"X-Finnhub-Token":os.environ["FINNHUB_API_KEY"]})
    rows = json.loads(raw)
    if not isinstance(rows,list):
        raise ValueError("Invalid company news response.")
    continuing = end<today
    watermark = instant(datetime.combine(end+timedelta(days=1),datetime.min.time(),UTC).isoformat()) if continuing else at
    return dict(raw=raw,status=200,items=[_article(r,False) for r in rows],received_at=now(),window_verified=True,
                watermark=watermark,cursor={"history":True} if continuing else None,
                gap="Free company-news history is limited to the trailing year." if first>start else None)


class SourceError(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"Market data HTTP {status}.")


def request(url, params, headers, *, json_body=None):
    target = urlsplit(url)
    con = http.client.HTTPSConnection(target.hostname,timeout=8)
    try:
        query = urlencode(params)
        path = target.path + ("?" + target.query if target.query else "")
        if query:
            path += ("&" if target.query else "?") + query
        headers = {"User-Agent":"StockInsight/2",**headers}
        if json_body is not None:
            con.request("POST", path, json.dumps(json_body), {**headers, "Content-Type":"application/json"})
        else:
            con.request("GET",path,headers=headers)
        response = con.getresponse()
        if response.status != 200:
            raise SourceError(response.status)
        raw = response.read(4_000_001)
        if len(raw)>4_000_000:
            raise ValueError("Market response exceeded size limit.")
        return raw
    finally:
        con.close()


def _article(row, alpaca):
    title = row["headline"]
    published = instant(row["created_at"]) if alpaca else instant(datetime.fromtimestamp(row["datetime"],UTC).isoformat())
    url = feeds._url(row["url"], None)
    if not url or not isinstance(title,str) or not title.strip() or row["id"] is None:
        raise ValueError("Incomplete news article.")
    symbols = row.get("symbols",[]) if alpaca else (row.get("related") or "").split(",")
    return dict(external_id=str(row["id"]),title=title,text=feeds._text(row.get("summary") or title) or title,
                published_at=published,updated_at=instant(row["updated_at"]) if alpaca else None,
                symbols=[s.strip().upper() for s in symbols if s.strip()],url=url)


def news(source,state,at):
    cursor = json.loads(state["cursor"]) if state.get("cursor") else {}
    watermark = state.get("watermark") or state.get("last_success")
    if source in (FINNHUB,MERGERS):
        category = "merger" if source==MERGERS else "general"
        raw = request(source.url,{"category":category},{"X-Finnhub-Token":os.environ["FINNHUB_API_KEY"]})
        rows = json.loads(raw)
        if not isinstance(rows,list):
            raise ValueError("Invalid market news response.")
        return dict(raw=raw,items=[_article(r,False) for r in rows],watermark=at,status=200,received_at=now())
    lag = int(os.getenv("STOCKINSIGHT_NEWS_DELAY_SECONDS") or state.get("provider_delay") or 0)
    end = cursor.get("end") or shift(at,-max(0,lag))
    start = cursor.get("start") or shift(watermark or end,-120)
    params = dict(start=start,end=end,limit=50,sort="asc")
    if cursor.get("token"):
        params["page_token"] = cursor["token"]
    if start>end:
        return dict(raw=b"{}",items=[],status=200,received_at=now(),watermark=watermark,provider_delay=lag)
    try:
        raw = request(source.url,params,alpaca_headers())
    except SourceError as exc:
        if exc.status!=403 or cursor.get("token") or lag or os.getenv("STOCKINSIGHT_NEWS_DELAY_SECONDS"):
            raise
        lag = 901
        end = shift(at,-lag)
        start = min(start,shift(end,-120))
        params.update(start=start,end=end)
        raw = request(source.url,params,alpaca_headers())
    body = json.loads(raw)
    if not isinstance(body["news"],list):
        raise ValueError("Invalid Alpaca news page.")
    token = body.get("next_page_token")
    if token and token == cursor.get("token"):
        raise ValueError("Repeated news page token.")
    following = dict(start=start,end=end,token=token) if token else None
    return dict(raw=raw,items=[_article(r,True) for r in body["news"]],status=200,received_at=now(),
                cursor=following,watermark=watermark if token else max(watermark or end,end),window_verified=True,provider_delay=lag)


def halt_history(source,state,at):
    start = state.get("watermark") or state["last_success"]
    first = datetime.fromisoformat(start).astimezone(ET).date()
    today = datetime.fromisoformat(at).astimezone(ET).date()
    # The current day feed includes today's earlier halts. Use one Nasdaq call per minute.
    if first >= today:
        return None
    oldest = today - timedelta(days=364)
    day = max(first,oldest)
    raw = request(source.url,{"haltdate":day.strftime("%m%d%Y")},{})
    next_day = datetime.combine(day+timedelta(days=1),datetime.min.time(),ET)
    return dict(raw=raw,status=200,received_at=now(),items=feeds.parse(source,raw),
                watermark=instant(next_day.isoformat()),window_verified=True,
                gap="Nasdaq historical retention exceeded." if first<oldest else None)


def latest_trades(db):
    from .universe import active_instruments
    symbols = sorted({r["ticker"] for r in active_instruments(db) if us_listing(r)})
    trades = []
    for pos in range(0,len(symbols),100):
        group = symbols[pos:pos+100]
        raw = request("https://data.alpaca.markets/v2/stocks/trades/latest",
                      {"symbols":",".join(group),"feed":"iex"},alpaca_headers())
        received = now()
        for symbol,trade in json.loads(raw)["trades"].items():
            price = trade["p"]
            if symbol not in group or type(price) not in (float,int) or not math.isfinite(price) or price<=0:
                raise ValueError("Invalid IEX trade.")
            trades.append((symbol,price,instant(trade["t"]),received))
    return trades


def save_trades(db,trades):
    db.executemany("""INSERT INTO latest_trades VALUES(?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET
                price=excluded.price,traded_at=excluded.traded_at,received_at=excluded.received_at
                WHERE excluded.traded_at>=latest_trades.traded_at""",trades)

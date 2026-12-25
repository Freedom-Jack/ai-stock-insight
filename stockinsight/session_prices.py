"""One private match against MarketParquet's public, unkeyed daily sample. Never sends symbols."""

from bisect import bisect_left
from collections import Counter
from datetime import datetime, time, timedelta
from decimal import Decimal, localcontext
from http.client import HTTPSConnection
from importlib.util import find_spec
from io import BytesIO
import json
import math
import os
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import evidence, monitor_catalog, universe
from .db import instant, now


KEY = "us_session_prices"
INFO = "https://marketparquet.com/guides/free-historical-stock-data"
SOURCE = monitor_catalog.Source(KEY, INFO, "daily_move", 86400,policy=monitor_catalog.REVIEW)
_BUCKET = "e658156947fdd29fed35633bcb898127.r2.cloudflarestorage.com"
_COLUMNS = ["date","symbol","asset_type","open","high","low","close","volume"]
_CLASS = {"ETF":"ETF","STK":"Stock","ADR":"Stock"}
_ET = ZoneInfo("America/New_York")
_BOUND = 3_000_000
# Installed packages are a process-level property. Probing every listing in
# both polling lanes is expensive on Windows, especially while holding a write lock.
_HAS_ARROW = find_spec("pyarrow") is not None


def enabled():
    return os.getenv("STOCKINSIGHT_DAILY_PRICES")!="0" and _HAS_ARROW


def eligible(row):
    return (monitor_catalog.us_listing(row) and row.get("security_type") in _CLASS and
            not row.get("identity_conflict"))


def _binding(row):
    return json.dumps([row.get(k) for k in ("ticker","security_type","listing_exchange","currency","cik","conid")])


def recheck(conn,stamp):
    """Re-read only broad files after partial publication. The poll log survives restarts."""
    from .agent_tasks import shift
    state = conn.execute("""SELECT last_success,watermark,coverage FROM feed_state WHERE source_id=?
        AND active AND failures=0 AND lease IS NULL AND coverage IN ('ok','partial')
        AND watermark IS NOT NULL AND last_success IS NOT NULL AND next_due>?""",(KEY,stamp)).fetchone()
    if not state:
        return
    last,close,status = state
    if status=="ok" and not conn.execute("""SELECT 1 FROM session_prices p WHERE trading_day=?
        AND json_extract(data,'$.status')='ready' AND json_extract(data,'$.limited')
        AND NOT EXISTS (SELECT 1 FROM session_prices n WHERE n.instrument_id=p.instrument_id
            AND n.trading_day=p.trading_day AND n.binding=p.binding AND n.received_at>p.received_at)
        LIMIT 1""",(close[:10],)).fetchone():
        return
    count = conn.execute("""SELECT count(*) FROM feed_checks WHERE source_id=?
        AND finished_at>=? AND result IN ('ok','partial')""",(KEY,close)).fetchone()[0]
    intervals = (90*60,4*3600,9*3600)
    if 1<=count<=len(intervals):
        retry = max(stamp,shift(last,intervals[count-1]))
        conn.execute("UPDATE feed_state SET next_due=? WHERE source_id=? AND next_due>?",(retry,KEY,retry))


def check_additions(conn,stamp,listings):
    """Coalesce new bindings into the usual broad-market request, including after a restart."""
    row = conn.execute("""SELECT watermark,last_success,next_due FROM feed_state WHERE source_id=? AND active
        AND coverage IN ('ok','partial') AND failures=0 AND lease IS NULL AND last_success IS NOT NULL
        AND next_due>? AND EXISTS (SELECT 1 FROM watchlists w JOIN watchlist_snapshots s
            ON w.active_snapshot_id=s.id AND s.accepted_at>feed_state.last_success)""",(KEY,stamp)).fetchone()
    if not row or not row["watermark"]:
        return
    from .agent_tasks import shift
    if row["last_success"]>shift(stamp,-300):
        return
    day = row["watermark"][:10]
    known = {(r[0],r[1]) for r in conn.execute(
        "SELECT instrument_id,binding FROM session_prices WHERE trading_day=?",(day,))}
    if any(eligible(r) and (r["id"],_binding(r)) not in known for r in listings):
        conn.execute("UPDATE feed_state SET next_due=? WHERE source_id=?",(stamp,KEY))


def window(stamp):
    """Choose an overnight file only after 05:15 ET on the day following the exchange session."""
    import exchange_calendars as calendars

    local = datetime.fromisoformat(stamp).astimezone(_ET)
    today = local.date()
    market = calendars.get_calendar("XNYS",start=today-timedelta(days=30),end=today+timedelta(days=20))
    def expected(day):
        return datetime.combine(day+timedelta(days=1),time(5,15),_ET)
    days = list(market.sessions.date)
    i = next(i for i,d in enumerate(days) if expected(d)>local)
    if i<2 or (today-days[i-2]).days>6:
        raise ValueError("Adjacent sessions unavailable in the public window.")
    return days[i-2:i],instant(market.session_close(days[i-1]).isoformat()),instant(expected(days[i]).isoformat())


def _url(kind,day):
    return f"https://marketparquet.com/api/data/download/{kind.lower()}_daily/{day}.parquet"


def _download(kind,day):
    url = urlsplit(_url(kind,day))
    for step in range(2):
        conn = HTTPSConnection(url.netloc,timeout=10)
        try:
            conn.request("GET",url.path+("?"+url.query if url.query else ""),
                         headers={"User-Agent":"StockInsight-Research/1.0","Accept":"application/octet-stream"})
            response = conn.getresponse()
            if step==0 and response.status in (302,307):
                url = urlsplit(response.getheader("Location",""))
                expected = f"/backtest-data/by_date/{kind.lower()}_daily/{day.year}/{day}.parquet"
                if url.scheme!="https" or url.netloc!=_BUCKET or url.path!=expected or url.fragment:
                    raise ValueError("Unexpected daily sample location.")
                continue
            if response.status!=200:
                raise ValueError(f"Daily sample HTTP {response.status}.")
            return response.read(_BOUND+1)
        finally:
            conn.close()
    raise ValueError("Unexpected download redirect.")


def _parse(raw,kind,day):
    import pyarrow.parquet as pq

    if not 12<len(raw)<=_BOUND or raw[:4]!=b"PAR1" or raw[-4:]!=b"PAR1":
        raise ValueError("Invalid public sample.")
    file = pq.ParquetFile(BytesIO(raw),thrift_string_size_limit=200_000,thrift_container_size_limit=20_000,
                          arrow_extensions_enabled=False)
    meta = file.metadata
    if (file.schema.names!=_COLUMNS or not 200<=meta.num_rows<=30000 or not 1<=meta.num_row_groups<=100
            or sum(meta.row_group(i).total_byte_size for i in range(meta.num_row_groups))>16_000_000
            or any(file.schema.column(i).max_repetition_level for i in range(meta.num_columns))):
        raise ValueError("Unexpected market schema or size.")
    records = file.read(use_threads=False).to_pylist()
    if any(r["date"]!=day or r["asset_type"]!=kind or not isinstance(r["symbol"],str) for r in records):
        raise ValueError("Wrong session or instrument class.")
    counts = Counter(r["symbol"] for r in records)
    data = {}
    for i,r in enumerate(records):
        symbol,price = r["symbol"],r["close"]
        if (counts[symbol]!=1 or any(type(r[k]) not in (float,int) or not math.isfinite(r[k]) or r[k]<=0
                                     for k in _COLUMNS[3:]) or not r["low"]<=price<=r["high"]):
            continue
        data[symbol] = (Decimal(str(price)),i)
    if len(data)<200:
        raise ValueError("Insufficient usable prices.")
    return data


def _change(current,previous):
    return (current-previous)*100/previous


def _comparisons(pair,benchmark):
    """Rank absolute gaps to SPY in the same file class. No inference about causality or trading."""
    a,b = pair
    diff = {s:_change(b[s][0],a[s][0]) for s in a.keys() & b.keys()}
    size_stable = len(diff)*5>=4*max(len(a),len(b))
    ranked = sorted(abs(pct-benchmark) for s,pct in diff.items() if a[s][0]>=5 and b[s][0]>=5)
    for s,pct in diff.items():
        excess = pct-benchmark
        rank = None
        if size_stable and len(ranked)>=200 and min(a[s][0],b[s][0])>=5:
            rank = len(ranked)-bisect_left(ranked,abs(excess))
        flag = (rank is not None and rank*100<=len(ranked) and abs(pct)>=3 and abs(excess)>=3)
        yield s,dict(close=str(b[s][0]),previous_close=str(a[s][0]),change_pct=f"{pct:.4f}",
                     benchmark_pct=f"{benchmark:.4f}",excess_pp=f"{excess:.4f}",
                     rank=rank,peers=len(ranked),unusual=flag,check_adjustment=abs(pct)>=50,
                     limited=not size_stable,paired=len(diff),before_count=len(a),after_count=len(b))


def fetch(conn):
    stamp = now()
    days,close_at,due = window(stamp)
    # The same four requests regardless of which securities are followed.
    files = {}
    try:
        for kind in ("ETF","Stock"):
            for day in days:
                raw = _download(kind,day)
                files[kind,day] = (_parse(raw,kind,day),evidence.SourceBody(raw),now())
    except (ValueError,TypeError,IndexError,KeyError,OverflowError,OSError) as exc:
        raise ValueError("Daily public sample unavailable.") from exc
    if not all("SPY" in files["ETF",day][0] for day in days):
        raise ValueError("Missing market comparator.")
    values = {}
    with localcontext() as ctx:
        ctx.prec = 36
        benchmark = _change(*(files["ETF",d][0]["SPY"][0] for d in reversed(days)))
        for kind in ("ETF","Stock"):
            values[kind] = dict(_comparisons([files[kind,d][0] for d in days],benchmark))
    return dict(days=days,close_at=close_at,due=due,values=values,files=files,received_at=now())


def _cite(conn,packet,kind,symbol,subject=None):
    refs = []
    for d in packet["days"]:
        records,doc,received = packet["files"][kind,d]
        price,index = records[symbol]
        result = evidence.capture(conn,source_url=_url(kind,d),title=f"{symbol} · {d} · MarketParquet",
               raw=doc,origin=KEY,received_at=received,instrument_id=subject,
               passages=[dict(locator=f"row[{index}] · {symbol} · close",
                         text=f"{d} | {symbol} | {kind} | close={price}")])
        refs.extend(result["passage_ids"])
    return refs


def _refer(conn,packet,row,data):
    from . import monitor_stream

    day,seen = str(packet["days"][1]),packet["received_at"]
    symbol = row["ticker"]
    token = f"{day}/{symbol}"
    item = dict(external_id=token,title=f"{symbol} · {day} 收盘偏离大盘",
        text=(f"{symbol} 收盘变化 {data['change_pct']}%，SPY {data['benchmark_pct']}%，"
              f"相差 {data['excess_pp']} 个百分点。同类绝对差排名 {data['rank']}/{data['peers']}。"
              "隔夜取得的拆股调整价格，不含股息。先检查除息、拆并股、基准适用性和同期原件。"
              "价格不能直接解释原因。"),symbols=[symbol],occurred_at=packet["close_at"])
    if not monitor_stream.record(conn,SOURCE,item,json.dumps(data,sort_keys=True).encode(),seen,[row]):
        return 0
    edition = conn.execute("""SELECT event_id,version FROM event_versions WHERE source_id=?
                       AND external_id=? ORDER BY version DESC LIMIT 1""",(KEY,token)).fetchone()
    for pid in set(data["inputs"]):
        digest = conn.execute("""SELECT d.version_hash FROM documents d JOIN passages p ON p.document_id=d.id
                                 WHERE p.id=?""",(pid,)).fetchone()[0]
        conn.execute("INSERT INTO event_evidence VALUES(?,?,?,?,?,?)",(*edition,pid,KEY+"/close",pid,digest))
    return 1


def save(conn,packet):
    from . import splits
    previous,current = map(str,packet["days"])
    count = missing = 0
    ref = _cite(conn,packet,"ETF","SPY")
    for row in universe.active_instruments(conn):
        if not eligible(row):
            continue
        kind,symbol = _CLASS[row["security_type"]],row["ticker"]
        binding = _binding(row)
        value = packet["values"][kind].get(symbol)
        ready = conn.execute("""SELECT data FROM session_prices WHERE instrument_id=? AND binding=?
                AND trading_day=? AND json_extract(data,'$.status')='ready'
                ORDER BY received_at DESC LIMIT 1""",(row["id"],binding,current)).fetchone()
        if ready:
            former = json.loads(ready[0])
            # The old edition stays available at its actual cutoff. Do not
            # silently substitute a later price or benchmark for a prior close.
            if (not former.get("limited") or not value or value["limited"] or
                    any(Decimal(former[k])!=Decimal(value[k]) for k in ("close","previous_close","benchmark_pct"))):
                continue
        if not value:
            data = {"status":"missing","reason":"相邻两个交易日缺少可核对的收盘价。"}
            missing += 1
        else:
            data = dict(value,status="ready",previous_day=previous,close_at=packet["close_at"],
                        inputs=_cite(conn,packet,kind,symbol,row["id"])+ref)
        prior = conn.execute("""SELECT received_at,data FROM session_prices WHERE instrument_id=? AND binding=?
                        AND trading_day=? AND received_at<=? AND json_extract(data,'$.status')='ready'
                        ORDER BY received_at LIMIT 1""",(row["id"],binding,previous,packet["received_at"])).fetchone()
        splits.guard(conn,row,binding,previous,current,packet["received_at"],data,prior)
        if value and data["status"]=="adjustment_check":
            missing += 1
        changed = conn.execute("INSERT OR IGNORE INTO session_prices VALUES(?,?,?,?,?)",
                               (row["id"],current,packet["received_at"],binding,json.dumps(data,ensure_ascii=False))).rowcount
        if changed and prior and data.get("unusual"):
            count += _refer(conn,packet,row,data)
    return count,missing


def read(conn,row,stamp,health):
    if not eligible(row):
        return {}
    state = health.get(KEY)
    if not state:
        return dict(status="disabled",reason="尚未启用全市场收盘数据。")
    pair = conn.execute("""SELECT * FROM session_prices WHERE instrument_id=? AND binding=? AND received_at<=?
                      ORDER BY trading_day DESC,received_at DESC LIMIT 1""",(row["id"],_binding(row),stamp)).fetchone()
    if not pair:
        return dict(status="waiting",reason="等待下一次收盘核对。")
    info = json.loads(pair["data"])
    if (state["coverage"] not in ("ok","partial") or state["overdue"] or
            state["watermark"] and state["watermark"][:10]>pair["trading_day"]):
        info.update(status="stale",reason="采集逾期或中断，当前仅作历史参考。")
    return dict(**info,day=pair["trading_day"],received_at=pair["received_at"],source_url=INFO)

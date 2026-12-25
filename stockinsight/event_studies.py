"""Post-release research in exchange sessions. Reconstructed inputs never count as live predictions."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
import hashlib
from itertools import product
import json
from random import Random
import re
from statistics import median
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator

from . import agent_tasks, evidence, monitor_feeds, research_harness as harness, universe
from .db import instant, now, write


ET = ZoneInfo("America/New_York")
MARKET = "https://github.com/Johnbrick123/sp500-data/releases/download/data/prices.parquet"
BASIS = "Zacks reported EPS USD/share"
COST_BPS = 10
CALCULATOR = "delayed_entry.v1"


class Extract(harness.Strict):
    day: str
    url: str = Field(max_length=512)
    quote: str = Field(min_length=5,max_length=250)
    value: str

    @model_validator(mode="after")
    def quoted_value(self):
        url = urlsplit(self.url)
        if (url.scheme!="https" or url.netloc!="www.zacks.com" or url.query or url.fragment or
                not re.fullmatch(r"/stock/news/\d+/[a-z0-9-]+",url.path)):
            raise ValueError("Choose a dated Zacks article for the specified EPS basis.")
        if date.fromisoformat(self.day).isoformat()!=self.day:
            raise ValueError("An exact publication day is required.")
        if not re.fullmatch(r"-?\d{1,5}\.\d{1,4}",self.value):
            raise ValueError("Use the exact published EPS precision.")
        sign = "-" if self.value.startswith("-") else ""
        token = re.escape(sign+"$"+self.value.removeprefix("-"))
        if not re.search(r"(?<![0-9.\-(])"+token+r"(?![\d.]|,\d)",self.quote) or self.quote.count("$")!=1:
            raise ValueError("Cite one unambiguous signed EPS amount within the excerpt.")
        return self


class Event(harness.Strict):
    ticker: str = Field(pattern=r"^[A-Z][A-Z0-9.\-]{0,15}$")
    date: str
    estimate: Extract | None = None
    actual: Extract | None = None

    @model_validator(mode="after")
    def align(self):
        day = date.fromisoformat(self.date)
        if self.estimate and not 5<=(day-date.fromisoformat(self.estimate.day)).days<=9:
            raise ValueError("The forecast must precede the event by 5–9 calendar days.")
        if self.actual and self.actual.day!=self.date:
            raise ValueError("Choose the event-day report in the same EPS basis.")
        return self


def _sessions(start,end):
    import exchange_calendars as calendars
    cal = calendars.get_calendar("XNYS",start=start-timedelta(days=14),end=end+timedelta(days=40))
    return {s.date().isoformat():instant(cal.session_close(s).isoformat()) for s in cal.sessions}


def _release_universe(conn,tickers,start,end,cutoff):
    """Build the denominator from complete, previously archived recent submissions, never a list of winners."""
    issuers = {}
    for s in universe.active_instruments(conn):
        if s["ticker"] in tickers and s.get("cik"):
            if issuers.setdefault(s["ticker"],s["cik"])!=s["cik"]:
                raise ValueError("Ambiguous issuer. Check the ticker.")
    if not tickers or not 1<=len(tickers)<=10 or set(issuers)!=set(tickers):
        raise ValueError("Choose up to ten watchlisted issuers with a verified CIK.")
    source_index,rows = {},[]
    for ticker,cik in issuers.items():
        source = monitor_feeds.source_for_issuer(cik)
        record = conn.execute("""SELECT id,version_hash,received_at,source_url FROM documents
            WHERE origin=? AND issuer_cik=? AND retention='full' AND received_at<=?
            ORDER BY received_at DESC,seq DESC LIMIT 1""",(source.id,cik,cutoff)).fetchone()
        if not record or record["source_url"]!=source.url:
            raise ValueError("No retained SEC submissions index for the requested issuer.")
        raw = evidence.original(conn,record["version_hash"])
        history = json.loads(raw)["filings"]["recent"]
        if min(history["filingDate"])>=start or datetime.fromisoformat(record["received_at"]).astimezone(ET).date().isoformat()<=end:
            raise ValueError("The available recent submissions index cannot cover that full period.")
        source_index[ticker] = dict(record)
        for r in monitor_feeds.filing_rows(source,raw,forms={"8-K"}):
            if r["form"]!="8-K" or "2.02" not in [s.strip() for s in (r.get("items") or "").split(",")]:
                continue
            if not r["published_at"]:
                if start<=r["occurred_at"]<=end:
                    raise ValueError("An earnings index entry is missing its acceptance time.")
                continue
            day = datetime.fromisoformat(r["published_at"]).astimezone(ET).date().isoformat()
            if start<=day<=end and r["published_at"]<=cutoff:
                rows.append(dict(ticker=ticker,cik=cik,day=day,accepted_at=r["published_at"],
                                 accession=r["external_id"],url=r["url"]))
    if not 1<=len(rows)<=120:
        raise ValueError("Choose a window of 1–120 results filings.")
    return sorted(rows,key=lambda r:(r["day"],r["ticker"],r["accession"])),source_index


def _bars(path,checksum,tickers,days):
    """Read only the required rows from the operator's public archive, without sending a ticker list."""
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise ValueError("Install the history extra before importing a Parquet snapshot.") from None
    results = {ticker:{} for ticker in tickers}
    with path.open("rb") as file:
        if hashlib.file_digest(file,"sha256").hexdigest()!=checksum:
            raise ValueError("Market data does not match the released digest.")
        file.seek(0)
        table = pq.read_table(file,columns=["ticker","date","open","close","volume","dividends","stock_splits","source"],
                              filters=[("ticker","in",sorted(tickers)),("date",">=",datetime.fromisoformat(min(days))),
                                       ("date","<=",datetime.fromisoformat(max(days)))],use_threads=False)
        for row in table.to_pylist():
            ticker = row["ticker"]
            day = row["date"].date().isoformat()
            if day not in days:
                continue
            if day in results[ticker]:
                raise ValueError("Multiple prices for one session.")
            try:
                values = {k:evidence._number(str(row[k])) for k in ("open","close","dividends","volume","stock_splits")}
            except ValueError:
                continue
            if (values["stock_splits"]!=0 or values["volume"]<=0 or values["open"]<=0 or values["close"]<=0
                    or values["dividends"]<0 or row["source"]!="yahoo"):
                continue
            results[ticker][day] = {k:str(v) for k,v in values.items()}
    return results


def capture_panel(conn,archive,checksum,tickers,start,end,excerpts):
    """Import operator-checked excerpts, each with its own date and link, and an explicit market projection."""
    cutoff = now()
    start_day,end_day = date.fromisoformat(start),date.fromisoformat(end)
    if not 0<=(end_day-start_day).days<=366*5 or end>=cutoff[:10]:
        raise ValueError("Use a completed historical window of up to five years.")
    rows,index = _release_universe(conn,tickers,start,end,cutoff)
    checks = {}
    for values in excerpts:
        pair = Event.model_validate(values)
        key = (pair.ticker,pair.date)
        if key in checks:
            raise ValueError("Duplicate earnings annotation.")
        checks[key] = pair.model_dump(exclude_none=True)
    calendar = _sessions(start_day,end_day)
    days = list(calendar)
    needed = set()
    for r in rows:
        day = r["day"]
        r.update(checks.pop((r["ticker"],day),{}))
        if day in calendar:
            i = days.index(day)
            needed.update(d for d in days[i:i+12] if calendar[d]<=cutoff)
    if checks:
        raise ValueError("An earnings annotation has no matching SEC results filing.")
    if not needed:
        raise ValueError("No eligible completed sessions.")
    prices = _bars(archive,checksum,set(tickers)|{"SPY"},needed)
    panel = dict(format="reconstructed_earnings.v1",basis=BASIS,from_day=start,to_day=end,
                 calendar=calendar,filings=rows,indices=index,
                 market_url=MARKET,market_sha256=checksum,through=cutoff,prices=prices)
    with write(conn):
        return _capture(conn,panel)


def _capture(conn,panel):
    rows,index = panel["filings"],panel["indices"]
    raw = agent_tasks.encoded(panel).encode()
    label = " · ".join(sorted(index))+f" · {panel['from_day']} – {panel['to_day']}"
    subject = rows[0]["cik"] if len(index)==1 else None
    return evidence.capture(conn,issuer_cik=subject,origin="earnings_panel",title="历史业绩与行情切片 · "+label,
            source_url=MARKET,raw=raw,retention="full",passages=[
                dict(locator="filings",text=f"{label}。SEC 8-K Item 2.02 共 {len(rows)} 件。"
                     "日期取美东受理时点。Zacks 预期和当日每股收益来自逐项核对的公开摘录。"
                     "本地派生数据按原始行情文件 SHA-256 与各期来源定位，仅作历史重建。"),
                *[dict(locator="filings/"+r["accession"],text=agent_tasks.encoded(r)) for r in rows]])


def company_panel(conn,source,ticker,cik):
    """Subset checked inputs only. Keep the complete frozen window, including missed events."""
    source_run = json.loads(source["result"])["study_id"]
    saved = conn.execute("""SELECT c.inputs FROM study_calculations c WHERE c.job_id=? AND c.id=?""",
                          (source["id"],source_run)).fetchone()
    if not saved:
        raise ValueError("Original calculation unavailable.")
    ref = json.loads(saved[0])["panel"]
    original = evidence.passage(conn,ref,cutoff=source["cutoff"])
    if original["origin"]!="earnings_panel" or original["locator"]!="filings" or original["retention"]!="full":
        raise ValueError("No original earnings panel.")
    data = json.loads(evidence.original(conn,original["version_hash"]))
    if data["format"]!="reconstructed_earnings.v1" or data["through"]>source["cutoff"]:
        raise ValueError("Incompatible earnings panel.")
    rows = [r for r in data["filings"] if r["ticker"]==ticker]
    if not rows or ticker not in data["indices"] or any(r["cik"]!=cik for r in rows):
        return []
    if original["issuer_cik"]==cik and len(data["indices"])==1:
        return [ref]
    days,needed = sorted(data["calendar"]),set()
    for row in rows:
        if row["day"] in data["calendar"]:
            i = days.index(row["day"])
            needed.update(days[i:i+12])
    prices = {key:{d:price for d,price in data["prices"][key].items() if d in needed} for key in (ticker,"SPY")}
    scoped = {k:data[k] for k in ("format","basis","from_day","to_day","calendar","market_url","market_sha256","through")}
    scoped.update(filings=rows,indices={ticker:data["indices"][ticker]},prices=prices,
                  source_sha256=original["version_hash"])
    return _capture(conn,scoped)["passage_ids"][:1]


def _pct(value):
    return format((100*value).quantize(Decimal("0.0001")),"f")


def _returns(marks,entry,fee):
    """Cash is flat until the open. Reinvest distributions held over the ex-date at that close."""
    gross = marks[-1]["close"]/marks[entry]["open"]
    for bar in marks[entry+1:]:
        gross *= 1+bar["dividends"]/bar["close"]
    return gross*(1-fee)/(1+fee)-1


def _observation(row,days,calendar,prices,cutoff):
    d = row["day"]
    if d not in calendar or row["accepted_at"]<=calendar[d]:
        return dict(status="not_after_close")
    dates = days[days.index(d):][:12]  # announcement day, D, D+1, ..., D+10
    if len(dates)<12:
        return dict(status="not_mature")
    timing = dict(reaction=dates[1],early=dates[2],late=dates[4],exit=dates[11])
    if "estimate" not in row or "actual" not in row:
        return dict(**timing,status="eps_gap")
    pair = Event.model_validate({k:row[k] for k in ("ticker","date","estimate","actual")})
    if pair.date!=d:
        raise ValueError("EPS and results filing are not from the same day.")
    timing["lead_days"] = (date.fromisoformat(d)-date.fromisoformat(pair.estimate.day)).days
    timing["beat"] = Decimal(pair.actual.value)>Decimal(pair.estimate.value)
    if calendar[dates[-1]]>cutoff:
        return dict(**timing,status="not_mature")
    try:
        def series(symbol):
            return [{k:Decimal(prices[symbol][day][k]) for k in ("open","close","dividends")} for day in dates]
        asset,benchmark = series(row["ticker"]),series("SPY")
    except KeyError:
        return dict(**timing,status="price_gap")
    timing["reaction_pct"] = _pct(asset[1]["close"]/asset[0]["close"]-1)
    if not timing["beat"]:
        return dict(**timing,status="not_beat")
    if asset[1]["close"]>=asset[0]["close"]:
        return dict(**timing,status="not_down")
    fee = Decimal(COST_BPS)/10000
    fast,late,market_fast,market_late = (_returns(series_,entry,fee) for series_ in (asset,benchmark) for entry in (2,4))
    return dict(**timing,status="observed",_exact=(fast,late,late-fast,(late-fast)-(market_late-market_fast)),
                early_pct=_pct(fast),late_pct=_pct(late),
                early_market_pct=_pct(market_fast),late_market_pct=_pct(market_late),
                advantage_pp=_pct(late-fast),relative_pp=_pct((late-fast)-(market_late-market_fast)))


def _summary(values):
    if not values:
        return {"n":0}
    early,late,change,relative = zip(*(v["_exact"] for v in values))
    def mean(rows):
        return _pct(sum(rows,Decimal(0))/len(rows))
    return dict(n=len(change),wins=sum(x>0 for x in change),relative_wins=sum(x>0 for x in relative),
                early_positive=sum(x>0 for x in early),late_positive=sum(x>0 for x in late),
                early_mean_pct=mean(early),late_mean_pct=mean(late),
                mean_pp=mean(change),median_pp=_pct(median(change)),relative_mean_pp=mean(relative),
                worst_pp=_pct(min(change)),best_pp=_pct(max(change)))


def _uncertainty(values):
    """Calendar-quarter block bootstrap of the conditional difference. Exploratory only."""
    groups = defaultdict(list)
    for v in values:
        d = date.fromisoformat(v["day"])
        groups[d.year,(d.month-1)//3].append(v["_exact"][3])
    blocks = [(sum(rows),len(rows)) for rows in groups.values()]
    n = len(blocks)
    if n<4:
        return dict(quarters=n,range_pp=None)
    rng = Random(251226)
    draws = (product(blocks,repeat=n) if n<=6 else (rng.choices(blocks,k=n) for _ in range(10000)))
    results = sorted(sum(t for t,_ in sample)/sum(c for _,c in sample) for sample in draws)
    lo,hi = (_pct(results[(len(results)*p-1)//1000]) for p in (25,975))
    return dict(quarters=n,draws=len(results),range_pp=[lo,hi],basis="按有入选事件的自然季度整体重抽，相对 SPY 差值的 2.5% 和 97.5% 分位点。小样本敏感性检查。")


def evaluate(conn,job,spec,read):
    p = read(spec.panel)
    if p["origin"]!="earnings_panel" or p["retention"]!="full" or p["locator"]!="filings":
        raise ValueError("Use the denominator of a frozen, checked earnings history panel.")
    data = json.loads(evidence.original(conn,p["version_hash"]))
    if data["format"]!="reconstructed_earnings.v1" or data["through"]>job["cutoff"]:
        raise ValueError("The study panel is unavailable at this cutoff.")
    if job["issuer_cik"] and (len(data["indices"])!=1 or any(
            r["cik"]!=job["issuer_cik"] or r["ticker"] not in data["indices"] for r in data["filings"])):
        raise ValueError("A scoped panel must contain that issuer alone.")
    # The archived session closes, including holidays and early closes, are part of
    # the sample. Rebuilds of exchange_calendars must not change a historical run.
    sessions = data["calendar"]
    with localcontext() as ctx:
        ctx.prec = 40
        rows = [r|_observation(r,sorted(sessions),sessions,data["prices"],data["through"]) for r in data["filings"]]
        eligible = [r for r in rows if r["status"]=="observed"]
        result = dict(mode="historical_reconstruction",basis=data["basis"],benchmark="SPY",cost_per_side_bps=COST_BPS,
                    rule="盘后 8-K 2.02，EPS 高于事前约一周预期且 D 日收跌。D+1 或 D+3 开盘进入，D+10 收盘退出。",
                    sample=dict(eligible=len(rows),observed=len(eligible),denominator_passage_id=p["id"]),
                    counts=dict(Counter(r["status"] for r in rows)),summary=_summary(eligible),events=rows,
                    uncertainty=_uncertainty(eligible),
                    by_ticker={t:_summary([r for r in eligible if r["ticker"]==t]) for t in sorted(data["indices"])},
                    strict_week=_summary([r for r in eligible if r["lead_days"]==7]),
                    market_sha256=data["market_sha256"],indices=data["indices"],
                    from_day=data["from_day"],to_day=data["to_day"],source_sha256=data.get("source_sha256"),
                    warning="事后选取公司与回补资料。受理时间代理发布时间，开收盘均为历史参考价。未分离指引、盘后交易、冲击成本与其他消息。不能推断未来表现。")
        for r in eligible:
            del r["_exact"]
        return result

"""Small, filing-triggered comparisons. No model or score, no cross-issuer query."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
import gzip
import io
import json
import os
import re
import zlib
from http.client import HTTPException

from . import agent_tasks as tasks, evidence, external_tools, inline_xbrl, universe, watch_sources
from .db import now, write
from .evidence import _number


# Each pair must occur in the same submission, under the very same tag and unit.
_TAGS = {
    "us-gaap":{
        "revenue":("Revenues","RevenueFromContractWithCustomerExcludingAssessedTax",
                   "SalesRevenueNet","RevenueFromContractWithCustomerIncludingAssessedTax"),
        "operating_income":("OperatingIncomeLoss",),
        "net_income":("NetIncomeLoss",),
    },
    "ifrs-full":{
        "revenue":("Revenue","RevenueFromContractsWithCustomers"),
        "operating_income":("ProfitLossFromOperatingActivities",),
        "net_income":("ProfitLoss",),
    },
}
_DURATION = {"10-Q":(80,100),"10-K":(350,378),"20-F":(350,378),"40-F":(350,378)}
_LABEL = {"revenue":"收入","operating_income":"营业利润","net_income":"净利润",
          "gross_profit":"毛利","research_expense":"研发费用","cash_flow":"经营活动现金流量净额",
          "ppe":"购建固定资产的现金支出","period_revenue":"同期收入","period_income":"同期净利润",
          "period_operating":"同期营业利润","period_rd":"同期研发费用"}
_REVENUE = {"Revenues":"总收入","Revenue":"收入","SalesRevenueNet":"销售净额",
            "RevenueFromContractsWithCustomers":"客户合同收入",
            "RevenueFromContractWithCustomerExcludingAssessedTax":"客户合同收入（不含代收税）",
            "RevenueFromContractWithCustomerIncludingAssessedTax":"客户合同收入（含代收税）"}
_LIMIT = 25_000_000


def anchor(conn,cik,stamp):
    """Recognize only the submission projection emitted by monitor_feeds.filing_rows."""
    hit = conn.execute("""SELECT e.event_id,e.version,e.external_id AS accession,e.url,e.published_at,
              substr(e.title,1,instr(e.title,' · ')-1) AS form,e.occurred_at AS filed
        FROM event_versions e WHERE e.source_id=? AND e.kind='filing' AND e.received_at<=? AND e.published_at<=?
        AND substr(e.title,1,instr(e.title,' · ')-1) IN
        ('10-Q','10-Q/A','10-K','10-K/A','20-F','20-F/A','40-F','40-F/A')
        ORDER BY e.published_at DESC,e.version DESC LIMIT 1""",("sec:"+cik,stamp,stamp)).fetchone()
    return dict(hit,issuer_cik=cik) if hit else None


def _ending(conn,filing):
    row = conn.execute("""SELECT d.version_hash FROM event_evidence a JOIN passages p ON a.passage_id=p.id
              JOIN documents d ON d.id=p.document_id WHERE a.event_id=:event_id AND a.version=:version
              AND d.issuer_cik=:issuer_cik AND d.origin='sec:'||:issuer_cik AND d.retention='full'
              ORDER BY d.seq LIMIT 1""",filing).fetchone()
    if not row:
        raise ValueError("Missing submission index.")
    raw = json.loads(evidence.original(conn,row[0]))
    recent = raw["filings"]["recent"]
    i = recent["accessionNumber"].index(filing["accession"])
    if (str(raw["cik"]).zfill(10)!=filing["issuer_cik"] or recent["form"][i]!=filing["form"] or
            recent["filingDate"][i]!=filing["filed"]):
        raise ValueError("Wrong filing index.")
    if filing.get("inline"):
        primary = recent["primaryDocument"][i]
        folder = str(int(filing["issuer_cik"]))+"/"+filing["accession"].replace("-","")
        if (not re.fullmatch(r"[\w.-]+\.html?",primary,re.I)
                or filing["url"]!=f"https://www.sec.gov/Archives/edgar/data/{folder}/{primary}"):
            raise ValueError("Unexpected primary filing path.")
    end = date.fromisoformat(recent["reportDate"][i])
    if end > date.fromisoformat(filing["filed"]):
        raise ValueError("Unconfirmed fiscal period.")
    return end


def _pair(rows,filing,end,*,bounds=None):
    lo,hi = bounds or _DURATION[filing["form"].removesuffix("/A")]
    values = {}
    for index,item in enumerate(rows):
        if (item.get("accn")!=filing["accession"] or item.get("form")!=filing["form"]
                or item.get("filed")!=filing["filed"] or not item.get("start")):
            continue
        start,finish = (date.fromisoformat(item[k]) for k in ("start","end"))
        length = (finish-start).days+1
        if not lo<=length<=hi or (finish!=end and not 357<=(end-finish).days<=373):
            continue
        n = item["val"]
        if type(n) not in (Decimal,int):
            raise ValueError("Invalid XBRL amount.")
        v = evidence._number(str(n))
        if finish in values and values[finish][:2]!=(start,v):
            return None
        values[finish] = (start,v,index)
    if len(values)!=2 or end not in values:
        return None
    dates = sorted(values,reverse=True)
    if abs((dates[0]-values[dates[0]][0]).days-(dates[1]-values[dates[1]][0]).days)>7:
        return None
    return [(values[day][0],day,*values[day][1:]) for day in dates]


def _decoded(raw):
    if raw.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(_LIMIT+1)
    if len(raw)>_LIMIT:
        raise ValueError("Oversize XBRL response.")
    return raw


def extract(raw,filing,end):
    data = json.loads(_decoded(raw),parse_float=Decimal)
    cik = filing["issuer_cik"]
    if str(data["cik"]).zfill(10)!=cik:
        raise ValueError("SEC entity mismatch.")
    return _comparable(data["facts"],filing,end)


def _comparable(facts,filing,end,*,inline=False):
    """Select a single basis and currency. A foreign listing's trading currency is irrelevant."""
    groups = defaultdict(dict)
    for basis,concepts in _TAGS.items():
        reported = facts.get(basis,{})
        for metric,tags in concepts.items():
            for tag in tags:
                for unit,rows in reported.get(tag,{}).get("units",{}).items():
                    if not re.fullmatch("[A-Z]{3}",unit):
                        continue
                    pair = _pair(rows,filing,end)
                    if not pair:
                        continue
                    group = groups[basis,unit,tuple(row[:2] for row in pair)]
                    if metric in group:
                        preferred,existing = group[metric]
                        # A comparable total can coexist with a smaller sales component.
                        # Never substitute across years, sum components or infer negative other income.
                        if (((preferred=="Revenues" and tag in ("RevenueFromContractWithCustomerExcludingAssessedTax","SalesRevenueNet"))
                                or (preferred=="Revenue" and tag=="RevenueFromContractsWithCustomers"))
                                and all(0<=part[2]<=total[2] for part,total in zip(pair,existing))):
                            continue
                        if [r[2] for r in pair]!=[r[2] for r in existing]:
                            group[metric] = (None,group[metric][1])
                        continue
                    group[metric] = (tag,pair)
    if len(groups)!=1:
        return []
    (basis,unit,_),pairs = next(iter(groups.items()))
    duration = "standalone_quarter" if filing["form"].startswith("10-Q") else "fiscal_year"
    return _passages(facts,filing,basis,unit,pairs,duration,inline)


def _passages(facts,filing,basis,unit,pairs,duration,inline):
    passages = []
    cik = filing["issuer_cik"]
    for metric,(tag,rows) in pairs.items():
        if not tag:
            continue
        for start,finish,value,i in rows:
            number = format(value,"f")
            fact = evidence.revenue("CIK"+cik,f"{start} to {finish}",str(start),str(finish),number,unit)
            fact.update(metric=metric,currency=unit,tag=tag,scope="consolidated",accession=filing["accession"],
                        filed=filing["filed"],filed_precision="day",basis="US GAAP" if basis=="us-gaap" else "IFRS",
                        duration=duration)
            locator = ("#"+facts[basis][tag]["units"][unit][i]["element"] if inline
                       else f"/facts/{basis}/{tag}/units/{unit}/{i}/val")
            passages.append(dict(locator=locator,text=number,financial=fact))
    return passages


def _metrics(conn,refs,stamp):
    results = {}
    for i in range(0,len(refs),2):
        now_ref,base_ref = refs[i:i+2]
        current = evidence.passage(conn,now_ref,cutoff=stamp)
        prior = evidence.passage(conn,base_ref,cutoff=stamp)
        result = evidence.compare_current(current,prior,"period_trend")
        fact = current["financial"]
        if _number(result["baseline_value"])<=0:
            result["percent_change"] = None
        item = {k:result[k] for k in ("current_value","baseline_value","difference","percent_change",
                        "input_ids","current_period","baseline_period","unit","basis")}
        results[fact["metric"]] = dict(item,tag=fact["tag"],label=_LABEL[fact["metric"]],duration=fact["duration"])
    return results


def _ratio(income,revenue):
    if (income and revenue and income.get("duration")==revenue.get("duration") and
            all(income[k]==revenue[k] for k in ("current_period","baseline_period","unit","basis")) and
            min(_number(revenue[k]) for k in ("baseline_value","current_value"))>0):
        with localcontext() as ctx:
            ctx.prec = 64
            a,b = (100*_number(income[k])/_number(revenue[k]) for k in ("baseline_value","current_value"))
            return dict(zip(("baseline_pct","current_pct","change_pp"),(format(v,".2f") for v in (a,b,b-a))))


def measure(conn,refs,stamp):
    results = _metrics(conn,refs,stamp)
    return dict(metrics=results,operating_margin=_ratio(results.get("operating_income"),results.get("revenue")))


def read(conn,cik,stamp):
    ref = anchor(conn,cik,stamp)
    if not ref:
        return dict(status="unavailable",reason="尚无可定位的定期申报。")
    args = (cik,ref["accession"],stamp)
    state = conn.execute("""SELECT * FROM issuer_accounts WHERE issuer_cik=?
                AND accession=? AND checked_at<=?""",args).fetchone()
    if not state:
        return dict(**ref,status="pending",reason="等待同一申报中的可比数据。")
    summary = json.loads(state["summary"])
    status = state["status"]
    if status!="ready":
        direct = conn.execute("""SELECT * FROM filing_extracts WHERE issuer_cik=? AND accession=?
                                  AND checked_at<=?""",args).fetchone()
        if direct and direct["summary"]:
            alternative = json.loads(direct["summary"])
            previous,fresh = summary.get("metrics",{}),alternative["metrics"]
            keys = ("current_period","baseline_period","current_value","baseline_value","unit","tag","basis")
            if previous.keys()<fresh.keys() and all(all(fresh[k][x]==a[x] for x in keys) for k,a in previous.items()):
                state,summary = direct,alternative
                status = "ready" if summary.get("operating_margin") else "partial"
                if status=="partial":
                    summary["reason"] = "已查原件，未核实同口径营业利润率。"
        elif direct and direct["detail"]:
            summary["reason"] += " "+direct["detail"]
    revenue = summary.get("metrics",{}).get("revenue")
    if revenue:
        revenue["label"] = _REVENUE.get(revenue["tag"],"收入")
    if "drivers" in summary:
        if summary["drivers"]["checked_at"]>stamp:
            summary.pop("drivers")
        else:
            from . import operating
            summary["focus"] = operating.focus({**ref,**summary})
    return dict(**ref,status=status,checked_at=state["checked_at"],retry_at=state["retry_at"],
                document_id=state["document_id"],**summary)


def _candidates(conn,stamp):
    for row in universe.active_instruments(conn):
        cik = row.get("cik")
        if not cik or row.get("identity_conflict") or row["resolution_status"] not in ("resolved","issuer_matched"):
            continue
        hit = anchor(conn,cik,stamp)
        if not hit:
            continue
        previous = conn.execute("""SELECT attempts,retry_at,status,document_id FROM issuer_accounts
                        WHERE issuer_cik=:issuer_cik AND accession=:accession""",hit).fetchone()
        if not previous or (previous["retry_at"] and previous["retry_at"]<=stamp):
            cached = previous["document_id"] if previous and previous["status"]=="partial" else None
            yield dict(hit,attempts=0 if not previous else previous["attempts"],cached=cached,inline=False)
            continue
        if not hit["url"] or not hit["url"].lower().endswith((".htm",".html")):
            continue
        if previous["status"]=="ready" and row["resolution_status"]!="issuer_matched" and not conn.execute(
                "SELECT 1 FROM filing_securities WHERE issuer_cik=? LIMIT 1",(cik,)).fetchone():
            continue
        checked = conn.execute("""SELECT attempts,retry_at FROM filing_extracts
                    WHERE issuer_cik=:issuer_cik AND accession=:accession""",hit).fetchone()
        if not checked or checked["retry_at"] and checked["retry_at"]<=stamp:
            stored = conn.execute("""SELECT id FROM documents WHERE issuer_cik=:issuer_cik
                AND source_url=:url AND origin IN ('sec_filing','sec_inline') AND retention='full' AND published_at=:published_at
                ORDER BY seq LIMIT 1""",hit).fetchone()
            yield dict(hit,attempts=checked[0] if checked else 0,cached=stored[0] if stored else None,inline=True)


def _store_inline(conn,item,doc,summary,titles,refs,checked,detail):
    cik,acc = item["issuer_cik"],item["accession"]
    attempt = item["attempts"]+1
    retry = tasks.shift(checked,21600) if not doc and attempt==1 else None
    conn.execute("""INSERT INTO filing_extracts VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(issuer_cik,accession) DO UPDATE SET attempts=excluded.attempts,
                checked_at=excluded.checked_at,retry_at=excluded.retry_at,document_id=excluded.document_id,
                detail=excluded.detail,summary=excluded.summary""",(cik,acc,checked,item["published_at"],
                attempt,retry,doc,detail,tasks.encoded(summary) if summary else None))
    if summary and summary.get("operating_margin"):
        conn.execute("""UPDATE issuer_accounts SET retry_at=NULL WHERE issuer_cik=? AND accession=?
                        AND status='gap'""",(cik,acc))
    for title in titles:
        conn.execute("""INSERT INTO filing_securities VALUES(?,?,?,?,?,?)
            ON CONFLICT(issuer_cik,accession,ticker,venue) DO UPDATE SET
            security_type=excluded.security_type,passage_ids=excluded.passage_ids""",
              (cik,acc,title["ticker"],title["venue"],title["security_type"],
               tasks.encoded([refs[p["locator"]] for p in title["passages"]])))
    if titles or conn.execute("SELECT 1 FROM filing_securities WHERE issuer_cik=?",(cik,)).fetchone():
        universe.reconcile_directory(conn)


def _cover(data,item,end):
    titles = data.cover(item,end)
    if len(titles)>120:
        raise ValueError("Too many listed securities in one filing.")
    return [t for t in titles if sum((v["ticker"],v["venue"])==(t["ticker"],t["venue"]) for v in titles)==1]


def confirm_depositary(conn,accession,ticker,quote):
    """Operator-only corroboration where the foreign cover names the underlying shares."""
    from html.parser import HTMLParser

    match = conn.execute("""SELECT f.issuer_cik,f.published_at,x.venue,d.version_hash,d.source_url
        FROM filing_securities x JOIN filing_extracts f USING(issuer_cik,accession)
        JOIN documents d ON d.id=f.document_id
        WHERE f.accession=? AND x.ticker=? AND x.security_type='STK' AND d.origin='sec_inline'
        AND d.retention='full' AND (d.title LIKE 'SEC XBRL · 20-F · %' OR d.title LIKE 'SEC XBRL · 40-F · %')""",
        (accession,ticker)).fetchall()
    if len(match)!=1:
        raise ValueError("Choose one retained foreign cover with a confirmed symbol.")
    row = match[0]
    phrase = " ".join(quote.split())
    words = set(re.findall(r"\b[A-Za-z0-9.-]+\b",phrase))
    if (not 20<=len(phrase)<=300 or ticker not in words or row["venue"] not in {w.upper() for w in words}
            or not words.intersection({"ADS","ADSs","ADR","ADRs"})
            or not re.search(r"\b(?:symbol|ticker)\b",phrase,re.I)):
        raise ValueError("Supply the reviewed ADS or ADR listing sentence with exchange and ticker.")
    parser = HTMLParser()
    parts = []
    parser.handle_data = parts.append
    raw = evidence.original(conn,row["version_hash"])
    parser.feed(_decoded(raw).decode("utf-8-sig"))
    parser.close()
    content = " ".join("".join(parts).split())
    if content.count(phrase)!=1:
        raise ValueError("A unique exact passage is required from this same filing.")
    loc = "listing/"+row["venue"]+"/"+ticker
    with write(conn):
        saved = evidence.capture(conn,issuer_cik=row["issuer_cik"],source_url=row["source_url"],
                 title="存托证券上市说明 · "+accession,origin="depositary_review",retention="full",
                 published_at=row["published_at"],raw=raw,passages=[dict(locator=loc,text=phrase)])
        universe.reconcile_directory(conn)
        return dict(accession=accession,ticker=ticker,passage_id=saved["passage_ids"][0])


def refresh(conn):
    """One company after a new periodic filing. Share the SEC cooldown with public research."""
    if not os.getenv("STOCKINSIGHT_SEC_CONTACT","").strip() or os.getenv("STOCKINSIGHT_ISSUER_FACTS")=="0":
        return
    stamp = now()
    if conn.execute("""SELECT 1 FROM issuer_accounts WHERE checked_at>:since UNION ALL
        SELECT 1 FROM filing_extracts WHERE checked_at>:since LIMIT 1""",dict(since=tasks.shift(stamp,-12))).fetchone():
        return
    item = max(_candidates(conn,stamp),key=lambda r:(-r["attempts"],not r["inline"],r["published_at"]),default=None)
    if not item:
        from . import operating
        return operating.refresh(conn,stamp) or operating.dispatch(conn,stamp)
    cik,acc,attempt = item["issuer_cik"],item["accession"],item["attempts"]+1
    cached,inline = item["cached"],item["inline"]
    if not cached:
        with write(conn):
            if conn.execute("SELECT 1 FROM external_cooldowns WHERE provider='SEC' AND next_at>?",(stamp,)).fetchone():
                return
            lease = tasks.shift(stamp,120)
            external_tools._defer(conn,"SEC",lease)
    retry = tasks.shift(stamp,2)
    reason,document,rows,titles = None,None,[],[]
    origin = "sec_inline" if inline else "companyfacts"
    url = item["url"] if inline else f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
    try:
        end = _ending(conn,item)
        if cached:
            doc = conn.execute("""SELECT version_hash FROM documents WHERE id=? AND issuer_cik=?
                       AND source_url=? AND retention='full'""",(cached,cik,url)).fetchone()
            if not doc:
                raise ValueError("Local copy unavailable.")
            raw = evidence.original(conn,doc[0])
        else:
            raw = watch_sources.get_bytes(url,limit=_LIMIT,accept_gzip=True)
        if inline:
            data = inline_xbrl.Instance(_decoded(raw),cik)
            rows = _comparable(data.durations(item),item,end,inline=True)
            titles = _cover(data,item,end)
            if not rows:
                reason = "申报原件中也未核实同口径的同比数值。"
        else:
            rows = extract(raw,item,end)
            if not rows:
                reason = "SEC 汇总未核实该申报的同口径同比数值。"
        document = evidence.SourceBody(raw)
        if conn.execute("PRAGMA database_list").fetchone()[2]:
            document.retain(conn)
    except watch_sources.SourceHTTPError as exc:
        reason = f"SEC HTTP {exc.status}，本期数据未核实。"
        if exc.status in (403,429,503):
            retry = max(tasks.shift(stamp,300),external_tools._retry_time(exc.retry_after,now()))
    except (OSError,HTTPException,ValueError,KeyError,TypeError,IndexError,AttributeError,EOFError,zlib.error) as exc:
        document = None
        reason = "申报资料未能核对 · "+type(exc).__name__
    finally:
        if not cached:
            with write(conn):
                conn.execute("UPDATE external_cooldowns SET next_at=? WHERE provider='SEC' AND next_at=?",(retry,lease))
    checked = now()
    with write(conn):
        info,refs = {},{}
        doc_id = None
        if not inline and cached and reason:
            conn.execute("UPDATE issuer_accounts SET retry_at=NULL WHERE issuer_cik=? AND accession=? AND document_id=?",
                         (cik,acc,cached))
            return True
        if document and (not inline or rows or titles):
            passages = rows+[p for t in titles for p in t["passages"]]
            if not passages:
                passages = [dict(locator="/cik",text=str(int(cik)))]
            evidence_set = evidence.capture(conn,source_url=url,issuer_cik=cik,title=f"SEC XBRL · {item['form']} · {acc}",
                origin=origin,raw=document,received_at=checked,published_at=item["published_at"] if inline else None,
                passages=passages,retention="full" if conn.execute("PRAGMA database_list").fetchone()[2] else "excerpt")
            doc_id = evidence_set["document_id"]
            refs = {p["locator"]:r for p,r in zip(passages,evidence_set["passage_ids"])}
            if rows:
                info = measure(conn,evidence_set["passage_ids"][:len(rows)],checked)
                info.update(source_url=url,end=str(end),origin=origin)
        if inline:
            _store_inline(conn,item,doc_id,info,titles if doc_id else [],refs,checked,reason)
            return True
        status = "ready" if info.get("operating_margin") else "partial" if info else "gap"
        if status!="ready":
            info["reason"] = reason or "缺少可比营业利润或正收入，暂不计算比率。"
        delay = None
        if status=="gap" and attempt<=3:
            delay = tasks.shift(checked,(1800,21600,86400)[attempt-1])
        conn.execute("""INSERT OR REPLACE INTO issuer_accounts VALUES(?,?,?,?,?,?,?,?)""",
                     (cik,acc,checked,status,attempt-int(bool(cached)),delay,doc_id,tasks.encoded(info)))
    return True

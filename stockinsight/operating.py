"""Operating questions from two comparable periods in a single, retained filing."""
import json
import zlib

from . import agent_tasks, evidence, fundamentals as accounts, inline_xbrl, universe
from .db import now, write
from .evidence import _number


_TAGS = {
    "us-gaap": {
        "gross_profit":"GrossProfit", "research_expense":"ResearchAndDevelopmentExpense",
        "cash_flow":"NetCashProvidedByUsedInOperatingActivities",
        "ppe":"PaymentsToAcquirePropertyPlantAndEquipment",
    },
    "ifrs-full": {
        "gross_profit":"GrossProfit", "research_expense":"ResearchAndDevelopmentExpense",
        "cash_flow":"CashFlowsFromUsedInOperatingActivities",
        "ppe":"PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
    },
}


def project(raw,filing,summary,end,*,inline=False):
    """Match taxonomy, currency and period to the already verified income statement."""
    metrics = summary["metrics"]
    reference = next(iter(metrics.values()))
    unit = reference["unit"]
    basis = {"US GAAP":"us-gaap","IFRS":"ifrs-full"}[reference["basis"]]
    tags = _TAGS[basis]
    if inline:
        facts = inline_xbrl.Instance(accounts._decoded(raw),filing["issuer_cik"]).durations(filing)
    else:
        data = json.loads(accounts._decoded(raw),parse_float=accounts.Decimal)
        if str(data["cik"]).zfill(10)!=filing["issuer_cik"]:
            raise ValueError("SEC entity mismatch.")
        facts = data["facts"]
    def read(tag,span=None):
        rows = facts[basis].get(tag,{}).get("units",{}).get(unit,[])
        return accounts._pair(rows,filing,end,bounds=span)
    def aligned(pair):
        return [f"{row[0]} to {row[1]}" for row in pair]==[reference[k] for k in ("current_period","baseline_period")]
    pairs = {}
    for metric in ("gross_profit","research_expense"):
        pair = read(tags[metric])
        if pair and aligned(pair):
            pairs[metric] = (tags[metric],pair)
    out = accounts._passages(facts,filing,basis,unit,pairs,reference["duration"],inline)
    # A 10-Q usually reports cash flows over a longer period than quarterly earnings.
    # Keep the longest verified pair and obtain separate same-period denominators.
    spans = ((260,286),(170,195),(80,100)) if filing["form"].startswith("10-Q") else (None,)
    for span in spans:
        cash = read(tags["cash_flow"],span)
        if not cash:
            continue
        same = aligned(cash)
        if span in (None,(80,100)) and not same:
            continue
        pairs = {"cash_flow":(tags["cash_flow"],cash)}
        more = {"ppe":tags["ppe"]}
        if not same:
            for metric,alias in (("revenue","period_revenue"),("net_income","period_income"),
                                 ("operating_income","period_operating")):
                if metric in metrics:
                    more[alias] = metrics[metric]["tag"]
            more["period_rd"] = tags["research_expense"]
        for metric,tag in more.items():
            pair = read(tag,span)
            if pair and all(a[:2]==b[:2] for a,b in zip(pair,cash)):
                if metric=="ppe" and any(a[2]<0 for a in pair):
                    continue
                pairs[metric] = (tag,pair)
        duration = reference["duration"] if same else "reported_cumulative"
        out.extend(accounts._passages(facts,filing,basis,unit,pairs,duration,inline))
        break
    return out


def _measure(conn,summary,ids,stamp):
    metrics = accounts._metrics(conn,ids,stamp)
    income = summary["metrics"]
    revenue = income.get("revenue")
    if "period_revenue" in metrics:
        metrics["period_revenue"]["label"] = "同期"+accounts._REVENUE.get(metrics["period_revenue"]["tag"],"收入")
    return dict(metrics=metrics,checked_at=stamp,
                gross_margin=accounts._ratio(metrics.get("gross_profit"),revenue),
                matching_margin=accounts._ratio(metrics.get("period_operating"),metrics.get("period_revenue")),
                cash_margin=accounts._ratio(metrics.get("cash_flow"),metrics.get("period_revenue",revenue)),
                reinvestment=accounts._ratio(metrics.get("ppe"),metrics.get("cash_flow")))


def _missing(conn,stamp):
    """Only the selected local document. A newer filing cannot inherit an older question."""
    ids = {r[0] for r in conn.execute("""SELECT issuer_cik FROM issuer_accounts WHERE status IN ('ready','partial')
        AND document_id IS NOT NULL AND json_type(summary,'$.drivers') IS NULL
        UNION SELECT issuer_cik FROM filing_extracts WHERE document_id IS NOT NULL AND summary IS NOT NULL
        AND json_type(summary,'$.drivers') IS NULL""")}
    if not ids:
        return
    for obj in universe.active_instruments(conn):
        cik = obj.get("cik")
        if cik not in ids or obj.get("identity_conflict") or obj["resolution_status"] not in ("resolved","issuer_matched"):
            continue
        summary = accounts.read(conn,cik,stamp)
        if not summary.get("metrics") or "drivers" in summary:
            continue
        record = conn.execute("""SELECT * FROM documents WHERE id=? AND issuer_cik=? AND retention='full'
            AND origin IN ('companyfacts','sec_inline') AND received_at<=?""",
            (summary["document_id"],cik,stamp)).fetchone()
        if record:
            return summary,record


def refresh(conn,stamp,*,throttle=True):
    """Enrich a single financial snapshot from its checked bytes without another public request."""
    if throttle:
        since = agent_tasks.shift(stamp,-30)
        if conn.execute("""SELECT 1 FROM issuer_accounts WHERE json_extract(summary,'$.drivers.checked_at')>?
            UNION ALL SELECT 1 FROM filing_extracts WHERE json_extract(summary,'$.drivers.checked_at')>? LIMIT 1""",
            (since,since)).fetchone():
            return
    target = _missing(conn,stamp)
    if not target:
        return
    summary,doc = target
    inline = doc["origin"]=="sec_inline"
    table = "filing_extracts" if inline else "issuer_accounts"
    try:
        end = accounts._ending(conn,dict(summary,inline=inline))
        if str(end)!=summary["end"] or summary["source_url"]!=doc["source_url"]:
            raise ValueError("Unexpected fiscal period or source.")
        raw = evidence.original(conn,doc["version_hash"])
        rows = project(raw,summary,summary,end,inline=inline)
        failure = None
    except (ValueError,TypeError,IndexError,KeyError,AttributeError,EOFError,OSError,zlib.error) as error:
        failure = "原件校验或口径解析失败 · "+type(error).__name__
        rows = []
    checked = now()
    with write(conn):
        extra = dict(checked_at=checked,metrics={},reason=failure or "未找到可比现金流、毛利或研发费用。")
        if rows:
            edition = evidence.capture(conn,issuer_cik=summary["issuer_cik"],source_url=doc["source_url"],
                title=doc["title"]+" · 经营变量",origin=doc["origin"],raw=raw,received_at=checked,
                published_at=doc["published_at"],passages=rows,
                retention="full" if conn.execute("PRAGMA database_list").fetchone()[2] else "excerpt")
            extra = _measure(conn,summary,edition["passage_ids"],checked)
            extra["document_id"] = edition["document_id"]
        conn.execute(f"""UPDATE {table} SET summary=json_set(summary,'$.drivers',json(?))
             WHERE issuer_cik=? AND accession=? AND document_id=? AND json_type(summary,'$.drivers') IS NULL""",
             (agent_tasks.encoded(extra),summary["issuer_cik"],summary["accession"],doc["id"]))
    return True


def _slope(m):
    diff = _number(m["difference"])
    return "同比增加" if diff>0 else "同比减少" if diff<0 else "同比持平"


def _ratio_text(label,change):
    diff = _number(change["change_pp"])
    action = "升" if diff>0 else "降" if diff<0 else "维持在"
    if diff:
        action += "至"
    return f"{label}从 {change['baseline_pct']}% {action} {change['current_pct']}%"


def focus(summary):
    """Generate a question, never a personal belief, forecast or investment signal."""
    drivers = summary["drivers"]
    main,extra = summary["metrics"],drivers["metrics"]
    money = extra.get("cash_flow")
    cumulative = bool(money and money["duration"]=="reported_cumulative")
    profit = extra.get("period_income") if cumulative else main.get("net_income")
    sales = extra.get("period_revenue") if cumulative else main.get("revenue")
    period = ("全年" if summary["form"].removesuffix("/A")!="10-Q" else "单季")
    window = "本期累计" if cumulative else period
    cash,gross,investment = (drivers.get(k) for k in ("cash_margin","gross_margin","reinvestment"))
    op = summary.get("operating_margin")
    margin = period+_ratio_text("营业利润占收入比例",op) if op else None
    paired = drivers.get("matching_margin") if cumulative else op
    paired_text = window+_ratio_text("营业利润占收入比例",paired) if paired else None
    paired_income = extra.get("period_operating") if cumulative else main.get("operating_income")
    cash_text = window+_ratio_text("经营现金流占收入比例",cash) if cash else None
    if not cash_text and money:
        cash_text = window+"经营现金流净额"+_slope(money)
    def ask(theme,observation,rival,follow,keys):
        chosen = [v for v in keys if v]
        return dict(topic=theme,observation=observation+"。",alternative=rival,next_check=follow,
                    inputs=list(dict.fromkeys(p for v in chosen for p in v["input_ids"])))
    revenue = main.get("revenue")
    operating = main.get("operating_income")
    if money and _number(money["current_value"])<0:
        rd = extra.get("period_rd" if cumulative else "research_expense")
        change = ("由净流入转为净流出" if _number(money["baseline_value"])>0 else
                  "由持平转为净流出" if _number(money["baseline_value"])==0 else
                  "净流出扩大" if _number(money["difference"])<0 else
                  "净流出收窄" if _number(money["difference"])>0 else "净流出同比持平")
        return ask("经营现金流出能否收窄",window+"经营现金"+change+("，同期研发费用"+_slope(rd) if rd else ""),
                   "收付款时点也可能影响净流出，不能直接推算剩余资金可用多久。",
                   "下期对照经营净流出与可用现金，再查"+("研发进度和资金安排。" if rd else "营运资金附注。"),[money,rd])
    if (money and profit and _number(profit["current_value"])>0 and _number(profit["difference"])>0
            and _number(money["difference"])<0):
        return ask("利润增长能否转化成现金",window+"净利润同比增加，经营现金流净额同比减少",
                   "回款、备货和税款的支付时点也能造成暂时背离。",
                   "下期若经营现金流仍同比下降，回查应收、存货和税款。",[money,profit])
    if gross and op and _number(gross["change_pp"])*_number(op["change_pp"])<0:
        return ask("毛利与营业利润为何背离",period+_ratio_text("毛利占收入比例",gross)+"，"+margin,
                   "费用节奏和一次性项目都会改变两者的差距。",
                   "下期复核两项比率的同比方向，再对照费用和一次性项目。",[revenue,operating,extra["gross_profit"]])
    if paired and cash and _number(cash["change_pp"])*_number(paired["change_pp"])<0:
        return ask("利润率和经营现金流为何走向不同",paired_text+"，"+cash_text,
                   "回款、税款或前期预收变化都可能导致短期背离。",
                   "下期分别复算两项同比变化，若仍背离，再核对营运资金。",[sales,paired_income,money])
    if investment and (_number(investment["current_pct"])>=100 or _number(investment["change_pp"])>0):
        return ask("固定资产投入的资金压力是否持续",window+_ratio_text("购建固定资产现金支出占经营现金流比例",investment),
                   "付款集中在某一期也能推高比例，不能据此判断项目回报。",
                   "下期复算现金支出占比，回查付款安排与投产时点。",[money,extra["ppe"]])
    if op and _number(op["change_pp"])<0:
        return ask("利润率压力是否延续",margin+"，所列"+revenue["label"]+_slope(revenue),
                   "产品组合和阶段性费用都可能压低利润率。",
                   "下期复算营业利润率，若同比仍低，再查单位成本和费用。",[revenue,operating])
    if cash_text:
        return ask("经营现金流变化能否延续",cash_text+("，"+paired_text if paired_text else ""),
                   "回款时点、预收或供应商账期变化都可能暂时改变现金流。",
                   "下期对照回款和付款安排，复算经营现金流"+("占收入的比例。" if cash else "净额。"),
                   [money,sales if cash or paired else None,paired_income if paired else None])
    if margin:
        return ask("营业利润率变化能否延续",margin,"产品组合变化或一次性费用也能改变利润率。",
                   "下一份申报核对收入、营业利润和一次性项目。",[revenue,operating])


def _request_key(summary):
    return "operating-"+summary["issuer_cik"]+"-"+summary["accession"]+"-"+summary["drivers"]["document_id"]


def existing(conn,summary):
    if not summary.get("focus") or not summary["drivers"].get("document_id"):
        return
    row = conn.execute("""SELECT id,state,case_id,cutoff FROM research_jobs
                          WHERE request_key=?""",("ask:"+_request_key(summary),)).fetchone()
    return dict(row) if row else None


def investigate(conn,instrument_id,document_id):
    """One bounded review per issuer and statement version. Never inherit a personal belief."""
    from . import research
    with write(conn):
        current = next((s for s in universe.active_instruments(conn) if s["id"]==instrument_id),None)
        if (not current or current.get("identity_conflict") or not current.get("cik") or
                current["resolution_status"] not in ("resolved","issuer_matched")):
            raise ValueError("请先核对发行人身份。")
        info = accounts.read(conn,current["cik"],now())
        review = info.get("focus")
        if (not review or not document_id or info["drivers"].get("document_id")!=document_id):
            raise ValueError("报表或口径已更新，请重新打开这家公司。")
        if previous:=existing(conn,info):
            return dict(case_id=previous["case_id"],job_id=previous["id"])
        title = (f"{current['ticker']} · {info['end']} · {review['topic']}？"
                 f"同一份{info['form']}的同比初算为{review['observation']}"
                 "逐组复算指定数字，区分当季、累计或全年。仅用这些材料判断能支持到哪一步，"
                 "保留相反解释和下期可推翻判断的条件，不能把尚未核实的成因当事实。")
        return research.ask(conn,title,instrument_id=instrument_id,issuer_cik=current["cik"],
                            passage_ids=review["inputs"],claim_type="operating_mechanism",
                            request_key=_request_key(info),_assigned_only=True)


def dispatch(conn,stamp):
    """At most two supplemental reviews a day, after the filing itself and explicit questions."""
    import os
    from . import preferences
    if os.getenv("STOCKINSIGHT_OPERATING_REVIEW")=="0":
        return
    params = dict(since=agent_tasks.shift(stamp,-48*3600),before=agent_tasks.shift(stamp,-300),
                  at=stamp,day=agent_tasks.shift(stamp,-86400))
    events = conn.execute("""SELECT e.external_id,substr(e.source_id,5) AS cik,e.received_at
        FROM event_versions e WHERE e.kind='filing' AND e.source_id LIKE 'sec:%'
        AND e.received_at BETWEEN :since AND :before AND e.published_at BETWEEN :since AND e.received_at
        AND e.qualification!='baseline' AND e.recovery IS NULL AND e.lane IN ('fast','batch')
        AND substr(e.title,1,instr(e.title,' · ')-1) IN ('10-Q','10-K','20-F','40-F')
        AND NOT EXISTS (SELECT 1 FROM review_runs h WHERE h.trigger_key=e.external_id)
        AND EXISTS (SELECT 1 FROM issuer_accounts a WHERE a.issuer_cik=substr(e.source_id,5)
                    AND a.accession=e.external_id AND a.checked_at<=:at)
        ORDER BY e.received_at DESC""",params).fetchall()
    if (not events or not conn.execute("""SELECT 1 FROM subscriptions WHERE name IN ('research.requested',
            'agent.requested') AND destination<>'' AND expires>:at""",params).fetchone() or
            agent_tasks.remaining(conn,"public","research",stamp)<=6 or conn.execute(
            "SELECT 1 FROM agent_tasks WHERE scope='public' AND state IN ('ready','leased') LIMIT 1").fetchone()):
        return
    total,latest = conn.execute("""SELECT count(*),max(j.created_at) FROM research_jobs j JOIN agent_tasks t ON t.id=j.id
        WHERE j.request_key GLOB 'ask:operating-*' AND j.created_at>:day AND json_extract(t.context,'$.assigned_only')""",
        params).fetchone()
    if total>=2 or latest and latest>agent_tasks.shift(stamp,-3*3600):
        return
    priority = set(preferences.profile(conn)["priority_symbols"])
    active = {r["cik"]:r for r in universe.active_instruments(conn)
        if r.get("cik") and r["resolution_status"] in ("resolved","issuer_matched") and not r.get("identity_conflict")}
    for event in sorted(events,key=lambda e:active.get(e["cik"],{}).get("ticker") not in priority):
        who = active.get(event["cik"])
        if not who:
            continue
        info = accounts.read(conn,who["cik"],stamp)
        if (info.get("accession")!=event["external_id"] or not info.get("focus") or
                not info["drivers"].get("document_id") or existing(conn,info)):
            continue
        followed = who["ticker"] in priority or conn.execute("""SELECT 1 FROM research_cases c
            JOIN research_jobs j ON j.case_id=c.id WHERE c.issuer_cik=? AND j.state='accepted'
            AND j.accepted_at<? LIMIT 1""",(who["cik"],event["received_at"])).fetchone()
        if not followed:
            from . import judgments
            followed = judgments._current(conn,who,stamp).get("recorded_at")
        cash = info["drivers"]["metrics"].get("cash_flow")
        reversal = cash and _number(cash["current_value"])<0<_number(cash["baseline_value"])
        if followed or reversal:
            return investigate(conn,who["id"],info["drivers"]["document_id"])


def combine(calculations):
    """Ratios are projections of recorded, same-period receipts. Never combine financial windows."""
    if len(calculations)<2:
        return []
    groups = {}
    for record in calculations:
        alias = {"period_operating":"operating_income","period_revenue":"revenue"}.get(record["metric"],record["metric"])
        group = groups.setdefault(tuple(record[k] for k in ("current_period","baseline_period","unit","basis")),{})
        if alias in group:
            return []
        group[alias] = record
    rows = []
    for (current,prior,unit,basis),group in groups.items():
        for left,right,label in (("cash_flow","revenue","经营现金流占所列收入"),
                  ("operating_income","revenue","营业利润占所列收入"),
                  ("gross_profit","revenue","毛利占所列收入"),
                  ("ppe","cash_flow","购建固定资产现金支出占经营现金流")):
            if left not in group or right not in group:
                continue
            x,y = group[left],group[right]
            # compare_current already rejected unlike periods within each receipt.
            pct = accounts._ratio(x,y)
            meta = dict(current_period=current,baseline_period=prior,basis=basis)
            if pct:
                rows.append(dict(meta,label=label,receipts=[x["receipt"],y["receipt"]],unit="%",
                                 calculation="100 * numerator / denominator",**pct))
            if left=="ppe":
                with accounts.localcontext() as ctx:
                    ctx.prec=80
                    a,b = (_number(y[k])-_number(x[k]) for k in ("baseline_value","current_value"))
                rows.append(dict(meta,label="经营现金流减购建固定资产现金支出",unit=unit,
                    receipts=[y["receipt"],x["receipt"]],calculation="first - second",
                    baseline_value=format(a,"f"),current_value=format(b,"f")))
    return rows

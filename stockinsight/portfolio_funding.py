"""Private funding comparisons linked to immutable company research and portfolio inputs."""
import json
import math
import re
from urllib.parse import urlencode

from . import portfolio, selection, universe
from .db import now, write
from .portfolio_market import EXCHANGE, SYMBOL, digest, instant
from .portfolio_report import displayed_loss


SCHEMA = """
CREATE TABLE portfolio_funding_records(
 id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, report TEXT, previous TEXT REFERENCES portfolio_funding_records,
 created TEXT NOT NULL, record TEXT NOT NULL);
"""


def _listing(db, listing, label, role, cik=None):
    info=universe.instrument(db,listing,active=False)
    return dict(key=listing,name=label,role=role,ticker=info["ticker"],exchange=info["listing_exchange"],cik=cik)


def research(db, source):
    if not source:
        return None
    if source.startswith("selection_"):
        saved=selection.read(db,source)
        targets=[_listing(db,r["instrument_id"],r["label"],"Compared company",r.get("cik")) if r["instrument_id"]
                 else dict(key="member-"+str(r["position"]),name=r["label"],role="Unresolved list member",ticker=None,exchange=None,cik=None)
                 for r in saved["rows"]]
        return dict(id=source,title="Quarterly company comparison",as_of=saved["cutoff"],url="/selection/"+source,targets=targets)
    row=db.execute("SELECT question,record FROM question_editions WHERE edition=?",(source,)).fetchone()
    if not row:
        raise ValueError("This research edition is unavailable in this workspace.")
    item=json.loads(row["record"])
    if item["scope"]=="portfolio":
        raise ValueError("Select the original company research or start in Portfolio.")
    link=db.execute("""SELECT l.listing,v.facts,t.cik FROM customer_versions v JOIN customer_leads l ON l.id=v.lead
                       JOIN customer_tasks t ON t.id=v.task WHERE v.edition=? ORDER BY v.made_at LIMIT 1""",(source,)).fetchone()
    if link:
        facts=json.loads(link["facts"])
        issuer=_listing(db,link["listing"],universe.instrument(db,link["listing"],active=False)["ticker"],"Reporting issuer",link["cik"])
        targets=[issuer,dict(key="customer",name=facts["identities"][facts["cik"]],role="Disclosed customer",cik=facts["cik"],ticker=None,exchange=None)]
    else:
        targets=[]
        for index,name in enumerate(item["subjects"]):
            matches=db.execute("""SELECT i.id,c.cik FROM instruments i LEFT JOIN companies c ON c.id=i.company_id
                               WHERE i.ticker=? OR c.name=?""",(name,name)).fetchall()
            if len(matches)==1:
                r=matches[0]
                targets.append(_listing(db,r["id"],name,"Research subject",r["cik"]))
            else:
                targets.append(dict(key=str(index),name=name,role="Research subject",cik=None,ticker=None,exchange=None))
    return dict(id=source,title=item["title"],as_of=item["as_of"],url=f"/questions/{row['question']}/{source}",targets=targets)


def snapshots(db):
    root=portfolio.store_root(db)
    return [dict(ref=f.stem,as_of=p["as_of"],kind=p["kind"],currency=p["currency"],unit=p.get("unit","amount"),
                 position_source=p["position_source"],members=len(set(p["positions"])-{"CASH"}),sessions=len(p["calendar"]))
            for f in sorted((root/"snapshots").glob("*.json"),key=lambda x:x.stat().st_mtime,reverse=True)
            if portfolio.REFERENCE.fullmatch(f.stem) for p in [portfolio.load_snapshot(root,f.stem)]]


def listings(packet):
    return sorted((set(packet["positions"])|set(packet["series"])|set(packet.get("sources",{})))-{"CASH"})


def make_model(db,source,price_ref=""):
    from .portfolio_market import sessions
    row=db.execute("SELECT alias FROM watchlist_sources WHERE id=?",(source,)).fetchone()
    if not row:
        raise ValueError("Select a named list in this workspace.")
    members=list(db.execute("""SELECT i.ticker,i.listing_exchange,i.security_type,i.currency,c.cik,c.name,m.snapshot_id
              FROM source_memberships m JOIN instruments i ON i.id=m.instrument_id LEFT JOIN companies c ON c.id=i.company_id
              WHERE m.source_id=? AND m.status='active' ORDER BY m.display_order""",(source,)))
    symbols=[r["ticker"] for r in members]
    if (not members or len(set(symbols))!=len(symbols) or any(not isinstance(s,str) or not SYMBOL.fullmatch(s)
            or s=="CASH" for s in symbols) or any(r["security_type"]!="STK" or r["currency"]!="USD" for r in members)):
        raise ValueError("This model requires distinct identified USD stock listings in the named list.")
    stamp=now()
    root=portfolio.store_root(db)
    base=portfolio.load_snapshot(root,price_ref) if price_ref else None
    if base and base["currency"]!="USD":
        raise ValueError("Use a USD price snapshot for these listings.")
    calendar=base["calendar"] if base else sessions(stamp,20)
    packet=dict(version=1,kind="equal_weight_watchlist",unit="weight",currency="USD",as_of=base["as_of"] if base else stamp,
                return_basis=base["return_basis"] if base else "Price returns unavailable until supplied",
                position_source="Hypothetical equal weights from named list "+row["alias"],membership_as_of=stamp,
                calendar=calendar,positions=dict.fromkeys(symbols,1/len(symbols)),series=dict(base["series"]) if base else {},
                sources=dict(base.get("sources",{})) if base else {},model_members=symbols,
                model_list=source,price_snapshot=price_ref or None)
    for member in members:
        s=member["ticker"]
        meta=dict(packet["sources"].get(s,{}))
        old_exchange=meta.get("exchange_mic")
        old_cik=meta.get("cik")
        exchange=EXCHANGE.get(member["listing_exchange"],member["listing_exchange"])
        conflict=(old_exchange and old_exchange!=exchange) or (old_cik and member["cik"] and str(old_cik).zfill(10)!=member["cik"])
        if conflict or (base and stamp[:10]!=base["as_of"][:10] and not (old_exchange or old_cik)):
            packet["series"].pop(s,None)
            meta["gap"]="The saved quotes did not establish this list member's dated listing."
        if not base or not meta:
            meta.update(cik=member["cik"],name=member["name"],exchange_mic=exchange,identity_at=stamp)
        packet["sources"][s]=meta
    return portfolio.register(root,packet)


def _target(origin,key):
    if origin:
        for target in origin["targets"]:
            if target["key"]==key:
                return target
        raise ValueError("Select the company in the original research before choosing its listing.")


def share_class_conflict(symbol, meta):
    """Compare explicit class identifiers in the selected and quoted securities."""
    provider=str(meta.get("provider_symbol") or "").upper()
    classes=set()
    for label in (symbol,provider):
        suffix=re.search(r"[./-]([A-C])$",label)
        if suffix:
            classes.add(suffix[1])
    provider_class=re.fullmatch(r"([A-Z0-9]+)[./-]([A-C])",provider)
    if provider_class:
        alias=re.fullmatch(re.escape(provider_class[1])+r"([A-C])",symbol)
        if alias:
            classes.add(alias[1])
    for field in ("name","share_class","security_name","listing_name"):
        label=str(meta.get(field) or "").upper()
        classes.update(re.findall(r"\b(?:CLASS|CL[.]?)\s+([A-Z](?:\d{1,2})?|\d{1,3})\b",label))
        if field=="share_class" and re.fullmatch(r"[A-Z](?:\d{1,2})?|\d{1,3}",label):
            classes.add(label)
    if len(classes)>1:
        return f"Conflicting share class for {symbol}: the frozen listing and quote identify classes {' and '.join(sorted(classes))}. Select a verified quote for this share class."


def identity(packet,target,symbol,attestation=""):
    if not isinstance(symbol,str) or not SYMBOL.fullmatch(symbol) or symbol=="CASH":
        raise ValueError("Choose a specific security symbol.")
    meta=packet.get("sources",{}).get(symbol,{})
    conflict=share_class_conflict(symbol,meta)
    if conflict:
        raise ValueError(conflict)
    cutoff=packet["as_of"][:10]
    start=meta.get("valid_from") or meta.get("first_session")
    end=meta.get("listing_valid_through") or meta.get("valid_until")
    if (start and start[:10]>cutoff) or (end and end[:10]<cutoff):
        raise ValueError("This security's documented listing dates exclude the selected cutoff.")
    dated=meta.get("identity_at") or meta.get("as_of")
    if dated and (instant(dated)>instant(packet["as_of"]) if "T" in dated else dated>cutoff):
        raise ValueError("The listing evidence postdates the selected snapshot.")
    if not target:
        return "Listing selected in the private snapshot." if symbol in listings(packet) else "User-selected listing; the frozen packet has no quotes for this symbol."
    cik=target.get("cik")
    observed=meta.get("cik") or meta.get("issuer_cik")
    if observed and cik and str(observed).zfill(10)!=str(cik).zfill(10):
        raise ValueError("The snapshot identifies a different issuer for this security.")
    listed=target.get("ticker")
    exchange=EXCHANGE.get(target.get("exchange"),target.get("exchange"))
    quote_exchange=meta.get("exchange_mic") or EXCHANGE.get(str(meta.get("exchange","")).upper(),meta.get("exchange"))
    specific=not listed or listed==symbol or listed==meta.get("provider_symbol")
    if observed and cik and specific:
        return f"Frozen snapshot issuer CIK {observed} · explicitly selected listing {symbol} {quote_exchange or ''}".strip()
    if listed==symbol and exchange and quote_exchange==exchange:
        return f"The research and frozen listing match {symbol} on {exchange}."
    if attestation.strip() and len(attestation.strip())<=600:
        from datetime import date
        try:
            day=date.fromisoformat(attestation[:10])
        except ValueError:
            raise ValueError("Begin the listing evidence with its date (YYYY-MM-DD), then identify the security, venue and source.") from None
        if day.isoformat()>packet["as_of"][:10] or len(attestation[10:].strip())<5:
            raise ValueError("Use listing evidence dated on or before the frozen market cutoff and identify its source.")
        return "User-confirmed dated listing evidence · "+attestation.strip()
    raise ValueError("Confirm the security using dated listing evidence for this issuer and share class, or choose a snapshot with matching issuer and venue.")


def saved(db,record_id):
    row=db.execute("SELECT record FROM portfolio_funding_records WHERE id=?",(record_id,)).fetchone()
    if not row:
        raise ValueError("This private funding comparison is unavailable in this workspace.")
    return json.loads(row[0])


def calculate(db,data):
    root=portfolio.store_root(db)
    previous=saved(db,data["previous"]) if data.get("previous") else None
    ref=data.get("snapshot_ref","")
    packet=portfolio.load_snapshot(root,ref)
    unit=packet.get("unit","amount")
    if previous:
        before=portfolio.load_snapshot(root,previous["snapshot"])
        if (packet["currency"],unit,packet["return_basis"],packet["kind"])!=(before["currency"],before.get("unit","amount"),before["return_basis"],before["kind"]):
            raise ValueError("Recheck with the same currency, unit, return basis and portfolio type.")
        if instant(packet["as_of"])<instant(before["as_of"]):
            raise ValueError("Choose a snapshot at or after the original cutoff.")
        if ref!=previous["snapshot"] and data.get("benchmark") and data["benchmark"]!=previous["benchmark"]:
            raise ValueError("Keep the benchmark fixed when changing snapshots.")
        for symbol in (previous["buy"],previous["sell"],previous["benchmark"]):
            old_meta=before.get("sources",{}).get(symbol,{})
            new_meta=packet.get("sources",{}).get(symbol,{})
            for field in ("asset_id","listing_id","cik","issuer_cik","share_class"):
                a,b=old_meta.get(field),new_meta.get(field)
                if field in ("cik","issuer_cik") and a and b:
                    a,b=str(a).zfill(10),str(b).zfill(10)
                if a and b and a!=b:
                    raise ValueError(f"The dated security identity for {symbol} changed. Review the new listing before comparing.")
        config={k:previous[k] for k in ("source","subject","buy","sell","amount","unit","note","window","count","attestation")}
        config["benchmark"]=data.get("benchmark") or previous["benchmark"]
    else:
        if data.get("unit")!=unit:
            raise ValueError("The entered amount unit must match the selected snapshot. Weight snapshots use percent of the model.")
        try:
            value=float(data.get("amount",""))
            window=int(data.get("window") or len(packet["calendar"])-1)
            count=int(data.get("count") or min(25,window))
        except (TypeError,ValueError) as exc:
            raise ValueError("Supply a positive amount and integer sample sizes.") from exc
        config=dict(source=data.get("source",""),subject=data.get("subject",""),buy=data.get("buy","").strip().upper(),
                    sell=data.get("sell","").strip().upper(),amount=value/(100 if unit=="weight" else 1),unit=unit,
                    note=data.get("note","").strip(),window=window,count=count,benchmark=data.get("benchmark","").strip().upper(),
                    attestation=data.get("attestation","").strip())
    c=config
    if not math.isfinite(c["amount"]) or c["amount"]<=0 or len(c["note"])>1500 or len(c["attestation"])>600:
        raise ValueError("Enter a positive finite amount and a private reason of at most 1,500 characters.")
    if unit=="weight" and c["amount"]>1:
        raise ValueError("Enter at most 100 percentage points for a weight-only snapshot. Currency amounts require an amount snapshot.")
    if c["sell"] and not SYMBOL.fullmatch(c["sell"]):
        raise ValueError("Choose an existing security to fund the switch.")
    if not SYMBOL.fullmatch(c["benchmark"]) or c["benchmark"]=="CASH" or not 1<=c["count"]<=c["window"]<=1260:
        raise ValueError("Choose a traded benchmark and a positive worst-day count within the requested window.")
    origin=research(db,c["source"])
    target=_target(origin,c["subject"])
    basis=identity(packet,target,c["buy"],c["attestation"])
    if origin and origin["id"].startswith("selection_"):
        origin["url"]+="?"+urlencode({"selected":c["subject"]})
    options=[]
    available=[]
    for key,symbol in (("cash","CASH"),("switch",c["sell"])):
        balance=packet["positions"].get(symbol,0)
        reason="" if symbol and balance>=c["amount"] else ("No funding holding selected." if not symbol else f"Insufficient {symbol} balance.")
        if key=="switch" and symbol in (c["buy"],"CASH"):
            reason="Choose a funding holding distinct from cash and the security being purchased."
        options.append(dict(key=key,funding=symbol,balance=balance,reason=reason))
        if not reason:
            available.append(dict(name=key,changes={symbol:-c["amount"],c["buy"]:c["amount"]}))
    error=""
    report=None
    report_snapshot=ref
    affected=set(packet["positions"])|{c["sell"],c["benchmark"]}
    gaps={s:reason for s in affected if s and s!="CASH" and
          (reason:=share_class_conflict(s,packet.get("sources",{}).get(s,{})))}
    if gaps:
        filtered={**packet,"series":{s:quotes for s,quotes in packet["series"].items() if s not in gaps},
                  "sources":dict(packet.get("sources",{})),"funding_source_snapshot":ref}
        for s,reason in gaps.items():
            filtered["sources"][s]={**filtered["sources"][s],"gap":reason}
        report_snapshot=portfolio.register(root,filtered)
    if c["window"]>=len(packet["calendar"]):
        error=f"The snapshot contains {len(packet['calendar'])-1} return sessions; {c['window']} were requested."
    else:
        scenario=dict(kind="historical_worst",benchmark=c["benchmark"],window=c["window"],count=c["count"])
        report=portfolio.compare_for_desk(db,report_snapshot,available,scenario,packet["as_of"])
    record=dict(**c,snapshot=ref,previous=previous["id"] if previous else None,
                report=report["report_ref"] if report else None,market_cutoff=packet["as_of"],
                origin=origin,target=target,identity=basis,identity_gaps=gaps,options=options,error=error)
    record["id"]=digest(record)
    with write(db):
        db.execute("INSERT OR IGNORE INTO portfolio_funding_records VALUES(?,?,?,?,?,?)",
                   (record["id"],ref,record["report"],record["previous"],now(),json.dumps(record,ensure_ascii=False)))
    return record["id"]


def view(db,record_id):
    record=saved(db,record_id)
    root=portfolio.store_root(db)
    packet=portfolio.load_snapshot(root,record["snapshot"])
    result=portfolio.read_report(root,record["report"]) if record["report"] else {}
    prices=portfolio.load_snapshot(root,result["snapshot_ref"]) if result and result["snapshot_ref"]!=record["snapshot"] else packet
    old_conflicts=[]
    if "identity_gaps" not in record:
        old_conflicts=[reason for s in set(packet["positions"])|{record["buy"],record["sell"],record["benchmark"]}
                       if s and (reason:=share_class_conflict(s,packet.get("sources",{}).get(s,{})))]
    dates=result.get("selected_dates",[])
    baseline=result.get("baseline")
    total=math.fsum(packet["positions"].values())
    rows=[dict(key="baseline",label="Keep current positions",reason="",after=baseline,delta=0 if dates else None,
               measured=None,days=[],position_count=sum(v>0 for v in packet["positions"].values()))]
    returns=portfolio.returns_for(prices,packet["calendar"])
    baseline_days=(baseline["daily_loss"] or {d:portfolio.loss(packet["positions"],returns,[d])["loss"] for d in dates}) if baseline else {}
    alternatives={a["name"]:a for a in result.get("alternatives",[])}
    for option in record["options"]:
        key,fund=option["key"],option["funding"]
        label=(f"Buy {record['buy']} with cash" if key=="cash" else f"Sell {fund} to buy {record['buy']}" if fund else "Switch from a holding")
        alt=alternatives.get(key)
        measured=alt["incremental"] if alt else None
        day_rows=[]
        if alt:
            changed_positions=dict(packet["positions"])
            changed_positions[record["buy"]]=changed_positions.get(record["buy"],0)+record["amount"]
            changed_positions[fund]-=record["amount"]
            after_days=alt["after"]["daily_loss"] or {d:portfolio.loss(changed_positions,returns,[d])["loss"] for d in dates}
            for d in dates:
                def leg(symbol,delta):
                    ret=returns.get(symbol,{}).get(d)
                    return None if ret is None else -delta*ret
                buy_loss=leg(record["buy"],record["amount"])
                fund_loss=leg(fund,-record["amount"])
                day_rows.append(dict(day=d,benchmark=result["benchmark_returns"][d],before=baseline_days[d],
                                     after=after_days[d],buy=buy_loss,fund=fund_loss,
                                     total=None if buy_loss is None or fund_loss is None else buy_loss+fund_loss))
        count=rows[0]["position_count"]
        if alt:
            count+=(packet["positions"].get(record["buy"],0)==0)-(packet["positions"].get(fund,0)==record["amount"])
        rows.append(dict(**option,label=label,after=alt["after"] if alt else None,measured=measured,
                         delta=measured["loss"] if measured else None,days=day_rows,position_count=count))
    comparison=None
    if record["previous"]:
        old=saved(db,record["previous"])
        prior=portfolio.load_snapshot(root,old["snapshot"])
        original=portfolio.read_report(root,old["report"]) if old["report"] else {}
        old_days=original.get("selected_dates",[])
        changed=[s for s in sorted(prior["positions"].keys()|packet["positions"].keys())
                 if prior["positions"].get(s,0)!=packet["positions"].get(s,0)]
        previous_prices=portfolio.load_snapshot(root,original["snapshot_ref"]) if original and original["snapshot_ref"]!=old["snapshot"] else prior
        old_returns=portfolio.returns_for(previous_prices,prior["calendar"])
        shared_days=set(prior["calendar"][1:])&set(packet["calendar"][1:])
        repriced=[s for s in sorted(returns.keys()&old_returns.keys()) if any(
            returns[s][d]!=old_returns[s][d] for d in shared_days & returns[s].keys() & old_returns[s].keys())]
        def coverage(report):
            base=report.get("baseline") or {}
            return dict(benchmark=report.get("benchmark_missing",[]),portfolio=base.get("missing",{}),
                        changes={r["name"]:r["incremental"]["missing"] for r in report.get("alternatives",[])})
        old_delta={a["name"]:a["incremental"]["loss"] for a in original.get("alternatives",[])}
        percent=record["unit"]=="weight"
        reversals=[r["label"] for r in rows if r["delta"] is not None and old_delta.get(r["key"]) is not None and
                   displayed_loss(r["delta"],total,percent)*displayed_loss(old_delta[r["key"]],sum(prior["positions"].values()),percent)<0]
        comparison=dict(old=old,days=old_days,changed=changed,repriced=repriced,coverage_before=coverage(original),
                        coverage_after=coverage(result),old_delta=old_delta,reversals=reversals,
                        first=prior["calendar"][max(0,len(prior["calendar"])-old["window"]-1)],last=prior["calendar"][-1])
    return dict(record=record,packet=packet,result=result,rows=rows,total=total,comparison=comparison,dates=dates,old_conflicts=old_conflicts)

"""Per-listing SEC fund checks on the existing background feed scheduler."""
from datetime import date
from decimal import Decimal
from functools import partial
import json
import os
import time

from . import agent_tasks as tasks, evidence, fund_filings as filings, monitor_catalog, universe
from .db import now


DIRECTORY_KEY = "sec-fund-classes"
PREFIX = "sec-fund:"


def enabled():
    return os.getenv("STOCKINSIGHT_FUND_REPORTS")!="0" and bool(os.getenv("STOCKINSIGHT_SEC_CONTACT","").strip())


def eligible(row):
    return (row.get("security_type")=="ETF" and row.get("resolution_status")=="identified_listing"
            and monitor_catalog.us_listing(row) and not row.get("identity_conflict") and bool(row.get("ticker")) and bool(row.get("id")))


def key(row):
    return PREFIX+tasks.digest(row["id"])[:20]


def checks(listings):
    funds = [s for s in listings if eligible(s)]
    if funds and enabled():
        yield DIRECTORY_KEY,86400,fetch_directory,save_directory
        for row in funds:
            yield key(row),86400,partial(fetch,subject=row),save


def fetch_directory(conn):
    from . import watch_sources
    raw = watch_sources.get_bytes(filings.DIRECTORY,limit=4_000_000)
    data = filings.directory(raw)
    if len(data)<1000:
        raise ValueError("Truncated fund directory.")
    return data,evidence.SourceBody(raw),now()


def _binding(row,item):
    return tasks.digest(tasks.encoded([row["ticker"],row["listing_exchange"],row.get("currency"),
        row.get("conid"),item["cik"],item["series"],item["share_class"],item["sec_venue"]]))


def _match(conn,row,matches):
    ticker,venue = row["ticker"],row["listing_exchange"]
    listing = conn.execute("""SELECT venue,security_type FROM listing_directory WHERE source='nasdaq'
                               AND ticker=?""",(ticker,)).fetchall()
    if len(listing)!=1 or listing[0][:]!=(venue,"ETF"):
        return
    if matches:
        if len(matches)==1:
            return dict(matches[0],sec_venue=None)
        return
    # Some trusts have no mutual fund class. This is only a candidate until an issuer index
    # confirms that this same CIK has exactly one ticker and the matching SEC exchange label.
    choices = conn.execute("SELECT cik,venue FROM listing_directory WHERE source='sec' AND ticker=?",
                           (ticker,)).fetchall()
    if len(choices)==1:
        cik,sec_venue = choices[0]
        if sec_venue==venue or (venue=="ARCA" and sec_venue=="NYSE"):
            return dict(cik=cik,series=None,share_class=None,sec_venue=sec_venue)


def _keep(conn):
    return "full" if conn.execute("PRAGMA database_list").fetchone()[2] else "excerpt"


def save_directory(conn,packet):
    directory,body,stamp = packet
    for row in universe.active_instruments(conn):
        if not eligible(row):
            continue
        identity = row["id"]
        current = conn.execute("SELECT * FROM fund_bindings WHERE instrument_id=?",(identity,)).fetchone()
        item = _match(conn,row,directory.get(row["ticker"],[]))
        signature = _binding(row,item) if item else None
        if current and current["binding"]:
            problem = None if signature==current["binding"] else "基金系列或上市资料发生变化，暂停沿用旧披露。"
            conn.execute("UPDATE fund_bindings SET problem=?,verified_at=? WHERE instrument_id=?",
                         (problem,stamp,identity))
            if bool(problem)!=bool(current["problem"]):
                conn.execute("UPDATE feed_state SET next_due=? WHERE source_id=?",(stamp,key(row)))
            continue
        ref = None
        if item and item["series"]:
            saved = evidence.capture(conn,source_url=filings.DIRECTORY,origin=DIRECTORY_KEY,instrument_id=identity,
                   title="SEC 基金系列及类别 · "+row["ticker"],received_at=stamp,raw=body,retention=_keep(conn),
                   passages=[dict(locator=item["locator"],text=item["text"])])
            ref = saved["passage_ids"][0]
        data = item or {}
        conn.execute("""INSERT OR REPLACE INTO fund_bindings VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (identity,signature,row["ticker"],row["listing_exchange"],data.get("cik"),data.get("series"),
             data.get("share_class"),data.get("sec_venue"),ref,stamp,stamp,
             None if item else "缺少唯一匹配的 SEC 基金系列或单一代码信托。"))
        if item:
            conn.execute("UPDATE feed_state SET next_due=? WHERE source_id=?",(stamp,key(row)))


def prompt_directory(conn,stamp,listings):
    if any(eligible(s) and not conn.execute("SELECT 1 FROM fund_bindings WHERE instrument_id=?",
                                         (s["id"],)).fetchone() for s in listings):
        conn.execute("""UPDATE feed_state SET next_due=? WHERE source_id=? AND failures=0
                         AND lease IS NULL AND next_due>?""",(stamp,DIRECTORY_KEY,stamp))


def _target(conn,subject):
    target = conn.execute("SELECT * FROM fund_bindings WHERE instrument_id=?",(subject["id"],)).fetchone()
    if target and not target["problem"] and target["binding"] and _binding(subject,target)==target["binding"]:
        return dict(target)


def fetch(conn,subject):
    from . import watch_sources
    subject = next((r for r in universe.active_instruments(conn) if r["id"]==subject["id"] and eligible(r)),None)
    if not subject:
        raise ValueError("Fund no longer active.")
    target = _target(conn,subject)
    if not target:
        return dict(incomplete="基金身份尚未核实。",interval=21600)
    stamp = now()
    if target["verified_at"]<tasks.shift(stamp,-2*86400):
        return dict(incomplete="基金目录逾期，暂停更新。",interval=3600)
    index = filings.selector(target)
    raw = watch_sources.get_bytes(index,limit=6_000_000)
    received = now()
    entries = filings.selection(raw,target,received)
    seen = {r[0] for r in conn.execute("SELECT accession FROM fund_filings WHERE instrument_id=? AND binding=?",
                                      (subject["id"],target["binding"]))}
    # On first activation establish one dated portfolio or the latest current and periodic trust filings.
    gap = None
    if not seen:
        selected = [entries[0]]
        if not entries[0]["form"].startswith("NPORT"):
            periodic = next((e for e in entries if e["form"].startswith(("10-Q","10-K"))),None)
            if periodic and periodic!=entries[0]:
                selected.append(periodic)
    else:
        previous = conn.execute("""SELECT max(indexed_at) FROM fund_filings WHERE instrument_id=? AND binding=?""",
                                (subject["id"],target["binding"])).fetchone()[0]
        if len(entries)>=20 and entries[-1]["index_time"]>previous:
            gap = (previous,entries[-1]["index_time"])
        selected = [r for r in reversed(entries) if r["index_time"]>=previous and r["accession"] not in seen]
    # Process at most one new portfolio per poll. Leave the remaining ones due in order.
    size = len(selected)
    selected = selected[:1] if selected and selected[0]["form"].startswith("NPORT") else selected[:10]
    pending = len(selected)<size
    snapshots = []
    for entry in selected:
        if entry["form"].startswith("NPORT"):
            time.sleep(0.35)
            content = watch_sources.get_bytes(entry["url"],limit=25_000_000)
            fetched = now()
            summary,excerpts,weights = filings.portfolio(content,entry,target)
            snap = dict(summary=summary,excerpts=excerpts,weights=weights,
                        body=evidence.SourceBody(content),received=fetched)
        else:
            snap = dict(summary=dict(items=entry.get("items"),period=entry.get("period")),received=received)
        snapshots.append((entry,snap))
    return dict(target=target,subject=subject,index=index,raw=evidence.SourceBody(raw),received=received,
                baseline=not seen,gap=gap,snapshots=snapshots,interval=120 if pending else
                43200 if target["series"] or entries[0]["form"].startswith("NPORT") else 1200)


def _announce(conn,subject,entry,snap,index_ref):
    from . import monitor_stream
    ticker = subject["ticker"]
    base = f"{ticker} · {entry['form']} · {entry['accession']}"
    report = snap["summary"]
    day = report.get("period") or "待核"
    line = f"申报期末或事件日 {day}。"
    if "positions" in report:
        line += (f"该次申报有 {report['positions']} 行，已核对的普通股多头前 {len(report['top'])} 行"
                 f"占同期净资产 {report['top_pct']}%。该值不覆盖衍生品和空头，不能代表当前权重。")
    else:
        line += "分项 "+(report.get("items") or "待核")+"。索引本身无法证明条款生效，需核对原件。"
    action = dict(title=base,text=line,external_id=entry["accession"],occurred_at=report.get("period"),
                  url=entry["url"],published_at=entry["index_time"],symbols=[ticker])
    src = monitor_catalog.Source(key(subject),entry["url"],"fund_filing",86400,policy=monitor_catalog.REVIEW)
    if not monitor_stream.record(conn,src,action,tasks.encoded(report).encode(),snap["received"],[subject]):
        return 0
    issue = conn.execute("""SELECT event_id,version FROM event_versions WHERE source_id=? AND external_id=?
                          ORDER BY version DESC LIMIT 1""",(src.id,entry["accession"])).fetchone()
    for ref in [index_ref,*report.get("refs",[])[:2]]:
        digest = conn.execute("""SELECT d.version_hash FROM documents d JOIN passages p ON d.id=p.document_id
                                 WHERE p.id=?""",(ref,)).fetchone()[0]
        conn.execute("INSERT INTO event_evidence VALUES(?,?,?,?,?,?)",(*issue,ref,src.id+"/report",ref,digest))
    return 1


def save(conn,packet):
    if packet.get("incomplete"):
        return 0,packet["incomplete"]
    target = packet["target"]
    who = next((s for s in universe.active_instruments(conn) if s["id"]==target["instrument_id"] and eligible(s)),None)
    active = _target(conn,who) if who else None
    if not active or active["binding"]!=target["binding"]:
        raise ValueError("Fund assignment changed during download.")
    if packet.get("gap"):
        conn.execute("INSERT OR IGNORE INTO feed_gaps VALUES(?,?,?,?)",
                     (key(who),*packet["gap"],"基金索引没有覆盖上次已知申报，期间可能有遗漏。"))
    count = 0
    for entry,snap in packet["snapshots"]:
        title = who["ticker"]+" · "+entry["form"]+" · "+entry["accession"]
        material = dict(instrument_id=who["id"],retention=_keep(conn))
        index = evidence.capture(conn,**material,source_url=packet["index"],title=title+" · SEC 索引",
            origin="fund_index",raw=packet["raw"],received_at=packet["received"],
            passages=[dict(locator=entry["locator"],text=entry["accession"])])
        ref = index["passage_ids"][0]
        doc = None
        result = snap["summary"]
        if snap.get("body"):
            stored = evidence.capture(conn,**material,source_url=entry["url"],title=title,origin="sec_nport",
                       raw=snap["body"],published_at=entry["index_time"],received_at=snap["received"],
                       passages=snap["excerpts"])
            doc = stored["document_id"]
            result["refs"] = stored["passage_ids"]
            conn.executemany("INSERT OR IGNORE INTO fund_equities VALUES(?,?,?)",
                            [(doc,k,v) for k,v in snap["weights"].items()])
        added = conn.execute("""INSERT INTO fund_filings VALUES(?,?,?,?,?,?,?,?,?,?,?)
             ON CONFLICT(instrument_id,binding,accession) DO NOTHING""",(who["id"],target["binding"],
             entry["accession"],entry["form"],entry["index_time"],snap["received"],result.get("period"),
             entry["url"],ref,doc,tasks.encoded(result))).rowcount
        if added and not packet["baseline"]:
            count+=_announce(conn,who,entry,snap,ref)
    return count,None


def _latest(conn,target,stamp):
    return conn.execute("""SELECT * FROM fund_filings WHERE instrument_id=? AND binding=? AND received_at<=?
          AND indexed_at<=? AND document_id IS NOT NULL ORDER BY period DESC,indexed_at DESC LIMIT 1""",
          (target["instrument_id"],target["binding"],stamp,stamp)).fetchone()


def _overlap(conn,who,report,stamp,health):
    """Same report date, actual ISIN, both equity sleeves substantially covered. No look-through."""
    comparable = []
    seen = set()
    for row in universe.active_instruments(conn):
        if row["id"]==who["id"] or not eligible(row):
            continue
        live = health.get(key(row))
        target = _target(conn,row)
        if (not live or live["coverage"]!="ok" or live["overdue"] or not target or
                target["registered_at"]>stamp or target["binding"] in seen):
            continue
        other = _latest(conn,target,stamp)
        if not other or other["period"]!=report["period"] or not json.loads(other["summary"])["comparable"]:
            continue
        seen.add(target["binding"])
        joined = conn.execute("""SELECT count(*),sum(min(a.weight,b.weight)) FROM fund_equities a
            JOIN fund_equities b USING(isin) WHERE a.document_id=? AND b.document_id=?""",
            (report["document_id"],other["document_id"])).fetchone()
        comparable.append(dict(ticker=row["ticker"],count=joined[0],weight=filings.percent(joined[1] or 0),
                               source_url=other["source_url"],period=other["period"],accession=other["accession"]))
    return sorted(comparable,key=lambda v:(-Decimal(v["weight"]),v["ticker"]))


def read(conn,subject,stamp,health,*,detail=False):
    if not eligible(subject):
        return dict(status="unknown",reason="基金证券身份待核对。")
    check = health.get(key(subject))
    directory = health.get(DIRECTORY_KEY)
    if not check or not directory:
        return dict(status="disabled",reason="未启用基金公开披露。")
    target = _target(conn,subject)
    if not target or target["registered_at"]>stamp:
        row = conn.execute("SELECT problem FROM fund_bindings WHERE instrument_id=? AND verified_at<=?",
                           (subject["id"],stamp)).fetchone()
        return dict(status="unknown",reason=row[0] if row and row[0] else "等待核对基金目录。")
    result = {k:target[k] for k in ("cik","series","share_class","directory_ref","registered_at")}
    result["index_url"] = filings.selector(target)
    rows = conn.execute("""SELECT form,accession,indexed_at,received_at,period,source_url,index_ref,
                           json_extract(summary,'$.items') AS items FROM fund_filings
        WHERE instrument_id=? AND binding=? AND received_at<=? AND indexed_at<=?
        ORDER BY indexed_at DESC LIMIT 5""",(subject["id"],target["binding"],stamp,stamp)).fetchall()
    active = all(s["coverage"]=="ok" and not s["overdue"] for s in (directory,check))
    active = active and target["verified_at"]>=tasks.shift(stamp,-2*86400)
    if not rows:
        return dict(status="pending" if check["coverage"]=="pending" else "unavailable",
                    reason="尚未核实适用的公开申报。")
    if detail:
        result["filings"] = [dict(r) for r in rows]
    chosen = _latest(conn,target,stamp)
    if not active:
        result.update(status="stale",reason="目录或披露检查中断，已有数据仅作历史参考。")
    elif not chosen:
        result.update(status="trust",reason="仅核实单一代码信托的申报索引，尚无可比股票持仓。")
    elif (date.fromisoformat(stamp[:10])-date.fromisoformat(chosen["period"])).days>180:
        result.update(status="stale",reason="最近持仓期末已超过 180 天，仅作历史参考。")
    else:
        result.update(status="reported")
    if chosen:
        details = json.loads(chosen["summary"])
        result.update(period=chosen["period"],accession=chosen["accession"],source_url=chosen["source_url"],
                    indexed_at=chosen["indexed_at"],received_at=chosen["received_at"],
                    comparable=details["comparable"],name=details["name"],equity_pct=details["equity_pct"])
        if detail:
            result.update(details)
            if result["status"]=="reported" and result["comparable"]:
                result["overlaps"] = _overlap(conn,subject,chosen,stamp,health)
    return result

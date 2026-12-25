"""Check dated, reviewed SEC split notices against the two editions of a pre-split close."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal, localcontext
from html.parser import HTMLParser
import json
import re
from zoneinfo import ZoneInfo

from . import agent_tasks, evidence, fund_filings, funds, universe
from .db import instant, now, write


_ET = ZoneInfo("America/New_York")


def _listing(conn,ticker,accession):
    from . import session_prices
    listings = [r for r in universe.active_instruments(conn) if session_prices.eligible(r) and r["ticker"]==ticker]
    if len(listings)!=1:
        raise ValueError("Choose a single verified active listing.")
    row = listings[0]
    if funds.eligible(row):
        selected = funds._target(conn,row)
        if not selected or selected["series"]:
            raise ValueError("This trust could not be uniquely identified.")
        cik = selected["cik"]
        hit = conn.execute("""SELECT source_url,indexed_at FROM fund_filings WHERE instrument_id=? AND binding=?
            AND accession=? AND form IN ('8-K','8-K/A')""",(row["id"],selected["binding"],accession)).fetchone()
    else:
        cik = row["cik"]
        hit = conn.execute("""SELECT url,published_at FROM event_versions WHERE source_id=? AND external_id=?
            AND kind='filing' AND substr(title,1,instr(title,' · ')-1) IN ('8-K','8-K/A')
            ORDER BY version DESC LIMIT 1""",("sec:"+str(cik),accession)).fetchone()
    if not hit or not cik or not hit[1] or hit[1]>now():
        raise ValueError("A verified SEC 8-K index entry is required.")
    prefix = fund_filings.path(cik,accession)
    if not hit[0].startswith(prefix) or not re.fullmatch(r"[\w.-]+\.html?",hit[0][len(prefix):],re.I|re.ASCII):
        raise ValueError("Unexpected primary filing address.")
    return row["id"],session_prices._binding(row),cik,hit[0],hit[1]


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip = []
    def handle_starttag(self,tag,attrs):
        if tag in ("head","style","script","ix:hidden","ix:header"):
            self.skip.append(tag)
        elif not self.skip and tag in ("br","td","tr","div","p","li"):
            self.parts.append(" ")
    def handle_endtag(self,tag):
        if self.skip and tag==self.skip[-1]:
            self.skip.pop()
    def handle_data(self,data):
        if not self.skip:
            self.parts.append(data)


def passages(raw,ticker,day,new_units,old_units,terms,effective,*,rendered_cik=None):
    if (not all(type(n) is int and 1<=n<=10000 for n in (old_units,new_units))
            or new_units==old_units or not 6<=len(terms)<=250 or not 16<=len(effective)<=350):
        raise ValueError("Supply the reviewed split ratio, effective session and two short original passages.")
    if not isinstance(raw,bytes) or not 0<len(raw)<=6_000_000 or b"\0" in raw:
        raise ValueError("Expected a bounded 8-K document.")
    decoded = raw.decode("utf-8-sig")
    if rendered_cik:
        # The CLI can supply an already reviewed, text-only rendering. Preserve its
        # own hash and provenance, never claim it is the publisher's HTML body.
        text = " ".join(decoded.split())
        if not re.search(r"\bFORM 8-K\b",text,re.I) or not re.search(
                r"(?<!\d)"+re.escape(rendered_cik)+r"(?!\d)",text):
            raise ValueError("The reviewed rendering must include the SEC form and registrant CIK.")
    else:
        parser = _Text()
        parser.feed(decoded)
        parser.close()
        text = " ".join("".join(parser.parts).split())
    terms,effective = (" ".join(v.split()) for v in (terms,effective))
    ratio = rf"(?<![\d.,]){new_units}(?:-for-|\s+for\s+|:){old_units}(?![\d.,]\d|\d)"
    if (not re.search(r"\b"+re.escape(ticker)+r"\b",text) or not re.search(ratio,terms,re.I) or
            not re.search(r"\bsplit\b",terms,re.I) or text.count(terms)!=1 or text.count(effective)!=1 or
            not any(v in effective for v in (day.isoformat(),f"{day:%B} {day.day}, {day.year}"))):
        raise ValueError("Check the symbol, exact ratio and reviewed effective date against this filing.")
    return [dict(locator="reviewed/"+k,text=v) for k,v in (("ratio",terms),("effective",effective))]


def register(conn,ticker,accession,effective_day,new_units,old_units,terms,effective,*,rendering=None):
    """Operator confirmation of reviewed terms. Never derive trading dates from press-release keywords."""
    import exchange_calendars as calendars
    from . import watch_sources
    listing = _listing(conn,ticker,accession)
    key,binding,cik,url,published = listing
    day = date.fromisoformat(effective_day)
    today = datetime.fromisoformat(now()).astimezone(_ET).date()
    if (not today<day<=today+timedelta(days=730) or not calendars.get_calendar(
            "XNYS",start=day-timedelta(days=6),end=day+timedelta(days=6)).is_session(str(day))):
        raise ValueError("Select an upcoming exchange session within two years.")
    expected = instant(datetime.combine(day+timedelta(days=1),time(5,15),_ET).isoformat())
    if rendering is None:
        raw = watch_sources.get_bytes(url,limit=6_000_000)
        origin = "split_notice"
    else:
        source,_,raw = rendering.partition(b"\n")
        if source.rstrip(b"\r")!=url.encode() or len(rendering)>6_000_000:
            raise ValueError("The first line must match the SEC primary URL in the filing index.")
        origin = "split_rendering"
    quotes = passages(raw,ticker,day,new_units,old_units,terms,effective,
                      rendered_cik=cik if rendering is not None else None)
    stamp = now()
    with write(conn):
        if _listing(conn,ticker,accession)!=listing or datetime.fromisoformat(stamp).astimezone(_ET).date()>=day:
            raise ValueError("The effective date or assignment has changed.")
        title = ticker+" · 8-K · "+accession+(" · 已复核的公开页面文本" if rendering is not None else "")
        saved = evidence.capture(conn,source_url=url,instrument_id=key,origin=origin,
                raw=raw,title=title,retention="full" if conn.execute(
                "PRAGMA database_list").fetchone()[2] else "excerpt",published_at=published,received_at=stamp,
                passages=quotes)
        refs = saved["passage_ids"]
        prior = conn.execute("""SELECT * FROM share_splits WHERE instrument_id=? AND binding=?
                             AND (accession=? OR (effective_day=? AND withdrawn_at IS NULL))""",
                             (key,binding,accession,str(day))).fetchone()
        if prior:
            if (prior["withdrawn_at"] or prior["accession"]!=accession or prior["effective_day"]!=str(day) or
                    (prior["new_units"],prior["old_units"],prior["terms_ref"],prior["date_ref"])!=(new_units,old_units,*refs)):
                raise ValueError("A different review already exists. Verify the newer SEC filing first.")
        else:
            conn.execute("INSERT INTO share_splits VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                         (key,binding,cik,accession,str(day),new_units,old_units,stamp,expected,*refs))
    return dict(ticker=ticker,accession=accession,effective_day=str(day),expected_at=expected,inputs=refs,origin=origin)


def withdraw(conn,accession,reason):
    if not reason.strip() or len(reason)>500:
        raise ValueError("Provide a reason for withdrawing the check.")
    with write(conn):
        if conn.execute("UPDATE share_splits SET withdrawn_at=?,withdrawal_reason=? WHERE accession=? AND withdrawn_at IS NULL",
                        (now(),reason.strip(),accession)).rowcount!=1:
            raise ValueError("Choose one active split notice.")
    return dict(withdrawn=accession)


def _valid_identity(conn,who,row):
    if who.get("cik"):
        return who["cik"]==row["issuer_cik"] and who["resolution_status"]=="resolved"
    target = funds._target(conn,who) if funds.eligible(who) else None
    return bool(target and not target["series"] and target["cik"]==row["issuer_cik"])


def guard(conn,subject,binding,previous,current,stamp,data,prior):
    """Compare the re-served earlier close to the edition actually retained before the ex-date."""
    row = conn.execute("""SELECT * FROM share_splits WHERE instrument_id=? AND binding=? AND effective_day=?
        AND registered_at<=? AND (withdrawn_at IS NULL OR withdrawn_at>?)""",
        (subject["id"],binding,current,stamp,stamp)).fetchone()
    if not row:
        return
    result = dict(state="unverified",accession=row["accession"],new_units=row["new_units"],
                  old_units=row["old_units"],effective_day=current,inputs=[row["terms_ref"],row["date_ref"]])
    if (prior and data["status"]=="ready" and _valid_identity(conn,subject,row)
            and datetime.fromisoformat(prior["received_at"]).astimezone(_ET)<datetime.combine(
                date.fromisoformat(current),time(9,30),_ET)):
        old = json.loads(prior["data"])
        with localcontext() as ctx:
            ctx.prec = 56
            original = Decimal(old["close"])
            expected = original*row["old_units"]/row["new_units"]
            repeated = Decimal(data["previous_close"])
            tolerance = max(Decimal("0.005"),expected*Decimal("0.0005"))
            result.update(before=str(original),expected=f"{expected:.6f}",repeated=str(repeated),
                          previous_day=previous,before_received=prior["received_at"],source_ref=old["inputs"][1])
            # If both bases are indistinguishable at quote precision, neither is verified.
            if abs(expected-repeated)<=tolerance and abs(original-repeated)>tolerance:
                result["state"] = "consistent"
    data["split_check"] = result
    if result["state"]!="consistent":
        data.update(status="adjustment_check",reason="拆并股前收口径尚未核实，暂停涨跌幅、排名和异常判断。",
                    unusual=False,rank=None,change_pct=None,excess_pp=None,check_adjustment=True)


def checks(conn,stamp,subject=None):
    from . import session_prices
    cases = conn.execute("""SELECT s.*,d.source_url,d.origin FROM share_splits s JOIN passages p ON p.id=s.terms_ref
        JOIN documents d ON d.id=p.document_id WHERE s.registered_at<=?
        AND (s.withdrawn_at IS NULL OR s.withdrawn_at>?)
        AND (? IS NULL OR s.instrument_id=?) ORDER BY s.effective_day""",
        (stamp,stamp,subject["id"] if subject else None,subject["id"] if subject else None)).fetchall()
    if not cases:
        return []
    active = {s["id"]:s for s in ([subject] if subject else universe.active_instruments(conn))}
    out = []
    for notice in cases:
        who = active.get(notice["instrument_id"])
        if not who or session_prices._binding(who)!=notice["binding"] or not _valid_identity(conn,who,notice):
            continue
        record = conn.execute("""SELECT received_at,json_extract(data,'$.split_check') AS response
            FROM session_prices WHERE instrument_id=? AND binding=? AND trading_day=? AND received_at<=?
            AND json_extract(data,'$.split_check.accession')=? ORDER BY received_at DESC LIMIT 1""",
            (who["id"],notice["binding"],notice["effective_day"],stamp,notice["accession"])).fetchone()
        pending = "planned" if stamp<notice["expected_at"] else (
                  "waiting" if stamp<agent_tasks.shift(notice["expected_at"],3600) else "missing")
        obj = {k:notice[k] for k in ("accession","source_url","new_units","old_units","effective_day",
                                     "registered_at","expected_at","terms_ref","date_ref")}
        obj.update(ticker=who["ticker"],state=pending,origin=notice["origin"])
        if record:
            obj.update(json.loads(record["response"]),checked_at=record["received_at"])
        out.append(obj)
    return out

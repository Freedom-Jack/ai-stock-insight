"""Freeze a descriptive revenue comparison against an accepted, dated membership."""

import json
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction

from . import evidence
from .db import instant, is_fixture, now, uid, write

METHOD = "reported-quarterly-revenue-and-operating-margin.v2"
SCHEMA = """
CREATE TABLE selection_editions(
    id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES watchlist_sources,
    cutoff TEXT NOT NULL, quarter_end TEXT NOT NULL, peers TEXT NOT NULL, method TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES watchlist_snapshots, created_at TEXT NOT NULL, body TEXT NOT NULL,
    UNIQUE(source_id,cutoff,quarter_end,peers,method)
);
"""


class MissingPeriod(ValueError):
    """No compatible observation for the requested metric and fiscal window."""


def _disclosure(cell):
    fact = cell["financial"]
    result = {key: cell[key] for key in ("id", "document_id", "version_hash", "locator", "source_url", "received_at", "retention")}
    result.update({k: fact[k] for k in ("period_start", "period_end", "unit", "value")})
    result["public_at"] = cell["filing_public_at"]
    result["effective_public_at"] = cell["first_public_at"]
    result["provenance"] = ("Synthetic fixture" if cell["fixture"] else
                            "Retrospectively reconstructed from the filed source" if cell["origin"] == "historical_filing"
                            else "Captured primary source")
    result["accession"] = fact.get("accession")
    result["original_url"] = cell["source_url"]
    result["metric"] = fact["metric"]
    result["normalized_value"] = str(_amount(fact))
    if result["accession"] and cell["origin"] in ("sec","sec_operating"):
        acc = result["accession"]
        issuer = int(fact["company"][3:])
        result["original_url"] = f"https://www.sec.gov/Archives/edgar/data/{issuer}/{acc.replace('-', '')}/{acc}-index.htm"
    return result


def _amount(fact):
    amount = Fraction(Decimal(fact["value"]))
    if fact["metric"]=="operating_margin":
        return amount * (100 if fact["unit"].lower()=="ratio" else 1)
    return amount * 10**evidence._money_scale(fact)


def _percent(value):
    with localcontext() as ctx:
        ctx.prec = 100
        return format((Decimal(value.numerator)/Decimal(value.denominator)).quantize(Decimal("0.0001")),"f")


def _period_cell(cells, anchor, cik, metric="revenue"):
    candidates = []
    for cell in cells:
        fact = cell["financial"]
        if not evidence.supports_actual(fact, cik) or (
                fact["metric"],fact["duration"],fact["basis"],fact["share_basis"]
        ) != (metric, "standalone_quarter", "US GAAP", "total"):
            continue
        if ((metric!="operating_margin" and fact.get("currency")!="USD")
                or fact.get("scope","consolidated") not in ("consolidated","entity","company","total")
                or fact.get("segment") or fact.get("dimensions") or fact.get("segment_id")
                or fact.get("consolidated") is False
                or (metric=="operating_margin" and not fact.get("scope") and fact.get("consolidated") is not True)):
            continue
        start, end = evidence._period(fact)
        if abs((end-anchor).days) <= 7 and 80 <= (end-start).days+1 <= 100:
            candidates.append(cell)
    if not candidates:
        raise MissingPeriod(f"No comparable standalone US GAAP {metric.replace('_',' ')} ending within 7 days of {anchor} held at cutoff.")
    periods = {(c["financial"]["period_start"], c["financial"]["period_end"]) for c in candidates}
    if len(periods) != 1:
        raise ValueError("Several distinct fiscal periods match this quarter.")
    def publication(c):
        return (c["filing_public_at"] or c["available_at"])[:10]
    day = max(publication(c) for c in candidates)
    latest = [c for c in candidates if publication(c) == day]
    amounts = {_amount(c["financial"]) for c in latest}
    if len(amounts) != 1:
        raise ValueError("Primary disclosures for this fiscal period disagree on the same publication date.")
    return max(latest, key=lambda c: (c["received_at"], c["id"]))


def held(db, instrument, cutoff, *, all_versions=False):
    identity = db.execute("""SELECT cik FROM listing_issuer_history h JOIN commits c ON c.seq=h.commit_seq
             WHERE instrument_id=? AND observed_at<=? AND c.committed_at<=?
             ORDER BY observed_at DESC,commit_seq DESC LIMIT 1""", (instrument,cutoff,cutoff)).fetchone()
    if not identity or not identity["cik"]:
        raise ValueError("No verified issuer identity at cutoff.")
    cik = identity["cik"]
    index = db.execute("""SELECT d.id FROM documents d JOIN commits c ON c.seq=d.commit_seq
        WHERE d.instrument_id=? AND d.origin='sec_index' AND d.received_at<=? AND c.committed_at<=?
        ORDER BY d.commit_seq DESC LIMIT 1""",(instrument,cutoff,cutoff)).fetchone()
    sic = None
    if index:
        try:
            directory=json.loads(evidence.document_bytes(db,instrument,index["id"]))
            if str(directory.get("cik","")).zfill(10)==cik:
                sic=directory.get("sic")
        except (ValueError,OSError):
            pass
    acceptance = dict(db.execute("""SELECT v.external_id,v.published FROM disclosure_versions v
        JOIN evidence_passages p ON p.id=v.passage_id JOIN documents d ON d.id=p.document_id
        JOIN commits c ON c.seq=d.commit_seq JOIN source_checks sc ON sc.id=v.check_id
        WHERE v.instrument_id=? AND v.route='sec_index' AND v.precision='instant' AND v.first_seen<=?
        AND c.committed_at<=? AND sc.status='ok' AND sc.finished_at<=? ORDER BY d.commit_seq""",
        (instrument,cutoff,cutoff,cutoff)))
    cells = []
    for row in db.execute("""WITH held AS (
           SELECT d.*,row_number() OVER(PARTITION BY d.origin,d.source_url ORDER BY d.commit_seq DESC) AS version
           FROM documents d JOIN commits c ON c.seq=d.commit_seq WHERE d.instrument_id=? AND d.fixture=?
           AND d.received_at<=? AND c.committed_at<=?
           AND (d.fixture OR d.origin IN ('sec','sec_operating','issuer','msft_release','sec_filing','historical_filing','forecast_filing','forecast_release'))
           AND NOT EXISTS(SELECT 1 FROM source_checks sc WHERE sc.document_id=d.id AND sc.status='ok'
                          GROUP BY sc.document_id HAVING min(sc.finished_at)>?))
           SELECT p.id,p.locator,p.available_at,p.financial,d.id AS document_id,d.version_hash,
           d.origin,d.source_url,d.received_at,d.published_at,d.fixture,d.retention FROM evidence_passages p
           JOIN held d ON d.id=p.document_id WHERE (d.version=1 OR ?) AND p.financial IS NOT NULL AND p.available_at<=?""",
                          (instrument,is_fixture(db),cutoff,cutoff,cutoff,all_versions,cutoff)):
        cell = dict(row)
        cell["financial"] = json.loads(cell["financial"])
        if sic:
            cell["financial"]["sic"]=sic
        fact=cell["financial"]
        source_time=cell["published_at"]
        publication=acceptance.get(fact.get("accession")) or fact.get("filed") or source_time
        if (source_time and len(source_time)>10 and publication and len(publication)==10
                and source_time[:10]==publication and cell["origin"] not in ("sec","sec_operating")):
            publication=source_time
        cell["filing_public_at"]=publication
        first=fact.get("first_matching_filed")
        first_accession=fact.get("first_matching_accession")
        cell["first_public_at"]=(acceptance.get(first_accession) or
            (publication if not first or first==fact.get("filed") and first_accession in (None,fact.get("accession")) else first))
        if publication and (publication[:10] > cutoff[:10] or (len(publication)>10 and instant(publication)>cutoff)):
            continue
        cells.append(cell)
    return cik,cells


def _revenue(cells, cik, anchor):
    previous_year = anchor.replace(year=anchor.year-1, day=28 if anchor.month==2 and anchor.day==29 else anchor.day)
    current = _period_cell(cells, anchor, cik)
    prior = _period_cell(cells, previous_year, cik)
    if Decimal(prior["financial"]["value"]) <= 0:
        raise ValueError("Prior-year revenue must be positive.")
    compared = evidence.compare_current(current, prior, "period_trend")
    ratio = Fraction(Decimal(compared["current_value"])) / Fraction(Decimal(compared["baseline_value"])) - 1
    with localcontext() as ctx:
        ctx.prec = 80
        percent = format((100 * Decimal(ratio.numerator) / Decimal(ratio.denominator)).quantize(Decimal("0.0001")), "f")
    start, end = evidence._period(current["financial"])
    old_start, old_end = evidence._period(prior["financial"])
    days, prior_days = (end-start).days+1, (old_end-old_start).days+1
    review = (f"Periods contain {days} and {prior_days} days. Check the extra selling days."
              if days != prior_days else "Both cells are consolidated revenue. Check the acquisition note before attributing growth to organic sales.")
    return ratio, {"cik": cik, "current": _disclosure(current), "prior": _disclosure(prior), "growth": percent,
                   "review": review, "next_evidence": "A revised filing for either cited period can change this rank."}


def margin(cells, cik, anchor):
    if any(str(c["financial"].get("sector","")).casefold() in ("financial","financials","financial services")
           or str(c["financial"].get("sic",""))[:1]=="6" and len(str(c["financial"]["sic"]))==4 for c in cells):
        raise ValueError("Operating comparison is scoped to nonfinancial issuers.")
    try:
        revenue = _period_cell(cells,anchor,cik)
    except MissingPeriod:
        revenue = None
    if revenue and _amount(revenue["financial"])<=0:
        raise ValueError("Operating margin requires strictly positive consolidated revenue.")
    try:
        profit = _period_cell(cells,anchor,cik,"operating_income")
    except MissingPeriod:
        profit = None
    try:
        reported = _period_cell(cells,anchor,cik,"operating_margin")
    except MissingPeriod:
        reported = None
    if revenue and profit:
        if evidence._period(revenue["financial"])!=evidence._period(profit["financial"]):
            raise ValueError("Revenue and operating income refer to different fiscal periods.")
        rate = 100*_amount(profit["financial"])/_amount(revenue["financial"])
        sources = [profit,revenue]
        if reported:
            fact = reported["financial"]
            if evidence._period(fact)!=evidence._period(revenue["financial"]):
                raise ValueError("Reported and derived operating margins refer to different fiscal periods.")
            dates = [(c["filing_public_at"] or c["available_at"])[:10] for c in [*sources,reported]]
            if dates[2]>max(dates[:2]):
                sources,rate=[reported],_amount(fact)
            elif dates[2]==max(dates[:2]):
                resolution=Fraction(10)**Decimal(fact["value"]).as_tuple().exponent
                if fact["unit"].casefold()=="ratio":
                    resolution*=100
                if abs(rate-_amount(fact))>resolution/2:
                    raise ValueError("The reported operating margin disagrees with operating income divided by revenue at the reported precision.")
    elif reported:
        if revenue and evidence._period(revenue["financial"])!=evidence._period(reported["financial"]):
            raise ValueError("Reported operating margin and revenue refer to different fiscal periods.")
        sources,rate = [reported],_amount(reported["financial"])
    else:
        raise MissingPeriod("No comparable consolidated operating margin or complete pair of operating income and revenue.")
    start,end=evidence._period(sources[0]["financial"])
    return rate,{"percent":_percent(rate),"period_start":start.isoformat(),"period_end":end.isoformat(),
                 "inputs":[_disclosure(c) for c in sources],"derived":len(sources)==2}


def _margin_change(cells,cik,anchor):
    prior_anchor=anchor.replace(year=anchor.year-1,day=28 if (anchor.month,anchor.day)==(2,29) else anchor.day)
    current,first=margin(cells,cik,anchor)
    previous,second=margin(cells,cik,prior_anchor)
    periods = [evidence._period(p) for p in (first,second)]
    if abs(((periods[0][1]-periods[0][0])-(periods[1][1]-periods[1][0])).days)>7:
        raise ValueError("Standalone fiscal quarter durations differ by more than seven days.")
    change = current-previous
    return change,{"change":_percent(change),"current":first,"prior":second}


def _rank(rows,scores,key):
    ranks = {}
    for place,score in enumerate(sorted(scores.values(),reverse=True),1):
        ranks.setdefault(score,place)
    for row in rows:
        if row["position"] in scores:
            row[key] = ranks[scores[row["position"]]]


def freeze(db, source, end, cutoff=None, peers=""):
    clock = instant(now())
    boundary = instant(cutoff) if cutoff else clock
    anchor = date.fromisoformat(end)
    if not 1901 <= anchor.year <= 9998 or anchor.isoformat() != end or end > boundary[:10] or boundary > clock:
        raise ValueError("Choose an elapsed quarter and cutoff.")
    selected = sorted(set(s.strip().upper() for s in peers.split(",") if s.strip()))
    requested = json.dumps(selected)
    with write(db):
        existing = db.execute("""SELECT id FROM selection_editions WHERE source_id=? AND cutoff=? AND quarter_end=?
                AND peers=? AND method=?""", (source,boundary,end,requested,METHOD)).fetchone()
        if existing:
            return existing["id"]
        snapshot = db.execute("""SELECT id,accepted_at FROM watchlist_snapshots s JOIN commits c ON c.seq=s.commit_seq
                WHERE source_id=? AND state='complete' AND accepted_at<=? AND c.committed_at<=?
                ORDER BY accepted_at DESC,commit_seq DESC LIMIT 1""", (source,boundary,boundary)).fetchone()
        if not snapshot:
            raise ValueError("No accepted version of this list existed at cutoff.")
        members = list(db.execute("SELECT * FROM accepted_members WHERE snapshot_id=? ORDER BY position", (snapshot["id"],)))
        if selected:
            for symbol in selected:
                if sum(symbol == m["label"].upper() for m in members) != 1:
                    raise ValueError("Each selected symbol must identify one member of this list at cutoff.")
            members = [m for m in members if m["label"].upper() in selected]
        rows, scores, margins = [], {}, {}
        for member in members:
            row = {"instrument_id": member["instrument_id"], "label": member["label"], "position": member["position"]}
            try:
                cik,cells = held(db,member["instrument_id"],boundary)
            except ValueError as exc:
                row.update(gap=str(exc),margin_gap=str(exc))
                rows.append(row)
                continue
            row["cik"]=cik
            codes={str(c["financial"]["sic"]) for c in cells if c["financial"].get("sic")}
            row["industry_scope"]="Filed SIC "+", ".join(sorted(codes)) if codes else "Issuer industry not supplied. Verify that this company is a nonfinancial peer."
            try:
                score, details = _revenue(cells,cik,anchor)
                scores[member["position"]] = score
                row.update(details)
            except ValueError as exc:
                row["gap"] = str(exc)
            try:
                margins[member["position"]],row["margin"] = _margin_change(cells,cik,anchor)
            except ValueError as exc:
                row["margin_gap"] = str(exc)
            rows.append(row)
        _rank(rows,scores,"rank")
        _rank(rows,margins,"margin_rank")
        after_ranked = len(scores) + 1
        rows.sort(key=lambda r: (r.get("rank",after_ranked),r["position"]))
        result = {"rows":rows, "comparable":len(scores),"margin_comparable":len(margins), "total":len(rows), "accepted_at":snapshot["accepted_at"]}
        edition = uid("selection")
        db.execute("INSERT INTO selection_editions VALUES(?,?,?,?,?,?,?,?,?)",
                   (edition,source,boundary,end,requested,METHOD,snapshot["id"],clock,json.dumps(result)))
        return edition


def read(db, edition):
    row = db.execute("SELECT * FROM selection_editions WHERE id=?", (edition,)).fetchone()
    if not row:
        raise ValueError("Unknown peer comparison.")
    result = dict(row)
    result.update(json.loads(result.pop("body")))
    return result


def library(db, query="", page=0):
    rows = db.execute("""SELECT s.id,s.source_id,s.quarter_end,s.cutoff,
        (SELECT group_concat(json_extract(r.value,'$.label'), ' / ') FROM json_each(s.body,'$.rows') r) symbols
        FROM selection_editions s WHERE instr(lower(s.source_id),lower(?)) OR EXISTS
        (SELECT 1 FROM json_each(s.body,'$.rows') r
         LEFT JOIN instruments i ON i.id=json_extract(r.value,'$.instrument_id')
         LEFT JOIN companies c ON c.id=i.company_id
         WHERE instr(lower(json_extract(r.value,'$.label')),lower(?)) OR instr(lower(c.name),lower(?)))
        ORDER BY s.created_at DESC,s.id LIMIT 30 OFFSET ?""", (query,query,query,page*30))
    return list(rows)

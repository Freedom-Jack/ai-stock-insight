"""Public filing calculations. Inputs are locators in the frozen case, never agent-entered values."""
import hashlib
import io
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit

from . import evidence, public_sources, research_queries
from .db import now, write


def import_copy(conn,path,issuer,accession,source_url,sha256):
    """Local operator imports a checked, public issuer copy. A PDF URL is never fetched."""
    try:
        from pypdf import PdfReader
        from pypdf.constants import UserAccessPermissions
        from pypdf.errors import PdfReadError
    except ImportError:
        raise ValueError("Install the filings extra to read checked PDF copies.") from None
    url = urlsplit(source_url)
    if url.scheme!="https" or not url.hostname or "." not in url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Supply the public HTTPS document address without credentials or parameters.")
    event = conn.execute("""SELECT * FROM event_versions WHERE source_id=? AND external_id=? AND kind='filing'
        AND published_at<=? ORDER BY version DESC LIMIT 1""", ("sec:"+issuer,accession,now())).fetchone()
    if not event:
        raise ValueError("Match the copy to an existing issuer filing and accession first.")
    with path.open("rb") as file:
        raw = file.read(25_000_001)
    if len(raw)>25_000_000 or not raw.startswith(b"%PDF-") or hashlib.sha256(raw).hexdigest()!=sha256:
        raise ValueError("The document must match the checked PDF and fit the archive limit.")
    try:
        pdf = PdfReader(io.BytesIO(raw))
        if pdf.is_encrypted and not (pdf.user_access_permissions or 0) & UserAccessPermissions.EXTRACT:
            raise ValueError("This document does not permit text extraction.")
        if not 1<=len(pdf.pages)<=500:
            raise ValueError("Unsupported PDF page count.")
        pages = []
        for i,page in enumerate(pdf.pages,1):
            text = " ".join(page.extract_text().split())
            if text:
                pages.append(dict(text=text,locator=f"PDF p.{i} · {accession}"))
    except PdfReadError:
        raise ValueError("The document must be readable without a password.") from None
    with write(conn):
        saved = evidence.capture(conn,issuer_cik=issuer,title=event["title"]+" · "+accession+" · IR PDF",
                                 raw=raw,retention="full",origin="issuer_pdf",source_url=source_url,passages=pages)
        conn.execute("INSERT OR IGNORE INTO filing_copies VALUES(?,?,?)",
                     (saved["document_id"],event["event_id"],event["version"]))
    return dict(document_id=saved["document_id"],pages=len(pages),accession=accession,
                sec_accepted_at=event["published_at"],pdf_publication_time=None)


MONTHS = "January February March April May June July August September October November December".split()
NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,12})(?:\.[0-9]{1,6})?"
CURRENCY = rf"\$\s*({NUMBER})\s+(million|billion)\b"


def _decimal(value):
    return Decimal(value.replace(",",""))


def _million(number,scale):
    return _decimal(number)*(1000 if scale.lower()=="billion" else 1)


def _schedule(p,line):
    text = " ".join(p["text"].split())
    if p["origin"] not in ("issuer_pdf","sec_filing") or not p.get("accepted_at") or not p["issuer_cik"]:
        raise ValueError("Use an identified periodic disclosure with an acceptance time.")
    # A remainder, named full years and the final open bucket. Do not merge the remainder
    # with a full fiscal year or guess how to redistribute a changed tail bucket.
    header = r"\bas of ([A-Za-z]+) (\d{1,2}), (\d{4})\b[^:]{0,70}:?\s*Remainder of ((?:\d{4} ){1,10}\d{4}) and thereafter Total \(In (billions?|millions?)\) "
    cells = rf"(?:\s+\$\s*(?:{NUMBER}|—)(?![\d,.])){{3,12}}"
    matches = list(re.finditer(header+re.escape(line)+f"({cells})",text,re.I))
    if len(matches)!=1:
        raise ValueError("A single labeled USD row with period, unit, fiscal years and total is required.")
    match = matches[0]
    month,day,year,labels,scale,amounts = match.groups()
    as_of = date(int(year),MONTHS.index(month.title())+1,int(day))
    if as_of.isoformat()>p["accepted_at"][:10]:
        raise ValueError("A schedule cannot postdate its disclosure.")
    years = list(map(int,labels.split()))
    if years!=list(range(years[0],years[0]+len(years))):
        raise ValueError("Nonconsecutive maturity buckets.")
    values = [_million(v,scale.lower().rstrip("s")) if v!="—" else Decimal(0)
              for v in re.findall(rf"\$\s*({NUMBER}|—)", amounts)]
    if (len(values)!=len(years)+1 or sum(values[:-1])!=values[-1] or
            re.match(r"\s*\$",text[match.end():])):
        raise ValueError("Maturity buckets do not reconcile exactly with the total.")
    labels = [str(i) for i in years]
    labels[0] += " remainder"
    labels[-1] += "+"
    return dict(period=as_of.isoformat(),accepted_at=p["accepted_at"],source=p["id"],buckets=dict(zip(labels,values)),
                total=values[-1],issuer=p["issuer_cik"],fiscal_year=years[0])


def _expense(p,period):
    text = " ".join(p["text"].split())
    # Match the first (standalone) amount of both paired GAAP disclosures. Reject unclear periods.
    quarter = rf"(?: and {CURRENCY})? for the (first|second|third|fourth) quarter(?: and .{{1,64}}?)? of fiscal year {period['fiscal_year']}\b"
    amounts = []
    for label in (r"provisions for inventory and excess inventory purchase obligations totaled ",r"provision release of "):
        matches = list(re.finditer(label+CURRENCY+quarter,text,re.I))
        if len(matches)!=1:
            raise ValueError("Need the same fiscal year's single-quarter provision and release on one page.")
        m = matches[0]
        amounts.append((_million(m[1],m[2]),m[5].lower()))
    if amounts[0][1]!=amounts[1][1]:
        raise ValueError("Provision and release are not from the same quarter.")
    return dict(provision=amounts[0][0],release=amounts[1][0],net=amounts[0][0]-amounts[1][0],
                quarter=amounts[0][1],source=p["id"])


def _numbers(data):
    if isinstance(data,dict):
        return {k:_numbers(v) for k,v in data.items()}
    return format(data,"f") if isinstance(data,Decimal) else data


def maturities(spec,read):
    before,after = read(spec.before.schedule),read(spec.after.schedule)
    a,b = _schedule(before,spec.line),_schedule(after,spec.line)
    if (a["issuer"]!=b["issuer"] or a["period"]>=b["period"] or a["accepted_at"]>=b["accepted_at"]
            or before["document_id"]==after["document_id"]):
        raise ValueError("Two successive periods for the same issuer in public order are required.")
    delta = b["total"]-a["total"]
    same_buckets = a["buckets"].keys()==b["buckets"].keys()
    result = dict(line=spec.line,unit="USD million",before=a,after=b,delta=delta,
                  delta_pct=round(delta*100/a["total"],4) if a["total"] else None,
                  bucket_deltas={k:v-a["buckets"][k] for k,v in b["buckets"].items()} if same_buckets else None,
                  warning="合约总额有别于损失或实际现金付款。期限不同的尾档不可直接拆分。")
    if bool(spec.before.provision)!=bool(spec.after.provision):
        raise ValueError("Supply both single-quarter pages or neither.")
    if spec.before.provision:
        for original,part,period in ((before,spec.before,a),(after,spec.after,b)):
            page = read(part.provision)
            if page["document_id"]!=original["document_id"]:
                raise ValueError("Use the matching quarter's own original.")
            period["expense"] = _expense(page,period)
        quarters = ["first","second","third","fourth"]
        def index(x):
            return 4*x["fiscal_year"]+quarters.index(x["expense"]["quarter"])
        if index(b)!=index(a)+1 or not 70<=(date.fromisoformat(b["period"])-date.fromisoformat(a["period"])).days<=110:
            raise ValueError("Require adjacent fiscal quarters for expense comparison.")
        result["net_change"] = b["expense"]["net"]-a["expense"]["net"]
    if spec.earlier_release:
        earlier = _schedule(read(spec.earlier_release),spec.line)
        if (earlier["issuer"]!=b["issuer"] or earlier["period"]!=b["period"] or
                not a["accepted_at"]<earlier["accepted_at"]<b["accepted_at"]):
            raise ValueError("Check the issuer, period and acceptance order of the earlier disclosure.")
        result.update(earlier=earlier,unchanged_since_earlier=earlier["buckets"]==b["buckets"])
    return _numbers(result)


def _filing_summary(root):
    owners = []
    for owner in root.findall("reportingOwner"):
        code = owner.findtext("reportingOwnerId/rptOwnerCik","")
        if not re.fullmatch(r"[0-9]{1,10}",code):
            raise ValueError("Missing reporting owner identity.")
        owners.append(code.zfill(10))
    lines = []
    for i,row in enumerate(root.findall("nonDerivativeTable/nonDerivativeTransaction"),1):
        code = row.findtext("transactionCoding/transactionCode","").strip().upper()
        if not re.fullmatch("[A-Z]",code):
            raise ValueError("Invalid Form 4 transaction code.")
        disposition = row.findtext("transactionAmounts/transactionAcquiredDisposedCode/value")
        if (code=="S" and disposition!="D") or (code=="P" and disposition!="A"):
            raise ValueError("Inconsistent Form 4 direction.")
        footnotes = sorted({node.get("id") for node in row.iter("footnoteId") if node.get("id")})
        lines.append(dict(position=i,code=code,transaction_date=row.findtext("transactionDate/value"),
                          direct_or_indirect=row.findtext("ownershipNature/directOrIndirectOwnership/value"),
                          shares=row.findtext("transactionAmounts/transactionShares/value"),
                          remaining=row.findtext("postTransactionAmounts/sharesOwnedFollowingTransaction/value"),
                          footnotes=footnotes))
    return dict(owners=sorted(set(owners)),rows=lines,
                plan_box=root.findtext("aff10b5One","").strip().lower() in ("1","true"),
                derivative_lines=len(root.findall("derivativeTable/derivativeTransaction")))


def ownership(conn,job,spec,read):
    index = read(spec.index)
    issuer = job["issuer_cik"]
    if (not issuer or index["origin"]!="sec_disclosures" or index["retention"]!="full"
            or not index["locator"].startswith("recent-columns-v1[")):
        raise ValueError("Select an original, issuer-scoped Form 4 submissions index.")
    query = research_queries.Disclosures.model_validate(dict(form="4",start_date=spec.start_date,end_date=spec.end_date),
                                                        context=job)
    if query.end_date>=min(index["received_at"],job["cutoff"])[:10]:
        raise ValueError("Use completed UTC days preceding the index receipt and cutoff.")
    expected, rows = public_sources.disclosure_index(issuer,job["cutoff"],query,
                                      evidence.original(conn,index["version_hash"]),index["received_at"])
    if expected["title"]!=index["title"] or expected["source_url"]!=index["source_url"]:
        raise ValueError("The window must match the frozen original disclosure index.")
    if len(rows)>20:
        raise ValueError("The disclosure selector covers up to 20 filings. Choose smaller completed date windows.")
    if len(set(r["external_id"] for r in rows))!=len(rows):
        raise ValueError("Nonunique accession in the index.")
    results,missing,amendments = [],[],[]
    codes,owners,sellers,buyers = Counter(),set(),set(),set()
    ambiguous = 0
    for item in rows:
        ident = item["external_id"]
        if item["form"]!="4":
            amendments.append(ident)
            continue
        matches = conn.execute("""SELECT p.id,d.version_hash FROM documents d JOIN passages p ON d.id=p.document_id
            WHERE d.issuer_cik=? AND d.source_url=? AND d.origin='sec_disclosures' AND d.retention='full'
            AND d.published_at=? AND d.received_at<=? AND p.available_at<=? AND d.seq<=?
            AND p.locator='/ownershipDocument/reportingOwner[1]' ORDER BY d.seq""",
            (issuer,item["url"],item["published_at"],job["cutoff"],job["cutoff"],job["frozen_seq"])).fetchall()
        if not matches or len({r["version_hash"] for r in matches})!=1:
            missing.append(ident)
            continue
        source = read(matches[0]["id"])
        root = public_sources.ownership_root(issuer,"4",evidence.original(conn,source["version_hash"]))
        record = _filing_summary(root)
        record.update(accession=ident,source=source["id"],accepted_at=item["published_at"])
        owners.update(record["owners"])
        activity = Counter(row["code"] for row in record["rows"])
        codes.update(activity)
        if len(record["owners"])!=1:
            ambiguous+=1
        else:
            if activity["S"]:
                sellers.update(record["owners"])
            if activity["P"]:
                buyers.update(record["owners"])
        results.append(record)
    return dict(sample=dict(eligible=len(rows),observed=len(results),denominator_passage_id=spec.index),
                codes=dict(codes),filings=results,amendments=amendments,missing=missing,joint_filings=ambiguous,
                distinct_filers=len(owners),single_owner_sellers=len(sellers),single_owner_buyers=len(buyers),
                holder_population=None,news_lead_minutes=None,concentration=None,
                warning="分母仅为近期索引可见的申报数。多人合报、修订和衍生品单列。交易计划勾选适用于整份表，逐笔还须查脚注。缺持有人总体、历史基线及同期新闻，无法估计集中度与预警提前量。")

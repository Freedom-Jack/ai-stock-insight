"""Bounded SEC fund projections. Series portfolios are distinct from a personal account."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, localcontext
import json
import re
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from .db import instant
from .evidence import _number


DIRECTORY = "https://www.sec.gov/files/company_tickers_mf.json"
SCALE = 100_000_000
_NPORT = "{http://www.sec.gov/edgar/nport}"
_ATOM = "{http://www.w3.org/2005/Atom}"


def directory(raw):
    source = json.loads(raw)
    keys = ["cik","seriesId","classId","symbol"]
    if source["fields"]!=keys or not isinstance(source["data"],list) or not 0<len(source["data"])<=120000:
        raise ValueError("Unexpected SEC series directory.")
    rows = defaultdict(list)
    for pos,row in enumerate(source["data"]):
        cik,series,share,ticker = row
        if (type(cik) is not int or not 0<cik<10**10 or not re.fullmatch(r"S[0-9]{9}",series)
                or not re.fullmatch(r"C[0-9]{9}",share) or not isinstance(ticker,str)):
            raise ValueError("Invalid SEC fund identifier.")
        rows[ticker].append(dict(cik=str(cik).zfill(10),series=series,share_class=share,
                                locator=f"/data/{pos}",text=json.dumps(row,separators=(",",":"))))
    return rows


def selector(target):
    series = target["series"]
    if series:
        if not re.fullmatch(r"S[0-9]{9}",series):
            raise ValueError("Invalid series ID.")
        return "https://www.sec.gov/cgi-bin/browse-edgar?"+urlencode(dict(
            action="getcompany",CIK=series,type="NPORT-P",count=20,output="atom"))
    if not re.fullmatch("[0-9]{10}",target["cik"]):
        raise ValueError("Invalid trust CIK.")
    return "https://data.sec.gov/submissions/CIK"+target["cik"]+".json"


def path(cik,accession):
    if not re.fullmatch(r"\d{10}-\d\d-\d{6}",accession,re.ASCII):
        raise ValueError("Invalid filing accession.")
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-','')}/"


def _xml(raw,ns,tag):
    if not 1<=len(raw)<=25_000_000 or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw or b"\0" in raw:
        raise ValueError("Unrecognized public fund source.")
    try:
        doc = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError("Invalid public fund XML.") from exc
    if doc.tag!=ns+tag:
        raise ValueError("Unexpected public fund schema.")
    for el in doc.iter():
        if el.tag.startswith(ns):
            el.tag = el.tag[len(ns):]
        elif not el.tag.startswith("{"):
            raise ValueError("Unqualified element in public fund XML.")
    return doc


def _one(el,key):
    matches = el.findall(key)
    if len(matches)!=1 or not (matches[0].text or "").strip():
        raise ValueError("Missing or ambiguous fund field "+key)
    return matches[0].text.strip()


def selection(raw,target,stamp):
    """Select the most recently posted report, then independently verify its actual series."""
    cik = target["cik"]
    if target["series"]:
        atom = _xml(raw,_ATOM,"feed")
        if _one(atom,"company-info/cik").zfill(10)!=cik:
            raise ValueError("Fund index registrant changed.")
        entries = []
        for n,entry in enumerate(atom.findall("entry"),1):
            form = _one(entry,"content/filing-type")
            if form not in ("NPORT-P","NPORT-P/A"):
                continue
            accession = _one(entry,"content/accession-number")
            folder = path(cik,accession)
            if _one(entry,"content/filing-href")!=folder+accession+"-index.htm":
                raise ValueError("Unexpected report path.")
            entries.append(dict(accession=accession,form=form,url=folder+"primary_doc.xml",
                filed=date.fromisoformat(_one(entry,"content/filing-date")).isoformat(),
                index_time=instant(_one(entry,"updated")),locator=f"entry[{n}]/content/accession-number"))
    else:
        obj = json.loads(raw)
        if (str(obj["cik"]).zfill(10)!=cik or obj["tickers"]!=[target["ticker"]]
                or obj["exchanges"]!=[target["sec_venue"]]):
            raise ValueError("Single-ticker trust identity could not be confirmed.")
        recent = obj["filings"]["recent"]
        entries = []
        for i,form in enumerate(recent["form"]):
            if form not in ("NPORT-P","NPORT-P/A","8-K","8-K/A","10-Q","10-K","10-Q/A","10-K/A"):
                continue
            accession = recent["accessionNumber"][i]
            folder = path(cik,accession)
            name = recent["primaryDocument"][i]
            if form.startswith("NPORT"):
                if name.split("/")[-1]!="primary_doc.xml":
                    raise ValueError("Unexpected N-PORT document.")
                name = "primary_doc.xml"
            elif not re.fullmatch(r"[\w.-]+\.html?",name,re.I|re.ASCII):
                raise ValueError("Unexpected trust filing path.")
            entries.append(dict(accession=accession,form=form,url=folder+name,filed=recent["filingDate"][i],
                index_time=instant(recent["acceptanceDateTime"][i]),period=recent["reportDate"][i],
                locator=f"/filings/recent/accessionNumber/{i}",items=recent["items"][i]))
    if not entries:
        raise ValueError("No eligible public fund filing.")
    if any(e["index_time"]>stamp for e in entries) or len({e["accession"] for e in entries})!=len(entries):
        raise ValueError("Invalid document timeline.")
    return sorted(entries,key=lambda e:e["index_time"],reverse=True)


def _isin(value):
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}\d",value,re.ASCII):
        return False
    digits = "".join(str(int(ch,36)) for ch in value)
    return sum(sum(divmod(int(ch)*(1+i%2),10)) for i,ch in enumerate(reversed(digits)))%10==0


def percent(q):
    return format(Decimal(q)/SCALE,".2f")


def _confirm(root,filing,target):
    if (_one(root,"headerData/submissionType")!=filing["form"] or
            root.findtext("headerData/isConfidential","false").strip().lower() not in ("false","0")):
        raise ValueError("Ineligible report type.")
    header = "headerData/filerInfo/"
    info = root.find("formData/genInfo")
    if (info is None or _one(root,header+"filer/issuerCredentials/cik").zfill(10)!=target["cik"]
            or _one(info,"regCik").zfill(10)!=target["cik"]):
        raise ValueError("Fund report registrant changed.")
    series = (info.findtext("seriesId") or "").strip()
    headers = root.findall(header+"seriesClassInfo")
    if target["series"]:
        if (len(headers)!=1 or _one(headers[0],"seriesId")!=target["series"] or
                series!=target["series"] or target["share_class"] not in
                {(node.text or "").strip() for node in headers[0].findall("classId")}):
            raise ValueError("Unconfirmed fund series or share class.")
        name = _one(info,"seriesName")
    else:
        if headers or series not in ("","N/A"):
            raise ValueError("Trust is not a unique fund.")
        name = _one(info,"regName")
    day = date.fromisoformat(_one(info,"repPdDate"))
    if (day>date.fromisoformat(filing["filed"]) or filing.get("period") not in (None,day.isoformat())):
        raise ValueError("Unconfirmed fund reporting date.")
    return name,str(day)


def portfolio(raw,filing,target):
    """Use filed weights, corroborate against net assets and retain original row positions."""
    root = _xml(raw,_NPORT,"edgarSubmission")
    name,day = _confirm(root,filing,target)
    net = _one(root,"formData/fundInfo/netAssets")
    nav = _number(net)
    items = root.findall("formData/invstOrSecs/invstOrSec")
    if nav<=0 or not 1<=len(items)<=30000:
        raise ValueError("Unusable net assets or portfolio.")
    passages = [dict(locator="/formData/genInfo/repPdDate",text=day),
                dict(locator="/formData/fundInfo/netAssets",text=net)]
    groups = Counter()
    rows,missing,other = [],0,0
    with localcontext() as ctx:
        ctx.prec = 72
        for pos,r in enumerate(items,1):
            if (r.findtext("assetCat")!="EC" or r.findtext("payoffProfile")!="Long"
                    or r.find("derivativeInfo") is not None):
                other+=1
                continue
            try:
                weight = _number(_one(r,"pctVal"))
                dollars = _number(_one(r,"valUSD"))
                if (weight<0 or dollars<0 or weight>100 or abs(weight-100*dollars/nav)>Decimal("0.01")):
                    raise ValueError("Unmatched position value.")
                quantity = int((weight*SCALE).to_integral_value())
            except ValueError:
                missing+=1
                continue
            line = dict(position=pos,issuer=_one(r,"name")[:220],label=_one(r,"title")[:240],
                        percent=percent(quantity),raw_pct=_one(r,"pctVal"))
            rows.append((quantity,line))
            codes = r.findall("identifiers/isin")
            if len(codes)==1 and _isin(code:=codes[0].get("value","")):
                groups[code]+=quantity
    rows.sort(key=lambda v:-v[0])
    first = [line for _,line in rows[:10]]
    for line in first:
        prefix=f"/formData/invstOrSecs/invstOrSec[{line['position']}]/"
        passages.extend([dict(locator=prefix+"name",text=line["issuer"]),
                         dict(locator=prefix+"pctVal",text=line.pop("raw_pct"))])
    covered = sum(groups.values())
    summary = dict(period=day,name=name[:400],series=target["series"],net_assets_usd=net,positions=len(items),
                   excluded=other,unverified=missing,equity_lines=len(rows),top=first,
                   top_pct=percent(sum(v for v,_ in rows[:10])),equity_pct=percent(sum(v for v,_ in rows)),
                   identified_pct=percent(covered),comparable=80*SCALE<=covered<=105*SCALE and not missing)
    return summary,passages,groups

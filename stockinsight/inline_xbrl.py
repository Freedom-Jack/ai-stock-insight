"""Strict, issuer-bound facts from the primary inline SEC filing."""
from io import BytesIO
import re
from xml.etree import ElementTree as ET

from . import evidence


X = "{http://www.xbrl.org/2003/instance}"
IX = "{http://www.xbrl.org/2013/inlineXBRL}"
NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
NS = {
    "dei":r"https?://xbrl\.sec\.gov/dei/\d{4}(?:-\d\d-\d\d)?",
    "us-gaap":r"https?://fasb\.org/us-gaap/\d{4}(?:-\d\d-\d\d)?",
    "ifrs-full":r"https?://xbrl\.ifrs\.org/taxonomy/\d{4}-\d\d-\d\d/ifrs-full",
}


def _title(text):
    # Only listed equity classes and depositary interests explicitly named on the cover.
    if re.search(r"\b(?:warrant|right|option|unit|preferred|debt|note|bond)s?\b",text,re.I):
        return None
    if re.search(r"\b(?:American Depositary (?:Shares?|Receipts?)|ADS|ADR)\b",text,re.I):
        return "ADR"
    if re.search(r"\b(?:common (?:shares?|stock)|ordinary shares?|capital stock|New York Registry Shares?)\b",text,re.I):
        return "STK"


def _venue(text):
    value = re.sub(r"\s+"," ",text).strip().upper().removeprefix("THE ")
    if value in ("NASDAQ","NASDAQ STOCK MARKET","NASDAQ STOCK MARKET LLC","NASDAQ GLOBAL SELECT MARKET",
                 "NASDAQ GLOBAL MARKET","NASDAQ CAPITAL MARKET"):
        return "NASDAQ"
    if value in ("NYSE","NEW YORK STOCK EXCHANGE","NEW YORK STOCK EXCHANGE LLC"):
        return "NYSE"


class Instance:
    def __init__(self, raw, issuer):
        if not 0<len(raw)<=25_000_000 or b"<!ENTITY" in raw or b"<!DOCTYPE" in raw or b"\0" in raw:
            raise ValueError("Unsupported inline filing.")
        self.ns = {}
        try:
            parser = ET.iterparse(BytesIO(raw),events=("start-ns","end"))
            seen = set()
            for event,node in parser:
                if event=="start-ns":
                    prefix,uri = node
                    if self.ns.setdefault(prefix,uri)!=uri:
                        raise ValueError("Rebound inline prefix.")
                elif ident:=node.get("id"):
                    if ident in seen:
                        raise ValueError("Duplicate inline identifier.")
                    seen.add(ident)
        except ET.ParseError as exc:
            raise ValueError("Unreadable inline filing.") from exc
        self.root = parser.root
        self.units = {}
        for u in self.root.iter(X+"unit"):
            if u.get("id") and len(u)==1 and u[0].tag==X+"measure":
                prefix,_,unit = (u[0].text or "").strip().partition(":")
                if self.ns.get(prefix)=="http://www.xbrl.org/2003/iso4217" and re.fullmatch("[A-Z]{3}",unit):
                    self.units[u.get("id")] = unit
        self.contexts = {}
        for ctx in self.root.iter(X+"context"):
            entity = ctx.find(X+"entity")
            ident = ctx.find(X+"entity/"+X+"identifier")
            if (entity is None or ident is None or ident.get("scheme")!="http://www.sec.gov/CIK"
                    or not re.fullmatch(r"\d{1,10}",ident.text or "") or ident.text.zfill(10)!=issuer
                    or not ctx.get("id") or ctx.find(X+"scenario") is not None):
                continue
            self.contexts[ctx.get("id")] = (ctx,len(entity)==1)

    def number(self,tag):
        if (not tag.get("id") or tag.get("sign","") not in ("","-") or tag.get(NIL) in ("true","1")
                or tag.get("continuedAt") or any(n.tag.startswith(IX) for n in list(tag.iter())[1:])):
            return None
        fmt = tag.get("format")
        prefix,_,name = (fmt or "").partition(":")
        if fmt and (name not in ("num-dot-decimal","numdotdecimal") or
                    not self.ns.get(prefix,"").startswith("http://www.xbrl.org/inlineXBRL/transformation/")):
            return None
        text = "".join(tag.itertext()).strip()
        if (not fmt and "," in text or not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?",text)):
            return None
        try:
            scale = int(tag.get("scale",0))
            if abs(scale)<=12:
                return evidence._number(tag.get("sign","")+text.replace(",","")+"e"+str(scale))
        except ValueError:
            return None

    def _named(self,kind):
        for t in self.root.iter(IX+kind):
            prefix,_,local = t.get("name","").partition(":")
            ctx = self.contexts.get(t.get("contextRef"))
            if not local or not ctx or not t.get("id") or t.get(NIL) in ("true","1"):
                continue
            for family,pattern in NS.items():
                if re.fullmatch(pattern,self.ns.get(prefix,"")):
                    yield t,ctx,family,local
                    break

    def durations(self,filing):
        """Project the same undimensioned concepts as Company Facts. Retain the inline element ID."""
        facts,versions = {},{}
        for tag,(ctx,whole),family,name in self._named("nonFraction"):
            currency = self.units.get(tag.get("unitRef"))
            if not currency or not whole or family=="dei":
                continue
            start,end = (ctx.findtext(X+"period/"+X+kind,"") for kind in ("startDate","endDate"))
            if not start or not end:
                continue
            version = self.ns[tag.get("name").partition(":")[0]]
            if versions.setdefault(family,version)!=version:
                raise ValueError("Incompatible taxonomy versions.")
            amount = self.number(tag)
            if amount is None:
                continue
            units = facts.setdefault(family,{}).setdefault(name,{"units":{}})["units"]
            units.setdefault(currency,[]).append(dict(accn=filing["accession"],filed=filing["filed"],
                form=filing["form"],start=start,end=end,val=amount,element=tag.get("id")))
        return facts

    def cover(self,filing,end):
        groups,forms = {},set()
        for t,(ctx,_),family,name in self._named("nonNumeric"):
            if (family!="dei" or t.get("continuedAt") or
                    ctx.findtext(X+"period/"+X+"endDate")!=str(end) or
                    any(x.tag==IX+"exclude" for x in t.iter())):
                continue
            text = " ".join("".join(t.itertext()).split())
            if name=="DocumentType":
                forms.add(text)
            if name in ("TradingSymbol","SecurityExchangeName","Security12bTitle") and text and len(text)<=800:
                group = groups.setdefault(t.get("contextRef"),{})
                group.setdefault(name,{}).setdefault(text,t.get("id"))
        if forms!={filing["form"]}:
            return []
        hits = []
        for group in groups.values():
            if len(group)!=3 or any(len(items)!=1 for items in group.values()):
                continue
            (symbol,venue,title) = [next(iter(group[n])) for n in ("TradingSymbol","SecurityExchangeName","Security12bTitle")]
            if _venue(venue) and _title(title) and re.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}",symbol):
                hits.append(dict(ticker=symbol,venue=_venue(venue),security_type=_title(title),
                                 passages=[dict(locator="#"+ref,text=text) for items in group.values()
                                           for text,ref in items.items()]))
        return hits

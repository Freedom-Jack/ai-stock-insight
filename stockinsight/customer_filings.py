"""Interpret issuer-named customer concentration in bounded, identity-checked SEC filings."""
import re
from collections import defaultdict
from datetime import date
from urllib.parse import urlsplit

from . import evidence, filing_passages, providers


MAX_FILING_BYTES = evidence.ANNUAL_FILING_BYTES
_PERCENT = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*(?:%|percent\b)", re.I)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_DENOM = re.compile(r"\b(?:(?:consolidated|total|net|gross|worldwide|global|segment|product)\s+){0,3}(?:net sales|sales|revenues?)\b", re.I)
_SHARE_OF = re.compile(r"(?:%|percent)\s*[, ]*(?:respectively\s*[, ]*)?of\s+(?:(?:our|the company['’]s|the registrant['’]s)\s+)?"
                       r"(?:(?:fiscal\s+(?:year\s+)?)?(?:19|20)\d{2}\s+)?"
                       r"(" + _DENOM.pattern + r")", re.I)
_QUALIFIER = re.compile(r"\b(approximately|about|roughly|at least|at most|up to|more than|less than|over|under)\s*$",re.I)
_CUSTOMER = re.compile(r"\bcustomers?\b|\b(?:revenue|sales|sold|shipments?)\s+(?:from|to)\b", re.I)
_MAJOR = re.compile(r"\b(?:largest|major|significant|principal|key)\s+(?:retail\s+)?customers?\b|\baccount(?:s|ed|ing)?\s+for\b|\brepresent(?:s|ed|ing)?\b|\bsales to\b", re.I)
_DESIGNATED = re.compile(r"\b(?:largest|major|significant|principal|key)\s+(?:retail\s+)?customers?\b",re.I)
_REFERS_BACK = re.compile(r"\b(?:this customer|that customer|this retailer|that retailer|sales to (?:it|them)|the same customer)\b",re.I)
_EXCLUDE = re.compile(r"\b(?:potential|prospective|would become|might become|could become|may become|no longer|ceased|terminated|"
                      r"former(?:ly)?|previously (?:was|were)|not (?:a|our) customer|supplier to us|our suppliers?|our purchases|"
                      r"we purchased|we buy from|we bought from|its (?:net )?(?:sales|revenues?) from us)\b", re.I)
_ANON = re.compile(r"\b(?:customer\s+[A-Z0-9](?!\w)|one customer|a single customer|an unnamed customer|an unidentified customer|our largest customer)\b", re.I)
_EXCLUDED_CLAUSE = re.compile(r"\b(?:exclud(?:e[sd]?|ing)|except(?:ing)?(?: for)?|other than|without (?:including|counting))\b[^,;.)]*",re.I)
_SUPERSEDED_FIGURE = re.compile(r"[, ]+(?:compared (?:with|to)|rather than|instead of)\s+(?:the\s+)?"
                                r"(?:(?:previously|originally|erroneously) reported\s+\d+(?:\.\d+)?\s*(?:%|percent)"
                                r"|\d+(?:\.\d+)?\s*(?:%|percent)\s+(?:originally|previously|erroneously) reported)\s*[.]?$",re.I)
_SAME_PERIOD = re.compile(r"\b(?:in|for|during) (?:that|the same) (?:fiscal )?(?:year|period)\b",re.I)
_SUFFIX = {"inc","incorporated","corp","corporation","co","company","plc","ltd","limited","llc","sa","nv","holdings"}
_STOP = {"company","customer","customers","the","and","our","us","united","total","sales","group","inc","co","one","other"}
_LEGAL = re.compile(r"\b([A-Z][\w&'-]*(?:\s+(?:[A-Z][\w&'-]*|&|of|and)){0,6},?\s+(?:Inc\.?|Corporation|Corp\.?|Ltd\.?|plc|LLC))\b")
_EXPLICIT_NAME = re.compile(r"(?:\b(?:our|the) (?:largest|principal|major|key) customer(?:s)?[,:(]\s*|\b(?:Sales|sales) to )"
                            r"([A-Z][\w'-]*(?:[ \t]+(?:[A-Z][\w'-]*|&))*|[A-Z]{2,})"
                            r"|\b([A-Z][\w'-]*(?:[ \t]+[A-Z][\w'-]*)*)\s+(?:was|is) our (?:largest|principal|major|key) customer")
_SENTENCE = re.compile(r"(?<!Inc\.)(?<!Co\.)(?<!Ltd\.)(?<!U\.S\.)(?<!Corp\.)(?<=[.!?])\s+(?=[A-Z“\"(])")


class Filing(filing_passages._Blocks):
    def __init__(self):
        super().__init__()
        self.field = None
        self.fields = {}
        self.exhibits = []
        self.href = None
        self.linktext = []

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        attrs = dict(attrs)
        if tag == "ix:nonnumeric":
            self.field = attrs.get("name", "").casefold()
        if tag == "a":
            self.href = attrs.get("href", "")
            self.linktext = []

    def handle_data(self, data):
        super().handle_data(data)
        if self.field:
            self.fields[self.field] = self.fields.get(self.field, "") + data
        if self.href:
            self.linktext.append(data)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag == "ix:nonnumeric":
            self.field = None
        if tag == "a" and self.href:
            self.exhibits.append((self.href, " ".join(self.linktext)))
            self.href = None


def read(raw, cik, *, annual=False, exhibit=False):
    if len(raw) > MAX_FILING_BYTES:
        raise ValueError("The filing exceeds the 24 MB reading limit.")
    body = Filing()
    body.feed(raw.decode("utf-8-sig", errors="replace"))
    body.close()
    body.flush()
    ids = set(body.identities)
    if (not exhibit and not ids) or (ids and ids != {cik}):
        raise ValueError("The primary document does not identify the expected SEC registrant.")
    if annual:
        kind = body.fields.get("dei:documenttype","").strip().upper()
        if kind and kind not in ("10-K", "10-K/A"):
            raise ValueError("The primary document names a different SEC form.")
    return body


def url_path(url, cik, accession):
    parsed = urlsplit(url)
    prefix = f"/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
    if (parsed.scheme != "https" or parsed.netloc != filing_passages.ARCHIVE_HOST or parsed.query or parsed.fragment
            or not re.fullmatch(r"\d{10}-\d{2}-\d{6}",accession) or not parsed.path.startswith(prefix)
            or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,180}\.html?",parsed.path[len(prefix):],re.I)):
        raise ValueError("Choose a primary HTML filing within the verified SEC accession.")
    return parsed.path


def fetch(url,cik,accession,headers):
    return providers._fetch(filing_passages.ARCHIVE_HOST,url_path(url,cik,accession),headers=headers,limit=MAX_FILING_BYTES)


def _tokens(name):
    return tuple(re.findall(r"[^\W_]+",name.casefold().replace("&"," and ")))


def _base_name(name):
    words=list(_tokens(name))
    if words and words[0]=="the":
        words.pop(0)
    while words and words[-1] in _SUFFIX:
        words.pop()
    return tuple(words)


def directory(rows):
    by_first = defaultdict(dict)
    for row in rows:
        cik, name = row["cik"], row["name"]
        tokens = _base_name(name)
        if not tokens or (len(tokens)==1 and (len(tokens[0])<3 or tokens[0] in _STOP)):
            continue
        by_first[tokens[0]].setdefault(tuple(tokens),{})[cik]=name
    return by_first


def _mentions(sentence,index,issuer):
    legal=list(_LEGAL.finditer(sentence))
    tokens = list(re.finditer(r"[^\W_]+",sentence.replace("&"," "),re.UNICODE))
    words = [m[0].casefold() for m in tokens]
    found = []
    for i,word in enumerate(words):
        for alias,rows in index.get(word,{}).items():
            variants=(alias,tuple(t for t in alias if t!="and"))
            size=next((len(v) for v in variants if v and tuple(words[i:i+len(v)])==v),0)
            if not size or issuer in rows:
                continue
            end=tokens[i+size-1].end()
            name=sentence[tokens[i].start():end]
            if size==1 and name.islower() and name not in rows.values():
                continue
            enclosing=next((m for m in legal if m.start()<=tokens[i].start() and m.end()>=end),None)
            matches=dict(rows)
            if enclosing:
                if _base_name(enclosing[1])!=alias:
                    continue
                legal_tokens=_tokens(enclosing[1])
                exact={k:v for k,v in rows.items() if _tokens(v)==legal_tokens}
                if exact:
                    matches=exact
                elif legal_tokens[-1] in {"llc","ltd","plc"}:
                    # A subsidiary sharing a brand needs evidence of its public parent.
                    matches={}
            found.append((tokens[i].start(),end,name,matches))
    longest = []
    for start,end,name,ids in sorted(found,key=lambda m:(m[0],-m[1])):
        if not longest or start >= longest[-1][1]:
            longest.append((start,end,name,ids))
    for match in legal:
        name=match[1].strip(" ,")
        if (_tokens(name) and _tokens(name)[0] not in _STOP
                and not any(a<match.end() and b>match.start() for a,b,_,_ in longest)):
            longest.append((match.start(),match.end(),name,{}))
    for match in _EXPLICIT_NAME.finditer(sentence):
        group=1 if match[1] else 2
        a,b=match.span(group)
        name=match[group]
        if (_tokens(name)[0] not in _STOP and not any(start<b and end>a for start,end,_,_ in longest)):
            longest.append((a,b,name,{}))
    # The named buyer may be a subsidiary. Retain the actual buyer's name and
    # use the parent's CIK only when the filing explicitly establishes ownership.
    ordered=sorted(longest,key=lambda m:m[0])
    for n in range(len(ordered)-1):
        a,b,child,child_ids=ordered[n]
        c,d,parent,parent_ids=ordered[n+1]
        if (not child_ids and len(parent_ids)==1 and
                re.fullmatch(r"[., (]*(?:(?:an?|the|wholly[- ]owned)\s+)*(?:subsidiary|division)\s+of\s+",sentence[b:c],re.I)):
            ordered[n]=(a,d,child,parent_ids)
            ordered[n+1]=(c,d,parent,parent_ids)
    unique={}
    for mention in ordered:
        identity=tuple(sorted(mention[3])) or (mention[2].casefold(),)
        unique.setdefault(identity,mention)
    return list(unique.values())


def _rates(sentence,year):
    amounts=[m[1] for m in _PERCENT.finditer(sentence) if float(m[1])<=100]
    years=list(dict.fromkeys(_YEAR.findall(sentence)))
    if not amounts:
        return {}
    if len(years)==len(amounts):
        return dict(zip(years,amounts))
    if len(amounts)==1 and len(years)>1 and re.search(r"\b(?:each|both)\b",sentence,re.I):
        return {y:amounts[0] for y in years}
    if len(amounts)==1 and len(years)<=1 and (years or year):
        if not years and re.search(r"\b(?:prior|previous|preceding|last) (?:fiscal )?year\b",sentence,re.I):
            year=str(int(year)-1)
        return {years[0] if years else year:amounts[0]}
    return {}


def _shared_measure(declaration, previous, current, listings, issuer):
    """Resolve an elliptical share only within an explicitly named group and fiscal period."""
    reference=_SAME_PERIOD.search(current)
    if not (reference and _DESIGNATED.search(declaration) and
            _MAJOR.search(current) and not _DENOM.search(current)):
        return
    figures=list(_PERCENT.finditer(current))
    if len(figures)!=1 or not re.fullmatch(r"\s*[, ]*\s*",current[figures[0].end():reference.start()]) or figures[0].end()>reference.start():
        return
    if any(_EXCLUDE.search(s) or _EXCLUDED_CLAUSE.search(s) for s in (declaration,previous,current)):
        return
    def subjects(sentence):
        return {cik for _,_,_,ids in _mentions(sentence,listings,issuer) if len(ids)==1 for cik in ids}
    group=subjects(declaration)
    first,second=subjects(previous),subjects(current)
    years=set(_YEAR.findall(previous))
    measures={m[1].casefold() for m in _SHARE_OF.finditer(previous)}
    if (len(first)==len(second)==len(years)==len(measures)==1 and first!=second and
            first|second<=group and _MAJOR.search(previous) and len(_PERCENT.findall(previous))==1):
        return years.pop(),measures.pop()


def customers(body, issuer, listings, period, *, coverage=None):
    year = period[:4] if period else ""
    by_name = directory(listings)
    observations = {}
    unchecked=0
    for block_no,block in enumerate(body.blocks):
        if not _CUSTOMER.search(block):
            continue
        if len(block)>16000:
            unchecked+=1
            continue
        sentences=(s.strip() for group in _SENTENCE.split(block) for s in re.split(r";\s+(?=[A-Z])",group))
        declaration=previous=""
        cursor=previous_start=declaration_start=0
        for current in sentences:
            sentence=current
            start=block.index(current,cursor)
            cursor=start+len(current)
            quote_start=start
            inherited=_shared_measure(declaration,previous,current,by_name,issuer)
            if (previous and _REFERS_BACK.search(current) and _DESIGNATED.search(previous) and not _EXCLUDE.search(previous)
                    and len(_mentions(previous,by_name,issuer))==1 and not _mentions(current,by_name,issuer)):
                sentence=previous+" "+current
                quote_start=previous_start
            if inherited:
                quote_start=declaration_start
            quote=block[quote_start:cursor]
            declaration,previous=previous,current
            declaration_start,previous_start=previous_start,start
            if len(sentence)>2800:
                unchecked+=1
                continue
            sentence=_SUPERSEDED_FIGURE.sub("",_EXCLUDED_CLAUSE.sub(" ",sentence))
            if re.search(r"\bcustomers?\b[^,;.]{0,65}\b(?:were|was|are|is) excluded\b",sentence,re.I):
                continue
            if (_EXCLUDE.search(sentence) or (not inherited and not _DENOM.search(sentence))
                    or not _MAJOR.search(sentence) or re.search(r"^\s*(?:no|none of our) (?:individual |other )?customers?\b",sentence,re.I)):
                continue
            if not inherited and not _CUSTOMER.search(sentence) and not re.search(
                    r"\b(?:account(?:ed|s|ing)? for|represented)\b[^;]{0,80}?(?:%|percent)\s+of\s+(?:our|the company.s|consolidated|total|net)\b",sentence,re.I):
                continue
            mentions=_mentions(sentence,by_name,issuer)
            parts=mentions or [(0,0,m[0],{}) for m in _ANON.finditer(sentence)][:1]
            if not parts:
                continue
            percentage_matches=list(_PERCENT.finditer(sentence))
            amounts=[m[1] for m in percentage_matches]
            if not mentions and not amounts:
                continue
            if not _DESIGNATED.search(sentence) and (not amounts or max(map(float,amounts))<10):
                continue
            rates=_rates(sentence,inherited[0] if inherited else year)
            modifiers=[]
            for match in percentage_matches:
                prefix=_QUALIFIER.search(sentence[:match.start()])
                modifiers.append(prefix[1].casefold() if prefix else "")
            if len(parts)>1:
                each_has_figure=(len(parts)==len(amounts) and all(end<=pct.start()<(parts[n+1][0] if n+1<len(parts) else len(sentence))
                                 for n,((_,end,_,_),pct) in enumerate(zip(parts,percentage_matches))))
                if len(parts)!=len(amounts) or len(set(_YEAR.findall(sentence)))>1 or not (each_has_figure or "respectively" in sentence.casefold()):
                    unchecked+=1
                    continue
            for pos,(_,_,name,identities) in enumerate(parts):
                cik=next(iter(identities)) if len(identities)==1 else None
                kind="confirmed" if cik else "ambiguous" if mentions else "anonymous"
                # Even a plausible short brand is left unresolved if multiple issuers use it.
                values={year:amounts[pos]} if len(parts)>1 and year else rates
                if len(parts)>1:
                    modifiers_by_year={y:modifiers[pos] for y in values}
                elif len(modifiers)==1:
                    modifiers_by_year=dict.fromkeys(values,modifiers[0])
                else:
                    modifiers_by_year=dict(zip(values,modifiers))
                denominators={inherited[1]} if inherited else {m[1].casefold() for m in _SHARE_OF.finditer(sentence)}
                if len(denominators)>1 or (not denominators and re.search(r"(?:%|percent)\s+of\s+",sentence,re.I)):
                    unchecked+=1
                    continue
                denominator=next(iter(denominators)) if denominators else max((m[0] for m in _DENOM.finditer(sentence)),key=len)
                item=dict(kind=kind,name=name,cik=cik,identities=identities,period=period,
                          rates=values,denominator=denominator,quote=quote,block=block_no,
                          start=quote_start,end=cursor,
                          rate_modifiers={y:q for y,q in modifiers_by_year.items() if q})
                key=cik or name.casefold()
                old=observations.get(key)
                rank=(bool(values),len(values),"consolidated" in denominator.casefold(),
                      "affiliates" in sentence.casefold(),-block_no)
                if old is None or rank>old[0]:
                    observations[key]=(rank,item)
    if coverage is not None:
        coverage.update(blocks=len(body.blocks),unresolved_passages=unchecked)
    return [r for _,r in observations.values()]


def report_period(body, index_period=None):
    value=body.fields.get("dei:documentperiodenddate","").strip() or index_period
    if value:
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            from datetime import datetime
            for fmt in ("%B %d, %Y","%b %d, %Y"):
                try:
                    return datetime.strptime(value,fmt).date().isoformat()
                except ValueError:
                    pass
    return None


def follow_passage(body):
    amount=r"(?:[$€£]\s*\d|\d[\d,.]*\s*(?:%|(?:percent|million|billion|trillion)\b))"
    movement=r"\s*(?:,\s*)?(?:(?:was|were|of|at|stood at|totaled|totalled|reached|increased|decreased|grew|rose|fell|up|down|by|to|approximately|about)\s+){0,4}"
    for metric in (r"\binventor(?:y|ies)\b",r"\b(?:net sales|(?:total|consolidated|quarterly|annual) revenues?)\b",
                   r"(?:^|\b(?:reported|posted|recorded|generated|with|company.s))\s*(?:revenues?|sales)\b"):
        pattern=re.compile(metric+movement+amount,re.I)
        for i,block in enumerate(body.blocks):
            if len(block)>4500:
                continue
            for sentence in _SENTENCE.split(block):
                if pattern.search(sentence):
                    return i,sentence
    return None

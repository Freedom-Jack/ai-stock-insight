"""Identify a regulator's original decision among the references in a verified CMA merger case."""

import json
import re
from datetime import date, datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import mergers
from .db import instant


SCHEMA = """
CREATE TABLE cma_citation_reviews(
    case_document TEXT PRIMARY KEY REFERENCES documents,
    checked_at TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL,
    retry_at TEXT, announcement TEXT REFERENCES documents
);
UPDATE merger_watches SET fulfilled_by=NULL WHERE notice IS NULL AND fulfilled_by IN
    (SELECT seq FROM merger_facts WHERE published IS NULL);
"""

NEWS = re.compile(r"/government/news/[a-z0-9-]{1,235}\Z")
AUTHORITY = "/government/organisations/competition-and-markets-authority"
INTERIM = re.compile(r"\b(?:provisional(?:ly)?|preliminary|interim|consultation|responses to|phase 1 referral|issues statement)\b",re.I)
DECISIVE = re.compile(r"\b(?:final (?:decision|report|undertakings)|clearance|prohibition|clears?|blocks?|approves?|green light|undertakings in lieu)\b",re.I)
FINAL_STAGES = ("uk_clearance","uk_conditional_clearance","uk_prohibition")
OTHER_CASE = "The cited news item points back to another CMA case."
OTHER_SUBJECT = "The cited original does not confirm this final UK disposition and both named parties."
INTERIM_ONLY = "The cited publication reports a provisional or interim stage."
NO_PUBLICATION_DATE = "The final original does not supply a first publication date."


class CaseReferences(HTMLParser):
    def __init__(self):
        super().__init__()
        self.heading = ""
        self.heading_text = None
        self.anchor = None
        self.references = []
        self.paragraph = None
        self.paragraphs = []
        self.in_quote = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("h1","h2","h3","h4","h5","h6"):
            self.heading_text = []
        if tag=="a":
            self.anchor = (dict(attrs).get("href") or "",[])
        if tag=="blockquote":
            self.in_quote += 1
        if tag=="p" and not self.in_quote:
            self.paragraph = []

    def handle_data(self, text):
        if self.heading_text is not None:
            self.heading_text.append(text)
        if self.anchor is not None:
            self.anchor[1].append(text)
        if self.paragraph is not None:
            self.paragraph.append(text)

    def handle_endtag(self, tag):
        if tag=="blockquote":
            self.in_quote = max(0,self.in_quote-1)
        if tag in ("h1","h2","h3","h4","h5","h6") and self.heading_text is not None:
            self.heading = " ".join("".join(self.heading_text).split())
            self.heading_text = None
        if tag=="a" and self.anchor is not None:
            link,parts = self.anchor
            self.references.append((self.heading,link," ".join("".join(parts).split())))
            self.anchor = None
        if tag=="p" and self.paragraph is not None:
            self.paragraphs.append(" ".join("".join(self.paragraph).split()))
            self.paragraph = None


def candidates(case):
    parser = CaseReferences()
    parser.feed(case["details"].get("body",""))
    paths = []
    for heading,link,label in parser.references:
        url = urlsplit(link)
        if ((url.netloc or url.scheme) and (url.netloc!="www.gov.uk" or url.scheme!="https")) or url.query or url.fragment:
            continue
        if not NEWS.fullmatch(url.path) or INTERIM.search(heading+" "+label):
            continue
        if DECISIVE.search(heading+" "+label) and url.path not in paths:
            paths.append(url.path)
    return paths


def _when(value):
    if not value:
        return None,"publication unknown"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}",value):
        return date.fromisoformat(value).isoformat(),"day"
    return instant(value),"instant"


def _uk_day(value):
    if value and len(value)>10:
        return datetime.fromisoformat(value).astimezone(ZoneInfo("Europe/London")).date().isoformat()
    return value


def _statements(text):
    """Separate present assertions from introductory historical clauses, preserving the source wording."""
    text = re.sub(r'“[^”]*”|"[^"]*"|‘[^’]*’', " ", text)
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])|;\s*|,\s*(?:but|however)\s+|\s+but (?=(?:now|today|the CMA))",text.strip()):
        sentence = sentence.strip()
        if re.match(r"^(?:following|after|despite|since)\b",sentence,re.I) and "," in sentence:
            _,sentence = sentence.split(",",1)
            sentence = sentence.strip()
        # Reported speech, historical outcomes and hypothetical decisions do not establish today's action.
        if not sentence or re.search(r"\b(?:previously|last (?:year|month)|at the time|in (?:19|20)\d{2}|"
                                    r"(?:sa(?:ys?|id)|stated?|claims?|claimed|hopes?|expects?|expected|believes?|forecast) (?:that )?(?:the )?CMA|"
                                    r"(?:if|whether|unless|when) (?:the )?CMA|according to (?!the CMA)|"
                                    r"(?:said|says?|stated|claimed?|claims|maintained|suggested|asserted|announced|believes?)\b"
                                    r"(?!\s+by the CMA))\b",sentence,re.I):
            continue
        yield sentence


def _interim(text):
    return bool(INTERIM.search(text) or re.search(r"\b(?:consults|consulting|seek(?:s|ing)? (?:comments|views)|"
               r"invit(?:es?|ing) (?:comments|views)|minded to|proposes? to|subject to consultation)\b",text,re.I))


def _action(text):
    if _interim(text) or re.search(r"\b(?:not (?:yet )?(?:been )?(?:cleared|approved)|would be|could be|might be|may be|"
                                  r"may decide|could clear|might clear|clears the way for (?:an? )?(?:review|investigation))\b",text,re.I):
        return
    actor = (r"\b(?:the )?(?:CMA|Competition and Markets Authority(?: \(CMA\))?)\s+"
             r"(?:(?:today|now|has|unconditionally|finally|decided to)\s+)*")
    if re.search(actor+r"(?:blocks?|blocked|prohibits?|prohibited|prevents?|prevented)\b",text,re.I):
        return "uk_prohibition"
    if re.search(actor+r"(?:clears?|cleared|approves?|approved|gives? (?:the )?green light to|accepts? (?:final )?undertakings|accepted (?:final )?undertakings)\b",text,re.I):
        return "uk_clearance"
    if re.search(actor+r"(?:is (?:now )?allowing|allows?|allowed)\b.{0,350}\b(?:to go ahead|to proceed)\b",text,re.I):
        return "uk_clearance"
    if re.search(r"\b(?:merger|transaction|acquisition|deal)\b.{0,120}\b(?:approved|cleared) (?:by (?:the )?CMA|after .{0,60}\bCMA (?:review|probe|investigation))\b",text,re.I):
        return "uk_clearance"
    if re.search(actor+r"(?:found|concluded)\b.{0,350}\b(?:will|would) not (?:result in a substantial lessening of competition|substantially lessen competition)\b",text,re.I):
        return "uk_clearance"


def _names_match(text,names):
    words = " "+mergers.party_key(text)+" "
    return all(" "+name+" " in words for name in names)


def verify(raw, path, listing, case_meta, received):
    """Return one proposition and its clock, or an explanation of why this publication cannot time it."""
    news = json.loads(raw)
    if (news.get("document_type") not in ("press_release","news_story") or news.get("base_path")!=path
            or not any(o.get("base_path")==AUTHORITY for o in news.get("links",{}).get("primary_publishing_organisation",[]))):
        return None,"The directly cited publication does not confirm its CMA publisher and original URL."
    if news.get("withdrawn_notice"):
        return None,"The directly cited publication has been withdrawn."
    title = news.get("title","")
    description = news.get("description") or ""
    lead = list(_statements(title))+list(_statements(description))
    if any(_interim(s) for s in lead):
        return None,INTERIM_ONLY
    names = [mergers.party_key(listing["company_name"]),mergers.party_key(case_meta["counterparty"])]
    expected = "uk_clearance" if case_meta["stage"]=="uk_conditional_clearance" else case_meta["stage"]
    body = CaseReferences()
    body.feed(news.get("details",{}).get("body",""))
    linked_cases = set()
    for _,link,_ in body.references:
        url = urlsplit(link)
        if url.netloc in ("","www.gov.uk") and url.path.startswith("/cma-cases/"):
            linked_cases.add(url.path.rstrip("/"))
    if linked_cases and case_meta["cma_path"] not in linked_cases:
        return None,OTHER_CASE
    if any(action and action!=expected for s in lead if (action:=_action(s))):
        return None,"The disposition in the cited headline or summary conflicts with the case."
    statements = lead+[s for paragraph in body.paragraphs for s in _statements(paragraph)]
    current_interim = re.compile(r"\b(?:the )?(?:CMA|Competition and Markets Authority(?: \(CMA\))?|panel)\s+"
                             r"(?:(?:is|has|remains|continues to|will|currently|still|now|today|yet to)\s+)*"
                             r"(?:consult(?:s|ing)?|seek(?:s|ing)? (?:comments|views)|invit(?:e|es|ing) (?:comments|views)|"
                             r"(?:has )?not (?:yet )?(?:made|reached|issued) (?:its |a )?final decision|"
                             r"(?:provisional(?:ly)?|minded to))\b",re.I)
    if any(current_interim.search(s) for s in statements):
        return None,INTERIM_ONLY
    supported = next((s for s in statements if _action(s)==expected and _names_match(s,names)),None)
    if not supported:
        return None,OTHER_SUBJECT
    published,precision = _when(news.get("first_published_at"))
    updated,_ = _when(news.get("public_updated_at"))
    if not published:
        return None,NO_PUBLICATION_DATE
    if _uk_day(published)>_uk_day(received) or (precision=="instant" and published>received):
        return None,"The final original lacks a usable original publication date at this observation."
    if updated and (_uk_day(updated)<_uk_day(published) or _uk_day(updated)>_uk_day(received)
                    or (len(updated)>10 and updated>received) or (len(updated)>10 and precision=="instant" and updated<published)):
        return None,"Publication and revision chronology conflict with the retained observation."
    if updated and updated!=published and (precision=="instant" or _uk_day(updated)!=published):
        edits = [c.get("note","") for c in news.get("details",{}).get("change_history",[])
                 if (_when(c.get("public_timestamp"))[0] or "")>published]
        if not edits or not all(re.search(r"\b(?:typo|spelling|typographic(?:al)?|formatting|broken link|contact details)\b",s,re.I)
                                and not re.search(r"\b(?:decision|outcome|withdrawn|reversed)\b",s,re.I) for s in edits):
            return None,"The later revision does not establish that the first public version announced this outcome."
    if case_meta.get("published") and _uk_day(case_meta["published"])!=_uk_day(published):
        return None,"The dated case decision and directly cited announcement disagree on the UK publication day."
    meta = dict(case_meta,original="https://www.gov.uk"+path,published=published,precision=precision,supporting_statement=supported,
                provenance="The CMA's directly cited final announcement establishes its first publication time. Later page edits and report uploads have separate timestamps.")
    return (meta,title),None

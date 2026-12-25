"""Stratify an *external* event index before reading either agent's predictions."""
from collections import Counter, defaultdict
from datetime import datetime,timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from tests.news_judge_eval import rank


def _article_url(value):
    """Treat links into different sections of the same article as one source."""
    if not isinstance(value,str) or not value.isprintable() or any(c.isspace() for c in value):
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        labels = host.split(".")
        if (url.scheme=="https" and len(labels)>1 and labels[-1].isalpha()
                and labels[-1] not in ("local","internal") and "localhost" not in labels
                and url.username is None and url.port != 0):
            return host, url.port or 443, url.path or "/", url.query
    except ValueError:
        return None


def partition(rows,end,seed,categories,blocked=()):
    """Two non-overlapping NY calendar windows. No replacement from the wrong stratum."""
    zone = ZoneInfo("America/New_York")
    categories = tuple(dict.fromkeys(categories))
    blocked = set(blocked)
    candidates = defaultdict(list)
    reasons = {}
    urls = set()
    for r in rows:
        ident = r["id"]
        if ident in reasons:
            raise ValueError("Duplicate candidate identifier")
        instant = datetime.fromisoformat(r["published_at"])
        if instant.tzinfo is None:
            raise ValueError("Missing publication zone")
        day = instant.astimezone(zone).date()
        if not end-timedelta(days=60)<=day<end:
            reasons[ident]="outside"
        elif (r["category"] not in categories or not r["group"] or isinstance(r["group"], str)
              or not (url := _article_url(r["url"]))):
            reasons[ident]="missing_metadata"
        elif blocked.intersection(r["group"]):
            reasons[ident]="previously_seen"
            urls.add(url)
        else:
            phase = "pilot" if day<end-timedelta(days=30) else "holdout"
            candidates[phase,r["category"]].append((r,url))
            reasons[ident]="eligible"
    taken=set()
    result={"pilot":[],"holdout":[]}
    gaps={}
    for phase,target in (("pilot",1),("holdout",4)):
        for category in categories:
            count=0
            for r,url in sorted(candidates[phase,category],key=lambda a:rank(seed,a[0]["id"])):
                if url in urls or taken.intersection(r["group"]):
                    reasons[r["id"]]="overlap"
                elif count<target:
                    result[phase].append(r)
                    reasons[r["id"]]=phase
                    taken.update(r["group"])
                    urls.add(url)
                    count+=1
                else:
                    reasons[r["id"]]="surplus"
            if count!=target:
                gaps[phase+"/"+category]=target-count
    summary={phase:dict(Counter(r["category"] for r in group)) for phase,group in result.items()}
    return result,reasons,dict(counts=summary,gaps=gaps,reasons=dict(Counter(reasons.values())))

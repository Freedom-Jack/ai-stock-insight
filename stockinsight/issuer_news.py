"""The metadata projection of NVIDIA Newsroom's named public press-release feed."""

import json
import re
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree

from . import events
from .db import instant, now

PATH = "/cats/press_release.xml"
HOST = "nvidianews.nvidia.com"
MAX_BYTES = 1_200_000
MAX_ITEMS = 40

_QUARTERS = ("First", "Second", "Third", "Fourth")
_SAME_RELEASE = "Matched the official NVIDIA final-results headline to the issuer's reported quarter."


def _result_period(row):
    if row["kind"] == "issuer_announcement":
        if row["origin"] != "issuer_news" or row["supersedes"]:
            return
        match = re.fullmatch(r"NVIDIA Announces Financial Results for (First|Second|Third|Fourth) Quarter Fiscal (20\d{2})",
                             row["text"], re.IGNORECASE)
        if match:
            year, quarter = match[2], _QUARTERS.index(match[1].title()) + 1
            expected = "https://" + HOST + "/news/" + row["text"].lower().replace(" ", "-")
            if row["article_link"] == expected:
                return year, quarter
        return
    if row["previous_state"] == "occurred":
        return  # A subsequent numeric correction is a distinct research obligation.
    fact = json.loads(row["financial"] or "{}")
    if not isinstance(fact, dict) or not isinstance(fact.get("period_label"), str):
        return
    label = re.fullmatch(r"Q([1-4]) FY(\d{2})", fact["period_label"])
    if not label or (fact.get("company"), fact.get("role"), fact.get("duration")) != (
        "CIK0001045810", "actual", "standalone_quarter"
    ):
        return
    quarter, year = int(label[1]), "20" + label[2]
    slug = f"nvidia-announces-financial-results-for-{_QUARTERS[quarter-1].lower()}-quarter-fiscal-{year}"
    if row["origin"] == "issuer" and row["source_url"] == f"https://{HOST}/news/{slug}":
        return year, quarter
    if row["origin"] in ("issuer", "sec_filing", "historical_filing") and re.fullmatch(
        rf"https://www\.sec\.gov/Archives/edgar/data/1045810/0001045810\d{{8}}/q{quarter}fy{label[2]}pr\.htm",
        row["source_url"],
    ):
        return year, quarter


def associate_result(db, event, stamp, seq):
    """Link one verified original release and one headline, keeping both raw observations."""
    if (event["kind"] not in ("earnings_release", "issuer_announcement")
            or event["state"] != "occurred" or not event["occurred_at"]):
        return None
    matched = db.execute("""
        SELECT e.id,e.kind,e.supersedes,prior.state AS previous_state,p.id AS passage,p.text,p.financial,
               CASE WHEN json_valid(p.locator) THEN json_extract(p.locator,'$.link') END AS article_link,
               d.origin,d.source_url
        FROM event_versions e JOIN instruments i ON i.id=e.instrument_id JOIN companies co ON co.id=i.company_id
        JOIN evidence_passages p ON p.id=e.source_ref JOIN documents d ON d.id=p.document_id
        LEFT JOIN event_versions prior ON prior.id=e.supersedes
        WHERE i.id=? AND co.cik='0001045810' AND e.state='occurred' AND substr(e.occurred_at,1,10)=?
        AND e.kind IN ('earnings_release','issuer_announcement') AND p.available_at<=?
        AND NOT EXISTS(SELECT 1 FROM event_versions n WHERE n.supersedes=e.id)
    """, (event["instrument_id"], event["occurred_at"][:10], stamp)).fetchall()
    groups = {}
    for row in matched:
        period = _result_period(row)
        if period:
            groups.setdefault(period, []).append(row)
    for pair in groups.values():
        if (len(pair) != 2 or pair[0]["kind"] == pair[1]["kind"]
                or event["id"] not in (pair[0]["id"], pair[1]["id"])):
            continue
        left, right = sorted(row["passage"] for row in pair)
        db.execute("""INSERT OR IGNORE INTO source_comparisons
            (instrument_id,left_ref,right_ref,judgment,reason,observed_at,commit_seq) VALUES(?,?,?,'same_account',?,?,?)""",
            (event["instrument_id"], left, right, _SAME_RELEASE, now(), seq))
        return next(row["id"] for row in pair if row["id"] != event["id"])
    return None


def related_release_events(db, version):
    return [r[0] for r in db.execute("""
        SELECT DISTINCT peer.event_id FROM event_versions target JOIN event_versions e
        ON e.event_id=target.event_id AND e.commit_seq<=target.commit_seq JOIN source_comparisons c
        ON c.reason=? AND c.judgment='same_account' AND e.source_ref IN (c.left_ref,c.right_ref)
        JOIN event_versions peer ON peer.source_ref IN (c.left_ref,c.right_ref) AND peer.source_ref<>e.source_ref
        WHERE target.id=?
    """, (_SAME_RELEASE, version))]


def rows(raw, received, *, publisher="nvidia"):
    if (
        len(raw) > MAX_BYTES
        or b"\x00" in raw
        or re.search(rb"<!\s*(DOCTYPE|ENTITY)\b", raw, re.IGNORECASE)
    ):
        raise ValueError("Unsupported RSS format or feed size.")
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        raise ValueError("Invalid issuer feed XML.") from None
    if publisher == "amd":
        host, title, path = "ir.amd.com", "Advanced Micro Devices, Inc. (AMD) Press Releases", r"/news-events/press-releases/detail/\d+/[a-zA-Z0-9-]+/?"
        if root.findtext("channel/link") != "https://ir.amd.com/news-events/press-releases/rss":
            raise ValueError("Unexpected issuer feed address.")
    else:
        host, title, path = HOST, "Press Release - NVIDIA Newsroom", r"/news/[a-zA-Z0-9._~%-]+"
    if root.tag != "rss" or root.findtext("channel/title") != title:
        raise ValueError("Unexpected issuer feed identity.")
    items = {}
    for node in root.findall("channel/item")[:MAX_ITEMS]:
        title = " ".join((node.findtext("title") or "").split())
        link = (node.findtext("link") or "").strip()
        url = urlsplit(link)
        if not (
            0 < len(title) <= 512
            and len(link) <= 512
            and url.scheme == "https"
            and url.netloc == host
            and re.fullmatch(path, url.path)
            and not url.query
            and not url.fragment
        ):
            # Some issuer feeds also syndicate external links. Only retain local newsroom entries.
            continue
        try:
            observed = parsedate_to_datetime(node.findtext("pubDate") or "")
            if observed.tzinfo is None:
                raise ValueError
            published = instant(observed.isoformat())
        except (TypeError, ValueError, OverflowError):
            raise ValueError(
                "Issuer feed item requires an explicit publication time and offset."
            ) from None
        if published > instant(received):
            continue
        item = (title, published)
        if link in items and items[link] != item:
            raise ValueError("Conflicting metadata for an issuer announcement.")
        items[link] = item
    return [
        (
            json.dumps({"link": link, "published_at": published}, sort_keys=True),
            title,
            received,
            None,
        )
        for link, (title, published) in items.items()
    ]


def observe(db, instrument_id, doc_id):
    for item in db.execute(
        """SELECT p.id,p.locator,p.text FROM evidence_passages p JOIN documents d ON d.id=p.document_id
           WHERE d.instrument_id=? AND d.id=? AND d.origin='issuer_news' ORDER BY p.id""",
        (instrument_id, doc_id),
    ):
        meta = json.loads(item["locator"])
        previous = db.execute(
            """SELECT e.id,e.occurred_at,p.text FROM event_versions e JOIN evidence_passages p ON p.id=e.source_ref
               WHERE e.instrument_id=? AND e.kind='issuer_announcement' AND
                  CASE WHEN json_valid(p.locator) THEN json_extract(p.locator,'$.link') END=?
               ORDER BY e.commit_seq DESC LIMIT 1""",
            (instrument_id, meta["link"]),
        ).fetchone()
        if previous and (previous["occurred_at"], previous["text"]) == (
            meta["published_at"],
            item["text"],
        ):
            continue
        events.append_event(
            db,
            instrument_id,
            kind="issuer_announcement",
            state="occurred",
            source_ref=item["id"],
            precision="instant",
            occurred_at=meta["published_at"],
            supersedes=previous["id"] if previous else None,
        )

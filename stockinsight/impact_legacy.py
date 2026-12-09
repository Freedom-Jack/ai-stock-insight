"""Read a frozen first-party announcement from the original desk event store."""

import json
from urllib.parse import urlsplit

from . import issuer_news, market_statements, sources_calendar
from .db import instant, is_fixture


HOSTS = {key: config[0] for key, config in market_statements.ROUTES.items()}
HOSTS.update(issuer_news=issuer_news.HOST, cma_news=sources_calendar.CMA_HOST)


def article(origin, locator, text):
    """Use the publisher permalink from this retained feed item."""
    meta = json.loads(locator)
    url = meta.get("link")
    if not isinstance(url, str) or urlsplit(url).scheme != "https" or urlsplit(url).netloc != HOSTS[origin]:
        raise ValueError("The frozen announcement has no verified publisher link.")
    title = meta.get("title") or text
    return dict(title=title, text=meta.get("description") or (text if text != title else ""), url=url,
                published_at=meta.get("reported") or meta.get("published_at"))


def seed(db, version_id, version):
    # In the original store each immutable edition already has its own ID.
    if version != 1:
        raise ValueError("Use the exact original event edition.")
    row = db.execute("""
        SELECT p.id,p.text,p.locator,p.available_at,d.origin,d.retention,d.received_at,
               c.committed_at FROM event_versions e JOIN commits c ON c.seq=e.commit_seq
        JOIN evidence_passages p ON p.id=e.source_ref JOIN documents d ON d.id=p.document_id
        WHERE e.id=? AND e.instrument_id=d.instrument_id AND d.fixture=?
    """, (version_id, is_fixture(db))).fetchone()
    if not row or row["origin"] not in HOSTS:
        raise ValueError("This event has no supported public announcement.")
    return dict(article(row["origin"], row["locator"], row["text"]), id=row["id"], source=row["origin"],
                retention=row["retention"], received_at=row["received_at"],
                eligible_at=max(instant(row[key]) for key in ("committed_at", "available_at", "received_at")))

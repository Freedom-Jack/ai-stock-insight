"""Keyless USAspending prime contract search using terms from a public source title."""

import json
import math
import re
import socket
import ssl
import time
from datetime import date, datetime
from http.client import HTTPException, HTTPSConnection

from . import providers
from .db import now


HOST = "api.usaspending.gov"
PATH = "/api/v2/search/spending_by_award/"
LIMIT = 6
MAX_BYTES = 120_000
FIELDS = ["Award ID", "Recipient Name", "Awarding Agency", "Description", "Base Obligation Date",
          "Last Modified Date", "Award Amount", "generated_internal_id"]


def search_phrase(public_title):
    """Keep a technical compound in its publisher wording, otherwise use a short contiguous phrase."""
    from .impact_research import GENERIC_LINK, STOP
    if not isinstance(public_title, str):
        raise ValueError("A public source title is required.")
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9]*(?:[-‐‑–][A-Za-z0-9]+)*", public_title[:800].lower())
    tokens = [re.sub("[‐‑–]", "-", t) for t in tokens]
    common = GENERIC_LINK | STOP
    for i, token in enumerate(tokens):
        if "-" in token and token not in common:
            following = tokens[i+1:i+2]
            return " ".join([token, *(w for w in following if w not in common)])[:110]
    runs, run = [], []
    for token in tokens:
        if token in common or len(token) < 3:
            if run:
                runs.append(run)
            run = []
        else:
            run.append(token)
    if run:
        runs.append(run)
    best = max(runs, key=lambda words: (min(len(words), 2), sum(map(len, words[:2]))), default=[])
    return " ".join(best[:2])[:110]


def _post(payload, deadline):
    """The sole POST destination is Treasury's read-only search route. Pin the vetted public IP through TLS."""
    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise providers.SourceError("unavailable", "USAspending search reached its deadline.")
        return left

    entry = providers._public_addresses(HOST, timeout=remaining())[0]
    conn = HTTPSConnection(HOST)
    try:
        with socket.socket(*entry[:3]) as sock:
            sock.settimeout(remaining())
            sock.connect(entry[4])
            sock.settimeout(remaining())
            with ssl.create_default_context().wrap_socket(sock, server_hostname=HOST) as tls:
                conn.sock = tls
                tls.settimeout(remaining())
                conn.request("POST", PATH, json.dumps(payload).encode("utf-8"),
                             {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "StockInsight/1.0"})
                tls.settimeout(remaining())
                response = conn.getresponse()
                if response.status != 200:
                    raise providers.SourceError("rate_limited" if response.status == 429 else "unavailable",
                                                f"USAspending returned HTTP {response.status}.")
                body = bytearray()
                while len(body) <= MAX_BYTES:
                    tls.settimeout(remaining())
                    block = response.read1(min(32768, MAX_BYTES + 1 - len(body)))
                    if not block:
                        if response.length:
                            raise ValueError("Incomplete USAspending response.")
                        return json.loads(body)
                    body.extend(block)
                raise ValueError("USAspending response exceeded the size limit.")
    except (OSError, HTTPException):
        raise providers.SourceError("unavailable", "USAspending verified HTTPS request failed or timed out.") from None
    finally:
        conn.close()


def lookup(public_title, deadline, *, request=None):
    """Return at most six dated award documents. A recipient need not be a listed company."""
    phrase = search_phrase(public_title)
    if not phrase:
        return []
    deadline = min(time.monotonic() + 6, deadline)
    if time.monotonic() >= deadline:
        raise providers.SourceError("unavailable", "USAspending search reached its deadline.")
    payload = {"filters": {"award_type_codes": ["A", "B", "C", "D"], "keywords": [phrase]},
               "fields": FIELDS, "spending_level": "awards", "sort": "Base Obligation Date",
               "order": "desc", "page": 1, "limit": LIMIT}
    results = (request or _post)(payload, deadline)["results"]
    if not isinstance(results, list):
        raise ValueError("Unrecognized USAspending search results.")
    docs, seen = [], set()
    received = now()
    for row in results[:LIMIT]:
        if not isinstance(row, dict):
            continue
        award = row.get("generated_internal_id")
        if not isinstance(award, str) or not re.fullmatch(r"CONT_AWD_[A-Za-z0-9_.-]{1,240}", award) or award in seen:
            continue
        recipient, description = row.get("Recipient Name"), row.get("Description")
        if not all(isinstance(v, str) and v.strip() for v in (recipient, description)):
            continue
        try:
            base = date.fromisoformat(row["Base Obligation Date"])
            modified = datetime.fromisoformat(row["Last Modified Date"]).date() if row.get("Last Modified Date") else None
        except (TypeError, KeyError, ValueError):
            continue
        if (modified and modified < base) or max(base, modified or base) > date.fromisoformat(received[:10]):
            continue
        # A keyword search can match fields besides the description. Admit only records whose
        # publisher-supplied description or recipient actually contains the selected words.
        terms = re.findall(r"[a-z0-9]+", phrase)
        text_terms = set(re.findall(r"[a-z0-9]+", (recipient + " " + description).lower()))
        if not all(t in text_terms for t in terms):
            continue
        amount = row.get("Award Amount")
        if type(amount) not in (int, float) or not (-1e18 < amount < 1e18 and math.isfinite(amount)):
            amount = None
        amount_line = f" Award obligation total USD {amount:,.2f}." if amount is not None else ""
        agency = row.get("Awarding Agency") or "U.S. federal government"
        text = (f"{recipient.strip()} received a federal contract from {agency}; base obligation date {base}."
                f"{amount_line} Reported scope: {description.strip()[:1200]} "
                "Award obligations document a historical commitment; event-attributable revenue remains unverified.")
        seen.add(award)
        docs.append(dict(id="usaspending:"+award, title=f"Federal contract to {recipient.strip()[:180]}: {description.strip()[:160]}",
                         text=text, url="https://www.usaspending.gov/award/"+award, published_at=None,
                         received_at=received, source=HOST, recipient=recipient.strip()[:200],
                         source_description=description.strip()[:1200], award_date=base.isoformat(),
                         award_amount=amount, retention="USAspending public award metadata; "
                         + ("record last modified " + str(modified) if modified else "publication time unspecified")))
    return docs

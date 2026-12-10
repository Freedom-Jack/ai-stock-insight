"""Local catalog of reviewed adapters. Only a scoped entry point selects the trust domain."""

import re
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Callable

from . import public_sources
from .agent_tasks import shift
from .db import instant, now, write
from .watch_sources import MissingSECContact, SourceHTTPError


@dataclass(frozen=True)
class Tool:
    name: str
    scope: str
    provider: str
    transport: str
    coverage: str
    latency: str
    cost: str
    limitations: str
    origin: str = ""
    requires: str = ""
    guarantees: tuple = ()
    acquire: Callable | None = None
    choices: tuple = ()
    reads: tuple = ()

    def manifest(self):
        return {key: getattr(self, key) for key in (
            "name", "scope", "provider", "transport", "coverage", "latency", "cost", "limitations")}


SEC_COST = "Free SEC fair access. A configured SEC contact is required."
PRIMARY = ("frozen_passage", "primary_disclosure")
CATALOG = {entry.name: entry for entry in (
    Tool("sec_filing", "public", "SEC", "https",
         "Latest original inline XBRL 10-Q or 10-K accepted by cutoff in the issuer's recent submissions.",
         "On demand after EDGAR dissemination.", SEC_COST,
         "Notes and available consolidated USD instant facts. Review table layout and definition changes in the HTML. "
         "Excludes dimensions, unsupported numeric formats, amendments and older index files; up to 500 passages.",
         "sec_filing", "issuer", PRIMARY, public_sources.filing),
    Tool("sec_quarterly", "public", "SEC", "https",
         "Up to 12 latest standalone USD quarters for consolidated US GAAP revenue or operating income.",
         "On demand after EDGAR updates.", SEC_COST,
         "Latest matching company-concept values can include restatements. Not an as-reported historical universe.",
         "sec", "issuer", PRIMARY, public_sources.quarterly, ("revenue", "operating_income")),
    Tool("crossref_work", "public", "Crossref", "https", "Bibliographic metadata for a DOI in the public question.",
         "Publisher deposit and indexing dependent.", "Free anonymous single-record lookup, subject to public pool limits.",
         "Current deposited metadata only. A citation does not verify the paper's findings or replication.",
         "crossref_work", "doi", ("frozen_passage",), public_sources.crossref),
    Tool("wealthfolio", "portfolio", "Wealthfolio", "mcp", "Holdings, cash and selected stored market data.",
         "Depends on ledger synchronization.", "User-configured ledger and its existing data permissions.",
         "Current holdings only. Missing prices, FX or identities limit coverage.",
         reads=("get_holdings", "get_cash_balances", "get_asset", "get_quote_history", "get_exchange_rates")),
)}


def resolve(scope, name):
    tool = CATALOG.get(name)
    if not tool or tool.scope != scope:
        raise ValueError("Unknown tool in this scope.")
    return tool


def source_manifest(origin):
    for tool in CATALOG.values():
        if tool.scope == "public" and tool.origin == origin:
            return dict(**tool.manifest(), origin=origin, guarantees=list(tool.guarantees), poll_interval_seconds=None,
                        includes_delisted_universe=False, restatement_point_in_time=False)


# Only DOI identifiers explicitly present in the commissioned public question may leave the process.
DOI = re.compile(r"(?<![\w.])10\.[0-9]{4,9}/[-._;()/:A-Z0-9]+", re.I | re.ASCII)


def references(tool, job):
    if tool.name == "sec_filing" and job.get("filing_accession") and job["issuer_cik"]:
        return [job["filing_accession"]]
    if tool.requires == "issuer" and job["issuer_cik"]:
        return list(tool.choices) or [None]
    if tool.requires == "doi":
        result = []
        for match in DOI.finditer(job["question"]):
            doi = match[0].rstrip(".,;:").lower()
            while doi.endswith(")") and doi.count(")") > doi.count("("):
                doi = doi[:-1]
            if len(doi) <= 255 and doi not in result:
                result.append(doi)
        return result
    return []


def discover(job, query="", after=""):
    page = []
    terms = query.casefold().split()
    for name in sorted(CATALOG):
        tool = CATALOG[name]
        if tool.scope != "public" or name <= after:
            continue
        description = f"{name} {tool.provider} {tool.coverage}".casefold()
        if not all(term in description for term in terms):
            continue
        refs = references(tool, job)
        if refs:
            if len(page) == 6:
                return dict(tools=page, next_after=page[-1]["name"])
            page.append(dict(**tool.manifest(), references=[ref for ref in refs if ref is not None]))
    return dict(tools=page, next_after=None)


def _defer(conn, provider, stamp):
    conn.execute("""INSERT INTO external_cooldowns VALUES(?,?) ON CONFLICT(provider)
                    DO UPDATE SET next_at=max(next_at,excluded.next_at)""", (provider, stamp))


def _retry_time(value, stamp):
    if value:
        try:
            if value.isascii() and value.isdecimal():
                return shift(stamp, max(1, int(value)))
            return max(shift(stamp, 1), instant(parsedate_to_datetime(value).isoformat()))
        except (TypeError, ValueError, OverflowError):
            pass
    return shift(stamp, 60)


def acquire(conn, job, name, reference=None):
    aliases = {"sec": "revenue", "sec_revenue": "revenue", "sec_operating_income": "operating_income"}
    if name in aliases:
        if reference is not None:
            raise ValueError("Legacy SEC aliases already select a metric.")
        name, reference = "sec_quarterly", aliases[name]
    tool = resolve("public", name)
    refs = references(tool, job)
    if reference is None and refs:
        if len(refs) > 1 and not tool.choices:
            raise ValueError("Select one reference returned by list_research_tools.")
        reference = refs[0]
    if reference not in refs:
        raise ValueError("Tool or reference outside the commissioned public research scope.")
    with write(conn):
        stamp = now()
        row = conn.execute("SELECT next_at FROM external_cooldowns WHERE provider=?", (tool.provider,)).fetchone()
        if row and row[0] > stamp:
            return tool, dict(status="gap", reason="rate_limited", retry_at=row[0])
        # One request sequence per provider across workers. A crashed reader releases its slot by expiry.
        reservation = shift(stamp, 120)
        _defer(conn, tool.provider, reservation)
    retry = shift(stamp, 2)
    try:
        issuer = job["issuer_cik"] if tool.requires == "issuer" else None
        document = tool.acquire(issuer, job["cutoff"], reference)
    except SourceHTTPError as exc:
        if exc.status in (429, 503):
            retry = max(retry, _retry_time(exc.retry_after, now()))
            return tool, dict(status="gap", reason="upstream_backoff", http_status=exc.status, retry_at=retry)
        return tool, dict(status="gap", reason="upstream_http", http_status=exc.status)
    except (OSError, HTTPException):
        return tool, dict(status="gap", reason="upstream_unavailable")
    except MissingSECContact:
        return tool, dict(status="gap", reason="not_configured", next="Configure STOCKINSIGHT_SEC_CONTACT for SEC access.")
    except public_sources.CoverageGap as exc:
        return tool, dict(status="gap", reason="coverage", detail=str(exc))
    except (AttributeError, KeyError, TypeError, IndexError, ValueError):
        return tool, dict(status="gap", reason="source_unavailable_or_invalid",
                          next="Check provider configuration, coverage and response format.")
    finally:
        with write(conn):
            conn.execute("UPDATE external_cooldowns SET next_at=? WHERE provider=? AND next_at=?",
                         (retry, tool.provider, reservation))
            _defer(conn, tool.provider, retry)
    return tool, document

"""Immutable public evidence and deterministic financial comparisons."""

import hashlib
import json
import os
import re
import tempfile
from contextlib import nullcontext
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from urllib.parse import urlsplit

from .config import local_path
from .db import instant, now, uid, write

utc = instant


def _bounded(value, name, size):
    if not isinstance(value, str) or not value.strip() or len(value) > size:
        raise ValueError(f"Invalid {name}.")
    return value


def _blob(conn, digest):
    database = conn.execute("PRAGMA database_list").fetchone()[2]
    if not database:
        raise ValueError("Full evidence requires a file-backed workspace.")
    return local_path(Path(database).parent / "documents" / digest)


def _store_body(conn, digest, raw):
    path = _blob(conn, digest)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if path.exists():
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Stored source checksum mismatch.")
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        staging = Path(file.name)
        try:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            staging.unlink(missing_ok=True)
            raise
    try:
        os.replace(staging, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        staging.unlink(missing_ok=True)


def capture(
    conn,
    *,
    source_url,
    title,
    raw,
    passages,
    published_at=None,
    received_at=None,
    instrument_id=None,
    issuer_cik=None,
    origin="public",
    retention="excerpt",
):
    """Register a checked source edition. The caller may include this in its event transaction."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 25_000_000 or retention not in ("excerpt", "full"):
        raise ValueError("Invalid source size or retention.")
    parsed = urlsplit(_bounded(source_url, "source URL", 4096))
    if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("A public source URL is required.")
    _bounded(origin, "source", 120)
    _bounded(title, "source title", 1500)
    received = instant(received_at) if received_at else now()
    published = instant(published_at) if published_at else None
    if not isinstance(passages, (list, tuple)) or not 1 <= len(passages) <= 500:
        raise ValueError("Supply between one and 500 passages.")
    rows = []
    seen = set()
    for item in passages:
        locator = _bounded(item["locator"], "locator", 1024)
        if locator in seen:
            raise ValueError("Duplicate source locator.")
        seen.add(locator)
        available = instant(item["available_at"]) if item.get("available_at") else published or received
        financial = item.get("financial")
        if financial is not None and not isinstance(financial, dict):
            raise ValueError("Invalid structured financial fact.")
        rows.append(
            (
                locator,
                _bounded(item["text"], "quotation", 100_000),
                available,
                json.dumps(financial, sort_keys=True, allow_nan=False) if financial is not None else None,
            )
        )
    digest = hashlib.sha256(raw).hexdigest()
    projection = [(r[0], r[1], item.get("available_at"), r[3]) for r, item in zip(rows, passages)]
    if retention == "full":
        _store_body(conn, digest, raw)
    with nullcontext() if conn.in_transaction else write(conn):
        if issuer_cik is not None and not re.fullmatch(r"[0-9]{10}", issuer_cik):
            raise ValueError("Invalid document issuer CIK.")
        if instrument_id is not None:
            identity = conn.execute(
                "SELECT cik FROM instruments WHERE id=? AND resolution_status='resolved'", (instrument_id,)
            ).fetchone()
            if identity and issuer_cik and identity[0] != issuer_cik:
                raise ValueError("Document issuer conflicts with the assigned listing.")
            if issuer_cik is None and identity:
                issuer_cik = identity[0]
        representation = hashlib.sha256(
            json.dumps([issuer_cik, title, published, retention, projection], sort_keys=True).encode()
        ).hexdigest()
        row = conn.execute(
            """SELECT id FROM documents WHERE instrument_id IS ? AND origin=? AND
            source_url=? AND version_hash=? AND representation_hash=?""",
            (instrument_id, origin, source_url, digest, representation),
        ).fetchone()
        if row:
            ids = {
                r["locator"]: r["id"]
                for r in conn.execute("SELECT locator,id FROM passages WHERE document_id=?", (row[0],))
            }
            return {"document_id": row[0], "passage_ids": [ids[r[0]] for r in rows]}
        document = uid("doc")
        conn.execute(
            """INSERT INTO documents(id,instrument_id,issuer_cik,origin,source_url,title,version_hash,
            representation_hash,published_at,received_at,retention) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                document,
                instrument_id,
                issuer_cik,
                origin,
                source_url,
                title,
                digest,
                representation,
                published,
                received,
                retention,
            ),
        )
        ids = [uid("passage") for _ in rows]
        conn.executemany(
            "INSERT INTO passages VALUES(?,?,?,?,?,?)",
            [(ident, document, *item) for ident, item in zip(ids, rows)],
        )
        return {"document_id": document, "passage_ids": ids}


_SELECT = """SELECT p.*,d.instrument_id,d.issuer_cik,d.origin,d.title,d.version_hash,d.source_url,d.retention,
    d.published_at,d.received_at,d.seq FROM passages p JOIN documents d ON d.id=p.document_id"""


def passage(conn, passage_id, *, cutoff=None):
    row = conn.execute(_SELECT + " WHERE p.id=?", (passage_id,)).fetchone()
    if not row:
        raise ValueError("Unknown evidence passage.")
    if cutoff and max(row["received_at"], row["available_at"], row["published_at"] or "") > instant(cutoff):
        raise ValueError("Evidence was unavailable at the cutoff.")
    data = dict(row)
    data["financial"] = json.loads(data["financial"]) if data["financial"] else None
    return data


def compare_passages(conn, current, baseline, *, cutoff, kind="period_trend"):
    return compare_current(passage(conn, current, cutoff=cutoff), passage(conn, baseline, cutoff=cutoff), kind)


def revenue(company, label, start, end, value, unit="USD million"):
    return {
        "company": company,
        "metric": "revenue",
        "period_label": label,
        "period_start": start,
        "period_end": end,
        "duration": "standalone_quarter",
        "basis": "US GAAP",
        "unit": unit,
        "currency": "USD",
        "share_basis": "total",
        "role": "actual",
        "value": value,
    }


def _number(value):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError("Missing or non-decimal financial value.")
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValueError("Invalid financial value.") from None
    if not amount.is_finite() or abs(amount.adjusted()) > 32 or len(amount.as_tuple().digits) > 32:
        raise ValueError("Unsupported financial precision or magnitude.")
    return amount


def _period(fact):
    try:
        start, end = (date.fromisoformat(fact[key]) for key in ("period_start", "period_end"))
    except (TypeError, ValueError, KeyError):
        raise ValueError("Both financial periods need exact dates.") from None
    if start > end:
        raise ValueError("Invalid period order.")
    return start, end


COMPARISON_METHOD = "compare_financials.v2"
MONEY_SCALES = {"": 0, "thousand": 3, "million": 6, "billion": 9, "trillion": 12}


def _money_scale(fact):
    currency = fact["currency"]
    unit = fact["unit"].split() if isinstance(fact["unit"], str) else []
    if (
        fact["share_basis"] != "total"
        or fact["metric"]
        not in {
            "revenue",
            "operating_income",
            "net_income",
            "free_cash_flow",
            "share_repurchases",
            "total_dividends",
        }
        or not isinstance(currency, str)
        or not re.fullmatch("[A-Z]{3}", currency)
        or not 1 <= len(unit) <= 2
        or unit[0] != currency
        or (len(unit) == 2 and unit[1] not in MONEY_SCALES)
    ):
        raise ValueError("Incompatible financial unit.")
    return MONEY_SCALES[unit[1] if len(unit) == 2 else ""]


def _margin_calculation(current, baseline, kind):
    a, b = current["financial"], baseline["financial"]
    if (
        not a.get("company")
        or a["company"] != b.get("company")
        or any(f.get("role") != "actual" or f.get("share_basis") != "total" for f in (a, b))
        or any(not all(f.get(k) for k in ("unit", "metric", "period_label")) for f in (a, b))
        or not a.get("basis")
        or a["basis"] != b.get("basis")
        or not a.get("duration")
        or a["duration"] != b.get("duration")
    ):
        raise ValueError(
            "Margin inputs require reported totals for the same issuer, accounting basis and duration."
        )
    period_a, period_b = _period(a), _period(b)
    result = {
        "kind": kind,
        "method": COMPARISON_METHOD,
        "basis": a["basis"],
        "input_ids": [current["id"], baseline["id"]],
        "version_ids": [current["document_id"], baseline["document_id"]],
        "current_period": a["period_label"],
        "baseline_period": b["period_label"],
        "input_values": [a.get("value"), b.get("value")],
        "input_units": [a["unit"], b["unit"]],
    }
    with localcontext() as ctx:
        ctx.prec = 100
        x, y = _number(a.get("value")), _number(b.get("value"))
        if kind == "net_margin":
            if (
                (a["metric"], b["metric"]) != ("net_income", "revenue")
                or period_a != period_b
                or not a.get("currency")
                or a.get("currency") != b.get("currency")
            ):
                raise ValueError(
                    "Net margin requires net income and revenue for the same currency and exact period."
                )
            scale = _money_scale(a) - _money_scale(b)
            if y == 0:
                raise ValueError("Net margin is undefined with zero revenue.")
            x = x.scaleb(scale)
            pct = (x / y * 100).quantize(Decimal("0.0000000001")).normalize()
            result.update(
                metric="net_margin",
                net_margin_percent=format(pct, "f"),
                numerator=format(x, "f"),
                denominator=format(y, "f"),
                amount_unit=b["unit"],
                formula="100 × net income / revenue on the same monetary scale",
            )
        else:
            if (
                a["metric"] != b["metric"]
                or a["metric"] not in {"profit_margin", "net_margin", "gross_margin", "operating_margin"}
                or period_b[1] >= period_a[0]
                or abs(((period_a[1] - period_a[0]) - (period_b[1] - period_b[0])).days) > 7
            ):
                raise ValueError(
                    "Basis points require the same margin definition in comparable nonoverlapping periods."
                )
            percent_scales = {"%": 1, "percent": 1, "percentage": 1, "ratio": 100}
            if any(f["unit"].casefold() not in percent_scales for f in (a, b)):
                raise ValueError("A source must specify percent or ratio for each margin.")
            x *= percent_scales[a["unit"].casefold()]
            y *= percent_scales[b["unit"].casefold()]
            delta = x - y
            result.update(
                metric=a["metric"],
                current_percent=format(x, "f"),
                baseline_percent=format(y, "f"),
                change_percentage_points=format(delta.normalize(), "f"),
                change_basis_points=format((100 * delta).normalize(), "f"),
                formula="(later margin in percent − earlier margin in percent) × 100 basis points",
            )
    return result


def compare_current(current, baseline, kind):
    """Two observed values on one declared basis. Percent difference is relative to |baseline|."""
    actual, other = current.get("financial"), baseline.get("financial")
    if not actual or not other or current["id"] == baseline["id"]:
        raise ValueError("Choose two distinct financial passages.")
    if kind in ("net_margin", "margin_change"):
        return _margin_calculation(current, baseline, kind)
    for key in ("metric", "basis", "currency", "duration", "share_basis"):
        if not actual.get(key) or actual[key] != other.get(key):
            raise ValueError(f"Incompatible financial {key}.")
    scale_delta = 0
    if not actual.get("unit") or not other.get("unit"):
        raise ValueError("Incompatible financial unit.")
    if actual["unit"] != other["unit"]:
        scale_delta = _money_scale(actual) - _money_scale(other)
    a_period, b_period = _period(actual), _period(other)
    if not actual.get("company") or not other.get("company"):
        raise ValueError("The company identity is required.")
    same_company = actual["company"] == other["company"]
    guidance_revision = kind == "guidance_revision"
    if not guidance_revision and actual.get("role") != "actual":
        raise ValueError("The current input must be an actual observation.")
    if guidance_revision:
        if (
            not same_company
            or a_period != b_period
            or any(f.get("role") != "issuer_guidance" for f in (actual, other))
        ):
            raise ValueError(
                "A guidance revision requires two issuer guidance values for the same target period."
            )
        prior_at, revised_at = baseline.get("published_at"), current.get("published_at")
        if not prior_at or not revised_at:
            raise ValueError("The two guidance editions need verified publication times.")
        if len(prior_at) == 10:
            prior_at += "T23:59:59.999999-12:00"
        if len(revised_at) == 10:
            revised_at += "T00:00:00+14:00"
        if utc(prior_at) >= utc(revised_at):
            raise ValueError("The previous guidance must precede the revision.")
    elif kind == "actual_vs_expectation":
        roles = {"issuer_guidance", "street_consensus", "model_estimate", "pre_release_estimate"}
        if not same_company or a_period != b_period or other.get("role") not in roles:
            raise ValueError("Expected and reported metrics must describe the same company and period.")
        # The dated baseline must precede the result's publication, not merely its later retrieval.
        if not current.get("published_at") or not baseline.get("available_at"):
            raise ValueError("The expectation's pre-release availability is unverified.")
        release = current["published_at"]
        if re.fullmatch(r"\d{4}-\d\d-\d\d", release):
            release += "T00:00:00+14:00"
        if utc(baseline["available_at"]) >= utc(release):
            raise ValueError("The expectation must have been publicly available before the result.")
        if utc(baseline.get("received_at")) >= utc(release):
            raise ValueError("The expectation was received too late for a frozen pre-release comparison.")
        publication = baseline.get("published_at")
        if publication:
            if re.fullmatch(r"\d{4}-\d\d-\d\d", publication):
                publication += "T23:59:59.999999-12:00"
            if utc(publication) >= utc(release):
                raise ValueError("The expectation publication cannot be established before the result.")
    elif kind == "period_trend":
        if not same_company or other.get("role") != "actual" or b_period[1] >= a_period[0]:
            raise ValueError("Trend requires earlier and later nonoverlapping actuals for the same company.")
        if abs((a_period[1] - a_period[0]).days - (b_period[1] - b_period[0]).days) > 7:
            raise ValueError("Periods differ in duration by more than a calendar week.")
    elif kind == "peer_comparison":
        if same_company or a_period != b_period or other.get("role") != "actual":
            raise ValueError("Peer comparison requires different companies with aligned periods.")
    else:
        raise ValueError("Unknown comparison kind.")
    a, b = _number(actual.get("value")), _number(other.get("value"))
    with localcontext() as ctx:
        ctx.prec = 80
        if scale_delta:
            a = a.scaleb(scale_delta)
        delta = a - b
        small_base = abs(b) <= Decimal("0.000001")
        precise = None if small_base else delta / abs(b) * 100
        percent = None if small_base else precise.quantize(Decimal("0.0001"))
        extra = {}
        extra["percent_change_precise"] = (
            None if small_base else format(precise.quantize(Decimal("0.0000000001")).normalize(), "f")
        )
        if actual["unit"] != other["unit"]:
            extra["conversion"] = {
                "input_id": current["id"],
                "original_value": actual["value"],
                "original_unit": actual["unit"],
                "to_unit": other["unit"],
                "multiplier": format(Decimal(1).scaleb(scale_delta), "f"),
            }
    return {
        **extra,
        "kind": kind,
        "method": COMPARISON_METHOD,
        "metric": actual["metric"],
        "unit": other["unit"],
        "basis": actual["basis"],
        "current_value": format(a, "f") if scale_delta else str(a),
        "baseline_value": str(b),
        "current_period": actual["period_label"],
        "baseline_period": other["period_label"],
        "baseline_role": other["role"],
        "difference": format(delta, "f"),
        "percent_change": format(percent.normalize(), "f") if percent is not None else None,
        "percent_definition": "(current - baseline) / abs(baseline) * 100",
        "warnings": [
            "Baseline magnitude <= 0.000001 reported units; only the absolute difference is meaningful."
        ]
        if small_base
        else [],
        "input_ids": [current["id"], baseline["id"]],
        "version_ids": [current["document_id"], baseline["document_id"]],
    }


SEC_TAG = "RevenueFromContractWithCustomerExcludingAssessedTax"


def _sec_rows(raw, received, cik, *, tag=SEC_TAG):
    body = json.loads(raw, parse_float=Decimal)
    if (
        not isinstance(body, dict)
        or str(body.get("cik")).zfill(10) != cik
        or body.get("taxonomy") != "us-gaap"
        or tag not in (SEC_TAG, "OperatingIncomeLoss")
        or body.get("tag") != tag
    ):
        raise ValueError("Unexpected EDGAR entity, taxonomy or concept.")
    units = body.get("units")
    if not isinstance(units, dict) or not isinstance(units.get("USD"), list):
        raise ValueError("Missing USD facts.")
    latest = {}
    histories = {}
    for index, row in enumerate(units["USD"]):
        if not isinstance(row, dict):
            raise ValueError("Invalid XBRL fact shape.")
        if row.get("form") not in ("10-Q", "10-K", "10-Q/A", "10-K/A"):
            continue
        start, end, filed = (date.fromisoformat(row[k]) for k in ("start", "end", "filed"))
        if not 80 <= (end - start).days + 1 <= 100:
            continue
        if not re.fullmatch(
            r"[0-9]{10}-[0-9]{2}-[0-9]{6}", row.get("accn", "")
        ) or not end <= filed <= date.fromisoformat(received[:10]):
            raise ValueError("Invalid accession or filing chronology.")
        value = row["val"]
        if not isinstance(value, (int, Decimal)) or isinstance(value, bool):
            raise ValueError("Invalid XBRL numeric value.")
        number = str(_number(str(value)))
        fact = revenue("CIK" + cik, f"{start} to {end}", str(start), str(end), number, unit="USD")
        fact.update(
            {
                "filed": str(filed),
                "filed_precision": "day",
                "accession": row["accn"],
                "tag": tag,
                "scope": "consolidated",
                "metric": "operating_income" if tag == "OperatingIncomeLoss" else "revenue",
            }
        )
        item = (filed, row["accn"], index, fact)
        key = (start, end)
        histories.setdefault(key, []).append((filed, row["accn"], Decimal(number)))
        if key not in latest or item[:2] > latest[key][:2]:
            latest[key] = item
        elif item[:2] == latest[key][:2] and number != latest[key][3]["value"]:
            raise ValueError("Conflicting values for the same filing period.")
    rows = []
    for key in sorted(latest, reverse=True)[:12]:
        _, _, index, fact = latest[key]
        amount = Decimal(fact["value"])
        first, accession = fact["filed"], fact["accession"]
        for filed, matching_accession, value in sorted(histories[key], reverse=True):
            if value != amount:
                break
            first, accession = filed.isoformat(), matching_accession
        fact["first_matching_filed"] = first
        fact["first_matching_accession"] = accession
        # The cited cell is retrievable from the exact stored JSON bytes.
        rows.append((f"/units/USD/{index}/val", fact["value"], received, fact))
    return rows

"""Replay the dated Broadcom / VMware disclosure and three adoption times in fresh desks.

Run with the workspace Python. No network, credentials, delivery channels, or existing
user database are used. --source-dir can replace the compact official-field projection
with the independently downloaded avgo-case.json and avgo-final.json.
"""
import argparse
import json
import sys
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "stockinsight" / "db.py").is_file())
sys.path.insert(0, str(ROOT))
from stockinsight import db, evidence, merger_sources, mergers, providers, sec_directory, universe

CASE = "/cma-cases/broadcom-slash-vmware-merger-inquiry"
NEWS = "/government/news/cma-clears-broadcom-s-deal-to-buy-vmware"
AUTHORITY = "/government/organisations/competition-and-markets-authority"
ANNOUNCED = "2023-08-21T11:00:11+01:00"


def material(folder):
    if folder:
        return tuple(json.loads((folder / name).read_bytes()) for name in ("avgo-case.json", "avgo-final.json"))
    organisation = {"primary_publishing_organisation": [{"base_path": AUTHORITY}]}
    case = {
        "base_path": CASE, "title": "Broadcom / VMware merger inquiry", "document_type": "cma_case",
        "description": "The CMA investigated and cleared the anticipated acquisition by Broadcom Inc. of VMware, Inc.",
        "first_published_at": "2022-11-21T10:10:42+00:00", "public_updated_at": "2023-08-21T13:00:37+01:00",
        "links": organisation, "details": {
            "metadata": {"case_type": "mergers", "closed_date": "2023-08-21", "case_state": "closed",
                         "outcome_type": "mergers-phase-2-clearance"},
            "change_history": [
                {"note": "Summary of final report published", "public_timestamp": "2023-08-21T10:00:17Z"},
                {"note": "Final report, appendices and glossary published", "public_timestamp": "2023-08-21T11:59:52Z"},
            ],
            "body": f'<h2>Final report</h2><p><a href="{NEWS}">Press release: CMA clears Broadcom’s deal to buy VMware</a></p>',
            "attachments": [],
        },
    }
    news = {"base_path": NEWS, "title": "CMA clears Broadcom’s deal to buy VMware", "document_type": "press_release",
            "first_published_at": ANNOUNCED, "public_updated_at": ANNOUNCED, "links": organisation}
    return case, news


def replay(adopted, case, news):
    clock = [db.instant(adopted)]
    ticker = b"ticker,listing_exchange,security_type,currency\nAVGO,NASDAQ,STK,USD\n"
    index = {"results": [{"link": CASE, "title": case["title"], "description": case["description"],
                           "public_timestamp": case["public_updated_at"]}], "total": 1, "start": 0}

    def publisher(host, path, **options):
        if path == sec_directory.PATH:
            value = {"fields": ["cik","name","ticker","exchange"], "data": [[1730168,"Broadcom Inc.","AVGO","Nasdaq"]]}
        elif host == "www.gov.uk" and path.startswith("/api/search.json?"):
            value = index
        elif host == "www.gov.uk" and path == "/api/content" + CASE:
            value = case
        elif host == "www.gov.uk" and path == "/api/content" + NEWS:
            value = news
        else:
            raise providers.SourceError("unsupported", "Outside this frozen source set.")
        return json.dumps(value).encode()

    lab = ROOT / ".stockinsight"
    lab.mkdir(exist_ok=True)
    with ExitStack() as context:
        folder = context.enter_context(TemporaryDirectory(dir=lab))
        conn = context.enter_context(closing(db.connect(Path(folder) / "desk.sqlite3")))
        old_clock = db.now
        for name, module in list(sys.modules.items()):
            if name.startswith("stockinsight") and getattr(module,"now",None) is old_clock:
                context.enter_context(patch.object(module, "now", lambda: clock[0]))
        context.enter_context(patch.object(providers, "sec_contact", return_value="verify@example.invalid"))
        context.enter_context(patch.object(providers, "_fetch", side_effect=publisher))
        universe.import_snapshot(conn,ticker,source_id="holdout",complete=True)
        sec_directory.tick(conn)
        item = universe.active_instruments(conn)[0]
        for condition in ("uk_clearance","completion"):
            mergers.adopt(conn, {"listing":item["id"], "counterparty":"VMware", "condition":condition})
        clock[0] = db.instant("2023-08-21T13:00:00Z")
        receipt = evidence.capture_public(conn,item,"cma_cases")
        assert receipt["status"] == "ok", receipt
        watches = [dict(row) for row in conn.execute("""SELECT w.condition,w.adopted_at,w.notice IS NOT NULL AS queued,
            f.stage,f.published,f.precision FROM merger_watches w LEFT JOIN merger_facts f ON f.seq=w.fulfilled_by
            ORDER BY w.condition""")]
        decisions = [dict(row) for row in conn.execute("""SELECT stage,published,precision,original FROM merger_facts
            WHERE stage IN ('uk_clearance','uk_prohibition','uk_conditional_clearance')""")]
        return {"source":receipt["message"],"decision_evidence":decisions,"watches":watches}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source-dir",type=Path)
    case, news = material(cli.parse_args().source_dir)
    expected_early = "2023-08-21T06:00:00Z"
    expected_late = "2023-08-21T10:15:00Z"
    assert db.instant(expected_early) < db.instant(news["first_published_at"]) < db.instant(expected_late)
    july = replay("2023-07-01T12:00:00Z",case,news)
    before, after = replay(expected_early,case,news), replay(expected_late,case,news)
    print(json.dumps({"official_announcement":news["first_published_at"],"previous_month":july,"before":before,"after":after},indent=2))
    expected = {"previous month":[0,1],"before on release day":[0,1],"after":[0,0]}
    states = {"previous month":july,"before on release day":before,"after":after}
    observed = {k:[r["queued"] for r in states[k]["watches"]] for k in expected}
    if observed != expected:
        raise SystemExit(f"FAIL. Expected and observed (completion, UK clearance): {expected} / {observed}")

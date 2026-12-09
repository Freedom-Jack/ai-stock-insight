"""Recheck today's official feeds against an in-memory copy of a personal desk."""

import argparse
import json
import secrets
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from stockinsight import assistant_mcp, db, evidence, goals, market_statements, proactive

EXPECTED = {
    "cisa_news": "https://www.cisa.gov/news-events/news/joint-statement-recent-advances-cryptographic-and-cybersecurity-capabilities",
    "openai_news": "https://openai.com/index/joint-statement-post-quantum-cryptography",
}


def call(conn, name, **args):
    result = assistant_mcp.rpc(conn, "tools/call", {"name": name, "arguments": args})
    if result["isError"]:
        raise ValueError(result["content"][0]["text"])
    return json.loads(result["content"][0]["text"])


def replay(conn):
    before = call(conn, "monitor_health")
    original_pending = {j["job_id"] for j in before["pending"]}
    # Exercise a separate instruction on this disposable copy so the genuine pending case competes for polling.
    goals.save(conn, {"key": "incident-replay-20261203", "scope": "watchlist", "daily_limit": "3",
                      "objective": "Monitor official cross-market cryptography statements.",
                      "cadence": "sunday", "clock": "10:00", "timezone": "America/New_York"})
    context = market_statements.scope_listing(goals.listings(conn, "watchlist"))
    captures = {}
    for route in market_statements.ROUTES:
        receipt = evidence.capture_public(conn, context, route)
        captures[route] = {"status": receipt["status"], "passages": len(receipt.get("evidence_ids", []))}
        if receipt["status"] != "ok":
            raise ValueError(f"{route}: {receipt.get('message', receipt['status'])}")
    for _ in range(6):
        proactive.tick(conn)
    ready = call(conn, "monitor_health")["pending"]
    processed = []
    for position, job in enumerate(ready, start=1):
        statement = job.get("statement", {})
        if job["job_id"] in original_pending or statement.get("source_url") not in EXPECTED.values():
            continue
        args = {"job_id": job["job_id"], "worker_key": secrets.token_urlsafe(24)}
        assignment = call(conn, "claim_research", **args)
        passage = call(conn, "read_evidence", **args, passage_id=assignment["event_passage"])
        report = call(conn, "accept_research", **args, passage_ids=[passage["id"]], calculation_ids=[],
                      hypothesis="Accelerated migration could change security spending over the coming year.",
                      alternative="Issuers may already have budgeted for this migration.",
                      next_check="Check dated issuer disclosures and independently observed market moves.")
        state = conn.execute("""SELECT j.state,d.state AS notice_state FROM assistant_jobs j
            LEFT JOIN goal_report_delivery g ON g.report_id=j.id
            LEFT JOIN delivery_notices d ON d.id=g.notice_id WHERE j.id=?""", (job["job_id"],)).fetchone()
        processed.append({"poll_position": position, "publisher": passage["origin"],
                          "url": report["citations"][0]["source_url"], "feed_time": passage["published_at"],
                          "observed_at": passage["available_at"], "has_agency_assessment":
                              "immediate and widespread" in passage["text"].lower(),
                          "verified_watchlist_mentions": report["verified_watchlist_mentions"],
                          "state": state["state"], "local_notice": state["notice_state"]})
    after = call(conn, "monitor_health")
    print(json.dumps({"original_jobs": before["jobs"], "captures": captures, "processed": processed,
                      "original_jobs_still_pending": len(original_pending.intersection(j["job_id"] for j in after["pending"])),
                      "work_dot": after["work_dot"]}, indent=2))
    accepted = {job["publisher"]: job["url"] for job in processed if job["state"] == "accepted"}
    return accepted == EXPECTED and any(job["has_agency_assessment"] for job in processed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("personal_database", type=Path, help="Existing personal SQLite file, opened read-only")
    args = parser.parse_args()
    uri = args.personal_database.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(db.connect(":memory:")) as copy:
        with closing(sqlite3.connect(uri, uri=True)) as original:
            original.execute("PRAGMA query_only=ON")
            original.backup(copy)
        if copy.execute("SELECT max(version) FROM migrations").fetchone()[0] != len(db.migrations()):
            raise SystemExit("Use the checkout that matches the desk schema.")
        raise SystemExit(0 if replay(copy) else "Both December statements were not available for a new case in this live window. Use the frozen replay for historical verification.")

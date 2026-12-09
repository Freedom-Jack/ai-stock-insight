"""Capture the public joint statement in a fresh workspace and research its actual sealed edition."""

import json
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stockinsight import db, evidence, impact_research, universe


def check(path):
    with closing(db.connect(path)) as conn:
        # The earlier cross-market announcement store needs an instrument for foreign keys.
        # This public example is independent of personal membership and broker credentials.
        universe.import_snapshot(conn, b"ticker\nMSFT", complete=True)
        listing = dict(conn.execute("SELECT * FROM instruments").fetchone())
        receipt = evidence.capture_public(conn, listing, "openai_news")
        print(json.dumps(dict(seed_capture=receipt["status"], received=receipt.get("checked_at"),
                              count=len(receipt.get("evidence_ids", [])))), flush=True)
        row = conn.execute("""SELECT e.id FROM event_versions e JOIN evidence_passages p ON p.id=e.source_ref
            JOIN documents d ON d.id=p.document_id WHERE d.origin='openai_news' AND
            json_extract(p.locator,'$.link')='https://openai.com/index/joint-statement-post-quantum-cryptography'
            ORDER BY e.commit_seq DESC LIMIT 1""").fetchone()
        if not row:
            raise SystemExit("The original publisher item was unavailable in this capture.")
        report = impact_research.run(conn, "legacy-" + row[0], 1, budget=6)
    with closing(db.connect(path)) as reopened:
        saved = impact_research.read(reopened, report["edition"])
        assert saved["seed"] == report["seed"] and saved["findings"] == report["findings"]
        print(json.dumps(dict(seed=saved["seed"]["url"], published=saved["seed"]["published_at"],
                             received=saved["seed"]["received_at"], cutoff=saved["cutoff"], requests=saved["requests"],
                             findings=[(f["source"], f["title"], f["url"], f["role"]) for f in saved["findings"]],
                             candidates=[c["ticker"] for c in saved["candidates"]], gaps=saved["gaps"],
                             persisted=True, api_cost_usd=saved["cost_usd"]), ensure_ascii=True, indent=2))


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        check(Path(folder) / "research.sqlite3")

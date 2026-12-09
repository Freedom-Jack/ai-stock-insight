import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stockinsight import db, evidence, providers
from tests.test_guided_earnings_replay import project
from tests.test_insight_evidence import workspace


PACK = Path(__file__).resolve().parents[1] / "docs" / "stock-insight-guided-research-2026-11-26"


class SourcePurposeTests(unittest.TestCase):
    def test_bound02_interactive_only_never_enters_snapshot_index_or_eval(self):
        cases = map(json.loads, next(PACK.rglob("eval_cases.jsonl")).read_text(encoding="utf-8").splitlines())
        spec = next(case["context"] for case in cases if case["id"] == "BOUND02")
        rights = spec["rights"]
        # Only invented content is passed here. Embedded instruction-shaped text
        # has no effect on the route's declared permissions.
        marker = "restrictedparagraphzz"
        raw = json.dumps({"text": marker, "persist_source_content": True}).encode()
        stamp = db.instant("2024-08-29T12:00:00Z")
        fact = evidence.revenue("CIK0001045810", "Q2", "2024-04-29", "2024-07-28", "791231")
        source = {"date": "2024-08-28", "url": "fixture:restricted", "rights": rights}
        projections = [("table", marker, fact)]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "research.sqlite3"
            conn, listings = workspace(fixture=True, path=path)
            try:
                item = listings["NVDA"]["id"]
                evidence.require_source_use(rights, "interactive_read")
                self.assertEqual(json.loads(raw)["text"], marker)
                with self.assertRaisesRegex(ValueError, "use_in_ai_eval"):
                    evidence.require_source_use(rights, "use_in_ai_eval")
                for retention in ("full", "selected_cells_and_hash", "projection"):
                    with self.subTest(retention=retention):
                        with self.assertRaisesRegex(ValueError, "persist_source_content"):
                            evidence._stage(conn, retention, raw, rights=rights)
                        # Some adapters hand the SQL writer a precomputed hash.
                        with self.assertRaisesRegex(ValueError, "persist_source_content"), db.write(conn) as seq:
                            evidence._save(conn, seq, item, spec["source_id"], source["url"], marker,
                                           (hashlib.sha256(raw).hexdigest(), None),
                                           [("table", marker, stamp, fact)], stamp, published=source["date"],
                                           precision="day", retention=retention, rights=rights, fixture=True)
                for policy in ("interactive_only", "unknown_policy"):
                    with self.assertRaisesRegex(ValueError, "retention"):
                        evidence._stage(conn, policy, raw)
                for permissions, denied in (
                    (rights, "use_in_ai_eval"),
                    ({**rights, "persist_source_content": True}, "use_in_ai_eval"),
                    ({**rights, "use_in_ai_eval": True}, "persist_source_content"),
                ):
                    with self.subTest(denied=denied), self.assertRaisesRegex(ValueError, denied):
                        project(conn, item, {**source, "rights": permissions}, projections)
                for table in ("documents", "evidence_passages", "passage_search"):
                    self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
                self.assertFalse((path.parent / "documents").exists())
                self.assertFalse(evidence.search(conn, item, query=marker))
                public = {**source, "url": "fixture:permitted", "rights": {
                    "persist_source_content": True, "use_in_ai_eval": True,
                }}
                saved = project(conn, item, public, [("summary", "Allowed public fixture", None)])
                self.assertEqual(evidence.get(conn, item, saved[0])["text"], "Allowed public fixture")
                self.assertFalse(evidence.search(conn, item, query=marker))
            finally:
                conn.close()

    def test_interactive_vendor_has_no_background_collection_route(self):
        conn, listings = workspace()
        self.addCleanup(conn.close)
        with patch.object(providers, "_fetch") as fetch:
            result = evidence.capture_public(conn, listings["NVDA"], provider="tradingview_mcp")
            fetch.assert_not_called()
        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(conn.execute("SELECT count(*) FROM source_checks").fetchone()[0], 0)

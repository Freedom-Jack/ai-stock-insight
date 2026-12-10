import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stockinsight import db, evidence, research, universe


class Research(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.conn = db.connect(Path(self.temp.name) / "test.sqlite3")
        self.addCleanup(self.conn.close)
        universe.import_snapshot(self.conn, b"ticker\nAAA\nBBB", complete=True)
        self.first, self.second = [r["id"] for r in universe.watchlist(self.conn)["watchlists"][0]["members"]]
        self.owner = "this-is-the-first-worker"
        self.stamp = "2025-08-14T12:00:00Z"

    def save(self, ref, *, listing=None, received=None, financial=None, retention="excerpt"):
        raw = ref.encode()
        item = evidence.capture(
            self.conn,
            source_url="https://example.org/releases/" + ref,
            title=ref,
            raw=raw,
            instrument_id=listing or self.first,
            published_at="2025-08-13T10:00:00Z",
            received_at=received or self.stamp,
            passages=[{"text": ref, "locator": "paragraph-1", "financial": financial}],
            retention=retention,
        )
        return item["passage_ids"][0]

    def test_cutoff_scope_read_before_cite_history_and_idempotency(self):
        p = self.save("disclosure", retention="full")
        self.assertEqual(p, self.save("disclosure", retention="full"))
        digest = hashlib.sha256(b"disclosure").hexdigest()
        self.assertEqual((Path(self.temp.name) / "documents" / digest).read_bytes(), b"disclosure")
        foreign = self.save("other", listing=self.second)
        future = self.save("later", received="2025-08-15T12:00:00Z")
        with self.assertRaisesRegex(ValueError, "different issuer"):
            research.ask(
                self.conn, "Wrong issuer", instrument_id=self.first, cutoff=self.stamp, passage_ids=[foreign]
            )
        job = research.ask(
            self.conn, "Review disclosure", instrument_id=self.first, cutoff=self.stamp, request_key="ask"
        )
        self.assertEqual(
            job,
            research.ask(
                self.conn, "Review disclosure", instrument_id=self.first, cutoff=self.stamp, request_key="ask"
            ),
        )
        late = self.save("backdated")
        j = job["job_id"]
        research.claim(self.conn, j, self.owner)
        with self.assertRaises(ValueError):
            research.claim(self.conn, j, "concurrent-worker-key")
        for ref in (future, foreign, late):
            with self.assertRaises(ValueError):
                research.read(self.conn, j, self.owner, ref)
        args = (self.conn, j, self.owner, [p], [], "Improved margins", "Check pricing", "Read next report")
        with self.assertRaises(ValueError):
            research.accept(*args)
        self.assertEqual(research.read(self.conn, j, self.owner, p)["version_hash"], digest)
        accepted = research.accept(*args)
        self.assertEqual(accepted, research.accept(*args))
        following = research.follow_up(self.conn, job["case_id"], "Check a later source", "next")
        self.assertEqual(
            following, research.follow_up(self.conn, job["case_id"], "Check a later source", "next")
        )
        self.assertEqual(len(research.case(self.conn, job["case_id"])["jobs"]), 2)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM outbox WHERE name='research.requested'").fetchone()[0], 2
        )

    def test_revised_event_freezes_its_own_passage_and_preserves_prior_conclusion(self):
        url = "https://example.org/release"

        def capture(raw, received):
            return evidence.capture(
                self.conn,
                source_url=url,
                title="Release",
                raw=raw,
                instrument_id=self.first,
                published_at=self.stamp,
                received_at=received,
                passages=[{"locator": "summary", "text": raw.decode()}],
            )["passage_ids"][0]

        p1 = capture(b"Originally reported result", self.stamp)
        first = research.ask(
            self.conn, "Interpret release", instrument_id=self.first, cutoff=self.stamp, passage_ids=[p1]
        )
        later = "2025-08-15T12:00:00Z"
        p2 = capture(b"Corrected result", later)
        new = research.follow_up(
            self.conn, first["case_id"], "Inspect correction", "edition2", cutoff=later, passage_ids=[p2]
        )
        self.assertEqual(new["case_id"], first["case_id"])
        for job, ref in ((first, p1), (new, p2)):
            research.claim(self.conn, job["job_id"], self.owner)
            research.read(self.conn, job["job_id"], self.owner, ref)
            if job == first:
                with self.assertRaises(ValueError):
                    research.read(self.conn, job["job_id"], self.owner, p2)
            research.accept(self.conn, job["job_id"], self.owner, [ref], [], "See reported text", "", "")
        jobs = research.case(self.conn, first["case_id"])["jobs"]
        self.assertEqual(
            [j["result"]["citations"][0]["text"] for j in jobs],
            ["Originally reported result", "Corrected result"],
        )

    def test_comparison_verifies_basis_and_registers_receipt(self):
        current = evidence.revenue("A", "2025 Q2", "2025-04-01", "2025-06-30", "150")
        prior = evidence.revenue("A", "2025 Q1", "2025-01-01", "2025-03-31", "100")
        first = self.save("current", financial=current)
        baseline = self.save("prior", financial=prior)
        other = self.save("foreign-unit", financial={**prior, "currency": "EUR"})
        j = research.ask(self.conn, "Compare eligible periods", instrument_id=self.first)["job_id"]
        research.claim(self.conn, j, self.owner)
        with self.assertRaises(ValueError):
            research.compare(self.conn, j, self.owner, first, other)
        result = research.compare(self.conn, j, self.owner, first, baseline)
        self.assertEqual(result["percent_change"], "50")
        self.assertEqual(result, research.compare(self.conn, j, self.owner, first, baseline))
        stored = research.accept(self.conn, j, self.owner, [first, baseline], [result["receipt"]], "", "", "")
        self.assertEqual(stored["calculations"][0]["input_ids"], [first, baseline])

    def test_empty_job_closes_as_gap_and_later_followup_accepts_evidence(self):
        initial = research.ask(self.conn, "Review a new subject", instrument_id=self.first)
        job = initial["job_id"]
        reason = "No public filings received by this cutoff."
        next_check = "Acquire official filings and request a new cutoff."
        research.claim(self.conn, job, self.owner)
        with self.assertRaises(ValueError):
            research.accept(self.conn, job, self.owner, [], [], "Profits increased", "", "")
        gap = research.close_gap(self.conn, job, self.owner, reason, next_check)
        self.assertEqual((gap["state"], gap["gap_code"], gap["citations"]), ("gap", "no_eligible_evidence", []))
        self.assertNotIn("hypothesis", gap)
        self.assertEqual(research.close_gap(self.conn, job, self.owner, reason, next_check), gap)
        self.assertEqual(self.conn.execute("SELECT active FROM outbox WHERE id=?", (job,)).fetchone()[0], 0)
        self.assertEqual(research.claim(self.conn, job, "another-worker-key")["state"], "gap")
        with self.assertRaises(ValueError):
            research.close_gap(self.conn, job, self.owner, "changed", next_check)
        p = self.save("new")
        later = research.follow_up(self.conn, initial["case_id"], "Inspect the new documents", "retry")[
            "job_id"
        ]
        research.claim(self.conn, later, self.owner)
        with self.assertRaisesRegex(ValueError, "Eligible evidence exists"):
            research.close_gap(self.conn, later, self.owner, reason, next_check)
        research.read(self.conn, later, self.owner, p)
        research.accept(self.conn, later, self.owner, [p], [], "A filing was received", "", "")
        self.assertEqual(
            [j["state"] for j in research.case(self.conn, initial["case_id"])["jobs"]], ["gap", "accepted"]
        )

    def test_issuer_case_only_sees_its_verified_frozen_issuer(self):
        from stockinsight import watch_sources
        prior = research.ask(self.conn,"Watch an unresolved listing",instrument_id=self.first)
        with db.write(self.conn):
            watch_sources._apply_directory(
                self.conn,
                [("AAA", "NYSE", "STK", "Same Issuer"), ("BBB", "NYSE", "STK", "Other Issuer")],
                "nasdaq",
            )
            watch_sources._apply_directory(
                self.conn,
                [("NYSE", "AAA", "0000000001", "Same Issuer"), ("NYSE", "BBB", "0000000002", "Other Issuer")],
                "sec",
            )
        self.assertIsNone(research.claim(self.conn,prior["job_id"],self.owner)["issuer_cik"])
        resolved = research.follow_up(self.conn,prior["case_id"],"Now that the listing is resolved","identity")
        self.assertEqual(research.claim(self.conn,resolved["job_id"],self.owner)["issuer_cik"],"0000000001")
        good = self.save("issuer-one")
        other = self.save("issuer-two", listing=self.second)
        with self.assertRaises(ValueError):
            research.ask(self.conn, "Wrong pinned issuer", issuer_cik="0000000001", passage_ids=[other])
        job = research.ask(self.conn, "Research issuer across listings", issuer_cik="0000000001")["job_id"]
        claim = research.claim(self.conn, job, self.owner)
        self.assertEqual(claim["issuer_cik"], "0000000001")
        self.assertIsNone(claim["instrument_id"])
        self.assertEqual([s["id"] for s in research.sources(self.conn, job, self.owner)], [good])
        with self.assertRaisesRegex(ValueError, "scope"):
            research.read(self.conn, job, self.owner, other)

    def test_sec_capture_preserves_bytes_and_enters_only_a_later_assignment(self):
        from stockinsight import watch_sources

        with db.write(self.conn):
            watch_sources._apply_directory(self.conn, [("AAA", "NYSE", "STK", "Issuer A")], "nasdaq")
            watch_sources._apply_directory(self.conn, [("NYSE", "AAA", "0000000001", "Issuer A")], "sec")
        packet = {
            "cik": 1,
            "taxonomy": "us-gaap",
            "tag": evidence.SEC_TAG,
            "units": {
                "USD": [
                    {
                        "form": "10-Q",
                        "start": "2025-01-01",
                        "end": "2025-03-31",
                        "filed": "2025-04-30",
                        "val": 100,
                        "accn": "0000000001-25-000001",
                    }
                ]
            },
        }
        raw = json.dumps(packet).encode()
        first = research.ask(self.conn, "Retrieve SEC quarterly revenue", instrument_id=self.first)
        research.claim(self.conn, first["job_id"], self.owner)
        with patch.object(watch_sources, "get_bytes", return_value=raw) as fetch:
            saved = research.capture_public(self.conn, first["job_id"], self.owner, "sec")
        self.assertIn("/companyconcept/CIK0000000001/us-gaap/", fetch.call_args.args[0])
        self.assertEqual(
            (Path(self.temp.name) / "documents" / hashlib.sha256(raw).hexdigest()).read_bytes(), raw
        )
        self.assertEqual(research.sources(self.conn, first["job_id"], self.owner), [])
        follow = research.follow_up(self.conn, first["case_id"], "Inspect quarterly facts", "sec")
        research.claim(self.conn, follow["job_id"], self.owner)
        source = research.read(self.conn, follow["job_id"], self.owner, saved["passage_ids"][0])
        self.assertEqual((source["locator"], source["financial"]["value"]), ("/units/USD/0/val", "100"))

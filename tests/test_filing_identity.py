import hashlib
import json
import unittest
from contextlib import closing

from stockinsight import db, monitor_feeds, monitor_stream, routing, universe


def digest(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class FilingIdentityTests(unittest.TestCase):
    source = monitor_feeds.source_for_issuer("0000000012")
    stamp = db.instant("2025-01-15T13:00:00Z")

    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(":memory:")))
        self.conn.execute("INSERT INTO instruments(id,identity_key,ticker,resolution_status) VALUES('a','abc','ABC','provisional')")
        self.listings = [{"id": "a", "ticker": "ABC", "cik": self.source.cik}]

    def filing(self, shifted=False, codes="8.01"):
        rows = dict(accessionNumber=["0000000012-25-000001"], form=["8-K"], primaryDocument=["primary.htm"],
                    filingDate=["2025-01-14"], acceptanceDateTime=["2025-01-14T13:00:00Z"], items=[codes])
        if shifted:
            # A new, unrelated Form 4 moves the existing filing down one row.
            for column, value in zip(rows.values(), ("0000000012-25-000002", "4", "own.xml", "2025-01-15",
                                                    "2025-01-15T12:59:30Z", ""), strict=True):
                column.insert(0, value)
        raw = json.dumps(dict(cik=12, name="Example Inc", filings={"recent": rows})).encode()
        item, = monitor_feeds.parse(self.source, raw)
        return item, raw

    def record(self, item, raw, *, baseline=False, source=None):
        with db.write(self.conn):
            return monitor_stream.record(self.conn, source or self.source, item, raw, self.stamp,
                                         self.listings, baseline=baseline)

    def test_stable_digest_matches_original_monitor_and_keeps_real_revisions(self):
        first, raw = self.filing()
        self.assertTrue(self.record(first, raw, baseline=True))
        original = {k: v for k, v in first.items() if k not in ("recent_index", "items")}
        self.assertEqual(self.conn.execute("SELECT digest FROM event_versions").fetchone()[0], digest(original))
        shifted, raw = self.filing(True)
        self.assertEqual((first["recent_index"], shifted["recent_index"]), (0, 1))
        self.assertFalse(self.record(shifted, raw))
        self.assertTrue(self.record(*self.filing(True, "2.02,8.01")))
        self.assertTrue(self.record(shifted, raw))  # The latest version changed again.
        self.assertTrue(self.record(dict(shifted, url="https://www.sec.gov/revised.htm"), raw))

    def test_indexed_baseline_survives_upgrade_without_realert(self):
        self.check_upgrade()

    def test_indexed_witness_keeps_its_own_evidence_when_edgar_was_first(self):
        first, _ = self.filing()
        edgar = dict(first, title="EDGAR notice", text="EDGAR summary", url="https://www.sec.gov/index.htm")
        self.assertTrue(self.record(edgar, b"index", baseline=True, source=monitor_feeds.SOURCES["edgar_8k"]))
        self.check_upgrade(secondary=True)

    def check_upgrade(self, secondary=False):
        first, raw = self.filing()
        self.assertEqual(self.record(first, raw, baseline=True), not secondary)
        # Recreate a database that already stored the research projection.
        self.conn.execute("UPDATE event_versions SET digest=? WHERE source_id=?", (digest(first), self.source.id))
        self.conn.execute("UPDATE event_evidence SET witness_digest=? WHERE witness_source=?", (digest(first), self.source.id))
        self.assertFalse(self.record(*self.filing(True)))
        routing.maintain(self.conn, self.stamp)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM event_versions").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM agent_tasks").fetchone()[0], 0)
        self.assertTrue(self.record(*self.filing(True, "2.02")))
        self.assertEqual(self.conn.execute("SELECT lane FROM event_versions WHERE version=2").fetchone()[0], "fast")


class OwnershipScopeTests(unittest.TestCase):
    source = monitor_feeds.SOURCES["edgar_form4"]
    stamp = db.instant("2025-01-15T13:00:00Z")

    def setUp(self):
        self.conn = self.enterContext(closing(db.connect(":memory:")))
        self.conn.execute("INSERT INTO listing_directory VALUES('sec','ABC','NASDAQ','Example',NULL,'0000000012','2025-01-01')")
        universe.import_snapshot(self.conn, b"ticker,listing_exchange,security_type,currency\nABC,NASDAQ,STK,USD",
                                 source_id="following", complete=True)
        self.listings = universe.active_instruments(self.conn)

    @staticmethod
    def entry(n, cik=12, role="Issuer", *, path_cik=None, form="4"):
        accession = f"0000000099-25-{n:06d}"
        name = "Alpha" if role == "Reporting" else "Example"
        return f"""<entry><id>urn:tag:sec.gov,2008:accession-number={accession}</id>
            <title>{form} - {name} ({cik:010d}) ({role})</title><category term="{form}"/>
            <updated>2025-01-15T12:59:30Z</updated><summary>Index notice</summary>
            <link href="https://www.sec.gov/Archives/edgar/data/{path_cik or cik}/{accession.replace('-', '')}/{accession}-index.htm"/>
            </entry>"""

    def ingest(self, *entries, baseline=False):
        raw = ('<feed xmlns="http://www.w3.org/2005/Atom">' + "".join(entries) + "</feed>").encode()
        item, = monitor_feeds.parse(self.source, raw)
        with db.write(self.conn):
            return monitor_stream.record(self.conn, self.source, item, raw, self.stamp, self.listings, baseline=baseline)

    def test_single_issuer_reaches_batch_and_amendment_gets_its_own_accession(self):
        owner, issuer = self.entry(1, 99, "Reporting"), self.entry(1)
        self.assertTrue(self.ingest(owner, issuer))
        self.assertFalse(self.ingest(issuer, owner))
        self.assertFalse(self.ingest(owner))
        self.assertTrue(self.ingest(self.entry(2, form="4/A")))
        self.assertEqual({r[0] for r in self.conn.execute("SELECT admission_reason FROM event_versions")}, {"watched_ownership"})
        routing.maintain(self.conn, "2025-01-15T13:05:00Z")
        task, = self.conn.execute("SELECT * FROM agent_tasks")
        self.assertEqual(task["lane"], "batch")
        items = json.loads(task["context"])["items"]
        self.assertEqual([item["headline"].split()[0] for item in items], ["4", "4/A"])
        for item in items:
            self.assertIsNone(item["structured"])
            self.assertEqual(item["source_symbols"], ["ABC"])
            self.assertEqual(item["received_at"], self.stamp)
            self.assertIn("(0000000012) (Issuer)", item["passages"][0]["text"])
        self.assertEqual({r[0] for r in self.conn.execute("SELECT issuer_cik FROM documents")}, {"0000000012"})
        routing.maintain(self.conn, "2025-01-15T16:00:00Z")
        self.assertEqual(self.conn.execute("SELECT state FROM agent_tasks").fetchone()[0], "expired")
        self.assertEqual(routing.inbox(self.conn)["items"], [])

    def test_issuer_binding_keeps_legacy_key_and_digest(self):
        self.ingest(self.entry(1), baseline=True)
        row = self.conn.execute("SELECT * FROM event_versions").fetchone()
        self.assertEqual(row["event_id"], digest([self.source.id, row["external_id"]])[:32])
        legacy = dict(form="4", cik=None, external_id=row["external_id"], url=row["url"], title=row["title"],
                      text="Index notice", updated_at=row["updated_at"], published_at=None)
        self.assertEqual(row["digest"], digest(legacy))
        self.assertFalse(self.ingest(self.entry(1, 99, "Reporting"), self.entry(1)))

    def test_missing_conflicting_unwatched_and_unverified_issuers_stay_quiet(self):
        self.ingest(self.entry(1, role="Reporting"), baseline=True)
        self.assertFalse(self.ingest(self.entry(1), self.entry(1, role="Reporting")))
        self.ingest(self.entry(2, role="Reporting"))
        self.ingest(self.entry(3, role="Reporting"), self.entry(3, 99))
        self.ingest(self.entry(4), self.entry(4, 99))
        self.ingest(self.entry(5, path_cik=99))
        self.ingest(self.entry(6).replace("000000009925000006/", "000000009925000007/"))
        self.listings[0]["resolution_status"] = "issuer_unverified"
        self.ingest(self.entry(7))
        self.assertEqual(dict(self.conn.execute("SELECT admission_reason,count(*) FROM event_versions GROUP BY 1")),
                         {"baseline": 1, "unscoped_ownership": 6})
        routing.maintain(self.conn, "2025-01-15T13:05:00Z")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM agent_tasks").fetchone()[0], 0)

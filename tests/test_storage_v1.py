import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import agent_tasks, backup, config, db, evidence, ownership, portfolio, research
from tests.test_portfolio_v1 import packet


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "workspace" / "research.sqlite3"

    def test_baseline_and_atomic_upgrade(self):
        with patch.object(db,"migrations",return_value=db.migrations()[:1]), closing(db.connect(self.path)) as conn:
            count = conn.execute("SELECT count(*) FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")
            self.assertEqual(count.fetchone()[0], 20)
            self.assertEqual(db.schema_version(conn), 1)
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            conn.execute("INSERT INTO outbox(id,name,payload,created_at) VALUES('old','alert.qualified','{}',?)",(db.now(),))
        with closing(db.connect(self.path)) as conn:
            self.assertEqual(db.schema_version(conn),len(db.migrations()))
            self.assertEqual(conn.execute("SELECT id FROM outbox").fetchone()[0],"old")
            self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())
        invalid = "CREATE TABLE transient(id INTEGER); INSERT INTO absent VALUES(1);"
        with patch.object(db, "migrations", return_value=(*db.migrations(), invalid)):
            with self.assertRaises(sqlite3.OperationalError):
                db.connect(self.path)
        with closing(db.connect(self.path)) as conn:
            self.assertEqual(db.schema_version(conn),len(db.migrations()))
            self.assertIsNone(conn.execute("SELECT name FROM sqlite_schema WHERE name='transient'").fetchone())
        old = self.root / "old.sqlite3"
        with closing(sqlite3.connect(old)) as conn:
            conn.execute("CREATE TABLE migrations(version INTEGER)")
        before = old.read_bytes()
        with self.assertRaisesRegex(ValueError, "new v1"):
            db.connect(old)
        self.assertEqual(before, old.read_bytes())
        self.assertEqual(list(self.root.glob("old.sqlite3-*")), [])

    def test_process_lock_releases_on_exit(self):
        self.path.parent.mkdir()
        program = ("from stockinsight.ownership import scheduler\nimport sys\n"
                   "with scheduler(sys.argv[1]): pass")
        argv = [sys.executable, "-B", "-c", program, str(self.path)]
        with ownership.scheduler(self.path):
            other = subprocess.run(argv, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(other.returncode, 0)
            self.assertIn("running scheduler", other.stderr)
        subprocess.run(argv, capture_output=True, check=True, timeout=15)

    def test_setting_up_pull_does_not_upgrade_a_running_older_workspace(self):
        from stockinsight.__main__ import main
        previous = db.migrations()[:-1]
        with patch.object(db,"migrations",return_value=previous), closing(db.connect(self.path)) as conn:
            conn.execute("INSERT INTO outbox(id,name,payload,created_at) VALUES('queued','alert.qualified','{}',?)",
                         (db.now(),))
        with ownership.scheduler(self.path), patch.dict(os.environ,STOCKINSIGHT_MCP_KEY=""), patch("builtins.print"):
            self.assertEqual(main(["--data-dir",str(self.path.parent),"key","mcp"]),0)
            self.assertTrue(config.secret(self.path.parent,"mcp"))
            with self.assertRaisesRegex(ValueError,"running scheduler"):
                db.connect(self.path)
            with closing(sqlite3.connect(self.path)) as conn:
                self.assertEqual(db.schema_version(conn),len(previous))
        with closing(db.connect(self.path)) as conn:
            self.assertEqual(db.schema_version(conn),len(previous)+1)
            self.assertEqual(tuple(conn.execute("SELECT id,first_fetched_at FROM outbox").fetchone()),("queued",None))

    def test_v2_active_research_requeues_once_and_old_lease_loses_access(self):
        with patch.object(db,"migrations",return_value=db.migrations()[:2]), closing(db.connect(self.path)) as conn:
            stamp = db.now()
            conn.execute("INSERT INTO research_cases VALUES('case-old',NULL,NULL,'Review disclosure',?)",(stamp,))
            conn.execute("""INSERT INTO research_jobs(id,case_id,ordinal,request_key,question,cutoff,frozen_seq,
                         state,owner,lease_until,created_at) VALUES('old','case-old',1,'req','Review disclosure',?,0,
                         'running',?,'9999',?)""",(stamp,agent_tasks.digest("old-worker-capability"),stamp))
        with closing(db.connect(self.path)) as conn:
            self.assertIsNone(conn.execute("SELECT owner FROM research_jobs WHERE id='old'").fetchone()[0])
            with self.assertRaises(ValueError):
                research.sources(conn,"old","old-worker-capability")
            job = agent_tasks.claim(conn,"public")
            self.assertEqual((job["task_id"],job["kind"]),("old","research"))
            self.assertFalse(agent_tasks.claim(conn,"public"))
            agent_tasks.submit(conn,"public","old",job["lease"],{"reason":"No original at cutoff",
                               "next_check":"Open follow-up"},research.apply)
            self.assertEqual(research.case(conn,"case-old")["jobs"][0]["state"],"gap")

    def test_refuses_shared_workspace_and_linked_database(self):
        self.path.parent.mkdir(mode=0o700)
        if os.name == "nt":
            import win32security as security
            from ntsecuritycon import FILE_GENERIC_READ

            security_info = security.DACL_SECURITY_INFORMATION
            descriptor = security.GetNamedSecurityInfo(str(self.path.parent), security.SE_FILE_OBJECT, security_info)
            acl = descriptor.GetSecurityDescriptorDacl()
            acl.AddAccessAllowedAce(security.ACL_REVISION, FILE_GENERIC_READ,
                                    security.CreateWellKnownSid(security.WinWorldSid))
            security.SetNamedSecurityInfo(str(self.path.parent), security.SE_FILE_OBJECT, security_info,
                                          None, None, acl, None)
            with self.assertRaisesRegex(ValueError, "grants access outside"):
                db.connect(self.path)
            self.assertFalse(self.path.exists())
            return
        self.path.parent.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "private"):
            db.connect(self.path)
        self.assertFalse(self.path.exists())
        self.path.parent.chmod(0o700)
        other = self.root / "untouched.sqlite3"
        self.path.symlink_to(other)
        with self.assertRaisesRegex(ValueError, "links"):
            db.connect(self.path)
        self.assertFalse(other.exists())

    def test_credentials_and_private_files(self):
        folder = self.path.parent
        with patch.dict(os.environ, {"STOCKINSIGHT_MCP_KEY":"", "STOCKINSIGHT_PORTFOLIO_KEY":"", "STOCKINSIGHT_WEB_PASSWORD":""}):
            self.assertIsNone(config.secret(folder, "portfolio"))
            key = config.secret(folder, "mcp", create=True)
            self.assertEqual(key, config.secret(folder, "mcp", create=True))
            self.assertNotEqual(key, config.secret(folder, "web", create=True))
            with patch.dict(os.environ, {"STOCKINSIGHT_MCP_KEY": "configured-key"}):
                self.assertEqual(config.secret(folder, "mcp"), "configured-key")
        ref = config.store_subscription(folder, b"private")
        self.assertEqual(config.read_subscription(folder, ref), b"private")
        if os.name == "posix":
            secret_file = folder / "secrets" / ref
            self.assertEqual(secret_file.stat().st_mode & 0o077, 0)
            secret_file.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "private"):
                config.read_subscription(folder, ref)
        config.remove_subscription(folder, ref)
        self.assertFalse((folder / "secrets" / ref).exists())

    def test_backup_and_restore_frozen_objects_without_delivery_capabilities(self):
        source = b"source report"
        with closing(db.connect(self.path)) as conn:
            evidence.capture(conn, source_url="https://example.com/release", title="Release", raw=source,
                             retention="full", passages=[{"locator":"line 1", "text":"source report"}])
            with db.write(conn):
                conn.execute("INSERT INTO subscriptions VALUES(?,?,?,?,?)",
                             ("s", "alert.qualified", "private-file-ref", "2099-01-01", db.now()))
                conn.execute("INSERT INTO outbox(id,name,payload,created_at) VALUES(?,?,?,?)",
                             ("a", "alert.qualified", "{}", db.now()))
                conn.execute("INSERT INTO deliveries(event_id,subscription_id,state,next_at) VALUES('a','s','pending',?)",
                             (db.now(),))
            ref = portfolio.register(self.path.parent / "portfolio", packet())
            port_report = portfolio.compare(self.path.parent / "portfolio", ref, [],
                {"kind":"historical_worst","benchmark":"SPY","count":1}, packet()["as_of"])
            token = config.store_subscription(self.path.parent, b"example capability")
            job = research.ask(conn, "Pending at backup time")["job_id"]
            research.claim(conn, job, "worker-for-backup-test")
            saved = backup.create(self.path, self.root / "backup")
            self.assertEqual(conn.execute("SELECT state FROM deliveries").fetchone()[0], "pending")
            self.assertEqual(conn.execute("SELECT state FROM research_jobs WHERE id=?", (job,)).fetchone()[0], "running")
        self.assertGreaterEqual(backup.verify(saved)["files"], 4)
        restored = backup.restore(saved, self.root / "new")
        self.assertFalse((restored / "secrets" / token).exists())
        with closing(db.connect(restored / "research.sqlite3")) as conn:
            self.assertEqual(conn.execute("SELECT destination FROM subscriptions").fetchone()[0], "")
            self.assertEqual(conn.execute("SELECT state FROM deliveries").fetchone()[0], "retired")
            self.assertEqual(conn.execute("SELECT active FROM outbox").fetchone()[0], 0)
            self.assertEqual(tuple(conn.execute("SELECT state,owner,lease_until FROM research_jobs WHERE id=?", (job,)).fetchone()),
                             ("pending", None, None))
        self.assertEqual(portfolio.read_report(restored / "portfolio", port_report["report_ref"]), port_report)
        with self.assertRaises(FileExistsError):
            backup.restore(saved, restored)
        (saved / "documents" / hashlib.sha256(source).hexdigest()).write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError, "checksum"):
            backup.restore(saved, self.root / "bad")
        self.assertFalse((self.root / "bad").exists())

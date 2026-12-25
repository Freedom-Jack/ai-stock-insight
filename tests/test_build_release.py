"""Exercise release construction with a disposable repository and no GitHub access."""

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from ops import build_release
from stockinsight import db


class ReleaseBuildTests(unittest.TestCase):
    def setUp(self):
        # Keep even a caller's Git hooks, signing and worktree settings out of this synthetic repo.
        self.enterContext(patch.dict(os.environ, {
            **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        }, clear=True))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = folder / "source"
        self.output = folder / "out"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def snapshot(self, exclude=None):
        source = Path(__file__).resolve().parents[1]
        sql = {file.relative_to(source).as_posix() for file in (source / "stockinsight/sql").glob("*.sql")}
        runtime = build_release.REQUIRED | sql | {"stockinsight/config.py", "stockinsight/ownership.py"}
        extra = {"stockinsight/.env", "stockinsight/test_hidden.py", "stockinsight/private.sqlite3",
                 "stockinsight/__pycache__/db.pyc", "stockinsight/static/data.json", "ops/windows/notes.txt",
                 "ops/build_release.py", "tests/test_private.py", ".stockinsight/workspace/example.csv"}
        for name in (runtime | extra) - {exclude}:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if name in extra:
                target.write_text("# fixture", encoding="utf-8")
            else:
                target.write_bytes((source / name).read_bytes())
        self.git("add", "-f", ".")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD"), runtime

    def test_committed_only_reproducible_and_self_describing(self):
        commit, runtime = self.snapshot()
        (self.root / "stockinsight/sql/scheduler.sql").write_bytes(b"invalid dirty migration")
        (self.root / "stockinsight/ignored.py").write_bytes(b"local only")
        tag = build_release.build(self.root, commit, 13, self.output)
        self.assertEqual(tag, f"stock-insight-13-{commit[:12]}")
        self.assertEqual({p.name for p in self.output.iterdir()}, {"stock-insight.zip", "stock-insight.json"})
        archive = self.output / "stock-insight.zip"
        info = dict(format=1, commit=commit, sequence=13, schema=len(db.migrations()), contract=1)
        self.assertEqual(json.loads((self.output / "stock-insight.json").read_bytes()),
                         dict(info, sha256=hashlib.sha256(archive.read_bytes()).hexdigest(), size=archive.stat().st_size))
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(bundle.namelist(), sorted(runtime | {"release.json"}))
            self.assertEqual(json.loads(bundle.read("release.json")), info)
            for entry in bundle.infolist():
                self.assertEqual((entry.create_system, entry.external_attr >> 16, entry.compress_type),
                                 (3, stat.S_IFREG | 0o644, zipfile.ZIP_DEFLATED))
                if entry.filename.endswith((".png", ".ico")):
                    self.assertEqual(bundle.read(entry), (self.root / entry.filename).read_bytes())
        other = self.output.with_name("repeat")
        build_release.build(self.root, commit, 13, other)
        self.assertEqual(archive.read_bytes(), (other / archive.name).read_bytes())
        with self.assertRaises(FileExistsError):
            build_release.build(self.root, commit, 13, self.output)

    def test_bad_identity_or_incomplete_commit_produces_no_assets(self):
        commit, _ = self.snapshot(exclude="ops/release_host.py")
        for sha, sequence in [(commit[:12], 1), ("A" * 40, 1), (commit, 0), (commit, True)]:
            with self.subTest(sha=sha, sequence=sequence), self.assertRaisesRegex(ValueError, "positive"):
                build_release.build(self.root, sha, sequence, self.output)
        with self.assertRaisesRegex(ValueError, "HEAD"):
            build_release.build(self.root, "f" * 40, 1, self.output)
        with self.assertRaisesRegex(ValueError, "release_host"):
            build_release.build(self.root, commit, 1, self.output)
        self.assertFalse(self.output.exists())

    def test_missing_migration_blocks_packaging(self):
        commit, _ = self.snapshot(exclude="stockinsight/sql/scheduler.sql")
        with self.assertRaisesRegex(ValueError, "Packaged database check failed"):
            build_release.build(self.root, commit, 1, self.output)
        self.assertFalse(self.output.exists())

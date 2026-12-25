import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import backup, config, db


class StoragePolicy(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows paths")
    def test_precedence_and_no_silent_switch(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.dict(os.environ, LOCALAPPDATA=str(root / "local"), DEV_DATA_ROOT=str(root),
                        STOCKINSIGHT_DATA_DIR=""):
            self.assertEqual(config.data_dir(), root / "projects/ai-stock-insight/v1")
            os.environ["DEV_DATA_ROOT"] = str(root / "offline")
            with self.assertRaises(ValueError):
                config.data_dir()
            os.environ["DEV_DATA_ROOT"] = str(root)
            original = root / "local/StockInsight/v1"
            original.mkdir(parents=True)
            (original / "research.sqlite3").touch()
            with self.assertRaises(ValueError):
                config.data_dir()
            os.environ["STOCKINSIGHT_DATA_DIR"] = str(root / "custom")
            self.assertEqual(config.data_dir(), root / "custom")
            os.environ["STOCKINSIGHT_DATA_DIR"] = ""
            os.environ["DEV_DATA_ROOT"] = ""
            self.assertEqual(config.data_dir(), original)

    def test_checkpoint_rotation_preserves_other_files(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "v1/research.sqlite3"
        with closing(db.connect(path)):
            pass
        first = backup.checkpoint(path)
        manual = first.parent / "manual"
        manual.mkdir()
        second = backup.checkpoint(path)
        note = second / "keep.txt"
        note.write_text("user note")
        latest = [backup.checkpoint(path) for _ in range(3)]
        self.assertFalse(first.exists())
        self.assertTrue(manual.is_dir())
        self.assertTrue(note.is_file())
        for p in latest:
            self.assertGreater(backup.verify(p)["files"], 0)

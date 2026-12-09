"""Check that an open upstream CSV writer cannot silently remove and re-add a member.

Run from the repository root with .venv/Scripts/python.exe -B docs/acceptance/plan-001-repro.py.
The test serves an ordinary temporary desk with its normal foreground lifecycle.
"""

import json
import os
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from stockinsight import db, providers, watch_files, web


def active(conn):
    return [r[0] for r in conn.execute(
        """SELECT i.ticker FROM source_memberships m JOIN instruments i ON i.id=m.instrument_id
           WHERE m.source_id='semis' AND m.status='active' ORDER BY m.display_order"""
    )]


def check(folder):
    path = folder / "research.sqlite3"
    csv = folder / "semis.csv"
    header = b"ticker,listing_exchange,security_type,currency\n"
    prefix = header + b"AMD,NASDAQ,STK,USD\nTXN,NASDAQ,STK,USD\n"
    final_row = b"INTC,NASDAQ,STK,USD\n"
    csv.write_bytes(prefix + final_row)
    with closing(db.connect(path)) as conn:
        watch_files.bind(conn, "semis", csv)
        expected = active(conn)
        assert expected == ["AMD", "TXN", "INTC"]
        app = web.application(path, 18950, "private-test")
        auth = ("research", "private-test")
        with (patch.object(providers, "sec_contact", return_value=None),
              patch.object(providers, "_fetch", side_effect=providers.SourceError("unavailable", "Offline fixture"))):
            # Leave this handle open after a complete row. During the pause there is no upstream deletion.
            with csv.open("wb") as producer:
                producer.write(prefix)
                producer.flush()
                os.fsync(producer.fileno())
                with TestClient(app, base_url="http://127.0.0.1:18950") as browser:
                    time.sleep(4.5)
                    assert browser.get("/universe", auth=auth).status_code == 200
                    during = active(conn)
                    producer.write(final_row)
                    producer.flush()
                    os.fsync(producer.fileno())
            # Open the same ordinary desk again, allowing the completed file to be observed.
            with TestClient(app, base_url="http://127.0.0.1:18950") as browser:
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline and active(conn) != expected:
                    time.sleep(.2)
                assert browser.get("/watchlists/semis/history", auth=auth).status_code == 200
            final = active(conn)
            accepted = conn.execute(
                "SELECT count(*) FROM watchlist_snapshots WHERE source_id='semis' AND state='complete'"
            ).fetchone()[0]
            print(json.dumps({"expected": expected, "while_handle_open": during, "after_close": final,
                              "accepted_versions": accepted}, indent=2))
            return during == expected and final == expected and accepted == 1


if __name__ == "__main__":
    scratch = ROOT / ".stockinsight"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="verify-file-", dir=scratch) as folder:
        passed = check(Path(folder))
    raise SystemExit(0 if passed else 1)

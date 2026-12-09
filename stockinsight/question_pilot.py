"""Seed an independent reader from explicitly selected, verified private artifacts."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import assistant, portfolio, question_reader, question_sources, question_views
from . import db as research_db
from .portfolio_cli import read


def seed(database, snapshot, reports, *, replay=None, note=None, desk=False):
    frozen = read(snapshot)
    portfolio.validate(frozen, check_exchange_calendar=False)
    snapshot_ref = portfolio.digest(frozen)
    saved = []
    for path in sorted(reports, key=lambda p: (p.stat().st_mtime, p.name)):
        item = read(path)
        checksum = item.pop("integrity_sha256", None)
        if (
            portfolio.digest(item) != checksum
            or item["snapshot_ref"] != snapshot_ref
            or item["as_of"] != frozen["as_of"]
            or item["report_ref"]
            != portfolio.digest(
                [
                    item["method"],
                    snapshot_ref,
                    item["requested_alternatives"],
                    item["scenario"],
                    item["as_of"],
                ]
            )
        ):
            raise ValueError("A saved report failed verification against the selected snapshot.")
        finished = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        saved.append((item, finished))
    original = None
    if note:
        if note.stat().st_size > 512 * 1024:
            raise ValueError("Choose a bounded original analysis.")
        original = note.read_text(encoding="utf-8-sig")
    if desk:
        if database.exists():
            with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as check:
                if (
                    not check.execute("SELECT 1 FROM sqlite_master WHERE name='question_settings'").fetchone()
                    or not check.execute(
                        "SELECT 1 FROM question_settings WHERE key='seeded_trial'"
                    ).fetchone()
                ):
                    raise ValueError("Choose a fresh trial directory or the existing seeded trial.")
        connect = research_db.connect
    else:
        question_reader.initialize(database)
        connect = question_reader.connect
    with closing(connect(database)) as target, question_views.atomic(target):
        if desk:
            target.execute("INSERT OR IGNORE INTO question_settings VALUES('seeded_trial','1')")
            root = portfolio.store_root(target)
            portfolio.register(root, frozen)
        for i, (item, finished) in enumerate(saved):
            if desk:
                path = root / "reports" / (item["report_ref"] + ".json")
                if path.exists():
                    portfolio.read_report(root, item["report_ref"])
                else:
                    portfolio.save_json(path, item | {"integrity_sha256": portfolio.digest(item)})
            question_sources.from_portfolio(
                target, item, finished=finished, trial=False, note=original if i == 0 else None
            )
        if replay:
            with closing(sqlite3.connect(replay.resolve().as_uri() + "?mode=ro", uri=True)) as source:
                source.row_factory = sqlite3.Row
                if assistant.profile(source)["label"] != "Historical replay · company":
                    raise ValueError("Choose the historical company replay.")
                for (job,) in source.execute(
                    "SELECT id FROM assistant_jobs WHERE state='accepted' ORDER BY rowid"
                ):
                    question_sources.from_assistant(source, job, trial=False, destination=target)
        return target.execute("SELECT count(*),count(DISTINCT question) FROM question_editions").fetchone()[:]


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--database", type=Path, required=True)
    cli.add_argument("--snapshot", type=Path, required=True)
    cli.add_argument("--reports", type=Path, nargs="+", required=True)
    cli.add_argument("--replay", type=Path)
    cli.add_argument("--note", type=Path)
    cli.add_argument(
        "--desk", action="store_true", help="Seed a separate working research desk for new local runs"
    )
    args = cli.parse_args()
    editions, topics = seed(**vars(args))
    print(json.dumps({"editions": editions, "questions": topics}))


if __name__ == "__main__":
    main()

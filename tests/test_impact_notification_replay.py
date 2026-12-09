"""Private-desk replay with timed local receipts and a simulated ntfy transport."""

import json
import os
import runpy
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

from stockinsight import db, delivery, impact_research, impact_watch, monitor, monitor_stream, universe, web


SPEC = Path(__file__).resolve().parents[1] / "docs/acceptance/event-impact-repro.py"
_, CORPUS, DIRECTORY = runpy.run_path(str(SPEC))["load_inputs"]()
ORIGIN = "http://127.0.0.1:8765"


def clock(minutes):
    start = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    return db.instant((start + timedelta(minutes=minutes)).isoformat())


def receive(conn, key, minute, *, copy=False):
    doc = CORPUS[key]
    item = dict(external_id=key, kind="news", status="published", title=doc["title"],
                summary=doc["text"], url=doc["url"], published_at=doc["published_at"])
    with db.write(conn):
        monitor_stream.record(conn, "syndication_replay" if copy else "public_replay", item,
                              received_at=clock(minute), reason="Modeled local receipt", attention="silent")


def install_directory(conn):
    stamp = clock(-60)
    with db.write(conn) as seq:
        conn.execute("""INSERT INTO instruments(id,identity_key,provider_namespace,ticker,raw_label,
            resolution_status,created_at,updated_at,commit_seq) VALUES(?,?,?,?,?,?,?,?,?)""",
            ("anchor", "MSFT", "replay", "MSFT", "Microsoft", "resolved", stamp, stamp, seq))
        conn.execute("""INSERT INTO source_checks(id,instrument_id,provider,started_at,finished_at,
            status,commit_seq) VALUES(?,?,?,?,?,?,?)""", ("directory", "anchor", "sec_directory", stamp, stamp, "ok", seq))
        conn.executemany("INSERT INTO sec_directory_listings VALUES(?,?,?,?)",
                         [("NYSE" if d["ticker"] in {"NET", "ZIM", "IBM"} else "NASDAQ",
                           d["ticker"], d["cik"].zfill(10), d["name"]) for d in DIRECTORY])


def notices(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM delivery_notices ORDER BY created_at,id")]


class ImpactNotificationReplay(unittest.TestCase):
    def exercise(self, seed, bridge, issuer, ticker, counter, *, bridge_in_baseline=True):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "desk.db"
        self.enterContext(patch.dict(os.environ, {
            "STOCKINSIGHT_NOTIFICATION_CHANNEL": "ntfy",
            "STOCKINSIGHT_NTFY_URL": "https://example.invalid/replay",
            "STOCKINSIGHT_NTFY_TOKEN": "replay-only",
            "STOCKINSIGHT_READER_URL": "",
        }))
        public = self.enterContext(patch("stockinsight.impact_sources.collect", side_effect=AssertionError("external lookup")))
        with closing(db.connect(path)) as conn:
            install_directory(conn)
            receive(conn, seed, -5)
            if bridge_in_baseline:
                receive(conn, bridge, -4)
            event = conn.execute("SELECT event_id FROM feed_observations WHERE external_id=?", (seed,)).fetchone()[0]
            impact_watch.tick(conn, at=clock(0))
            self.assertEqual(notices(conn), [])
        client = TestClient(web.application(path, 8765, "replay", csrf="test-csrf"), base_url=ORIGIN)
        self.addCleanup(client.close)
        client.auth = ("research", "replay")
        client.headers["Origin"] = ORIGIN

        def post(action, **fields):
            answer = client.post("/actions/" + action, data=dict(csrf="test-csrf", **fields), follow_redirects=False)
            self.assertEqual(answer.status_code, 303, answer.text[:300])
            return answer.headers["location"]

        with patch.object(impact_research, "now", return_value=clock(0)):
            original_path = post("impact-research", event_id=event, version="1", local_only="1", budget="4")
        original = original_path.split("/")[-1]
        self.assertIn("/actions/impact-watch", client.get(original_path).text)
        with patch.object(impact_watch, "now", return_value=clock(1)):
            post("impact-watch", edition=original, enabled="1")
        with closing(db.connect(path)) as conn:
            old_report = impact_research.read(conn, original)
            self.assertNotIn(ticker, {c["ticker"] for c in old_report["candidates"]})
            self.assertEqual(CORPUS[bridge]["url"] in {f["url"] for f in old_report["findings"]}, bridge_in_baseline)
            impact_watch.tick(conn, at=clock(2))
            receive(conn, "misc", 3)
            if not bridge_in_baseline:
                receive(conn, bridge, 3)
            impact_watch.tick(conn, at=clock(4))
            self.assertEqual(notices(conn), [])
            receive(conn, issuer, 5)

        # Restart the desktop scheduler with persisted user state and run one full cycle.
        stop = Event()
        with patch.object(stop, "wait", side_effect=lambda _: stop.set()), \
                patch.object(impact_watch, "now", return_value=clock(6)), \
                patch("socket.socket.connect", side_effect=AssertionError("unexpected network connection")):
            monitor.run_foreground(path, stop, independent_delivery=True)
        with closing(db.connect(path)) as restarted:
            self.assertEqual(len(notices(restarted)), 1)
            notice = notices(restarted)[0]
            target = notice["report_path"]
            self.assertNotEqual(target, original_path)
            self.assertRegex(target, r"^/monitor/impact/edition_[0-9a-f]+$")
            edition = target.rsplit("/", 1)[1]
            report = impact_research.read(restarted, edition)
            candidate = next(c for c in report["candidates"] if c["ticker"] == ticker)
            source = next(f for f in report["findings"] if f["url"] == CORPUS[issuer]["url"])
            self.assertIn(source["id"], candidate["source_ids"])
            self.assertTrue(any(check["source_id"] == source["id"] and check["kind"] == "operating detail"
                                for check in candidate["evidence_checks"]))
            changed = next(item for item in report["watch_changes"] if item["url"] == CORPUS[issuer]["url"])
            self.assertEqual(changed["received_at"], clock(5))
            self.assertEqual(changed["published_at"], db.instant(CORPUS[issuer]["published_at"]))
            self.assertIn(CORPUS[bridge]["url"], {f["url"] for f in report["findings"]})
            self.assertEqual((report["requests"], report["cost_usd"]), ([], 0))
            self.assertEqual(impact_research.read(restarted, original), old_report)
            self.assertEqual(delivery.dashboard(restarted)["attempts"], [])
            receive(restarted, issuer, 7)
            receive(restarted, issuer, 7, copy=True)
            impact_watch.tick(restarted, at=clock(8))
            impact_watch.tick(restarted, at=clock(9))
            self.assertEqual([n["id"] for n in notices(restarted)], [notice["id"]])
        self.assertEqual(client.get(target, auth=("research", "wrong")).status_code, 401)
        response = client.get(target)
        self.assertEqual(response.status_code, 200)
        self.assertIn(CORPUS[issuer]["url"], response.text)
        self.assertIn(original_path, response.text)
        self.assertIn(target, client.get("/today?tab=tracking").text)
        self.assertIn(target, client.get("/status").text)
        with patch("stockinsight.workbench.now", return_value=clock(9)):
            self.assertIn(target, client.get("/today").text)
        with patch("stockinsight.workbench.now", return_value=clock(9 + 7 * 24 * 60)):
            self.assertNotIn(target, client.get("/today").text)

        with patch.object(impact_watch, "now", return_value=clock(10)):
            post("impact-watch", edition=edition, enabled="0")
        with closing(db.connect(path)) as conn:
            receive(conn, counter, 11)
            impact_watch.tick(conn, at=clock(12))
            self.assertEqual([n["id"] for n in notices(conn)], [notice["id"]])
            delivery.action(conn, "delivery-configure", {"enabled": "1"})
        with patch.object(delivery.http.client, "HTTPSConnection") as wire:
            reply = wire.return_value.getresponse.return_value
            reply.status, reply.headers = 429, {"Retry-After": "600"}
            with closing(db.connect(path)) as conn:
                self.assertEqual(delivery.tick(conn, at=clock(13)), "failed")
            with closing(db.connect(path)) as restarted:
                self.assertIsNone(delivery.tick(restarted, at=clock(22)))
                reply.status = 200
                reply.read.return_value = b'{"event":"message","topic":"replay","id":"modeled-receipt"}'
                self.assertEqual(delivery.tick(restarted, at=clock(23)), "accepted")
                self.assertIsNone(delivery.tick(restarted, at=clock(24)))
                data = delivery.dashboard(restarted)
                self.assertEqual([n["report_path"] for n in data["notices"]], [target])
                self.assertEqual([r["outcome"] for r in data["attempts"]], ["accepted", "failed"])
                self.assertEqual({r["notice_id"] for r in data["attempts"]}, {notice["id"]})
                self.assertIn("modeled-receipt", json.loads(data["attempts"][0]["observation"]).values())
                self.assertTrue(all(r["shown_at"] is None for r in data["attempts"]))
                self.assertEqual(impact_research.read(restarted, edition), report)
            bodies = [c.kwargs["body"] for c in wire.return_value.request.call_args_list]
            self.assertEqual(bodies, [delivery.GENERIC_MESSAGE.encode()] * 2)
        public.assert_not_called()

    def test_post_quantum_cryptography(self):
        self.exercise("pq0", "pq1", "pq2", "NXPI", "pq3")

    def test_red_sea_shipping(self):
        self.exercise("sh0", "sh1", "sh2", "ZIM", "sh3")

    def test_bridge_received_between_registration_and_issuer(self):
        self.exercise("pq0", "pq1", "pq2", "NXPI", "pq3", bridge_in_baseline=False)

    def test_separate_issuer_disclosure_authorization_for_a_dated_report(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(folder) / "desk.db"
        self.enterContext(patch.dict(os.environ, STOCKINSIGHT_SEC_CONTACT=""))
        client = TestClient(web.application(path, 8765, "replay", csrf="test-csrf"), base_url=ORIGIN)
        self.addCleanup(client.close)
        client.auth = ("research", "replay")
        client.headers["Origin"] = ORIGIN
        client.headers["Accept-Language"] = "en"
        issuer_action = "/actions/impact-issuer-watch"
        source_row = 'id="source-sec:0001413447"'
        coverage = "/today?mode=coverage"

        def snapshot(minute, *tickers):
            raw = "ticker,listing_exchange,security_type,currency\n"
            raw += "".join(ticker + ",NASDAQ,STK,USD\n" for ticker in tickers)
            with closing(db.connect(path)) as conn, patch.object(db, "now", return_value=clock(minute)), \
                    patch.object(universe, "now", return_value=clock(minute)):
                result = universe.import_snapshot(conn, raw.encode(), complete=True)
                self.assertEqual(result["state"], "complete")
                return result["id"]

        with closing(db.connect(path)) as conn:
            install_directory(conn)
            for minute, key in [(-5, "pq0"), (-4, "pq1"), (-3, "pq2")]:
                receive(conn, key, minute)
            event = conn.execute("SELECT event_id FROM feed_observations WHERE external_id='pq0'").fetchone()[0]

        def reject_old_outside_label(minute):
            # Model an old saved report that treated unknown or incomplete membership as an empty list.
            with patch.object(impact_research, "watch_symbols_at", return_value=set()), \
                    patch.object(impact_research, "now", return_value=clock(minute)):
                response = client.post("/actions/impact-research", data=dict(event_id=event, version="1",
                    local_only="1", csrf="test-csrf"), follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            report_path = response.headers["location"]
            edition = report_path.rsplit("/", 1)[-1]
            with closing(db.connect(path)) as reopened:
                saved = impact_research.read(reopened, edition)
                self.assertEqual(next(c["scope"] for c in saved["candidates"] if c["ticker"] == "NXPI"),
                                 "outside_watchlist")
            self.assertNotIn(issuer_action, client.get(report_path).text)
            result = client.post(issuer_action, data=dict(edition=edition, enabled="1", csrf="test-csrf"))
            self.assertEqual(result.status_code, 400)

        with patch.object(impact_research, "now", return_value=clock(-2)):
            no_list = client.post("/actions/impact-research", data=dict(
                event_id=event, version="1", local_only="1", csrf="test-csrf"))
        self.assertEqual(no_list.status_code, 200)
        no_list_edition = no_list.url.path.rsplit("/", 1)[-1]
        no_list_form = dict(edition=no_list_edition, enabled="1", csrf="test-csrf")
        with patch.object(impact_watch, "now", return_value=clock(-2)):
            followed = client.post("/actions/impact-watch", data=no_list_form)
        self.assertEqual(followed.status_code, 200)
        self.assertNotIn(issuer_action, followed.text)
        self.assertEqual(client.post(issuer_action, data=no_list_form).status_code, 400)
        reject_old_outside_label(-2)
        self.assertEqual(client.post("/actions/impact-watch", data=dict(no_list_form, enabled="0")).status_code, 200)
        first_snapshot = snapshot(-1, "COST")
        with patch.object(impact_research, "now", return_value=clock(0)):
            result = client.post("/actions/impact-research", data=dict(
                event_id=event, version="1", local_only="1", csrf="test-csrf"))
        self.assertEqual(result.status_code, 200)
        original_path = result.url.path
        original = original_path.rsplit("/", 1)[-1]
        self.assertNotIn(issuer_action, result.text)
        form = dict(csrf="test-csrf", edition=original, enabled="1")
        self.assertEqual(client.post(issuer_action, data=form).status_code, 400)
        with patch.object(impact_watch, "now", return_value=clock(1)):
            result = client.post("/actions/impact-watch", data=form)
        self.assertIn(issuer_action, result.text)
        self.assertIn("CIK 0001413447", result.text)
        self.assertIn("An SEC contact is needed", result.text)
        self.assertEqual(client.post(issuer_action, data=form, auth=("research", "wrong")).status_code, 401)
        self.assertEqual(client.post(issuer_action, data=dict(form, csrf="incorrect")).status_code, 403)
        with patch.dict(os.environ, STOCKINSIGHT_SEC_CONTACT="test@example.invalid"):
            self.assertNotIn(source_row, client.get(coverage).text)
        with patch("stockinsight.impact_issuer_watch.now", return_value=clock(2)):
            enabled = client.post(issuer_action, data=form)
        self.assertEqual(enabled.status_code, 200)
        self.assertEqual(enabled.url.path, original_path)
        self.assertIn("Stop collecting these issuer disclosures", enabled.text)
        self.assertIn("An SEC contact is needed", enabled.text)
        self.assertNotIn(source_row, client.get(coverage).text)
        with patch.dict(os.environ, STOCKINSIGHT_SEC_CONTACT="test@example.invalid"):
            self.assertIn(source_row, client.get(coverage).text)
            self.assertNotIn("An SEC contact is needed", client.get(original_path).text)
            disabled = client.post(issuer_action, data=dict(form, enabled="0"))
            self.assertIn("Collect these issuer disclosures", disabled.text)
            self.assertIn("Stop following research", disabled.text)
            self.assertNotIn(source_row, client.get(coverage).text)

        # Membership changes the next day through a second complete, accepted snapshot.
        second_snapshot = snapshot(1440, "COST", "NXPI")
        with patch.object(impact_research, "now", return_value=clock(1441)):
            new = client.post("/actions/impact-recheck", data=dict(edition=original, csrf="test-csrf"))
        self.assertEqual(new.status_code, 200)
        self.assertNotIn(issuer_action, new.text)
        latest = new.url.path.rsplit("/", 1)[-1]
        self.assertEqual(client.post(issuer_action, data=dict(form, edition=latest)).status_code, 400)
        reject_old_outside_label(1442)
        with closing(db.connect(path)) as conn:
            scopes = []
            for edition in (no_list_edition, original, latest):
                report = impact_research.read(conn, edition)
                scopes.append(next(c["scope"] for c in report["candidates"] if c["ticker"] == "NXPI"))
            self.assertEqual(scopes, ["unassessed", "outside_watchlist", "watchlist"])
            snapshots = list(conn.execute("SELECT id,accepted_at,entries FROM watchlist_snapshots ORDER BY commit_seq"))
            self.assertEqual([(r["id"], r["accepted_at"]) for r in snapshots],
                             [(first_snapshot, clock(-1)), (second_snapshot, clock(1440))])
            self.assertEqual([[i["ticker"] for i in json.loads(r["entries"])] for r in snapshots],
                             [["COST"], ["COST", "NXPI"]])

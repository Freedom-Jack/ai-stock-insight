"""Durable outbox, channel and retry behavior without a real external recipient."""

import os
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stockinsight import db as store
from stockinsight import delivery

STAMP = "2026-02-01T12:00:00Z"
LATER = "2026-02-01T12:04:00Z"
DETAIL = {
    "key": "brief:first",
    "title": "PRIVATE thesis",
    "message": "PRIVATE values",
    "report_path": "/goals/reports/dispatch_abc",
}
CONFIG = {
    "STOCKINSIGHT_NOTIFICATION_CHANNEL": "ntfy",
    "STOCKINSIGHT_NTFY_URL": "https://example.test/private",
    "STOCKINSIGHT_NTFY_TOKEN": "secret-credential",
}


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "research.sqlite3"
        self.db = store.connect(self.path)
        self.addCleanup(self.db.close)
        self.enterContext(patch.dict(os.environ, CONFIG))

    def test_enqueue_joins_transaction_freezes_key_and_limits_targets(self):
        with self.assertRaisesRegex(ValueError, "rollback"), store.write(self.db):
            delivery.enqueue(self.db, **DETAIL, at=STAMP)
            raise ValueError("rollback")
        self.assertEqual(delivery.dashboard(self.db)["notices"], [])
        first = delivery.enqueue(self.db, **DETAIL, at=STAMP)
        self.assertEqual(first, delivery.enqueue(self.db, **DETAIL, at=LATER))
        with self.assertRaisesRegex(ValueError, "different"):
            delivery.enqueue(self.db, **{**DETAIL, "report_path": "/status"})
        for value in [
            "https://bad.test",
            "//bad.test",
            "/redirect?to=https://example.test",
            "/cases/..",
            "/cases/x%0a",
            "/monitor/events/../1",
            "/monitor/events/abc/0",
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                delivery.enqueue(
                    self.db, **{**DETAIL, "key": "other", "report_path": value}
                )
        delivery.enqueue(
            self.db,
            **{
                **DETAIL,
                "key": "goal:method",
                "report_path": "/methods?instrument_id=i_safe#report_abc",
            },
        )

    def test_declined_channel_retries_same_frozen_report_and_acceptance_is_not_display(
        self,
    ):
        ident = delivery.enqueue(self.db, **DETAIL, at=STAMP)
        with patch.object(delivery.http.client, "HTTPSConnection") as channel:
            conn = channel.return_value
            reply = conn.getresponse.return_value
            reply.status = 403
            self.assertEqual(delivery.tick(self.db, at=STAMP), "failed")
            self.assertIsNone(delivery.tick(self.db, at=STAMP))
            reply.status = 200
            reply.read.return_value = (
                b'{"event":"message","id":"safe-id","topic":"private"}'
            )
            self.assertEqual(delivery.tick(self.db, at=LATER), "accepted")
            self.assertIsNone(delivery.tick(self.db, at=LATER))
            for call in conn.request.call_args_list:
                self.assertNotIn("PRIVATE", repr(call))
                self.assertNotIn(DETAIL["report_path"], repr(call))
        view = delivery.dashboard(self.db)
        notice = view["notices"][0]
        self.assertEqual((notice["id"], notice["state"]), (ident, "accepted"))
        self.assertIsNone(notice["shown_at"])
        self.assertIsNone(notice["open_requested_at"])
        self.assertEqual(
            sorted(r["outcome"] for r in view["attempts"]), ["accepted", "failed"]
        )
        self.assertNotIn("secret-credential", repr(view))

    def test_lost_ack_or_crash_requires_operator_confirmation_and_fences_late_receipt(
        self,
    ):
        ident = delivery.enqueue(self.db, **DETAIL, at=STAMP)
        first, _ = delivery._claim(self.db, store.instant(STAMP), "ntfy")
        self.assertIsNone(delivery.tick(self.db, at=LATER))
        self.assertEqual(
            delivery.dashboard(self.db)["notices"][0]["state"], "uncertain"
        )
        with patch.object(delivery, "now", return_value=LATER):
            with self.assertRaisesRegex(ValueError, "duplicate"):
                delivery.action(self.db, "delivery-retry", {"id": ident})
            delivery.action(self.db, "delivery-retry", {"id": ident, "confirm": "1"})
            second, _ = delivery._claim(self.db, store.instant(LATER), "ntfy")
            self.assertFalse(delivery._finish(self.db, first, "shown", "late"))
            self.assertTrue(
                delivery._finish(
                    self.db,
                    second,
                    "shown",
                    "observed",
                    observation={"centre_visible": True},
                )
            )
            self.assertFalse(delivery._finish(self.db, second, "shown", "duplicate"))
        self.assertEqual(len(delivery.dashboard(self.db)["attempts"]), 2)

    def test_single_claim_across_workers_disabled_fixture_expiry(self):
        delivery.enqueue(self.db, **DETAIL, at=STAMP)
        claims = []
        gate = threading.Barrier(2)

        def worker():
            with closing(store.connect(self.path)) as db:
                gate.wait()
                claims.append(delivery._claim(db, store.instant(STAMP), "ntfy"))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(bool(result) for result in claims), 1)
        delivery.action(self.db, "delivery-configure", {"enabled": "0"})
        delivery.tick(self.db, at="2026-02-10T00:00:00Z")
        self.assertEqual(delivery.dashboard(self.db)["notices"][0]["state"], "expired")
        self.assertEqual(len(delivery.dashboard(self.db)["attempts"]), 1)
        with (
            closing(store.connect(":memory:", fixture=True)) as fixture,
            patch.object(delivery, "_ntfy") as external,
        ):
            delivery.enqueue(fixture, **DETAIL, at=STAMP)
            self.assertIsNone(delivery.tick(fixture, at=STAMP))
            external.assert_not_called()

    def test_ambiguous_wire_status_never_triggers_automatic_resend(self):
        delivery.enqueue(self.db, **DETAIL, at=STAMP)
        with patch.object(delivery.http.client, "HTTPSConnection") as channel:
            channel.return_value.getresponse.side_effect = TimeoutError
            self.assertEqual(delivery.tick(self.db, at=STAMP), "uncertain")
            self.assertIsNone(delivery.tick(self.db, at=LATER))
            self.assertEqual(channel.return_value.request.call_count, 1)

    def test_desktop_has_no_popup_route_even_with_a_legacy_windows_setting(self):
        delivery.enqueue(self.db, **DETAIL, at=STAMP)
        for value in ("", "windows"):
            with self.subTest(value=value), patch.dict(os.environ, STOCKINSIGHT_NOTIFICATION_CHANNEL=value):
                self.assertEqual(delivery._channel(), "unconfigured")
                self.assertIsNone(delivery.tick(self.db, at=STAMP))
                self.assertEqual(delivery.dashboard(self.db)["attempts"], [])

    def test_monitor_versions_are_atomic_and_readable_without_a_channel(self):
        fields = dict(event_id="halt-abc", title="Trading halt", message="Reason pending.",
                      report_path="/monitor#event-abc", at=STAMP)
        with self.assertRaises(RuntimeError), store.write(self.db):
            delivery.enqueue_monitor(self.db, version=1, **fields)
            raise RuntimeError("ingest rolled back")
        self.assertFalse(delivery.dashboard(self.db)["notices"])
        with store.write(self.db):
            first = delivery.enqueue_monitor(self.db, version=1, **fields)
        self.assertEqual(first, delivery.enqueue_monitor(self.db, version=1, **fields))
        second = delivery.enqueue_monitor(self.db, version=2, **{**fields, "message": "Trading resumed.",
                                                                "report_path": "/monitor/events/abc/2"})
        self.assertNotEqual(first, second)
        with patch.dict(os.environ, STOCKINSIGHT_NOTIFICATION_CHANNEL=""):
            self.assertIsNone(delivery.tick(self.db, at=STAMP))
            view = delivery.dashboard(self.db)
        self.assertFalse(view["available"])
        self.assertEqual({n["state"] for n in view["notices"]}, {"pending"})
        self.assertEqual({n["message"] for n in view["notices"]}, {"Reason pending.", "Trading resumed."})
        self.assertEqual(view["attempts"], [])

    def test_rate_limit_blocks_new_notices_and_survives_restart(self):
        fields = dict(event_id="event-abc", title="New disclosure", message="8-K")
        delivery.enqueue_monitor(self.db, version=1, **fields, at=STAMP)
        with patch.object(delivery.http.client, "HTTPSConnection") as wire:
            reply = wire.return_value.getresponse.return_value
            reply.status = 429
            reply.headers = {"Retry-After": "600"}
            self.assertEqual(delivery.tick(self.db, at=STAMP), "failed")
            with closing(store.connect(self.path)) as restarted:
                delivery.enqueue_monitor(restarted, version=2, **fields, at=LATER)
                self.assertIsNone(delivery.tick(restarted, at=LATER))
                notices = delivery.dashboard(restarted)["notices"]
                resume = store.instant("2026-02-01T12:10:00Z")
                self.assertEqual({n["eligible_at"] for n in notices}, {resume})
                reply.status = 200
                reply.read.return_value = b'{"event":"message","id":"receipt","topic":"private"}'
                self.assertEqual(delivery.tick(restarted, at=resume), "accepted")
                self.assertEqual(delivery.tick(restarted, at=resume), "accepted")
                self.assertIsNone(delivery.tick(restarted, at=resume))
                self.assertTrue(all(n["shown_at"] is None for n in delivery.dashboard(restarted)["notices"]))
            self.assertEqual(wire.return_value.request.call_count, 3)

    def test_opt_in_monitor_retry_after_a_crash_and_two_uncertain_attempts(self):
        fields = dict(event_id="event-abc", title="Updated", message="Halt lifted", at=STAMP)
        notice = delivery.enqueue_monitor(self.db, version=2, **fields)
        delivery._claim(self.db, store.instant(STAMP), "ntfy")
        with (closing(store.connect(self.path)) as restarted,
              patch.dict(os.environ, STOCKINSIGHT_MONITOR_RETRY_UNCERTAIN="1"),
              patch.object(delivery.http.client, "HTTPSConnection") as wire):
            wire.return_value.getresponse.side_effect = TimeoutError
            self.assertIsNone(delivery.tick(restarted, at="2026-02-01T12:01:00Z"))
            self.assertEqual(delivery.tick(restarted, at=LATER), "uncertain")
            self.assertIsNone(delivery.tick(restarted, at="2026-02-01T13:00:00Z"))
            self.assertEqual(wire.return_value.request.call_count, 1)
            view = delivery.dashboard(restarted)
            self.assertIsNone(view["notices"][0]["eligible_at"])
            self.assertEqual([a["outcome"] for a in view["attempts"]], ["uncertain", "uncertain"])
            wire.return_value.getresponse.side_effect = None
            reply = wire.return_value.getresponse.return_value
            reply.status = 200
            reply.read.return_value = b'{"event":"message","id":"receipt","topic":"private"}'
            with patch.object(delivery, "now", return_value="2026-02-01T13:10:00Z"):
                delivery.action(restarted, "delivery-retry", {"id": notice, "confirm": "1"})
                self.assertEqual(delivery.tick(restarted), "accepted")

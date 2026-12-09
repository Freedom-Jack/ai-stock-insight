"""Durable research-notice outbox and private, operator-configured delivery routes."""

from __future__ import annotations

import http.client
import json
import os
import re
from contextlib import nullcontext
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from stockwatch.monitor import _retry_after

from .db import instant, is_fixture, now, uid, write

SCHEMA = """
CREATE TABLE delivery_settings(singleton INTEGER PRIMARY KEY CHECK(singleton=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)));
INSERT INTO delivery_settings VALUES(1,1);
CREATE TABLE delivery_notices(
    id TEXT PRIMARY KEY, notice_key TEXT NOT NULL UNIQUE, title TEXT NOT NULL, message TEXT NOT NULL,
    report_path TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, next_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','sending','failed','uncertain','accepted','shown','expired')),
    active_attempt TEXT, accepted_at TEXT, shown_at TEXT, open_requested_at TEXT
);
CREATE INDEX delivery_due ON delivery_notices(state,next_at);
CREATE TABLE delivery_attempts(
    id TEXT PRIMARY KEY, notice_id TEXT NOT NULL REFERENCES delivery_notices, channel TEXT NOT NULL,
    started_at TEXT NOT NULL, deadline TEXT NOT NULL, finished_at TEXT, outcome TEXT NOT NULL,
    detail TEXT NOT NULL, accepted_at TEXT, shown_at TEXT, observation TEXT
);
"""

MONITOR_RETRY_SCHEMA = """
ALTER TABLE delivery_settings ADD COLUMN ntfy_retry_at TEXT;
CREATE INDEX delivery_attempt_history ON delivery_attempts(notice_id,outcome);
CREATE INDEX delivery_active_attempts ON delivery_attempts(channel,deadline) WHERE outcome='sending';
"""

_ID = r"[A-Za-z0-9_-]{1,96}"
_MONITOR_PATH = rf"monitor(?:#{_ID}|/events/[0-9a-f]{{1,64}}/[1-9][0-9]{{0,18}}|/impact/edition_[0-9a-f]{{32}})?"
_REPORT = re.compile(
    rf"/(?:today|status|journal|upcoming|{_MONITOR_PATH}|goals(?:/reports/{_ID})?|cases/{_ID}|events/{_ID}|questions/{_ID}/{_ID}|"
    rf"methods(?:\?instrument_id={_ID})?(?:#{_ID})?)\Z"
)
GENERIC_TITLE = "Stock Insight"
GENERIC_MESSAGE = "A research update is ready in your private desk."

# After an ambiguous POST, retry a monitor notice automatically only when
# explicitly enabled. A second missing acknowledgement always needs review.
_RETRYABLE = """(n.state='pending' OR (
    (n.state='failed' OR (n.state='uncertain' AND :retry_unknown
       AND n.notice_key GLOB 'monitor:ntfy:*'
       AND (SELECT count(*) FROM delivery_attempts a WHERE a.notice_id=n.id AND a.outcome='uncertain') < 2))
    AND (SELECT count(*) FROM delivery_attempts a WHERE a.notice_id=n.id) < 6))"""


def _retry_unknown():
    return os.environ.get("STOCKINSIGHT_MONITOR_RETRY_UNCERTAIN") == "1"


def _later(stamp, **delta):
    return instant((datetime.fromisoformat(stamp) + timedelta(**delta)).isoformat())


def enqueue(db, *, key, title, message, report_path, at=None):
    """Join an enclosing report transaction, or commit this notice independently."""
    if not all(
        isinstance(v, str) and v.strip() and len(v) <= n
        for v, n in ((key, 200), (title, 200), (message, 2000), (report_path, 320))
    ) or not _REPORT.fullmatch(report_path):
        raise ValueError(
            "A notice requires bounded text, a stable key and a private report path."
        )
    stamp = instant(at or now())
    with nullcontext() if db.in_transaction else write(db):
        existing = db.execute(
            "SELECT * FROM delivery_notices WHERE notice_key=?", (key,)
        ).fetchone()
        if existing:
            if (title, message, report_path) != (
                existing["title"],
                existing["message"],
                existing["report_path"],
            ):
                raise ValueError(
                    "A notice key already identifies a different frozen report."
                )
            return existing["id"]
        ident = uid("notice")
        db.execute(
            """INSERT INTO delivery_notices(id,notice_key,title,message,report_path,created_at,expires_at,next_at,state)
               VALUES(?,?,?,?,?,?,?,?,'pending')""",
            (
                ident,
                key,
                title,
                message,
                report_path,
                stamp,
                _later(stamp, days=7),
                stamp,
            ),
        )
        return ident


def enqueue_monitor(db, *, event_id, version, title, message, report_path="/monitor", at=None):
    """Queue a frozen monitor version on the existing private notification route."""
    if not isinstance(event_id, str) or not event_id.strip() or type(version) is not int or version < 1:
        raise ValueError("A monitor notice requires an event ID and positive integer version.")
    return enqueue(db, key=f"monitor:ntfy:{event_id}:{version}", title=title, message=message,
                   report_path=report_path, at=at)


def _channel():
    return "ntfy" if os.environ.get("STOCKINSIGHT_NOTIFICATION_CHANNEL") == "ntfy" else "unconfigured"


def _ntfy_config():
    endpoint = urlsplit(os.environ.get("STOCKINSIGHT_NTFY_URL", ""))
    token = os.environ.get("STOCKINSIGHT_NTFY_TOKEN", "")
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username
        or endpoint.password
        or endpoint.query
        or endpoint.fragment
        or not re.fullmatch(r"/[a-zA-Z0-9_-]{1,64}", endpoint.path)
        or not re.fullmatch(r"[!-~]{1,512}", token)
    ):
        raise ValueError(
            "Configure the private HTTPS ntfy topic and its dedicated bearer credential."
        )
    try:
        port = endpoint.port
    except ValueError:
        raise ValueError("Configure a valid HTTPS notification port.") from None
    return endpoint.hostname, port or 443, endpoint.path, token


def _available(channel):
    if channel == "ntfy":
        try:
            _ntfy_config()
        except ValueError:
            return False
        return True
    return False


def _claim(db, stamp, channel):
    can_send = (
        not is_fixture(db)
        and _available(channel)
        and db.execute("SELECT enabled FROM delivery_settings").fetchone()[0]
    )
    params = {"stamp": stamp, "channel": channel, "retry_unknown": _retry_unknown()}
    due = f"""SELECT * FROM delivery_notices n WHERE {_RETRYABLE}
             AND next_at<=:stamp AND expires_at>:stamp
             AND NOT EXISTS (SELECT 1 FROM delivery_settings WHERE ntfy_retry_at>:stamp)
             AND NOT EXISTS (SELECT 1 FROM delivery_attempts WHERE channel=:channel AND outcome='sending')
             ORDER BY created_at,id LIMIT 1"""
    maintenance = db.execute(
        """SELECT 1 FROM delivery_attempts WHERE outcome='sending' AND deadline<=?
        UNION ALL SELECT 1 FROM delivery_notices WHERE state IN ('pending','failed','uncertain') AND expires_at<=? LIMIT 1""",
        (stamp, stamp),
    ).fetchone()
    if not maintenance and not (
        can_send and db.execute(due, params).fetchone()
    ):
        return None
    with write(db):
        db.execute(
            """UPDATE delivery_attempts SET outcome='uncertain', finished_at=?, detail='Dispatch interrupted; acknowledgement unavailable.'
               WHERE outcome='sending' AND deadline<=?""",
            (stamp, stamp),
        )
        db.execute("""UPDATE delivery_notices SET state='uncertain' WHERE state='sending' AND active_attempt IN
                      (SELECT id FROM delivery_attempts WHERE outcome='uncertain')""")
        db.execute(
            """UPDATE delivery_notices SET state='expired' WHERE state IN ('pending','failed','uncertain')
                      AND expires_at<=?""",
            (stamp,),
        )
        if (
            is_fixture(db)
            or not _available(channel)
            or not db.execute("SELECT enabled FROM delivery_settings").fetchone()[0]
        ):
            return None
        row = db.execute(due, params).fetchone()
        if not row:
            return None
        attempt = uid("delivery")
        db.execute(
            "UPDATE delivery_notices SET state='sending',active_attempt=?,next_at=? WHERE id=?",
            (attempt, _later(stamp, minutes=2), row["id"]),
        )
        db.execute(
            """INSERT INTO delivery_attempts(id,notice_id,channel,started_at,deadline,outcome,detail)
                      VALUES(?,?,?,?,?,'sending','Claimed for dispatch.')""",
            (attempt, row["id"], channel, stamp, _later(stamp, seconds=50)),
        )
        return attempt, dict(row)


def _finish(db, attempt, state, detail, *, observation=None, at=None):
    stamp = instant(at or now())
    with write(db):
        row = db.execute(
            """SELECT * FROM delivery_notices WHERE active_attempt=? AND state='sending'""",
            (attempt,),
        ).fetchone()
        if not row:
            return False
        accepted = stamp if state in ("accepted", "shown") else None
        shown = stamp if state == "shown" else None
        n = db.execute(
            "SELECT count(*) FROM delivery_attempts WHERE notice_id=?", (row["id"],)
        ).fetchone()[0]
        next_at = (
            _later(stamp, minutes=min(60, 2 ** min(n, 6)))
            if state in ("failed", "uncertain")
            else stamp
        )
        if observation and observation.get("http_status") in (429, 503):
            next_at = max(next_at, observation.get("retry_at") or stamp)
            db.execute(
                "UPDATE delivery_settings SET ntfy_retry_at=max(coalesce(ntfy_retry_at,''),?)",
                (next_at,),
            )
        db.execute(
            """UPDATE delivery_attempts SET finished_at=?,outcome=?,detail=?,accepted_at=coalesce(accepted_at,?),
                      shown_at=?,observation=? WHERE id=? AND outcome='sending'""",
            (
                stamp,
                state,
                detail,
                accepted,
                shown,
                json.dumps(observation) if observation else None,
                attempt,
            ),
        )
        db.execute(
            """UPDATE delivery_notices SET state=?,next_at=?,accepted_at=coalesce(accepted_at,?),
                      shown_at=coalesce(shown_at,?) WHERE id=?""",
            (state, next_at, accepted, shown, row["id"]),
        )
        return True


def _ntfy(*, at=None):
    host, port, path, token = _ntfy_config()
    connection = http.client.HTTPSConnection(host, port, timeout=8)
    try:
        try:
            connection.connect()
        except OSError:
            return (
                "failed",
                "Could not connect to the configured notification host.",
                None,
            )
        connection.request(
            "POST",
            path,
            body=GENERIC_MESSAGE.encode(),
            headers={
                "Title": GENERIC_TITLE,
                "Authorization": "Bearer " + token,
                "Content-Type": "text/plain; charset=utf-8",
            },
        )
        reply = connection.getresponse()
        if reply.status in (429, 503):
            observation = {"http_status": reply.status}
            if isinstance(reply.headers.get("Retry-After"), str):
                observation["retry_at"] = _retry_after(reply, instant(at or now()))
            return (
                "failed" if reply.status == 429 else "uncertain",
                f"Notification service requested backoff (HTTP {reply.status}).",
                observation,
            )
        if reply.status in (401, 403, 404):
            return (
                "failed",
                f"Notification provider declined dispatch (HTTP {reply.status}).",
                None,
            )
        if reply.status != 200:
            return (
                "uncertain",
                f"Provider acknowledgement unverified (HTTP {reply.status}).",
                None,
            )
        raw = reply.read(8193)
        packet = json.loads(raw) if len(raw) <= 8192 else {}
        if (
            not isinstance(packet, dict)
            or packet.get("event") != "message"
            or packet.get("topic") != path[1:]
            or not isinstance(packet.get("id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", packet["id"])
        ):
            return (
                "uncertain",
                "Provider returned no verifiable message acknowledgement.",
                None,
            )
        return (
            "accepted",
            "The private notification provider accepted the notice.",
            {"provider_receipt": packet["id"]},
        )
    except (OSError, ValueError, http.client.HTTPException):
        return (
            "uncertain",
            "Dispatch acknowledgement unavailable. Check the private subscriber before retry.",
            None,
        )
    finally:
        connection.close()


def tick(db, *, at=None):
    from . import backup
    if backup.inspecting(db):
        return None
    stamp = instant(at or now())
    channel = _channel()
    claimed = _claim(db, stamp, channel)
    if claimed is None:
        return None
    attempt, _ = claimed
    state, detail, observation = _ntfy(at=at)
    _finish(db, attempt, state, detail, observation=observation, at=at)
    return state


def dashboard(db):
    channel = _channel()
    settings = db.execute("SELECT enabled,ntfy_retry_at FROM delivery_settings").fetchone()
    notices = []
    eastern = ZoneInfo("America/New_York")
    for row in db.execute(
        f"""SELECT n.*, CASE WHEN {_RETRYABLE} THEN max(next_at,coalesce(:cooldown,'')) END AS eligible_at
            FROM delivery_notices n ORDER BY created_at DESC,id LIMIT 60""",
        {"retry_unknown": _retry_unknown(), "cooldown": settings["ntfy_retry_at"]},
    ):
        notice = dict(row)
        notice["created_local"] = datetime.fromisoformat(row["created_at"]).astimezone(eastern).strftime("%Y-%m-%d %H:%M %Z")
        if row["eligible_at"] and row["eligible_at"] < row["expires_at"]:
            notice["retry_local"] = datetime.fromisoformat(row["eligible_at"]).astimezone(eastern).strftime("%Y-%m-%d %H:%M %Z")
        notices.append(notice)
    return {
        "enabled": bool(settings["enabled"]),
        "channel": channel,
        "available": _available(channel) and not is_fixture(db),
        "notices": notices,
        "attempts": [
            dict(r)
            for r in db.execute(
                "SELECT * FROM delivery_attempts ORDER BY started_at DESC,id LIMIT 100"
            )
        ],
    }


def action(db, action, data):
    if action == "delivery-configure" and data.get("enabled") in ("0", "1"):
        with write(db):
            db.execute(
                "UPDATE delivery_settings SET enabled=?", (int(data["enabled"]),)
            )
    elif action == "delivery-test":
        key = data.get("key")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", key):
            raise ValueError("Supply the notification test request key.")
        enqueue(
            db,
            key="test:" + key,
            title="Channel test",
            message="Check the private delivery route.",
            report_path="/status",
        )
    elif action == "delivery-retry":
        with write(db):
            stamp = instant(now())
            row = db.execute(
                "SELECT * FROM delivery_notices WHERE id=?", (data.get("id"),)
            ).fetchone()
            if (
                not row
                or row["expires_at"] <= stamp
                or row["state"] not in ("failed", "uncertain")
            ):
                raise ValueError(
                    "Only a current failed or uncertain notice can be retried."
                )
            if row["state"] == "uncertain" and data.get("confirm") != "1":
                raise ValueError(
                    "An earlier delivery may have reached you. Confirm the possible duplicate to retry."
                )
            db.execute(
                "UPDATE delivery_notices SET state='pending',next_at=? WHERE id=?",
                (stamp, row["id"]),
            )
    else:
        raise ValueError("Unknown notification action or setting.")
    return "/status"

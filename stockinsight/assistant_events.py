"""Durable, signed event subscriptions shared by monitoring and research."""

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import secrets
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from . import config
from .db import instant, now, uid, write

EVENTS = ("alert.qualified", "research.requested", "agent.requested")
MAX_ATTEMPTS = 8
_subscription_lock = threading.Lock()

class CallbackRejected(ValueError):
    def __init__(self, status):
        super().__init__("Callback declined the signed request.")
        self.status = status


def _after(seconds):
    return instant((datetime.fromisoformat(now()) + timedelta(seconds=seconds)).isoformat())


def _key(raw):
    if not isinstance(raw, str) or not raw.startswith("whsec_") or len(raw) > 100:
        raise ValueError("Invalid subscription signing key.")
    key = base64.b64decode(raw[6:], validate=True)
    if not 24 <= len(key) <= 64:
        raise ValueError("Invalid subscription signing key.")
    return key


def _destination(url):
    target = urlsplit(url)
    host = target.hostname or ""
    allowed = os.getenv("STOCKINSIGHT_CALLBACK_HOSTS", "chatgpt.com,*.chatgpt.com,openai.com,*.openai.com")
    entries = [entry.strip().lower() for entry in allowed.split(",") if entry.strip()]
    if (
        len(url) > 1800
        or target.scheme != "https"
        or target.port not in (443, None)
        or target.username is not None
        or target.password is not None
        or target.fragment
        or not any(host == entry or (entry.startswith("*.") and host.endswith(entry[1:])) for entry in entries)
        or not target.path.startswith("/")
        or any(ord(c) <= 32 for c in url)
    ):
        raise ValueError("Callback requires an allowed public HTTPS host.")
    return target


def _post(url, keys, sub, ident, body):
    target = _destination(url)
    host = target.hostname
    ips = [a[4][0] for a in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
        raise ValueError("Callback did not resolve to a public service.")
    stamp = str(int(time.time()))
    raw = json.dumps(body, separators=(",", ":")).encode()
    signed = ident.encode() + b"." + stamp.encode() + b"." + raw
    signatures = ["v1," + base64.b64encode(hmac.digest(_key(k), signed, "sha256")).decode() for k in keys]
    conn = http.client.HTTPSConnection(host, timeout=8)
    try:
        with socket.create_connection((ips[0], 443), timeout=8) as network:
            conn.sock = ssl.create_default_context().wrap_socket(network, server_hostname=host)
            conn.request(
                "POST",
                target.path + ("?" + target.query if target.query else ""),
                raw,
                {
                    "Content-Type": "application/json",
                    "webhook-id": ident,
                    "webhook-timestamp": stamp,
                    "webhook-signature": " ".join(signatures),
                    "X-MCP-Subscription-Id": sub,
                },
            )
            response = conn.getresponse()
            if not 200 <= response.status < 300:
                raise CallbackRejected(response.status)
            if body.get("type") != "verification":
                return b""
            reply = response.read(4097)
            if len(reply) > 4096:
                raise ValueError("Callback response too large.")
            return reply
    finally:
        conn.close()



def _directory(db):
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if not path:
        raise ValueError("Callback secrets require a private data directory.")
    return Path(path).parent


def enqueue(db, name, ident, data, created_at=None):
    if not db.in_transaction or name not in EVENTS:
        raise ValueError("Enqueue within the originating transaction.")
    stamp = instant(created_at or now())
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    db.execute("INSERT OR IGNORE INTO outbox(id,name,payload,created_at) VALUES(?,?,?,?)", (ident, name, raw, stamp))
    stored = db.execute("SELECT name,payload FROM outbox WHERE id=?", (ident,)).fetchone()
    if tuple(stored) != (name, raw):
        raise ValueError("Event ID already identifies another payload.")
    db.execute("""INSERT OR IGNORE INTO deliveries(event_id,subscription_id,state,next_at)
        SELECT ?,id,'pending',? FROM subscriptions WHERE name=? AND expires>? AND destination<>''""",
        (ident, stamp, name, stamp))


def subscription(db, params, *, remove=False):
    route = params.get("delivery", {})
    name = params.get("name")
    if name not in EVENTS or params.get("arguments") != {} or not isinstance(route, dict) or route.get("mode") != "webhook":
        raise ValueError("Unsupported event subscription.")
    url = route.get("url")
    if not isinstance(url, str):
        raise ValueError("Invalid callback.")
    _destination(url)
    sub = "sub_" + hashlib.sha256((name + url).encode()).hexdigest()[:32]
    directory = _directory(db)
    with _subscription_lock:
        saved = db.execute("SELECT * FROM subscriptions WHERE id=?", (sub,)).fetchone()
        oldref = saved["destination"] if saved else None
        if remove:
            with write(db):
                db.execute("UPDATE subscriptions SET expires=?,destination='' WHERE id=?", (now(), sub))
                db.execute("UPDATE deliveries SET state='retired' WHERE subscription_id=? AND state IN ('pending','sending')", (sub,))
            if oldref:
                config.remove_subscription(directory, oldref)
            return {}
        key = route.get("secret")
        _key(key)
        ttl = params.get("ttlMs")
        if ttl is not None and (type(ttl) is not int or ttl < 1000):
            raise ValueError("Invalid subscription lifetime.")
        expires = _after(min(86400, ttl / 1000 if ttl else 86400))
        old = {}
        if saved and oldref and saved["expires"] > now():
            old = json.loads(config.read_subscription(directory, oldref))
        verified = saved["verified_at"] if old else None
        if old.get("key") != key or not verified or verified < _after(-3600):
            challenge = secrets.token_urlsafe(30)
            reply = json.loads(_post(url, [key], sub, uid("verify"), {"type": "verification", "challenge": challenge}))
            echoed = reply.get("challenge") if isinstance(reply, dict) else None
            if not isinstance(echoed, str) or not hmac.compare_digest(echoed.encode(), challenge.encode()):
                raise ValueError("Callback challenge failed.")
            verified = now()
        stored = {"url": url, "key": key}
        if old and old["key"] != key:
            stored.update(old=old["key"], until=_after(300))
        elif old.get("until", "") > now():
            stored.update(old=old["old"], until=old["until"])
        ref = oldref if old == stored else config.store_subscription(directory, json.dumps(stored).encode())
        try:
            with write(db):
                db.execute("""INSERT INTO subscriptions VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    destination=excluded.destination,expires=excluded.expires,verified_at=excluded.verified_at""",
                    (sub, name, ref, expires, verified))
                # First subscription after an outage can claim undelivered backlog.
                db.execute("""INSERT OR IGNORE INTO deliveries(event_id,subscription_id,state,next_at)
                    SELECT id,?,'pending',? FROM outbox o WHERE name=? AND active AND NOT EXISTS(
                        SELECT 1 FROM deliveries d WHERE d.event_id=o.id AND d.state='accepted')""", (sub, now(), name))
                db.execute("""UPDATE deliveries SET state='pending',attempts=0,next_at=? WHERE subscription_id=?
                    AND state='retired' AND event_id IN (SELECT id FROM outbox WHERE active AND name='research.requested')
                    AND event_id IN (SELECT id FROM research_jobs WHERE state='pending')""", (now(),sub))
        except BaseException:
            if ref != oldref:
                config.remove_subscription(directory, ref)
            raise
        if oldref and oldref != ref:
            config.remove_subscription(directory, oldref)
    return {"id": sub, "refreshBefore": expires, "cursor": None, "truncated": False}


def _send(stored, row):
    keys = [stored["key"]]
    if stored.get("until", "") > now():
        keys.append(stored["old"])
    _post(stored["url"], keys, row["subscription_id"], row["event_id"],
          {"eventId": row["event_id"], "name": row["name"], "timestamp": row["created_at"],
           "cursor": None, "data": json.loads(row["payload"])})


def tick(db):
    # Read the immutable secret under the rotation lock before releasing it for network I/O.
    with _subscription_lock, write(db):
        row = db.execute("""SELECT d.*,s.destination,o.name,o.payload,o.created_at FROM deliveries d
            JOIN outbox o ON o.id=d.event_id JOIN subscriptions s ON s.id=d.subscription_id
            WHERE o.active AND s.expires>? AND s.destination<>'' AND d.next_at<=? AND d.state IN ('pending','sending')
            ORDER BY d.next_at,d.rowid LIMIT 1""", (now(), now())).fetchone()
        if not row:
            return None
        ident, sub = row["event_id"], row["subscription_id"]
        attempts = row["attempts"] + 1
        if attempts > MAX_ATTEMPTS:
            db.execute("UPDATE deliveries SET state='failed' WHERE event_id=? AND subscription_id=?", (ident, sub))
            return ident
        db.execute("UPDATE deliveries SET state='sending',attempts=?,next_at=? WHERE event_id=? AND subscription_id=?",
                   (attempts, _after(60), ident, sub))
        try:
            destination = json.loads(config.read_subscription(_directory(db), row["destination"]))
        except (OSError, ValueError):
            destination = None
    code = None
    try:
        if destination is None:
            raise ValueError("Unavailable subscription secret.")
        _send(destination, row)
        state = "accepted"
    except (ValueError, OSError, http.client.HTTPException) as exc:
        code = exc.status if isinstance(exc, CallbackRejected) else None
        state = "retired" if code == 410 else "failed" if code == 413 or attempts >= MAX_ATTEMPTS else "pending"
    with _subscription_lock, write(db):
        if code == 410:
            if not db.execute("UPDATE subscriptions SET expires=? WHERE id=? AND destination=?",
                              (now(), sub, row["destination"])).rowcount:
                state = "pending"
        db.execute("""UPDATE deliveries SET state=?,accepted_at=?,next_at=? WHERE event_id=? AND subscription_id=?
            AND state='sending' AND attempts=?""",
            (state, now() if state == "accepted" else None, _after(min(3600, 30 * 2 ** (attempts - 1))),
             ident, sub, attempts))
    return ident


def record_receipt(db, event_id, surface, reference, outcome="observed"):
    if (surface not in {"scheduled_run", "main_assistant", "main_dot", "phone_lock_screen"} or outcome not in {"observed", "not_received"}
            or not isinstance(reference, str) or not 1 <= len(reference.strip()) <= 800):
        raise ValueError("Supply the observed surface, outcome and a reference.")
    with write(db):
        db.execute("""INSERT INTO delivery_receipts VALUES(?,?,?,?,?) ON CONFLICT(event_id,surface) DO UPDATE SET
            outcome=excluded.outcome,reference=excluded.reference,observed_at=excluded.observed_at
            WHERE delivery_receipts.outcome='not_received' AND excluded.outcome='observed'""",
            (event_id, surface, outcome, reference, now()))


def status(db):
    return {"subscriptions": db.execute("SELECT count(*) FROM subscriptions WHERE expires>? AND destination<>''", (now(),)).fetchone()[0],
            "deliveries": [dict(r) for r in db.execute("SELECT * FROM deliveries ORDER BY rowid DESC LIMIT 100")],
            "receipts": [dict(r) for r in db.execute("SELECT * FROM delivery_receipts ORDER BY observed_at DESC LIMIT 100")]}

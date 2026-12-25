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
INBOX_PAGE_SIZE = 25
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
    inserted = db.execute("INSERT OR IGNORE INTO outbox(id,name,payload,created_at) VALUES(?,?,?,?)",
                          (ident, name, raw, stamp))
    if not inserted.rowcount:
        stored = db.execute("SELECT name,payload FROM outbox WHERE id=?", (ident,)).fetchone()
        if tuple(stored) != (name, raw):
            raise ValueError("Event ID already identifies another payload.")
        return
    db.execute("""INSERT OR IGNORE INTO deliveries(event_id,subscription_id,state,next_at)
        SELECT ?,id,'pending',? FROM subscriptions WHERE name=? AND expires>? AND destination<>''""",
        (ident, stamp, name, stamp))


def _resume(db, name, sub, stamp):
    """Recover a callback gap without reannouncing reports seen via pull or accepted elsewhere."""
    ready = []
    if name == "agent.requested":
        from . import routing
        # A worker callback accepted by a lapsed subscription is no longer a wake route.
        ready = [lane for lane in ("fast","batch","research") if routing.wake_ready(db,lane,stamp)]
    params = dict(name=name,sub=sub,stamp=stamp,ready=json.dumps(ready))
    # Aggregate within each event's indexed callbacks, not across every accepted delivery.
    delivered = """(SELECT count(*) FILTER (WHERE d.state='accepted')
        FROM deliveries d JOIN subscriptions s ON s.id=d.subscription_id
        WHERE d.event_id=o.id AND (o.name!='agent.requested' OR (s.expires>:stamp AND s.destination<>''))) > 0
        OR (o.name='alert.qualified' AND EXISTS (SELECT 1 FROM delivery_receipts r WHERE r.event_id=o.id
            AND r.surface IN ('main_assistant','main_dot') AND r.outcome='observed'))"""
    # A previous lease may have expired with pending retries. Preserve their attempt budgets
    # unless the report was delivered during the gap, in which case retire those retries.
    db.execute(f"""UPDATE deliveries SET state='retired' WHERE subscription_id=:sub
        AND (state='pending' OR (state='sending' AND next_at<=:stamp))
        AND EXISTS (SELECT 1 FROM outbox o WHERE o.id=deliveries.event_id AND ({delivered}))""", params)
    db.execute(f"""INSERT INTO deliveries(event_id,subscription_id,state,next_at)
        SELECT id,:sub,'pending',:stamp FROM outbox o WHERE name=:name AND active=1 AND NOT ({delivered})
        AND (:name!='agent.requested' OR json_extract(o.payload,'$.lane') IN (SELECT value FROM json_each(:ready)))
        ON CONFLICT(event_id,subscription_id) DO UPDATE SET
            state='pending',attempts=0,next_at=excluded.next_at,accepted_at=NULL
        WHERE deliveries.state='retired' AND (:name != 'research.requested' OR
            deliveries.event_id IN (SELECT id FROM research_jobs WHERE state='pending'))""",
        params)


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
                stamp = now()
                db.execute("UPDATE subscriptions SET expires=?,destination='' WHERE id=?", (stamp, sub))
                if oldref:
                    db.execute("INSERT INTO subscription_changes VALUES(?,?,'cancelled',?)",(name,stamp,stamp))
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
                stamp = now()
                renewal = oldref and saved["expires"]>stamp
                operation = "renewed" if renewal else "resumed" if saved else "started"
                db.execute("INSERT INTO subscription_changes VALUES(?,?,?,?)",(name,stamp,operation,expires))
                if not renewal:
                    _resume(db, name, sub, stamp)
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


def _obsolete(db, row):
    if row["name"] == "agent.requested":
        from . import routing
        return not routing.wake_ready(db,json.loads(row["payload"]).get("lane"),now())
    if row["name"] == "alert.qualified":
        return db.execute("""SELECT 1 FROM delivery_receipts WHERE event_id=? AND outcome='observed'
                             AND surface IN ('main_assistant','main_dot')""",(row["event_id"],)).fetchone()
    return False


def tick(db):
    # Read the immutable secret under the rotation lock before releasing it for network I/O.
    with _subscription_lock, write(db):
        while True:
            row = db.execute("""SELECT d.*,s.destination,o.name,o.payload,o.created_at FROM deliveries d
                JOIN outbox o ON o.id=d.event_id JOIN subscriptions s ON s.id=d.subscription_id
                WHERE o.active AND s.expires>? AND s.destination<>'' AND d.next_at<=? AND d.state IN ('pending','sending')
                ORDER BY d.next_at,d.rowid LIMIT 1""", (now(), now())).fetchone()
            if not row:
                return None
            ident, sub = row["event_id"], row["subscription_id"]
            if not _obsolete(db,row):
                break
            db.execute("UPDATE deliveries SET state='retired' WHERE event_id=? AND subscription_id=?", (ident,sub))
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
        if state == "pending" and _obsolete(db,row):
            state = "retired"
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
        event = db.execute("SELECT name FROM outbox WHERE id=?", (event_id,)).fetchone()
        if not event or (surface != "scheduled_run" and event["name"] != "alert.qualified"):
            raise ValueError("Choose a Main report for a chat or phone observation.")
        db.execute("""INSERT INTO delivery_receipts VALUES(?,?,?,?,?) ON CONFLICT(event_id,surface) DO UPDATE SET
            outcome=excluded.outcome,reference=excluded.reference,observed_at=excluded.observed_at
            WHERE delivery_receipts.outcome='not_received' AND excluded.outcome='observed'""",
            (event_id, surface, outcome, reference.strip(), now()))
        if surface in ("main_assistant","main_dot") and outcome == "observed":
            # Do not erase a callback response still in flight. Expired leases are checked in tick.
            db.execute("UPDATE deliveries SET state='retired' WHERE event_id=? AND state='pending'",(event_id,))


# One active Main envelope, even for a many-item digest.
# Callback attempts, scheduled runs and lock-screen observations cannot prove chat display.
MAIN_REPORTS = """
    SELECT o.rowid AS cursor,o.id AS event_id,o.created_at,o.first_fetched_at,o.fully_fetched_at,coalesce(a.tier,v.tier) AS tier,
           coalesce(a.kind,'legacy') AS kind,json_array_length(a.body,'$.report_ids') AS member_count,
           coalesce(CASE WHEN a.kind IN ('digest','catch_up') THEN
               (SELECT coalesce(json_extract(b.body,'$.brief.title'),json_extract(b.body,'$.headline')) FROM analysis_reports b
                WHERE b.id=json_extract(a.body,'$.report_ids[0]')) END,
               json_extract(a.body,'$.brief.title'),json_extract(a.body,'$.headline'),v.title) AS headline,
           CASE WHEN 'observed' IN (m.outcome,dot.outcome) THEN 'observed'
                ELSE coalesce(m.outcome,dot.outcome,'unknown') END AS main
    FROM outbox o
    LEFT JOIN analysis_reports a ON a.id=o.id
    LEFT JOIN event_versions v ON a.id IS NULL AND v.alert_id=o.id
    LEFT JOIN delivery_receipts m ON m.event_id=o.id AND m.surface='main_assistant'
    LEFT JOIN delivery_receipts dot ON dot.event_id=o.id AND dot.surface='main_dot'
    WHERE o.name='alert.qualified' AND o.active=1"""


def track_read(db,ident,offset,report,stamp):
    """Account for successful tool results by position, including out-of-order and overlapping pages."""
    if not db.in_transaction:
        raise ValueError("Record report reads in the MCP transaction.")
    size = report.get("total",0)
    if (offset<0 or offset>=max(1,size)) or not db.execute("""SELECT 1 FROM outbox
            WHERE id=? AND name='alert.qualified' AND active AND fully_fetched_at IS NULL""",(ident,)).fetchone():
        return
    length = len(report.get("items",()))
    complete = offset==0 and length==size
    if size and not complete:
        db.executemany("INSERT OR IGNORE INTO report_reads VALUES(?,?,?)",
                       ((ident,pos,stamp) for pos in range(offset,offset+length)))
        complete = db.execute("SELECT count(*) FROM report_reads WHERE event_id=?",(ident,)).fetchone()[0]==size
    db.execute("""UPDATE outbox SET first_fetched_at=coalesce(first_fetched_at,?),fully_fetched_at=?
                  WHERE id=?""",(stamp,stamp if complete else None,ident))


def recent_delivery(db, stamp):
    """Count actual Main envelopes issued in 24h. A digest can carry many editions."""
    since = instant((datetime.fromisoformat(stamp)-timedelta(days=1)).isoformat())
    grace = instant((datetime.fromisoformat(stamp)-timedelta(minutes=15)).isoformat())
    rows = db.execute("""SELECT a.kind,a.tier,o.created_at,o.first_fetched_at,o.fully_fetched_at,
        (SELECT min(d.accepted_at) FROM deliveries d WHERE d.event_id=o.id
              AND d.accepted_at BETWEEN o.created_at AND :stamp) AS callback,
        (SELECT max(r.outcome='observed') FROM delivery_receipts r WHERE r.event_id=o.id
             AND r.surface IN ('main_dot','main_assistant') AND r.observed_at BETWEEN o.created_at AND :stamp) AS main,
        (SELECT r.outcome='observed' FROM delivery_receipts r WHERE r.event_id=o.id
             AND r.surface='phone_lock_screen' AND r.observed_at BETWEEN o.created_at AND :stamp) AS phone
        FROM outbox o LEFT JOIN analysis_reports a ON a.id=o.id
        WHERE o.name='alert.qualified' AND o.active AND o.created_at BETWEEN :since AND :stamp
        ORDER BY o.created_at""",dict(since=since,stamp=stamp))
    m = dict(reports=0,urgent=0,digests=0,accepted=0,fetched=0,complete=0,read_late=0,unread_after_grace=0,
             main=0,phone=0,main_missed=0,phone_missed=0)
    result = dict(start=since,as_of=stamp,market=m,health=0,catch_up=0,other=0)
    for kind,tier,created,fetched,complete,accepted,main,phone in rows:
        if kind not in ("analysis","research_review","digest"):
            result[kind if kind in ("health","catch_up") else "other"] += 1
            continue
        m["reports"] += 1
        m["urgent"] += tier==1
        m["digests"] += kind=="digest"
        m["accepted"] += accepted is not None
        m["main"] += main==1
        m["phone"] += phone==1
        m["main_missed"] += main==0
        m["phone_missed"] += phone==0
        if fetched and created<=fetched<=stamp:
            m["fetched"] += 1
        if complete and created<=complete<=stamp:
            m["complete"] += 1
            m["read_late"] += (datetime.fromisoformat(complete)-datetime.fromisoformat(created)).total_seconds()>900
        elif created<=grace and not main:
            m["unread_after_grace"] += 1
    waiting = db.execute("""SELECT count(*),min(due_at) FROM analysis_reports WHERE recovery IS NULL
        AND tier=2 AND (delivered IS NULL OR delivered>?) AND due_at IS NOT NULL AND created_at<=?""",(stamp,stamp)).fetchone()
    result.update(pending=waiting[0],due_at=waiting[1])
    if m["main_missed"] or m["phone_missed"]:
        reason = "有明确的未收到记录，核对主聊天与锁屏通知。"
    elif m["unread_after_grace"]:
        reason = "有报告超过 15 分钟未见完整读取，先在收件箱查看。"
    elif m["reports"] and m["main"]==m["reports"]:
        reason = "主聊天已确认看到本期全部投研提醒。"
    elif m["reports"] and m["complete"]==m["reports"]:
        reason = "已响应全部投研提醒的读取请求，主聊天显示仍待确认。"
    elif m["fetched"]>m["complete"]:
        reason = "有简报只取回部分条目，先在收件箱查看。"
    elif m["reports"]:
        reason = "投研提醒已进入收件箱，部分尚未见助手读取。"
    elif waiting[0]:
        reason = "有内容待汇入简报。" if waiting[1]>stamp else "简报已到期，尚未进入收件箱。"
    else:
        reason = "未生成新的投研提醒，需结合监控覆盖判断。"
    return dict(result,reason=reason)


def summary(db):
    """Counts for health checks without report bodies, receipt references or callback details."""
    counts = dict.fromkeys(EVENTS, 0)
    states = dict.fromkeys(EVENTS, "absent")
    renewal = dict(db.execute("""SELECT event_name,max(at) FROM subscription_changes
        WHERE operation='renewed' GROUP BY event_name"""))
    validity = {name:dict(expires_at=None,last_renewal=renewal.get(name)) for name in EVENTS}
    stamp = now()
    # Prefer any active callback, otherwise show the most recent lapse or removal.
    for name, configured, expires in db.execute(
            "SELECT name,destination<>'',expires FROM subscriptions ORDER BY expires"):
        if configured and expires > stamp:
            counts[name] += 1
            states[name] = "active"
            validity[name]["expires_at"] = expires
        elif not counts[name]:
            states[name] = "expired" if configured else "cancelled"
    inbox = db.execute(f"""SELECT count(*) AS total,
        count(*) FILTER (WHERE main!='observed') AS unconfirmed,
        count(*) FILTER (WHERE main!='observed' AND tier=1) AS unconfirmed_t1,
        count(*) FILTER (WHERE main!='observed' AND tier=1 AND kind='health') AS unconfirmed_t1_health,
        count(*) FILTER (WHERE main!='observed' AND first_fetched_at IS NULL) AS unfetched,
        min(created_at) FILTER (WHERE main!='observed') AS oldest_unconfirmed_at
        FROM ({MAIN_REPORTS})""").fetchone()
    return {"subscription_counts": counts, "subscription_states": states,
            "subscription_validity": validity, "main_inbox": dict(inbox)}


def _inbox_page(db, before, pending_only):
    if before is not None and (not str(before).isdecimal() or not 0 < int(before) < 2**63):
        raise ValueError("Invalid Main inbox cursor.")
    limit = int(before)-1 if before is not None else 2**63-1
    rows = db.execute(f"""SELECT i.*,min(d.accepted_at) FILTER (WHERE d.state='accepted') AS accepted_at,
        CASE WHEN max(d.state='accepted') THEN 'accepted'
             WHEN max(d.state='sending' AND s.id IS NOT NULL) THEN 'sending'
             WHEN max(d.state='pending' AND s.id IS NOT NULL) THEN 'pending'
             WHEN max(d.state='failed') THEN 'failed'
             WHEN max(d.state IN ('pending','sending')) THEN 'expired'
             WHEN max(d.state='retired') THEN 'retired'
             ELSE 'pull_only' END AS push_state,
        coalesce(p.outcome,'unknown') AS phone,coalesce(r.outcome,'unknown') AS scheduled
        FROM (SELECT * FROM ({MAIN_REPORTS}) WHERE cursor<=? AND (NOT ? OR main!='observed')
              ORDER BY cursor DESC LIMIT ?) i
        LEFT JOIN deliveries d ON d.event_id=i.event_id
        LEFT JOIN subscriptions s ON s.id=d.subscription_id AND s.expires>? AND s.destination<>''
        LEFT JOIN delivery_receipts p ON p.event_id=i.event_id AND p.surface='phone_lock_screen'
        LEFT JOIN delivery_receipts r ON r.event_id=i.event_id AND r.surface='scheduled_run'
        GROUP BY i.cursor ORDER BY i.cursor DESC""", (limit, pending_only, INBOX_PAGE_SIZE+1, now())).fetchall()
    items = [dict(row) for row in rows[:INBOX_PAGE_SIZE]]
    next_before = str(items[-1]["cursor"]) if len(rows)>INBOX_PAGE_SIZE else None
    for item in items:
        item.pop("cursor")
    return {"items": items, "next_before": next_before}


def status(db, *, before=None, pending_only=False, health=None, summary_only=False):
    if health is None:
        health = summary(db)
    counts = health["subscription_counts"]
    inbox = dict(health["main_inbox"])
    if not summary_only:
        inbox.update(_inbox_page(db, before, pending_only))
    return {"subscriptions": sum(counts.values()), "subscription_counts": counts,
            "subscription_states": health["subscription_states"], "main_inbox": inbox,
            "subscription_validity": health["subscription_validity"],
            "deliveries": [dict(r) for r in db.execute("""SELECT d.*,
                (o.active=1 AND s.expires>? AND s.destination<>'') AS active
                FROM deliveries d JOIN outbox o ON o.id=d.event_id JOIN subscriptions s ON s.id=d.subscription_id
                ORDER BY d.rowid DESC LIMIT 100""", (now(),))],
            "receipts": [dict(r) for r in db.execute("""SELECT event_id,surface,outcome,observed_at
                FROM delivery_receipts ORDER BY observed_at DESC LIMIT 100""")]}

"""Replay the December 2026 statements at staged observation times through the personal worker contract."""

import base64
import hmac
import json
import socket
import sqlite3
import tempfile
import threading
import unittest
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from stockinsight import (
    assistant, assistant_events, assistant_mcp, db, events, evidence, goals, market_statements, methods, monitor,
    proactive, providers, universe,
)


ORIGINAL = "Prepare for material earnings disclosures and monetary policy events affecting my watchlist."
EXPANDED = ORIGINAL + " Also monitor official cross-market cryptography statements."
AGENCY = ("Joint Statement on Recent Advances in Cryptographic and Cybersecurity Capabilities",
          "https://www.cisa.gov/news-events/news/joint-statement-recent-advances-cryptographic-and-cybersecurity-capabilities",
          "Wed, 02 Dec 26 12:00:00 +0000", "")
INDUSTRY = ("Joint statement on transition to post-quantum cryptography",
            "https://openai.com/index/joint-statement-post-quantum-cryptography",
            "Wed, 02 Dec 2026 08:00:00 GMT",
            "Amazon, Anthropic, Apple, Cloudflare, Google, Microsoft, OpenAI, and Oracle back the U.S. call "
            "for faster adoption of NIST’s post-quantum cryptography standards.")
RUMOR = ("Unconfirmed rumor about RSA-2048", "https://openai.com/index/a-rumor",
         "Mon, 30 Nov 2026 11:00:00 GMT", "")
ASSESSMENT = "Our current assessment finds no immediate and widespread threat to the cryptography concerned."
WORKER = "isolated-statement-replay-key"


def feed(provider, *items):
    host, _, title = market_statements.ROUTES[provider]
    root = ET.Element("rss")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = title
    ET.SubElement(channel, "link").text = "https://" + host + "/"
    for fields in items:
        item = ET.SubElement(channel, "item")
        for tag, value in zip(("title", "link", "pubDate", "description"), fields):
            ET.SubElement(item, tag).text = value
    return ET.tostring(root, encoding="utf-8")


class MarketStatementTests(unittest.TestCase):
    def setUp(self):
        self.stamp = db.instant("2026-12-02T22:00:00Z")
        stack = self.enterContext(ExitStack())
        for module in (db, events, evidence, methods, assistant, assistant_mcp, monitor, proactive, goals):
            stack.enter_context(patch.object(module, "now", side_effect=lambda: self.stamp))
        stack.enter_context(patch.object(providers, "sec_contact", return_value=None))
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        # Symbol-only watchlists exist on the personal desk. A market statement needs no inferred issuer.
        universe.import_snapshot(self.conn, b"ticker\nCOIN\nMSFT", complete=True)
        assistant.configure(self.conn)
        self.payload = {
            "/news.xml": feed("cisa_news", AGENCY),
            "/news/rss.xml": feed("openai_news", RUMOR),
            AGENCY[1].removeprefix("https://www.cisa.gov"): f"<main><p>{ASSESSMENT}</p></main>".encode(),
        }
        self.fetch = stack.enter_context(patch.object(providers, "_fetch", side_effect=self.transport))

    def transport(self, host, path, **kwargs):
        raw = self.payload[path]
        if isinstance(raw, Exception):
            raise raw
        return raw

    def adopt(self, objective):
        return goals.save(self.conn, {"objective": objective, "scope": "watchlist", "key": "g" + str(len(objective)),
                                      "cadence": "sunday", "clock": "10:00", "daily_limit": "3"}, at=self.stamp)

    def run_ticks(self):
        proactive.tick(self.conn, at=self.stamp)
        for _ in range(12):
            if not monitor.tick(self.conn, at=self.stamp):
                break
        for _ in range(4):
            proactive.tick(self.conn, at=self.stamp)

    def poll(self):
        self.run_ticks()
        return self.rpc("monitor_health")

    def rpc(self, name, **args):
        response = assistant_mcp.rpc(self.conn, "tools/call", {"name": name, "arguments": args})
        self.assertFalse(response["isError"], response["content"])
        return json.loads(response["content"][0]["text"])

    def accept(self, pending):
        args = {"job_id": pending["job_id"], "worker_key": WORKER}
        claim = self.rpc("claim_research", **args)
        source = self.rpc("read_evidence", **args, passage_id=claim["event_passage"])
        self.assertEqual(source["source_url"], pending["statement"]["source_url"])
        self.assertEqual(source["available_at"], pending["statement"]["first_observed_at"])
        result = self.rpc("accept_research", **args, passage_ids=[source["id"]], calculation_ids=[],
                          hypothesis="Faster migration could affect security spending over the next year.",
                          alternative="Existing migration budgets may already cover these changes.",
                          next_check="Check dated issuer guidance and independent market observations.")
        self.assertEqual(result["citations"][0]["source_url"], source["source_url"])
        return source

    def test_incident_from_watchlist_poll_through_report_and_delivery_boundary(self):
        self.adopt(ORIGINAL)
        self.assertEqual(self.poll()["pending"], [])
        self.assertEqual(self.conn.execute("""SELECT count(*) FROM delivery_notices
            WHERE notice_key GLOB 'monitor:ntfy:statement-*'""").fetchone()[0], 1)
        self.adopt(EXPANDED)
        observed = self.poll()
        self.assertEqual(len(observed["pending"]), 1)
        pending = observed["pending"][0]
        self.assertEqual(pending["statement"]["source_url"], AGENCY[1])
        self.assertEqual(pending["statement"]["first_observed_at"], self.stamp)
        self.assertIn(ASSESSMENT, self.accept(pending)["text"])
        self.assertFalse(self.rpc("monitor_health")["pending"])

        self.stamp = db.instant("2026-12-03T04:00:00Z")
        self.payload["/news/rss.xml"] = feed("openai_news", RUMOR, INDUSTRY, INDUSTRY)
        jobs = self.poll()["pending"]
        self.assertEqual(len(jobs), 1)
        source = self.accept(jobs[0])
        self.assertEqual(source["source_url"], INDUSTRY[1])
        self.assertIn("Microsoft", source["text"])
        self.assertLess(source["published_at"], source["available_at"])
        self.assertEqual(source["available_at"], self.stamp)
        self.stamp = db.instant("2026-12-03T04:16:00Z")
        state = self.poll()
        self.assertEqual(state["jobs"], {"accepted": 2})
        self.assertEqual(state["subscriptions"], 0)
        self.assertEqual(state["platform_events"], {})
        self.assertEqual(state["work_dot"]["main_chat_delivery_receipt"], "unknown")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM goal_report_delivery").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_attempts").fetchone()[0], 0)
        event_urls = {e["source_url"] for e in monitor.dashboard(self.conn, at=self.stamp)["events"]}
        self.assertEqual(event_urls, {AGENCY[1], INDUSTRY[1]})

    def test_unchanged_bytes_after_future_date_and_later_article_recovery(self):
        self.stamp = db.instant("2026-12-02T11:00:00Z")
        self.adopt(EXPANDED)
        self.assertFalse(self.poll()["pending"])
        self.stamp = db.instant("2026-12-02T12:16:00Z")
        path = AGENCY[1].removeprefix("https://www.cisa.gov")
        self.payload[path] = providers.SourceError("unavailable", "Publisher temporarily unavailable")
        headline = self.poll()["pending"]
        self.assertEqual([p["statement"]["evidence"] for p in headline], [AGENCY[0]])
        self.stamp = db.instant("2026-12-02T12:32:00Z")
        self.payload[path] = f"<main><p>{ASSESSMENT}</p></main>".encode()
        revised = self.poll()["pending"]
        self.assertEqual(len(revised), 1)
        self.assertEqual(revised[0]["case_id"], headline[0]["case_id"])
        self.assertNotEqual(revised[0]["job_id"], headline[0]["job_id"])
        self.assertIn(ASSESSMENT, revised[0]["statement"]["evidence"])
        self.stamp = db.instant("2026-12-02T12:48:00Z")
        self.payload[path] = providers.SourceError("unavailable", "Publisher temporarily unavailable")
        self.assertEqual(self.poll()["pending"], revised)
        self.stamp = db.instant("2026-12-02T13:04:00Z")
        self.payload[path] = b"<main><p>The text of the assessment is under revision.</p></main>"
        changed = self.poll()["pending"]
        self.assertEqual(changed[0]["case_id"], revised[0]["case_id"])
        self.assertNotIn(ASSESSMENT, changed[0]["statement"]["evidence"])

    def test_source_notice_precedes_research_and_revisions_replace_pending_alert(self):
        # No model, researcher or channel has accepted anything. Discovery can still alert the owner.
        self.conn.execute("UPDATE assistant_profile SET enabled=0")
        self.enterContext(patch.object(proactive, "_claim", return_value=None))
        self.adopt(ORIGINAL)
        self.run_ticks()

        def notices():
            return self.conn.execute("""SELECT * FROM delivery_notices
                WHERE notice_key GLOB 'monitor:ntfy:statement-*' ORDER BY rowid""").fetchall()

        self.assertEqual(len(notices()), 1)
        self.adopt(EXPANDED)
        self.adopt("Track public cryptography statements and their evidence.")
        self.run_ticks()
        first, = notices()
        self.assertEqual(first["state"], "pending")
        self.assertIn(ASSESSMENT, first["message"])
        seed = self.conn.execute("""SELECT p.locator FROM event_versions v JOIN evidence_passages p ON p.id=v.source_ref
            WHERE '/events/' || v.id=?""", (first["report_path"],)).fetchone()
        self.assertEqual(json.loads(seed[0])["link"], AGENCY[1])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM assistant_jobs").fetchone()[0], 0)
        self.stamp = db.instant("2026-12-02T22:17:00Z")
        self.run_ticks()
        self.assertEqual(len(notices()), 1)
        self.payload[AGENCY[1].removeprefix("https://www.cisa.gov")] = b"<main><p>We recommend migration planning.</p></main>"
        self.stamp = db.instant("2026-12-02T22:34:00Z")
        self.run_ticks()
        old, new = notices()
        self.assertEqual((old["state"], new["state"]), ("expired", "pending"))
        self.assertNotEqual(old["report_path"], new["report_path"])
        self.assertIn("We recommend migration planning.", new["message"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_attempts").fetchone()[0], 0)

    def test_no_goal_finds_fresh_cross_sector_directive_and_filters_first_poll(self):
        title = "CISA issues emergency directive to protect critical infrastructure"
        url = "https://www.cisa.gov/news-events/news/directive-26"
        summary = "The directive sets an implementation deadline for critical infrastructure operators."
        fresh = (title, url, AGENCY[2], summary)
        self.payload["/news.xml"] = feed("cisa_news", fresh,
            (title.replace("issues", "proposes"), url + "-proposal", AGENCY[2], summary),
            ("Tabletop exercise: " + title, url + "-exercise", AGENCY[2], summary),
            ("Joint statement on a local community event", url + "-community", AGENCY[2], ""),
            ("Joint advisory for critical infrastructure", url + "-old", "Sat, 28 Nov 26 08:00:00 GMT", summary),
            ("Joint advisory for critical infrastructure", url + "-future", "Fri, 04 Dec 26 08:00:00 GMT", summary),
            ("Joint advisory for critical infrastructure", "https://example.org/spoof", AGENCY[2], summary))
        # Independently retained verbatim republication of the same dated announcement.
        self.payload["/news/rss.xml"] = feed("openai_news",
            (title, "https://openai.com/index/reproduced-directive", AGENCY[2], summary))
        self.run_ticks()
        self.assertEqual(goals.active(self.conn), [])
        notices = self.conn.execute("""SELECT * FROM delivery_notices WHERE notice_key GLOB 'monitor:ntfy:statement-*'""").fetchall()
        notice, = notices
        self.assertIn("multiple operators", notice["message"])
        self.assertIn("Check the scope, deadlines", notice["message"])
        retained = self.conn.execute("""SELECT kind,p.locator FROM event_versions v
            JOIN evidence_passages p ON p.id=v.source_ref""").fetchall()
        self.assertEqual({json.loads(r["locator"])["link"] for r in retained},
                         {url, url + "-old", "https://openai.com/index/reproduced-directive"})
        self.assertTrue(all(r["kind"] == market_statements.PUBLIC_KIND for r in retained))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM assistant_jobs").fetchone()[0], 0)
        self.adopt("Track official cryptography statements affecting my watchlist.")
        self.assertEqual(self.poll()["pending"], [])
        self.assertEqual(len(self.conn.execute("SELECT id FROM delivery_notices").fetchall()), 1)

    def test_recent_preupgrade_capture_and_later_material_revision_without_a_goal(self):
        with patch.object(market_statements, "notify_observation"):
            self.run_ticks()
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 0)
        self.stamp = db.instant("2026-12-02T22:16:00Z")
        self.run_ticks()
        self.assertEqual(self.conn.execute("SELECT count(*) FROM delivery_notices").fetchone()[0], 1)
        self.stamp = db.instant("2026-12-05T10:00:00Z")
        self.payload[AGENCY[1].removeprefix("https://www.cisa.gov")] = b"<main><p>We recommend urgent migration.</p></main>"
        self.run_ticks()
        self.assertEqual([(r["state"], "urgent migration" in r["message"]) for r in self.conn.execute(
            "SELECT * FROM delivery_notices ORDER BY rowid")], [("expired", False), ("pending", True)])

    def test_foreground_discovery_wakes_subscriber_between_hourly_checks(self):
        self.stamp = db.instant("2026-12-02T22:07:00Z")
        self.adopt(EXPANDED)
        proactive.tick(self.conn, at=self.stamp)  # Set up the adopted goal's source schedules.
        self.assertEqual(self.rpc("monitor_health")["pending"], [])
        received = []
        secret = b"isolated-event-test-key-material"

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(request):
                raw = request.rfile.read(int(request.headers["Content-Length"]))
                ident = request.headers["webhook-id"]
                signed = b".".join((ident.encode(), request.headers["webhook-timestamp"].encode(), raw))
                signature = "v1," + base64.b64encode(hmac.digest(secret, signed, "sha256")).decode()
                if (request.path != "/isolated-test-callback" or not request.headers["X-MCP-Subscription-Id"]
                        or not hmac.compare_digest(signature, request.headers["webhook-signature"])):
                    request.send_error(403)
                    return
                body = json.loads(raw)
                if body.get("type") == "verification":
                    payload = json.dumps({"challenge": body["challenge"]}).encode()
                elif ident == body["eventId"]:
                    received.append(body)
                    payload = b""
                else:
                    request.send_error(400)
                    return
                request.send_response(200)
                request.send_header("Content-Length", str(len(payload)))
                request.end_headers()
                request.wfile.write(payload)

            def log_message(request, format, *args):
                pass

        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Receiver))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        # The signed HTTP request crosses a real local socket. Only DNS, TLS and the publisher are simulated.
        network = Mock(wraps=socket)
        network.getaddrinfo.return_value = [(None, None, None, "", ("8.8.8.8", 443))]
        network.create_connection.side_effect = lambda address, timeout: socket.create_connection(server.server_address, timeout)
        self.enterContext(patch.object(assistant_events, "socket", network))
        tls = self.enterContext(patch.object(assistant_events, "ssl"))
        tls.create_default_context.return_value.wrap_socket.side_effect = lambda connection, **kwargs: connection

        self.enterContext(patch.object(assistant_events, "now", side_effect=lambda: self.stamp))
        # The fixture stores only a test key. Windows key protection is exercised by the transport tests.
        self.enterContext(patch.object(assistant_events, "_protect", side_effect=lambda data, **kwargs: data))
        assistant_mcp.rpc(self.conn, "events/subscribe", {
            "name": assistant_events.EVENT, "arguments": {}, "delivery": {
                "mode": "webhook", "url": "https://chatgpt.com/isolated-test-callback",
                "secret": "whsec_" + base64.b64encode(secret).decode(),
            },
        })
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "research.sqlite3"
        with closing(sqlite3.connect(path)) as copy:
            self.conn.backup(copy)
        # Drive the real foreground loop without wall-clock sleeps or a Work scheduled task.
        for _ in range(4):
            stop = threading.Event()
            with patch.object(stop, "wait", side_effect=lambda timeout: stop.set()):
                monitor.run_foreground(path, stop)
        with closing(db.connect(path)) as observed, patch.object(self, "conn", observed):
            state = self.rpc("monitor_health")
            self.assertEqual(len(state["pending"]), 1)
            job = state["pending"][0]
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]["name"], "research.requested")
            self.assertEqual(received[0]["data"]["case_id"], job["case_id"])
            self.assertEqual(received[0]["data"]["job_id"], job["job_id"])
            self.assertEqual(received[0]["eventId"], job["job_id"])
            self.assertEqual(job["statement"]["source_url"], AGENCY[1])
            self.assertEqual(job["statement"]["first_observed_at"], received[0]["timestamp"])
            self.assertEqual(state["work_dot"]["last_event_callback_accepted_at"], self.stamp)
            self.accept(job)
            self.assertEqual(self.poll()["pending"], [])

    def test_source_boundaries_and_narrow_goal_after_real_evidence_arrives(self):
        self.adopt(ORIGINAL)
        listing = universe.active_instruments(self.conn)[0]
        evidence.capture_public(self.conn, listing, provider="cisa_news")
        self.assertEqual(self.poll()["pending"], [])
        self.assertEqual(self.conn.execute("SELECT decision FROM goal_relevance").fetchone()[0], "suppress")
        self.assertEqual(self.conn.execute("""SELECT count(*) FROM delivery_notices
            WHERE notice_key GLOB 'monitor:ntfy:statement-*'""").fetchone()[0], 1)
        spoof = (INDUSTRY[0], INDUSTRY[1].replace("openai.com", "example.org"), *INDUSTRY[2:])
        unrelated = ("Joint statement on a community event", *INDUSTRY[1:])
        hearsay = ("Rumor of a joint statement about RSA", *INDUSTRY[1:])
        self.assertEqual(market_statements.rows("openai_news", feed("openai_news", spoof, unrelated, RUMOR, hearsay), self.stamp), [])
        with self.assertRaises(ValueError):
            market_statements.rows("openai_news", feed("cisa_news", AGENCY), self.stamp)
        self.assertTrue(market_statements.requested("跟踪RSA加密与后量子密码学的联合声明"))

    def test_expanding_membership_preserves_a_completed_market_alert(self):
        self.adopt(EXPANDED)
        first = self.poll()["pending"][0]
        self.accept(first)
        self.stamp = db.instant("2026-12-02T23:00:00Z")
        universe.import_snapshot(self.conn, b"ticker\nAAA\nCOIN\nMSFT", complete=True)
        self.assertEqual(self.poll()["pending"], [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM assistant_jobs").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM calendar_reports WHERE provider='cisa_news'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("""SELECT count(*) FROM delivery_notices
            WHERE notice_key GLOB 'monitor:ntfy:statement-*'""").fetchone()[0], 1)

    def test_late_receipt_and_verified_issuer_names(self):
        self.adopt("Monitor official market-wide cryptography statements.")
        listing = market_statements.scope_listing(universe.active_instruments(self.conn))
        self.stamp = db.instant("2026-12-03T04:00:00Z")
        self.payload["/news/rss.xml"] = feed("openai_news", INDUSTRY)
        receipt = evidence.capture_public(self.conn, listing, "openai_news")
        self.assertEqual(receipt["status"], "ok")
        self.stamp = db.instant("2026-12-03T03:59:59Z")
        proactive.tick(self.conn, at=self.stamp)
        self.assertFalse(self.rpc("monitor_health")["pending"])
        self.stamp = db.instant("2026-12-03T04:00:01Z")
        proactive.tick(self.conn, at=self.stamp)
        self.assertEqual(self.rpc("monitor_health")["pending"][0]["statement"]["verified_watchlist_mentions"], [])
        names = [{"ticker": "MSFT", "resolution_status": "resolved", "company_name": "Microsoft Corporation"},
                 {"ticker": "COIN", "resolution_status": "resolved", "company_name": "Coinbase Global, Inc."}]
        self.assertEqual(market_statements.named_listings(names, INDUSTRY[3]), ["MSFT"])
        fresh = ("Agencies issue joint advisory on encryption migration", *AGENCY[1:])
        self.assertEqual(len(market_statements.rows("cisa_news", feed("cisa_news", fresh), self.stamp)), 1)

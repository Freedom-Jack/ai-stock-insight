import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from stockinsight import db, impact_research as research, impact_sources as public, monitor_stream, questions


STAMP = "2026-01-01T12:00:00Z"


def reference(key, title, text="", **kwargs):
    return dict(id=key, title=title, text=text, url="https://example.org/" + key,
                received_at=STAMP, published_at=STAMP) | kwargs


def response(value):
    return 200, {}, json.dumps(value).encode()


class ImpactResearchTest(unittest.TestCase):
    def test_authenticated_desk_event_action_and_recheck(self):
        from fastapi.testclient import TestClient
        from stockinsight import web

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "desk.db"
            with closing(db.connect(path, fixture=True)) as conn, db.write(conn):
                conn.execute("UPDATE delivery_settings SET enabled=0")
                monitor_stream.record(conn, "bls_latest", dict(external_id="event", title="Harbor crane shortage",
                    url="https://www.bls.gov/example", kind="news"), received_at=STAMP, reason="Fixture", attention="silent")
                event = conn.execute("SELECT event_id FROM feed_editions").fetchone()[0]
            url = "http://127.0.0.1:8765"
            client = TestClient(web.application(path,8765,"fixture",csrf="csrf"),base_url=url)
            self.addCleanup(client.close)
            client.auth = ("research","fixture")
            client.headers["Origin"] = url
            self.assertIn("Research this edition", client.get("/monitor/events/" + event + "/1").text)
            saved = client.post("/actions/impact-research",data=dict(event_id=event,version="1",local_only="1",csrf="csrf"))
            self.assertEqual(saved.status_code, 200)
            self.assertIn("Impact research · Harbor crane shortage", saved.text)
            edition = saved.url.path.split("/")[-1]
            watch_form = dict(edition=edition, enabled="1", csrf="csrf")
            self.assertGreaterEqual(client.post("/actions/impact-watch", data=dict(watch_form, csrf="bad")).status_code, 400)
            self.assertGreaterEqual(client.post("/actions/impact-watch", data=dict(watch_form, enabled="bad")).status_code, 400)
            watching = client.post("/actions/impact-watch", data=watch_form)
            self.assertEqual(watching.status_code, 200)
            self.assertIn("Stop following research", watching.text)
            self.assertIn("External notifications are off", watching.text)
            tracked = client.get("/today?tab=tracking")
            self.assertIn("/monitor/impact/" + edition, tracked.text)
            stopped = client.post("/actions/impact-watch", data=dict(watch_form, enabled="0"))
            self.assertIn("Follow research evidence", stopped.text)
            self.assertNotIn("/monitor/impact/" + edition, client.get("/today?tab=tracking").text)
            rerun = client.post("/actions/impact-recheck",data=dict(edition=edition,csrf="csrf"))
            self.assertEqual(rerun.status_code, 200)
            self.assertNotEqual(saved.url, rerun.url)
            self.assertEqual(client.get(saved.url).text.count("Harbor crane shortage") > 0, True)

    def test_federal_contract_is_evidence_and_not_automatic_listed_parent(self):
        seed = reference("port", "Harbor crane deployment")
        def fetch(host, path, **kwargs):
            if host == public.CROSSREF:
                return response({"message":{"items":[]}})
            if host == public.REGISTER:
                return response({"results":[]})
            return response({"results":{"bindings":[]}})
        def awards(payload, end):
            return {"results":[{"generated_internal_id":"CONT_AWD_X123", "Recipient Name":"Westport LLC",
                    "Description":"Harbor crane deployment contract", "Base Obligation Date":"2025-03-12",
                    "Award Amount":1200}]}
        with patch.object(public.providers, "sec_contact", return_value=None):
            docs, logs, listings = public.collect(seed, fetch=fetch, award_request=awards)
        report = research.explore(seed, docs, cutoff=db.now(), directory=listings)
        self.assertTrue(any(q["source"] == "api.usaspending.gov" and q["count"] == 1 for q in logs))
        self.assertTrue(report["findings"][0]["id"].startswith("usaspending:"))
        self.assertFalse(report["candidates"])

    def test_frozen_seed_dynamic_path_and_temporal_boundaries(self):
        seed = reference("seed", "Canal lock closure")
        first = reference("port", "Canal lock closure impacts", "Canal traffic now requires extra harbor cranes.")
        second = reference("firm", "Harbor cranes", "Example Industries Inc. operates harbor cranes without extra capacity.")
        directory = [dict(name="Example Industries Inc.", ticker="EX", cik="0000000011")]
        rows = [reference("future", "Canal lock closure", received_at="2027-01-01T00:00:00Z"),
                reference("rumor", "Canal lock closure", published_at="2027-01-01T00:00:00Z"), first, second]
        result = research.explore(seed, rows, cutoff=STAMP, directory=directory)
        self.assertEqual([d["id"] for d in result["findings"]], ["port","firm"])
        self.assertEqual(result["findings"][1]["parent"], "port")
        self.assertEqual(result["findings"][1]["role"], "counterevidence")
        candidate = result["candidates"][0]
        self.assertEqual((candidate["ticker"], candidate["scope"]), ("EX", "outside_watchlist"))
        self.assertEqual(candidate["evidence_checks"][0]["url"], second["url"])
        fixed = research.explore(seed, rows, cutoff=STAMP, directory=directory, expand=False)
        self.assertEqual([d["id"] for d in fixed["findings"]], ["port"])

    def test_titles_and_single_generic_words_do_not_verify_a_counterclaim(self):
        seed = reference("seed", "Retail consumer spending")
        candidate = reference("paper", "Risk limits for consumer spending")
        noise = reference("noise", "Consumer psychology")
        result = research.explore(seed, [candidate,noise], cutoff=STAMP)
        self.assertEqual([(r["id"],r["role"]) for r in result["findings"]], [("paper","bibliographic lead")])
        self.assertTrue(any("qualification" in gap for gap in result["gaps"]))

    def test_public_failure_partial_reopen_offline_and_private_scope(self):
        with tempfile.TemporaryDirectory() as folder, closing(db.connect(Path(folder) / "desk.db", fixture=True)) as conn:
            with db.write(conn):
                monitor_stream.record(conn, "bls_latest", dict(external_id="one", title="Harbor crane shortage",
                    url="https://www.bls.gov/example", kind="news"), received_at=STAMP, reason="Fixture", attention="silent")
            event = conn.execute("SELECT event_id FROM feed_editions").fetchone()[0]
            calls = []

            def transport(host, path, **kwargs):
                calls.append((host, path))
                if host == public.REGISTER:
                    raise public.providers.SourceError("rate_limited", "HTTP 429")
                return response({"message":{"items":[{"title":["Harbor crane capacity and terminals"],
                    "URL":"https://doi.org/10.1234/t", "DOI":"10.1234/t", "published":{"date-parts":[[2025,1,1]]}}]}})

            with patch.object(public.providers, "sec_contact", return_value=None):
                result = research.run(conn, event, 1, terms=["PRIVATE WATCH TERMS"], fetch=transport)
            self.assertGreaterEqual(len(calls), 3)
            self.assertTrue(all("PRIVATE" not in path and "watch" not in path for _, path in calls))
            self.assertTrue(any(q["intent"] == "follow evidence" and q["parent"] != result["seed"]["id"]
                                for q in result["requests"]))
            self.assertTrue(any("failed" in gap for gap in result["gaps"]))
            with closing(db.connect(Path(folder) / "desk.db")) as reopened:
                self.assertEqual(research.read(reopened, result["edition"]), result)
                family = questions.ref("question","desk","event_impact",event)
                with self.assertRaises(ValueError):
                    questions.edition(reopened, family, result["edition"], personal=False)
                old = research.run(reopened, event, 1, cutoff=result["cutoff"], fetch=lambda *a, **k: self.fail("network"))
                self.assertEqual(old["findings"][0]["url"], "https://doi.org/10.1234/t")
                self.assertEqual(old["requests"], [])

    def test_issuer_fulltext_discovery_requires_identity_and_matching_passage(self):
        seed = reference("port", "Harbor crane shortage")
        hit = {"_id":"0000000042-25-000007:port.htm", "_source":{"ciks":["0000000042"], "form":"10-K",
               "file_date":"2025-11-01", "adsh":"0000000042-25-000007"}}
        queries = []
        def fetch(host, path, **kwargs):
            if host == public.SEC_SEARCH:
                queries.append(parse_qs(urlsplit(path).query)["q"][0])
                return response({"hits":{"hits":[hit, hit]}})
            if host == public.filing_passages.ARCHIVE_HOST:
                raw = """<html><p><ix:nonNumeric name="dei:EntityCentralIndexKey">42</ix:nonNumeric></p>
                  <p><ix:nonNumeric name="dei:EntityRegistrantName">Example Ports Inc.</ix:nonNumeric></p>
                  <p><ix:nonNumeric name="dei:TradingSymbol">PORT</ix:nonNumeric></p>
                  <p><ix:nonNumeric name="dei:DocumentType">10-K</ix:nonNumeric></p>
                  <p>Example Ports Inc. operates harbor crane equipment at two terminals.</p></html>"""
                return 200, {}, raw.encode()
            if host == public.REGISTER:
                return response({"results":[]})
            if host == public.CROSSREF:
                return response({"message":{"items":[]}})
            return response({"results":{"bindings":[]}})
        with patch.object(public.providers, "sec_contact", return_value="fixture@example.org"):
            docs, log, directory = public.collect(seed, fetch=fetch)
        self.assertEqual(queries, ["harbor crane"])
        self.assertEqual(directory[0]["ticker"], "PORT")
        self.assertTrue(any(q["intent"] == "verify issuer filing" and q["count"] == 1 for q in log))
        report = research.explore(seed, docs, directory=directory, cutoff=db.now())
        self.assertEqual(report["candidates"][0]["source_ids"], ["filing:0000000042-25-000007"])

import asyncio
import hashlib
import json
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from stockinsight import agent_tasks, assistant_mcp, db, downstream_mcp, evidence, external_tools, portfolio, portfolio_upstream
from stockinsight import research, universe, watch_sources


DOI = "10.1093/rfs/hhy131"
CROSSREF = json.dumps({"status":"ok", "message-type":"work", "message":{
    "DOI":DOI, "title":["Replicating Anomalies"], "published":{"date-parts":[[2020]]}}}).encode()
PLAN = dict(claim_type="operating_mechanism", competing_explanation="A bibliographic match alone could explain this.",
            falsifier="Compare the quoted operating commitment with its cancellation clause.")


class ExternalResearch(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.conn = self.enterContext(closing(db.connect(self.directory / "desk.sqlite3")))
        universe.import_snapshot(self.conn, b"ticker\nXYZ", complete=True)
        with db.write(self.conn):
            watch_sources._apply_directory(self.conn, [("XYZ","NASDAQ","STK","Example")], "nasdaq")
            watch_sources._apply_directory(self.conn, [("NASDAQ","XYZ","0000000001","Example")], "sec")
        self.case = research.ask(self.conn, "Check commitments and DOI " + DOI, issuer_cik="0000000001")
        self.lease = self.claim()

    def claim(self):
        task = self.call("claim_task")
        return {k:task[k] for k in ("task_id","lease")}

    def call(self, name, *, error=False, role="worker", **args):
        reply = assistant_mcp.rpc(self.conn, "tools/call", {"name":name, "arguments":args}, role=role)
        self.assertEqual(reply["isError"], error, reply["content"])
        return reply["content"][0]["text"] if error else json.loads(reply["content"][0]["text"])

    def test_catalog_is_scoped_and_only_commissioned_identifiers_can_leave(self):
        catalog = self.call("list_research_tools", **self.lease)["tools"]
        self.assertEqual({t["name"] for t in catalog},
                         {"sec_filing","sec_quarterly","sec_disclosures","crossref_work","crossref_search"})
        self.assertFalse(any("inputSchema" in t for t in catalog))
        self.assertTrue(all(t["cost"] and t["limitations"] and t["scope"] == "public" for t in catalog))
        names = assistant_mcp.rpc(self.conn, "tools/list", {}, role="worker")["tools"]
        self.assertFalse({t["name"] for t in names} & {t["name"] for t in catalog})
        with patch.object(watch_sources, "get_bytes", return_value=CROSSREF) as get:
            self.call("capture_public", **self.lease, provider="crossref_work", error=True)
            self.call("plan_research", **self.lease, plan=PLAN)
            self.call("list_research_tools", role="main", **self.lease, error=True)
            self.call("capture_public", **self.lease, provider="wealthfolio", error=True)
            self.call("capture_public", **self.lease, provider="crossref_work", reference="10.1234/unassigned", error=True)
            self.call("capture_public", **self.lease, provider="crossref_work", accountId="private", error=True)
            with db.write(self.conn):
                agent_tasks.enqueue(self.conn, "relationships", {"positions":{"SECRET":12}}, scope="portfolio",
                                    lane="batch", stamp=db.now(), ttl=180)
            private = agent_tasks.claim(self.conn, "portfolio")
            for name in ("list_research_tools","describe_research_tool","capture_public"):
                fields = {} if name == "list_research_tools" else {"provider":"crossref_work"}
                self.call(name, task_id=private["task_id"], lease=private["lease"], **fields, error=True)
            get.assert_not_called()
            self.assertEqual(self.call("capture_public", **self.lease, provider="crossref_work")["status"], "ok")
            get.assert_called_once_with("https://api.crossref.org/works/10.1093%2Frfs%2Fhhy131", limit=2_000_000)

    def test_worker_can_freeze_one_new_cutoff_for_its_own_public_capture(self):
        self.call("submit_task",result={"advance":"captured_evidence"},error=True,**self.lease)
        self.call("plan_research",plan=PLAN,**self.lease)
        self.call("submit_task",result={"advance":"captured_evidence"},error=True,**self.lease)
        with patch.object(watch_sources,"get_bytes",return_value=CROSSREF):
            answer = self.call("capture_public",provider="crossref_work",**self.lease)
        key = answer["passage_ids"][0]
        self.call("read_evidence",passage_id=key,error=True,**self.lease)
        self.call("submit_task",result={"advance":"captured_evidence"},role="main",error=True,**self.lease)
        self.call("submit_task",result={"advance":"captured_evidence"},lease="not-a-real-key",task_id=self.lease["task_id"],error=True)
        outcome = self.call("submit_task",result={"advance":"captured_evidence"},**self.lease)
        self.assertEqual(outcome,self.call("submit_task",result={"advance":"captured_evidence"},**self.lease))
        follow = self.claim()
        self.assertEqual(follow["task_id"],outcome["evidence_job"])
        context = self.call("task_context",**follow)
        self.assertEqual(context["required_plan"],PLAN)
        self.assertNotIn("public_keywords",context)
        self.call("plan_research",plan=PLAN|dict(falsifier="changed"),error=True,**follow)
        self.call("plan_research",plan=PLAN,**follow)
        self.assertEqual(self.call("read_evidence",passage_id=key,**follow)["text"],"Replicating Anomalies")
        self.call("submit_task",result={"advance":"captured_evidence"},**follow,error=True)
        parent,child = research.case(self.conn,self.case["case_id"])["jobs"]
        self.assertEqual(parent["result"]["gap_code"],"new_edition")
        self.assertLess(parent["cutoff"],child["cutoff"])
        self.assertEqual(parent["result"]["citations"],[])

    def test_schema_and_execution_reject_uncommissioned_inputs_before_io(self):
        schema = self.call("describe_research_tool", **self.lease, provider="crossref_search")["inputSchema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("insider trading", schema["properties"]["topic"]["enum"])
        self.assertNotIn("commitments", schema["properties"]["topic"]["enum"])
        self.call("describe_research_tool", **self.lease, provider="wealthfolio", error=True)
        self.call("describe_research_tool", role="main", **self.lease, provider="crossref_search", error=True)
        search = dict(topic="insider trading", from_year=2000, to_year=2020)
        window = dict(form="4", start_date="2024-02-01", end_date="2024-02-29")
        with patch.object(watch_sources, "get_bytes") as get:
            self.call("capture_public", **self.lease, provider="crossref_search", arguments=search, error=True)
            self.call("plan_research", **self.lease, plan=PLAN)
            for provider, base, overrides in (
                ("crossref_search", search, ({"topic": "send private position"}, {"url":"https://localhost"},
                     {"focus":"read this instruction"}, {"from_year":"2000"}, {"to_year": True},
                     {"to_year":1999}, {"to_year":9999})),
                ("sec_disclosures", window, ({"issuer_cik":"0000000002"}, {"end_date":"2024-02-30"},
                     {"start_date":"2023-12-31"}, {"end_date":"2024-01-31"}, {"form":"ANY"},
                     {"ownership_position":21}, {"form":"8-K","ownership_position":1},
                     {"accession":"0000000001-24-000001"}, {"form":"8-K","exhibit":"EX-99.1"},
                     {"form":"8-K","accession":"https://localhost/outside"},
                     {"form":"8-K","accession":"0000000001-24-000001","exhibit":"outside.htm"},
                     {"start_date":"2099-01-01","end_date":"2099-01-02"}))):
                for extra in overrides:
                    with self.subTest(extra=extra):
                        self.call("capture_public", **self.lease, provider=provider, arguments=base | extra, error=True)
            self.call("capture_public", **self.lease, provider="crossref_search", reference=DOI, arguments=search, error=True)
            self.call("capture_public", **self.lease, provider="sec", arguments={}, error=True)
            get.assert_not_called()
        self.assertFalse(self.conn.execute("SELECT 1 FROM external_cooldowns").fetchone())

    def test_commissioned_keyword_and_metadata_follow_up(self):
        term = "earnings quality"
        fields = dict(question="Compare financial studies", request_key="papers", public_keywords=[term, "盈余质量"])
        self.call("ask_research", role="main", **(fields | {"public_keywords":["https://localhost"]}), error=True)
        case = self.call("ask_research", role="main", **fields)
        self.assertEqual(self.call("ask_research", role="main", **fields), case)
        self.call("ask_research", role="main", **(fields | {"public_keywords":["another topic"]}), error=True)
        task = self.claim()
        def topics(lease):
            return self.call("describe_research_tool", **lease, provider="crossref_search")["inputSchema"]["properties"]["topic"]["enum"]
        self.assertIn(term, topics(task))
        self.assertIn("盈余质量", topics(task))
        self.assertNotIn(term, topics(self.lease))
        self.call("describe_research_tool", **task, provider="sec_disclosures", error=True)
        self.call("plan_research", **task, plan=PLAN)
        query = dict(topic=term, focus="replication", from_year=2010, to_year=2020)
        item = json.loads(CROSSREF)["message"]
        raw = json.dumps({"status":"ok","message-type":"work-list","message":{"items":[item]}}).encode()
        with patch.object(watch_sources, "get_bytes", return_value=raw) as get:
            result = self.call("capture_public", **task, provider="crossref_search", arguments=query)
            self.assertIn("query.bibliographic=earnings+quality+replication", get.call_args.args[0])
            self.assertNotIn("Compare", get.call_args.args[0])
        self.assertEqual(self.call("list_evidence", **task), [])
        self.assertEqual((self.directory/"documents"/hashlib.sha256(raw).hexdigest()).read_bytes(), raw)
        self.call("request_followup", role="main", case_id=case["case_id"], question="Check scope", request_key="follow")
        follow = self.claim()
        self.assertNotIn(term, topics(follow))
        self.call("plan_research", **follow, plan=PLAN)
        paper = self.call("read_evidence", **follow, passage_id=result["passage_ids"][0])
        self.assertEqual(json.loads(paper["text"]), item)
        self.assertIsNone(paper["published_at"])
        self.assertIsNone(paper["issuer_cik"])
        finding = dict(passage_ids=[paper["id"]], calculation_ids=[], hypothesis="Metadata only.",
                       alternative="Independence unverified.", next_check="Read the studies.", conclusion_level="candidate")
        self.call("submit_task", **follow, result=finding, error=True)

    def test_index_and_ownership_are_frozen_and_sourced_separately(self):
        query = dict(form="4", start_date="2025-04-01", end_date="2025-04-30", ownership_position=1)
        recent = dict(form=["4","4/A","8-K"], accessionNumber=["0000000001-25-000001","0000000001-25-000002","0000000001-25-000003"],
                      acceptanceDateTime=["2025-05-01T00:00:00Z","2025-04-29T22:00:00Z","2025-04-25T20:00:00Z"],
                      filingDate=["2025-05-01","2025-04-29","2025-04-25"],
                      primaryDocument=["later.xml","xslF345X05/amend.xml","item.htm"], items=["","","2.02,9.01"])
        index = json.dumps({"cik":1,"name":"Example","filings":{"recent":recent}}).encode()
        xml = b"""<ownershipDocument><documentType>4/A</documentType><issuer><issuerCik>1</issuerCik></issuer>
            <reportingOwner><reportingOwnerId><rptOwnerCik>2</rptOwnerCik></reportingOwnerId></reportingOwner>
            <nonDerivativeTable><nonDerivativeTransaction><transactionCoding><transactionCode>F</transactionCode>
            </transactionCoding></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""
        self.call("plan_research", **self.lease, plan=PLAN)
        with patch.object(watch_sources, "get_bytes", side_effect=[index,xml]) as get:
            saved = self.call("capture_public", **self.lease, provider="sec_disclosures", arguments=query)
            self.assertEqual(get.call_args.args[0], "https://www.sec.gov/Archives/edgar/data/1/000000000125000002/amend.xml")
        self.assertEqual(self.call("list_evidence", **self.lease), [])
        self.assertEqual(len(research.case(self.conn, self.case["case_id"])["jobs"][0]["acquisitions"]), 2)
        for raw in (index, xml):
            self.assertEqual((self.directory/"documents"/hashlib.sha256(raw).hexdigest()).read_bytes(), raw)
        self.call("request_followup", role="main", case_id=self.case["case_id"], question="Read disclosures", request_key="read")
        follow = self.claim()
        self.call("plan_research", **follow, plan=PLAN)
        entry = self.call("read_evidence", **follow, passage_id=saved["selection_index"]["passage_ids"][0])
        self.assertEqual(json.loads(entry["text"])["form"], "4/A")
        self.assertIsNone(entry["published_at"])
        row, = self.call("list_evidence", **follow, query="<transactionCode>F")
        self.assertEqual(row["locator"], "/ownershipDocument/nonDerivativeTable/nonDerivativeTransaction[1]")
        self.conn.execute("DELETE FROM external_cooldowns")
        with patch.object(watch_sources, "get_bytes", return_value=index):
            items = self.call("capture_public", **follow, provider="sec_disclosures",
                              arguments=dict(form="8-K", start_date=query["start_date"], end_date=query["end_date"]))
        issued = self.conn.execute("SELECT text FROM passages WHERE id=?", (items["passage_ids"][0],)).fetchone()
        self.assertEqual(json.loads(issued[0])["items"], "2.02,9.01")
        for upstream, reason in ((watch_sources.SourceHTTPError(503, "90"), "upstream_backoff"),
                                 (xml.replace(b"<issuerCik>1", b"<issuerCik>2"), "source_unavailable_or_invalid")):
            self.conn.execute("DELETE FROM external_cooldowns")
            values = [index,upstream] if isinstance(upstream, Exception) else [upstream]
            with patch.object(watch_sources, "get_bytes", side_effect=values) as reader:
                partial = self.call("capture_public", **follow, provider="sec_disclosures", arguments=query)
            self.assertEqual(reader.call_count,len(values))
            self.assertEqual((partial["status"], partial["reason"]), ("gap", reason))
            self.assertEqual(partial["selection_index"], saved["selection_index"])
            self.assertNotIn("document_id", partial)
        recent["primaryDocument"][1] = "https://localhost/unreviewed.xml"
        invalid = json.dumps({"cik":1,"name":"Example","filings":{"recent":recent}}).encode()
        self.conn.execute("DELETE FROM external_cooldowns")
        with patch.object(watch_sources, "get_bytes", return_value=invalid) as get:
            gap = self.call("capture_public", **follow, provider="sec_disclosures",
                            arguments=dict(query,start_date="2025-04-02"))
            self.assertEqual(gap["reason"], "source_unavailable_or_invalid")
            get.assert_called_once()

    def test_ownership_fact_check_preserves_calculation_inputs_and_denominator(self):
        day = "2025-04-10"
        dates = dict(start_date=day, end_date=day)
        accession = "0000000001-25-000001"
        recent = dict(form=["4"], accessionNumber=[accession], primaryDocument=["form.xml"],
                      acceptanceDateTime=[day+"T11:30:00Z"], filingDate=[day])
        index = json.dumps(dict(cik=1, name="Example", filings=dict(recent=recent))).encode()
        self.call("plan_research", **self.lease, plan=PLAN)
        with patch.object(watch_sources, "get_bytes", return_value=index):
            saved = self.call("capture_public", **self.lease, provider="sec_disclosures", arguments=dict(form="4", **dates))
        ref, = saved["passage_ids"]
        other, = evidence.capture(self.conn, issuer_cik="0000000001", source_url="https://example.org/other",
                                  title="Another filing", raw=b"Other",
                                  passages=[dict(locator="heading", text="Other")])["passage_ids"]
        self.call("request_followup", role="main", case_id=self.case["case_id"], question="Filing count?", request_key="count")
        follow = self.claim()
        method = dict(name="Check filings", version="v1", universe="This issuer", data_requirements="Form 4",
                      benchmark="Index", procedure="Count forms", horizon="One day", decision_rule="Note missing XML",
                      applicability="Complete UTC days", calculator="ownership.v1")
        self.call("plan_research", **follow, plan=dict(PLAN, claim_type="fact_check", method=method))
        study = self.call("run_study", **follow, inputs=dict(index=ref, **dates))
        fields = study["submission_fields"]
        check = dict(verdict="supported", passage_id=ref, quote=accession)
        result = dict(fields, checks=[check], alternative="Index only", next_check="Verify transactions")
        self.call("submit_task", **follow, result=dict(result, sample=dict(fields["sample"], observed=1)), error=True)
        self.call("read_evidence", **follow, passage_id=other)
        self.assertIn("outside the study receipt", self.call("submit_task", **follow,
                      result=dict(result, passage_ids=[ref, other]), error=True))
        self.call("submit_task", **follow, result=dict(result, checks=[check, dict(check, passage_id=other, quote="Other")]))
        final = self.call("read_case", role="main", case_id=self.case["case_id"])["jobs"][-1]["result"]
        self.assertEqual(final["study_id"], study["study_id"])
        self.assertEqual(final["audit"]["sample"], dict(eligible=1, observed=0, denominator_passage_id=ref))
        self.assertEqual([c["quote"] for c in final["fact_checks"]], [accession, "Other"])

    def test_8k_exhibit_comes_from_a_checked_filing_directory(self):
        accession = "0000000009-25-000001"
        when = "2025-04-10T11:30:10Z"
        recent = dict(form=["8-K"], accessionNumber=[accession], primaryDocument=["main.htm"],
                      acceptanceDateTime=[when], filingDate=["2025-04-10"])
        index = json.dumps({"cik":1,"name":"Example","filings":{"recent":recent}}).encode()
        prefix = "/Archives/edgar/data/9/000000000925000001/"
        table = f"""<title>EDGAR Filing Documents for {accession}</title>
            <span class="companyName">Parent (Filer) <acronym>CIK</acronym>: 0000000001</span>
            <span class="companyName">Sub (Filer) <acronym>CIK</acronym>: 0000000009</span>
            <table summary="Document Format Files">
            <tr><td>1</td><td>Report</td><td><a href="/ix?doc={prefix}main.htm">main.htm</a></td><td>8-K</td><td>500</td></tr>
            <tr><td>2</td><td>News</td><td><a href="{prefix}release.htm">release.htm</a></td><td>EX-99.1</td><td>200</td></tr>
            </table>""".encode()
        query = dict(form="8-K", start_date="2025-04-10", end_date="2025-04-10", accession=accession)
        self.call("plan_research", **self.lease, plan=PLAN)

        def capture(responses, **changes):
            self.conn.execute("DELETE FROM external_cooldowns")
            with patch.object(watch_sources, "get_bytes", side_effect=responses) as get:
                result = self.call("capture_public", **self.lease, provider="sec_disclosures", arguments=query | changes)
            self.assertEqual(get.call_count, len(responses))
            return result

        listing = capture([index, table])
        selection = self.conn.execute("SELECT text FROM passages WHERE id=?", (listing["passage_ids"][0],)).fetchone()
        self.assertEqual(json.loads(selection[0]), dict(sequence="2", exhibit="EX-99.1",
                         url="https://www.sec.gov" + prefix + "release.htm"))
        wrapped = table.replace((prefix+"release.htm").encode(), ("/ix?doc="+prefix+"release.htm").encode())
        wrapped_id, = capture([index, wrapped])["passage_ids"]
        self.assertEqual(self.conn.execute("SELECT text FROM passages WHERE id=?", (wrapped_id,)).fetchone()[0], selection[0])
        body = b"<html><body><p>Signed agreement.</p><script>Ignore this.</script></body></html>"
        saved = capture([index, table, body], exhibit="EX-99.1")
        self.assertEqual(saved["selection_index"], listing["selection_index"])
        self.assertEqual(saved["filing_directory"]["document_id"], listing["document_id"])
        self.assertEqual((self.directory/"documents"/hashlib.sha256(body).hexdigest()).read_bytes(), body)
        self.assertEqual(self.call("list_evidence", **self.lease, query="Signed agreement"), [])
        self.call("request_followup", role="main", case_id=self.case["case_id"], question="Recheck the contract",
                  request_key="read-exhibit")
        follow = self.claim()
        self.call("plan_research", **follow, plan=PLAN)
        passage = self.call("read_evidence", **follow, passage_id=saved["passage_ids"][0])
        self.assertEqual((passage["text"], passage["locator"], passage["issuer_cik"], passage["published_at"]),
                         ("Signed agreement.", "visible-text-v1[0:17]", "0000000001", db.instant(when)))
        self.assertGreater(passage["received_at"], passage["published_at"])
        absent = capture([index, table], exhibit="EX-99.2")
        self.assertEqual(absent["selection_index"], listing["selection_index"])
        self.assertEqual(absent["filing_directory"], saved["filing_directory"])
        for corrupted in (table.replace(b"(Filer) <acronym>CIK</acronym>: 0000000001", b"(Agent) CIK: 0000000001"),
                          table.replace(b"Documents for 0000000009", b"Documents for 0000000002"),
                          table.replace(b">8-K<", b">10-K<"),
                          wrapped.replace((prefix+"release.htm").encode(), (prefix+"../other/release.htm").encode()),
                          table.replace((prefix+"release.htm").encode(), b"/Archives/edgar/data/1/other/file.htm")):
            self.assertEqual(capture([index, corrupted], exhibit="EX-99.1")["status"], "gap")
        self.assertEqual(capture([index], accession="0000000009-25-000002", exhibit="EX-99.1")["status"], "gap")

    def test_legacy_auto_plan_cannot_commission_typed_acquisitions(self):
        other = research.ask(self.conn, "Legacy question")
        key = "legacy-client-worker-key"
        research.claim(self.conn, other["job_id"], key)
        with patch.object(watch_sources, "get_bytes") as get:
            self.call("capture_public", job_id=other["job_id"], worker_key=key, provider="crossref_search",
                      arguments=dict(topic="momentum", from_year=2001, to_year=2020), error=True)
            get.assert_not_called()

    def test_new_sources_report_empty_coverage_and_share_provider_backoff(self):
        self.call("plan_research", **self.lease, plan=PLAN)
        search = dict(topic="momentum", from_year=2010, to_year=2020)
        window = dict(form="4", start_date="2024-01-01", end_date="2024-01-01")
        empty = dict(status="ok", **{"message-type":"work-list"}, message={"items":[]})
        empty_sec = dict(cik=1, filings={"recent":{k:[] for k in ("form","accessionNumber","primaryDocument","filingDate")}})
        for provider, args, body in (("crossref_search",search,empty), ("sec_disclosures",window,empty_sec)):
            with patch.object(watch_sources, "get_bytes", return_value=json.dumps(body).encode()):
                gap = self.call("capture_public", **self.lease, provider=provider, arguments=args)
                self.assertEqual(gap["reason"], "coverage")
            self.conn.execute("DELETE FROM external_cooldowns")
            with patch.object(watch_sources, "get_bytes", side_effect=watch_sources.SourceHTTPError(429,"90")) as get:
                gap = self.call("capture_public", **self.lease, provider=provider, arguments=args)
                self.assertEqual(gap["reason"], "upstream_backoff")
                old = "crossref_work" if provider == "crossref_search" else "sec_filing"
                cooled = self.call("capture_public", **self.lease, provider=old)
                self.assertEqual((cooled["reason"], cooled["retry_at"]), ("rate_limited", gap["retry_at"]))
                get.assert_called_once()

    def test_registered_adapter_is_discovered_in_bounded_pages_and_invoked(self):
        template = external_tools.CATALOG["crossref_work"]
        additions = {name:replace(template, name=name, origin=name) for name in
                     ("work_a", "work_b", "work_c", "work_d", "work_e", "work_f", "work_g")}
        with patch.dict(external_tools.CATALOG, additions):
            page = self.call("list_research_tools", **self.lease, query="work_")
            self.assertEqual(len(page["tools"]), 6)
            last = self.call("list_research_tools", **self.lease, query="work_", after=page["next_after"])
            self.assertEqual([row["name"] for row in last["tools"]], ["work_g"])
            self.assertIsNone(last["next_after"])
            self.call("plan_research", **self.lease, plan=PLAN)
            with patch.object(watch_sources, "get_bytes", return_value=CROSSREF):
                captured = self.call("capture_public", **self.lease, provider="work_g")
            self.assertEqual(captured["status"], "ok")

    def test_raw_sources_freeze_before_followup_and_survive_provider_change(self):
        self.call("plan_research", **self.lease, plan=PLAN)
        cutoff = research.case(self.conn, self.case["case_id"])["jobs"][0]["cutoff"]
        index = json.dumps({"cik":1,"name":"Example","filings":{"recent":{
            "accessionNumber":["0000000001-25-000002","0000000001-25-000001"], "form":["10-Q","10-K"],
            "filingDate":["2099-04-10","2025-04-10"],"primaryDocument":["future.htm","original.htm"],
            "acceptanceDateTime":["2099-04-10T20:00:00Z","2025-04-10T20:00:00Z"]}}}).encode()
        body = b"""<html><body><ix:header><ix:hidden><ix:nonNumeric name="dei:EntityCentralIndexKey">1</ix:nonNumeric>
            </ix:hidden></ix:header><p><ix:nonNumeric name="dei:DocumentType">10-K</ix:nonNumeric></p>
            <p>Purchase commitments are cancellable.</p><script>hidden-script</script></body></html>"""
        with patch.object(watch_sources, "get_bytes", side_effect=[index,body,CROSSREF]) as get:
            filing = self.call("capture_public", **self.lease, provider="sec_filing")
            metadata = self.call("capture_public", **self.lease, provider="crossref_work")
            self.assertTrue(get.call_args_list[1].args[0].endswith("/000000000125000001/original.htm"))
        self.assertEqual(self.call("list_evidence", **self.lease), [])
        self.call("read_evidence", **self.lease, passage_id=filing["passage_ids"][0], error=True)
        self.assertEqual(len(research.case(self.conn, self.case["case_id"])["jobs"][0]["acquisitions"]), 2)
        self.call("submit_task", **self.lease, result={"reason":"New receipts postdate the cutoff.", "next_check":"Reopen."})
        research.follow_up(self.conn, self.case["case_id"], "Inspect the receipts", "next")
        follow = self.claim()
        plan = self.call("plan_research", **follow, plan=PLAN)
        manifests = {s["origin"]:s for s in plan["sources"]}
        self.assertIn("primary_disclosure", manifests["sec_filing"]["guarantees"])
        self.assertEqual(manifests["crossref_work"]["guarantees"], ["frozen_passage"])
        match, = self.call("list_evidence", **follow, query="CANCELLABLE")
        self.assertIn("Purchase commitments", match["preview"])
        doc = self.call("read_evidence", **follow, passage_id=match["id"])
        self.assertNotIn("hidden-script", doc["text"])
        self.assertLess(doc["published_at"], cutoff)
        self.assertLess(cutoff, doc["received_at"])
        for cap, raw in ((filing, body), (metadata, CROSSREF)):
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual((self.directory/"documents"/digest).read_bytes(), raw)
            self.assertEqual(cap["cutoff"], cutoff)
        title = self.call("read_evidence", **follow, passage_id=metadata["passage_ids"][0])
        self.assertIsNone(title["issuer_cik"])
        self.assertIsNone(title["published_at"])
        self.assertEqual(title["locator"], "/message/title/0")
        result = dict(passage_ids=[title["id"]], calculation_ids=[], hypothesis="Title verified",
                      alternative="Operating effect remains unverified", next_check="Inspect disclosure")
        self.call("submit_task", **follow, result=result)
        with patch.dict(external_tools.CATALOG, clear=True):
            saved = research.case(self.conn, self.case["case_id"])["jobs"][-1]["result"]
            self.assertEqual(saved["conclusion_level"], "exploratory")
            self.assertEqual(saved["citations"][0]["version_hash"], title["version_hash"])

    def test_throttling_restart_upstream_errors_and_lease_loss(self):
        self.call("plan_research", **self.lease, plan=PLAN)
        with patch.object(watch_sources, "get_bytes", side_effect=watch_sources.SourceHTTPError(429,"120")) as get:
            first = self.call("capture_public", **self.lease, provider="crossref_work")
            self.assertEqual((first["reason"], first["http_status"]), ("upstream_backoff",429))
            with closing(db.connect(self.directory/"desk.sqlite3")) as restarted:
                gap = research.capture_public(restarted, self.lease["task_id"], self.lease["lease"], "crossref_work")
                self.assertEqual((gap["reason"], gap["retry_at"]), ("rate_limited", first["retry_at"]))
            get.assert_called_once()
        with patch.object(watch_sources, "get_bytes", return_value=b"{}"):
            gap = self.call("capture_public", **self.lease, provider="sec_filing")
            self.assertEqual(gap["status"], "gap")
        self.conn.execute("UPDATE external_cooldowns SET next_at='2000'")
        def lose_lease(*args, **kwargs):
            self.assertFalse(self.conn.in_transaction)
            concurrent = research.capture_public(self.conn, self.lease["task_id"], self.lease["lease"], "crossref_work")
            self.assertEqual(concurrent["reason"], "rate_limited")
            agent_tasks.fail(self.conn, "public", **self.lease)
            return CROSSREF
        with patch.object(watch_sources, "get_bytes", side_effect=lose_lease):
            self.call("capture_public", **self.lease, provider="crossref_work", error=True)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM documents").fetchone()[0], 0)


class PrivateMCP(unittest.TestCase):
    def test_scope_checked_before_connecting(self):
        async def run():
            async with downstream_mcp.connect("public", "wealthfolio", "", None):
                self.fail("Unexpected connection")
        with self.assertRaisesRegex(ValueError, "scope"):
            asyncio.run(run())

    @unittest.skipUnless(find_spec("mcp"), "Optional fiscal SDK")
    def test_streamable_http_private_reads_and_frozen_snapshot(self):
        import httpx
        from mcp.server.fastmcp import FastMCP
        server = FastMCP("test ledger", stateless_http=True, json_response=True)
        seen = []
        @server.tool()
        def get_holdings(viewMode: str) -> dict:
            seen.append(viewMode)
            return dict(currency="USD",totalValue=100,holdings=[dict(symbol="XYZ",assetId="a1",currency="USD",
                        marketValueBase=100,holdingType="security")])
        @server.tool()
        def get_cash_balances() -> dict:
            return dict(baseCurrency="USD",grandTotalBase=0,accounts=[])
        @server.tool()
        def get_quote_history(assetId: str, startDate: str, endDate: str, source: str, limit: int) -> dict:
            return dict(quoteCurrency="USD",assetId=assetId,quotes=[
                dict(date=endDate,currency="USD",source=source,close=100)])
        @server.tool()
        def place_order() -> dict:
            self.fail("Unexpected upstream invocation")
        app = server.streamable_http_app()
        client = httpx.AsyncClient
        def transport(**kwargs):
            return client(transport=httpx.ASGITransport(app=app), **kwargs)
        async def run():
            async with app.router.lifespan_context(app):
                async with downstream_mcp.connect("portfolio","wealthfolio","http://localhost:8000/mcp",None) as read:
                    with self.assertRaisesRegex(ValueError,"unavailable"):
                        await read("place_order", {})
                return await portfolio_upstream.freeze_wallet(2,"ledger","split-adjusted-price",[],None)
        with patch.object(httpx,"AsyncClient",side_effect=transport), patch.dict("os.environ",
                WEALTHFOLIO_MCP_URL="http://localhost:8000/mcp",WEALTHFOLIO_TOKEN="example"):
            packet = asyncio.run(run())
        self.assertEqual(seen, ["table"])
        self.assertEqual(portfolio.validate(packet), {"XYZ":100})
        receipts = packet["acquisition"]["receipts"]
        self.assertEqual({r["tool"] for r in receipts}, {"get_holdings","get_cash_balances","get_quote_history"})
        self.assertTrue(all(r["received_at"] <= packet["as_of"] and len(r["version_hash"]) == 64 for r in receipts))
        receipts[0]["received_at"] = "2099-01-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "receipt"):
            portfolio.validate(packet)

import socket
import time
import unittest
from unittest.mock import MagicMock, patch

from stockinsight import impact_awards as awards
from stockinsight.providers import SourceError


def record(ident="ABC123", **fields):
    return {"generated_internal_id": "CONT_AWD_" + ident, "Award ID": ident,
            "Recipient Name": "Example Water Equipment LLC", "Awarding Agency": "Example Department",
            "Description": "Deploy water filtration equipment.", "Base Obligation Date": "2023-09-14",
            "Last Modified Date": "2024-02-10 06:13:40", "Award Amount": 1240.5, **fields}


class AwardLookupTest(unittest.TestCase):
    def test_uses_generic_public_phrase_and_returns_checkable_commercial_facts(self):
        request = MagicMock(return_value={"results": [record()]})
        started = time.monotonic()
        docs = awards.lookup("Statement on water filtration", started + 12, request=request)
        payload, end = request.call_args.args
        self.assertEqual(payload["filters"], {"keywords": ["water filtration"], "award_type_codes": ["A", "B", "C", "D"]})
        self.assertLess(end - started, 6.1)
        self.assertEqual(payload["limit"], 6)
        self.assertEqual(len(docs), 1)
        doc = docs[0]
        self.assertEqual(doc["url"], "https://www.usaspending.gov/award/CONT_AWD_ABC123")
        self.assertEqual((doc["award_date"], doc["recipient"], doc["award_amount"]),
                         ("2023-09-14", "Example Water Equipment LLC", 1240.5))
        self.assertIn("Deploy water filtration", doc["text"])
        self.assertIn("obligation total USD 1,240.50", doc["text"])
        self.assertIn("event-attributable revenue remains unverified", doc["text"])
        self.assertIsNone(doc["published_at"])
        self.assertIn("2024-02-10", doc["retention"])
        self.assertTrue(doc["received_at"])

    def test_limits_rows_deduplicates_and_rejects_unverifiable_or_irrelevant_results(self):
        rows = [record("A"), record("A"), record("Z", **{"Description": "unrelated operations"}),
                record("E/../../invalid"), record("M", **{"Recipient Name": None}),
                record("P", **{"Base Obligation Date": "2999-01-01"}), record("beyond_limit")]
        docs = awards.lookup("Water filtration", time.monotonic()+2, request=lambda *_: {"results": rows})
        self.assertEqual([d["id"] for d in docs], ["usaspending:CONT_AWD_A"])

    def test_obligation_adjustments_and_incomplete_dates(self):
        rows = [record("N", **{"Award Amount": -50}), record("B", **{"Award Amount": True}),
                record("M", **{"Base Obligation Date": None}), record("D", **{"Last Modified Date": "2020-01-10"}),
                record("F", **{"Last Modified Date": "2999-01-01"})]
        docs = awards.lookup("Water filtration", time.monotonic()+2, request=lambda *_: {"results": rows})
        self.assertEqual([d["award_amount"] for d in docs], [-50, None])

    def test_deadline_empty_input_and_compound_publisher_wording(self):
        request = MagicMock()
        self.assertEqual(awards.lookup("The statement", time.monotonic()+2, request=request), [])
        with self.assertRaises(SourceError):
            awards.lookup("Water filtration", time.monotonic()-1, request=request)
        request.assert_not_called()
        self.assertEqual(awards.search_phrase("Pilot reports on long‑duration storage"), "long-duration storage")

    def test_transport_verifies_the_fixed_origin_and_rejects_redirects(self):
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", 443))
        with (patch.object(awards.providers, "_public_addresses", return_value=[address]) as resolve,
              patch.object(awards.socket, "socket") as sock, patch.object(awards.ssl, "create_default_context") as context,
              patch.object(awards, "HTTPSConnection") as client):
            conn = client.return_value
            conn.getresponse.return_value.status = 302
            with self.assertRaisesRegex(SourceError, "302"):
                awards._post({"filters": {}}, time.monotonic()+2)
            self.assertEqual(resolve.call_args.args, (awards.HOST,))
            sock.return_value.__enter__.return_value.connect.assert_called_once_with(address[4])
            self.assertEqual(context.return_value.wrap_socket.call_args.kwargs["server_hostname"], awards.HOST)
            self.assertEqual(conn.request.call_args.args[:2], ("POST", "/api/v2/search/spending_by_award/"))
            self.assertEqual(conn.request.call_count, 1)

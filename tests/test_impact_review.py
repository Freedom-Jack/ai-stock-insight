import unittest

from stockinsight import impact_listings, impact_research
from stockinsight.impact_review import annotate


class IssuerEvidenceTests(unittest.TestCase):
    def test_current_exchange_directory_keeps_listing_and_issuer_identity_distinct(self):
        directory = (
            "Nasdaq Traded|Symbol|Security Name|Listing Exchange|ETF|Test Issue\n"
            "Y|TX|Example Technology N.V. - Common Stock|Q|N|N\n"
            "Y|QT|Quantum Corporation Common Stock|N|N|N\n"
            "Y|FND|Sector ETF Common Stock|Q|Y|N\nFile Creation Time: example|||||\n"
        )
        rows, cached = impact_listings.load(lambda *a, **k: (200, {}, directory.encode()), 1)
        self.assertFalse(cached)
        self.assertEqual([r["ticker"] for r in rows], ["TX", "QT"])
        seed = dict(id="release", title="Quantum standards", text="")
        evidence = dict(id="notice", title="Adoption report", text="Example Technology manufactures devices.")
        found = impact_research._identity([seed, evidence], rows, set())
        self.assertEqual([(c["ticker"], c["cik"], c["first_seen_in"]) for c in found], [("TX", None, "linked evidence")])
        seed["text"] = "Quantum Corporation announced a pilot."
        self.assertEqual(impact_research._identity([seed], rows, set())[0]["listing_key"], "XNYS:QT")

    def test_unrelated_issuer_amount_and_conditional_product(self):
        candidate = dict(name="Example Robotics Inc.", cik="0000000123", source_ids=["advisory"])
        advisory = dict(id="advisory", title="Sector update",
                        text="Example Robotics could supply the testing equipment. Another issuer booked $5 million of orders.",
                        url="https://example.org/advisory")
        annotate([candidate], [advisory])
        checks = candidate["evidence_checks"]
        self.assertEqual(["operating detail"], [c["kind"] for c in checks])
        self.assertTrue(checks[0]["qualified"])
        self.assertNotIn("$5", checks[0]["passage"])
        self.assertIn("next disclosure", candidate["next_check"])

    def test_named_figure_is_only_a_followup_for_attribution(self):
        candidate = dict(name="Example Robotics", cik="123", source_ids=["filing", "letter"])
        filing = dict(id="filing", title="Company update", text="Example Robotics reported $42 million in total revenue.",
                      url="https://example.org/filing")
        letter = dict(id="letter", title="Example Robotics", text="", url="https://example.org/letter")
        annotate([candidate], [filing, letter])
        self.assertEqual(["financial figure", "name only"], [c["kind"] for c in candidate["evidence_checks"]])
        self.assertIn("attributable", candidate["next_check"])

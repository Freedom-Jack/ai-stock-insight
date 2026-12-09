"""Cross-industry controls for lexical drift in multi-hop research."""

import unittest

from stockinsight import impact_research as research


STAMP = "2026-01-01T12:00:00Z"


def doc(key, title, text="", **extra):
    return dict(id=key, title=title, text=text, received_at=STAMP, url="https://example.org/" + key) | extra


class ResearchLinksTest(unittest.TestCase):
    def test_shared_corporate_language_cannot_bridge_unrelated_issuers(self):
        seed = doc("rule", "Estuary dredging permit", "The coastal survey published an estuary dredging permit.")
        authority = doc("authority", "Estuary dredging permit", "Estuary dredging operations require ceramic bearings. "
                        "The agency will work with government leaders on technology for regulated infrastructure.")
        manufacturer = doc("manufacturer", "Seabed pump maintenance",
                           "Coastal Mechanics Inc. supplies ceramic bearings for seabed pumps.")
        issuer = doc("industry", "Expanding industrial capabilities", "Plateau Markets Inc. serves leaders across "
                     "regulated industries and government. Our infrastructure integrates technology in everyday work.")
        listing = [dict(ticker="COAS", cik="0000000042", name="Coastal Mechanics Inc."),
                   dict(ticker="PLAT", cik="0000000043", name="Plateau Markets Inc.")]
        r = research.explore(seed, [authority, manufacturer, issuer], cutoff=STAMP, directory=listing)
        self.assertEqual({c["ticker"] for c in r["candidates"]}, {"COAS"})
        self.assertEqual([(d["id"], d["parent"]) for d in r["findings"]],
                         [("authority", "rule"), ("manufacturer", "authority")])
        self.assertEqual(r["findings"][1]["link_anchor"], "ceramic bearings")

    def test_repeated_phrase_with_different_subjects_and_adapter_template(self):
        seed = doc("rule", "Recent advances in estuary dredging", "The coastal survey updates estuary dredging permits.")
        context = doc("study", "Recent advances in estuary dredging pilots",
                      "Estuary dredging permits may require a new sediment survey.")
        scope = "Recent advances in radar waveforms for aerospace navigation."
        old_award = doc("usaspending:old", "Federal contract to a laboratory",
                        "Reported scope: " + scope + " Award obligations document a historical commitment.",
                        source="api.usaspending.gov")
        modern = doc("usaspending:new", "Federal contract to another laboratory",
                     "Estuary dredging permits. Award obligations document a historical commitment.",
                     source="api.usaspending.gov", source_description="Recent advances in optical imaging for telescopes.")
        r = research.explore(seed, [context, old_award, modern], cutoff=STAMP)
        self.assertEqual([d["id"] for d in r["findings"]], ["study"])
        self.assertEqual(research._link_passages(old_award), ["", scope])

    def test_empty_bibliographic_leads_footers_and_copies_do_not_extend_paths(self):
        seed = doc("rule", "Estuary dredging permit")
        lead = doc("title", "Estuary dredging permit and zircon couplings")
        unrelated = doc("firm", "Zircon couplings", "An unrelated company manufactures zircon couplings.")
        article = doc("article", "Estuary dredging permit open", "Permits open on Monday. "
                      "The post Estuary dredging permit open appeared first on the Research Desk.")
        footer = doc("other", "Research Desk", "The Research Desk discusses a medical trial.")
        clone = dict(article, id="clone", url="https://other.example/clone")
        alias = dict(seed, id="alias", url=seed["url"] + "/?utm_source=other")
        r = research.explore(seed, [lead, unrelated, article, footer, clone, alias], cutoff=STAMP)
        ids = {d["id"] for d in r["findings"]}
        self.assertEqual(len(ids & {"article", "clone"}), 1)
        self.assertIn("title", ids)
        self.assertFalse(ids & {"firm", "other", "alias"})

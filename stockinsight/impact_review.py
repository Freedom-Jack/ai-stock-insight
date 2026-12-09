"""Attach inspectable issuer evidence to an event research lead."""

import re

from . import customer_filings


_PRODUCT = re.compile(
    r"\b(?:products?|services?|clients?|devices?|equipment|firmware|customers?|"
    r"suppl(?:y|ies|ied)|manufactur\w+|vessels?|operat(?:es|ed|ions))\b", re.I
)
_FINANCE = re.compile(r"\b(?:revenues?|sales|orders?|backlog|profits?|margins?|contracts?)\b", re.I)
_AMOUNT = re.compile(
    r"(?:[$€£]\s*\d|\b(?:USD|EUR|GBP)\s*\d|\d[\d,.]*\s*(?:%|percent\b|million\b|billion\b))",
    re.I,
)
_LIMIT = re.compile(
    r"\b(?:no extra charge|no additional|no longer|without|unlikely|uncertain\w*|"
    r"could|may|planned|roadmap|expects?|oversupply|subject to|instead|depends? on)\b", re.I
)
_NEXT = {
    "financial figure": "Check the named issuer's filing for the period, metric, and contribution attributable to this event.",
    "operating detail": "Check the named issuer's next disclosure for adoption, orders, pricing or costs tied to this activity.",
    "name only": "Find a dated issuer document linking its own product, customer or operations to the event.",
}


def annotate(candidates, evidence):
    """Check only sentences that name the resolved issuer. Labels describe wording, not causation."""
    documents = {doc["id"]: doc for doc in evidence}
    for candidate in candidates:
        checks = []
        identity = candidate["cik"] or candidate["listing_key"]
        directory = customer_filings.directory([dict(candidate, cik=identity)])
        for source_id in candidate["source_ids"]:
            doc = documents[source_id]
            parts = [doc["title"], *customer_filings._SENTENCE.split(doc["text"])]
            for part in dict.fromkeys(p.strip() for p in parts if p.strip()):
                if not any(identity in ids for _, _, _, ids in customer_filings._mentions(part, directory, None)):
                    continue
                if _FINANCE.search(part) and _AMOUNT.search(part):
                    kind = "financial figure"
                elif _PRODUCT.search(part):
                    kind = "operating detail"
                else:
                    kind = "name only"
                checks.append({"source_id": source_id, "kind": kind, "qualified": bool(_LIMIT.search(part)),
                               "passage": part[:600], "url": doc["url"]})
        # Lead with the most specific verifiable text. Keep at least one passage
        # per cited document ahead of additional mentions in that same document.
        checks.sort(key=lambda c: (tuple(_NEXT).index(c["kind"]), not c["qualified"]))
        first, extra, seen = [], [], set()
        for check in checks:
            (extra if check["source_id"] in seen else first).append(check)
            seen.add(check["source_id"])
        candidate["evidence_checks"] = (first + extra)[:6]
        candidate["next_check"] = _NEXT[checks[0]["kind"] if checks else "name only"]

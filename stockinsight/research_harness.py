"""Server-owned capabilities and conclusion limits for frozen public research."""

import re
from collections import Counter
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator
from . import external_tools, market_feeds, monitor_feeds, stress


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]
NoteAdapter = TypeAdapter(Note)
Claim = Literal["fact_check", "operating_mechanism", "event_study", "stock_selection", "market_timing", "stress_scenario"]


class Method(Strict):
    """A recipe is independent of the issuer, query authorization, evidence and results."""
    name: Note = Field(max_length=120)
    version: Note = Field(max_length=48)
    universe: Note
    data_requirements: Note
    benchmark: Note
    procedure: Note
    horizon: Note
    decision_rule: Note
    applicability: Note
    calculator: Literal["manual", "maturities.v1", "ownership.v1", "delayed_entry.v1"] = "manual"


class Plan(Strict):
    claim_type: Claim
    competing_explanation: Note
    falsifier: Note
    stress_inputs: stress.StressInputs | None = None
    method: Method | None = None

    @model_validator(mode="after")
    def check_scenario(self):
        if (self.claim_type == "stress_scenario") != (self.stress_inputs is not None):
            raise ValueError("Supply normalized stress assumptions only for a stress scenario.")
        if self.method:
            types = {"manual":set(REQUIRES)-{"stress_scenario"},"maturities.v1":{"operating_mechanism"},
                     "ownership.v1":{"event_study","fact_check"},"delayed_entry.v1":{"market_timing"}}
            if self.claim_type not in types[self.method.calculator]:
                raise ValueError("The calculator cannot establish this type of claim.")
        return self


class ScenarioReview(Strict):
    alternative: Note
    next_check: Note


class Sample(Strict):
    eligible: int = Field(gt=0)
    observed: int = Field(ge=0)
    denominator_passage_id: str


class Assessment(Strict):
    alternative: str = Field(max_length=3000)
    next_check: str = Field(max_length=3000)
    sample: Sample | None = None
    rival_status: Literal["unresolved","supported","weakened"] = "unresolved"
    rival_passage_ids: list[str] = Field(default_factory=list,max_length=32)
    conclusion_level: Literal["exploratory", "candidate"] | None = None
    study_id: str | None = Field(default=None,min_length=1,max_length=80,
        description="Required for a completed run. Copy submission_fields from run_study.")
    method_gap: Note | None = Field(default=None,description="Only when the calculator could not run.")


class Finding(Assessment):
    passage_ids: list[str] = Field(min_length=1, max_length=32)
    calculation_ids: list[str] = Field(max_length=16)
    hypothesis: str = Field(max_length=3000)


class FactCheck(Strict):
    verdict: Literal["supported", "interpretation", "contradicted", "insufficient"]
    passage_id: Note
    quote: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1500)]
    statement: Note | None = None

    @model_validator(mode="after")
    def distinguish_source_from_judgment(self):
        if self.verdict == "supported":
            if self.statement is not None and self.statement != self.quote:
                raise ValueError("For supported facts submit the exact quote. Use interpretation for a paraphrase.")
        elif self.statement is None:
            raise ValueError("Supply the statement being interpreted or challenged.")
        return self

    def matches(self, text):
        # A substring of a word or number can change its meaning (e.g. 30 inside 130).
        first, last = self.quote[0], self.quote[-1]
        left = r"(?<![A-Za-z0-9_])" if first.isascii() and first.isalnum() else ""
        right = r"(?![A-Za-z0-9_])" if last.isascii() and last.isalnum() else ""
        if first.isdecimal():
            left += r"(?<!\d[.,])"
        elif re.match(r"\.\d", self.quote):
            left += r"(?<!\d)"
        if last.isdecimal():
            right += r"(?![.,]\d)"
        pattern = left + re.escape(self.quote) + right
        # Consume any omitted sign, including accounting parentheses, with its
        # amount so that a later, genuinely unsigned occurrence can still match.
        currency = r"(?:US)?[$£€¥￥]"
        if re.match(rf"(?:{currency}\s*)?\.?\d", self.quote):
            prefix = rf"([+−(（-]\s*(?:{currency}\s*)?)?"
            return any(not m[1] for m in re.finditer(prefix + pattern, text))
        return re.search(pattern, text) is not None


class FactReview(Assessment):
    checks: list[FactCheck] = Field(min_length=1, max_length=32)
    calculation_ids: list[str] = Field(default_factory=list, max_length=16)
    passage_ids: list[str] = Field(default_factory=list, max_length=32,
        description="Only copy this field from run_study. Other citations come from checks.")

    def finding(self):
        if self.passage_ids and not self.study_id:
            raise ValueError("Use a check for each cited passage outside a study receipt.")
        if len(set(self.passage_ids)) != len(self.passage_ids):
            raise ValueError("Duplicate research reference.")
        # The timeline and digests show this summary. Never repeat a disputed claim as fact.
        labels = {"supported":"已核原文", "contradicted":"与原文冲突", "insufficient":"证据不足", "interpretation":"助手解读"}
        counts = Counter(check.verdict for check in self.checks)
        summary = "，".join(f"{name} {counts[key]} 条" for key, name in labels.items() if counts[key]) + "。"
        fields = self.model_dump(exclude={"checks", "passage_ids"})
        if counts["supported"]:
            summary += "首条摘录：" + next(check.quote for check in self.checks if check.verdict == "supported")
        else:
            fields["conclusion_level"] = "exploratory"
        refs = dict.fromkeys(self.passage_ids + [check.passage_id for check in self.checks])
        return Finding(**fields, passage_ids=list(refs), hypothesis=summary)

    def cited_checks(self, passages):
        texts = {p["id"]: p["text"] for p in passages}
        rows = []
        for check in self.checks:
            if not check.matches(texts[check.passage_id]):
                raise ValueError("Quote a verbatim extract of the cited frozen passage with complete words and numbers.")
            rows.append(check.model_dump() | {"statement": check.statement or check.quote})
        return rows


class Gap(Strict):
    reason: Note
    next_check: Note


class ContinueWithEvidence(Strict):
    advance: Literal["captured_evidence"]


REQUIRES = {
    "stress_scenario": {"deterministic_scenario"},
    "fact_check": {"frozen_passage"},
    "operating_mechanism": {"primary_disclosure"},
    "event_study": {"timestamped_event", "benchmark_returns", "actionable_prices"},
    "stock_selection": {"historical_universe", "delisted_returns", "as_reported_financials",
                       "benchmark_returns", "actionable_prices", "costs", "out_of_sample"},
    "market_timing": {"actionable_prices", "benchmark_returns", "costs", "out_of_sample"},
}
RETURN_CLAIMS = {"event_study", "stock_selection", "market_timing"}


def capability(origin):
    """Describe the representation actually archived by our adapter, including its blind spots."""
    external = external_tools.source_manifest(origin)
    if external:
        return external
    provides = {"frozen_passage"}
    coverage = "Public passage or publisher excerpt"
    latency = "Publisher and polling dependent"
    source = monitor_feeds.SOURCES.get(origin)
    if not source:
        source = {s.id:s for s in (market_feeds.ALPACA,market_feeds.FINNHUB,market_feeds.MERGERS)}.get(origin)
    if origin.startswith("finnhub_company:"):
        source = market_feeds.company(origin.split(":",1)[1])
    if origin.startswith("sec:") and origin[4:].isascii() and origin[4:].isdigit() and len(origin)==14:
        source = monitor_feeds.source_for_issuer(origin[4:])
    if source:
        coverage = {"edgar":"Latest filtered market filing index, up to 100 entries per poll",
                    "regulation":"BIS and USTR published documents, date precision",
                    "filing":"Recent filings for one verified CIK","issuer":"Watched issuer announcement",
                    "halt":"Nasdaq halt/resumption notices","calendar":"Agency schedule",
                    "macro":"Official agency releases","news":"Publisher feed excerpts"}[source.kind]
        if source.kind!="news":
            provides.add("primary_disclosure")
        if source.kind=="regulation" and source.format=="rss":
            coverage = "White House RSS publication excerpts with posting times. Not the full legal text or effective date."
    elif origin=="us_session_prices":
        coverage = "Overnight US closing samples, split adjusted, no dividends. No execution or intraday inference."
        latency = "Observed the next day, after market close."
    elif origin=="sec_nport":
        coverage = "SEC N-PORT. A dated fund or series portfolio, not current holdings or personal exposure."
        latency = "Public filing after the reporting date. Check index and local receipt separately."
        provides.add("primary_disclosure")
    elif origin=="fund_index":
        coverage = "SEC fund index. Confirms filing references only, not terms, holdings or effective dates."
    elif origin=="companyfacts":
        coverage = "SEC Company Facts. Same filing, reporting periods and currency, restricted to one XBRL tag per comparison."
        latency = "After local receipt of the structured data. Only form, event and period dates are attributed to the filing."
        provides.add("primary_disclosure")
    elif origin=="sec_inline":
        coverage = "Direct SEC filing. Only the cited undimensioned values or cover identifiers were extracted."
        latency = "Local receipt and extraction can follow filing acceptance."
        provides.add("primary_disclosure")
    elif origin=="issuer_pdf":
        coverage = "Manually checked issuer copy, physical PDF pages. SEC acceptance establishes the filing time only."
        latency = "Later local import. Check document identity, layout, units and publication separately."
    elif origin=="earnings_panel":
        coverage = "Operator-checked dated EPS excerpts, SEC 8-K 2.02 acceptances and a daily market archive projection."
        latency = "Reconstructed later. The study cannot establish point-in-time receipt, fills or an independent holdout."
    elif origin in {"issuer_news", "nvda_events", "anthropic_ir", "amd_ir_news"}:
        # Previously collected primary passages keep their provenance after a feed is retired.
        coverage = "Archived issuer announcement"
        provides.add("primary_disclosure")
    return dict(origin=origin, coverage=coverage, latency=latency, guarantees=sorted(provides),
                poll_interval_seconds=source.interval if source else None,
                includes_delisted_universe=False, restatement_point_in_time=False)


def assess(claim, sources):
    supplied = {g for s in sources for g in s["guarantees"]}
    missing = sorted(REQUIRES[claim] - supplied)
    ceiling = "scenario_only" if claim == "stress_scenario" else "candidate"
    return dict(required=sorted(REQUIRES[claim]), missing=missing, ceiling="exploratory" if missing else ceiling)


def audit(plan, result, passages):
    cited = {p["origin"] for p in passages}
    sources = [s for s in plan.get("sources",[]) if s["origin"] in cited]
    claim = plan["claim_type"]
    assessment = (dict(required=[], missing=["preregistered_method"], ceiling="exploratory")
                  if plan.get("legacy") else assess(claim, sources))
    sample = result.sample
    if sample and (sample.observed > sample.eligible or sample.denominator_passage_id not in result.passage_ids):
        raise ValueError("Sample needs a cited denominator and observed <= eligible.")
    if not set(result.rival_passage_ids).issubset(result.passage_ids) or (
        result.rival_status != "unresolved" and not result.rival_passage_ids
    ):
        raise ValueError("A finding about the rival explanation needs its own read and cited evidence.")
    if not plan.get("legacy") and (not result.alternative.strip() or not result.next_check.strip()):
        raise ValueError("Address the competing explanation and record the next falsification check.")
    if claim in RETURN_CLAIMS and not sample:
        assessment["missing"].append("cited_sample_denominator")
        assessment["ceiling"] = "exploratory"
    if result.method_gap:
        assessment["missing"].append("required_method_inputs")
        assessment["ceiling"] = "exploratory"
    if result.conclusion_level == "candidate" and assessment["ceiling"] != "candidate":
        raise ValueError("Requested conclusion exceeds the frozen evidence ceiling.")
    return dict(**assessment, level=result.conclusion_level or assessment["ceiling"], cutoff=plan["cutoff"],
                claim_type=claim, sources=sources, sample=sample.model_dump() if sample else None,
                rival_status=result.rival_status, rival_passage_ids=result.rival_passage_ids,
                return_signal_validated=False)

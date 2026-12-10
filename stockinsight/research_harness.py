"""Server-owned capabilities and conclusion limits for frozen public research."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator
from . import external_tools, market_feeds, monitor_feeds, stress


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]
NoteAdapter = TypeAdapter(Note)
Claim = Literal["fact_check", "operating_mechanism", "event_study", "stock_selection", "market_timing", "stress_scenario"]


class Plan(Strict):
    claim_type: Claim
    competing_explanation: Note
    falsifier: Note
    stress_inputs: stress.StressInputs | None = None

    @model_validator(mode="after")
    def check_scenario(self):
        if (self.claim_type == "stress_scenario") != (self.stress_inputs is not None):
            raise ValueError("Supply normalized stress assumptions only for a stress scenario.")
        return self


class ScenarioReview(Strict):
    alternative: Note
    next_check: Note


class Sample(Strict):
    eligible: int = Field(gt=0)
    observed: int = Field(ge=0)
    denominator_passage_id: str


class Finding(Strict):
    passage_ids: list[str] = Field(min_length=1, max_length=16)
    calculation_ids: list[str] = Field(max_length=16)
    hypothesis: str = Field(max_length=3000)
    alternative: str = Field(max_length=3000)
    next_check: str = Field(max_length=3000)
    sample: Sample | None = None
    rival_status: Literal["unresolved","supported","weakened"] = "unresolved"
    rival_passage_ids: list[str] = Field(default_factory=list,max_length=16)
    conclusion_level: Literal["exploratory", "candidate"] | None = None


class Gap(Strict):
    reason: Note
    next_check: Note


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
    elif origin in {"fed_calendar", "issuer_news", "nvda_events", "anthropic_ir", "amd_ir_news"}:
        # Previously collected primary passages keep their provenance after a feed is retired.
        coverage = "Archived FOMC schedule" if origin == "fed_calendar" else "Archived issuer announcement"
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
    if result.conclusion_level == "candidate" and assessment["ceiling"] != "candidate":
        raise ValueError("Requested conclusion exceeds the frozen evidence ceiling.")
    return dict(**assessment, level=result.conclusion_level or assessment["ceiling"], cutoff=plan["cutoff"],
                claim_type=claim, sources=sources, sample=sample.model_dump() if sample else None,
                rival_status=result.rival_status, rival_passage_ids=result.rival_passage_ids,
                return_signal_validated=False)

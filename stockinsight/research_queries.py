"""Local argument contracts for reviewed public acquisitions."""

from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationInfo, model_validator


# Workers can explore related mechanisms without transmitting text from their context.
TOPICS = ("insider trading", "post earnings announcement drift", "momentum", "downside correlation",
          "asset pricing anomalies", "supply chain risk", "political risk", "ETF holdings",
          "earnings guidance", "option implied volatility", "leveraged ETFs")


def _keyword(value):
    if not all(word.isalnum() for word in value.replace("-", " ").split(" ")):
        raise ValueError("Public keywords must contain words separated by single spaces or hyphens.")
    return value


Keyword = Annotated[str, Field(min_length=2, max_length=64,
                    description="Unicode letters and numbers, with a single space or hyphen between words."),
                    AfterValidator(_keyword)]
Keywords = Annotated[list[Keyword], Field(max_length=8)]
keywords = TypeAdapter(Keywords)


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @classmethod
    def schema_for(cls, job):
        return cls.model_json_schema()


class Literature(Query):
    topic: str
    focus: Literal["general", "replication", "meta-analysis"] = "general"
    from_year: int = Field(ge=1500)
    to_year: int = Field(ge=1500)

    @classmethod
    def topics(cls, job):
        return list(dict.fromkeys((*TOPICS, *job.get("public_keywords", ()))))

    @classmethod
    def schema_for(cls, job):
        schema = cls.model_json_schema()
        schema["properties"]["topic"]["enum"] = cls.topics(job)
        for field in ("from_year", "to_year"):
            schema["properties"][field]["maximum"] = int(job["cutoff"][:4])
        return schema

    @model_validator(mode="after")
    def within_scope(self, info: ValidationInfo):
        job = info.context
        if self.topic not in self.topics(job) or not self.from_year <= self.to_year <= int(job["cutoff"][:4]):
            raise ValueError("Select a disclosed topic and ordered publication years within cutoff.")
        return self


Day = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
Exhibit = Annotated[str, StringConstraints(pattern=r"^EX-99\.[0-9]{1,3}$")]


class Disclosures(Query):
    """Up to 31 inclusive UTC acceptance dates through cutoff. Includes amendments."""

    form: Literal["4", "8-K"]
    start_date: Day
    end_date: Day
    ownership_position: int | None = Field(default=None, ge=1, le=20,
        description="For Form 4 only, also capture this one-based XML filing, newest acceptance first.")
    accession: Annotated[str, StringConstraints(pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")] | None = Field(
        default=None, description="For an 8-K in the returned window, list its eligible HTML EX-99 exhibits.")
    exhibit: Exhibit | None = Field(default=None, description="With accession, capture this listed HTML exhibit.")

    @model_validator(mode="after")
    def within_scope(self, info: ValidationInfo):
        days = (date.fromisoformat(self.end_date) - date.fromisoformat(self.start_date)).days
        if not 0 <= days < 31 or self.end_date > info.context["cutoff"][:10]:
            raise ValueError("Choose at most 31 ordered UTC dates through cutoff.")
        if self.ownership_position is not None and self.form != "4":
            raise ValueError("Only Form 4 has an ownership XML position.")
        if (self.accession is not None and self.form != "8-K") or (self.exhibit is not None and self.accession is None):
            raise ValueError("Select an 8-K accession from this window before requesting an exhibit.")
        return self

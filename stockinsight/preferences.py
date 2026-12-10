"""Editable triage policy and the replaceable personal-note store."""

from typing import Protocol
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .agent_tasks import encoded
from .db import now, write


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    topics: list[str] = Field(default_factory=lambda: ["AI", "semiconductors", "compute infrastructure", "policy"],max_length=64)
    regions: list[str] = Field(default_factory=lambda: ["US", "GLOBAL"], max_length=32)
    risks: list[str] = Field(default_factory=list, max_length=32)
    digest_interval_minutes: int | None = Field(default=None, ge=1, le=10080)
    muted_categories: list[str] = Field(default_factory=list,max_length=64)
    priority_symbols: list[str] = Field(default_factory=list,max_length=128)
    tier_overrides: dict[str,int] = Field(default_factory=dict,max_length=64)

    @field_validator("regions", "risks")
    @classmethod
    def scope_terms(cls, values):
        terms = [s.strip() for s in values]
        if any(not term or len(term) > 100 for term in terms):
            raise ValueError("Supply short, non-empty focus terms.")
        return list(dict.fromkeys(terms))

    @field_validator("tier_overrides")
    @classmethod
    def tiers(cls, value):
        if any(t not in (1,2,3) or not k.strip() for k,t in value.items()):
            raise ValueError("Use category names and tiers 1, 2 or 3.")
        return value


def profile(db):
    row = db.execute("SELECT body FROM focus_profile WHERE id=1").fetchone()
    return (Profile.model_validate_json(row[0]) if row else Profile()).model_dump()


def _save_profile(db, changes):
    value = Profile.model_validate(profile(db) | changes).model_dump()
    db.execute("INSERT INTO focus_profile VALUES(1,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body", (encoded(value),))
    return value


def update_profile(db, changes):
    with write(db):
        return _save_profile(db,changes)


def set_tier(db, category, tier):
    with write(db):
        overrides = profile(db)["tier_overrides"]
        overrides[category] = tier
        return _save_profile(db,{"tier_overrides":overrides})


class Memory(Protocol):
    def record(self, db, text: str, symbol: str | None = None) -> dict: ...
    def search(self, db, symbol: str = "", keyword: str = "") -> list: ...
    def recent(self, db) -> list: ...


class LocalNotes:
    def record(self, db, text, symbol=None):
        if not isinstance(text,str) or not text.strip() or len(text)>4000 or (symbol and len(symbol)>24):
            raise ValueError("Supply a short observation and optional symbol.")
        row = db.execute("INSERT INTO notes(symbol,text,created_at) VALUES(?,?,?) RETURNING *",
                         ((symbol or "").upper() or None,text.strip(),now())).fetchone()
        return dict(row)

    def search(self, db, symbol="", keyword=""):
        return [dict(r) for r in db.execute("""SELECT * FROM notes WHERE (?='' OR symbol=?)
                 AND instr(lower(text),lower(?))>0 ORDER BY id DESC LIMIT 100""",(symbol,symbol.upper(),keyword))]

    def recent(self, db):
        return self.search(db)


memory: Memory = LocalNotes()

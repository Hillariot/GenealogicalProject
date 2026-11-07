"""Bounded authenticated matching requests. Query facts are user assertions, not archive evidence."""

from typing import Annotated, Literal

from genealogy_matching.models import HistoricalDate, NameParts, UncertainValue
from pydantic import BaseModel, ConfigDict, Field, model_validator

ShortText = Annotated[str, Field(min_length=1, max_length=512)]


class QueryFact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    predicate: Literal[
        "birth_date",
        "death_date",
        "document_date",
        "birth_place",
        "residence",
        "residence_place",
        "death_place",
        "location",
        "father",
        "mother",
        "parent",
        "spouse",
        "child",
        "sibling",
        "relative",
        "estate",
        "occupation",
        "social_status",
        "age",
    ]
    value: UncertainValue

    @model_validator(mode="after")
    def bounded(self):
        if any(
            len(v) > 512
            for v in (self.value.value, self.value.earliest, self.value.latest, self.value.original)
            if v
        ):
            raise ValueError("Fact values are limited to 512 characters")
        if self.predicate.endswith("date"):
            HistoricalDate.model_validate(self.value.model_dump())
        return self


class MatchSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    name: ShortText
    parts: NameParts = Field(default_factory=NameParts)
    variants: list[ShortText] = Field(default_factory=list, max_length=8)
    facts: list[QueryFact] = Field(default_factory=list, max_length=20)
    document_id: str | None = Field(default=None, max_length=200)
    source_id: str | None = Field(default=None, max_length=200)
    min_score: float = Field(default=0, ge=0, le=100)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=199)

    @model_validator(mode="after")
    def parts_bounded(self):
        if any(len(v) > 512 for v in self.parts.model_dump().values() if v):
            raise ValueError("Name parts are limited to 512 characters")
        return self


class RefreshMatches(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    min_score: float = Field(default=0, ge=0, le=100)


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["confirm", "reject"]
    revision_id: str = Field(min_length=1, max_length=200)
    reason: str | None = Field(default=None, max_length=2000)

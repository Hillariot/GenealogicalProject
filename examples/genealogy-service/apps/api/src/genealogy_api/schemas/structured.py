"""REST review DTOs; shared DevBridge schemas are unchanged."""

from datetime import datetime
from typing import Literal

from genealogy_extraction.core import Uncertain
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReviewValue(Uncertain):
    value: str | None = Field(max_length=4000)
    earliest: str | None = Field(default=None, max_length=4000)
    latest: str | None = Field(default=None, max_length=4000)
    original: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def nonblank(self):
        if self.precision in {"exact", "approximate"} and not (self.value or "").strip():
            raise ValueError("Known value must not be blank")
        if self.precision == "range" and not all(
            (value or "").strip() for value in (self.earliest, self.latest)
        ):
            raise ValueError("Range bounds must not be blank")
        return self


class StructuredCorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correction_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    artifact_version_id: str = Field(min_length=1, max_length=512)
    based_on_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    operation: Literal["mention_name", "fact_value", "add_fact"]
    target_id: str = Field(min_length=1, max_length=512)
    predicate: (
        Literal[
            "birth_date",
            "birth_place",
            "death_date",
            "death_place",
            "sex",
            "residence",
            "age",
            "occupation",
        ]
        | None
    ) = None
    value: ReviewValue
    reason: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def operation_fields(self):
        if (self.operation == "add_fact") != (self.predicate is not None):
            raise ValueError("Predicate is required only for a new fact")
        return self


class StructuredCorrectionRead(BaseModel):
    id: str
    document_id: str
    page_id: str
    artifact_version_id: str
    author_id: str
    created_at: datetime
    operation: Literal["mention_name", "fact_value", "add_fact"]
    target_id: str
    predicate: str | None
    value: ReviewValue
    previous_value: ReviewValue | None
    source_refs: list[dict]
    reason: str | None
    active: bool


class StructuredCorrectionList(BaseModel):
    items: list[StructuredCorrectionRead]
    total: int
    limit: int
    offset: int


class StructuredReview(BaseModel):
    revision: str
    field_corrections: dict[str, str]
    base_sha256: str
    effective_mentions: list[dict]
    effective_facts: list[dict]
    applied_correction_ids: list[str]
    previous_correction_count: int
    needs_recalculation: bool

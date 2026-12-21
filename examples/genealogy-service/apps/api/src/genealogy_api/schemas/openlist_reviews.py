from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ReviewStatus = Literal["confirmed", "rejected", "undecided"]
LocalID = Annotated[str, Field(min_length=1, max_length=200)]
ExternalID = Annotated[int, Field(gt=0, le=9007199254740991, strict=True)]


class OpenListReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    previous_id: UUID | None = None
    mention_id: LocalID
    local_record_id: LocalID
    external_page_id: ExternalID
    revision_id: ExternalID
    snapshot_id: Annotated[str, Field(min_length=1, max_length=512)] | None = None
    content_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None
    status: ReviewStatus

    @model_validator(mode="after")
    def archived_review(self):
        if self.snapshot_id is not None and self.content_sha256 is None:
            raise ValueError("An archived decision must pin the reviewed content SHA-256")
        return self


class OpenListReviewRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    previous_id: UUID | None
    mention_id: str
    local_record_id: str
    external_page_id: int
    source_id: str
    source_title: str
    source_url: str
    revision_id: int
    snapshot_id: str | None = None
    content_sha256: str
    reviewer_id: str
    reviewer_login: str
    sequence: int
    status: ReviewStatus
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def utc_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)


class OpenListReviewList(BaseModel):
    items: list[OpenListReviewRead]
    has_more: bool

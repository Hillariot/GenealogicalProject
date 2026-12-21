from datetime import datetime
from typing import Annotated
from uuid import UUID

from genealogy_openlist.models import ExternalAssertion, OpenListProvenance, OpenListReference
from pydantic import BaseModel, ConfigDict, Field, model_validator

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
AssertionID = Annotated[str, Field(min_length=1, max_length=512)]


class OpenListImportPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_id: UUID


class OpenListImportConfirm(OpenListImportPreviewRequest):
    request_id: UUID
    preview_sha256: Digest
    assertion_ids: list[AssertionID] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_selection(self):
        if len(set(self.assertion_ids)) != len(self.assertion_ids):
            raise ValueError("Assertion selection contains duplicates")
        return self


class OpenListImportSource(BaseModel):
    source: OpenListReference
    source_id: str
    source_name: str
    revision_id: int
    retrieved_at: datetime
    content_sha256: Digest
    revision_timestamp: datetime | None = None
    attribution: str | None = None
    provenance_details: OpenListProvenance | None = None


class OpenListImportItem(BaseModel):
    assertion: ExternalAssertion
    already_imported: bool
    differing_values: list[dict]


class OpenListImportPreview(BaseModel):
    review_id: UUID
    mention_id: str
    local_record_id: str
    provenance: OpenListImportSource
    preview_sha256: Digest
    items: list[OpenListImportItem]


class OpenListImportedFact(BaseModel):
    fact_id: str
    assertion: ExternalAssertion
    differing_values: list[dict]


class OpenListImportRead(BaseModel):
    id: UUID
    review_id: UUID
    mention_id: str
    author_id: str
    created_at: datetime
    provenance: OpenListImportSource
    local_record_id: str
    document_id: str | None
    extraction_id: str | None
    imported_mention_id: str | None
    selected_assertion_ids: list[str]
    imported: list[OpenListImportedFact]


class OpenListImportHistory(BaseModel):
    items: list[OpenListImportRead]
    has_more: bool

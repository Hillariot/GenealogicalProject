from datetime import datetime
from typing import Literal

from genealogy_ocr.result import OCRDocumentResult, OCRPageResult
from pydantic import BaseModel, ConfigDict, Field

from genealogy_api.schemas.documents import ArchiveRead, PageRead
from genealogy_api.schemas.structured import StructuredReview


class ArtifactRead(BaseModel):
    id: str
    document_id: str
    page_id: str | None
    attempt_id: str | None
    kind: str
    origin: str
    parent_version_id: str | None
    sha256: str
    created_at: datetime
    payload: dict


class ResultList(BaseModel):
    document_id: str
    pipeline_status: Literal["incomplete_module_c"] = "incomplete_module_c"
    artifacts: list[ArtifactRead]
    total: int
    limit: int
    offset: int


class OCRPageRead(BaseModel):
    page: PageRead
    artifact_version_id: str | None = None
    coordinate_space: Literal["original_image_pixels"] = "original_image_pixels"
    result: OCRPageResult | None = None


class OCRDocumentRead(BaseModel):
    document_id: str
    archive_reference: ArchiveRead | None
    status: Literal["not_processed", "completed", "partial", "failed"]
    pages: list[OCRPageRead]
    result: OCRDocumentResult | None = None


class CorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correction_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    based_on_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    editor_id: str | None = Field(default=None, deprecated=True)
    text: str = Field(max_length=2000000)


class ReprocessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_version_ids: list[str] = Field(min_length=1, max_length=10000)


class StructuredPage(BaseModel):
    review: StructuredReview | None = None
    page_id: str
    status: Literal["available", "stale", "not_extracted"]
    artifact_version_id: str | None = None
    input_version_id: str | None = None
    source: dict | None = None
    page: dict | None = None
    mentions: list[dict] = Field(default_factory=list)
    facts: list[dict] = Field(default_factory=list)


class StructuredResult(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    document_id: str
    genealogy_status: Literal["matching_available"] = "matching_available"
    pipeline_status: Literal["incomplete_module_c"] = "incomplete_module_c"
    pages: list[StructuredPage]
    relationships_status: Literal["pending", "current", "stale"] = "pending"
    relationships_url: str | None = None
    tree_status: Literal["pending"] = "pending"

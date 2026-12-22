from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from genealogy_api.schemas.jobs import JobKind, JobStatus

DocumentKind = Literal["newspaper", "metric_book", "revision_list", "other"]


class PageUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_number: int = Field(ge=1, le=2147483647)
    archive_sheet: str | None = Field(default=None, max_length=4000)
    scan_number: str | None = Field(default=None, max_length=4000)

    @field_validator("archive_sheet", "scan_number", mode="before")
    @classmethod
    def empty_optional(cls, value):
        return None if value == "" else value


class DocumentUpload(PageUpload):
    visibility: Literal["shared", "private"] = Field(
        default="shared", description="shared: общий каталог; private: только владелец"
    )
    page_number: int = Field(default=1, ge=1, le=2147483647)
    kind: DocumentKind
    title: str | None = Field(default=None, max_length=1000)
    description: str | None = Field(default=None, max_length=4000)
    repository: str | None = Field(default=None, max_length=4000)
    fond: str | None = Field(default=None, max_length=4000)
    inventory: str | None = Field(default=None, max_length=4000)
    archive_file: str | None = Field(default=None, max_length=4000)
    source_description: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def needs_label(self):
        if not (self.title and self.title.strip()) and not (
            self.description and self.description.strip()
        ):
            raise ValueError("A title or description is required")
        return self


class ArchiveRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    repository: str | None
    fond: str | None
    inventory: str | None
    file: str | None
    sheets: str | None
    description: str | None


class FileRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    mime_type: str
    size_bytes: int
    sha256: str
    created_at: datetime


class PageRead(BaseModel):
    id: str
    document_id: str
    page_number: int
    archive_sheet: str | None
    scan_number: str | None
    original_file: FileRead
    image_url: str | None
    pdf_original_url: str | None = None


class DocumentRead(BaseModel):
    visibility: Literal["shared", "private"] = "shared"
    owner_id: str | None = None
    id: str
    kind: DocumentKind
    title: str
    description: str | None
    created_at: datetime
    updated_at: datetime
    archive_reference: ArchiveRead | None
    pages: list[PageRead]


class CatalogueJob(BaseModel):
    id: str
    kind: JobKind
    status: JobStatus
    stage: str
    semantic_phase: str | None = None


class DocumentSummary(BaseModel):
    visibility: Literal["shared", "private"] = "shared"
    owner_id: str | None = None
    model_config = ConfigDict(from_attributes=True)
    id: str
    kind: DocumentKind
    title: str
    description: str | None
    created_at: datetime
    updated_at: datetime
    archive_reference: ArchiveRead | None = None
    latest_job: CatalogueJob | None = None


class DocumentList(BaseModel):
    items: list[DocumentSummary]
    total: int
    limit: int
    offset: int

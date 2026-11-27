"""Typed page/document boundary without a test dataset, queue, database or web server."""

from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from genealogy_ocr.contracts import (
    EntityId,
    Profile,
    RecognitionOutcome,
    RecognitionRequest,
    SourceIds,
)
from genealogy_ocr.data import Category, Image, Sample, Source
from genealogy_ocr.local import Identifier, Model
from genealogy_ocr.result import OCRDocumentResult, OCRPageResult, project_page
from genealogy_ocr.service import RecognitionService


class PageRequest(Model):
    schema_version: Literal["1.0"] = "1.0"
    processing_id: Identifier
    source_ids: SourceIds
    image_id: Identifier
    image: Image
    document_type: Category
    page_number: int = Field(ge=1)
    source: Source
    language: str = "ru"
    script: Literal["printed", "handwritten", "mixed", "unknown"] = "unknown"
    orthography: Literal["prereform", "modern", "mixed", "unknown"] = "unknown"
    synthetic: bool = False
    model: Identifier
    fallback_model: Identifier | None = None
    allow_fallback: bool = False


class DocumentRequest(Model):
    schema_version: Literal["1.0"] = "1.0"
    document_id: EntityId
    pages: list[PageRequest] = Field(min_length=1)

    @model_validator(mode="after")
    def identities(self):
        if any(p.source_ids.document_id != self.document_id for p in self.pages):
            raise ValueError("Page belongs to another document")
        for values in (
            [p.processing_id for p in self.pages],
            [p.source_ids.page_id for p in self.pages],
            [p.page_number for p in self.pages],
        ):
            if len(values) != len(set(values)):
                raise ValueError("Duplicate page/processing identity or number")
        return self


class PageOutcome(RecognitionOutcome):
    """Runtime outcome retains the actual request; no fictional benchmark Sample file."""

    schema_version: Literal["1.0"] = "1.0"
    request: PageRequest

    def to_ocr_page_result(self, *, image_ref: str | None = None) -> OCRPageResult:
        """Project the page using an optional original image reference supplied by its owner."""
        return project_page(self, self.request.page_number, image_ref)

    @model_validator(mode="after")
    def exact_input(self):
        if (
            self.request.image != self.source.image
            or self.request.image_id != self.source.image_id
            or self.request.source != self.source.source
            or self.request.document_type != self.source.document_type
            or self.request.script != self.source.script
            or self.request.synthetic != self.source.synthetic
        ):
            raise ValueError("Outcome source differs from runtime request")
        return self


class DocumentOutcome(Model):
    schema_version: Literal["1.0"] = "1.0"
    document_id: EntityId
    status: Literal["completed", "partial", "failed"]
    pages: list[PageOutcome] = Field(min_length=1)

    def to_ocr_result(self, *, image_refs: Mapping[str, str] | None = None) -> OCRDocumentResult:
        """Project all selected page attempts in page-number order."""
        refs = image_refs if image_refs is not None else {}
        pages = [
            page.to_ocr_page_result(image_ref=refs.get(page.source.ids.page_id))
            for page in sorted(self.pages, key=lambda item: item.request.page_number)
        ]
        types = {page.document_type for page in pages}
        return OCRDocumentResult(
            document_id=self.document_id,
            document_type=next(iter(types)) if len(types) == 1 else "mixed",
            status=self.status,
            pages=pages,
        )

    @model_validator(mode="after")
    def coherent(self):
        if any(p.source.ids.document_id != self.document_id for p in self.pages):
            raise ValueError("Outcome belongs to another document")
        statuses = {p.status for p in self.pages}
        expected = (
            "completed"
            if statuses == {"completed"}
            else "failed"
            if statuses == {"failed"}
            else "partial"
        )
        if self.status != expected:
            raise ValueError("Document status differs from page outcomes")
        return self


class OCRService:
    def __init__(
        self,
        image_root: Path,
        weights_root: Path,
        catalog: dict[str, Profile],
        *,
        executor=None,
        segment_lines: bool = False,
    ):
        self.core = RecognitionService(
            image_root, weights_root, catalog, executor, segment_lines=segment_lines
        )

    def recognize_page(self, page: PageRequest) -> PageOutcome:
        page = PageRequest.model_validate_json(page.model_dump_json())
        sample = Sample(
            schema_version="1.0",
            image_id=page.image_id,
            document_id=None,
            document_type=page.document_type,
            synthetic=page.synthetic,
            page_number=page.page_number,
            image=page.image,
            source=page.source,
            language=page.language,
            script=page.script,
            orthography=page.orthography,
            quality={"assessment": "unknown"},
            transcript={"status": "missing_reference", "original_text": None},
        )
        request = RecognitionRequest(
            processing_id=page.processing_id,
            sample_path=page.image.path,
            source_ids=page.source_ids,
            model=page.model,
            fallback_model=page.fallback_model,
            allow_fallback=page.allow_fallback,
        )
        outcome = self.core.recognize_sample(request, sample)
        return PageOutcome(
            request=page, **outcome.model_dump(exclude={"request", "schema_version"})
        )

    def recognize_document(self, document: DocumentRequest) -> DocumentOutcome:
        document = DocumentRequest.model_validate_json(document.model_dump_json())
        pages = [self.recognize_page(p) for p in document.pages]
        states = {p.status for p in pages}
        status = (
            "completed"
            if states == {"completed"}
            else "failed"
            if states == {"failed"}
            else "partial"
        )
        return DocumentOutcome(document_id=document.document_id, status=status, pages=pages)

"""Provider-neutral OCR document output and projection from persisted runtime outcomes."""

import re
from collections import Counter
from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_serializer, model_validator

from genealogy_ocr.contracts import EntityId, RecognitionOutcome
from genealogy_ocr.data import Box, Category, Digest, Result, RunError, Text
from genealogy_ocr.local import Model

Status = Literal["completed", "partial", "failed"]
FragmentKind = Literal["block", "line", "word", "fragment"]
Confidence = Annotated[float, Field(strict=True, ge=0, le=1)]


class OCRFragment(Model):
    kind: FragmentKind
    fragment_id: EntityId | None = None
    text: str
    parent_id: EntityId | None = None
    role: Literal["heading", "heading_candidate"] | None = None
    review_status: Literal["review_required", "unrecognized"] | None = None
    # Order is zero-based within each fragment kind; bbox uses original image pixels.
    order: int = Field(ge=0)
    bbox: Box | None = None
    confidence: Confidence | None = None

    @model_serializer(mode="wrap")
    def omit_unused_details(self, handler):
        data = handler(self)
        for key in ("parent_id", "role", "review_status"):
            if data.get(key) is None:
                data.pop(key, None)
        return data

    @model_validator(mode="after")
    def validate_bbox(self):
        if self.bbox is not None:
            left, top, right, bottom = self.bbox
            if not (0 <= left < right and 0 <= top < bottom):
                raise ValueError("bbox must be [left, top, right, bottom] with positive area")
        return self


class OCRPageResult(Model):
    page_id: EntityId
    page_number: int = Field(ge=1)
    document_type: Category
    image_id: EntityId
    image_sha256: Digest
    image_ref: Text | None = None
    recognized_text: str | None = None
    fragments: list[OCRFragment] = Field(default_factory=list)
    provider: Text
    provider_version: Text | None = None
    model_id: Text | None = None
    model_version: Text | None = None
    status: Status
    errors: list[RunError] = Field(default_factory=list)
    quality_note: str | None = None
    structure: dict[str, JsonValue] | None = None

    @model_serializer(mode="wrap")
    def omit_unused_quality_note(self, handler):
        data = handler(self)
        if self.quality_note is None:
            data.pop("quality_note", None)
        if self.structure is None:
            data.pop("structure", None)
        return data

    @model_validator(mode="after")
    def validate_status(self):
        if self.status == "failed":
            if self.recognized_text is not None or self.fragments:
                raise ValueError("Failed page cannot expose recognized output")
        elif self.recognized_text is None:
            raise ValueError("Completed or partial page requires recognized text")
        if bool(self.errors) != (self.status != "completed"):
            raise ValueError("Only partial or failed pages require errors")
        return self


class OCRDocumentResult(Model):
    schema_version: Literal["1.0"] = "1.0"
    document_id: EntityId
    document_type: Category | Literal["mixed"]
    status: Status
    pages: list[OCRPageResult] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_pages(self):
        numbers = [page.page_number for page in self.pages]
        if sorted(set(numbers)) != numbers or len({p.page_id for p in self.pages}) != len(numbers):
            raise ValueError("Pages require unique IDs and strictly increasing numbers")
        types = {page.document_type for page in self.pages}
        if self.document_type != (next(iter(types)) if len(types) == 1 else "mixed"):
            raise ValueError("Document type differs from its pages")
        statuses = {page.status for page in self.pages}
        if self.status != (next(iter(statuses)) if len(statuses) == 1 else "partial"):
            raise ValueError("Document status differs from its pages")
        return self


def _layout_id(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"(?:block|line)-[0-9]+(?:-[0-9]+)+", value)
        else None
    )


def _review_status(value):
    return value if value in ("review_required", "unrecognized") else None


def _fragments(result: Result, width: int, height: int) -> list[OCRFragment]:
    # Match native observations to validated geometry by ID, never by array position.
    regions = {region.region_id: region for region in result.regions}
    kind: FragmentKind = {
        "tesseract": "word",
        "paddleocr": "line",
        "rapidocr": "line",
        "metric-htr": "line",
    }.get(result.engine, "fragment")
    if result.configuration.get("line_segmentation") or (
        kind == "fragment" and result.configuration.get("newspaper_areas")
    ):
        kind = "line"
    observations = result.configuration.get("observations")
    scale = result.configuration.get("confidence_scale")
    scales = {
        "tesseract": ("Tesseract native 0..100", 100),
        "easyocr": ("EasyOCR native 0..1", 1),
        "paddleocr": ("PaddleOCR native rec_score 0..1", 1),
        "rapidocr": ("RapidOCR native score 0..1", 1),
        "metric-htr": ("Polyscriptor native CTC score 0..1", 1),
    }
    prefix, maximum = scales.get(result.engine, ("", 0))
    metric_review_codes = {
        "metric_line_review": "review_required",
        "metric_line_unrecognized": "unrecognized",
        "invalid_native_geometry": "unrecognized",
    }
    reviews = {
        error.region_id: metric_review_codes[error.code]
        for error in result.errors
        if result.engine == "metric-htr" and error.code in metric_review_codes
    }
    fragments = []
    for observation in observations if isinstance(observations, list) else []:
        if not isinstance(observation, dict):
            continue
        text, order = observation.get("recognized_text"), observation.get("reading_order")
        if not isinstance(text, str) or type(order) is not int or order < 0:
            continue
        region_id = observation.get("region_id")
        region = regions.pop(region_id, None) if isinstance(region_id, str) else None
        score = observation.get("confidence")
        confidence = (
            score / maximum
            if maximum
            and isinstance(scale, str)
            and scale.startswith(prefix)
            and type(score) in (int, float)
            and 0 <= score <= maximum
            else None
        )
        fragment_id = region.region_id if region else None
        if fragment_id is None and result.engine == "metric-htr":
            fragment_id = f"fragment-{order:06d}"
        fragments.append(
            OCRFragment(
                kind=kind,
                order=order,
                text=text,
                fragment_id=fragment_id,
                review_status=reviews.get(fragment_id)
                or _review_status(observation.get("review_status")),
                parent_id=_layout_id(observation.get("parent_id")),
                role=observation.get("role")
                if observation.get("role") in ("heading", "heading_candidate")
                else None,
                bbox=region.bbox if region else None,
                confidence=confidence,
            )
        )
    fragments.extend(
        OCRFragment(
            kind=kind,
            fragment_id=region.region_id,
            order=region.reading_order,
            text=region.recognized_text,
            bbox=region.bbox,
        )
        for region in regions.values()
    )
    fragments.sort(key=lambda fragment: fragment.order)
    layout = result.configuration.get("text_layout")
    orders = Counter()
    for entry in layout if isinstance(layout, list) else []:
        if not isinstance(entry, dict):
            continue
        layout_kind, text = entry.get("kind"), entry.get("text")
        if layout_kind not in ("line", "block") or not isinstance(text, str):
            continue
        bbox = entry.get("bbox")
        valid_box = (
            isinstance(bbox, list)
            and len(bbox) == 4
            and all(type(value) is int for value in bbox)
            and 0 <= bbox[0] < bbox[2] <= width
            and 0 <= bbox[1] < bbox[3] <= height
        )
        fragments.append(
            OCRFragment(
                kind=layout_kind,
                fragment_id=_layout_id(entry.get("fragment_id")),
                parent_id=_layout_id(entry.get("parent_id")),
                role=entry["role"]
                if entry.get("role") in ("heading", "heading_candidate")
                else None,
                review_status=_review_status(entry.get("review_status")),
                order=orders[layout_kind],
                text=text,
                bbox=bbox if valid_box else None,
            )
        )
        orders[layout_kind] += 1
    if not any(fragment.kind == "line" for fragment in fragments):
        fragments.extend(
            OCRFragment(kind="line", order=index, text=line)
            for index, line in enumerate((result.recognized_text or "").splitlines())
        )
    return fragments


def _quality_note(result: Result, category: Category) -> str | None:
    if result.engine != "metric-htr":
        return None
    if category == "revision_list":
        return (
            "Pilot HTR transcription. Verify column boundaries, reading order, "
            "continuations and omitted areas against the original."
        )
    return "Pilot HTR transcription. Verify reading order, table cells and omitted areas against the original."


def project_page(
    outcome: RecognitionOutcome, page_number: int, image_ref: str | None
) -> OCRPageResult:
    """Use the selected attempt and preserve its acceptance decision."""
    selected = outcome.attempts[-1]
    result = selected.result
    version = result.configuration.get("engine_version")
    source = outcome.source
    return OCRPageResult(
        page_id=source.ids.page_id,
        page_number=page_number,
        document_type=source.document_type,
        image_id=source.image_id,
        image_sha256=source.image.sha256,
        image_ref=image_ref,
        recognized_text=None if outcome.status == "failed" else result.recognized_text,
        fragments=[]
        if outcome.status == "failed"
        else _fragments(result, source.image.width, source.image.height),
        provider=result.engine,
        provider_version=version
        if isinstance(version, str) and version not in ("", "unavailable")
        else None,
        model_id=result.model_id,
        model_version=None if result.model_version == "unavailable" else result.model_version,
        status=outcome.status,
        quality_note=_quality_note(result, source.document_type),
        structure=result.configuration.get("document_structure")
        if outcome.status != "failed"
        else None,
        errors=[
            *result.errors,
            *([selected.acceptance_error] if selected.acceptance_error else []),
        ],
    )

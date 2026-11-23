"""C-03.1 local Python contracts; shared C-01/C-02 schemas remain unchanged."""

from typing import Annotated, Literal

from genealogy_matching.models import (
    Digest,
    HistoricalDate,
    Identifier,
    MatchingDataset,
    TextVersion,
)
from genealogy_matching.models import (
    Model as MatchingModel,
)
from genealogy_matching.relationships.context import build_context
from genealogy_matching.relationships.inference_models import ConfirmedKinship
from pydantic import BeforeValidator, ConfigDict, Field, model_validator


class Model(MatchingModel):
    model_config = ConfigDict(revalidate_instances="always")


def _blank(value):
    return None if isinstance(value, str) and not value.strip() else value


QueryText = Annotated[str, Field(min_length=1, max_length=512)]
OptionalText = Annotated[QueryText | None, BeforeValidator(_blank)]
DocumentKind = Literal["newspaper", "metric_book", "revision_list", "other"]
SearchMode = Literal["normal", "exact", "fuzzy"]
SearchField = Literal[
    "text",
    "surname",
    "given_name",
    "patronymic",
    "alternative_spellings",
    "dates",
    "place",
    "relatives",
    "document_type",
    "document_id",
    "source_id",
]


class DateFilter(Model):
    semantic: Literal["birth", "death", "document", "event"]
    date: HistoricalDate

    @model_validator(mode="after")
    def known(self):
        if self.date.precision == "unknown":
            raise ValueError("A date filter requires a value or interval")
        return self


class RelativeFilter(Model):
    relationship: Literal["parent", "father", "mother", "child", "spouse", "sibling", "relative"]
    mention_id: Identifier | None = None
    surname: OptionalText = None
    given_name: OptionalText = None
    patronymic: OptionalText = None

    @model_validator(mode="after")
    def informative(self):
        if not any((self.mention_id, self.surname, self.given_name, self.patronymic)):
            raise ValueError("A relative needs an occurrence ID or a name component")
        return self


class SearchQuery(Model):
    schema_version: Literal["c-03.1"] = "c-03.1"
    text: Annotated[Annotated[str, Field(max_length=10000)] | None, BeforeValidator(_blank)] = None
    surname: OptionalText = None
    given_name: OptionalText = None
    patronymic: OptionalText = None
    alternative_spellings: tuple[QueryText, ...] = Field(default=(), max_length=32)
    mode: SearchMode = "normal"
    dates: tuple[DateFilter, ...] = Field(default=(), max_length=20)
    place: OptionalText = None
    relatives: tuple[RelativeFilter, ...] = Field(default=(), max_length=20)
    document_type: DocumentKind | None = None
    document_id: Identifier | None = None
    source_id: Identifier | None = None
    limit: int = Field(default=20, ge=1, le=100, strict=True)
    offset: int = Field(default=0, ge=0, le=10000000, strict=True)
    sort: Literal["score_desc", "source_asc"] = "score_desc"
    include_stale: bool = False

    def requested_fields(self) -> tuple[SearchField, ...]:
        return tuple(
            k
            for k in (
                "text",
                "surname",
                "given_name",
                "patronymic",
                "alternative_spellings",
                "dates",
                "place",
                "relatives",
                "document_type",
                "document_id",
                "source_id",
            )
            if getattr(self, k)
        )

    @model_validator(mode="after")
    def informative(self):
        if not self.requested_fields():
            raise ValueError("At least one search criterion is required")
        if any(not spelling.strip() for spelling in self.alternative_spellings):
            raise ValueError("An alternative spelling must not be blank")
        return self


class VerifiedRegion(Model):
    """Character offsets are Python Unicode indices; bbox uses original image pixels."""

    fragment_id: Identifier
    input_version_id: Identifier
    text_sha256: Digest
    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)
    quote: str = Field(min_length=1)
    bbox: tuple[
        Annotated[int, Field(strict=True)],
        Annotated[int, Field(strict=True)],
        Annotated[int, Field(strict=True)],
        Annotated[int, Field(strict=True)],
    ]
    image_width: int = Field(gt=0, strict=True)
    image_height: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def bounds(self):
        left, top, right, bottom = self.bbox
        if not (0 <= left < right <= self.image_width and 0 <= top < bottom <= self.image_height):
            raise ValueError("Region lies outside the original image")
        if self.start >= self.end:
            raise ValueError("Reversed character interval")
        return self


class ReviewSnapshot(Model):
    """Correction ledger metadata; effective values are not immutable OCR evidence."""

    revision: Digest
    base_sha256: Digest
    correction_ids: tuple[Identifier, ...]
    needs_recalculation: bool

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.correction_ids)) != len(self.correction_ids):
            raise ValueError("Duplicate structured correction IDs")
        return self


class SearchPage(Model):
    text_version: TextVersion
    document_type: DocumentKind | None = None
    archive_description: dict[str, str | None] | None = None
    source_url: str | None = None
    text_artifact_sha256: Digest | None = None
    text_kind: Literal["recognition", "correction", "supplied"] = "supplied"
    dataset: MatchingDataset | None = None
    regions: tuple[VerifiedRegion, ...] = ()
    confirmed_links: tuple[ConfirmedKinship, ...] = ()
    review: ReviewSnapshot | None = None
    current: bool

    @model_validator(mode="after")
    def consistent(self):
        # Revalidate copied models, including nested source metadata and text digest.
        version = TextVersion.model_validate(self.text_version.model_dump())
        if self.dataset is not None:
            data = MatchingDataset.model_validate(self.dataset.model_dump())
            if data.inputs != (version,):
                raise ValueError("A search page requires exactly its own text input")
            build_context(data, confirmed_links=self.confirmed_links)
            snapshot = data.source_snapshot or {}
            for key, value in (
                ("archive_description", self.archive_description),
                ("url", self.source_url),
            ):
                if key in snapshot and snapshot[key] != value:
                    raise ValueError("Page metadata differs from source snapshot")
            if self.current and data.input_status == "stale":
                raise ValueError("Stale extraction cannot be current")
            if self.review and self.review.base_sha256 != data.artifact_sha256:
                raise ValueError("Structured review differs from extraction checksum")
        elif self.confirmed_links:
            raise ValueError("Reviewed kinship requires its extraction dataset")
        elif self.review:
            raise ValueError("Structured review requires its extraction dataset")
        if (
            self.current
            and self.review
            and (self.review.correction_ids or self.review.needs_recalculation)
        ):
            raise ValueError("Structured corrections require recalculation before current search")
        if len({r.fragment_id for r in self.regions}) != len(self.regions):
            raise ValueError("Duplicate fragment IDs")
        for region in self.regions:
            if self.text_kind != "recognition" or (region.input_version_id, region.text_sha256) != (
                version.id,
                version.sha256,
            ):
                raise ValueError("Geometry belongs to another text version")
            if (
                not (region.start < region.end <= len(version.text))
                or version.text[region.start : region.end] != region.quote
            ):
                raise ValueError("Region quote differs from input text")
        return self


class SearchCandidate(Model):
    input_version_id: Identifier
    mention_id: Identifier | None = None
    quote: str = Field(min_length=1)
    start: int | None = Field(default=None, ge=0, strict=True)
    end: int | None = Field(default=None, gt=0, strict=True)
    fragment_id: Identifier | None = None

    @model_validator(mode="after")
    def coordinates(self):
        if (self.start is None) != (self.end is None):
            raise ValueError("Both character offsets are required")
        if self.start is not None and self.start >= self.end:
            raise ValueError("Reversed character interval")
        if self.start is not None and self.end - self.start != len(self.quote):
            raise ValueError("Character interval length differs from quote")
        return self


class Analysis(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    score: float = Field(ge=0, le=100)
    explanations: tuple[str, ...] = Field(min_length=1)
    ambiguities: tuple[str, ...] = ()
    contradictions: tuple[str, ...] = ()


class SearchHit(Model):
    schema_version: Literal["c-03.1"] = "c-03.1"
    kind: Literal["ocr_text", "extracted_mention"]
    mention_id: Identifier | None = None
    document_id: Identifier
    page_id: Identifier
    source_id: Identifier
    input_version_id: Identifier
    text_sha256: Digest
    text_artifact_sha256: Digest | None = None
    extraction_version_id: Identifier | None = None
    extraction_artifact_sha256: Digest | None = None
    original_name: str | None = None
    quote: str = Field(min_length=1)
    start: int | None = Field(default=None, ge=0, strict=True)
    end: int | None = Field(default=None, gt=0, strict=True)
    region: VerifiedRegion | None = None
    image_url: str
    text_url: str
    source_url: str | None = None
    archive_description: dict[str, str | None] | None = None
    analysis: Analysis
    current: bool
    review: ReviewSnapshot | None = None
    review_matches_url: str | None = None

    @model_validator(mode="after")
    def consistent(self):
        if (self.kind == "extracted_mention") != (self.mention_id is not None):
            raise ValueError("Only an extracted result has a real mention ID")
        if self.kind == "ocr_text" and (self.original_name is not None or self.review_matches_url):
            raise ValueError("Text evidence does not establish an extracted name or match")
        SearchCandidate(
            input_version_id=self.input_version_id,
            mention_id=self.mention_id,
            quote=self.quote,
            start=self.start,
            end=self.end,
        )
        if self.extraction_artifact_sha256 and not self.extraction_version_id:
            raise ValueError("Extraction checksum requires its version ID")
        expected_image = f"/api/v1/documents/{self.document_id}/pages/{self.page_id}/image"
        expected_text = f"/api/v1/documents/{self.document_id}/results/{self.input_version_id}"
        if (self.image_url, self.text_url) != (expected_image, expected_text):
            raise ValueError("Page/text links differ from source IDs")
        expected_review = f"/api/v1/mentions/{self.mention_id}/matches" if self.mention_id else None
        if self.review_matches_url != expected_review:
            raise ValueError("Review link differs from mention")
        if self.region and (
            self.region.input_version_id,
            self.region.text_sha256,
            self.region.quote,
            self.region.start,
            self.region.end,
        ) != (self.input_version_id, self.text_sha256, self.quote, self.start, self.end):
            raise ValueError("Hit geometry differs from cited text")
        if (
            self.current
            and self.review
            and (self.review.correction_ids or self.review.needs_recalculation)
        ):
            raise ValueError("Unapplied review cannot be current")
        return self


class CandidateBatch(Model):
    candidates: tuple[SearchCandidate, ...]
    truncated: bool = False


class SearchResult(Model):
    schema_version: Literal["c-03.1"] = "c-03.1"
    items: tuple[SearchHit, ...]
    matched_in_pool: int = Field(ge=0)
    truncated: bool
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0)

    @model_validator(mode="after")
    def pagination(self):
        if len(self.items) > self.limit or len(self.items) != min(
            self.limit, max(0, self.matched_in_pool - self.offset)
        ):
            raise ValueError("Result page differs from pool count")
        return self

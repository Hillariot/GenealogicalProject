"""Reproducible conservative rules. Original strings are never normalized in outputs."""

import hashlib
import re
from typing import Annotated, Literal, Protocol

from genealogy_ocr.result import OCRFragment
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_serializer, model_validator

# The production consumers route on a common marker. Versioned labels remain
# the persisted source of truth for both the original and the current artifacts.
SEMANTIC_ROUTE = "Semantic NLP"
SEMANTIC_V1 = "Semantic NLP v1"
SEMANTIC_V2 = "Semantic NLP v2"

ID = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Uncertain(Model):
    value: str | None
    precision: Literal["exact", "approximate", "range", "unknown"]
    earliest: str | None = None
    latest: str | None = None
    original: str | None = None

    @model_validator(mode="after")
    def precision_value(self):
        if self.precision == "unknown" and self.value is not None:
            raise ValueError("Unknown value must be null")
        if self.precision in {"exact", "approximate"} and not self.value:
            raise ValueError("A value is required")
        if self.precision == "range" and (not self.earliest or not self.latest):
            raise ValueError("Range bounds required")
        return self


class SourceRef(Model):
    source_id: str = Field(pattern=ID)
    document_id: str = Field(pattern=ID)
    page_id: str = Field(pattern=ID)
    quote: str


class PersonMention(Model):
    id: str
    person_id: None = None
    name: Uncertain
    original_text: str
    source_refs: list[SourceRef]
    confidence: float = Field(default=0.5, ge=0, le=1)


class FactAssertion(Model):
    id: str
    subject_id: str
    subject_kind: Literal["mention"] = "mention"
    predicate: str
    value: Uncertain
    source_refs: list[SourceRef]
    confidence: float = Field(default=0.5, ge=0, le=1)
    basis: str
    status: Literal["proposed"] = "proposed"
    contradicts_ids: list[str] = Field(default_factory=list)
    depends_on_ids: list[str]
    revision: int = 1


class Span(Model):
    entity_id: str
    start: int
    end: int


class MentionLocation(Model):
    """Entity geometry from existing OCR fragments; never inferred character boxes."""

    entity_id: str
    fragment: OCRFragment
    text_start: int = Field(ge=0)
    text_end: int = Field(gt=0)


class RecordEvidence(Model):
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    fragment: OCRFragment | None = None


class RecordContinuation(Model):
    record_id: str = Field(pattern=ID)
    input_version_id: str = Field(pattern=ID)
    source_ref: SourceRef
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class HistoricalRecord(Model):
    """Source-record membership metadata, not an identity or family model."""

    id: str = Field(pattern=ID)
    label: str
    record_type: Literal["household", "birth", "marriage", "death", "unknown"]
    marker: RecordEvidence
    evidence: list[RecordEvidence]
    source_refs: list[SourceRef]
    mention_ids: list[str]
    roles: dict[str, str] = Field(default_factory=dict)
    row_keys: dict[str, str] = Field(default_factory=dict)
    column_roles: dict[str, str] = Field(default_factory=dict)
    continued: bool = False
    continuation_of: RecordContinuation | None = None
    uncertain: bool = False
    issues: list[str] = Field(default_factory=list)


class ExtractionRequest(Model):
    schema_version: Literal["1.0"] = "1.0"
    document_id: str = Field(pattern=ID)
    page_id: str = Field(pattern=ID)
    source_id: str = Field(pattern=ID)
    input_version_id: str = Field(pattern=ID)
    text: str = Field(max_length=2000000)
    fragments: list[OCRFragment] = Field(default_factory=list)
    document_type: Literal["newspaper", "metric_book", "revision_list", "other"] | None = None
    page_number: int | None = Field(default=None, ge=1)
    structure: dict[str, JsonValue] | None = None

    @model_serializer(mode="wrap")
    def omit_missing_structure(self, handler):
        data = handler(self)
        if self.structure is None:
            data.pop("structure", None)
        return data


class ReviewCitation(RecordEvidence):
    source_ref: SourceRef


class ReviewFinding(Model):
    code: str
    assessment: Literal["confirmed", "doubtful", "correction", "missing"]
    entity_ids: list[str] = Field(default_factory=list)
    proposal_ids: list[str] = Field(default_factory=list)
    message: str
    citations: list[ReviewCitation] = Field(min_length=1)


class SemanticIdentityIssue(Model):
    code: Literal[
        "schema_violation",
        "unknown_participant",
        "ambiguous_participant",
        "invalid_reference",
        "incomplete_participants",
        "prior_conflict",
        "unconfirmed_relation",
    ]
    path: Annotated[
        str,
        Field(
            pattern=r"^(\$|(people|parents|marriages|surname_changes)(\.[0-9]{1,3}(\.[0-3])?)?)$"
        ),
    ]


class SemanticWindowState(Model):
    """Validated candidate data and decisions for deterministic verification and resume."""

    # Review indices are relative to the verification grammar of this window.
    version: Literal["1", "2", "3", "4", "5"] = "1"
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    source_start: int = Field(ge=0)
    phase: Literal["extracted", "grounded", "review_pending", "completed"]
    candidates: dict[str, JsonValue]
    v336: bool = False
    v4_revision: Literal[1, 2, 3, 4, 5, 6, 7, 8] = 1
    v4_pause: Literal["context_limit", "window_limit", "unavailable"] | None = None
    v4_evidence: list[tuple[str, str, str | None, str | None, int, int]] = Field(
        default_factory=list, max_length=500
    )
    v4_relation_reviews: list[tuple[str, str, str | None, str | None, int, int]] = Field(
        default_factory=list, max_length=500
    )
    v4_selection: list[tuple[int, int]] = Field(default_factory=list, max_length=500)
    v4_review: list[tuple[str, int, int]] = Field(default_factory=list, max_length=1000)
    v4_counts: dict[str, int] = Field(default_factory=dict)
    checked: list[int] = Field(default_factory=list)
    corrected: list[int] = Field(default_factory=list)
    legacy_projection: bool = False
    schema_errors: list[
        Annotated[str, Field(pattern=r"^(parents|marriages|surname_changes)\.[0-9]{1,3}\.[01]$")]
    ] = Field(default_factory=list, max_length=1750)
    identity_errors: list[SemanticIdentityIssue] = Field(default_factory=list, max_length=3000)

    @property
    def pending_issues(self):
        return [
            *([dict(code="v4_pause", path="$")] if self.version == "5" and self.v4_pause else []),
            *[dict(code="semantic_relation_id", path=path) for path in self.schema_errors],
            *[issue.model_dump() for issue in self.identity_errors],
        ]

    @model_serializer(mode="wrap")
    def omit_default_projection(self, handler):
        data = handler(self)
        if not self.legacy_projection:
            data.pop("legacy_projection", None)
        if not self.schema_errors:
            data.pop("schema_errors", None)
        if not self.v336:
            data.pop("v336", None)
        if not self.v4_evidence:
            data.pop("v4_evidence", None)
        if not self.v4_relation_reviews:
            data.pop("v4_relation_reviews", None)
        if self.v4_revision == 1:
            data.pop("v4_revision", None)
        if not self.v4_pause:
            data.pop("v4_pause", None)
        if self.version != "5":
            data.pop("v4_selection", None)
            data.pop("v4_review", None)
            data.pop("v4_counts", None)
        if not self.identity_errors:
            data.pop("identity_errors", None)
        return data

    @model_validator(mode="after")
    def check_progress(self):
        if (
            self.v4_revision >= 2
            and self.version != "5"
            or self.v4_evidence
            and self.v4_revision < 2
        ):
            raise ValueError("Incompatible evidence revision")
        if self.v4_relation_reviews and self.v4_revision != 8:
            raise ValueError("Incompatible neural relation review")
        if self.version == "5":
            if any(not self.start <= a < b <= self.end for *_, a, b in self.v4_relation_reviews):
                raise ValueError("Out-of-window neural relation review")
            if any(not self.start <= a < b <= self.end for *_, a, b in self.v4_evidence):
                raise ValueError("Out-of-window model evidence")
            if any(not self.start <= a < b <= self.end for _, a, b in self.v4_review):
                raise ValueError("Semantic V4 review is outside its source window")
            if any(
                not self.start <= offset < self.end or number < 0
                for offset, number in self.v4_selection
            ):
                raise ValueError("Semantic V4 selection is outside its source window")
        if not self.source_start <= self.start < self.end:
            raise ValueError("Invalid Semantic window bounds")
        if (
            self.checked != sorted(set(self.checked))
            or self.corrected != sorted(set(self.corrected))
            or not set(self.corrected) <= set(self.checked)
            or any(index < 0 for index in self.checked)
        ):
            raise ValueError("Invalid Semantic review progress")
        return self


class RecordReview(Model):
    """Source review and additive resolver decisions; researcher data is separate."""

    input_version_id: str = Field(pattern=ID)
    status: Literal["completed", "partial", "unavailable", "deferred"]
    reasons: list[str] = Field(min_length=1)
    context: list[RecordEvidence] = Field(min_length=1)
    findings: list[ReviewFinding] = Field(default_factory=list)
    mentions: list[PersonMention] = Field(default_factory=list)
    facts: list[FactAssertion] = Field(default_factory=list)
    spans: list[Span] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    priority: int = 0
    cache_hit: bool = False
    termination_reason: str | None = None
    accepted_ids: list[str] = Field(default_factory=list)
    rejected_ids: list[str] = Field(default_factory=list)
    resolution_reasons: dict[str, int] = Field(default_factory=dict)
    semantic_window: SemanticWindowState | None = None

    @model_serializer(mode="wrap")
    def omit_missing_semantic_window(self, handler):
        data = handler(self)
        if data.get("semantic_window") is None:
            data.pop("semantic_window", None)
        return data


class NLPDiagnostics(Model):
    records_screened: int = Field(default=0, ge=0)
    selected_records: int = Field(default=0, ge=0)
    sent_records: int = Field(default=0, ge=0)
    reviewed_records: int = Field(default=0, ge=0)
    review_calls: int = Field(default=0, ge=0)
    cache_hits: int = Field(default=0, ge=0)
    accepted_changes: int = Field(default=0, ge=0)
    rejected_changes: int = Field(default=0, ge=0)
    duplicates: int = Field(default=0, ge=0)
    reason_counts: dict[str, int] = Field(default_factory=dict)
    termination_counts: dict[str, int] = Field(default_factory=dict)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    preflight_tokens: int | None = None
    generation_seconds: float | None = None
    # Totals include primary, Reviewer and batches; legacy fields remain Reviewer-only.
    total_generation_calls: int | None = None
    total_generation_seconds: float | None = None
    total_preflight_seconds: float | None = None
    total_prompt_tokens: int | None = None
    total_completion_tokens: int | None = None
    requested_model: str | None = None
    reported_models: list[str] | None = None
    model_revision: str | None = None
    effective_mode: Literal["semantic", "standard", "hybrid"] | None = None
    fallback_reason: str | None = None
    semantic_decisions: list[dict[str, JsonValue]] | None = None
    semantic_attempts: list[dict[str, JsonValue]] | None = None
    semantic_stages: dict[str, dict[str, int | float]] | None = None
    semantic_seconds: float | None = None
    semantic_covered_chars: int | None = None

    @model_serializer(mode="wrap")
    def omit_missing_semantic_diagnostics(self, handler):
        data = handler(self)
        for key in (
            "effective_mode",
            "fallback_reason",
            "semantic_decisions",
            "semantic_attempts",
            "semantic_stages",
            "semantic_seconds",
            "semantic_covered_chars",
        ):
            if key in data and data[key] is None:
                data.pop(key)
        return data


class ExtractionResult(Model):
    schema_version: Literal["1.0", "1.1"] = "1.0"
    request: ExtractionRequest
    text_sha256: str
    extractor: Literal[
        "explicit-rules-0.1",
        "natasha-person-1.0",
        "natasha-facts-1.0",
        "historical-records-1.0",
        "qwen3-8b-1.0",
        "qwen-1.0",
    ] = "explicit-rules-0.1"
    mentions: list[PersonMention]
    facts: list[FactAssertion]
    spans: list[Span]
    limitations: list[str]
    locations: list[MentionLocation] = Field(default_factory=list)
    records: list[HistoricalRecord] = Field(default_factory=list)

    reviews: list[RecordReview] = Field(default_factory=list)
    diagnostics: NLPDiagnostics | None = None

    @model_serializer(mode="wrap")
    def omit_empty_reviews(self, handler):
        data = handler(self)
        if self.reviews or self.diagnostics is not None:
            data["schema_version"] = "1.1"
        # Do not rewrite the on-disk label or shape of an archived v1 result.
        if SEMANTIC_ROUTE in data.get("limitations", ()):
            data["limitations"].remove(SEMANTIC_ROUTE)
        for review in data.get("reviews", ()):
            if window := review.get("semantic_window"):
                window.pop("legacy_projection", None)
        if not self.reviews:
            data.pop("reviews", None)
        if self.diagnostics is None:
            data.pop("diagnostics", None)
        return data

    @model_validator(mode="after")
    def provenance(self):
        if self.reviews or self.diagnostics is not None:
            self.schema_version = "1.1"
        if hashlib.sha256(self.request.text.encode()).hexdigest() != self.text_sha256:
            raise ValueError("Text digest differs")
        entities = {v.id: v for v in [*self.mentions, *self.facts]}
        if len(entities) != len(self.mentions) + len(self.facts):
            raise ValueError("Duplicate entity IDs")
        if len({s.entity_id for s in self.spans}) != len(self.spans) or set(entities) != {
            s.entity_id for s in self.spans
        }:
            raise ValueError("Every entity needs one unique span")
        mentions = {m.id for m in self.mentions}
        entity_spans = {s.entity_id: s for s in self.spans}
        for location in self.locations:
            if (
                location.entity_id not in entities
                or location.fragment not in self.request.fragments
            ):
                raise ValueError("Location must reference an input fragment and output entity")
            span = entity_spans[location.entity_id]
            if (
                not 0 <= location.text_start < location.text_end <= len(self.request.text)
                or self.request.text[location.text_start : location.text_end]
                != location.fragment.text
                or not (span.start < location.text_end and location.text_start < span.end)
            ):
                raise ValueError("Location text must overlap its mention in the original input")
        if len({r.id for r in self.records}) != len(self.records):
            raise ValueError("Duplicate historical record IDs")
        for record in self.records:
            if record.issues and not record.uncertain:
                raise ValueError("Record issues require structural uncertainty")
            if (
                record.continued
                and record.continuation_of is None
                and "continuation_without_prior_page" not in record.issues
            ):
                raise ValueError("Unlinked continuation must remain uncertain")
            if (
                len(set(record.mention_ids)) != len(record.mention_ids)
                or not set(record.mention_ids) <= mentions
                or not (set(record.roles) | set(record.row_keys)) <= set(record.mention_ids)
            ):
                raise ValueError("Record participants must reference local mentions")
            if record.marker not in record.evidence or len(record.evidence) != len(
                record.source_refs
            ):
                raise ValueError("Record marker and source evidence are required")
            for evidence, ref in zip(record.evidence, record.source_refs, strict=True):
                if not 0 <= evidence.start < evidence.end <= len(self.request.text):
                    raise ValueError("Record evidence is out of range")
                if (ref.source_id, ref.document_id, ref.page_id, ref.quote) != (
                    self.request.source_id,
                    self.request.document_id,
                    self.request.page_id,
                    self.request.text[evidence.start : evidence.end],
                ):
                    raise ValueError("Record source quote differs from input")
                if evidence.fragment is not None and (
                    evidence.fragment not in self.request.fragments
                    or evidence.fragment.text != ref.quote
                ):
                    raise ValueError("Record fragment must match an existing OCR fragment")
            for mid in record.mention_ids:
                span = entity_spans[mid]
                if any(
                    not self.request.text[i].isspace()
                    and not any(e.start <= i < e.end for e in record.evidence)
                    for i in range(span.start, span.end)
                ):
                    raise ValueError("Record mention is outside its evidence")
            if record.continuation_of:
                previous = record.continuation_of
                if (
                    not record.continued
                    or previous.record_id != record.id
                    or previous.source_ref.source_id != self.request.source_id
                    or previous.source_ref.document_id != self.request.document_id
                    or previous.source_ref.page_id == self.request.page_id
                    or previous.end <= previous.start
                ):
                    raise ValueError("Invalid record continuation identity")
        for span in self.spans:
            entity = entities[span.entity_id]
            if not (0 <= span.start < span.end <= len(self.request.text)):
                raise ValueError("Span out of range")
            if not entity.source_refs:
                raise ValueError("Source evidence is required")
            for ref in entity.source_refs:
                if (ref.source_id, ref.document_id, ref.page_id) != (
                    self.request.source_id,
                    self.request.document_id,
                    self.request.page_id,
                ) or ref.quote != self.request.text[span.start : span.end]:
                    raise ValueError("Source quote or identity differs")
        for fact in self.facts:
            if (
                fact.subject_id not in mentions
                or fact.subject_id not in fact.depends_on_ids
                or self.request.input_version_id not in fact.depends_on_ids
            ):
                raise ValueError("Fact dependency is not tied to this input and mention")
        for review in self.reviews:
            if review.input_version_id != self.request.input_version_id:
                raise ValueError("Review belongs to another input version")
            for evidence in review.context:
                if not 0 <= evidence.start < evidence.end <= len(self.request.text):
                    raise ValueError("Review context is out of range")
                if evidence.fragment is not None and (
                    evidence.fragment not in self.request.fragments
                    or evidence.fragment.text != self.request.text[evidence.start : evidence.end]
                ):
                    raise ValueError("Review context fragment differs from input")
            if review.semantic_window is not None:
                window = review.semantic_window
                if (
                    len(review.context) != 1
                    or (window.start, window.end)
                    != (review.context[0].start, review.context[0].end)
                    or (review.status == "completed")
                    != (window.phase == "completed" and not window.pending_issues)
                ):
                    raise ValueError("Semantic checkpoint differs from its review context")
            # Reuse the artifact validator, including dependencies and exact source spans.
            ExtractionResult(
                request=self.request,
                text_sha256=self.text_sha256,
                mentions=review.mentions,
                facts=review.facts,
                spans=review.spans,
                limitations=[],
            )
            proposal_ids = {item.id for item in [*review.mentions, *review.facts]}
            if (
                not set(review.accepted_ids) <= set(entities)
                or not set(review.rejected_ids) <= proposal_ids
            ):
                raise ValueError("Resolver decision references an unknown entity")
            if any(
                not set(fact.depends_on_ids) <= proposal_ids | {self.request.input_version_id}
                for fact in review.facts
            ):
                raise ValueError("Review dependency is outside its proposals")
            if any(
                not any(e.start <= s.start < s.end <= e.end for e in review.context)
                for s in review.spans
            ):
                raise ValueError("Review proposal is outside its context")
            for finding in review.findings:
                if (
                    not set(finding.entity_ids) <= set(entities)
                    or not set(finding.proposal_ids) <= proposal_ids
                ):
                    raise ValueError("Review finding references an unknown entity")
                for citation in finding.citations:
                    if not any(
                        e.start <= citation.start < citation.end <= e.end for e in review.context
                    ):
                        raise ValueError("Review citation is outside its context")
                    expected = SourceRef(
                        source_id=self.request.source_id,
                        document_id=self.request.document_id,
                        page_id=self.request.page_id,
                        quote=self.request.text[citation.start : citation.end],
                    )
                    if citation.source_ref != expected:
                        raise ValueError("Review citation differs from source")
        versions = {SEMANTIC_V1, SEMANTIC_V2}.intersection(self.limitations)
        if len(versions) > 1:
            raise ValueError("Ambiguous Semantic projection version")
        if versions:
            # MatchingDataset passes the individual windows on to the graph
            # verifier without the surrounding ExtractionResult.
            if SEMANTIC_ROUTE not in self.limitations:
                self.limitations.append(SEMANTIC_ROUTE)
            for review in self.reviews:
                if review.semantic_window is not None:
                    review.semantic_window = review.semantic_window.model_copy(
                        update={"legacy_projection": SEMANTIC_V1 in versions}
                    )
        return self


class Extractor(Protocol):
    def extract(self, request: ExtractionRequest) -> ExtractionResult: ...


# A patronymic is required; generic capitalized phrases are not treated as full names.
CAP = r"[А-ЯЁѢІѲѴ][а-яёѣіѳѵ]+(?:[-‐][А-ЯЁѢІѲѴ][а-яёѣіѳѵ]+)?"
PAT = r"[А-ЯЁѢІѲѴ][а-яёѣіѳѵ]*(?:ович|евич|ич|овна|евна|ична|инична|овичъ|евичъ|ичъ)"
NAME = re.compile(
    rf"(?<![А-Яа-яЁёѢѣІіѲѳѴѵ])(?:{CAP}[ \t]+{CAP}[ \t]+{PAT}|{CAP}[ \t]+{PAT}[ \t]+{CAP})(?![а-яёѣіѳѵ])"
)
DATE = r"(?:около\s+|ок\.\s+|приблизительно\s+)?(?:\d{4}\s*[–—-]\s*\d{4}|\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2}\s+[А-Яа-яЁёѢѣІі]+\s+\d{4}|\d{4})(?:\s*г(?:ода|оду|\.)?)?"
RULES = [
    (
        "birth_date",
        rf"(?:родился|родилась|родилсѧ|рожд[её]н[а]?|дата рождения)\s*[:—-]?\s*({DATE})",
        "date",
    ),
    (
        "death_date",
        rf"(?:умер[ъ]?|умерла|скончался|скончалась|дата смерти)\s*[:—-]?\s*({DATE})",
        "date",
    ),
    (
        "birth_place",
        r"(?:место рожден[иі]я|уроженец[ъ]?|уроженка)\s*[:—-]?\s*([^;\n.]{1,120})",
        "text",
    ),
    ("death_place", r"место смерти\s*[:—-]?\s*([^;\n.]{1,120})", "text"),
    (
        "residence",
        r"(?:проживал[аъ]?|место жительства)\s*[:—-]?\s*([^;\n.]{1,120})",
        "text",
    ),
    ("sex", r"пол[ъ]?\s*:\s*(мужской|женский|муж[.]|жен[.])", "text"),
    (
        "age",
        r"\b(?:возраст[ъ]?\s*:\s*)?(\d{1,3}\s+(?:л[еѣ]т[ъ]?|год[аъ]?|года))\b",
        "text",
    ),
    (
        "occupation",
        r"(?:занятие|сословие|профессия)\s*:\s*([^;\n.]{1,120})",
        "text",
    ),
]
MONTHS = {
    "января": "01",
    "февраля": "02",
    "марта": "03",
    "апреля": "04",
    "мая": "05",
    "июня": "06",
    "июля": "07",
    "августа": "08",
    "сентября": "09",
    "октября": "10",
    "ноября": "11",
    "декабря": "12",
}


def historical_value(raw: str, kind: str) -> Uncertain:
    if kind != "date":
        return Uncertain(value=raw, precision="exact", original=raw)
    approx = bool(re.match(r"(?:около|ок\.|приблизительно)", raw, re.I))
    years = re.fullmatch(r"(\d{4})\s*[–—-]\s*(\d{4})(?:\s*г(?:ода|оду|\.)?)?", raw)
    if years and years[1] <= years[2]:
        return Uncertain(
            value=None, precision="range", earliest=years[1], latest=years[2], original=raw
        )
    value = re.sub(r"^(?:около\s+|ок\.\s+|приблизительно\s+)", "", raw, flags=re.I)
    value = re.sub(r"\s*г(?:ода|оду|\.)?$", "", value).strip()
    # Keep calendar and historical spelling unconverted; no inferred year from age.
    return Uncertain(value=value, precision="approximate" if approx else "exact", original=raw)


def identifier(request, label, start, end):
    value = (
        f"{request.input_version_id}:{request.document_id}:{request.page_id}:{label}:{start}:{end}"
    )
    return "id_" + hashlib.sha256(value.encode()).hexdigest()[:32]


class BaselineExtractor:
    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        request = ExtractionRequest.model_validate(request.model_dump())
        mentions = []
        facts = []
        spans = []
        matches = list(NAME.finditer(request.text))
        for index, match in enumerate(matches):
            start, end = match.span()
            mid = identifier(request, "mention", start, end)
            name = match.group()

            def ref(quote):
                return SourceRef(
                    source_id=request.source_id,
                    document_id=request.document_id,
                    page_id=request.page_id,
                    quote=quote,
                )

            mentions.append(
                PersonMention(
                    id=mid,
                    name=Uncertain(value=name, precision="exact", original=name),
                    original_text=name,
                    source_refs=[ref(name)],
                )
            )
            spans.append(Span(entity_id=mid, start=start, end=end))
            # Stop at the next full name or newline; ambiguous third-party context is skipped.
            stop = min(
                matches[index + 1].start() if index + 1 < len(matches) else len(request.text),
                end + 600,
            )
            newline = request.text.find("\n", end, stop)
            if newline >= 0:
                stop = newline
            segment = request.text[end:stop]
            for predicate, pattern, kind in RULES:
                for found in re.finditer(pattern, segment, re.I):
                    prefix = segment[: found.start()]
                    if re.search(r"\bне\s*$", prefix, re.I):
                        continue
                    if re.search(r"\b(?:отец|мать|сын|дочь|жена|муж|супруг)\b", prefix, re.I):
                        continue  # another subject may have been introduced; do not infer ownership
                    raw_value = found[1].strip()
                    if raw_value.lower().rstrip("ъ") in {
                        "неизвестно",
                        "неизвестен",
                        "неизвестна",
                        "не указано",
                        "не установлено",
                        "неразборчиво",
                        "?",
                        "-",
                        "—",
                    }:
                        continue
                    fs, fe = end + found.start(), end + found.end()
                    fid = identifier(request, predicate, fs, fe)
                    facts.append(
                        FactAssertion(
                            id=fid,
                            subject_id=mid,
                            predicate=predicate,
                            value=historical_value(found[1].strip(), kind),
                            source_refs=[ref(request.text[fs:fe])],
                            basis="Explicit text span; uncalibrated baseline rule " + predicate,
                            depends_on_ids=[mid, request.input_version_id],
                        )
                    )
                    spans.append(Span(entity_id=fid, start=fs, end=fe))
        for fact in facts:
            fact.contradicts_ids = [
                f.id
                for f in facts
                if f.subject_id == fact.subject_id
                and f.predicate == fact.predicate
                and f.value.precision == fact.value.precision == "exact"
                and f.value.value != fact.value.value
            ]
        return ExtractionResult(
            request=request,
            text_sha256=hashlib.sha256(request.text.encode()).hexdigest(),
            mentions=mentions,
            facts=facts,
            spans=spans,
            limitations=[
                "Heuristic rules, confidence 0.5 is not calibrated accuracy",
                "Only explicit full names with patronymics and same-line labeled facts",
                "No identity merging, inferred sex, reconstructed dates or kinship",
                "Recall/75 percent threshold not measured on an agreed real control set",
            ],
        )

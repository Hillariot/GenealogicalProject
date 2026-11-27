"""B-04.5 backend DTOs: external proposals and relevance, never local persons."""

from typing import Literal, Protocol

from genealogy_search.combined import RelevanceFactor
from genealogy_search.models import Model
from pydantic import Field, model_validator

from .extraction_models import OpenListExtraction
from .models import OpenListError, OpenListRecordRequest, OpenListReference
from .person_models import PersonSearchCandidate, PersonSearchPlan, PersonSearchRequest


class BackendAdapterConfig(Model):
    max_record_calls: int = Field(default=10, ge=1, le=50, strict=True)
    operation_timeout_seconds: float = Field(default=120, gt=0, le=300, allow_inf_nan=False)


class AdapterRelevance(Model):
    score: float = Field(ge=0, le=100, allow_inf_nan=False)
    algorithm_version: Literal["b-04.5-1"] = "b-04.5-1"
    configuration_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    positives: tuple[RelevanceFactor, ...] = ()
    negatives: tuple[RelevanceFactor, ...] = ()
    missing: tuple[RelevanceFactor, ...] = ()
    uncertain: tuple[RelevanceFactor, ...] = ()
    explanation: str = "Search relevance within the retrieved pool; not an identity probability."


class ExternalPersonCandidate(Model):
    kind: Literal["external_record"] = "external_record"
    identity_status: Literal["unassessed"] = "unassessed"
    review_required: Literal[True] = True
    extraction: OpenListExtraction
    relevance: AdapterRelevance
    retrieved_by: tuple[str, ...] = Field(min_length=1, max_length=8)

    @property
    def source(self) -> OpenListReference:
        return self.extraction.record.source

    @model_validator(mode="after")
    def person_only(self):
        if self.extraction.classification != "person":
            raise ValueError("A candidate must have a single supported subject template")
        return self


class AdapterFailure(Model):
    stage: Literal["retrieval", "content", "extraction", "refinement"]
    error: OpenListError
    source: OpenListReference | None = None


class ExcludedPage(Model):
    source: OpenListReference
    classification: Literal["not_person", "unsupported", "ambiguous", "malformed"]
    issues: tuple[str, ...] = ()


class BackendSearchResult(Model):
    schema_version: Literal["b-04.5"] = "b-04.5"
    plan: PersonSearchPlan
    items: tuple[ExternalPersonCandidate, ...] = Field(max_length=50)
    status: Literal["complete", "partial", "failed"]
    errors: tuple[AdapterFailure, ...] = ()
    pending: tuple[PersonSearchCandidate, ...] = Field(default=(), max_length=50)
    excluded: tuple[ExcludedPage, ...] = Field(default=(), max_length=50)
    search_calls: int = Field(ge=0, le=16)
    record_calls: int = Field(ge=0, le=50)
    truncated: bool = False
    limitations: tuple[str, ...] = ()
    review_required: Literal[True] = True
    ordering: Literal["score_desc_then_source_id"] = "score_desc_then_source_id"

    @model_validator(mode="after")
    def coherent(self):
        ids = [item.source.source_id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate external pages")
        pending_ids = [item.source.source_id for item in self.pending]
        excluded_ids = [item.source.source_id for item in self.excluded]
        all_ids = ids + pending_ids + excluded_ids
        if len(all_ids) != len(set(all_ids)):
            raise ValueError("A page must occur in only one disposition")
        if list(self.items) != sorted(
            self.items, key=lambda item: (-item.relevance.score, item.source.source_id)
        ):
            raise ValueError("Candidate order differs from the advertised relevance order")
        expected = (
            "failed"
            if self.errors and not (self.items or self.pending or self.excluded)
            else "partial"
            if self.truncated or self.errors
            else "complete"
        )
        if self.status != expected:
            raise ValueError("Status must distinguish failed retrieval from an empty success")
        if self.errors and not self.truncated:
            raise ValueError("Failures leave the operation incomplete")
        return self


class BackendOpenListAdapter(Protocol):
    async def search(self, request: PersonSearchRequest) -> BackendSearchResult: ...
    async def get_record(self, request: OpenListRecordRequest) -> OpenListExtraction: ...

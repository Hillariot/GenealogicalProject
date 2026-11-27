"""B-04.3 candidate search data; semantic criteria remain explicitly unverified."""

from typing import Literal

from genealogy_matching.names import NormalizedName
from genealogy_search.combined import PlaceCriterion, TextCriterion
from genealogy_search.models import DateFilter, Model, SearchQuery
from pydantic import Field, model_validator

from .models import OpenListError, OpenListHit, OpenListSearchRequest


class PersonPlaceCriterion(PlaceCriterion):
    semantic: Literal["birth", "residence", "origin", "death", "event", "document", "unspecified"]
    requirement: Literal["preferred"] = "preferred"


class PersonCharacteristic(TextCriterion):
    text: str = Field(min_length=1, max_length=512)
    matching_mode: Literal["normal"] = "normal"
    requirement: Literal["preferred"] = "preferred"


class PersonSearchRequest(Model):
    schema_version: Literal["b-04.3"] = "b-04.3"
    criteria: SearchQuery
    places: tuple[PersonPlaceCriterion, ...] = Field(default=(), max_length=12)
    characteristics: tuple[PersonCharacteristic, ...] = Field(default=(), max_length=12)

    @model_validator(mode="after")
    def existing_query_rules(self):
        OpenListSearchRequest(criteria=self.criteria)
        if self.criteria.mode != "normal":
            raise ValueError("Person candidate retrieval supports normal mode only")
        if self.criteria.text and len(self.criteria.text) > 512:
            raise ValueError("Person search text is limited to 512 characters")
        return self


class PersonSearchConfig(Model):
    max_queries: int = Field(default=4, ge=1, le=8, strict=True)
    max_page_calls: int = Field(default=6, ge=1, le=16, strict=True)
    page_size: int = Field(default=10, ge=1, le=50, strict=True)
    max_candidates: int = Field(default=20, ge=1, le=50, strict=True)
    max_inspected_hits: int = Field(default=100, ge=1, le=500, strict=True)
    approximate_years: int = Field(default=3, ge=0, le=100, strict=True)
    operation_timeout_seconds: float = Field(default=60, gt=0, le=300, allow_inf_nan=False)


class NormalizedPlace(Model):
    criterion: PersonPlaceCriterion
    normalized: NormalizedName


class NormalizedDate(Model):
    criterion: DateFilter
    interval: tuple[tuple[int, int, int], tuple[int, int, int]] | None


class PersonSearchProbe(Model):
    text: str = Field(min_length=1, max_length=4096)
    basis: str = Field(min_length=1, max_length=1024)


class PersonSearchPlan(Model):
    request: PersonSearchRequest
    names: dict[str, NormalizedName]
    places: tuple[NormalizedPlace, ...]
    dates: tuple[NormalizedDate, ...]
    characteristics: tuple[NormalizedName, ...]
    probes: tuple[PersonSearchProbe, ...] = Field(min_length=1, max_length=8)
    pending_checks: tuple[str, ...]
    expansion_limited: bool
    limitations: tuple[str, ...] = ()


class PersonSearchCandidate(OpenListHit):
    retrieved_by: tuple[str, ...] = Field(min_length=1, max_length=8)
    pending_checks: tuple[str, ...]
    content_check: Literal["pending"] = "pending"
    identity_status: Literal["unassessed"] = "unassessed"


class PersonSearchResult(Model):
    schema_version: Literal["b-04.3"] = "b-04.3"
    plan: PersonSearchPlan
    items: tuple[PersonSearchCandidate, ...] = Field(max_length=50)
    error: OpenListError | None = None
    search_calls: int = Field(ge=0, le=16)
    inspected_hits: int = Field(ge=0, le=500)
    duplicate_hits: int = Field(ge=0, le=500)
    truncated: bool
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def unique_sources(self):
        if self.error is not None and not self.truncated:
            raise ValueError("A partial retrieval failure must mark the result incomplete")
        keys = [(item.source.site, item.source.page_id) for item in self.items]
        if len(keys) != len(set(keys)):
            raise ValueError("A person search result must contain unique external pages")
        return self

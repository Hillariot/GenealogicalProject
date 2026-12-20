"""HTTP projection of C-03.5; shared contracts and the search model stay unchanged."""

import base64
import json
import re
from typing import Literal

from genealogy_matching.models import Identifier
from genealogy_search import CombinedHit, CombinedQuery, CombinedResult
from genealogy_search.fulltext import prepare_text
from genealogy_search.models import Model, SearchQuery
from pydantic import Field, TypeAdapter, field_validator, model_validator


class WordSearchRequest(Model):
    """Existing C-03.3 prefix retrieval: all words, with the last word incomplete."""

    text: str = Field(min_length=3, max_length=10000)
    document_id: Identifier | None = None
    source_id: Identifier | None = None
    document_type: Literal["newspaper", "metric_book", "revision_list", "other"] | None = None
    include_stale: bool = False
    limit: int = Field(default=20, ge=1, le=50)
    cursor: str | None = Field(default=None, min_length=1, max_length=2048)

    def search_query(self):
        return SearchQuery.model_validate(self.model_dump(exclude={"cursor"}))

    @model_validator(mode="after")
    def valid(self):
        prepare_text(self.search_query(), prefix=True)
        return self


class ArchiveSearchRequest(CombinedQuery):
    """All filters retain C-03.5 required/preferred semantics.

    Fuzzy applies to names only. The supported sort is bounded-pool relevance
    with deterministic source/version/occurrence tie breakers.
    """

    cursor: str | None = Field(default=None, min_length=1, max_length=2048)
    sort: Literal["score_desc"] = "score_desc"

    @field_validator("cursor")
    @classmethod
    def valid_cursor(cls, value):
        if value is None:
            return value
        try:
            version, pool, snapshot, offset = json.loads(
                base64.b64decode(value, altchars=b"-_", validate=True)
            )
            if (
                not isinstance(version, str)
                or not isinstance(pool, str)
                or not re.fullmatch(r"[a-f0-9]{64}", pool)
                or not isinstance(snapshot, str)
                or not re.fullmatch(r"[a-f0-9]{64}", snapshot)
                or type(offset) is not int
                or not 0 <= offset <= 2000
            ):
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid archive search cursor") from exc
        return value

    @model_validator(mode="after")
    def bounded_references(self):
        identifiers = [c.value for c in self.sources if c.field in {"document_id", "source_id"}]
        identifiers.extend(c.mention_id for c in self.relatives)
        for value in identifiers:
            TypeAdapter(Identifier).validate_python(value)
            if len(value) > 200:
                raise ValueError("Source and mention identifiers are limited to 200 characters")
        for criterion in self.sources:
            if criterion.field == "document_type" and criterion.value not in {
                "newspaper",
                "metric_book",
                "revision_list",
                "other",
            }:
                raise ValueError("Unsupported document type")
        for criterion in self.dates:
            if any(
                len(v) > 512 for v in criterion.date.model_dump().values() if isinstance(v, str)
            ):
                raise ValueError("Date values are limited to 512 characters")
        return self

    def search_query(self):
        return CombinedQuery.model_validate(self.model_dump(exclude={"cursor", "sort"}))


class MatchReviewNavigation(Model):
    state: Literal["ocr_only", "mention_pair_review", "stale_evidence"]
    can_decide_hit: Literal[False] = False
    mention_url: str | None = None
    matches_url: str | None = None
    explanation: str


class ArchiveSearchHit(CombinedHit):
    hit_id: str
    document_url: str
    document_api_url: str
    extraction_url: str | None
    match_review: MatchReviewNavigation


class ArchiveSearchResponse(CombinedResult):
    items: tuple[ArchiveSearchHit, ...]
    has_more: bool
    algorithm_version: Literal["c-03.5-1"] = "c-03.5-1"
    parameters: CombinedQuery
    sort: Literal["score_desc"] = "score_desc"

"""B-04.1 local contracts. These are not observed MediaWiki wire responses."""

import hashlib
from typing import Annotated, Literal

from genealogy_matching.models import Digest, HistoricalDate, Identifier, UncertainValue
from genealogy_search.models import Model, SearchQuery
from pydantic import (
    AwareDatetime,
    Field,
    HttpUrl,
    StringConstraints,
    field_validator,
    model_validator,
)

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
PageID = Annotated[int, Field(gt=0, strict=True)]


class OpenListSearchRequest(Model):
    schema_version: Literal["b-04.1"] = "b-04.1"
    criteria: SearchQuery
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)

    @model_validator(mode="after")
    def external_query(self):
        # Revalidate C's models at this boundary, including copied instances.
        query = SearchQuery.model_validate(self.criteria.model_dump())
        if any((query.document_id, query.source_id, query.document_type, query.include_stale)):
            raise ValueError("Local archive filters cannot be applied to Open List")
        if any(relative.mention_id for relative in query.relatives):
            raise ValueError("Local mention IDs cannot identify external relatives")
        if query.offset or query.sort != "score_desc":
            raise ValueError("Open List uses an opaque cursor and upstream relevance order")
        if query.limit > 50:
            raise ValueError("Open List result pages are limited locally to 50 items")
        return self


class OpenListReference(Model):
    provider: Literal["openlist"] = "openlist"
    site: Literal["ru.openlist.wiki"] = "ru.openlist.wiki"
    page_id: PageID
    title: Label
    url: HttpUrl

    @field_validator("url")
    @classmethod
    def public_page_url(cls, value: HttpUrl) -> HttpUrl:
        if (
            value.scheme != "https"
            or value.host != "ru.openlist.wiki"
            or value.port not in (None, 443)
            or value.username is not None
            or value.password is not None
        ):
            raise ValueError("Expected a public HTTPS Open List page URL without credentials")
        return value

    @property
    def source_id(self) -> str:
        """Stable local reference, independent of names and page renames."""
        return f"openlist:ru:{self.page_id}"


class OpenListHit(Model):
    source: OpenListReference
    # Plain text, never trusted HTML. A snippet is not an identity decision.
    snippet: str | None = Field(default=None, max_length=10000)
    review_required: Literal[True] = True
    limitations: tuple[Label, ...] = ()


class OpenListSearchResult(Model):
    schema_version: Literal["b-04.1"] = "b-04.1"
    items: tuple[OpenListHit, ...] = Field(max_length=50)
    next_cursor: str | None = Field(default=None, min_length=1, max_length=4096)
    # Also covers budget exhaustion without a continuation cursor.
    truncated: bool = False
    limitations: tuple[Label, ...] = ()

    @model_validator(mode="after")
    def page_consistency(self):
        ids = [item.source.page_id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate external page IDs")
        if self.next_cursor is not None and not self.truncated:
            raise ValueError("A continuing result cannot be complete")
        if self.truncated and self.next_cursor is None and not self.limitations:
            raise ValueError("Explain truncation when no continuation is available")
        return self


class OpenListRecordRequest(Model):
    page_id: PageID | None = None
    revision_id: PageID | None = None
    title: Label | None = None

    @model_validator(mode="after")
    def single_page(self):
        if (self.page_id is None) == (self.title is None):
            raise ValueError("Select exactly one page ID or title")
        if self.title is not None and any(c in self.title for c in "|\x00\r\n"):
            raise ValueError("Expected a single valid page title")
        return self


class ExternalAssertion(Model):
    """One proposed value; repeated predicates retain conflicting alternatives."""

    id: Identifier
    predicate: Label
    value: UncertainValue | HistoricalDate
    quote: str = Field(min_length=1, max_length=10000)
    contradicts_ids: tuple[Identifier, ...] = ()
    status: Literal["proposed"] = "proposed"


class OpenListRecord(Model):
    schema_version: Literal["b-04.1"] = "b-04.1"
    source: OpenListReference
    revision_id: PageID
    retrieved_at: AwareDatetime
    revision_timestamp: AwareDatetime | None = None
    namespace: int | None = Field(default=None, ge=-2, strict=True)
    content_format: Literal["wikitext"] = "wikitext"
    content: str = Field(max_length=2000000)
    content_sha256: Digest
    assertions: tuple[ExternalAssertion, ...] = Field(default=(), max_length=1000)
    # Preserve the upstream attribution verbatim when available; unknown stays null.
    attribution: str | None = Field(default=None, max_length=10000)
    review_required: Literal[True] = True
    limitations: tuple[Label, ...] = ()

    @model_validator(mode="after")
    def provenance(self):
        if hashlib.sha256(self.content.encode("utf-8")).hexdigest() != self.content_sha256:
            raise ValueError("Content checksum differs from the exact UTF-8 wikitext")
        ids = {assertion.id for assertion in self.assertions}
        if len(ids) != len(self.assertions):
            raise ValueError("Duplicate assertion IDs")
        for assertion in self.assertions:
            if assertion.quote not in self.content:
                raise ValueError("Assertion quote is absent from the revision content")
            if assertion.id in assertion.contradicts_ids or not set(
                assertion.contradicts_ids
            ).issubset(ids):
                raise ValueError("Contradictions must refer to other assertions in this revision")
        return self


ErrorCode = Literal[
    "unsupported_query",
    "unavailable",
    "timeout",
    "rate_limited",
    "maxlag",
    "forbidden",
    "not_found",
    "revision_unavailable",
    "invalid_response",
    "api_error",
]


class OpenListError(Model):
    schema_version: Literal["b-04.1"] = "b-04.1"
    code: ErrorCode
    message: Label
    retryable: bool = False
    retry_after_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    http_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    upstream_code: Label | None = None

    @model_validator(mode="after")
    def retry_policy(self):
        if self.retry_after_seconds is not None and not self.retryable:
            raise ValueError("A retry delay requires a retryable failure")
        return self

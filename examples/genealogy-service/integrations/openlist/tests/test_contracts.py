import hashlib
from datetime import UTC, datetime

import pytest
from genealogy_api.services.openlist import OpenListQuery, OpenListSource, OpenListUnavailable
from genealogy_matching.models import HistoricalDate, UncertainValue
from genealogy_openlist import (
    ExternalAssertion,
    OpenListAdapterError,
    OpenListError,
    OpenListHit,
    OpenListRecord,
    OpenListReference,
    OpenListSearchRequest,
    OpenListSearchResult,
)
from genealogy_openlist.backend import BackendOpenListProvider
from genealogy_search.contracts import SearchCapabilities
from genealogy_search.models import DateFilter, RelativeFilter, SearchQuery
from pydantic import ValidationError


def finish(coroutine):
    """Fake adapters never suspend: exercise await without Windows socketpair I/O."""
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    finally:
        coroutine.close()
    raise AssertionError("A contract-only fake unexpectedly suspended")


def reference(**changes):
    data = dict(page_id=42, title="Synthetic record", url="https://ru.openlist.wiki/Synthetic")
    return OpenListReference(**(data | changes))


def record(**changes):
    # Synthetic normalized contract data, NOT a captured upstream response.
    content = "Birth: about 1900; alternative: 1901; birthplace unknown."
    data = dict(
        source=reference(),
        revision_id=7,
        retrieved_at=datetime(2026, 11, 27, tzinfo=UTC),
        content=content,
        content_sha256=hashlib.sha256(content.encode()).hexdigest(),
    )
    return OpenListRecord(**(data | changes))


def test_reuses_search_dates_and_keeps_independent_features():
    date = HistoricalDate(precision="approximate", value="1900", original="about 1900")
    query = SearchQuery(
        surname="Petrov",
        dates=(DateFilter(semantic="birth", date=date),),
        place="Kazan",
        relatives=(RelativeFilter(relationship="father", given_name="Ivan"),),
    )
    request = OpenListSearchRequest(criteria=query)
    assert request.criteria == query
    assert request.criteria.dates[0].date.precision == "approximate"
    assert OpenListSearchRequest(criteria=SearchQuery(place="Kazan")).criteria.place == "Kazan"


@pytest.mark.parametrize(
    "query",
    [
        dict(text="test", document_id="doc-1"),
        dict(text="test", source_id="source-1"),
        dict(text="test", document_type="newspaper"),
        dict(text="test", include_stale=True),
        dict(text="test", offset=1),
        dict(text="test", sort="source_asc"),
        dict(text="test", limit=51),
        dict(relatives=(RelativeFilter(relationship="father", mention_id="local-1"),)),
    ],
)
def test_rejects_local_semantics_in_external_query(query):
    with pytest.raises(ValidationError):
        OpenListSearchRequest(criteria=SearchQuery(**query))


def test_existing_empty_query_validation_is_retained():
    with pytest.raises(ValidationError):
        OpenListSearchRequest(criteria={})


@pytest.mark.parametrize(
    "url",
    [
        "http://ru.openlist.wiki/Synthetic",
        "https://user:pass@ru.openlist.wiki/Synthetic",
        "https://ru.openlist.wiki.evil.example/Synthetic",
        "https://ru.openlist.wiki:8443/Synthetic",
    ],
)
def test_source_urls_are_public_openlist_references(url):
    with pytest.raises(ValidationError):
        reference(url=url)


def test_reference_identity_does_not_depend_on_title():
    assert reference().source_id == reference(title="Renamed record").source_id
    assert OpenListSource(id=reference().source_id, title="Title", url=reference().url).id == (
        "openlist:ru:42"
    )


def test_record_retains_conflicting_and_unknown_values_with_revision_evidence():
    facts = (
        ExternalAssertion(
            id="birth-a",
            predicate="birth_date",
            value=HistoricalDate(
                precision="approximate", value="1900", original="about 1900", calendar="julian"
            ),
            quote="about 1900",
            contradicts_ids=("birth-b",),
        ),
        ExternalAssertion(
            id="birth-b",
            predicate="birth_date",
            value=HistoricalDate(precision="exact", value="1901"),
            quote="1901",
        ),
        ExternalAssertion(
            id="place",
            predicate="birth_place",
            value=UncertainValue(original="birthplace unknown"),
            quote="birthplace unknown",
        ),
    )
    result = record(assertions=facts)
    restored = OpenListRecord.model_validate_json(result.model_dump_json())
    assert restored == result
    assert restored.assertions[0].value.calendar == "julian"
    assert restored.assertions[2].value.precision == "unknown"
    assert result.review_required is True


@pytest.mark.parametrize(
    "changes",
    [
        dict(content_sha256="0" * 64),
        dict(retrieved_at=datetime(2026, 11, 27)),
        dict(revision_id=True),
        dict(review_required=False),
        dict(person_id="person-1"),
        dict(
            assertions=(
                ExternalAssertion(
                    id="a", predicate="name", value=UncertainValue(), quote="absent quote"
                ),
            )
        ),
        dict(
            assertions=(
                ExternalAssertion(
                    id="a",
                    predicate="name",
                    value=UncertainValue(),
                    quote="Birth",
                    contradicts_ids=("absent-id",),
                ),
            )
        ),
    ],
)
def test_rejects_invalid_provenance_and_automatic_identity(changes):
    with pytest.raises(ValidationError):
        record(**changes)


def test_continuation_and_budget_truncation_are_explicit():
    assert OpenListSearchResult(items=()).truncated is False
    with pytest.raises(ValidationError):
        OpenListSearchResult(items=(), next_cursor="opaque")
    with pytest.raises(ValidationError):
        OpenListSearchResult(items=(), truncated=True)
    assert (
        OpenListSearchResult(
            items=(), truncated=True, limitations=("Local budget exhausted",)
        ).next_cursor
        is None
    )


def test_error_retains_retry_information_even_for_http_200_maxlag():
    error = OpenListError(
        code="maxlag",
        message="Upstream is busy",
        http_status=200,
        retryable=True,
        retry_after_seconds=5,
        upstream_code="maxlag",
    )
    assert OpenListAdapterError(error).error == error
    with pytest.raises(ValidationError):
        OpenListError(code="timeout", message="Timeout", retry_after_seconds=5)
    with pytest.raises(ValidationError):
        OpenListError(
            code="timeout", message="Timeout", retryable=True, retry_after_seconds=float("inf")
        )


class FakeAdapter:
    capabilities = SearchCapabilities(modes=("normal",), fields=("text",))

    async def search(self, request):
        self.request = request
        return OpenListSearchResult(items=(OpenListHit(source=reference()),))


def test_backend_facade_uses_existing_dtos_and_no_identity_write():
    adapter = FakeAdapter()
    provider = BackendOpenListProvider(adapter)
    sources = finish(provider.search(OpenListQuery(name="Synthetic", limit=1)))
    assert sources == [
        OpenListSource(
            id="openlist:ru:42", title="Synthetic record", url="https://ru.openlist.wiki/Synthetic"
        )
    ]
    assert adapter.request.criteria == SearchQuery(text="Synthetic", limit=1)


def test_backend_facade_maps_adapter_failure_to_existing_unavailability():
    class FailedAdapter(FakeAdapter):
        async def search(self, request):
            raise OpenListAdapterError(
                OpenListError(code="rate_limited", message="Slow down", retryable=True)
            )

    with pytest.raises(OpenListUnavailable):
        finish(BackendOpenListProvider(FailedAdapter()).search(OpenListQuery(name="Synthetic")))


def test_backend_facade_checks_capabilities_before_retrieval():
    adapter = FakeAdapter()
    adapter.capabilities = SearchCapabilities(modes=(), fields=())
    with pytest.raises(OpenListUnavailable):
        finish(BackendOpenListProvider(adapter).search(OpenListQuery(name="Synthetic")))
    assert not hasattr(adapter, "request")

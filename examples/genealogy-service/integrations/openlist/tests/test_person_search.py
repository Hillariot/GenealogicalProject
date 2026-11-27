"""Offline candidate search tests: real C normalization and synthetic provider records."""

import asyncio

import pytest
from genealogy_matching import HistoricalDate
from genealogy_openlist import (
    OpenListAdapterError,
    OpenListError,
    OpenListHit,
    OpenListReference,
    OpenListSearchResult,
)
from genealogy_openlist.person_models import (
    PersonCharacteristic,
    PersonPlaceCriterion,
    PersonSearchConfig,
    PersonSearchRequest,
)
from genealogy_openlist.person_search import OpenListPersonSearch
from genealogy_search.models import DateFilter, SearchQuery
from pydantic import ValidationError


def hit(page_id, **changes):
    return OpenListHit(
        source=OpenListReference(
            page_id=page_id,
            title=f"Record {page_id}",
            url=f"https://ru.openlist.wiki/Record_{page_id}",
        ),
        **changes,
    )


class Provider:
    def __init__(self, batches=()):
        self.batches = list(batches)
        self.requests = []

    async def search(self, request):
        self.requests.append(request)
        if not self.batches:
            return OpenListSearchResult(items=())
        value = self.batches.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    async def get_record(self, request):
        raise AssertionError("B-04.3 must not download page contents")


def request(**criteria):
    return PersonSearchRequest(criteria=SearchQuery(**({"surname": "Иванов"} | criteria)))


def run(offline, service, query):
    return offline.run_until_complete(service.search(query))


@pytest.mark.parametrize(
    "names,expected",
    [
        (dict(surname="Иванов", given_name="Иван", patronymic="Петрович"), "иванов иван петрович"),
        (dict(surname="Иванов"), "иванов"),
        (dict(given_name="Иван"), "иван"),
        (dict(patronymic="Петрович"), "петрович"),
        (dict(surname="Иванов", patronymic="Петрович"), "иванов петрович"),
        (dict(surname="Иванов", given_name="И."), "иванов и"),
        (dict(text="Иванов Иван Петрович"), "иванов иван петрович"),
    ],
)
def test_complete_and_partial_names_are_normalized_without_filling_missing_parts(
    offline, names, expected
):
    provider = Provider([OpenListSearchResult(items=(hit(1),))])
    service = OpenListPersonSearch(provider)
    result = run(offline, service, PersonSearchRequest(criteria=SearchQuery(**names)))
    assert provider.requests[0].criteria.text == expected
    assert result.items[0].identity_status == "unassessed"
    assert result.items[0].review_required
    assert result.items[0].content_check == "pending"
    assert result.plan.request.criteria.model_dump() == SearchQuery(**names).model_dump()
    assert "name" in result.items[0].pending_checks


def test_historical_yo_and_dictionary_variants_reuse_c01_and_are_bounded(offline):
    query = request(surname="Пѣтровъ", given_name="Іоаннъ", patronymic="Фёдорович")
    service = OpenListPersonSearch(Provider(), PersonSearchConfig(max_queries=8))
    plan = service.plan(query)
    assert plan.probes[0].text == "петров иоанн федорович"
    assert any("иван" in p.text for p in plan.probes)
    assert any("ѣ" in p.text for p in plan.probes)
    assert plan.names["surname"].original == "Пѣтровъ"
    assert plan.names["given_name"].normalizer_version.startswith("ru-search-")
    assert len(plan.probes) <= 8
    assert plan.names["surname"].transformations


def test_ocr_spelling_hypotheses_are_reused_without_fuzzy_vocabulary_expansion():
    plan = OpenListPersonSearch(Provider(), PersonSearchConfig(max_queries=8)).plan(
        request(surname="Иванoв")
    )
    assert any("иванов" in probe.text for probe in plan.probes)
    assert any("ocr" in probe.basis for probe in plan.probes)


def test_user_alternative_names_do_not_generate_cartesian_requests(offline):
    query = request(alternative_spellings=tuple(f"Петров {i}" for i in range(32)))
    provider = Provider()
    service = OpenListPersonSearch(provider, PersonSearchConfig(max_queries=3))
    result = run(offline, service, query)
    assert result.search_calls == len(provider.requests) == 3
    assert result.plan.expansion_limited and result.truncated
    assert len({r.criteria.text.casefold() for r in provider.requests}) == 3
    assert (
        result.plan.request.criteria.alternative_spellings == query.criteria.alternative_spellings
    )


def test_additional_hints_retain_date_semantics_and_never_become_hard_filters(offline):
    birth = DateFilter(
        semantic="birth",
        date=HistoricalDate(
            precision="approximate", value="1900", original="около 1900", calendar="julian"
        ),
    )
    death = DateFilter(
        semantic="death", date=HistoricalDate(precision="range", earliest="1937", latest="1939")
    )
    query = PersonSearchRequest(
        criteria=SearchQuery(surname="Иванов", dates=(birth, death)),
        places=(PersonPlaceCriterion(semantic="residence", value="  г. Казань  "),),
        characteristics=(PersonCharacteristic(text="учитель"),),
    )
    provider = Provider([OpenListSearchResult(items=(hit(1, snippet="Information insufficient"),))])
    result = run(offline, OpenListPersonSearch(provider, PersonSearchConfig(max_queries=8)), query)
    texts = [r.criteria.text for r in provider.requests]
    assert texts[0] == "иванов"  # broad baseline is always kept
    assert any("казань" in t for t in texts)
    assert any("учитель" in t for t in texts)
    assert any("1900" in t for t in texts)
    assert any("1937" in t for t in texts) and any("1939" in t for t in texts)
    assert result.plan.dates[0].interval == ((1897, 1, 1), (1903, 12, 31))
    assert result.plan.dates[0].criterion.date.calendar == "julian"
    assert result.plan.request.criteria.dates == (birth, death)
    assert result.items[0].source.page_id == 1  # no rejection using snippet/missing facts
    assert "dates[0]:birth" in result.items[0].pending_checks
    assert "places[0]:residence" in result.items[0].pending_checks
    assert "characteristics[0]" in result.items[0].pending_checks


@pytest.mark.parametrize("semantic", ["birth", "residence", "origin"])
def test_place_roles_and_original_values_are_preserved(semantic):
    query = PersonSearchRequest(
        criteria=SearchQuery(surname="Иванов"),
        places=(PersonPlaceCriterion(semantic=semantic, value="С.-Петербургъ"),),
    )
    plan = OpenListPersonSearch(Provider()).plan(query)
    assert plan.places[0].criterion.semantic == semantic
    assert plan.places[0].normalized.original == "С.-Петербургъ"
    assert plan.places[0].normalized.key == "с -петербург"
    assert any("с петербург" in p.text for p in plan.probes)


def test_nonnumeric_historical_date_remains_explicitly_pending():
    query = request(
        dates=(
            DateFilter(
                semantic="birth",
                date=HistoricalDate(precision="approximate", value="весна", original="весна"),
            ),
        )
    )
    plan = OpenListPersonSearch(Provider()).plan(query)
    assert plan.dates[0].interval is None
    assert plan.request.criteria.dates[0].date.value == "весна"
    assert "dates[0]:birth" in plan.pending_checks
    assert any("no numeric interval" in s for s in plan.limitations)


def test_generic_place_and_explicit_text_characteristics_are_used():
    plan = OpenListPersonSearch(Provider(), PersonSearchConfig(max_queries=8)).plan(
        request(place="Тверь", text="плотник")
    )
    assert plan.places[0].criterion.semantic == "unspecified"
    assert any("тверь" in p.text for p in plan.probes)
    assert any("плотник" in p.text for p in plan.probes)
    assert "text" in plan.pending_checks


def test_variant_only_and_place_only_anchors_are_bounded():
    service = OpenListPersonSearch(Provider())
    for criteria in (
        SearchQuery(alternative_spellings=("Петров Иван",)),
        SearchQuery(place="Казань"),
    ):
        plan = service.plan(PersonSearchRequest(criteria=criteria))
        assert plan.probes and len(plan.probes) <= service.config.max_queries


def test_empty_results_are_successful_and_do_not_claim_a_person_does_not_exist(offline):
    provider = Provider()
    result = run(offline, OpenListPersonSearch(provider), request())
    assert result.items == ()
    assert result.search_calls > 0
    assert all(r.criteria.text for r in provider.requests)
    assert any("unverified" in s for s in result.limitations)


def test_duplicates_across_name_variants_merge_retrieval_reasons_not_people(offline):
    provider = Provider(
        [
            OpenListSearchResult(items=(hit(1), hit(2))),
            OpenListSearchResult(items=(hit(1), hit(3))),
        ]
    )
    result = run(offline, OpenListPersonSearch(provider), request(given_name="Иоанн"))
    assert [i.source.page_id for i in result.items] == [1, 2, 3]
    assert result.duplicate_hits == 1
    assert len(result.items[0].retrieved_by) == 2
    assert all(i.identity_status == "unassessed" for i in result.items)


def test_pagination_is_bounded_and_keeps_limit_fixed_for_client_cursor(offline):
    provider = Provider(
        [
            OpenListSearchResult(items=(hit(1),), next_cursor="page-2", truncated=True),
            OpenListSearchResult(items=(hit(1), hit(2))),
        ]
    )
    config = PersonSearchConfig(max_queries=1, page_size=2, max_candidates=3)
    result = run(offline, OpenListPersonSearch(provider, config), request(limit=3))
    assert [i.source.page_id for i in result.items] == [1, 2]
    assert provider.requests[1].cursor == "page-2"
    assert provider.requests[0].criteria == provider.requests[1].criteria
    assert result.duplicate_hits == 1


def test_first_pages_of_variants_precede_continuation(offline):
    provider = Provider(
        [
            OpenListSearchResult(items=(hit(1),), next_cursor="page-2", truncated=True),
            OpenListSearchResult(items=(hit(2),)),
            OpenListSearchResult(items=()),
        ]
    )
    result = run(
        offline,
        OpenListPersonSearch(provider, PersonSearchConfig(max_page_calls=3)),
        request(given_name="Иоанн"),
    )
    assert provider.requests[0].cursor is None and provider.requests[1].cursor is None
    assert provider.requests[2].cursor == "page-2"
    assert result.search_calls == 3


@pytest.mark.parametrize(
    "config",
    [
        PersonSearchConfig(max_page_calls=1),
        PersonSearchConfig(max_candidates=1),
        PersonSearchConfig(max_inspected_hits=1),
    ],
)
def test_each_retrieval_budget_is_enforced(offline, config):
    provider = Provider([OpenListSearchResult(items=(hit(1),), next_cursor="more", truncated=True)])
    result = run(offline, OpenListPersonSearch(provider, config), request())
    assert result.search_calls == 1
    assert result.truncated
    assert result.inspected_hits <= config.max_inspected_hits
    assert len(result.items) <= config.max_candidates
    assert result.limitations


def test_repeated_cursor_is_not_followed_in_a_loop(offline):
    provider = Provider(
        [
            OpenListSearchResult(items=(), next_cursor="same", truncated=True),
            OpenListSearchResult(items=(), next_cursor="same", truncated=True),
        ]
    )
    with pytest.raises(OpenListAdapterError) as error:
        run(offline, OpenListPersonSearch(provider, PersonSearchConfig(max_queries=1)), request())
    assert error.value.error.code == "invalid_response"
    assert len(provider.requests) == 2


def test_service_failure_is_not_disguised_as_empty_or_partial_success(offline):
    failure = OpenListAdapterError(OpenListError(code="forbidden", message="Access denied"))
    provider = Provider([OpenListSearchResult(items=(hit(1),)), failure])
    with pytest.raises(OpenListAdapterError) as error:
        run(offline, OpenListPersonSearch(provider), request(given_name="Иоанн"))
    assert error.value is failure
    assert len(provider.requests) == 2


def test_timeout_cancels_retrieval_without_partial_success(offline):
    class SlowProvider(Provider):
        async def search(self, request):
            await asyncio.sleep(1)

    with pytest.raises(OpenListAdapterError) as error:
        run(
            offline,
            OpenListPersonSearch(
                SlowProvider(), PersonSearchConfig(operation_timeout_seconds=0.01)
            ),
            request(),
        )
    assert error.value.error.code == "timeout"


def test_cancellation_is_propagated(offline):
    class CancelledProvider(Provider):
        async def search(self, request):
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        run(offline, OpenListPersonSearch(CancelledProvider()), request())


@pytest.mark.parametrize(
    "criteria",
    [
        dict(mode="exact"),
        dict(mode="fuzzy"),
        dict(document_id="local-1"),
        dict(offset=1),
        dict(include_stale=True),
    ],
)
def test_unsupported_local_filters_and_modes_fail_validation(criteria):
    with pytest.raises(ValidationError):
        request(**criteria)


def test_dates_or_initials_alone_do_not_cause_unrestricted_scans(offline):
    service = OpenListPersonSearch(Provider())
    for criteria in (
        SearchQuery(given_name="И."),
        SearchQuery(
            dates=(
                DateFilter(semantic="birth", date=HistoricalDate(precision="exact", value="1900")),
            )
        ),
    ):
        with pytest.raises(OpenListAdapterError) as error:
            run(offline, service, PersonSearchRequest(criteria=criteria))
        assert error.value.error.code == "unsupported_query"
    assert service.provider.requests == []


def test_real_mediawiki_client_pipeline_deduplicates_paginated_results(offline):
    from test_client import Harness, page, pages, search_response

    harness = Harness(
        [
            search_response(42, 43, continuation=2),
            pages(page(42), page(43)),
            search_response(43, 44),
            pages(page(43), page(44)),
        ]
    )
    service = OpenListPersonSearch(
        harness.client, PersonSearchConfig(max_queries=1, page_size=2, max_candidates=3)
    )
    result = harness.run(offline, lambda: service.search(request(limit=3)))
    assert [item.source.page_id for item in result.items] == [42, 43, 44]
    assert result.inspected_hits == 4 and result.duplicate_hits == 1
    assert result.search_calls == 2
    assert all(r.method == "GET" for r in harness.calls)
    assert harness.queries[2].url.params["sroffset"] == "2"


def test_query_serialization_preserves_spellings_without_search_operators():
    plan = OpenListPersonSearch(Provider(), PersonSearchConfig(max_queries=8)).plan(
        request(surname="Пѣтровъ:-*", place="С.-Петербургъ")
    )
    assert plan.names["surname"].original == "Пѣтровъ:-*"
    assert any("ѣ" in p.text for p in plan.probes)
    assert all(not any(c in p.text for c in ':*"()-') for p in plan.probes)
    assert any("с петербург" in p.text for p in plan.probes)


def test_all_initials_need_an_informative_context():
    service = OpenListPersonSearch(Provider())
    with pytest.raises(OpenListAdapterError):
        service.plan(PersonSearchRequest(criteria=SearchQuery(given_name="И.", patronymic="П.")))
    plan = service.plan(
        PersonSearchRequest(criteria=SearchQuery(given_name="И.", patronymic="П.", place="Казань"))
    )
    assert plan.probes[0].text == "казань"
    assert plan.request.criteria.given_name == "И."
    assert "name" in plan.pending_checks


def test_duplicate_hint_probes_are_not_sent_repeatedly(offline):
    provider = Provider()
    query = PersonSearchRequest(
        criteria=SearchQuery(surname="Иванов", place="Казань"),
        places=(PersonPlaceCriterion(semantic="birth", value="Казань"),),
        characteristics=(PersonCharacteristic(text="КАЗАНЬ"),),
    )
    result = run(offline, OpenListPersonSearch(provider), query)
    texts = [r.criteria.text for r in provider.requests]
    assert len(texts) == len(set(texts))
    assert len(result.plan.places) == 2  # semantic roles are still distinct
    assert result.plan.request == query


def test_normalized_context_and_uncertainty_survive_serialization(offline):
    from genealogy_openlist.person_models import PersonSearchResult

    query = PersonSearchRequest(
        criteria=SearchQuery(
            surname="Петровъ",
            dates=(
                DateFilter(
                    semantic="birth",
                    date=HistoricalDate(
                        precision="range", earliest="1890", latest="1900", calendar="unknown"
                    ),
                ),
            ),
        ),
        places=(PersonPlaceCriterion(semantic="origin", value="Казань"),),
    )
    result = run(offline, OpenListPersonSearch(Provider()), query)
    restored = PersonSearchResult.model_validate_json(result.model_dump_json())
    assert restored == result
    assert restored.plan.request.criteria.dates[0].date.precision == "range"


def test_provider_cannot_exceed_a_page_budget(offline):
    provider = Provider([OpenListSearchResult(items=(hit(1), hit(2)))])
    service = OpenListPersonSearch(provider, PersonSearchConfig(page_size=1))
    with pytest.raises(OpenListAdapterError) as error:
        run(offline, service, request())
    assert error.value.error.code == "invalid_response"
    assert len(provider.requests) == 1


def test_preferred_context_cannot_masquerade_as_an_applied_required_filter():
    with pytest.raises(ValidationError):
        PersonPlaceCriterion(semantic="birth", value="Казань", requirement="required")
    with pytest.raises(ValidationError):
        PersonCharacteristic(text="учитель", requirement="required")

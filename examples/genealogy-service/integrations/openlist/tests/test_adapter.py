"""B-04.5 integration tests: actual HTTP client/search/parser, synthetic wire data, no network."""

import asyncio
import copy
import hashlib
import sqlite3
from pathlib import Path

import httpx
import pytest
from genealogy_matching.models import HistoricalDate
from genealogy_openlist.adapter import OpenListBackendAdapter
from genealogy_openlist.backend_models import BackendAdapterConfig, BackendSearchResult
from genealogy_openlist.extraction import OpenListRecordExtractor
from genealogy_openlist.extraction_profile import ExtractionLimits
from genealogy_openlist.extraction_projection import to_matching_dataset, to_shared_components
from genealogy_openlist.models import OpenListRecordRequest
from genealogy_openlist.person_models import (
    PersonCharacteristic,
    PersonPlaceCriterion,
    PersonSearchConfig,
    PersonSearchRequest,
)
from genealogy_search.models import DateFilter, SearchQuery
from test_client import Harness, page, pages, revision, search_response
from test_extraction import record

NAME = "{{Формуляр|фамилия=Иванов|имя=Иван|отчество=Петрович"
CARD = NAME + "|дата рождения=1900|место рождения=Казань|профессия=учитель}}"


def query(**changes):
    return PersonSearchRequest(
        criteria=SearchQuery(**({"surname": "Иванов", "limit": 3} | changes))
    )


def adapter(h, **kwargs):
    search_config = kwargs.pop(
        "search_config",
        PersonSearchConfig(max_queries=1, max_page_calls=3, page_size=3, max_candidates=3),
    )
    return OpenListBackendAdapter(h.client, search_config=search_config, **kwargs)


def replies(contents):
    ids = tuple(contents)
    return [
        search_response(*ids),
        pages(*(page(i) for i in ids)),
        *(
            pages(page(i, revisions=[revision(revid=7 + i, content=text)]))
            for i, text in contents.items()
        ),
    ]


def test_full_chain_ranks_and_preserves_external_evidence(offline):
    h = Harness(
        replies(
            {
                1: "{{Формуляр|фамилия=Петров|дата рождения=1890|место рождения=Москва}}",
                2: CARD,
                3: "{{Формуляр|фамилия=Иванов|дата рождения=неизвестно}}",
            }
        )
    )
    request = query(
        given_name="Иван",
        patronymic="Петрович",
        dates=(DateFilter(semantic="birth", date=HistoricalDate(value="1900", precision="exact")),),
    )
    request = request.model_copy(
        update={
            "places": (PersonPlaceCriterion(semantic="birth", value="Казань"),),
            "characteristics": (PersonCharacteristic(text="учитель"),),
        }
    )
    before = request.model_dump(mode="json")
    result = h.run(offline, lambda: adapter(h).search(request))
    assert [x.source.page_id for x in result.items] == [2, 3, 1]
    best = result.items[0]
    assert best.kind == "external_record" and best.identity_status == "unassessed"
    assert best.review_required and best.extraction.record.review_required
    assert best.source.source_id == "openlist:ru:2"
    assert str(best.source.url).startswith("https://ru.openlist.wiki/")
    assert best.extraction.record.revision_id == 9
    assert best.relevance.positives and best.relevance.uncertain
    assert result.items[-1].relevance.negatives
    assert result.items[1].relevance.missing
    assert result.search_calls == 1 and result.record_calls == 3
    assert request.model_dump(mode="json") == before
    assert BackendSearchResult.model_validate_json(result.model_dump_json()) == result
    dataset = to_matching_dataset(best.extraction)
    assert all(m.person_id is None for m in dataset.mentions)
    assert to_shared_components(best.extraction)["source"]["kind"] == "openlist"


@pytest.mark.parametrize(
    "criteria",
    [
        {"surname": "Иванов"},
        {"given_name": "Иван"},
        {"patronymic": "Петрович"},
        {"surname": "Иванов", "given_name": "Иван", "patronymic": "Петрович"},
    ],
)
def test_partial_and_full_names_use_explicit_fields(offline, criteria):
    h = Harness(replies({1: CARD}))
    request = PersonSearchRequest(criteria=SearchQuery(**criteria))
    result = h.run(offline, lambda: adapter(h).search(request))
    assert result.items[0].relevance.score == 40
    assert not result.items[0].relevance.negatives


def test_same_names_on_distinct_pages_are_not_merged_and_ties_are_stable(offline):
    h = Harness(replies({2: CARD, 1: CARD}))
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert [i.source.page_id for i in result.items] == [1, 2]
    assert all(i.identity_status == "unassessed" for i in result.items)


def test_name_in_title_or_other_person_biography_does_not_match_subject(offline):
    h = Harness(replies({1: "{{Формуляр|дата рождения=1900}}\n==Биография==\nБрат Иванов Иван."}))
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert result.items[0].relevance.score == 0
    assert result.items[0].relevance.missing
    assert not result.items[0].extraction.name_parts.surname


def test_explicit_full_name_and_alternative_are_or_hypotheses(offline):
    h = Harness(replies({1: "{{Формуляр|фио=Петров Иван Петрович}}"}))
    request = query(surname="Иванов", alternative_spellings=("Петров Иван Петрович",))
    result = h.run(offline, lambda: adapter(h).search(request))
    relevance = result.items[0].relevance
    assert relevance.score == pytest.approx(37.6)
    assert not relevance.negatives
    assert any("alternative" in f.criterion for f in relevance.uncertain)


def test_empty_search_is_success_not_upstream_failure(offline):
    h = Harness([search_response()])
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert result.status == "complete" and not result.items and not result.errors
    assert result.record_calls == 0 and len(h.queries) == 1


def test_duplicates_across_continuations_are_fetched_once(offline):
    h = Harness(
        [
            search_response(1, continuation=1),
            pages(page(1)),
            search_response(1, 2),
            pages(page(1), page(2)),
            pages(page(1, revisions=[revision(content=CARD)])),
            pages(page(2, revisions=[revision(content=CARD)])),
        ]
    )
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert result.search_calls == 2 and result.record_calls == 2
    assert {i.source.page_id for i in result.items} == {1, 2}


def test_missing_page_retains_other_results_and_structured_failure(offline):
    h = Harness(
        [
            search_response(1, 2),
            pages(page(1), page(2)),
            pages(page(1, revisions=[revision(content=CARD)])),
            pages(page(2, missing="")),
        ]
    )
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert result.status == "partial" and len(result.items) == 1
    assert result.errors[0].stage == "content" and result.errors[0].error.code == "not_found"
    assert result.errors[0].source.page_id == 2
    assert [i.source.page_id for i in result.pending] == [2]


@pytest.mark.parametrize(
    "status,code", [(429, "rate_limited"), (403, "forbidden"), (503, "unavailable")]
)
def test_upstream_restriction_stops_content_reads_and_preserves_partial_data(offline, status, code):
    h = Harness(
        [
            search_response(1, 2, 3),
            pages(page(1), page(2), page(3)),
            pages(page(1, revisions=[revision(content=CARD)])),
            httpx.Response(status, headers={"Retry-After": "12"}),
        ],
        config={"max_retries": 0},
    )
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert result.status == "partial" and result.record_calls == 2
    assert result.errors[0].error.code == code
    assert [i.source.page_id for i in result.pending] == [2, 3]
    assert len(result.items) == 1 and len(h.queries) == 4
    if status == 429:
        assert result.errors[0].error.retry_after_seconds == 12


def test_retrieval_failure_is_not_an_empty_success(offline):
    h = Harness([httpx.Response(503)], config={"max_retries": 0})
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert result.status == "failed" and not result.items
    assert result.errors[0].stage == "retrieval"
    assert result.record_calls == 0


def test_partial_retrieval_keeps_pending_references_and_stops_source_reads(offline):
    h = Harness(
        [
            search_response(1, continuation=1),
            pages(page(1)),
            httpx.Response(429, headers={"Retry-After": "60"}),
        ],
        config={"max_retries": 0},
    )
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert result.status == "partial" and not result.items
    assert [i.source.page_id for i in result.pending] == [1]
    assert result.errors[0].stage == "retrieval" and result.record_calls == 0


def test_record_call_budget_is_distinct_from_no_results(offline):
    h = Harness(
        [
            search_response(1, 2),
            pages(page(1), page(2)),
            pages(page(1, revisions=[revision(content=CARD)])),
        ]
    )
    result = h.run(
        offline, lambda: adapter(h, config=BackendAdapterConfig(max_record_calls=1)).search(query())
    )
    assert result.truncated and result.status == "partial" and result.record_calls == 1
    assert result.pending[0].source.page_id == 2


@pytest.mark.parametrize(
    "content,kind",
    [
        ("==Справка==\nТекст", "not_person"),
        ("{{НеизвестнаяКарточка|имя=Иван}}", "unsupported"),
        ("{{Формуляр}}{{Формуляр}}", "ambiguous"),
        ("{{Формуляр|имя=Иван", "malformed"),
    ],
)
def test_non_person_and_unsupported_pages_have_explicit_disposition(offline, content, kind):
    h = Harness(replies({1: content}))
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert not result.items and result.excluded[0].classification == kind
    assert not result.errors
    assert result.truncated == (kind != "not_person")


def test_extraction_error_does_not_hide_successful_pages(offline):
    h = Harness(replies({1: CARD, 2: "x" * 300}))
    extractor = OpenListRecordExtractor(limits=ExtractionLimits(max_input_characters=200))
    result = h.run(offline, lambda: adapter(h, extractor=extractor).search(query()))
    assert len(result.items) == 1 and result.status == "partial"
    assert result.errors[0].stage == "extraction"
    assert result.pending[0].source.page_id == 2


def test_source_internal_contradictions_survive_ranking(offline):
    h = Harness(replies({1: NAME + "|фамилия=Петров}}"}))
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert any(f.criterion == "source_contradiction" for f in result.items[0].relevance.negatives)
    assert (
        len([a for a in result.items[0].extraction.record.assertions if a.predicate == "surname"])
        == 2
    )


@pytest.mark.parametrize(
    "wanted,actual,expected",
    [
        (
            HistoricalDate(value="1900", precision="exact", calendar="gregorian"),
            "1900 г. н.ст.",
            "positive",
        ),
        (
            HistoricalDate(value="1900", precision="exact", calendar="gregorian"),
            "1890 г. н.ст.",
            "negative",
        ),
        (
            HistoricalDate(value="1900", precision="approximate", calendar="gregorian"),
            "1901 г. н.ст.",
            "uncertain",
        ),
        (
            HistoricalDate(earliest="1899", latest="1902", precision="range", calendar="gregorian"),
            "1900 г. н.ст.",
            "uncertain",
        ),
        (HistoricalDate(value="1900", precision="exact"), "1900", "uncertain"),
        (
            HistoricalDate(value="1900", precision="exact", calendar="julian"),
            "1900 г. н.ст.",
            "uncertain",
        ),
    ],
)
def test_date_refinement_preserves_precision_and_calendar(offline, wanted, actual, expected):
    h = Harness(replies({1: NAME + "|дата рождения=" + actual + "}}"}))
    result = h.run(
        offline,
        lambda: adapter(h).search(query(dates=(DateFilter(semantic="birth", date=wanted),))),
    )
    r = result.items[0].relevance
    factors = {"positive": r.positives, "negative": r.negatives, "uncertain": r.uncertain}[expected]
    assert any(f.criterion.startswith("dates") for f in factors)


def test_unknown_semantics_and_biography_are_not_invented_subject_facts(offline):
    h = Harness(replies({1: CARD + "\n==Биография==\nОтец Иванов был врачом в Москве."}))
    request = query(
        dates=(DateFilter(semantic="event", date=HistoricalDate(value="1938", precision="exact")),),
        relatives=({"relationship": "father", "surname": "Иванов"},),
    )
    request = PersonSearchRequest(
        **(
            request.model_dump()
            | {
                "places": (PersonPlaceCriterion(semantic="origin", value="Москва"),),
                "characteristics": (PersonCharacteristic(text="врач"),),
            }
        )
    )
    result = h.run(offline, lambda: adapter(h).search(request))
    r = result.items[0].relevance
    assert any(f.criterion.startswith("dates") for f in r.missing)
    assert any(f.criterion.startswith("places") for f in r.missing)
    assert any(f.criterion.startswith("relatives") and f.impact == 0 for f in r.uncertain)
    assert not any(f.criterion.startswith("characteristics") and f.impact > 0 for f in r.uncertain)


def test_get_record_by_title_returns_extraction_and_exact_revision(offline):
    h = Harness([pages(page(revisions=[revision(content=CARD)]))])
    result = h.run(offline, lambda: adapter(h).get_record(OpenListRecordRequest(title="Synthetic")))
    assert result.classification == "person" and result.record.revision_id == 7
    assert h.queries[0].url.params["titles"] == "Synthetic"


def test_unexpected_provider_page_is_rejected(offline):
    class WrongPage:
        async def search(self, request):
            from genealogy_openlist.models import OpenListSearchResult
            from test_person_search import hit

            return OpenListSearchResult(items=(hit(1),))

        async def get_record(self, request):
            return record(CARD)  # synthetic ID 42, not requested ID 1

    result = offline.run_until_complete(OpenListBackendAdapter(WrongPage()).search(query()))
    assert result.errors[0].error.code == "invalid_response" and not result.items


def test_deadline_preserves_completed_candidates(offline):
    async def delayed(_):
        await asyncio.sleep(0.1)
        return pages(page(2, revisions=[revision(content=CARD)]))

    h = Harness(
        [
            search_response(1, 2),
            pages(page(1), page(2)),
            pages(page(1, revisions=[revision(content=CARD)])),
            delayed,
        ]
    )
    result = h.run(
        offline,
        lambda: adapter(h, config=BackendAdapterConfig(operation_timeout_seconds=0.03)).search(
            query()
        ),
    )
    assert result.status == "partial" and len(result.items) == 1
    assert result.errors[0].error.code == "timeout"


def test_external_cancellation_is_not_converted_to_a_success(offline):
    async def cancelled(_):
        raise asyncio.CancelledError

    h = Harness([cancelled])
    with pytest.raises(asyncio.CancelledError):
        h.run(offline, lambda: adapter(h).search(query()))


def test_search_does_not_mutate_local_cards_genealogy_or_request(offline, tmp_path, monkeypatch):
    # A local persistence sentinel, not a replacement for the backend's own schema tests.
    db = tmp_path / "local.sqlite"
    with sqlite3.connect(db) as connection:
        connection.executescript("""
            CREATE TABLE persons (id TEXT PRIMARY KEY, name TEXT, details TEXT);
            CREATE TABLE relationships (subject TEXT, object TEXT, kind TEXT);
            CREATE TABLE sources (id TEXT PRIMARY KEY, details TEXT);
            INSERT INTO persons VALUES ('local-1', 'Иванов Иван', '{"birth":"1900"}');
            INSERT INTO persons VALUES ('local-2', 'Петров Пётр', '{}');
            INSERT INTO relationships VALUES ('local-1', 'local-2', 'parent');
            INSERT INTO sources VALUES ('local-source', 'unchanged');
        """)
    card = tmp_path / "person.json"
    card.write_text('{"id":"local-1","reviewed":true}', encoding="utf-8")
    snapshot = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}
    request = query()
    before = copy.deepcopy(request.model_dump(mode="json"))
    h = Harness(replies({1: CARD}))

    def no_database(*args, **kwargs):
        raise AssertionError("Adapter must not open a local database")

    monkeypatch.setattr(sqlite3, "connect", no_database)
    result = h.run(offline, lambda: adapter(h).search(request))
    assert result.items and request.model_dump(mode="json") == before
    assert snapshot == {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()
    }
    assert all("person_id" not in i.model_dump() for i in result.items)


@pytest.mark.parametrize(
    "reply,code",
    [
        (httpx.Response(200, text="<html>CAPTCHA</html>"), "invalid_response"),
        (httpx.ConnectError("offline"), "unavailable"),
        (httpx.ReadTimeout("offline"), "timeout"),
        ({"error": {"code": "maxlag", "info": "wait", "lag": 5}}, "maxlag"),
    ],
)
def test_record_transport_failures_are_backend_errors(offline, reply, code):
    h = Harness([search_response(1), pages(page(1)), reply], config={"max_retries": 0})
    result = h.run(offline, lambda: adapter(h).search(query()))
    assert result.errors[0].error.code == code
    assert result.errors[0].stage == "content"
    assert result.pending and result.status == "partial"


def test_retrieval_deadline_preserves_pending_pages(offline):
    async def delayed(_):
        await asyncio.sleep(0.1)
        return search_response()

    h = Harness([search_response(1, continuation=1), pages(page(1)), delayed])
    result = h.run(
        offline,
        lambda: adapter(h, config=BackendAdapterConfig(operation_timeout_seconds=0.02)).search(
            query()
        ),
    )
    assert result.errors[0].error.code == "timeout"
    assert result.errors[0].stage == "retrieval" and result.record_calls == 0
    assert result.pending[0].source.page_id == 1


def test_invalid_request_is_rejected_before_network(offline):
    from pydantic import ValidationError

    h = Harness()
    tampered = query().model_copy(
        update={"criteria": SearchQuery(surname="Иванов", document_id="local-person")}
    )
    with pytest.raises(ValidationError):
        h.run(offline, lambda: adapter(h).search(tampered))
    assert not h.calls


def test_documented_example_uses_the_real_pipeline_offline(offline, monkeypatch):
    import importlib.util

    from genealogy_openlist.config import OpenListClientConfig

    example = Path(__file__).resolve().parents[1] / "examples/backend_usage.py"
    spec = importlib.util.spec_from_file_location("openlist_backend_example", example)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    h = Harness(replies({1: CARD}))
    monkeypatch.setattr(module, "MediaWikiClient", lambda config: h.client)
    result = offline.run_until_complete(
        module.find_candidates(
            OpenListClientConfig(user_agent="IstokiExample/0.1 (contact@example.invalid)"),
            query(limit=1),
        )
    )
    assert result.items[0].kind == "external_record"
    assert h.client._http.client.is_closed


def test_structured_names_reuse_historical_normalization_and_dictionary(offline):
    h = Harness(replies({1: "{{Формуляр|фамилия=Петров|имя=Иван|отчество=Федорович}}"}))
    result = h.run(
        offline,
        lambda: adapter(h).search(
            query(surname="Пѣтровъ", given_name="Іоаннъ", patronymic="Фёдорович")
        ),
    )
    r = result.items[0].relevance
    assert r.positives and r.uncertain and not r.negatives
    assert r.score > 35


@pytest.mark.parametrize(
    "content,criteria,maximum",
    [
        ("{{Формуляр|имя=Иван|имя=Иоанн}}", {"given_name": "Иван"}, 40),
        (
            "{{Формуляр|дата рождения=1900 н.ст.|дата рождения=около 1900 н.ст.}}",
            {
                "surname": "Иванов",
                "dates": (
                    DateFilter(
                        semantic="birth",
                        date=HistoricalDate(value="1900", precision="exact", calendar="gregorian"),
                    ),
                ),
            },
            20,
        ),
    ],
)
def test_alternatives_cannot_exceed_one_criterion_weight(offline, content, criteria, maximum):
    h = Harness(replies({1: content}))
    request = PersonSearchRequest(criteria=SearchQuery(**criteria))
    result = h.run(offline, lambda: adapter(h).search(request))
    relevance = result.items[0].relevance
    assert relevance.score <= maximum
    assert relevance.uncertain  # alternatives remain visible even with zero incremental impact


def test_documented_synthetic_response_matches_backend_contract():
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "examples/search-result.synthetic.json"
    result = BackendSearchResult.model_validate_json(path.read_text(encoding="utf-8"))
    assert result.items[0].kind == "external_record"
    assert result.items[0].relevance.algorithm_version == "b-04.6-1"
    assert result.items[0].review_required and result.status == "complete"
    assert result.items[0].source.source_id == "openlist:ru:1"

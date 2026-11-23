import json

import pytest
from genealogy_search import (
    Analysis,
    DateFilter,
    EvidenceAssembler,
    SearchCandidate,
    SearchHit,
    SearchPage,
    SearchQuery,
    SearchResult,
    VerifiedRegion,
    normalize_query,
)
from pydantic import ValidationError


@pytest.mark.parametrize(
    "criterion",
    [
        {"text": "ревизская сказка"},
        {"surname": "Петров"},
        {"given_name": "Иван"},
        {"patronymic": "Иванович"},
        {"alternative_spellings": ["Петровъ"]},
        {
            "dates": [
                {
                    "semantic": "birth",
                    "date": {"precision": "approximate", "value": "1860", "original": "около 1860"},
                }
            ]
        },
        {"place": "Казань"},
        {"relatives": [{"relationship": "father", "given_name": "Пётр"}]},
        {"relatives": [{"relationship": "spouse", "mention_id": "mention-2"}]},
        {"document_type": "metric_book"},
        {"document_id": "doc-1"},
        {"source_id": "source-1"},
        {"text": "архив", "surname": "Петров", "place": "Казань"},
    ],
)
@pytest.mark.parametrize("mode", ["normal", "exact", "fuzzy"])
def test_every_criterion_is_independent_and_serializes(criterion, mode):
    query = SearchQuery(**criterion, mode=mode, limit=7, offset=14, sort="source_asc")
    assert SearchQuery.model_validate_json(query.model_dump_json()) == query
    assert query.requested_fields()


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"text": ""},
        {"text": "  ", "surname": "\n"},
        {"limit": 10},
        {"alternative_spellings": [" "]},
        {"relatives": [{"relationship": "parent"}]},
        {"document_id": "../document"},
        {"source_id": "bad/id"},
        {"document_id": ""},
        {"relatives": [{"relationship": "parent", "mention_id": "bad/id"}]},
        {"text": "a", "limit": 0},
        {"text": "a", "limit": 101},
        {"text": "a", "offset": -1},
        {"text": "a", "limit": True},
        {"text": "a", "sort": "random"},
        {"text": "a", "mode": "magic"},
        {"text": "a", "person_id": "invented"},
        {"dates": [{"semantic": "birth", "date": {"precision": "unknown"}}]},
        {
            "dates": [
                {
                    "semantic": "birth",
                    "date": {"precision": "range", "earliest": "1900", "latest": "1800"},
                }
            ]
        },
    ],
)
def test_empty_incomplete_and_invalid_queries_fail(values):
    with pytest.raises(ValidationError):
        SearchQuery(**values)


def test_blank_optional_name_does_not_block_text_only_search():
    query = SearchQuery(text="текст", surname="  ", given_name="", patronymic=None)
    assert query.surname is None and query.given_name is None
    assert query.requested_fields() == ("text",)
    assert len(SearchQuery(text="a" * 10000).text) == 10000


@pytest.mark.parametrize("semantic", ["birth", "death", "document", "event"])
def test_date_semantics_approximation_and_calendar_are_not_lost(semantic):
    value = DateFilter(
        semantic=semantic,
        date={
            "precision": "approximate",
            "value": "1860",
            "original": "около 1860",
            "calendar": "julian",
        },
    )
    assert value.date.precision == "approximate" and value.date.earliest is None
    interval = DateFilter(
        semantic=semantic, date={"precision": "range", "earliest": "1850", "latest": "1870"}
    )
    assert DateFilter.model_validate_json(interval.model_dump_json()) == interval


def test_reuse_c01_normalization_without_altering_query_or_long_free_text():
    query = SearchQuery(
        text="a" * 10000, surname="Петровъ", given_name="Іоаннъ", alternative_spellings=("Пѣтровъ",)
    )
    prepared = normalize_query(query)
    assert prepared.names["surname"].key == "петров"
    assert prepared.names["given_name"].key == "иоанн"
    assert prepared.alternatives[0].key == "петров"
    assert prepared.query == query and query.surname == "Петровъ"
    exact = normalize_query(SearchQuery(surname="Петровъ", mode="exact"))
    assert exact.names["surname"].key == "Петровъ"


def test_hit_uses_real_mention_and_exact_version_with_links(page, analysis):
    mention = page.dataset.mentions[0]
    candidate = SearchCandidate(
        input_version_id=page.text_version.id,
        mention_id=mention.id,
        quote=mention.source_refs[0].quote,
    )
    hit = EvidenceAssembler().assemble(candidate, page, analysis)
    assert hit.kind == "extracted_mention" and hit.mention_id == mention.id
    assert hit.original_name == mention.name.original
    assert hit.document_id == "doc-1" and hit.page_id == "page-1" and hit.source_id == "source-1"
    assert hit.input_version_id == "correction-1" and hit.extraction_version_id == "extraction-1"
    assert hit.text_sha256 == page.text_version.sha256
    assert hit.quote == page.text_version.text[hit.start : hit.end]
    assert hit.image_url == "/api/v1/documents/doc-1/pages/page-1/image"
    assert hit.text_url.endswith("/results/correction-1")
    assert hit.review_matches_url == f"/api/v1/mentions/{mention.id}/matches"
    assert "person_id" not in hit.model_dump()
    assert SearchHit.model_validate_json(hit.model_dump_json()) == hit
    assert SearchPage.model_validate_json(page.model_dump_json()) == page
    result = SearchResult(items=(hit,), matched_in_pool=1, limit=20, offset=0, truncated=False)
    assert SearchResult.model_validate_json(result.model_dump_json()) == result
    json.dumps(SearchQuery.model_json_schema())
    json.dumps(SearchHit.model_json_schema())


@pytest.mark.parametrize(
    "change",
    [
        {"mention_id": "bad/id"},
        {"mention_id": "unknown"},
        {"input_version_id": "other-version"},
        {"quote": "Invented quote"},
        {"start": 1},
        {"start": 1, "end": 2},
        {"fragment_id": "unknown"},
    ],
)
def test_candidate_ids_quotes_and_spans_are_checked_against_source(page, analysis, change):
    mention = page.dataset.mentions[0]
    values = dict(
        input_version_id=page.text_version.id,
        mention_id=mention.id,
        quote=mention.source_refs[0].quote,
    )
    with pytest.raises(ValueError):
        EvidenceAssembler().assemble(SearchCandidate(**(values | change)), page, analysis)


@pytest.mark.parametrize(
    "field, value",
    [
        ("kind", "ocr_text"),
        ("image_url", "/wrong/page"),
        ("text_url", "/wrong/version"),
        ("review_matches_url", "/wrong/mention"),
        ("person_id", "fake"),
    ],
)
def test_hit_rejects_inconsistent_discriminant_links_or_fake_person(page, analysis, field, value):
    mention = page.dataset.mentions[0]
    hit = EvidenceAssembler().assemble(
        SearchCandidate(
            input_version_id=page.text_version.id,
            mention_id=mention.id,
            quote=mention.source_refs[0].quote,
        ),
        page,
        analysis,
    )
    with pytest.raises(ValueError):
        SearchHit.model_validate(hit.model_dump() | {field: value})


def test_geometry_requires_exact_text_version_image_bounds_and_quote(page):
    version = page.text_version
    region = VerifiedRegion(
        fragment_id="line-1",
        input_version_id=version.id,
        text_sha256=version.sha256,
        start=0,
        end=7,
        quote=version.text[:7],
        bbox=(1, 2, 30, 20),
        image_width=100,
        image_height=100,
    )
    raw = page.model_dump() | {"dataset": None, "text_kind": "recognition", "regions": [region]}
    valid = SearchPage.model_validate(raw)
    assert valid.regions[0] == region
    for change in (
        {"text_kind": "correction"},
        {"regions": [region.model_dump() | {"input_version_id": "old"}]},
        {"regions": [region.model_dump() | {"quote": "invented"}]},
        {"regions": [region.model_dump() | {"bbox": [0, 0, 101, 20]}]},
        {"regions": [region.model_dump() | {"bbox": [0.0, 0, 30, 20]}]},
    ):
        with pytest.raises(ValueError):
            SearchPage.model_validate(raw | change)
    candidate = SearchCandidate(
        input_version_id=version.id, quote=region.quote, fragment_id="line-1"
    )
    hit = EvidenceAssembler().assemble(
        candidate, valid, Analysis(score=1, explanations=("fixture",))
    )
    assert hit.region == region and hit.start == 0 and hit.end == 7


def test_copied_invalid_nested_models_are_revalidated(page):
    region = VerifiedRegion(
        fragment_id="line",
        input_version_id=page.text_version.id,
        text_sha256=page.text_version.sha256,
        start=0,
        end=1,
        quote=page.text_version.text[:1],
        bbox=(0, 0, 1, 1),
        image_width=10,
        image_height=10,
    )
    with pytest.raises(ValueError, match="outside"):
        SearchPage(
            text_version=page.text_version,
            current=True,
            text_kind="recognition",
            regions=(region.model_copy(update={"bbox": (0, 0, 20, 20)}),),
        )


def test_archive_metadata_cannot_diverge_from_extraction_snapshot(extraction_artifact):
    from genealogy_search import from_extraction_artifact

    page = from_extraction_artifact(extraction_artifact, current=True)
    with pytest.raises(ValueError, match="metadata"):
        SearchPage.model_validate(page.model_dump() | {"archive_description": {"fond": "invented"}})

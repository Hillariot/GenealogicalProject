import hashlib

import pytest
from genealogy_matching.models import TextVersion
from genealogy_search import (
    NameAlias,
    NameSearchConfig,
    SearchPage,
    SearchQuery,
    page_name_hits,
    prepare_names,
)
from genealogy_search.person_names import iter_page_name_hits
from genealogy_search.person_postgres import name_cursor, names_candidate_sql, read_name_cursor


def ocr(text, label="one"):
    return SearchPage(
        text_version=TextVersion(
            id="text-" + label,
            document_id="doc-" + label,
            page_id="page-" + label,
            source_id="source-" + label,
            text=text,
            sha256=hashlib.sha256(text.encode()).hexdigest(),
        ),
        current=True,
    )


def hits(original, config=None, **query):
    return page_name_hits(ocr(original), prepare_names(SearchQuery(**query), config))


@pytest.mark.parametrize(
    "query",
    [
        dict(surname="Петров", given_name="Иван", patronymic="Иванович"),
        dict(surname="Петров", given_name="Иван"),
        dict(given_name="Иван", patronymic="Иванович"),
        dict(surname="Петров"),
        dict(given_name="Иван"),
        dict(text="Иванович Петров Иван"),
    ],
)
def test_all_name_shapes_keep_original_and_do_not_invent_people(query):
    text = "😀 Петровъ Иванъ Ивановичъ"
    result = hits(text, **query)
    assert result and all(
        h.kind == "ocr_text" and h.mention_id is None and h.original_name is None for h in result
    )
    for h in result:
        assert h.quote == text[h.start : h.end]
        assert "historical_normalization" in h.analysis.explanations
        assert "ocr_only_match" in h.analysis.explanations
        assert h.text_url.endswith("text-one")


def test_structured_channel_real_id_and_dedup_only_verified_span(page):
    prepared = prepare_names(SearchQuery(surname="Петров", given_name="Иван"))
    original = page.model_dump_json()
    result = page_name_hits(page, prepared)
    assert len(result) == 1 and result[0].kind == "extracted_mention"
    assert result[0].mention_id == page.dataset.mentions[0].id
    assert "structured_person_mention_match" in result[0].analysis.explanations
    assert result[0].extraction_version_id == page.dataset.extraction_version_id
    assert page.model_dump_json() == original
    assert not page_name_hits(page, prepare_names(SearchQuery(patronymic="Сергеевич")))


def test_identical_names_are_independent_occurrences_and_missing_patronymic():
    a = hits("Петров Иван. Петров Иван", surname="Петров", given_name="Иван")
    assert len(a) == 2 and a[0].start != a[1].start
    assert not hits("Петров Иван", surname="Петров", given_name="Иван", patronymic="Иванович")
    assert (
        len(page_name_hits(ocr("Петров Иван", "two"), prepare_names(SearchQuery(surname="Петров"))))
        == 1
    )


@pytest.mark.parametrize(
    ("original", "query"),
    [
        ("Пѣтровъ", "Петров"),
        ("Іоаннъ", "Иоанн"),
        ("Ѳедоровъ", "Федоров"),
        ("Семёновъ", "семенов"),
        ("ИВАНЪ", "иван"),
    ],
)
def test_historical_positive_and_exact_negative(original, query):
    result = hits(original, surname=query)
    assert result and result[0].quote == original
    assert not hits(original, surname=query, mode="exact")
    assert (
        hits(original, surname=original, mode="exact")[0].analysis.explanations[0] == "exact_match"
    )


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Петров", "Петренко"),
        ("Соловьев", "Соловьин"),
        ("Иванов", "Иванова"),
        ("Миронов", "Мѵронов"),
        ("Федорович", "Феодорович"),
    ],
)
def test_historical_negative_no_morphology_or_global_izhitsa(left, right):
    assert not hits(right, surname=left)


def test_izhitsa_and_patronymic_only_with_reviewed_explicit_aliases():
    cfg = NameSearchConfig(
        aliases=(
            NameAlias(
                component="given_name",
                left="сѵмеон",
                right="симеон",
                reason="Explicit church spelling; not global izhitsa equivalence",
            ),
            NameAlias(
                component="patronymic",
                left="феодорович",
                right="федорович",
                reason="Explicit patronymic variant",
            ),
        )
    )
    assert hits("Сѵмеон Феодорович", cfg, given_name="Симеон", patronymic="Федорович")
    assert not hits("Мѵронов", cfg, surname="Миронов")
    assert not hits("Сѵмеон", cfg, given_name="Симеон", mode="exact")


@pytest.mark.parametrize("typo", ["Петро", "Петрров", "Петпов", "Петрво", "Петрoв", "Петр0в"])
def test_single_edit_and_ocr_positive_normal_negative(typo):
    result = hits(typo, surname="Петров", mode="fuzzy")
    assert result and "fuzzy_edit_distance_or_ocr" in result[0].analysis.explanations
    assert not hits(typo, surname="Петров")
    assert 0 < result[0].analysis.score < 100


@pytest.mark.parametrize("other", ["Потпав", "Сидоров", "Петровский", "Анна"])
def test_ocr_and_fuzzy_negative(other):
    assert not hits(other, surname="Петров", mode="fuzzy")


def test_short_names_do_not_fuzzy_match_and_no_one_token_for_two_fields():
    assert not hits("Яна", given_name="Анна", mode="fuzzy")
    assert not hits("Иона", given_name="Иван", mode="fuzzy")
    assert hits("Иван", given_name="Иван", mode="fuzzy")
    assert not hits("Иван", surname="Иван", given_name="Иван")
    assert not hits("Иван. Петров", surname="Петров", given_name="Иван")
    assert not hits("Иван один два три четыре пять Петров", surname="Петров", given_name="Иван")


def test_fuzzy_candidates_scores_threshold_and_explicit_variants():
    found = hits("Петров. Петпов. Петрова.", surname="Петров", mode="fuzzy")
    assert len(found) == 3 and len({h.analysis.score for h in found}) >= 2
    assert all(h.mention_id is None for h in found)
    assert not hits(
        "Петпов", NameSearchConfig(fuzzy_threshold=0.95), surname="Петров", mode="fuzzy"
    )
    result = hits(
        "Кузнецов Иван",
        surname="Кузнецов",
        given_name="Иван",
        alternative_spellings=("Кузнецовъ Иванъ", "Кузнецофф Иван"),
    )
    assert len(result) == 1
    assert hits(
        "Кузнецофф Иван",
        surname="Кузнецов",
        given_name="Иван",
        alternative_spellings=("Кузнецофф Иван",),
    )
    assert "name_variant" in hits("Іоаннъ", given_name="Иван")[0].analysis.explanations
    assert not hits("Саша", given_name="Александр")  # Tentative dictionary links excluded.


def test_bounded_expansion_parameterized_index_query_and_cursor():
    prepared = prepare_names(SearchQuery(surname="Петров", mode="fuzzy"))
    assert len(prepared.patterns[0][0].lexemes) < 1000
    sql, params = names_candidate_sql(prepared, budget=2)
    assert "Петров" not in sql and "петров" not in sql
    assert "search_mentions" in sql and "search_text_chunks" in sql and "@@" in sql
    assert "LIKE" not in sql and params["take"] == 3
    assert "OFFSET" not in sql and "LIMIT :take" in sql
    value = name_cursor(prepared, ("s", "d", "p"), 3, "a" * 64)
    assert read_name_cursor(value, prepared) == (("s", "d", "p"), 3, "a" * 64)
    with pytest.raises(ValueError):
        read_name_cursor(value, prepare_names(SearchQuery(surname="Петров")))
    with pytest.raises(ValueError):
        prepare_names(
            SearchQuery(surname="Петров", mode="fuzzy"), NameSearchConfig(max_expansions=1)
        )


def test_large_page_is_consumed_lazily_without_occurrence_pool():
    page = ocr("Петров. " * 200000)
    iterator = iter_page_name_hits(page, prepare_names(SearchQuery(surname="Петров")))
    assert next(iterator).start == 0
    assert next(iterator).start == 8


@pytest.mark.parametrize(
    "query",
    [
        dict(text="Иван Петров Сидор Сидоров"),
        dict(surname="a"),
        dict(surname="Петров", text="Иван"),
        dict(surname="a; DROP TABLE x"),
        dict(surname="Петров", offset=1),
        dict(source_id="s"),
    ],
)
def test_invalid_or_unsupported_queries(query):
    with pytest.raises((ValueError, NotImplementedError)):
        prepare_names(SearchQuery(**query))


def test_labelled_parts_are_enforced_without_filling_missing_fields(page):
    from genealogy_search import SearchPage

    raw = page.model_dump(mode="json")
    raw["dataset"]["mentions"][0]["parts"] = {
        "surname": "Петровъ",
        "given_name": "Иванъ",
        "patronymic": None,
    }
    labelled = SearchPage.model_validate(raw)
    result = page_name_hits(
        labelled, prepare_names(SearchQuery(surname="Петров", given_name="Иван"))
    )
    assert len(result) == 1 and result[0].kind == "extracted_mention"
    assert not any(
        h.kind == "extracted_mention"
        for h in page_name_hits(labelled, prepare_names(SearchQuery(surname="Иван")))
    )
    assert not any(
        h.kind == "extracted_mention"
        for h in page_name_hits(labelled, prepare_names(SearchQuery(patronymic="Иванович")))
    )
    assert labelled.dataset.mentions[0].parts.patronymic is None


def test_same_span_different_real_mentions_never_merge(page):
    from genealogy_search import SearchPage

    raw = page.model_dump(mode="json")
    duplicate = {**raw["dataset"]["mentions"][0], "id": "second-real-mention"}
    raw["dataset"]["mentions"].append(duplicate)
    original_id = raw["dataset"]["mentions"][0]["id"]
    span = next(s for s in raw["dataset"]["spans"] if s["entity_id"] == original_id)
    raw["dataset"]["spans"].append({**span, "entity_id": duplicate["id"]})
    result = page_name_hits(
        SearchPage.model_validate(raw), prepare_names(SearchQuery(surname="Петров"))
    )
    assert {h.mention_id for h in result} == {original_id, duplicate["id"]}


def test_multiple_spelling_patterns_are_explained():
    result = hits(
        "Кузнецофф Иван",
        surname="Кузнецов",
        given_name="Иван",
        alternative_spellings=("Кузнецофф Иван",),
    )
    assert result and "name_variant" in result[0].analysis.explanations


def test_unlabelled_full_name_can_use_known_c01_given_variant():
    assert hits("Петров Іоаннъ Ивановичъ", text="Иван Петров Иванович")
    assert not hits("Петров Саша Иванович", text="Петров Александр Иванович")


def test_historical_surname_aliases_are_explicit_and_component_scoped():
    config = NameSearchConfig(
        aliases=(
            NameAlias(
                component="surname",
                left="кузнецофф",
                right="кузнецов",
                reason="Explicitly supplied historical surname variant",
            ),
        )
    )
    assert hits("Кузнецофф", config, surname="Кузнецов")
    assert not hits("Кузнецофф", surname="Кузнецов")
    assert not hits("Кузнецофф", config, given_name="Кузнецов")


def test_huge_whitespace_gap_does_not_make_a_name_context():
    assert not hits("Иван" + " " * 1000 + "Петров", surname="Петров", given_name="Иван")


def test_overlapping_alternative_prefers_stronger_spelling_score():
    result = hits("Петпов", surname="Петров", alternative_spellings=("Петпов",), mode="fuzzy")
    assert len(result) == 1 and result[0].analysis.score == 94
    assert "name_variant" in result[0].analysis.explanations

"""C-03 indexed expansion and evidence remain compatible with C-01 improvements."""

import pytest
from genealogy_search import SearchQuery, prepare_names
from genealogy_search.person_postgres import names_candidate_sql
from test_person_names import hits


@pytest.mark.parametrize(
    "original,query",
    [
        ("Иваномъ", {"given_name": "Иван"}),
        ("Ивановичемъ", {"patronymic": "Иванович"}),
        ("Петровой", {"surname": "Петрова"}),
        ("Мих.", {"given_name": "Михаил"}),
        ("Николай", {"given_name": "Никол."}),
    ],
)
def test_fuzzy_historical_case_and_abbreviations_keep_source_quotes(original, query):
    result = hits(original, mode="fuzzy", **query)
    assert result and result[0].quote == original.rstrip(".")
    assert "name_variant" in result[0].analysis.explanations
    assert 0 < result[0].analysis.score < 100
    assert result[0].mention_id is None


def test_inflections_are_bound_in_existing_gin_query_without_archive_scan():
    prepared = prepare_names(SearchQuery(given_name="Иван", patronymic="Иванович", mode="fuzzy"))
    sql, parameters = names_candidate_sql(prepared, budget=3)
    assert "иваном" in parameters["name_0_0"]
    assert "ивановичем" in parameters["name_0_1"]
    assert "иваном" not in sql and "@@" in sql and "MATERIALIZED" in sql
    assert parameters["take"] == 4 and "OFFSET" not in sql


def test_initials_and_similar_unrelated_names_are_not_expanded():
    assert not hits("Иона", given_name="Иван", mode="fuzzy")
    with pytest.raises(ValueError):
        prepare_names(SearchQuery(given_name="И.", mode="fuzzy"))
    assert not hits("Александр", given_name="Алексей", mode="fuzzy")


def test_exact_mode_still_requires_original_spelling():
    assert not hits("Иваном", given_name="Иван", mode="exact")
    assert hits("Иван", given_name="Иван", mode="exact")

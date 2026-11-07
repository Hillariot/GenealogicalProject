"""Synthetic text assertions, not a historical-control recall claim."""

import json
from pathlib import Path

import pytest
from genealogy_extraction import BaselineExtractor, ExtractionRequest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]


def extract(text):
    return BaselineExtractor().extract(
        ExtractionRequest(
            document_id="doc-1",
            page_id="page-1",
            source_id="source-1",
            input_version_id="version-1",
            text=text,
        )
    )


def test_full_names_prereform_and_source_quotes():
    text = "Петровъ Иванъ Ивановичъ родился около 1860 года; место рождения: Тула; пол: мужской.\nПетровъ Иванъ Ивановичъ умер 1900 г."
    r = extract(text)
    assert len(r.mentions) == 2 and all(m.person_id is None for m in r.mentions)
    assert r.mentions[0].name.value == "Петровъ Иванъ Ивановичъ"
    assert r.mentions[0].id != r.mentions[1].id
    assert r.facts[0].value.precision == "approximate" and r.facts[0].value.value == "1860"
    assert {f.predicate for f in r.facts} >= {"birth_date", "birth_place", "sex", "death_date"}
    assert r == extract(text)
    for span in r.spans:
        obj = next(x for x in [*r.mentions, *r.facts] if x.id == span.entity_id)
        ref = obj.source_refs[0]
        assert ref.quote == text[span.start : span.end]
        assert (ref.document_id, ref.page_id, ref.source_id) == ("doc-1", "page-1", "source-1")
    for name, entities in [("PersonMention", r.mentions), ("FactAssertion", r.facts)]:
        schema = json.loads(
            (ROOT / f"examples/genealogy-service/contracts/{name}.json").read_text(encoding="utf-8")
        )["output_schema"]
        for entity in entities:
            Draft202012Validator(schema).validate(entity.model_dump(mode="json"))


def test_no_unknown_invention_no_merge_or_gender_guess():
    r = extract("Иван Петрович Сидоров\nИван Петрович Сидоров")
    assert len(r.mentions) == 2 and not r.facts
    assert all(m.person_id is None for m in r.mentions)
    assert not extract("В Государственном Архиве имеется запись о неизвестном").mentions


def test_ranges_and_explicit_conflicts_preserved():
    r = extract("Сидоров Иван Петрович родился 1860; родился 1861; умер 1900–1902")
    born = [f for f in r.facts if f.predicate == "birth_date"]
    assert len(born) == 2 and born[0].contradicts_ids == [born[1].id]
    death = next(f for f in r.facts if f.predicate == "death_date")
    assert (
        death.value.precision == "range"
        and death.value.earliest == "1900"
        and death.value.latest == "1902"
    )
    assert not death.contradicts_ids


def test_age_does_not_become_birth_year_and_newlines_end_ownership():
    r = extract("Петров Иван Петрович 30 лѣтъ\nнеименованная запись: родился 1890")
    assert [f.predicate for f in r.facts] == ["age"]
    assert r.facts[0].value.original == "30 лѣтъ"


@pytest.mark.parametrize("text", ["", "неразборчиво", "Петров Иван", "Ѣѣ і ъ"])
def test_incomplete_text_returns_empty_not_fake_person(text):
    r = extract(text)
    assert not r.mentions and not r.facts


def test_negation_unknown_places_and_other_subject_are_not_positive_biography():
    r = extract("Петров Иван Петрович не родился 1860; место рождения: неизвестно; отец умер 1900")
    assert len(r.mentions) == 1 and not r.facts


@pytest.mark.parametrize("year", ["1860", "1900", "2026"])
def test_calendar_year_is_not_a_truncated_age(year):
    r = extract(f"Петров Иван Петрович родился около {year} года; место рождения: Тула")
    assert {f.predicate for f in r.facts} == {"birth_date", "birth_place"}
    assert next(f for f in r.facts if f.predicate == "birth_date").value.value == year

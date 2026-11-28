"""EXT-03 integration of real Natasha/dateparser with existing evidence contracts."""

import json
from importlib.util import find_spec
from pathlib import Path

import pytest
from genealogy_extraction import ExtractionRequest, ExtractionResult
from genealogy_matching import from_extraction
from jsonschema import Draft202012Validator


def person_extractor():
    from genealogy_extraction import person_extractor as legacy_extractor

    return legacy_extractor()


pytestmark = pytest.mark.skipif(
    find_spec("natasha") is None, reason="Install the optional legacy extraction extra"
)


def extract(text, **changes):
    return person_extractor().extract(
        ExtractionRequest(
            **{
                "document_id": "doc-1",
                "page_id": "page-1",
                "source_id": "source-1",
                "input_version_id": "ocr-1",
                "text": text,
                **changes,
            }
        )
    )


def dates(result, kind="birth_date"):
    return [f for f in result.facts if f.predicate == kind]


@pytest.mark.parametrize(
    ("raw", "value", "precision"),
    [
        ("12 мая 1860 года", "1860-05-12", "exact"),
        ("12.05.1860", "1860-05-12", "exact"),
        ("1860-05-12", "1860-05-12", "exact"),
        ("1860г.", "1860", "exact"),
        ("около 1860 года", "1860", "approximate"),
        ("приблизительно 12 мая 1860", "1860-05-12", "approximate"),
        ("мае 1860 года", "1860-05", "exact"),
        ("12 мая", "12 мая", "exact"),
        ("мае", "мае", "exact"),
        ("12 мая 18?? года", None, "unknown"),
        ("12.05.60", None, "unknown"),
        ("31 февраля 1860", None, "unknown"),
        ("не ранее 1860 года", None, "unknown"),
        ("в прошлом году", None, "unknown"),
        ("неизвестно", None, "unknown"),
    ],
)
def test_exact_approximate_partial_invalid_and_unknown_dates_do_not_invent_components(
    raw, value, precision
):
    result = extract("Петров Иван Петрович родился " + raw)
    found = dates(result)
    assert len(found) == 1
    assert (found[0].value.value, found[0].value.precision) == (value, precision)
    assert found[0].value.original == raw
    assert not dates(result, "death_date")
    assert len(from_extraction(result).facts) == len(result.facts)


@pytest.mark.parametrize("raw", ["1860–1862", "между 1860 и 1862 годами", "с 1860 по 1862 год"])
def test_date_ranges_preserve_both_bounds(raw):
    result = extract("Иван Петрович Сидоров родился " + raw)
    value = dates(result)[0].value
    assert value.value is None and value.precision == "range"
    assert (value.earliest, value.latest) == ("1860", "1862")


def test_exact_date_range_and_reversed_or_open_range():
    result = extract("Иван Петрович Сидоров родился 12 мая 1860–14 мая 1860")
    assert (dates(result)[0].value.earliest, dates(result)[0].value.latest) == (
        "1860-05-12",
        "1860-05-14",
    )
    for raw in ["1862–1860", "1860–?"]:
        assert (
            dates(extract("Иван Петрович Сидоров родился " + raw))[0].value.precision == "unknown"
        )


def test_source_calendar_is_not_silently_converted():
    result = extract("Иван Петрович Сидоров родился 29 февраля 1900 года по старому стилю")
    fact = dates(result)[0]
    assert fact.value.value == "1900-02-29" and "source calendar=julian" in fact.basis
    assert len(from_extraction(result).facts) == len(result.facts)
    rejected = extract("Иван Петрович Сидоров родился 29 февраля 1900 года по новому стилю")
    assert dates(rejected)[0].value.precision == "unknown"


def test_age_sex_social_status_and_occupation_are_explicit_only():
    result = extract("Крестьянинъ Петровъ Иванъ Ивановичъ 30 лѣтъ; пол: мужской; профессия: кузнец")
    found = {f.predicate: f for f in result.facts}
    assert found["age"].value.original == "30 лѣтъ"
    assert found["sex"].value.value == "мужской"
    assert found["social_status"].value.value == "Крестьянинъ"
    assert found["occupation"].value.value == "кузнец"
    assert not dates(result)
    assert not extract("Иван Петрович Сидоров").facts
    value = [
        f.value for f in extract("Иван Петрович Сидоров около 30 лет").facts if f.predicate == "age"
    ][0]
    assert value.precision == "approximate" and not dates(result)
    unknown = extract("Иван Петрович Сидоров: возраст: неизвестен; пол: неизвестен")
    assert all(f.value.precision == "unknown" and f.value.value is None for f in unknown.facts)
    explicit = extract("Анна Ивановна Петрова женского пола.")
    sex = next(f for f in explicit.facts if f.predicate == "sex")
    assert sex.value.value == "женский" and sex.value.original == "женского пола"


def test_multiple_people_metric_and_revision_records_do_not_share_facts():
    text = "У крестьянина Ивана Петрова и жены его Анны родился сын Николай 12 мая 1860 года."
    result = extract(text)
    birth = dates(result)[0]
    assert next(m.original_text for m in result.mentions if m.id == birth.subject_id) == "Николай"
    revision = extract(
        "Петровъ Иванъ Ивановичъ 40 лѣтъ; жена его Марья 35 лѣтъ; сынъ Алексѣй 10 лѣтъ."
    )
    assert [
        (next(m.original_text for m in revision.mentions if m.id == f.subject_id), f.value.value)
        for f in revision.facts
        if f.predicate == "age"
    ] == [("Петровъ Иванъ Ивановичъ", "40 лѣтъ"), ("Марья", "35 лѣтъ"), ("Алексѣй", "10 лѣтъ")]
    assert not dates(revision)


def test_distinct_events_and_old_places_have_correct_subjects_and_dependencies():
    result = extract(
        "Иван Петрович Сидоров родился 1860 в Туле; Анна Ивановна Петрова умерла 1900 в Петрограде."
    )
    facts = {f.id: f for f in result.facts}
    birth_place = next(f for f in result.facts if f.predicate == "birth_place")
    death_place = next(f for f in result.facts if f.predicate == "death_place")
    assert birth_place.value.original == "Туле" and death_place.value.original == "Петрограде"
    assert birth_place.subject_id != death_place.subject_id
    assert facts[birth_place.depends_on_ids[-1]].predicate == "birth_event"
    assert facts[death_place.depends_on_ids[-1]].predicate == "death_event"
    wedding = extract(
        "Купец Иван Петрович Сидоров венчался 10.05.1880 в Санкт-Петербурге; проживал в Царском Селе."
    )
    assert {f.predicate for f in wedding.facts} >= {
        "marriage_event",
        "marriage_date",
        "marriage_place",
        "residence",
        "social_status",
    }
    assert (
        next(f for f in wedding.facts if f.predicate == "residence").value.value == "Царском Селе"
    )
    native = extract("Иван Петрович Сидоров уроженец Тулы.")
    assert next(f for f in native.facts if f.predicate == "birth_place").value.value == "Тулы"


@pytest.mark.parametrize(
    "text",
    [
        "Иван Петрович Сидоров женился на Анне Ивановой 12 мая 1880 в Туле.",
        "Иван и Анна венчались 12 мая 1880 года в Туле.",
    ],
)
def test_explicit_marriage_participants_share_event_information_without_spouse_inference(text):
    result = extract(text)
    marriage_dates = dates(result, "marriage_date")
    assert len(marriage_dates) == 2 and {f.subject_id for f in marriage_dates} == {
        m.id for m in result.mentions
    }
    assert all(f.value.value == "1880-05-12" for f in marriage_dates)
    assert len([f for f in result.facts if f.predicate == "marriage_place"]) == 2
    assert not [f for f in result.facts if f.predicate in {"spouse", "father", "mother"}]
    assert all(m.person_id is None for m in result.mentions)
    assert len(from_extraction(result).facts) == len(result.facts)


def test_conflicts_remain_bidirectional_and_coarse_dates_can_agree():
    result = extract(
        "Иван Петрович Сидоров родился 1860; родился 1861; родился около 1862; родился 12 мая 1860"
    )
    found = dates(result)
    assert len(found) == 4
    assert found[1].id in found[0].contradicts_ids and found[0].id in found[1].contradicts_ids
    assert not found[2].contradicts_ids
    assert found[3].id not in found[0].contradicts_ids
    assert len(from_extraction(result).facts) == len(result.facts)


def test_duration_is_not_age_and_negated_dates_places_are_not_positive_values():
    duration = extract("Иван Петрович Сидоров проживал 30 лет в Туле.")
    assert not [f for f in duration.facts if f.predicate == "age"]
    negated = extract("Иван Петрович Сидоров родился не 1860, а 1861 не в Туле.")
    assert [f.value.value for f in dates(negated)] == ["1861"]
    assert not [f for f in negated.facts if f.predicate == "birth_place"]
    assert not [
        f
        for f in extract("Иван Петрович Сидоров: сословие: не крестьянин").facts
        if f.predicate == "social_status"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Иван Петрович Сидоров не умер 1900.",
        "Иван сообщил: отец умер 1900.",
        "Иван отец Петра родился 1860.",
        "Иван и Петр: возраст: 30 лет.",
        "Иван Петрович Сидоров\nродился 1860 года",
    ],
)
def test_ambiguous_subjects_negation_and_unowned_lines_do_not_create_biography(text):
    result = extract(text)
    assert not [f for f in result.facts if f.predicate.endswith("_date") or f.predicate == "age"]


def test_all_facts_keep_original_spans_contract_uncertainty_and_input_dependencies():
    text = "Иван Петрович Сидоров родился около 1860 в Туле; умер 1900; место смерти: неизвестно."
    result = extract(text)
    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "contracts/FactAssertion.json").read_text(
            encoding="utf-8"
        )
    )["output_schema"]
    spans = {s.entity_id: s for s in result.spans}
    assert result.facts
    for fact in result.facts:
        Draft202012Validator(schema).validate(fact.model_dump(mode="json"))
        span = spans[fact.id]
        ref = fact.source_refs[0]
        assert ref.quote == text[span.start : span.end]
        assert (ref.document_id, ref.page_id, ref.source_id) == ("doc-1", "page-1", "source-1")
        assert "ocr-1" in fact.depends_on_ids and fact.subject_id in fact.depends_on_ids
        assert fact.value.original and fact.status == "proposed"
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result
    assert result == extract(text)
    assert {f.id for f in result.facts}.isdisjoint(
        f.id for f in extract(text, page_id="page-2").facts
    )

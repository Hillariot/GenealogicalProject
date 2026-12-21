"""Deterministic extraction: synthetic pages plus a labelled observed template excerpt."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import jsonschema
import pytest
from genealogy_openlist import OpenListAdapterError, OpenListRecord, OpenListReference
from genealogy_openlist.extraction import OpenListRecordExtractor
from genealogy_openlist.extraction_models import OpenListExtraction
from genealogy_openlist.extraction_profile import ExtractionLimits, ExtractionProfile
from genealogy_openlist.extraction_projection import to_matching_dataset, to_shared_components
from genealogy_openlist.field_dates import historical_date
from pydantic import ValidationError


def record(content, **changes):
    # These IDs are synthetic; observed excerpts are never labelled as full live revisions.
    data = dict(
        source=OpenListReference(
            page_id=42,
            title="Synthetic subject (1900)",
            url="https://ru.openlist.wiki/Synthetic_subject",
        ),
        revision_id=7,
        retrieved_at=datetime(2026, 11, 27, tzinfo=UTC),
        namespace=0,
        content=content,
        content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
    )
    return OpenListRecord(**(data | changes))


def extract(content, **changes):
    return OpenListRecordExtractor().extract(record(content, **changes))


def values(result, predicate):
    return [a for a in result.record.assertions if a.predicate == predicate]


def test_identical_source_fields_are_one_assertion_but_both_raw_spans_survive():
    result = extract("{{Формуляр|фамилия=Иванов|имя=Иван|имя=Иван|имя=Иоанн}}")
    assert len(result.fields) == 4
    names = values(result, "given_name")
    assert len(names) == 2
    assert names[0].contradicts_ids == (names[1].id,)
    assert result.fields[2].issue == "duplicate_evidence"
    assert result.fields[2].assertion_id is None
    to_matching_dataset(result)


def test_typical_card_extracts_explicit_names_and_source_without_local_identity():
    source = """{{Формуляр
|фамилия=Петровъ
|имя=Иоанн
|отчество=Иванович
|пол=мужчина
|дата рождения=12.05.1900
|место рождения=г. [[Казань]]
|дата смерти=1938
|место смерти=Москва
|место проживания=Тверь
|профессия / место работы=учитель
|социальное положение=крестьянин
|социальное происхождение=из крестьян
|неизвестное поле=буквальная запись
}}
==Биография==
Историческое сообщение без автоматического разбора других людей.
"""
    result = extract(source)
    assert result.classification == "person"
    assert result.name_parts.surname == "Петровъ"
    assert result.name_parts.given_name == "Иоанн"
    assert values(result, "sex")[0].value.value == "male"
    assert values(result, "birth_date")[0].value.value == "1900-05-12"
    assert values(result, "birth_place")[0].value.value == "г. Казань"
    assert values(result, "death_date")[0].value.value == "1938"
    assert values(result, "death_place")[0].value.value == "Москва"
    assert values(result, "residence")[0].value.value == "Тверь"
    assert values(result, "occupation")[0].value.value == "учитель"
    assert values(result, "social_status")[0].value.value == "крестьянин"
    assert values(result, "biography")
    assert result.source_name == "Открытый список"
    assert (
        result.record.source.page_id == 42
        and result.record.source.title == "Synthetic subject (1900)"
    )
    assert result.record.content == source
    assert all(a.quote in source and a.status == "proposed" for a in result.record.assertions)
    assert result.fields[-1].issue == "unknown_field"
    assert result.fields[-1].raw_value == "буквальная запись\n"
    assert result.review_required


def test_observed_excerpt_confirms_real_template_numbered_parameters_and_partial_card():
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/observed-formular-excerpt.json").read_text(
            encoding="utf-8"
        )
    )
    assert fixture["kind"] == "observed_template_excerpt" and fixture["revision_id"] == 51053747
    result = extract(fixture["wikitext_excerpt"])
    assert result.classification == "person"
    assert values(result, "birth_date")[0].value.value == "1895"
    assert values(result, "arrest_date")[0].value.value == "1938-03-22"
    assert values(result, "party_membership")[0].value.value == "б/п"
    assert values(result, "sex")[0].value.value == "male"
    assert values(result, "source_reference")[0].value.value == "Книга памяти Краснодарского края"
    assert result.name_parts.surname is None
    assert not values(result, "death_date")  # biography/execution dates are not silently invented


@pytest.mark.parametrize(
    "raw,precision,value,earliest,latest",
    [
        ("1900", "exact", "1900", None, None),
        ("около 1900", "approximate", "1900", None, None),
        ("примерно 1900 г.", "approximate", "1900", None, None),
        ("1900-05", "exact", "1900-05", None, None),
        ("05.1900", "exact", "1900-05", None, None),
        ("май 1900", "exact", "1900-05", None, None),
        ("17 мая 1900", "exact", "1900-05-17", None, None),
        ("1890–1900", "range", None, "1890", "1900"),
        ("между 1890 и 1900", "range", None, "1890", "1900"),
        ("с 1890 по 1900", "range", None, "1890", "1900"),
        ("неизвестно", "unknown", None, None, None),
        ("?", "unknown", None, None, None),
        ("190?", "unknown", None, None, None),
        ("до 1900", "unknown", None, None, None),
        ("01.02.37", "unknown", None, None, None),
        ("31.02.1900", "unknown", None, None, None),
        ("май", "exact", "май", None, None),
        ("весна 1900", "unknown", None, None, None),
        ("1900 или 1901", "unknown", None, None, None),
    ],
)
def test_dates_keep_partial_precision_and_do_not_fill_missing_parts(
    raw, precision, value, earliest, latest
):
    result = historical_date(raw, raw)
    assert result.precision == precision and result.value == value
    assert result.earliest == earliest and result.latest == latest
    assert result.original == raw


def test_explicit_calendars_are_not_converted_or_inferred():
    julian = historical_date("29.02.1900 (ст. ст.)", "29.02.1900 (ст. ст.)")
    gregorian = historical_date("29.02.1900 (н. ст.)", "29.02.1900 (н. ст.)")
    assert julian.value == "1900-02-29" and julian.calendar == "julian"
    assert gregorian.precision == "unknown" and gregorian.original
    assert historical_date("1900", "1900").calendar == "unknown"


def test_contradictory_values_are_retained_with_bidirectional_links():
    result = extract("{{Формуляр|дата рождения=1900|дата рождения=1901|пол=мужчина|пол=женщина}}")
    dates = values(result, "birth_date")
    assert [a.value.value for a in dates] == ["1900", "1901"]
    assert dates[0].contradicts_ids == (dates[1].id,)
    assert dates[1].contradicts_ids == (dates[0].id,)
    sexes = values(result, "sex")
    assert sexes[0].contradicts_ids == (sexes[1].id,)
    assert any("Potential conflicting" in issue for issue in result.issues)


def test_coarse_and_precise_overlapping_dates_and_unknown_values_are_not_false_conflicts():
    result = extract(
        "{{Формуляр|дата рождения=1900|дата рождения=12.05.1900|дата рождения=неизвестно}}"
    )
    assert len(values(result, "birth_date")) == 3
    assert all(not a.contradicts_ids for a in values(result, "birth_date"))


def test_multiple_numbered_arrests_and_occupations_are_not_a_single_fact_conflict():
    result = extract(
        "{{Формуляр|дата ареста 1=1900|дата ареста 2=1901|профессия=учитель|профессия=столяр}}"
    )
    assert len(values(result, "arrest_date")) == 2
    assert not any(a.contradicts_ids for a in result.record.assertions)


def test_unknown_template_values_are_preserved_without_expansion_or_guessing():
    result = extract(
        "{{Формуляр|дата рождения={{Дата|1900|1|1}}|место рождения={{Неизвестно|Казань}}|новое поле={{x|a=b}}}}"
    )
    assert values(result, "birth_date")[0].value.precision == "unknown"
    assert values(result, "birth_date")[0].value.original == "{{Дата|1900|1|1}}"
    assert values(result, "birth_place")[0].value.value is None
    assert result.fields[-1].issue == "unknown_field"
    assert result.fields[-1].raw_value == "{{x|a=b}}"


def test_nested_pipes_comments_and_citation_numbers_do_not_corrupt_field_boundaries():
    result = extract(
        "{{Формуляр|место рождения=[[Казань|г. Казань]]<ref>1901</ref>|пол=<!--коммент-->мужчина|дата рождения=1900}}"
    )
    assert values(result, "birth_place")[0].value.value == "г. Казань"
    assert values(result, "birth_date")[0].value.value == "1900"
    assert all(result.record.content[f.start : f.end] == f.quote for f in result.fields)


def test_source_title_is_not_split_into_inferred_name_components():
    result = extract("{{Формуляр|пол=мужчина}}")
    assert result.name_parts.surname is None
    assert not values(result, "surname")
    common = to_matching_dataset(result)
    assert common.mentions[0].name.precision == "unknown"
    assert common.identities == () and common.hypotheses == ()
    assert common.mentions[0].person_id is None


@pytest.mark.parametrize(
    "content,namespace,kind",
    [
        ("Plain information page", 0, "not_person"),
        ("#REDIRECT [[Other]]", 0, "not_person"),
        ("{{Формуляр|пол=мужчина}}", 10, "not_person"),
        ("{{Необычная карточка|пол=мужчина}}", 0, "unsupported"),
        ("{{Wrapper|пример={{Формуляр|пол=мужчина}}}}", 0, "unsupported"),
        ("{{Формуляр|пол=мужчина}}{{Формуляр|пол=женщина}}", 0, "ambiguous"),
        ("{{Формуляр|пол=мужчина", 0, "malformed"),
    ],
)
def test_nonperson_unsupported_ambiguous_and_broken_pages_are_not_subject_facts(
    content, namespace, kind
):
    result = extract(content, namespace=namespace)
    assert result.classification == kind
    assert result.record.assertions == ()
    assert to_matching_dataset(result).mentions == ()


def test_explicit_profile_can_support_a_separately_verified_custom_template():
    extractor = OpenListRecordExtractor(
        ExtractionProfile(templates=("Анкета",), field_aliases={"дата": "birth_date"})
    )
    result = extractor.extract(record("{{Анкета|дата=1900}}"))
    assert result.classification == "person"
    assert values(result, "birth_date")[0].value.value == "1900"


def test_biography_keeps_other_peoples_details_as_text_not_subject_facts():
    text = "{{Формуляр|фамилия=Петров}}\n==Биография==\nОтец Иван родился в 1870.\n==Дополнительные данные==\nСослан в 1930.\n"
    result = extract(text)
    assert len(result.sections) == 2
    assert values(result, "biography")[0].value.value == "Отец Иван родился в 1870."
    assert values(result, "historical_details")
    assert not values(result, "birth_date") and not values(result, "arrest_date")


def test_empty_and_unknown_fields_are_distinct_from_missing_fields():
    result = extract("{{Формуляр|дата рождения=|пол=неизвестно}}")
    assert len(result.record.assertions) == 2
    assert values(result, "birth_date")[0].value.precision == "unknown"
    assert values(result, "sex")[0].value.original == "неизвестно"
    assert not values(result, "death_date")


def test_common_projection_validates_unchanged_project_contracts_and_provenance():
    result = extract(
        "{{Формуляр|фио=Петров Иван|фамилия=Петров|имя=Иван|дата рождения=1900|пол=мужчина|пол=женщина}}"
    )
    dataset = to_matching_dataset(result)
    assert dataset.inputs[0].sha256 == result.record.content_sha256
    assert dataset.source_snapshot["original_text"] == result.record.content
    assert dataset.mentions[0].person_id is None and not dataset.identities
    assert all(f.status == "proposed" for f in dataset.facts)
    components = to_shared_components(result)
    contracts = Path(__file__).resolve().parents[3] / "contracts"
    for name, objects in (
        ("Source", [components["source"]]),
        ("PersonMention", components["mentions"]),
        ("FactAssertion", components["facts"]),
    ):
        schema = json.loads((contracts / f"{name}.json").read_text(encoding="utf-8"))[
            "output_schema"
        ]
        for obj in objects:
            jsonschema.Draft202012Validator(schema).validate(obj)
    assert components["source"]["kind"] == "openlist"
    assert result.source_name in components["source"]["title"]


def test_exact_spans_stable_ids_and_roundtrip():
    original = record("{{Формуляр|дата рождения=1900|дата рождения=1901}}")
    first = OpenListRecordExtractor().extract(original)
    second = OpenListRecordExtractor().extract(original)
    assert first == second
    assert original.assertions == ()
    restored = OpenListExtraction.model_validate_json(first.model_dump_json())
    assert restored == first
    assert to_matching_dataset(restored).facts


@pytest.mark.parametrize(
    "limits,text",
    [
        (ExtractionLimits(max_input_characters=3), "{{Формуляр}}"),
        (ExtractionLimits(max_parameters=1), "{{Формуляр|пол=мужчина|профессия=учитель}}"),
        (ExtractionLimits(max_nodes=1), "{{Формуляр|пол=мужчина}}"),
        (
            ExtractionLimits(max_sections=1),
            "{{Формуляр}}\n==Биография==\nТекст\n==Примечания==\nТекст",
        ),
    ],
)
def test_budgets_fail_explicitly_instead_of_silent_partial_data(limits, text):
    with pytest.raises(OpenListAdapterError):
        OpenListRecordExtractor(limits=limits).extract(record(text))


def test_long_sections_remain_in_raw_structured_sections_and_source():
    text = "{{Формуляр}}\n==Биография==\n" + "Сведения " * 2000
    result = extract(text)
    assert len(result.sections[0].text) > 10000
    assert not values(result, "biography")
    assert result.record.content == text
    assert any("quote budget" in issue for issue in result.issues)


def test_input_checksum_tampering_is_rejected():
    tampered = record("{{Формуляр}}").model_copy(update={"content": "changed"})
    with pytest.raises(ValidationError):
        OpenListRecordExtractor().extract(tampered)


def test_mixed_calendars_in_range_are_not_silently_converted():
    raw = "между 01.01.1900 (ст. ст.) и 01.01.1901 (н. ст.)"
    result = historical_date(raw, raw)
    assert result.precision == "unknown" and result.original == raw


def test_unknown_marker_inflections_and_partial_month_keep_information():
    result = extract("{{Формуляр|профессия=неизвестная|дата рождения=май}}")
    assert values(result, "occupation")[0].value.value is None
    assert values(result, "birth_date")[0].value.value == "май"
    assert values(result, "birth_date")[0].value.original == "май"


def test_calendar_survives_common_c01_projection():
    result = extract("{{Формуляр|дата рождения=29.02.1900 (ст. ст.)}}")
    dataset = to_matching_dataset(result)
    assert dataset.facts[0].calendar == "julian"
    assert dataset.facts[0].value.value == "1900-02-29"
    assert dataset.facts[0].value.original == "29.02.1900 (ст. ст.)"


def test_namespace_is_preserved_by_client_before_card_classification(offline):
    from test_client import Harness, page, pages, revision

    harness = Harness(
        [
            pages(
                page(
                    title="Template example",
                    ns=10,
                    revisions=[revision(content="{{Формуляр|пол=мужчина}}")],
                )
            )
        ]
    )
    item = harness.run(offline, lambda: harness.client.get_page(page_id=42))
    assert item.namespace == 10
    assert OpenListRecordExtractor().extract(item).classification == "not_person"


def test_real_client_to_common_models_pipeline_stays_read_only(offline):
    from test_client import Harness, page, pages, revision

    text = "{{Шаблон:Формуляр|дата рождения=1900|место рождения=[[Казань]]}}"
    harness = Harness([pages(page(revisions=[revision(content=text)]))])
    item = harness.run(offline, lambda: harness.client.get_page(page_id=42))
    result = OpenListRecordExtractor().extract(item)
    dataset = to_matching_dataset(result)
    assert dataset.inputs[0].text == text
    assert dataset.facts[0].value.value == "1900"
    assert dataset.mentions[0].person_id is None
    assert all(call.method == "GET" for call in harness.calls)


def test_common_name_is_text_and_raw_markup_remains_in_evidence():
    from genealogy_matching.preparation import prepare_records

    result = extract("{{Формуляр|фио=[[Петров]] [[Иван]]|фамилия=[[Петров]]|имя=[[Иван]]}}")
    dataset = to_matching_dataset(result)
    assert dataset.mentions[0].name.value == "Петров Иван"
    assert dataset.mentions[0].name.original is None
    assert values(result, "full_name")[0].value.original == "[[Петров]] [[Иван]]"
    prepared = prepare_records(dataset)
    assert prepared[0].name.key == "петров иван"


def test_overlong_name_is_retained_without_breaking_project_name_bounds():
    raw = "Имя" * 200
    result = extract("{{Формуляр|фио=" + raw + "}}")
    assert values(result, "full_name")[0].value.precision == "unknown"
    assert values(result, "full_name")[0].value.original == raw
    assert to_matching_dataset(result).mentions[0].name.precision == "unknown"


@pytest.mark.parametrize("alternative", ["1899", "1900-05-12", "1901"])
def test_approximate_date_does_not_become_an_exact_conflict(alternative):
    result = extract("{{Формуляр|дата рождения=около 1900|дата рождения=" + alternative + "}}")
    assert all(not a.contradicts_ids for a in values(result, "birth_date"))
    assert any("Approximate date alternatives" in issue for issue in result.issues)

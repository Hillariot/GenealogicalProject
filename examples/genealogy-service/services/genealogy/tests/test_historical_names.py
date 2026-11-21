"""EXT-02: actual morphology and RapidFuzz, with source spellings kept as evidence."""

import json
import socket
from pathlib import Path

import pytest
from genealogy_extraction import ExtractionRequest, person_extractor
from genealogy_matching import (
    CollectionCandidateSource,
    NameParts,
    RussianNameNormalizer,
    compare_names,
    from_extraction,
)
from genealogy_matching.names import MAX_VARIANTS, NORMALIZER_VERSION, NormalizedName
from genealogy_matching.preparation import prepare_records
from jsonschema import Draft202012Validator


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Normalization must work without the network")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def values(name):
    return {v.value for v in name.variants}


@pytest.mark.parametrize(
    ("raw", "component", "expected"),
    [
        ("Ивана", "given_name", "иван"),
        ("Ивану", "given_name", "иван"),
        ("Иваномъ", "given_name", "иван"),
        ("Марии", "given_name", "мария"),
        ("Ильи", "given_name", "илья"),
        ("Ивановичу", "patronymic", "иванович"),
        ("Ивановичемъ", "patronymic", "иванович"),
        ("Петровой", "surname", "петрова"),
        ("Сидоровой", "surname", "сидорова"),
        ("Іоанне Ивановиче Петрове", "full", "иоанн иванович петров"),
        ("Ѳеодоръ", "given_name", "федор"),
        ("Феодор", "given_name", "федор"),
        ("Фёдор", "given_name", "феодор"),
        ("Іоаннъ", "given_name", "иван"),
        ("Иоанн", "given_name", "иван"),
        ("Іоанномъ", "given_name", "иван"),
        ("Ѳеодору", "given_name", "федор"),
        ("Діонѵсій", "given_name", "дионисий"),
        ("МѴРОНЪ", "given_name", "мирон"),
    ],
)
def test_explained_variants_preserve_original_and_never_replace_key(raw, component, expected):
    normalizer = RussianNameNormalizer()
    result = normalizer.normalize(raw, component=component)
    assert result.original == raw and expected in values(result)
    assert all(v.explanation for v in result.variants)
    assert result.normalizer_version == NORMALIZER_VERSION
    assert NormalizedName.model_validate_json(result.model_dump_json()) == result
    current = raw
    for transformation in result.transformations:
        assert transformation.before == current
        current = transformation.after
    assert current == result.key  # Morphology/modern aliases do not rewrite the search spelling.


def test_ambiguous_case_and_gender_remain_alternatives():
    normalizer = RussianNameNormalizer()
    name = normalizer.normalize("Феодора", component="given_name")
    assert name.key == "феодора" and {"феодора", "феодор", "федор"} <= values(name)
    assert all(v.kind == "tentative" for v in name.variants if v.value != name.key)
    assert all(v.source for v in name.variants if v.value != name.key)
    surname = normalizer.normalize("Петрова", component="surname")
    assert surname.key == "петрова" and {"петров", "петрова"} <= values(surname)
    assert "петров" not in values(normalizer.normalize("Петровой", component="surname"))


def test_historical_dictionary_is_direct_sourced_and_given_name_only():
    normalizer = RussianNameNormalizer()
    name = normalizer.normalize("Ѳеодоръ", component="given_name")
    alias = next(v for v in name.variants if v.value == "федор")
    assert alias.kind == "known_variant" and "petrovsky" in alias.source
    assert name.key == "феодор"
    assert "федор" not in values(normalizer.normalize("Феодор", component="surname"))
    assert "иван" not in values(normalizer.normalize("Іоаннъ", parts=NameParts(surname="Іоаннъ")))
    assert "иванович" not in values(normalizer.normalize("Іоанновичу", component="patronymic"))
    assert "федорович" not in values(normalizer.normalize("Феодорович", component="patronymic"))
    assert compare_names("Іоаннович", "Иванович").identity_status == "unassessed"
    # A short form's two direct links never make the two full names equivalent.
    assert (
        compare_names(
            None,
            None,
            left_parts=NameParts(given_name="Александр"),
            right_parts=NameParts(given_name="Александра"),
        ).given_name.kind
        != "dictionary"
    )


@pytest.mark.parametrize(
    "raw",
    [None, "", "?", " . ", "Petrov", "стола", "надежды", "И. И.", "Петр?в", "Ксоргевичу", "мѵро"],
)
def test_abstain_on_missing_nonpersonal_damaged_and_predicted_only_readings(raw):
    result = RussianNameNormalizer().normalize(raw)
    assert result.original == raw
    assert all(v.kind == "orthographic" for v in result.variants)
    assert result.parts == NameParts()


def test_ocr_hypotheses_and_bounded_fuzzy_vocabulary_suggestions():
    normalizer = RussianNameNormalizer()
    ocr = normalizer.normalize("Пeтр0в")
    assert ocr.original == "Пeтр0в" and ocr.key == "пeтр0в"
    assert any(v.kind == "ocr" and v.value == "петров" for v in ocr.variants)
    assert {"петрив", "петрлв"} <= values(normalizer.normalize("Петр1в"))
    assert not any(v.kind == "ocr" for v in normalizer.normalize("Иван 1900 Petrov1").variants)
    suggestions = normalizer.suggest_variants("Петр?в", ["Петров", "Петроов", "Сидоров"])
    assert [v.value for v in suggestions] == ["петров"]
    assert all(v.kind == "fuzzy" and 0 < v.score < 1 for v in suggestions)
    assert "петров" not in values(normalizer.normalize("Петр?в"))
    assert normalizer.suggest_variants("И.", ["Иван"]) == ()
    assert normalizer.suggest_variants(None, ["Иван"]) == ()
    assert normalizer.suggest_variants("Петорв", ["Петров"])[0].score == pytest.approx(5 / 6)
    with pytest.raises(ValueError):
        normalizer.suggest_variants("Петров", [], limit=0)


def test_variant_products_are_bounded_and_deterministic():
    normalizer = RussianNameNormalizer()
    raw = " ".join(["Іоанна"] * 8)
    name = normalizer.normalize(raw)
    assert len(name.variants) <= MAX_VARIANTS
    assert name == normalizer.normalize(raw)
    assert len(values(name)) == len(name.variants)


def test_old_normalized_payloads_remain_readable_with_their_original_version():
    legacy = NormalizedName.model_validate(
        {
            "original": "Іоаннъ",
            "key": "иоанн",
            "variants": [
                {"value": "иоанн", "kind": "orthographic", "explanation": "Legacy search key"}
            ],
        }
    )
    assert legacy.normalizer_version == "ru-search-0.1"
    assert legacy.original == "Іоаннъ" and legacy.variants[0].source is None


def test_extraction_to_existing_prepared_records_preserves_contract_and_sources():
    extracted = person_extractor().extract(
        ExtractionRequest(
            document_id="document",
            page_id="page",
            source_id="source",
            input_version_id="ocr-1",
            text="В газете сообщили об Иване Петровиче Сидорове и Иоанне Ивановиче Петрове.",
        )
    )
    before = extracted.model_dump_json()
    dataset = from_extraction(extracted)
    prepared = prepare_records(dataset)
    assert len(prepared) == 2
    first = prepared[0]
    assert first.name.original == "Иване Петровиче Сидорове"
    assert "иван петрович сидоров" in values(first.name)
    assert first.record.mention.parts == NameParts()
    assert all(r.record.mention.person_id is None for r in prepared)
    assert not dataset.identities and not dataset.hypotheses
    index = CollectionCandidateSource(prepared)
    assert ("token", "иван") in index.blocking_keys(first)
    assert ("token", "иванович") in index.blocking_keys(prepared[1])
    assert ("token", "иоаннович") not in index.blocking_keys(prepared[1])
    assert extracted.model_dump_json() == before
    root = Path(__file__).resolve().parents[3]
    schema = json.loads((root / "contracts/PersonMention.json").read_text(encoding="utf-8"))[
        "output_schema"
    ]
    for mention in extracted.mentions:
        Draft202012Validator(schema).validate(mention.model_dump(mode="json"))

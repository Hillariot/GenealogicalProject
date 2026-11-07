"""Synthetic examples, not a measurement of historical/OCR accuracy."""

import pytest
from genealogy_matching import (
    NameParts,
    RussianNameNormalizer,
    VariantDictionary,
    VariantEntry,
    compare_names,
    normalize_name,
    search_variants,
)


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        ("Алексѣй", "алексей"),
        ("Ѳедоръ", "федор"),
        ("Иванъ", "иван"),
        ("Іоаннъ", "иоанн"),
        ("ПЁТР", "петр"),
        ("Пе\u0308тр", "петр"),
        ("  Петровъ,\n\tИванъ; Ивановичъ. ", "петров иван иванович"),
        ("Салтыков‐Щедринъ", "салтыков-щедрин"),
        ("мѵро", "мѵро"),
        ("объезд", "объезд"),
        ("а-яъ", "а-яъ"),
        ("Петр?в", "петр?в"),
        ("", None),
        (" . , ", None),
        (None, None),
    ],
)
def test_historical_unicode_separators_preserve_original_and_idempotence(raw, key):
    n = normalize_name(raw)
    assert n.original == raw and n.key == key
    again = normalize_name(n.key)
    assert again.key == key and not again.transformations


def test_transformations_are_replayable_and_yo_is_only_a_search_spelling():
    n = normalize_name("  ѲЁДОРЪ ")
    current = n.original
    for step in n.transformations:
        assert step.before == current
        current = step.after
    assert current == n.key == "федор"
    assert {s.rule for s in n.transformations} >= {
        "historical_letters_ѣ_і_ѳ",
        "yo_search_fold",
        "terminal_hard_sign_after_consonant",
    }
    assert compare_names("Фёдор", "Федор").full.kind == "orthographic"


@pytest.mark.parametrize(
    ("a", "b", "kind"),
    [
        ("Петров", "Петров", "exact"),
        ("Алексѣй", "Алексей", "orthographic"),
        ("Петров", "Петр0в", "fuzzy"),
        ("Петров", "Петорв", "fuzzy"),
        ("Петров", "Петро", "fuzzy"),
        ("Петров", "Петроов", "fuzzy"),
        ("Петров", "Пeтров", "fuzzy"),
        ("Петров", "Петр?в", "fuzzy"),
        ("Петр?в", "Петр?в", "fuzzy"),
        ("Петров", "Сидоров", "different"),
        ("И.", "Иван", "insufficient"),
        ("?", "Иван", "insufficient"),
        (None, "Иван", "insufficient"),
        ("", "", "insufficient"),
    ],
)
def test_spelling_classes_do_not_confirm_identity(a, b, kind):
    result = compare_names(a, b)
    assert result.full.kind == kind and result.identity_status == "unassessed"
    assert result.full.left.original == a and result.full.right.original == b


def test_missing_patronymic_and_component_details():
    result = compare_names(
        "Петровъ Іоаннъ",
        "Петр0в Иван",
        left_parts=NameParts(surname="Петровъ", given_name="Іоаннъ"),
        right_parts=NameParts(surname="Петр0в", given_name="Иван"),
    )
    assert result.surname.kind == "fuzzy"
    assert result.given_name.kind == "dictionary"
    assert result.patronymic.kind == "insufficient"
    assert normalize_name("Петров Иван").parts == NameParts()


def test_dictionary_applies_only_to_explicit_given_name_no_transitive_aliases():
    variants = search_variants("Іоаннъ", component="given_name")
    assert any(v.value == "иван" and v.kind == "known_variant" for v in variants)
    assert not any(v.value == "иван" for v in search_variants("Іоаннъ", component="surname"))
    n = RussianNameNormalizer()
    result = n.compare(
        None,
        None,
        left_parts=NameParts(given_name="Саша"),
        right_parts=NameParts(given_name="Александр"),
    )
    assert result.given_name.kind == "tentative"
    result = n.compare(
        None,
        None,
        left_parts=NameParts(given_name="Александра"),
        right_parts=NameParts(given_name="Александр"),
    )
    assert result.given_name.kind != "dictionary"


def test_explicit_dictionary_izhitsa_and_abbreviation_do_not_change_original():
    dictionary = VariantDictionary(
        version="local-reviewed-1",
        entries=(
            VariantEntry(
                left="мѵрон",
                right="мирон",
                kind="tentative",
                reason="Explicit local reading hypothesis; requires review",
            ),
            VariantEntry(
                left="алекс",
                right="александр",
                kind="abbreviation",
                reason="Explicit local abbreviation; ambiguous outside this source",
            ),
        ),
    )
    normalizer = RussianNameNormalizer(dictionary)
    n = normalizer.normalize("Мѵронъ", component="given_name")
    assert n.original == "Мѵронъ" and n.key == "мѵрон"
    assert any(v.kind == "tentative" and v.value == "мирон" for v in n.variants)
    result = normalizer.compare(
        None,
        None,
        left_parts=NameParts(given_name="Алекс"),
        right_parts=NameParts(given_name="Александр"),
    )
    assert result.given_name.kind == "abbreviation"


def test_conservative_surname_patronymic_and_ocr_variants():
    assert normalize_name("Петрова").key != normalize_name("Петров").key
    assert normalize_name("Ивановичу").key != normalize_name("Иванович").key
    assert normalize_name("Пет-\nров").key != normalize_name("Петров").key
    assert not any(v.kind == "ocr" for v in search_variants("Petrov"))
    assert any(v.value == "петров" and v.kind == "ocr" for v in search_variants("Петр0в"))
    assert normalize_name("И. И.").key == "и и"


def test_invalid_configuration_is_rejected():
    with pytest.raises(ValueError):
        normalize_name("а" * 513)
    with pytest.raises(ValueError):
        RussianNameNormalizer(fuzzy_threshold=0)
    with pytest.raises(ValueError):
        VariantEntry(left="Иван", right="иоанн", kind="known_variant", reason="bad key")
    entry = VariantEntry(left="иван", right="иоанн", kind="known_variant", reason="test")
    with pytest.raises(ValueError):
        VariantDictionary(version="test", entries=(entry, entry))

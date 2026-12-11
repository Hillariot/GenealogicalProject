"""Offline evidence and control-set regressions, not model quality measurements."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import httpx
import pytest
from genealogy_extraction.benchmark import evaluate, load_cases
from genealogy_extraction.qwen import QwenInvalidOutput
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_extraction.reference_source import W, numbered_paragraphs
from test_qwen import GOLD, client, native_columns, prompt_input, prompts, source


def mention(mid, name, quote=None):
    return {"id": mid, "name": name, "quote": quote or name}


def claim(subject, predicate, value, quote, related=None):
    return {
        "subject": subject,
        "predicate": predicate,
        "value": value,
        "quote": quote,
        "related": related,
    }


def infer(text, reply, kind="metric_book"):
    runtime, calls = client(reply)
    return QwenExtractor(runtime).extract(source(text, kind)), calls


def test_normalized_name_aligns_full_old_spelling_in_context_instead_of_inventing_a_part():
    raw = "Іоаннъ Сергѣевичъ Козловъ"
    text = f"Запись №1. Рождение\nРодившийся: {raw}\nОтец: Сергѣй Козловъ"
    result, calls = infer(
        text,
        {
            "mentions": [
                mention(
                    "child", "Иоанн Сергеевич Козлов", f"Родившийся: {raw}\nОтец: Сергѣй Козловъ"
                ),
                mention("bogus", "Иоанн Сергеевич Сидоров", raw),
            ],
            "facts": [claim("child", "given_name", "Иоанн", "Іоаннъ")],
        },
    )
    (actual,) = result.mentions
    assert actual.original_text == actual.name.original == raw
    assert actual.name.value == "Иоанн Сергеевич Козлов"
    assert actual.source_refs[0].quote == raw
    assert result.facts[0].value.original == "Іоаннъ"
    assert "qwen_unresolved_output" in result.records[0].issues
    assert len(prompts(calls)) == 2


@pytest.mark.parametrize(
    ("text", "kind", "lesson"),
    [
        (
            "Запись №1. Крещение\nКрещёнъ Иванъ",
            "metric_book",
            "Различайте даты рождения и крещения",
        ),
        ("Запись №1. Брак\nЖених: Иванъ", "metric_book", "Отделяйте жениха и невесту"),
        ("Запись №1. Смерть\nУмерший: Иванъ", "metric_book", "дата погребения"),
        ("Двор №1\nГлава двора: Иванъ", "revision_list", "предыдущей ревизии"),
    ],
)
def test_record_specific_prompt_keeps_existing_wire_schema_and_non_thinking(text, kind, lesson):
    _, calls = infer(text, {"mentions": [], "facts": []}, kind)
    body = calls[-1][1]
    assert lesson in body["messages"][0]["content"]
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"][1]["content"].endswith("/no_think")
    assert body["response_format"]["type"] == "json_schema"
    assert set(body["response_format"]["schema"]["properties"]) == {"mentions", "facts"}
    assert body["max_tokens"] < 4096


@pytest.mark.parametrize(
    ("raw", "proposed", "precision", "value", "bounds"),
    [
        ("около 1860 года", "1860", "approximate", "1860", (None, None)),
        ("между 1860 и 1862 годами", "между 1860 и 1862 годами", "range", None, ("1860", "1862")),
        ("с 1860 года по 1862 год", "с 1860 года по 1862 год", "range", None, ("1860", "1862")),
        ("1860–1862", "1860–1862", "range", None, ("1860", "1862")),
        ("12 мая", "12 мая", "exact", "12 мая", (None, None)),
        ("мая 1879 г.", "1879-05", "exact", "1879-05", (None, None)),
        ("27-го 1884 г.", "27-го 1884 г.", "unknown", None, (None, None)),
        ("неизвестна", "неизвестна", "unknown", None, (None, None)),
        ("не ранее 1860 года", "не ранее 1860 года", "unknown", None, (None, None)),
    ],
)
def test_date_uncertainty_is_derived_from_full_source_form(raw, proposed, precision, value, bounds):
    prefix = "Запись №1. Рождение\nРодившийся: Иванъ\n"
    line = "Дата рождения: " + raw
    quote = "1860" if precision == "approximate" else line
    result, calls = infer(
        prefix + line,
        {
            "mentions": [mention("child", "Иванъ")],
            "facts": [claim("child", "birth_date", proposed, quote)],
        },
    )
    (fact,) = result.facts
    assert (fact.value.precision, fact.value.value, fact.value.original) == (precision, value, raw)
    assert (fact.value.earliest, fact.value.latest) == bounds
    assert raw in fact.source_refs[0].quote
    assert len(prompts(calls)) == 1


def test_fabricated_dates_and_age_digits_inside_other_values_are_rejected_individually():
    text = (
        "Запись №1. Рождение\nРодившийся: Иванъ\n"
        "Дата рождения: 12 мая 1860 года\nДата крещения: 15 мая 1860 года\n"
        "Отец: Пётръ Козловъ, около 30 лет"
    )
    good = claim("child", "birth_date", "1860-05-12", "Дата рождения: 12 мая 1860 года")
    age = claim("father", "age", "30 лет", "30 лет")
    result, calls = infer(
        text,
        {
            "mentions": [mention("child", "Иванъ"), mention("father", "Пётръ Козловъ")],
            "facts": [
                good,
                age,
                claim("child", "birth_date", "1860-05-17", "Дата рождения: 12 мая 1860 года"),
                claim("child", "birth_date", "15 мая 1860 года", "Дата крещения: 15 мая 1860 года"),
                claim(
                    "father", "birth_date", "12 мая 1860 года", "Дата рождения: 12 мая 1860 года"
                ),
                claim("father", "age", "0 лет", "около 30 лет"),
            ],
        },
    )
    assert [(f.predicate, f.value.value, f.value.precision) for f in result.facts] == [
        ("birth_date", "1860-05-12", "exact"),
        ("age", "30 лет", "approximate"),
    ]
    assert len(prompts(calls)) == 2 and "qwen_unresolved_output" in result.records[0].issues
    assert result.facts[1].value.original == "около 30 лет"


def test_contradictory_source_dates_are_preserved_and_linked():
    a, b = ("Дата рождения: 1860 г.", "Дата рождения: 1862 г.")
    result, calls = infer(
        "Запись №1. Рождение\nРодившийся: Иванъ\n" + a + "\n" + b,
        {
            "mentions": [mention("p", "Иванъ")],
            "facts": [
                claim("p", "birth_date", year, quote)
                for year, quote in zip(("1860", "1862"), (a, b), strict=True)
            ],
        },
    )
    left, right = result.facts
    assert left.contradicts_ids == [right.id] and right.contradicts_ids == [left.id]
    assert "conflicting_source_values" in result.records[0].issues
    assert len(prompts(calls)) == 2
    assert result.reviews


def test_kozlovka_parent_citations_can_omit_child_when_both_roles_are_supported():
    case = next(case for case in GOLD["cases"] if case["id"] == "baptism-851")
    names = case["mentions"]
    result, calls = infer(
        case["text"],
        {
            "mentions": [mention(str(i), value) for i, value in enumerate(names)],
            "facts": [
                claim("0", "father", names[1], names[1], "1"),
                claim("0", "mother", names[2], names[2], "2"),
                claim("0", "godparent", names[3], names[3], "3"),
                claim("0", "father", names[3], names[3], "3"),
                claim("0", "birth_date", "27 мая 1884 г.", "27-го 1884 г."),
            ],
        },
    )
    assert [f.predicate for f in result.facts] == ["father", "mother", "godparent"]
    by_id = {m.id: m for m in result.mentions}
    for fact, raw in zip(result.facts, names[1:4], strict=True):
        assert by_id[fact.subject_id].original_text == names[0]
        assert by_id[fact.depends_on_ids[-1]].original_text == raw
        assert raw in fact.source_refs[0].quote
    assert "Родители" in result.facts[0].source_refs[0].quote
    assert "жена" in result.facts[1].source_refs[0].quote
    assert len(prompts(calls)) == 2


def test_kozlovka_marriage_cites_actual_fathers_of_groom_and_bride():
    case = next(case for case in GOLD["cases"] if case["id"] == "marriage-73")
    father, groom, bride, other_father, *_ = case["mentions"]
    result, calls = infer(
        case["text"],
        {
            "mentions": [
                mention(key, value)
                for key, value in {
                    "f": father,
                    "g": groom,
                    "b": bride,
                    "of": other_father,
                }.items()
            ],
            "facts": [
                claim("g", "father", father, father, "f"),
                claim("b", "father", other_father, other_father, "of"),
                claim("f", "marriage_date", "1877-01-16", "16 января 1877 г. брак"),
            ],
        },
    )
    assert [f.predicate for f in result.facts] == ["father", "father"]
    assert "сынъ" in result.facts[0].source_refs[0].quote
    assert "дочь" in result.facts[1].source_refs[0].quote
    assert len(prompts(calls)) == 2


def test_kozlovka_keeps_both_guarantor_groups_in_same_marriage():
    case = next(case for case in GOLD["cases"] if case["id"] == "marriage-73")
    _, groom, bride, _, *guarantors = case["mentions"]
    result, calls = infer(
        case["text"],
        {
            "mentions": [mention("g", groom), mention("b", bride)]
            + [mention(f"w{i}", name) for i, name in enumerate(guarantors)],
            "facts": [
                claim("g" if i < 2 else "b", "guarantor", name, name, f"w{i}")
                for i, name in enumerate(guarantors)
            ],
        },
    )
    assert [f.value.original for f in result.facts] == guarantors
    assert [f.subject_id for f in result.facts] == [
        result.mentions[0].id,
        result.mentions[0].id,
        result.mentions[1].id,
        result.mentions[1].id,
    ]
    assert len(prompts(calls)) == 2
    assert result.reviews


def test_neither_same_surname_nor_witness_role_proves_kinship_across_households():
    first = "Двор №1\nГлава двора: Иванъ Козловъ, 40 лет"
    second = "Двор №2\nГлава двора: Пётръ Козловъ, 55 лет"

    def model(body):
        (entry,) = prompt_input(body)["segments"]
        if entry == second:
            return {"mentions": [mention("p", "Пётръ Козловъ")], "facts": []}
        return {
            "mentions": [mention("i", "Иванъ Козловъ"), mention("p", "Пётръ Козловъ")],
            "facts": [
                claim("i", "father", "Пётръ Козловъ", "Пётръ Козловъ", "p"),
                claim("i", "age", "40 лет", "Иванъ Козловъ, 40 лет"),
            ],
        }

    result, calls = infer(first + "\n" + second, model, "revision_list")
    assert [f.predicate for f in result.facts] == ["age"]
    assert [p["segments"] for p in prompts(calls)] == [[first], [second], [first], [second]]
    assert len(result.mentions) == 2


def test_guarantor_cannot_be_attached_to_wrong_side_or_treated_as_relative():
    text = (
        "16 января 1877 г. брак\nЖених: Иванъ Козловъ\nНевеста: Марія Попова\n"
        "Поручитель по жениху: Пётръ Козловъ"
    )
    result, _ = infer(
        text,
        {
            "mentions": [
                mention("g", "Иванъ Козловъ"),
                mention("b", "Марія Попова"),
                mention("p", "Пётръ Козловъ"),
            ],
            "facts": [
                claim("g", "guarantor", "Пётръ Козловъ", "Пётръ Козловъ", "p"),
                claim("b", "guarantor", "Пётръ Козловъ", "Пётръ Козловъ", "p"),
                claim("g", "father", "Пётръ Козловъ", text, "p"),
                claim("p", "record_role", "отец", "Поручитель по жениху: Пётръ Козловъ"),
            ],
        },
    )
    assert [f.predicate for f in result.facts] == ["guarantor"]


def test_omitted_bride_does_not_turn_her_father_into_the_bride():
    text = (
        "16 января 1877 г. брак\nЖених: Иона Дюжинькинъ\n"
        "Невеста Дѣвица Параскева Чичинкина, крестьянина Егора Чичинкина дочь"
    )
    result, _ = infer(
        text,
        {
            "mentions": [
                mention("g", "Иона Дюжинькинъ"),
                mention("f", "Егора Чичинкина"),
            ],
            "facts": [
                claim("g", "spouse", "Егора Чичинкина", "Егора Чичинкина", "f"),
                claim("f", "record_role", "bride", "Егора Чичинкина"),
            ],
        },
    )
    assert not result.facts
    assert "qwen_unresolved_output" in result.records[0].issues


def test_literal_value_requires_corresponding_property_and_owner():
    text = "Иванъ Козловъ, занятие: кузнец, его сынъ Семёнъ, проживает в Тамбове"
    result, _ = infer(
        text,
        {
            "mentions": [mention("i", "Иванъ Козловъ"), mention("s", "Семёнъ")],
            "facts": [
                claim("i", "occupation", "кузнец", "занятие: кузнец"),
                claim("i", "residence", "Тамбове", "проживает в Тамбове"),
                claim("s", "occupation", "Тамбове", "проживает в Тамбове"),
            ],
        },
        kind="other",
    )
    assert [(fact.predicate, fact.value.value) for fact in result.facts] == [
        ("occupation", "кузнец"),
    ]


def test_revision_keeps_current_and_previous_age_on_same_line():
    text = "Двор №1\nГлава двора: Иванъ Козловъ, 45 лет, по предыдущей ревизии около 38 лет"
    result, _ = infer(
        text,
        {
            "mentions": [mention("i", "Иванъ Козловъ")],
            "facts": [
                claim("i", "age", "45 лет", "45 лет"),
                claim("i", "age_previous", "38 лет", "около 38 лет"),
                claim("i", "age", "38 лет", "около 38 лет"),
            ],
        },
        kind="revision_list",
    )
    assert [(f.predicate, f.value.precision) for f in result.facts] == [
        ("age", "exact"),
        ("age_previous", "approximate"),
    ]


def test_revision_numeric_cells_use_explicit_age_column_and_matching_row():
    req = native_columns(
        "Мужеский пол\nДвор №5\n1. Иванъ Сидоровъ\n2. Семёнъ Сидоровъ",
        "Возраст мужчин ныне (лет)\nДвор №5\n1: 45\n2: 20",
        "Возраст мужчин по предыдущей ревизии (лет)\nДвор №5\n1: 37\n2: ?",
        interleaved=True,
    ).model_copy(update={"document_type": "revision_list"})
    runtime, _ = client(
        {
            "mentions": [mention("i", "Иванъ Сидоровъ"), mention("s", "Семёнъ Сидоровъ")],
            "facts": [
                claim("i", "age", "45 лет", "1: 45"),
                claim("i", "age_previous", "37", "1: 37"),
                claim("s", "age_previous", "?", "2: ?"),
                claim("s", "age", "45", "1: 45"),
                claim("i", "age_previous", "45", "1: 45"),
            ],
        }
    )
    result = QwenExtractor(runtime).extract(req)
    assert [(f.predicate, f.value.value) for f in result.facts] == [
        ("age", "45 лет"),
        ("age_previous", "37 лет"),
        ("age_previous", None),
    ]
    assert [f.source_refs[0].quote for f in result.facts] == ["1: 45", "1: 37", "2: ?"]
    assert "qwen_unresolved_output" in result.records[0].issues


def test_failed_correction_does_not_erase_another_record():
    first = "28 июня 1879 г. родился Иванъ"
    second = "29 июня 1879 г. родился Николай"
    attempts = 0

    def model(body):
        nonlocal attempts
        if prompt_input(body)["segments"] == [first]:
            return {
                "mentions": [mention("i", "Иванъ")],
                "facts": [claim("i", "birth_date", "1879-06-28", first)],
            }
        attempts += 1
        if attempts == 1:
            return "{invalid"
        raise httpx.ReadTimeout("test-only")

    runtime, _ = client(model, retries=0)
    result = QwenExtractor(runtime).extract(source(first + "\n" + second))
    assert [fact.value.value for fact in result.facts] == ["1879-06-28"]
    assert "qwen_unresolved_output" in result.records[1].issues
    assert any("Уточнение недоступно" in text for text in result.limitations)
    assert attempts == 2


def test_malformed_json_repair_sends_only_the_same_record_and_diagnostic():
    first = "28 июня 1879 г. родился Иванъ"
    second = "29 июня 1879 г. родился Николай"

    def reply(body):
        (segment,) = prompt_input(body)["segments"]
        reviewing = "Дополнительная независимая проверка" in body["messages"][0]["content"]
        if segment == first:
            if not reviewing:
                return 'broken {"private_output":'
            return {
                "mentions": [mention("i", "Иванъ")],
                "facts": [claim("i", "birth_date", "1879-06-28", first)],
            }
        return {"mentions": [mention("n", "Николай")], "facts": []}

    result, calls = infer(first + "\n" + second, reply)
    assert [p["segments"] for p in prompts(calls)] == [[first], [second], [first], [second]]
    generated = [body for path, body in calls if path == "/v1/chat/completions"]
    assert "корректным JSON" in generated[2]["messages"][0]["content"]
    assert "private_output" not in str(generated[2]) and second not in str(generated[2])
    assert [fact.value.value for fact in result.facts] == ["1879-06-28"]


def test_irreparable_output_stops_after_one_repair():
    runtime, calls = client('{"mentions":[],"mentions":[],"facts":[]}')
    with pytest.raises(QwenInvalidOutput, match="Повторяющиеся ключи"):
        QwenExtractor(runtime).extract(source("28 июня 1879 г. родился Иванъ"))
    assert len(prompts(calls)) == 2


def test_schema_rejection_and_failed_repair_keep_first_verified_fact():
    text = "28 июня 1879 г. родился Иванъ"
    replies = iter(
        [
            {
                "mentions": [mention("p", "Иванъ")],
                "facts": [
                    claim("p", "birth_date", "1879-06-28", text),
                    claim("p", "age", 23, text),
                ],
            },
            "invalid",
        ]
    )
    result, calls = infer(text, lambda _: next(replies))
    assert [fact.value.value for fact in result.facts] == ["1879-06-28"]
    assert "qwen_unresolved_output" in result.records[0].issues
    generated = [body for path, body in calls if path == "/v1/chat/completions"]
    assert "facts.1.value" in generated[1]["messages"][0]["content"]
    assert len(generated) == 2


def test_semantic_repair_adds_corrected_fact_without_erasing_first_accepted_fact():
    text = "Запись №1. Рождение\nРодившийся: Иванъ\nДата рождения: 1860 г.\nОтец: Пётръ"
    replies = iter(
        [
            {
                "mentions": [mention("c", "Иванъ"), mention("f", "Пётръ")],
                "facts": [
                    claim("c", "father", "Пётръ", "Отец: Пётръ", "f"),
                    claim("c", "birth_date", "1870", "Дата рождения: 1860 г."),
                ],
            },
            {
                "mentions": [mention("c2", "Иванъ")],
                "facts": [
                    claim("c2", "birth_date", "1860", "Дата рождения: 1860 г."),
                ],
            },
        ]
    )
    result, calls = infer(text, lambda _: next(replies))
    assert [(f.predicate, f.value.value) for f in result.facts] == [
        ("father", "Пётръ"),
        ("birth_date", "1860"),
    ]
    assert len(prompts(calls)) == 2 and not result.records[0].uncertain


def test_control_set_scores_expanded_anchored_name_and_alternate_literal_quote(tmp_path):
    text = "28 июня 1879 г. родилась Ольга Сергѣевна Козлова\nМать: Анна Козлова"
    gold = tmp_path / "gold.json"
    gold.write_text(
        json.dumps(
            {
                "review": "manual_source_review",
                "cases": [
                    {
                        "id": "birth",
                        "document_type": "metric_book",
                        "text": text,
                        "coverage": ["mention", "birth_date", "mother"],
                        "mentions": ["Ольга", "Анна Козлова"],
                        "facts": [
                            ["birth_date", "Ольга", "1879-06-28", "exact"],
                            ["mother", "Ольга", "Анна Козлова", "exact"],
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cases = list(load_cases(gold))
    runtime, _ = client(
        {
            "mentions": [
                mention("p", "Ольга Сергеевна Козлова", text.splitlines()[0]),
                mention("m", "Анна Козлова"),
            ],
            "facts": [
                claim("p", "birth_date", "1879-06-28", "28 июня 1879 г."),
                claim("p", "mother", "Анна Козлова", "Анна Козлова", "m"),
            ],
        }
    )
    result = QwenExtractor(runtime).extract(cases[0][0])
    assert evaluate([result], cases)["micro"]["f1"] == 1
    result.facts[0].value.value = "1879-06-29"
    assert evaluate([result], cases)["per_type"]["birth_date"]["tp"] == 0


def word_example():
    ns = W[1:-1]
    payload = BytesIO()
    with ZipFile(payload, "w") as docx:
        docx.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{ns}"><w:body><w:p><w:pPr><w:numPr>'
            '<w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>'
            "<w:r><w:t>июня 1879 г. родилась Ольга</w:t></w:r></w:p>"
            '<w:p><w:pPr><w:pStyle w:val="Indexed"/></w:pPr><w:r><w:t>Контекст</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:pStyle w:val="Indexed"/><w:numPr><w:numId w:val="0"/></w:numPr>'
            "</w:pPr><w:r><w:t>Без номера</w:t></w:r></w:p></w:body></w:document>",
        )
        docx.writestr(
            "word/styles.xml",
            f'<w:styles xmlns:w="{ns}"><w:style w:styleId="Indexed"><w:pPr><w:numPr>'
            '<w:numId w:val="1"/></w:numPr></w:pPr></w:style></w:styles>',
        )
        docx.writestr(
            "word/numbering.xml",
            f'<w:numbering xmlns:w="{ns}"><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0">'
            '<w:start w:val="28"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/>'
            '</w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/>'
            "</w:num></w:numbering>",
        )
        docx.writestr(
            "[Content_Types].xml",
            '<Types><Override PartName="/word/document.xml" ContentType='
            '"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
    return payload.getvalue()


def test_word_numbering_flags_reference_date_as_data_preparation_issue(tmp_path):
    raw = word_example()
    path = tmp_path / "reference.docx"
    path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    assert numbered_paragraphs(path, sha) == {1, 2}
    with pytest.raises(ValueError, match="checksum"):
        numbered_paragraphs(path, "0" * 64)
    gold = tmp_path / "gold.json"
    gold.write_text(
        json.dumps(
            {
                "review": "manual_source_review",
                "source_sha256": sha,
                "cases": [
                    {
                        "id": "word",
                        "document_type": "other",
                        "paragraphs": [1],
                        "text": "июня 1879 г. родилась Ольга",
                        "mentions": ["Ольга"],
                        "coverage": ["mention", "birth_date"],
                        "facts": [["birth_date", "Ольга", "1879-06-28", "exact"]],
                    },
                    {
                        "id": "word-full-date",
                        "document_type": "other",
                        "paragraphs": [1],
                        "text": "28 июня 1879 г. родилась Ольга",
                        "mentions": ["Ольга"],
                        "coverage": ["mention", "birth_date"],
                        "facts": [["birth_date", "Ольга", "1879-06-28", "exact"]],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    issues = []
    case, complete_case = load_cases(gold, source_docx=path, source_issues=issues)
    assert set(case[1]) == {"mention"}
    assert set(complete_case[1]) == {"mention", "birth_date"}
    assert {issue["code"] for issue in issues} == {
        "docx_numbering_review",
        "date_not_supported_by_reference_excerpt",
    }


def test_existing_docx_import_omits_word_list_number():
    import_text = pytest.importorskip("genealogy_api.document_text")
    assert (
        import_text.extract_docx(BytesIO(word_example())).splitlines()[0]
        == "июня 1879 г. родилась Ольга"
    )


def test_kozlovka_reference_missing_month_is_separate_from_model_quality():
    path = Path(__file__).parents[1] / "experiment/kozlovka-gold.json"
    issues = []
    cases = list(load_cases(path, source_issues=issues))
    assert len(cases) == 9
    assert ("baptism-851", "source_date_missing_month") in {
        (issue["case"], issue["code"]) for issue in issues
    }
    assert not any(issue["code"] == "date_not_supported_by_reference_excerpt" for issue in issues)

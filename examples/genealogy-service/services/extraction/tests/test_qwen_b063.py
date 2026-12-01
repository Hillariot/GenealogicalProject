"""B-06.3: source evidence and OCR scope on fixed mock replies, not model accuracy."""

import copy

import pytest
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_extraction.segmentation import record_units
from genealogy_ocr.layout import PageLayout, TextArea
from genealogy_ocr.result import OCRFragment
from genealogy_ocr.structure import attach_structure
from test_qwen import client, prompt_input, prompts, source
from test_qwen_quality import claim, infer, mention


@pytest.mark.parametrize(
    "raw,normalized",
    [
        ("И. И. Ивановъ", "И. И. Иванов"),
        ("И.И. Ивановъ", "И.И. Иванов"),
        ("І. Петровъ", "И. Петров"),
        ("Петру Иванову", "Петру Иванову"),
        ("Анна", "Анна"),
    ],
)
def test_partial_initial_and_inflected_names_keep_original(raw, normalized):
    result, _ = infer(
        f"Свидетель: {raw}", {"mentions": [mention("p", raw)], "facts": []}, kind="other"
    )
    assert result.mentions[0].original_text == result.mentions[0].name.original == raw
    assert result.mentions[0].name.value == normalized
    assert result.mentions[0].person_id is None


def test_initial_does_not_certify_invented_given_name_or_missing_surname():
    result, calls = infer(
        "И. Ивановъ, возраст: 30 лет",
        {
            "mentions": [
                mention("p", "И. Ивановъ"),
                mention("invented", "Иван Иванович Иванов", "И. Ивановъ"),
            ],
            "facts": [
                claim("p", "given_name", "Иван", "И. Ивановъ"),
                claim("p", "age", "30 лет", "30 лет"),
            ],
        },
        kind="other",
    )
    assert len(result.mentions) == 1
    assert [f.predicate for f in result.facts] == ["age"]
    assert len(prompts(calls)) == 2


@pytest.mark.parametrize(
    "predicate,subject,target,valid",
    [
        ("parent", "son", "parent", True),
        ("child", "parent", "son", True),
        ("child", "son", "parent", False),
        ("father", "son", "parent", False),
    ],
)
def test_child_direction_matches_existing_relationship_engine(predicate, subject, target, valid):
    names = {"son": "Пётръ", "parent": "Иванъ"}
    text = "Пётръ сынъ Иванъ"
    result, _ = infer(
        text,
        {
            "mentions": [mention(k, v) for k, v in names.items()],
            "facts": [claim(subject, predicate, names[target], text, target)],
        },
        kind="other",
    )
    assert bool(result.facts) is valid
    if valid:
        by_id = {m.id: m.original_text for m in result.mentions}
        assert by_id[result.facts[0].subject_id] == names[subject]
        assert by_id[result.facts[0].depends_on_ids[-1]] == names[target]
        assert result.facts[0].status == "proposed"


@pytest.mark.parametrize(
    "predicate,subject,target",
    [("adoptive_parent", "child", "adult"), ("adoptive_child", "adult", "child")],
)
def test_adoption_is_explicit_and_never_biological(predicate, subject, target):
    text = "Иванъ усыновилъ Петра"
    names = {"adult": "Иванъ", "child": "Петра"}
    result, _ = infer(
        text,
        {
            "mentions": [mention(k, v) for k, v in names.items()],
            "facts": [
                claim(subject, predicate, names[target], text, target),
                claim("child", "father", names["adult"], text, "adult"),
            ],
        },
        kind="other",
    )
    assert [f.predicate for f in result.facts] == [predicate]
    assert all(f.status == "proposed" for f in result.facts)


@pytest.mark.parametrize(
    "role,canonical",
    [
        ("Вдова", "widow"),
        ("Вдовец", "widower"),
        ("Сынъ", "son"),
        ("Дочь", "daughter"),
        ("Братъ", "brother"),
        ("Сестра", "sister"),
    ],
)
def test_explicit_roles_do_not_create_absent_relatives(role, canonical):
    text = f"{role}: Марія"
    result, _ = infer(
        text,
        {
            "mentions": [mention("p", "Марія")],
            "facts": [claim("p", "record_role", canonical, text)],
        },
        kind="other",
    )
    assert [f.value.value for f in result.facts] == [canonical]
    assert len(result.mentions) == 1 and not result.mentions[0].person_id


@pytest.mark.parametrize(
    "raw,value,precision",
    [
        ("12 мая 1860 года", "1860-05-12", "exact"),
        ("мая 1860 г.", "1860-05", "exact"),
        ("около 1860 года", "1860", "approximate"),
        ("1860–1862", "1860–1862", "range"),
        ("12 мая", "12 мая", "exact"),
    ],
)
def test_burial_is_distinct_from_death_and_keeps_partial_dates(raw, value, precision):
    text = f"Запись №1. Смерть\nУмерший: Иванъ\nДата погребения: {raw}"
    result, _ = infer(
        text,
        {
            "mentions": [mention("p", "Иванъ")],
            "facts": [
                claim("p", "burial_date", value, f"Дата погребения: {raw}"),
                claim("p", "death_date", value, f"Дата погребения: {raw}"),
            ],
        },
    )
    assert len(result.facts) == 1
    fact = result.facts[0]
    assert (fact.predicate, fact.value.precision, fact.value.original) == (
        "burial_date",
        precision,
        raw,
    )


def test_multiple_event_dates_do_not_transfer_between_people():
    text = (
        "Иванъ умеръ 12 мая 1860 года и погребенъ 15 мая 1860 года; Пётръ родился 13 мая 1860 года"
    )
    result, _ = infer(
        text,
        {
            "mentions": [mention("i", "Иванъ"), mention("p", "Пётръ")],
            "facts": [
                claim("i", "death_date", "1860-05-12", text.split(";")[0]),
                claim("i", "burial_date", "1860-05-15", text.split(";")[0]),
                claim("p", "birth_date", "1860-05-13", text.split("; ")[1]),
                claim("p", "death_date", "1860-05-12", text.split(";")[0]),
            ],
        },
        kind="other",
    )
    assert [f.predicate for f in result.facts] == ["death_date", "burial_date", "birth_date"]


@pytest.mark.parametrize("place", ["Тамбовъ", "неизвестно"])
def test_labeled_event_place_uses_unique_record_role_but_not_fathers_role(place):
    text = f"Запись №1. Рождение\nРодившийся: Иванъ\nОтец: Пётръ\nМесто рождения: {place}"
    result, _ = infer(
        text,
        {
            "mentions": [mention("c", "Иванъ"), mention("f", "Пётръ")],
            "facts": [
                claim("c", "birth_place", place, f"Место рождения: {place}"),
                claim("f", "birth_place", place, f"Место рождения: {place}"),
            ],
        },
    )
    assert len(result.facts) == 1 and result.facts[0].subject_id == result.mentions[0].id
    assert result.facts[0].value.value == (None if place == "неизвестно" else place)


def test_fact_ownership_sex_places_status_and_secondary_participants():
    text = "Иванъ, пол: мужской; Пётръ, социальный статус: крестьянин; Марія, место рождения: Тамбовъ; Свидетель: Павелъ"
    result, _ = infer(
        text,
        {
            "mentions": [
                mention(k, n)
                for k, n in (("i", "Иванъ"), ("p", "Пётръ"), ("m", "Марія"), ("w", "Павелъ"))
            ],
            "facts": [
                claim("i", "sex", "мужской", "Иванъ, пол: мужской"),
                claim("p", "social_status", "крестьянин", "Пётръ, социальный статус: крестьянин"),
                claim("m", "birth_place", "Тамбовъ", "Марія, место рождения: Тамбовъ"),
                claim("w", "record_role", "witness", "Свидетель: Павелъ"),
                claim("i", "social_status", "крестьянин", "Пётръ, социальный статус: крестьянин"),
                claim("m", "father", "Павелъ", text, "w"),
            ],
        },
        kind="other",
    )
    assert len(result.mentions) == 4
    assert [f.predicate for f in result.facts] == [
        "sex",
        "social_status",
        "birth_place",
        "record_role",
    ]


def test_relatives_in_witness_list_are_not_all_witnesses_but_explicit_kinship_survives():
    text = "Свидетель: Павелъ, братъ Ивана"
    result, _ = infer(
        text,
        {
            "mentions": [mention("w", "Павелъ"), mention("r", "Ивана")],
            "facts": [
                claim("w", "record_role", "witness", text),
                claim("r", "record_role", "witness", text),
                claim("w", "sibling", "Ивана", text, "r"),
            ],
        },
        kind="other",
    )
    assert [f.predicate for f in result.facts] == ["record_role", "sibling"]


def test_nested_relative_of_parent_is_not_parent_of_record_child():
    text = "Запись №1. Рождение\nРодившийся: Михаилъ\nРодители: Иванъ, отецъ Петра"
    result, _ = infer(
        text,
        {
            "mentions": [mention("c", "Михаилъ"), mention("p", "Иванъ"), mention("r", "Петра")],
            "facts": [
                claim("c", "parent", "Иванъ", "Родители: Иванъ, отецъ Петра", "p"),
                claim("c", "parent", "Петра", "Родители: Иванъ, отецъ Петра", "r"),
            ],
        },
    )
    assert len(result.facts) == 1 and result.facts[0].value.original == "Иванъ"


def structured_request():
    texts = [
        "Запись №1. Рождение",
        "Родившийся: Иванъ",
        "Отец: Пётръ",
        "Запись №2. Рождение",
        "Родившийся: Иванъ",
        "Отец: Лука",
    ]
    boxes = [
        (10, 10, 140, 18),
        (10, 30, 140, 38),
        (170, 30, 290, 38),
        (10, 90, 140, 98),
        (10, 110, 140, 118),
        (170, 110, 290, 118),
    ]
    areas = tuple(
        TextArea(
            "cell",
            (x, top, x + 145, top + 65),
            tuple(boxes[i] for i in indices),
            row=row,
            column=col,
            boundary_status="ruled",
        )
        for row, top, groups in ((0, 5, ((0, 1), (2,))), (1, 85, ((3, 4), (5,))))
        for col, (x, indices) in enumerate(zip((5, 165), groups, strict=True))
    )
    layout = PageLayout("ready", (320, 160), areas)
    native = {
        "text": "\n".join(texts),
        "fragments": [{"text": t, "bbox": list(b)} for t, b in zip(texts, boxes, strict=True)],
    }
    output = attach_structure(native, layout, "metric_book", "rapidocr")
    fragments = [
        OCRFragment(
            kind="line",
            fragment_id=f"fragment-{i:06d}",
            parent_id=f["parent_id"],
            text=f["text"],
            bbox=f["bbox"],
            order=i,
        )
        for i, f in enumerate(output["fragments"])
    ]
    return source(output["text"], fragments=fragments).model_copy(
        update={"structure": output["document_structure"]}
    )


def test_b062_structure_separates_same_names_and_neighbor_facts():
    request = structured_request()

    def reply(body):
        content = " ".join(prompt_input(body)["segments"])
        name = "Пётръ" if "Пётръ" in content else "Лука"
        return {
            "mentions": [
                mention("child", "Иванъ"),
                mention("father", name),
                mention("foreign", "Лука" if name == "Пётръ" else "Пётръ"),
            ],
            "facts": [
                claim("child", "father", name, f"Отец: {name}", "father"),
                claim(
                    "child",
                    "father",
                    "Пётръ" if name == "Лука" else "Лука",
                    request.text,
                    "foreign",
                ),
            ],
        }

    runtime, calls = client(reply)
    result = QwenExtractor(runtime).extract(request)
    assert len([m for m in result.mentions if m.original_text == "Иванъ"]) == 2
    assert len(result.facts) == 2 and len(result.records) == 2
    assert len(prompts(calls)) == 4  # one bounded repair per bad answer, per record
    assert all(
        not ("Пётръ" in " ".join(p["segments"]) and "Лука" in " ".join(p["segments"]))
        for p in prompts(calls)
    )
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result
    assert all(f.status == "proposed" for f in result.facts)


@pytest.mark.parametrize(
    "mutation", ["ambiguous", "bad_fragment", "cross_record", "bad_row", "bad_row_type"]
)
def test_ambiguous_or_inconsistent_structure_is_kept_for_review(mutation):
    request = structured_request()
    structure = copy.deepcopy(request.structure)
    if mutation == "ambiguous":
        structure["status"] = "ambiguous"
    elif mutation == "bad_fragment":
        structure["records"][0]["fragment_ids"][0] = "invented"
    elif mutation == "cross_record":
        structure["records"][0]["fragment_ids"].append(structure["records"][1]["fragment_ids"][-1])
    elif mutation == "bad_row_type":
        for area in structure["areas"]:
            if area["row"] == 0:
                area["row"] = "0"
        for member in structure["fragments"]:
            if member["row"] == 0:
                member["row"] = "0"
    else:
        structure["fragments"][0]["row"] = 10
    request = request.model_copy(update={"structure": structure})
    runtime, calls = client(lambda body: pytest.fail("ambiguous structure must not call Qwen"))
    result = QwenExtractor(runtime).extract(request)
    assert not calls and not result.facts and result.records[0].uncertain
    assert result.request.text == request.text


def test_plain_text_and_legacy_request_json_remain_supported():
    request = source("Иванъ", kind="other")
    assert "structure" not in request.model_dump(mode="json")
    assert len(record_units(request)) == 1 and not record_units(request)[0].review_only


def test_two_marriages_do_not_merge_same_named_people_or_invent_conflicts():
    text = "Запись №1. Брак\nЖених: Иванъ\nНевеста: Марія\nДата брака: 1860 г.\nЗапись №2. Брак\nЖених: Иванъ\nНевеста: Анна\nДата брака: 1865 г."

    def reply(body):
        part = "\n".join(prompt_input(body)["segments"])
        bride = "Марія" if "Марія" in part else "Анна"
        year = "1860" if bride == "Марія" else "1865"
        return {
            "mentions": [mention("g", "Иванъ"), mention("b", bride)],
            "facts": [
                claim("g", "spouse", bride, part, "b"),
                claim("g", "marriage_date", year, f"Дата брака: {year} г."),
            ],
        }

    runtime, _ = client(reply)
    result = QwenExtractor(runtime).extract(source(text))
    assert len(result.mentions) == 4 and len(result.facts) == 4
    assert not any(f.contradicts_ids for f in result.facts)
    assert all(m.person_id is None for m in result.mentions)


def test_multiple_explicit_marriages_of_one_mention_are_not_automatically_contradictory():
    text = "Иванъ женился 1860 года и женился 1865 года"
    result, _ = infer(
        text,
        {
            "mentions": [mention("p", "Иванъ")],
            "facts": [claim("p", "marriage_date", year, text) for year in ("1860", "1865")],
        },
        kind="other",
    )
    assert len(result.facts) == 2 and not any(f.contradicts_ids for f in result.facts)

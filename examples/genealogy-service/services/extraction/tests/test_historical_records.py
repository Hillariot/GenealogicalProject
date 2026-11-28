"""Historical structures are fixtures, never claims of accuracy on archive images."""

import copy
from importlib.util import find_spec

import pytest
from genealogy_extraction import ExtractionRequest, ExtractionResult
from genealogy_matching import from_extraction
from genealogy_ocr.result import OCRFragment
from pydantic import ValidationError


def person_extractor():
    from genealogy_extraction import person_extractor as legacy_extractor

    return legacy_extractor()


pytestmark = pytest.mark.skipif(
    find_spec("natasha") is None, reason="Install the optional legacy extraction extra"
)


def request(*blocks, kind="revision_list", page=1, **changes):
    fragments = []
    order = 0
    for index, block in enumerate(blocks):
        bid = f"block-1-{index + 1}"
        fragments.append(OCRFragment(kind="block", fragment_id=bid, text=block, order=index))
        for row, line in enumerate(block.splitlines()):
            fragments.append(
                OCRFragment(
                    kind="line",
                    fragment_id=f"line-1-{index + 1}-{row + 1}",
                    parent_id=bid,
                    text=line,
                    order=order,
                    bbox=[index * 500, row * 30, index * 500 + 450, row * 30 + 25],
                )
            )
            order += 1
    return ExtractionRequest(
        **{
            "document_id": "doc-1",
            "page_id": f"page-{page}",
            "source_id": "source-1",
            "input_version_id": f"ocr-{page}",
            "text": "\n".join(blocks),
            "fragments": fragments,
            "document_type": kind,
            "page_number": page,
            **changes,
        }
    )


def extract(*blocks, **changes):
    return person_extractor().extract(request(*blocks, **changes))


def values(result, predicate, name=None):
    mids = {m.id for m in result.mentions if name is None or name in m.original_text.split()}
    return [
        f.value.value for f in result.facts if f.predicate == predicate and f.subject_id in mids
    ]


def test_revision_native_columns_row_identity_inline_woman_and_previous_age():
    result = extract(
        "Мужеский пол\nДвор №5\n1. Глава двора: Иван Петрович Сидоров\n2. Его сын Петр",
        "Женский пол\nДвор №5\n1. Жена главы двора: Анна 35 лет\n2. Его дочь Мария 8 лет",
        "Возраст мужчин ныне (лет)\nДвор №5\n1: 45\n2: 10",
        "Возраст мужчин по предыдущей ревизии (лет)\nДвор №5\n1: 37\n2: ?",
    )
    assert len(result.records) == 1
    record = result.records[0]
    assert len(record.mention_ids) == 4
    assert values(result, "age", "Иван") == ["45 лет"]
    assert values(result, "age", "Петр") == ["10 лет"]
    assert values(result, "age", "Анна") == ["35 лет"]
    assert values(result, "age", "Мария") == ["8 лет"]
    assert values(result, "age_at_previous_revision", "Иван") == ["37 лет"]
    assert values(result, "age_at_previous_revision", "Петр") == [None]
    assert values(result, "sex", "Иван") == ["мужской"]
    assert values(result, "sex", "Анна") == ["женский"]
    assert values(result, "spouse", "Анна") == ["Иван Петрович Сидоров"]
    assert values(result, "parent", "Петр") == ["Иван Петрович Сидоров"]
    assert not values(result, "mother") and not values(result, "birth_date")
    assert set(values(result, "household_member")) == {record.id}
    age = next(f for f in result.facts if f.predicate == "age" and f.value.value == "45 лет")
    assert age.source_refs[0].quote == "1: 45"
    assert any(
        loc.entity_id == age.id and loc.fragment.parent_id == "block-1-3"
        for loc in result.locations
    )
    assert record.column_roles["block-1-4"] == "male_age_previous"
    assert all(e.fragment in result.request.fragments for e in record.evidence)
    assert len(from_extraction(result).facts) == len(result.facts)
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result


def test_woman_bare_age_requires_combined_header_and_one_person_in_cell():
    result = extract("Женский пол имена и возраст в лет\nДвор №5\n1. Жена его Анна 35")
    assert values(result, "age", "Анна") == ["35 лет"]
    assert not values(extract("Женский пол\nДвор №5\n1. Жена его Анна 35"), "age")
    ambiguous = extract("Женский пол имена и возраст в лет\nДвор №5\n1. Анна и Мария 35")
    assert len(ambiguous.mentions) == 2 and not values(ambiguous, "age")


@pytest.mark.parametrize(
    ("heading", "cells", "issue"),
    [
        ("Возраст мужчин ныне (лет)", "45", "unbound_numeric_age"),
        ("Возраст мужчин ныне (лет)", "1: 45\n1: 46", "ambiguous_age_cells"),
        ("Возраст мужчин ныне (лет)", "3: 45", "ambiguous_age_row"),
        ("Возраст мужчин (лет)", "1: 45", None),
    ],
)
def test_numeric_age_never_uses_proximity_or_ambiguous_column(heading, cells, issue):
    result = extract(
        "Мужеский пол\nДвор №5\n1. Иван Петрович Сидоров", f"{heading}\nДвор №5\n{cells}"
    )
    assert not values(result, "age")
    if issue:
        assert issue in result.records[0].issues and result.records[0].uncertain


def test_repeated_row_names_and_review_required_cells_abstain():
    result = extract(
        "Мужеский пол\nДвор №5\n1. Иван\n1. Петр",
        "Возраст мужчин ныне (лет)\nДвор №5\n1: 45",
    )
    assert not values(result, "age")
    req = request("Мужеский пол\nДвор №5\n1. Иван", "Возраст мужчин ныне (лет)\nДвор №5\n1: 45")
    next(
        f for f in req.fragments if f.kind == "line" and f.text == "1: 45"
    ).review_status = "review_required"
    checked = person_extractor().extract(req)
    assert not values(checked, "age") and checked.records[0].uncertain
    req = request("Мужеский пол\nДвор №5\n1. Иван\nЖенский пол\n2. Анна")
    next(
        f for f in req.fragments if f.kind == "line" and f.text == "Женский пол"
    ).review_status = "review_required"
    checked = person_extractor().extract(req)
    assert not values(checked, "sex", "Анна")
    assert "untrusted_column_heading" in checked.records[0].issues


def test_conflicting_sex_heading_and_explicit_role_preserved_without_numeric_age():
    result = extract(
        "Мужеский пол\nДвор №5\n1. Жена главы двора: Анна",
        "Возраст мужчин ныне (лет)\nДвор №5\n1: 45",
    )
    assert set(values(result, "sex", "Анна")) == {"мужской", "женский"}
    assert not values(result, "age")
    assert "conflicting_sex_evidence" in result.records[0].issues


def test_no_age_binding_from_geometry_or_cross_household_number():
    req = request(
        "Мужеский пол\nДвор №5\n1. Иван\nДвор №6\n1. Петр",
        "Возраст мужчин ныне (лет)\nДвор №6\n1: 45",
    )
    result = person_extractor().extract(req)
    assert not values(result, "age", "Иван")
    assert values(result, "age", "Петр") == ["45 лет"]
    for f in req.fragments:
        if f.bbox:
            f.bbox = (0, 0, 100, 100)
    same = person_extractor().extract(req)
    assert [(f.subject_id, f.predicate, f.value) for f in same.facts] == [
        (f.subject_id, f.predicate, f.value) for f in result.facts
    ]


def test_same_label_in_independent_blocks_does_not_prove_one_record():
    result = extract("Двор №5\nГлава двора: Иван", "Двор №5\nЖена его Анна")
    assert len(result.records) == 2
    assert result.records[0].id != result.records[1].id
    assert not values(result, "spouse")


def test_ambiguous_relations_do_not_become_family_edges():
    ambiguous = extract(
        "Двор №5\nГлава двора: Иван\nГлава двора: Петр\nЖена его Анна\nЕго сын Николай"
    )
    assert not values(ambiguous, "parent") and not values(ambiguous, "spouse")
    reference = extract("Двор №5\nГлава двора: Иван\nСын Петра")
    assert not values(reference, "parent")
    assert reference.records[0].uncertain
    nested = extract("Двор №5\nГлава двора: Иван\nЕго сын Петр\nЕго сын Николай")
    assert values(nested, "parent", "Петр") == ["Иван"]
    assert not values(nested, "parent", "Николай")
    assert "unresolved_relation_target" in nested.records[0].issues
    inline = extract("Двор №5\nГлава двора: Иван; его сын Петр")
    assert values(inline, "parent", "Петр") == ["Иван"]


@pytest.mark.parametrize(
    ("heading", "people", "field", "targets"),
    [
        (
            "Рождение",
            "Родившийся: Николай\nОтец: Иван Петрович Сидоров\nМать: Анна Ивановна Сидорова",
            "рождения",
            ["Николай"],
        ),
        (
            "Брак",
            "Жених: Иван Петрович Сидоров\nНевеста: Анна Ивановна Сидорова",
            "брака",
            ["Иван", "Анна"],
        ),
        ("Смерть", "Умерший: Иван Петрович Сидоров\nОтец: Петр", "смерти", ["Иван"]),
    ],
)
def test_metric_types_event_participants_dates_and_historical_places(
    heading, people, field, targets
):
    result = extract(
        f"Запись №12. {heading}\n{people}\nДата {field}: 12 мая 1860 года\nМесто {field}: Царское Село",
        kind="metric_book",
    )
    kind = {"Рождение": "birth", "Брак": "marriage", "Смерть": "death"}[heading]
    assert result.records[0].record_type == kind
    for name in targets:
        assert values(result, kind + "_date", name) == ["1860-05-12"]
        assert values(result, kind + "_place", name) == ["Царское Село"]
        assert values(result, kind + "_event", name) == [kind]
    assert len(values(result, kind + "_date")) == len(targets)
    if kind == "birth":
        assert values(result, "father", "Николай") == ["Иван Петрович Сидоров"]
        assert values(result, "mother", "Николай") == ["Анна Ивановна Сидорова"]
    assert len(from_extraction(result).facts) == len(result.facts)


def test_metric_baptism_partial_unknown_deceased_age_and_event_without_fields():
    birth = extract(
        "Запись №1. Рождение\nРодившийся: Николай\nДата рождения: около 1860 года\nДата крещения: 14 мая 1860 года",
        kind="metric_book",
    )
    assert values(birth, "birth_date") == ["1860"]
    assert (
        next(f for f in birth.facts if f.predicate == "birth_date").value.precision == "approximate"
    )
    assert values(birth, "baptism_date") == ["1860-05-14"]
    death = extract(
        "Запись №2. Смерть\nУмершая: Анна\nВозраст умершего (лет): 45\nДата смерти: неизвестно",
        kind="metric_book",
    )
    assert values(death, "age", "Анна") == ["45 лет"] and not values(death, "birth_date")
    assert values(death, "death_date") == [None]
    plain = extract("Запись №2. Смерть\nУмершая: Анна", kind="metric_book")
    assert values(plain, "death_event") == ["death"]


def test_unresolved_metric_roles_do_not_attach_shared_date_to_nearest_name():
    result = extract(
        "Запись №1. Рождение\nОтец: Иван\nМать: Анна\nДата рождения: 1860 года", kind="metric_book"
    )
    assert not values(result, "birth_date")
    assert "unresolved_event_participants" in result.records[0].issues


def test_event_words_in_unresolved_title_do_not_establish_metric_event():
    result = extract(
        "Запись №1. Сведения о браке неизвестны\nЖених: Иван\nНевеста: Анна",
        kind="metric_book",
    )
    assert result.records[0].record_type == "unknown" and result.records[0].uncertain
    assert not values(result, "marriage_event")


def test_native_metric_role_and_date_columns_share_only_explicit_record_label():
    result = extract(
        "Жених\nЗапись №12. Брак\nИван Петрович Сидоров",
        "Невеста\nЗапись №12\nАнна Ивановна Сидорова",
        "Дата брака\nЗапись №12\n12 мая 1860 года",
        kind="metric_book",
    )
    assert len(result.records) == 1
    assert values(result, "marriage_date") == ["1860-05-12", "1860-05-12"]
    assert set(result.records[0].roles.values()) == {"groom", "bride"}


def test_wrapped_name_original_newline_and_coordinates_are_preserved():
    result = extract("Двор №7\n1. Глава двора: Петровъ\nИванъ Петровичъ 40 лѣтъ")
    assert len(result.mentions) == 1
    mention = result.mentions[0]
    assert mention.original_text == "Петровъ\nИванъ Петровичъ"
    assert mention.source_refs[0].quote == mention.original_text
    assert values(result, "age") == ["40 лѣтъ"]
    assert result.records[0].uncertain
    assert len([loc for loc in result.locations if loc.entity_id == mention.id]) == 2


def test_explicit_crosspage_continuation_links_records_but_keeps_people_separate():
    first = request("Двор №5\nГлава двора: Иван Петрович Сидоров")
    second = request("Продолжение двора №5\nЖена его Анна 35 лет\nИван Петрович Сидоров", page=2)
    a, b = person_extractor().extract_pages([first, second])
    record = b.records[0]
    assert a.records[0].id == record.id
    assert record.continuation_of.input_version_id == "ocr-1"
    assert record.continuation_of.source_ref.quote == "Двор №5"
    assert record.continuation_of.source_ref.page_id == "page-1"
    assert set(a.records[0].mention_ids).isdisjoint(record.mention_ids)
    assert not values(b, "spouse") and values(b, "age", "Анна") == ["35 лет"]
    assert set(values(b, "household_member")) == {record.id}


def test_metric_continuation_without_repeated_type_keeps_local_fields_unresolved():
    a, b = person_extractor().extract_pages(
        [
            request("Запись №5. Рождение\nРодившийся: Николай", kind="metric_book"),
            request(
                "Продолжение записи №5\nМать: Анна\nДата рождения: 1860 года",
                kind="metric_book",
                page=2,
            ),
        ]
    )
    assert a.records[0].id == b.records[0].id
    assert b.records[0].record_type == "unknown" and b.records[0].uncertain
    assert b.records[0].continuation_of is not None
    assert not values(b, "birth_date") and not values(b, "mother")


def test_numbered_metric_entries_retain_section_heading_evidence():
    result = extract(
        "О родившихся\n1. Родившийся: Николай\n2. Родившийся: Иван", kind="metric_book"
    )
    assert len(result.records) == 2
    for record in result.records:
        assert any(ref.quote == "О родившихся" for ref in record.source_refs)
    assert values(result, "birth_event", "Николай") == ["birth"]
    assert values(result, "birth_event", "Иван") == ["birth"]


@pytest.mark.parametrize(
    "second, changes",
    [
        ("Двор №5", {}),
        ("Продолжение двора №6", {}),
        ("Продолжение двора №5", {"page": 3}),
        ("Продолжение двора №5", {"document_id": "doc-2"}),
    ],
)
def test_repeated_labels_gaps_and_other_documents_do_not_link(second, changes):
    a, b = person_extractor().extract_pages(
        [
            request("Двор №5\nГлава двора: Иван"),
            request(
                second + "\nАнна",
                page=changes.get("page", 2),
                **{k: v for k, v in changes.items() if k != "page"},
            ),
        ]
    )
    assert a.records[0].id != b.records[0].id
    assert b.records[0].continuation_of is None
    if "Продолжение" in second:
        assert b.records[0].uncertain


def test_provenance_tampering_rejected_and_unstructured_input_keeps_base_extractor():
    result = extract("Двор №5\nГлава двора: Иван")
    for mutate in (
        lambda data: data["records"][0]["source_refs"][0].update(quote="invented"),
        lambda data: data["records"][0]["mention_ids"].append("absent-person"),
        lambda data: data["records"][0]["marker"].update(start=99999),
    ):
        data = copy.deepcopy(result.model_dump())
        mutate(data)
        with pytest.raises(ValidationError):
            ExtractionResult.model_validate(data)
    no_marker = extract("Иван Петрович Сидоров 40 лет")
    assert not no_marker.records and values(no_marker, "age") == ["40 лет"]

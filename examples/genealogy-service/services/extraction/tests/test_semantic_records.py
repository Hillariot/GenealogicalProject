"""Source binding for dated family records. No model or private documents."""

from collections import Counter

import pytest
from genealogy_extraction.core import SemanticWindowState
from genealogy_extraction.semantic import window_grounding
from test_semantic import completion, reply, sample
from test_semantic_resume import Memory
from test_semantic_scheduler import config, runtime

PEOPLE = [
    [1, "Лев Андреевич Тихов", "1900-03-04", None],
    [2, "Юлия Петровна Ветрова", "1901-02-05", None],
    [3, "Олег Львович Тихов", "1924-07-08", None],
]
A, B, C = [f"{name} ({date})" for _, name, date, _ in PEOPLE]
FAMILY = (
    f"В выписке о происхождении указаны родители: {B} (мать) и {A} (отец). "
    f"Запись относится к следующим их детям: {C}."
)


def check(text, people=PEOPLE, **kwargs):
    prefix = "Другой абзац.\r\n\r\n"
    req = sample(prefix + text)
    state = SemanticWindowState(
        version="3",
        start=len(prefix),
        source_start=len(prefix),
        end=len(req.text),
        phase="extracted",
        candidates=reply(*people, **kwargs),
    )
    _, proofs, _, _ = window_grounding(req, state, lambda: None)
    assert all(len(prefix) <= p.start < p.end <= len(req.text) for p in proofs)
    return {p.key for p in proofs}


@pytest.mark.parametrize(
    "text",
    [
        FAMILY,
        f"Отец — {A},\u00a0мать — {B}.\r\nИх дети: {C}.",
        f"Из воспоминаний о семье: {A} и {B} воспитывали своих родных детей: {C}.",
    ],
)
def test_parent_roles_require_complete_asserted_list(text):
    assert check(text, parents=[[3, 1], [3, 2], [3, 1]], marriages=[[1, 2, None]]) == {
        (3, "parent", 1, None),
        (3, "parent", 2, None),
    }


@pytest.mark.parametrize(
    "text",
    [
        f"В семейной тетради под датой 1922-01-03 отмечено венчание: {A} и {B}.",
        f"Из письма родственникам известно, что 1922-01-03 зарегистрирован брак между {A} и {B}.",
    ],
)
def test_event_date_is_distinct_from_annotations(text):
    assert check(text, marriages=[[1, 2, "1922-01-03"]]) == {
        (1, "spouse", 2, None),
        (1, "marriage_date", 2, "1922-01-03"),
    }


@pytest.mark.parametrize(
    "text",
    [
        f"Согласно записи от 1922-01-03, брак между {A} и {B} был расторгнут.",
        f"Возможно, супругами стали {A} и {B}.",
        f"Отец — {A}, мать — {B}.\n\nИх дети: {C}.",
        f"Отец — {A}, мать — {B}. Их дети: {C} и неизвестный.",
        FAMILY.replace("1900-03-04", "1910-01-01"),
        FAMILY.replace("их детям", "их приёмным детям"),
    ],
)
def test_no_implicit_birth_parent_or_wedding(text):
    assert not check(text, parents=[[3, 1], [3, 2]], marriages=[[1, 2, "1922-01-03"]])


def test_mass_absence_regression_and_resume(tmp_path):
    text = FAMILY + f"\n\nВыписка о браке от 1922-01-03: супругами стали {A} и {B}."
    answer = reply(*PEOPLE, parents=[[3, 1], [3, 2]], marriages=[[1, 2, "1922-01-03"]])
    cfg = config(tmp_path / "store", 1)
    worker = runtime(cfg, lambda *_: completion(answer), tokenize=lambda _: 50)
    db = worker.semantic_store = Memory(cfg)
    result = worker.extract(sample(text))
    assert Counter(f.predicate for f in result.facts) == {"parent": 2, "spouse": 1}
    spans = {s.entity_id: s for s in result.spans}
    for fact in result.facts:
        span = spans[fact.id]
        quote = text[span.start : span.end]
        assert quote == fact.source_refs[0].quote
        assert all(PEOPLE[i][1] in quote for i in range(3 if fact.predicate == "parent" else 2))
    data = db.update(db.key, lambda state: state)
    review, _, _, stats = data["rows"]["0"]["output"]
    assert stats["semantic_stages"]["grounding"]["seconds"] > 0
    assert stats["reason_counts"] == {"absent": 4}
    assert data["progress"]["checked_people"] == 3
    assert data["progress"]["reason_counts"] == {"absent": 4}
    restored = runtime(cfg, lambda *_: pytest.fail("repeated generation"))
    restored.semantic_store = Memory(cfg)
    assert restored.extract(sample(text)).facts == result.facts


def test_different_annotations_do_not_bind_one_namesake():
    text = FAMILY + "\n\n" + FAMILY.replace("1924-07-08", "1934-07-08")
    people = [*PEOPLE[:2], [3, PEOPLE[2][1], None, None]]
    assert not check(text, people, parents=[[3, 1], [3, 2]])


@pytest.mark.parametrize("count", [0, 10])
def test_completed_empty_and_mass_absence_are_distinguishable(tmp_path, count):
    answer = reply(*[[i + 1, f"Иванов Пётр {i}", "1900-03-04", None] for i in range(count)])
    cfg = config(tmp_path / "store", 1)
    worker = runtime(cfg, lambda *_: completion(answer))
    db = worker.semantic_store = Memory(cfg)
    result = worker.extract(sample("В архиве сведений о семье нет."))
    assert not result.facts
    data = db.update(db.key, lambda state: state)
    assert data["progress"]["completed"] == 1
    assert data["progress"]["mass_absent"] == int(count > 0)
    assert data["progress"]["checked_people"] == count

    def damage(state):
        state["rows"]["0"]["output"][3]["semantic_stages"].pop("grounding")

    db.update(db.key, damage)
    with pytest.raises(ValueError, match="Incomplete Semantic projection"):
        worker.extract(sample("В архиве сведений о семье нет."))

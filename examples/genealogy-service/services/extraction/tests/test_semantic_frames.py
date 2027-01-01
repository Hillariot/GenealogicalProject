"""Regression cases for evidence scope, participant direction and durable replay."""

from collections import Counter

import pytest
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_v4 import analyze, identity_plan
from test_semantic_v4 import execute

A = "Давид Семёнович Абрамов"
B = "Надежда Львовна Седова"
C = "Елена Давидовна Абрамова"
D = "Василий Давидович Абрамов"


def rows(result):
    participants = {m.id: m.name.value for m in result.mentions}
    return {
        (
            f.predicate,
            participants[f.subject_id],
            next(
                (
                    participants[i]
                    for i in f.depends_on_ids
                    if i in participants and i != f.subject_id
                ),
                None,
            ),
        )
        for f in result.facts
    }


def test_dated_heading_and_parent_proposal_replay(tmp_path):
    text = (
        f"Запись 8. Метрическая книга 1900 года\r\n{C} родилась 4 марта 1898 года "
        f"в селе Красный Яр. Отцом записан {A}, матерью — {B}."
    )
    result, _, db = execute(tmp_path, text, [["[P02]", "P01"], ["P03", "P01"], ["P01", "P02"]])
    assert {m.name.value for m in result.mentions} == {A, B, C}
    assert rows(result) == {
        ("birth_place", C, None),
        ("birth_date", C, None),
        ("parent", C, A),
        ("parent", C, B),
    }
    assert {f.value.value for f in result.facts if f.predicate.startswith("birth")} == {
        "1898-03-04",
        "Красный Яр",
    }
    assert all("1900" not in f.source_refs[0].quote for f in result.facts)
    claims = result.diagnostics.semantic_stages["model_claims"]
    assert claims["new"] == 2 and claims["unwrapped_references"] == 1
    assert claims["rejected"] == sum(
        claims[key] for key in ("invalid_reference", "invalid_shape", "empty_event", "unsupported")
    )
    assert result.diagnostics.semantic_stages["v4"]["parent_unsupported"] == 1
    replay, calls, _ = execute(tmp_path, text, db=db)
    assert not calls and replay.facts == result.facts
    state = result.reviews[0].semantic_window.model_copy(deep=True)
    assert state.v4_revision == 3
    claim = state.v4_evidence[0]
    state.v4_evidence[0] = (*claim[:-1], claim[-1] - 1)
    with pytest.raises(ValueError):
        rebuild(result.request, [state])


@pytest.mark.parametrize(
    "sentence,adult,child",
    [
        (f"В ведомости {A} записан отцом {C}.", A, C),
        (f"Сыном {A} назван {D}.", A, D),
        (f"Матерью {D} указана {B}.", B, D),
        (f"{C} записана дочерью {B}.", B, C),
    ],
)
def test_role_order_is_verified_independently(tmp_path, sentence, adult, child):
    out, _, _ = execute(tmp_path, sentence, [["P01", "P02"], ["P02", "P01"]])
    assert rows(out) == {("parent", child, adult)}
    assert out.diagnostics.semantic_stages["model_claims"]["new"] == 1


@pytest.mark.parametrize("prefix", ["Якобы ", "По слухам, ", "Возможно, ", "Ошибочно "])
def test_unconfirmed_roles_are_not_proven(tmp_path, prefix):
    text = f"{prefix}{A} записан отцом {C}."
    out, _, _ = execute(tmp_path, text, [["P01", "P02"]])
    assert not out.facts


def test_birth_list_requires_label_for_bare_dates(tmp_path):
    text = (
        f"Отец — {A}, мать — {B}, до замужества Лукина.\n"
        f"В ведомости их дети записаны следующим образом:\n{C}, 2 мая 1905 года;\n"
        f"{D}, 19 июля 1910 года."
    )
    result, _, _ = execute(tmp_path, text)
    expected = {("parent", x, y) for x in (C, D) for y in (A, B)}
    assert rows(result) == expected
    dated, _, _ = execute(tmp_path, text + " Все даты являются датами рождения.")
    assert rows(dated) == expected | {("birth_date", x, None) for x in (C, D)}
    for f in dated.facts:
        if f.predicate == "birth_date":
            assert "являются датами рождения" in f.source_refs[0].quote


def test_overlapping_birth_and_wedding_dates(tmp_path):
    text = f"{A}, родившийся 2 июня 1891 года, и {B} поженились 20 апреля 1919 года."
    out, _, _ = execute(tmp_path, text)
    assert {f.predicate: f.value.value for f in out.facts if f.predicate.endswith("_date")} == {
        "birth_date": "1891-06-02",
        "marriage_date": "1919-04-20",
    }


def test_next_family_starts_after_divorce(tmp_path):
    other = "Таисия Олеговна Козлова"
    text = (
        f"Брак {A} и {B} расторгнут 12 мая 1920 года. "
        f"После развода Давид вступил в брак с {other} 9 марта 1923 года. "
        f"Их сын {D} родился 19 мая 1924 года."
    )
    out, _, _ = execute(
        tmp_path,
        text,
        [["P01", "P03", "1923-03-09"], ["P01", "P04"], ["P02", "P04"], ["P03", "P04"]],
    )
    assert {r for r in rows(out) if r[0] == "parent"} == {("parent", D, A), ("parent", D, other)}
    assert Counter(f.predicate for f in out.facts) == {
        "parent": 2,
        "birth_date": 1,
        "spouse": 1,
        "marriage_date": 1,
        "divorce": 1,
        "divorce_date": 1,
    }


def test_collective_witness_is_in_quote(tmp_path):
    text = (
        f"{A} и {B} состоят в браке. Сын {D} родился 8 марта 1960 года; "
        f"дочь {C} родилась 1 мая 1964 года."
    )
    answers = [[f"P0{i}", f"P0{j}"] for i in (1, 2) for j in (3, 4)]
    without, _, _ = execute(tmp_path, text, answers)
    assert not any(f.predicate == "parent" for f in without.facts)
    text += " Для обоих детей родителями названа указанная супружеская пара."
    out, _, _ = execute(tmp_path, text, answers)
    quotes = [f.source_refs[0].quote for f in out.facts if f.predicate == "parent"]
    assert quotes == [text] * 4


def test_two_families_do_not_exchange_children(tmp_path):
    other, wife = "Игорь Денисович Петров", "Мария Семёновна Клёнова"
    text = (
        f"{A} и {B} венчались. Их сын {D} родился 2 мая 1901 года. "
        f"{wife} вышла замуж за {other} 1 мая 1914 года; их дочь {C} родилась 5 мая 1920 года."
    )
    result, _, _ = execute(tmp_path, text)
    assert {r for r in rows(result) if r[0] == "parent"} == {
        ("parent", C, other),
        ("parent", C, wife),
        ("parent", D, A),
        ("parent", D, B),
    }


def test_prior_projection_keeps_its_own_layout():
    text = f"Карточка Ивана\n{A} и {B} венчались 9 марта 1901 года."
    old = analyze(text, 2)[0]
    new = analyze(text)[0]
    assert len(old.mentions) == 3 and not old.claims
    assert len(new.mentions) == 2 and len(new.claims) == 2


def test_first_name_requires_a_unique_antecedent(tmp_path):
    text = (
        "Саша Игоревич Сомов и Саша Ивановна Егорова венчались 10 мая 1940 года. "
        "Саша родилась 1 марта 1920 года."
    )
    out, _, _ = execute(tmp_path, text, [["birth_date", "P02", "1920-03-01"]])
    assert not any(f.predicate == "birth_date" for f in out.facts)


def test_same_name_in_another_family_is_not_an_identity():
    text = f"{A} и {B} венчались.\n\nДругой {A} родился 2 июля 1900 года."
    mapping = identity_plan(text, analyze(text))
    assert mapping["P01"] != mapping["P03"]


def test_continued_list_requires_both_source_and_reader(tmp_path):
    text = (
        f"{A} и {B} поженились. Их дети указаны на обороте листа. "
        f"В примечании описан переплёт. Дети супругов: {D} и {C}."
    )
    proposals = [["P01", "P03"], ["P01", "P04"], ["P02", "P03"], ["P02", "P04"]]
    # Isolate checkpoints so the second reader sees a fresh job.
    (tmp_path / "empty").mkdir()
    empty, _, _ = execute(tmp_path / "empty", text)
    assert not any(f.predicate == "parent" for f in empty.facts)
    out, _, _ = execute(tmp_path, text, proposals)
    assert {r for r in rows(out) if r[0] == "parent"} == {
        ("parent", x, y) for x in (D, C) for y in (A, B)
    }
    assert all(f.source_refs[0].quote == text for f in out.facts if f.predicate == "parent")


@pytest.mark.parametrize(
    "aside",
    [
        "В примечании упомянута другая семья.",
        "В примечании указан развод.",
        "В примечании, возможно, описка.",
        "В примечании упомянут Пётр Егорович Белов.",
        "Супруги разошлись.",
    ],
)
def test_deferred_list_barriers(aside):
    text = f"{A} и {B} венчались. Их дети указаны на обороте. {aside} Дети супругов: {D} и {C}."
    rec = analyze(text)[0]
    assert not any(k == "parent" for k, *_ in [*rec.claims, *rec.proposals])


def test_parent_roles_do_not_supply_a_divorce():
    rec = analyze(f"Отец — {A}, мать — {B}. Развод супругов от 20 июля 1910 года.")[0]
    assert not any(k.startswith("divorce") for k, *_ in [*rec.claims, *rec.proposals])


def test_implicit_surname_does_not_follow_male_subject():
    rec = analyze(
        f"{A} и {B} венчались. Давид родился 1 марта 1880 года. "
        "После венчания носила фамилию Селезнёва."
    )[0]
    assert not any(k == "married_surname" for k, *_ in [*rec.claims, *rec.proposals])


def test_quoted_birth_labels_are_required_for_both_dates(tmp_path):
    base = f"{A} и {B} венчались. Их дети: {C} — 1 марта 1910 года; {D} — 3 мая 1912 года."
    label = " Напротив обоих детей писарь указал слова «родился» и «родилась»."
    dated, _, _ = execute(tmp_path, base + label)
    assert {f.value.value for f in dated.facts if f.predicate == "birth_date"} == {
        "1910-03-01",
        "1912-05-03",
    }
    disputed, _, _ = execute(tmp_path, base + label.replace("указал", "не указал"))
    assert not any(f.predicate == "birth_date" for f in disputed.facts)


@pytest.mark.parametrize(
    "index,revision",
    [
        (0, 3),
        (1, 3),
        (2, 3),
        (3, 3),
        (4, 3),
        (5, 3),
        (6, 2),
        (7, 2),
        (14, 3),
        (16, 3),
        (20, 3),
        (23, 3),
        (26, 3),
        (29, 3),
        (32, 3),
        (35, 3),
    ],
)
def test_previous_layout_is_rebuilt_from_the_selected_ledger_key(tmp_path, index, revision):
    from test_semantic_resume import Memory
    from test_semantic_scheduler import config

    class PriorLedger(Memory):
        def open(self, key, compatible_keys=()):
            assert (
                len(compatible_keys) == len(set(compatible_keys)) == 52
                and key not in compatible_keys
            )
            return super().open(compatible_keys[index])

    text = f"Карточка Ивана\n{A} и {B} венчались 9 марта 1901 года."
    store = PriorLedger(config(tmp_path / "db", 2))
    old, _, _ = execute(tmp_path, text, db=store)
    assert all(r.semantic_window.v4_revision == revision for r in old.reviews)
    replay, calls, _ = execute(tmp_path, text, db=store)
    assert not calls and replay.facts == old.facts and replay.mentions == old.mentions
    fresh, _, _ = execute(tmp_path, text)
    assert all(r.semantic_window.v4_revision == 3 for r in fresh.reviews)
    assert {f.predicate for f in fresh.facts} == {"spouse", "marriage_date"}
    if revision == 3:
        assert old.facts == fresh.facts
    else:
        assert not old.facts
        with pytest.raises(ValueError):
            rebuild(
                fresh.request, [old.reviews[0].semantic_window, fresh.reviews[0].semantic_window]
            )

"""Independent, synthetic family records. Positions are mention ordinals, parent first."""

from collections import Counter

import pytest
from genealogy_extraction.semantic_v4 import analyze, grounded_events, identity_plan
from test_semantic_v4 import execute

A = "Степан Ильич Круглов"
B = "Зоя Никитична Круглова"
C = "Денис Степанович Круглов"
D = "Нина Степановна Круглова"
E = "Мирон Степанович Круглов"
F = "Алла Степановна Круглова"
ROLES = f"{A} (15.02.1901) (отец) и {B} (21.05.1903) (мать)."
PAIR = {(1, 3), (2, 3), (1, 4), (2, 4)}
THREE = PAIR | {(1, 5), (2, 5)}
CASES = [
    (
        f"{C} родился 1 мая 1930 года. Его отец — {A}, родившийся 15 февраля 1901 года. Мать — {B}, урождённая Осина, родилась 21 мая 1903 года.",
        {(2, 1), (3, 1)},
    ),
    (
        f"{ROLES}\nИх родные дети:\n{C} (01.05.1930);\n{D} (02.09.1932);\n{E} (23.04.1934);\n{F} (27.08.1936).\nВсе перечисленные даты в данном семейном списке являются датами рождения.",
        THREE | {(1, 6), (2, 6)},
    ),
    (
        f"{ROLES.replace(' и ', ', ')}\nРодные дети супругов: {C} (01.05.1930) и {D} (02.09.1932).\nБрак Степана Ильича и Зои Никитичны зарегистрирован 3 июня 1925 года.",
        PAIR,
    ),
    (
        f"{ROLES}\r\nИх родные дети:\r\n{C} (01.05.1930);\r\n{D} (02.09.1932).\r\nСупруги зарегистрировали брак 3 июня 1925 года.",
        PAIR,
    ),
    (
        f"Супруги {A} (15.02.1901) и {B} (21.05.1903) совместно воспитывали своих родных детей: {C} (01.05.1930), {D} (02.09.1932) и {E} (23.04.1934).",
        THREE,
    ),
    (
        f"{B} вышла замуж за Степана Ильича Круглова 3 июня 1925 года. Степан Ильич родился 15 февраля 1901 года. В браке родились {C}, 1 мая 1930 года, и {D}, 2 сентября 1932 года.",
        {(1, 4), (2, 4), (1, 5), (2, 5)},
    ),
    (
        f"{A} вступил в брак с Зоей Никитичной Кругловой 3 июня 1925 года. Зоя Никитична родилась 21 мая 1903 года. У супругов родились:\n{C} — 1 мая 1930 года;\n{D} — 2 сентября 1932 года;\n{E} — 12 июня 1935 года.",
        {(i, j) for i in [1, 2] for j in [4, 5, 6]},
    ),
    (
        f"Первый брак Степана Ильича Круглова с Зоей Никитичной Кругловой заключён 3 июня 1925 года и расторгнут 24 июля 1931 года. Их общий сын {C} родился 1 мая 1930 года.",
        {(1, 3), (2, 3)},
    ),
    (
        f"{B} и её супруг {A} являются родителями Дениса Степановича Круглова, родившегося 1 мая 1930 года, и Нины Степановны Кругловой, родившейся 2 сентября 1932 года. Дата составления выписки — 15 мая 1950 года. Дата заключения брака супругов не указана.",
        PAIR,
    ),
    (
        f"В записи о детях указаны оба родителя: {A} и {B}. У них было трое детей: {C}, родившийся 1 мая 1930 года; {D}, родившаяся 2 сентября 1932 года; и {E}, родившийся 12 июня 1935 года.",
        THREE,
    ),
]


@pytest.mark.parametrize("text,expected", CASES, ids=[f"family{i}" for i in range(len(CASES))])
def test_directed_family(text, expected):
    records = analyze(text)
    ids = identity_plan(text, records)
    facts = list(grounded_events(text, records, ids, Counter()))
    actual = {(p.related, p.subject) for p in facts if p.predicate == "parent"}
    assert actual == expected
    for p in facts:
        if p.predicate == "parent":
            assert all(
                any(
                    p.start <= m.start < m.end <= p.end and ids[m.ref] == code
                    for r in records
                    for m in r.mentions
                )
                for code in (p.subject, p.related)
            )


def test_roles_replay(tmp_path):
    text = CASES[1][0]
    result, _, store = execute(tmp_path, text)
    assert Counter(f.predicate for f in result.facts) == {"parent": 8, "birth_date": 6}
    replay, calls, _ = execute(tmp_path, text, db=store)
    assert not calls and replay.facts == result.facts
    assert all(r.quote in text for f in result.facts for r in f.source_refs)


@pytest.mark.parametrize(
    "break_text",
    [
        "В описи упомянут другой дом.",
        "Возможно, супруги разъехались.",
        "Они развелись.",
        f"{E} родился 1 мая 1897 года.",
    ],
)
def test_context_barrier(break_text):
    text = f"{A} и {B} поженились. {break_text} Их дети: {C} и {D}."
    assert not any(c[0] == "parent" for r in analyze(text) for c in r.claims)


def test_biography_names_and_list_extending_across_clauses(tmp_path):
    text = (
        f"{A} и {B} вступили в брак 3 июня 1925 года. "
        f"{B} родилась 21 мая 1903 года. После брака {B} носила фамилию Котова. "
        f"Их дети: {C}, родившийся 1 мая 1930 года, и {D}, родившаяся 2 сентября 1932 года. "
        f"Родителями обоих детей названы {A} и {B}."
    )
    out, _, _ = execute(tmp_path, text)
    assert Counter(f.predicate for f in out.facts) == {
        "spouse": 1,
        "marriage_date": 1,
        "parent": 4,
        "birth_date": 3,
        "married_surname": 1,
    }
    assert len(out.mentions) == 4
    assert out.diagnostics.semantic_stages["document_identity"]["merged"] == 4


def test_second_family_context_does_not_inherit_first_wife(tmp_path):
    text = (
        CASES[7][0]
        + " Второй брак Степана Ильича зарегистрирован 12 января 1933 года с Галиной Львовной Козловой. Их дочь Мария Степановна Круглова родилась 1 мая 1935 года."
    )
    out, _, _ = execute(tmp_path, text)
    assert len(out.mentions) == 5
    assert Counter(f.predicate for f in out.facts) == {
        "parent": 4,
        "spouse": 2,
        "marriage_date": 2,
        "divorce": 1,
        "divorce_date": 1,
        "birth_date": 2,
    }
    assert len({f.subject_id for f in out.facts if f.predicate == "parent"}) == 2


def test_only_affirmative_list_dates_and_evidence():
    text = f"{ROLES}\nИх родные дети:\n{C} (01.05.1930);\n{D} (02.09.1932)."
    assert not any(c[0] == "birth_date" for r in analyze(text) for c in r.claims)


def test_negative_before_or_after_positive():
    deny = "Степан Ильич Круглов не был отцом Дениса Степановича Круглова."
    claim = "Степан Ильич Круглов — отец Дениса Степановича Круглова."
    for text in (deny + "\n\n" + claim, claim + "\n\n" + deny):
        records = analyze(text)
        assert not list(grounded_events(text, records, identity_plan(text, records), Counter()))


def test_unrelated_kinds_of_raising_children():
    text = f"{A} и {B} совместно воспитывали приёмных детей: {C} и {D}."
    assert not any(c[0] == "parent" for r in analyze(text) for c in r.claims)

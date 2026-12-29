"""Independent, synthetic family records. Positions are mention ordinals, parent first."""

import re
from collections import Counter

import pytest
from genealogy_extraction.semantic_v4 import analyze, grounded_events, identity_plan
from genealogy_matching.graph import GraphInput, build_graph
from genealogy_matching.graph.adapters import from_proposal
from genealogy_matching.relationships import context_from_extraction, infer_relationships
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


def projection(result):
    context = context_from_extraction(result)
    proposals = infer_relationships(context)
    graph = build_graph(
        GraphInput(
            datasets=(context.dataset,),
            relations=tuple(
                from_proposal(item, revision_id=f"{item.id}:acceptance")
                for item in proposals.proposals
            ),
            source_revision=context.dataset.inputs[0].sha256,
        )
    )
    return list(graph.projection())


def edges_by_occurrence(result, text, index):
    # The reference uses original source occurrence numbers, including
    # inflected and abbreviated mentions, independently of the extractor.
    positions = {
        m.start(): i
        for i, m in enumerate(
            re.finditer(r"\b(?:Степан(?:а)?|Зо[а-я]+|Денис(?:а)?|Нин[а-я]+|Мирон|Алла)\b", text), 1
        )
    }
    by_id = {"mention:" + s.entity_id: positions.get(s.start, -1) for s in result.spans}
    aliases = {2: {5: 1, 6: 2}, 5: {3: 2}, 6: {3: 2}}.get(index, {})
    for edge in projection(result):
        a, b = by_id[edge.source], by_id[edge.target]
        a, b = aliases.get(a, a), aliases.get(b, b)
        if edge.relationship.kind == "parent":
            yield ("parent", a, b)
        else:
            yield (edge.relationship.kind, *sorted([a, b]))


def reference_edges(index, expected):
    gold = {("parent", a, b) for a, b in expected}
    if 2 <= index <= 8:
        gold.add(("spouse", 1, 2))
    return gold


@pytest.mark.parametrize("index", range(len(CASES)))
def test_projected_and_restored_graph(tmp_path, index):
    text, expected = CASES[index]
    result, _, store = execute(tmp_path, text)
    restored, calls, _ = execute(tmp_path, text, db=store)
    assert not calls
    assert restored.facts == result.facts
    for output in (result, restored):
        assert Counter(edges_by_occurrence(output, text, index)) == Counter(
            reference_edges(index, expected)
        )


BIOGRAPHIES = [
    f"{A} родился 6 марта 1898 года в деревне Смолино. {B} родилась 15 декабря 1900 года. Дата брака этой пары — 15 мая 1925 года. В семейной записи прямо указано: супруги — {A} и {B}. После замужества {B} приняла фамилию Орлова.",
    f"{A}, родившийся 6 марта 1898 года, и {B}, родившаяся 15 декабря 1900 года, вступили в брак 15 мая 1925 года. После замужества {B} приняла фамилию Орлова. У них было двое детей: {C}, родившийся 1 мая 1930 года, и {D}, родившаяся 2 сентября 1932 года. Родители этих детей — {A} и {B}.",
    f"В поздней семейной записи {A}, родившийся 6 марта 1898 года, вступил в брак с женщиной по имени {B}. Дата их брака — 15 мая 1925 года. {B} родилась 15 декабря 1900 года; после замужества она приняла фамилию Орлова. У этой пары родились сын {C} — 1 мая 1930 года, и дочь {D} — 2 сентября 1932 года. Родителями обоих названы {A} и {B}.",
    f"{A} родился 6 марта 1898 года. {B} родилась 15 декабря 1900 года. Они вступили в брак 15 мая 1925 года. После брака {B} носила фамилию Орлова. Их сын {C} родился 1 мая 1930 года в селе Камышово. Отец этого Дениса — {A}, мать — {B}. {C}, родившийся 1 мая 1930 года, и {C}, родившийся 25 марта 1930 года, — разные люди. Данных о родстве двух семей нет.",
    f"В другой домовой книге указан {A}, родившийся 1 мая 1930 года в городе Самаре. Его родители — {C} и {D}. Данный Степан Ильич не является сыном {E} и не должен отождествляться со Степаном Ильичом Кругловым, родившимся 3 мая 1930 года.",
]


@pytest.mark.parametrize("index,children", [(0, 0), (1, 2), (2, 2), (3, 1)])
def test_biographies_with_dated_union(tmp_path, index, children):
    text = BIOGRAPHIES[index]
    out, _, _ = execute(tmp_path, text)
    assert Counter(e.relationship.kind for e in projection(out)) == Counter(
        spouse=1, parent=children * 2
    )
    assert Counter(f.predicate for f in out.facts)["birth_date"] >= 2 + children
    assert [f.value.value for f in out.facts if f.predicate == "marriage_date"] == ["1925-05-15"]
    assert sum(f.predicate == "married_surname" for f in out.facts) == 1
    assert not any(c[:3] == ("parent", "P05", "P06") for r in analyze(text) for c in r.claims)


def test_separate_denials_and_confirmed_name():
    text = BIOGRAPHIES[4]
    records = analyze(text)
    mapping = identity_plan(text, records)
    assert mapping["P01"] == mapping["P04"] != mapping["P06"]
    assert {c[:3] for r in records for c in r.constraints} == {
        ("no_parent", "P05", "P04"),
        ("different", "P04", "P06"),
    }
    assert {c[3] for r in records for c in r.claims if c[0] == "birth_date"} == {
        "1930-05-01",
        "1930-05-03",
    }


@pytest.mark.parametrize(
    "sentence",
    [
        f"По слухам, {A} — отец {C}.",
        f"Возможно, {A} является отцом {C}.",
        f"{A} и {B} поженились. Их дети: {C} и {D}, свидетель {F}.",
    ],
)
def test_uncertainty_and_unrelated_witness(sentence):
    for rec in analyze(sentence):
        assert not any(c[0] == "parent" for c in [*rec.claims, *rec.alternatives])


@pytest.mark.parametrize(
    "opening",
    [
        f"Отец — {A} (1898-03-06), мать — {B} (1900-12-15). Их дети:",
        f"Указаны родители: {B} (1900-12-15) (мать) и {A} (1898-03-06) (отец). Запись относится к следующим их детям:",
        f"Из воспоминаний о семье: {A} (1898-03-06) и {B} (1900-12-15) воспитывали своих родных детей:",
    ],
)
def test_annotated_households_use_both_roles_without_guessing_birthdays(tmp_path, opening):
    text = f"{opening} {D} (1932-09-02); {C} (1930-05-01)."
    result, calls, db = execute(tmp_path, text)
    assert not calls
    assert Counter(f.predicate for f in result.facts) == {"parent": 4}
    expected = Counter(("parent", p, c) for p, c in PAIR)
    assert Counter(edges_by_occurrence(result, text, 0)) == expected
    restored, more, _ = execute(tmp_path, text, db=db)
    assert not more
    assert Counter(edges_by_occurrence(restored, text, 0)) == expected


@pytest.mark.parametrize(
    "opening,has_event_date",
    [
        ("Под датой 1925-05-15 отмечено венчание:", True),
        ("1925-05-15 зарегистрирован брак между", True),
        ("Выписка о браке от 1925-05-15: супругами стали", False),
    ],
)
def test_record_issue_date_is_distinct_from_wedding(tmp_path, opening, has_event_date):
    text = f"{opening} {B} (1900-12-15) и {A} (1898-03-06)."
    result, _, _ = execute(tmp_path, text)
    assert list(edges_by_occurrence(result, text, 0)) == [("spouse", 1, 2)]
    assert [f.value.value for f in result.facts if f.predicate == "marriage_date"] == (
        ["1925-05-15"] if has_event_date else []
    )
    assert all(f.predicate in {"spouse", "marriage_date"} for f in result.facts)
    if not has_event_date:
        assert result.diagnostics.semantic_stages["coverage"]["needs_review"]


def test_identical_role_labels_do_not_make_a_pair(tmp_path):
    text = f"Мать — {A} (1898-03-06), мать — {B} (1900-12-15). Их дети: {C} (1930-05-01)."
    out, _, _ = execute(tmp_path, text)
    assert not projection(out)


def test_archive_locality_is_not_a_participant():
    text = (
        "В домовой книге Великом Устюге перечислены дети семьи. "
        f"Отец — {A}, мать — {B}. Их дети: {C}."
    )
    rec = analyze(text)[0]
    assert [m.name for m in rec.mentions] == [A, B, C]
    assert {(a, b) for k, a, b, *_ in rec.claims if k == "parent"} == {
        ("P01", "P03"),
        ("P02", "P03"),
    }

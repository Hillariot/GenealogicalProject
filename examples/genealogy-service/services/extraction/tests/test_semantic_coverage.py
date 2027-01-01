"""Fixed synthetic transcripts. No model, private inputs or annotations required."""

from collections import Counter

import pytest
from genealogy_extraction.semantic import rebuild
from test_semantic import completion
from test_semantic_v42 import exercise, packet

CHILD = "Лидия Валерьевна Крылова"
FATHER = "Валерий Ефимович Крылов"
MOTHER = "Лариса Петровна Громова"
BOY = "Аркадий Игоревич Осипов"
DAD_GEN = "Валерия Ефимовича Крылова"
DAD_INS = "Валерием Ефимовичем Крыловым"
MOM_GEN = "Ларисы Петровны Громовой"
DAUGHTER_GEN = "Лидии Валерьевны Крыловой"
DAUGHTER_ACC = "Лидию Валерьевну Крылову"
PAIR = f"Супруги: {FATHER} и {MOTHER}."
CHANGE = f"После заключения брака {MOTHER} взяла фамилию Крылова."
LINK = f"{FATHER} был назван отцом {DAUGHTER_GEN}."
# The first response and the independent review response are fixed before
# extraction. Tuple order below follows the published DTO (child -> parent).
P = "parent"
A = "adoptive_parent"
S = "spouse"
UNION = [(S, FATHER, MOTHER)]
PARENTS = [(P, CHILD, FATHER), (P, CHILD, MOTHER)]
ONE = {"confirmed": ["A1"]}
TWO = {"confirmed": ["A1", "A2"]}
CASES = {
    "register": (f"Ребёнок: {CHILD}. Отец: {FATHER}. Мать: {MOTHER}.", {}, TWO, PARENTS),
    "fields": (f"Отец: {FATHER}, мать: {MOTHER}, дочь: {CHILD}.", {}, TWO, PARENTS),
    "multiline": (f"Ребёнок: {CHILD}\nОтец: {FATHER}\nМать: {MOTHER}", {}, TWO, PARENTS),
    "apposition": (f"{CHILD}, отец — {FATHER}, мать — {MOTHER}.", {}, TWO, PARENTS),
    "parent_first": (f"Мать {DAUGHTER_GEN} — {MOTHER}.", {}, ONE, [(P, DAUGHTER_GEN, MOTHER)]),
    "child_first": (f"Дочь {MOM_GEN} — {CHILD}.", {}, ONE, [(P, CHILD, MOM_GEN)]),
    "biological": (
        f"Биологический отец {DAUGHTER_GEN} — {FATHER}.",
        {},
        ONE,
        [("biological_parent", DAUGHTER_GEN, FATHER)],
    ),
    "birth": (
        f"У {DAD_GEN} и {MOM_GEN} родилась дочь {CHILD}.",
        {},
        TWO,
        [(P, CHILD, DAD_GEN), (P, CHILD, MOM_GEN)],
    ),
    "passive": (f"{CHILD} была удочерена {DAD_INS}.", {}, ONE, [(A, CHILD, DAD_INS)]),
    "son": (f"{BOY} усыновлён {DAD_INS}.", {}, ONE, [(A, BOY, DAD_INS)]),
    "joint": (
        f"{FATHER} и {MOTHER} удочерили {DAUGHTER_ACC}.",
        {},
        TWO,
        [(A, DAUGHTER_ACC, FATHER), (A, DAUGHTER_ACC, MOTHER)],
    ),
    "pair": (f"Супруг: {FATHER}. Супруга: {MOTHER}.", {}, ONE, UNION),
    "divorce": (
        PAIR + " В 1955 году они развелись.",
        {"confirmed": ["F1"]},
        TWO,
        UNION + [("divorce", FATHER, MOTHER), ("divorce_date", "1955")],
    ),
    "formal": (
        PAIR + " Развод оформлен 15 мая 1940 года.",
        {"confirmed": ["F1"]},
        TWO,
        UNION + [("divorce", FATHER, MOTHER), ("divorce_date", "1940-05-15")],
    ),
    "change": (CHANGE, {}, ONE, [("married_surname", "Крылова")]),
    "surname": (
        f"{MOTHER}, фамилия после брака — Крылова.",
        {},
        ONE,
        [("married_surname", "Крылова")],
    ),
    "named": (
        LINK,
        {"additional_facts": [["parent", FATHER, DAUGHTER_GEN, None, LINK]]},
        ONE,
        [(P, DAUGHTER_GEN, FATHER)],
    ),
    "spaces": (
        LINK.replace("назван отцом", "назван\nотцом"),
        {"additional_facts": [["parent", "P1", "P2", None, LINK]]},
        ONE,
        [(P, DAUGHTER_GEN, FATHER)],
    ),
    "control": (f"{FATHER} и {MOTHER} поженились.", {"confirmed": ["F1"]}, {}, UNION),
}


def replay(tmp_path, case):
    text, initial, review, _ = case
    replies = iter([initial, review])
    calls = []

    def answer(host, body):
        calls.append(packet(body))
        return completion(next(replies))

    result = exercise(tmp_path, text, answer)
    return result, calls


def published(result):
    people = {m.id: m.original_text for m in result.mentions}
    for fact in result.facts:
        if fact.predicate in {P, A, "biological_parent", S, "divorce"}:
            names = [people[i] for i in fact.depends_on_ids[1:]]
            if fact.predicate in {S, "divorce"}:
                names.sort()
            yield (fact.predicate, *names)
        else:
            yield (fact.predicate, fact.value.value)


@pytest.mark.parametrize("name", CASES)
def test_fixed_transcript(tmp_path, name):
    case = CASES[name]
    result, calls = replay(tmp_path, case)
    assert Counter(published(result)) == Counter(case[3])
    spans = {s.entity_id: s for s in result.spans}
    for f in result.facts:
        s = spans[f.id]
        assert case[0][s.start : s.end] == f.source_refs[0].quote
    states = [r.semantic_window for r in result.reviews]
    assert set(rebuild(result.request, states)[1]) == {f.id for f in result.facts}
    if case[2]:
        assert len(calls) == 2 and set(calls[1]["candidates"]) == set(case[2]["confirmed"])


@pytest.mark.parametrize(
    "text",
    [
        f"Мать {CHILD} — {MOTHER}.",
        f"Ребёнок: {CHILD}. Отец: {FATHER}. Отец: {BOY}.",
        f"Ребёнок: {CHILD}. Отец: {CHILD}.",
        f"Сын: {BOY}. Отец: {FATHER}.",
        f"{CHILD} не была удочерена {DAD_INS}.",
        f"Возможно, {CHILD} была удочерена {DAD_INS}.",
        f"{CHILD} была удочерена {FATHER}.",
        f"{FATHER} и {MOTHER} собирались удочерить {DAUGHTER_ACC}.",
        f"После заключения брака {MOTHER} намерена взять фамилию Крылова.",
        f"Свидетели: {FATHER} и {MOTHER}. Они развелись.",
        f"{FATHER} и {MOTHER} подали заявление о разводе.",
        f"Крёстная мать {DAUGHTER_GEN} — {MOTHER}.",
    ],
)
def test_no_supplement_on_ambiguous_context(tmp_path, text):
    result, calls = replay(tmp_path, (text, {}, TWO, []))
    assert not result.facts
    assert len(calls) == 1 or not any(k.startswith("A") for k in calls[1]["candidates"])


@pytest.mark.parametrize(
    "a,b,quote",
    [
        (DAUGHTER_GEN, FATHER, LINK),
        ("Валерий", DAUGHTER_GEN, LINK),
        ("P01", "P02", LINK.replace("назван", "признан")),
        ("P01", "P02", LINK.split(" отцом")[0]),
        ("P02", "P01", LINK),
    ],
)
def test_unsupported_discovery(tmp_path, a, b, quote):
    result, _ = replay(tmp_path, (LINK, {"additional_facts": [[P, a, b, None, quote]]}, ONE, []))
    assert not result.facts


@pytest.mark.parametrize(
    "vote", [{"rejected": ["A1"]}, {"uncertain": ["A1"]}, {}, {"confirmed": ["F1"]}]
)
def test_binding_requires_separate_confirmation(tmp_path, vote):
    result, calls = replay(tmp_path, (CHANGE, {"confirmed": ["A1"]}, vote, []))
    assert len(calls) == 2
    assert not result.facts


def test_discovery_tail_is_not_a_review_batch(tmp_path):
    initial = {"additional_facts": [[]] * 16 + [[P, FATHER, DAUGHTER_GEN, None, LINK]]}
    result, _ = replay(tmp_path, (LINK, initial, ONE, []))
    assert list(published(result)) == [(P, DAUGHTER_GEN, FATHER)]


def test_previous_ledger_keeps_original_packet_and_does_not_repeat_primary(tmp_path, monkeypatch):
    from genealogy_extraction import compatibility
    from genealogy_extraction.semantic_resume import ContinueSemantic
    from genealogy_extraction.semantic_v42 import GUIDE
    from test_semantic_resume import Memory
    from test_semantic_scheduler import config
    from test_semantic_v41 import run

    class Previous(Memory):
        def open(self, key, compatible_keys=()):
            if hasattr(self, "key"):
                assert self.key in compatible_keys
                key = self.key
            return super().open(key)

    store = Previous(config(tmp_path / "db", 1))
    source = PAIR + " В 1955 году они развелись."
    calls = []
    with monkeypatch.context() as patch:
        patch.setattr(
            compatibility,
            "runtime_implementation_digest",
            lambda: "f9ec2a72b665eb2a60cfcafca08b11cb4f74799812d2da5b9b4ffde714486ed4",
        )
        with pytest.raises(ContinueSemantic):
            run(
                tmp_path,
                source,
                [{"uncertain": ["F1"]}],
                calls=calls,
                version="4.2",
                store=store,
                max_calls=1,
            )
    result = run(
        tmp_path,
        source,
        [{"confirmed": ["F1"]}],
        calls=calls,
        version="4.2",
        store=store,
        max_calls=1,
    )
    assert len(calls) == 2
    assert all(GUIDE not in messages[0]["content"] for _, messages in calls)
    assert list(published(result)) == UNION


def test_partial_preserves_only_complete_discovery_array():
    import json

    from genealogy_extraction.semantic_v42 import partial_votes

    rows = [[P, FATHER, DAUGHTER_GEN, None, LINK]]
    reply = partial_votes('{"additional_facts":' + json.dumps(rows) + ',"confirmed":["F')
    assert reply.additional_facts == rows
    assert not reply.confirmed


def test_no_cross_paragraph_binding(tmp_path):
    source = f"Ребёнок: {CHILD}.\n\nОтец: {FATHER}."
    result, _ = replay(tmp_path, (source, {}, ONE, []))
    assert not result.facts


def test_repeated_quote_not_repaired():
    from genealogy_extraction.semantic_bindings42 import align_quote

    assert align_quote(LINK + " " + LINK.replace("был", "был\n"), LINK) is None


def test_review_is_not_another_discovery_pass(tmp_path):
    source = CASES["register"][0]
    reply = {"confirmed": ["A1"], "additional_facts": [["spouse", "P02", "P03", None, source]]}
    result, _ = replay(tmp_path, (source, {}, reply, []))
    assert list(published(result)) == PARENTS[:1]

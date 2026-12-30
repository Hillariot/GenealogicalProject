"""Regression cases for record boundaries, vetoes and overconfident model replies."""

from collections import Counter

import pytest
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_v4 import analyze
from genealogy_extraction.semantic_v41 import catalog, checked_extra, conflicting
from test_semantic_resume import Memory
from test_semantic_scheduler import config
from test_semantic_v41 import DAD, WEDDING, run

A = "Илья Матвеевич Карпов"
B = "Глеб Петрович Арсенов"
C = "Анна Семёновна Верова"
PAIR = f"{A} и {C}"
BIRTH = f"{A} родился 2 мая 1900 года."
DEATH = f"Тот же {A} умер 3 июня 1960 года."


def confirm(text):
    return [
        dict(confirmed=[f"F{i + 1}" for i, _ in enumerate(catalog(rec, rec.start, rec.end))])
        for rec in analyze(text, 6)
    ]


def verified(tmp_path, text, replies=None, **options):
    cfg = config(tmp_path / "db", 1)
    store = Memory(cfg)
    result = run(tmp_path, text, replies or confirm(text), store=store, **options)
    replay = run(tmp_path, text, [], store=store, **options)
    assert (result.mentions, result.facts) == (replay.mentions, replay.facts)
    assert all(r.status == "completed" for r in result.reviews)
    windows = [r.semantic_window for r in result.reviews]
    people, facts, _ = rebuild(result.request, windows[::-1])
    assert people.keys() == {m.id for m in result.mentions}
    assert facts.keys() == {f.id for f in result.facts}
    for fact, span in facts.values():
        assert text[span.start : span.end] == fact.source_refs[0].quote
        assert set(fact.depends_on_ids[1:]) <= people.keys()
    return result


@pytest.mark.parametrize("repeat", [A, "Илья Матвеевич"])
def test_one_person_keeps_both_records_and_citations(tmp_path, repeat):
    last = DEATH.replace(A, repeat)
    result = verified(tmp_path, BIRTH + "\n\n" + last)
    (person,) = result.mentions
    assert person.original_text == person.name.value == A
    assert {f.subject_id for f in result.facts} == {person.id}
    assert {f.predicate: f.source_refs[0].quote.strip() for f in result.facts} == {
        "birth_date": BIRTH,
        "death_date": last,
    }
    assert not result.diagnostics.termination_counts.get("document_conflict")


def test_namesake_without_identity_link_is_separate(tmp_path):
    text = BIRTH + "\n\n" + DEATH.replace("Тот же", "Другой")
    result = verified(tmp_path, text)
    assert len(result.mentions) == len({f.subject_id for f in result.facts}) == 2


@pytest.mark.parametrize("accept", [False, True])
def test_only_approved_siblings_contribute_to_date_conflict(tmp_path, accept):
    text = "\n\n".join([BIRTH, DEATH, DEATH.replace("1960", "1970")])
    replies = confirm(text)
    if not accept:
        replies[-1] = dict(rejected=["F1"])
    result = verified(tmp_path, text, replies)
    assert {f.value.value for f in result.facts} == (
        {"1900-05-02"} if accept else {"1900-05-02", "1960-06-03"}
    )


@pytest.mark.parametrize("date", ["1959", "1970"])
def test_marriage_date_checked_against_death_in_another_record(tmp_path, date):
    text = DEATH.removeprefix("Тот же ") + f"\n\nТот же {PAIR} поженились 5 июня {date} года."
    result = verified(tmp_path, text)
    assert {f.predicate for f in result.facts} == (
        {"death_date", "spouse", "marriage_date"} if date == "1959" else {"death_date", "spouse"}
    )


@pytest.mark.parametrize("event", ["развелись", "поженились"])
def test_swapped_participants_cannot_override_rejected_pair(tmp_path, event):
    text = f"{PAIR} {event} 5 июня 1910 года."
    role, date = (
        ("spouse", "marriage_date") if event == "поженились" else ("divorce", "divorce_date")
    )
    rows = [[role, "P02", "P01", None, text], [date, "P02", "P01", "1910-06-05", text]]
    replies = [dict(rejected=["F1", "F2"], additional_facts=rows), dict(confirmed=["A3", "A4"])]
    result = verified(tmp_path, text, replies)
    assert not result.facts
    state = result.reviews[0].semantic_window
    assert state.v4_counts["duplicate"] == 2 and not state.v4_counts.get("review_calls")
    state.v4_evidence = [(role, "P02", "P01", None, 0, len(text))]
    with pytest.raises(ValueError, match="Duplicate"):
        rebuild(result.request, [state])


@pytest.mark.parametrize(
    "description",
    [
        "разводили лошадей",
        "развели огонь",
        "расторгли договор аренды",
        "подали заявление на развод",
        "обсуждали развод супругов",
        "пришли на свадьбу друзей",
        "приехали на бракосочетание",
        "намеревались заключить брак",
        "планировали заключить брак",
        "решили заключить брак",
        "работали вместе",
        "учились вместе",
        "— братья",
        "— мужчины одного возраста",
        "— родители девочки",
    ],
)
def test_non_events_do_not_become_family_facts(tmp_path, description):
    text = f"{A} и {B} {description} 5 июня 1910 года."
    rows = [
        [k, "P01", "P02", "1910-06-05" if k.endswith("_date") else None, text]
        for k in ("parent", "spouse", "divorce", "marriage_date", "divorce_date")
    ]
    votes = confirm(text)
    votes[0]["additional_facts"] = rows
    votes.append(dict(confirmed=[f"A{i}" for i in range(1, 8)]))
    result = verified(tmp_path, text, votes)
    assert not result.facts
    assert result.reviews[0].semantic_window.v4_counts["unsupported"] == 5


@pytest.mark.parametrize("phrase", ["развелись", "расторгли брак", "зарегистрировали развод"])
def test_completed_divorce(tmp_path, phrase):
    result = verified(tmp_path, f"{PAIR} {phrase} 5 июня 1910 года.")
    assert {f.predicate for f in result.facts} == {"divorce", "divorce_date"}


@pytest.mark.parametrize("phrase", ["Брак расторгнут", "Их брак был расторгнут", "Они развелись"])
def test_keep_divorce_date_distinct_from_wedding(tmp_path, phrase):
    text = WEDDING + f" {phrase} 3 июля 1920 года."
    result = verified(tmp_path, text)
    assert {f.predicate: f.value.value for f in result.facts if f.predicate.endswith("date")} == {
        "marriage_date": "1910-06-05",
        "divorce_date": "1920-07-03",
    }
    rec = analyze(text, 6)[0]
    for kind, value in [("marriage_date", "1920-07-03"), ("divorce_date", "1910-06-05")]:
        assert not checked_extra(text, rec, 0, len(text), (kind, "P01", "P02", value, 0, len(text)))


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ("поженились 5 июня 1910 года и развелись 2 июня 1923 года", ("1910-06-05", "1923-06-02")),
        ("поженились 5 июня 1910 года, а 2 июня 1923 года развелись", ("1910-06-05", "1923-06-02")),
        (
            "поженились 5 июня 1910 года, а брак расторгли 2 июня 1923 года",
            ("1910-06-05", "1923-06-02"),
        ),
        ("заключили брак 5 июня 1910 года и развелись", ("1910-06-05", None)),
        ("обвенчались и расторгли брак 2 июня 1923 года", (None, "1923-06-02")),
    ],
)
def test_two_events_in_one_sentence(tmp_path, events, expected):
    text = f"{PAIR} {events}."
    result = verified(tmp_path, text)
    values = {f.predicate: f.value.value for f in result.facts}
    assert {"spouse", "divorce"} <= values.keys()
    assert (values.get("marriage_date"), values.get("divorce_date")) == expected
    rec = analyze(text, 6)[0]
    for k, v in [("divorce_date", expected[0]), ("marriage_date", expected[1])]:
        if v:
            assert not checked_extra(text, rec, 0, len(text), (k, "P01", "P02", v, 0, len(text)))


def test_one_couple_across_records(tmp_path):
    text = f"{PAIR} поженились.\n\nТот же {A} и та же {C} развелись 1 июня 1953 года."
    result = verified(tmp_path, text)
    assert len(result.mentions) == 2
    assert Counter(f.predicate for f in result.facts) == {
        "spouse": 1,
        "divorce": 1,
        "divorce_date": 1,
    }


@pytest.mark.parametrize(
    "description,denies",
    [
        ("сведения о браке не указаны", False),
        ("сведения о браке не сохранились", False),
        ("не состояли в браке", True),
        ("не вступали в брак", True),
        ("не супруги", True),
    ],
)
def test_missing_information_and_explicit_denial(tmp_path, description, denies):
    text = WEDDING + "\n\n" + WEDDING.split(" пожен")[0] + ", " + description + "."
    result = verified(tmp_path, text)
    assert {f.predicate for f in result.facts} == (set() if denies else {"spouse", "marriage_date"})


@pytest.mark.parametrize("separator", [". Свидетель ", ", свидетель "])
def test_witness_is_not_a_spouse(tmp_path, separator):
    text = WEDDING[:-1] + separator + A + " подписал запись."
    rows = [
        ["spouse", "P01", "P03", None, text],
        ["marriage_date", "P01", "P03", "1910-06-05", text],
    ]
    votes = confirm(text)
    votes[0]["additional_facts"] = rows
    votes.append(dict(confirmed=["A1", "A2", "A3", "A4"]))
    result = verified(tmp_path, text, votes)
    assert result.reviews[0].semantic_window.v4_counts["unsupported"] == 2
    assert all(A not in f.value.value for f in result.facts)


def test_witness_does_not_inherit_the_child_role(tmp_path):
    text = DAD + f" Свидетель {A} подписал запись."
    rows = [["parent", "P01", child, None, text] for child in ("P02", "P03")]
    result = verified(tmp_path, text, [dict(additional_facts=rows), dict(confirmed=["A1", "A2"])])
    (fact,) = result.facts
    assert fact.predicate == "parent"
    assert fact.subject_id == next(
        m.id for m in result.mentions if m.original_text.startswith("Алёне")
    )


@pytest.mark.parametrize(
    "text,quote",
    [
        (f"{A} — крёстный отец Глеба Петровича Арсенова.", None),
        ("По слухам, " + DAD, DAD),
        ("Возможно, " + DAD, DAD),
    ],
)
def test_special_roles_and_clipped_qualifiers(tmp_path, text, quote):
    row = ["parent", "P01", "P02", None, quote or text]
    result = verified(tmp_path, text, [dict(additional_facts=[row]), dict(confirmed=["A1"])])
    assert not result.facts


def test_single_reversed_parent_is_not_a_valid_second_vote(tmp_path):
    row = ["parent", "P02", "P01", None, DAD]
    replies = [dict(additional_facts=[row]), dict(confirmed=["A1"])]
    result = verified(tmp_path, DAD, replies)
    assert not result.facts
    state = result.reviews[0].semantic_window
    assert state.v4_counts["inverted_parent"] == 1
    state.v4_evidence = [(*row[:4], 0, len(DAD))]
    with pytest.raises(ValueError, match="Inverted"):
        rebuild(result.request, [state])


def test_mutually_exclusive_roles_across_records(tmp_path):
    second = f"Тот же {A} является отцом, дочь — та же {C}."
    text = f"{PAIR} поженились.\n\n{second}"
    replies = [
        dict(confirmed=["F1"]),
        dict(additional_facts=[["parent", "P03", "P04", None, second]]),
        dict(confirmed=["A1"]),
    ]
    result = verified(tmp_path, text, replies)
    assert len(result.mentions) == 2 and not result.facts
    assert result.diagnostics.termination_counts["document_conflict"] == 2


def test_family_name_must_be_an_explicit_change():
    rec = analyze(WEDDING, 6)[0]
    for word in ("Прозоров", "Котова", "Анна"):
        assert not checked_extra(
            WEDDING, rec, 0, len(WEDDING), ("married_surname", "P02", None, word, 0, len(WEDDING))
        )
    text = f"{C} взяла фамилию Карпова."
    rec = analyze(text, 6)[0]
    assert checked_extra(
        text, rec, 0, len(text), ("married_surname", "P01", None, "Карпова", 0, len(text))
    )


def test_swapped_dates_and_incompatible_roles_are_disputed():
    items = {
        "F1": ("marriage_date", "P01", "P02", "1900"),
        "F2": ("marriage_date", "P02", "P01", "1901"),
        "F3": ("parent", "P01", "P02", None),
    }
    ids = {"P01": 1, "P02": 2}
    yes = dict.fromkeys(items, "confirmed")
    assert conflicting(items, yes, ids, 6) == items.keys()
    yes["F3"] = "rejected"
    assert conflicting(items, yes, ids, 6) == {"F1", "F2"}


@pytest.mark.parametrize("index,revision", [(10, 3), (11, 5), (12, 3), (13, 5)])
def test_resume_previous_lf_and_crlf_keys(tmp_path, index, revision):
    class Prior(Memory):
        def open(self, key, compatible_keys=()):
            return super().open(compatible_keys[index])

    store = Prior(config(tmp_path / "db", 1))
    result = run(
        tmp_path, BIRTH, [dict(confirmed=["F1"]) if revision == 5 else {"rows": []}], store=store
    )
    assert result.reviews[0].semantic_window.v4_revision == revision
    assert run(tmp_path, BIRTH, [], store=store).facts == result.facts

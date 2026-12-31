"""Synthetic source -> wire packets -> independent votes -> DTO -> frozen replay."""

from collections import Counter

import pytest
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_resume import ContinueSemantic
from test_semantic import completion
from test_semantic_coverage import published
from test_semantic_resume import Memory
from test_semantic_scheduler import config
from test_semantic_v42 import exercise, packet, stats

P = "parent"
A = "adoptive_parent"
B = "biological_parent"
CASES = [
    (
        "Ребёнок: Кирилл. Отец: Павел. Мать: Дарья.",
        [(P, "Кирилл", "Павел"), (P, "Кирилл", "Дарья")],
    ),
    (
        "Ребёнок | Отец | Мать\nЛев | Юрий | Яна\nАлиса | Олег | Анна",
        [(P, "Лев", "Юрий"), (P, "Лев", "Яна"), (P, "Алиса", "Олег"), (P, "Алиса", "Анна")],
    ),
    ("Сын\tОтец\nПавел\tИлья", [(P, "Павел", "Илья")]),
    ("Лилия — мать Олега.", [(P, "Олега", "Лилия")]),
    ("Олег — сын Лилии.", [(P, "Олег", "Лилии")]),
    (
        "У Юрия и Веры родились дети: Пётр, Люба и Яков.",
        [(P, c, p) for p in ("Юрия", "Веры") for c in ("Пётр", "Люба", "Яков")],
    ),
    (
        "Лидия Белова. Её родители: Павел Серов и Лилия Серова.",
        [(P, "Лидия Белова", "Павел Серов"), (P, "Лидия Белова", "Лилия Серова")],
    ),
    ("Павел. Его дети: Мария и Фёдор.", [(P, "Мария", "Павел"), (P, "Фёдор", "Павел")]),
    (
        "Алиса и Артур. Их дети: Лена и Марк.",
        [(P, c, p) for p in ("Алиса", "Артур") for c in ("Лена", "Марк")],
    ),
    ("Ребёнок: Агата. Биологическая мать: Нина.", [(B, "Агата", "Нина")]),
    ("Софья — приёмная мать Ильи.", [(A, "Ильи", "Софья")]),
    ("Алина усыновила Бориса.", [(A, "Бориса", "Алина")]),
    ("Лариса была удочерена Дарьей.", [(A, "Лариса", "Дарьей")]),
    ("Ирина Орлова (в девичестве Лукина).", [("maiden_surname", "Лукина")]),
    ("Юлия Фомина, в замужестве Волкова.", [("married_surname", "Волкова")]),
]
NEURAL = [
    (
        "Ирина и Матвей поженились.",
        ["spouse", "P01", "P02", None, "S1"],
        ("spouse", "Ирина", "Матвей"),
    ),
    ("Лев был назван отцом Нины.", [P, "P01", "P02", None, "S1"], (P, "Нины", "Лев")),
    ("Виктор был записан сыном Ольги.", [P, "P02", "P01", None, "S1"], (P, "Виктор", "Ольги")),
    (
        "Игорь был назван биологическим отцом Анны.",
        [B, "P01", "P02", None, "S1"],
        (B, "Анны", "Игорь"),
    ),
    ("Семён официально удочерил Лизу.", [A, "P01", "P02", None, "S1"], (A, "Лизу", "Семён")),
]


def run(tmp_path, text, extra=(), vote="confirmed", **options):
    calls = []

    def answer(_, body):
        data = packet(body)
        calls.append(data)
        for name, s, e in data["persons"].values():
            assert data["text"][s:e] == name
        if "additional_facts" in body["response_format"]["schema"]["properties"]:
            return completion(
                dict(additional_facts=[dict(zip("kabvq", row, strict=True)) for row in extra])
            )
        return completion({vote: list(data["candidates"])})

    return exercise(tmp_path, text, answer, **options), calls


def check(result, expected):
    assert Counter(published(result)) == Counter(expected)
    assert all(f.source_refs[0].quote in result.request.text for f in result.facts)
    people, facts, _ = rebuild(result.request, [r.semantic_window for r in result.reviews])
    assert set(facts) == {f.id for f in result.facts}
    assert set(people) == {m.id for m in result.mentions}
    assert all(m.original_text in result.request.text for m in result.mentions)


@pytest.mark.parametrize("text,expected", CASES)
def test_group(tmp_path, text, expected):
    result, calls = run(tmp_path, text)
    check(result, expected)
    assert not calls[0]["candidates"]
    assert len(calls) == 2 and len(calls[1]["candidates"]) == len(expected)
    assert stats(result)["source_additional"] == len(expected)
    assert stats(result)["reviewer_accepted"] == len(expected)


@pytest.mark.parametrize("text,row,expected", NEURAL)
def test_open(tmp_path, text, row, expected):
    result, calls = run(tmp_path, text, [row])
    check(result, [expected])
    assert stats(result)["discovery_unique"] == 1
    assert stats(result)["passage_reference"] == 1
    assert calls[1]["candidates"]["A1"][:4] == row[:4]
    (tmp_path / "new").mkdir()
    refused, _ = run(tmp_path / "new", text, [row], "rejected")
    assert not refused.facts and not refused.mentions


@pytest.mark.parametrize(
    "text",
    [
        "Ребёнок: Анна. Отец: Пётр. Отец: Олег.",
        "Ребёнок: Анна. Крёстный отец: Сергей.",
        "Дети: Маша, Маша. Мать: Лилия.",
        "Павел и Иван. Его дети: Вера и Лиза.",
        "Павел. Соседи пришли. Его дети: Лиза и Олег.",
        "Ребёнок | Отец | Мать\nЛев | | Яна",
        "Ребёнок | Отец\nЛев | Юрий | Павел",
        "Ольга была удочерена Кирилл.",
        "Анна не усыновила Василия.",
        "Алина усыновила Бориса. Усыновление не состоялось.",
        "Вера Орлова в замужестве Мужа.",
        "Ирина Орлова (в девичестве Лукина). Девичья фамилия указана ошибочно.",
        "Ребёнок: Лев. Приёмный отец: Павел. Данные относятся к другому ребёнку.",
    ],
)
def test_veto(tmp_path, text):
    result, _ = run(tmp_path, text)
    assert not result.facts


@pytest.mark.parametrize(
    "row",
    [
        [P, "P01", "P03", None, "S1"],
        [P, "P02", "P01", None, "S1"],
        [A, "P01", "P02", None, "S1"],
        [P, "P01", "P02", None, "S2"],
        [P, "P01", "P02", None, "был назван отцом"],
    ],
)
def test_invalid_discovery(tmp_path, row):
    result, calls = run(tmp_path, NEURAL[0][0], [row])
    assert not result.mentions and not result.facts and len(calls) == 1
    assert stats(result)["discovery_unvalidated"] == 1


def test_pause(tmp_path):
    text, row, expected = NEURAL[0]
    store = Memory(config(tmp_path / "db", 1))
    with pytest.raises(ContinueSemantic):
        run(tmp_path, text, [row], store=store, max_calls=1)
    result, calls = run(tmp_path, text, store=store, max_calls=1)
    check(result, [expected])
    assert len(calls) == 1 and list(calls[0]["candidates"]) == ["A1"]
    result, calls = run(tmp_path, text, store=store, max_calls=1)
    check(result, [expected])
    assert not calls


@pytest.mark.parametrize(
    "text,kind",
    [
        ("Марк усыновил Лиза.", A),
        ("Юрий был свидетелем на свадьбе Алисы.", "spouse"),
        ("Никита был назван отцом Валерии. Он не является её отцом.", P),
        ("Игорь был назван биологическим отцом Анны.", P),
        ("Илья не был назван отцом Ирины.", P),
        ("Илья был назван крёстным отцом Ирины.", P),
        ("Илья был назван отцом Ирины и другом Льва.", P),
    ],
)
def test_model_cannot_override_scope(tmp_path, text, kind):
    result, _ = run(tmp_path, text, [[kind, "P01", "P02", None, "S1"]])
    assert not result.facts and not result.mentions


def test_same_names_in_two_registers(tmp_path):
    text = "Ребёнок: Вера. Мать: Галина.\n\nРебёнок: Вера. Мать: Лидия."
    result, calls = run(tmp_path, text, n=2)
    check(result, [(P, "Вера", "Галина"), (P, "Вера", "Лидия")])
    assert len({f.subject_id for f in result.facts}) == 2
    assert len(calls) == 4


def test_missing_dictionary_abstains(monkeypatch):
    from genealogy_extraction import semantic_discovery42 as discovery
    from genealogy_extraction.semantic_v4 import analyze

    def absent():
        raise ImportError

    monkeypatch.setattr(discovery, "_russian_morphology", absent)
    discovery.given.cache_clear()
    try:
        assert not analyze(CASES[0][0], 7)[0].review_bindings
    finally:
        discovery.given.cache_clear()


# Adversarial reviewer confirmations must not turn a negated local assertion
# into a fact; a correction of one sibling must retain an uncontradicted sibling.
@pytest.mark.parametrize(
    "correction",
    [
        "Павел не его сын.",
        "Борис не является отцом Павла.",
        "Павел — не его сын.",
    ],
)
def test_local_short_name_denial_retains_other_sibling(tmp_path, correction):
    result, _ = run(tmp_path, "Борис. Его дети: Ольга и Павел. " + correction)
    check(result, [(P, "Ольга", "Борис")])


def test_local_short_name_two_denials(tmp_path):
    result, _ = run(
        tmp_path, "Борис. Его дети: Ольга и Павел. Ольга не его дочь. Павел не его сын."
    )
    check(result, [])


def test_local_short_name_maternal_denial(tmp_path):
    result, _ = run(tmp_path, "Мать: Инна. Дети: Ольга и Павел. Павел не её сын.")
    check(result, [(P, "Ольга", "Инна")])


@pytest.mark.parametrize(
    "text",
    [
        "Борис. Её дети: Ольга и Павел.",
        "Инна. Его дети: Ольга и Павел.",
        "Инна. Его родители: Игорь и Анна.",
        "Борис. Её родители: Игорь и Анна.",
        "Саша. Его дети: Ольга и Павел.",
        "Саша. Её дети: Ольга и Павел.",
        "Инна Белкина (в девичестве Орлова)? Нет.",
        "Инна Белкина (в девичестве Орлова). Девичья фамилия указана ошибочно.",
        "Инна Белкина (в девичестве Орлова). Девичья фамилия не Орлова.",
    ],
)
def test_adversarial_gender_or_maiden_assertions(tmp_path, text):
    result, _ = run(tmp_path, text)
    check(result, [])


@pytest.mark.parametrize(
    "suffix",
    [
        "Копию справки о девичьей фамилии не нашли.",
        "Девичья фамилия не указана в копии справки.",
        "Не нашли документы с девичьей фамилией.",
        "Девичья фамилия Петрова указана ошибочно.",
    ],
)
def test_missing_document_is_not_maiden_name_denial(tmp_path, suffix):
    result, _ = run(tmp_path, "Инна Белкина (в девичестве Орлова). " + suffix)
    check(result, [("maiden_surname", "Орлова")])


def test_other_gender_denial_does_not_remove_father(tmp_path):
    result, _ = run(tmp_path, "Борис. Его дети: Ольга и Павел. Павел не её сын.")
    check(result, [(P, "Ольга", "Борис"), (P, "Павел", "Борис")])


def test_ambiguous_short_denial_preserves_no_unproven_homonym(tmp_path):
    result, _ = run(tmp_path, "Борис. Его дети: Павел Иванович и Павел Петрович. Павел не его сын.")
    check(result, [])


@pytest.mark.parametrize("pronoun,expected", [("Его", False), ("Её", True)])
def test_full_name_possessive_uses_same_scope_gate(tmp_path, pronoun, expected):
    text = (
        "Инна Сергеевна Белкина родилась в 1900 году. "
        + pronoun
        + " родители: Игорь Иванович Орлов и Анна Ильинична Орлова."
    )
    result, _ = run(tmp_path, text)
    parents = [r for r in published(result) if r[0] == P]
    assert len(parents) == (2 if expected else 0)


@pytest.mark.parametrize(
    "correction",
    [
        "Девичья фамилия оказалась ошибочной.",
        "Фамилия в девичестве — не Орлова.",
        "Орлова — не её девичья фамилия.",
        "Её девичья фамилия указана неверно.",
        "Девичья фамилия Ольги Белкиной указана ошибочно.",
    ],
)
def test_maiden_name_denial_binds_to_exact_owner_and_value(tmp_path, correction):
    result, _ = run(tmp_path, "Ольга Белкина (в девичестве Орлова). " + correction)
    check(result, [])

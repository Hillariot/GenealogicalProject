"""Local corrections and event-dependent dates through the extraction entry point."""

import pytest
from genealogy_extraction.semantic import rebuild
from test_semantic_packets import send
from test_semantic_v42 import accept, exercise, packet

KID = "Ирина Юрьевна Власова"
DAD = "Юрий Аркадьевич Власов"
MOM = "Галина Матвеевна Русакова"
ADOPT = f"Ребёнок: {KID}. Приёмный отец: {DAD}."
CHANGE = f"{MOM} после замужества стала носить фамилию Власова."
UNION = f"Муж: {DAD}. Жена: {MOM}. Брак расторгнут в 1952 году."


def checked(result):
    states = [r.semantic_window for r in result.reviews]
    assert set(rebuild(result.request, states)[1]) == {f.id for f in result.facts}
    return sorted(f.predicate for f in result.facts)


@pytest.mark.parametrize(
    "tail,keep",
    [
        ("Это приёмный отец другого ребёнка.", False),
        ("Приёмный отец указан ошибочно.", False),
        ("Он не является её приёмным отцом.", False),
        ("Данные относятся к другому ребёнку.", False),
        ("Указан ошибочно.", False),
        ("Он её приёмным отцом не был.", False),
        ("Он не является её биологическим отцом.", True),
        ("Биологический отец указан ошибочно.", True),
        ("Приёмная мать указана ошибочно.", True),
        ("Приёмный отец не зарегистрирован по этому адресу.", True),
        ("Он не был её опекуном.", True),
        ("Свидетельство об усыновлении не найдено.", True),
    ],
)
def test_adoption_target(tmp_path, tail, keep):
    assert checked(exercise(tmp_path, ADOPT + " " + tail, accept)) == (
        ["adoptive_parent"] if keep else []
    )


def test_other_adopter_survives(tmp_path):
    result = exercise(
        tmp_path, ADOPT + f" Приёмная мать: {MOM}. Приёмный отец указан ошибочно.", accept
    )
    assert checked(result) == ["adoptive_parent"]
    assert (
        next(m.original_text for m in result.mentions if m.id == result.facts[0].depends_on_ids[-1])
        == MOM
    )


@pytest.mark.parametrize(
    "tail,keep",
    [
        ("На самом деле фамилию она не меняла.", False),
        ("Документы уточнены. Она не меняла фамилию.", False),
        ("Она фамилию не сменила.", False),
        ("Фамилия не была изменена.", False),
        ("Она не брала фамилию Власова.", False),
        ("Она не меняла место жительства.", True),
        ("Муж фамилию не менял.", True),
        ("Её дочь фамилию не меняла.", True),
        ("Справку о смене фамилии не нашли.", True),
        ("Она не меняла фамилию ребёнка.", True),
        ("Она не брала фамилию Петрова.", True),
        ("Алина Ивановна Комарова фамилию не меняла.", True),
    ],
)
def test_surname_target(tmp_path, tail, keep):
    assert checked(exercise(tmp_path, CHANGE + " " + tail, accept)) == (
        ["married_surname"] if keep else []
    )


@pytest.mark.parametrize("decision", ["confirmed", "rejected", "uncertain", "missing"])
def test_divorce_date_requires_approved_divorce(tmp_path, decision):
    votes = {"confirmed": ["A1", "A3"]}
    if decision != "missing":
        votes.setdefault(decision, []).append("A2")
    result, calls = send(tmp_path, UNION, {}, votes, {"uncertain": ["A2"]})
    assert list(packet(calls[1])["candidates"]) == ["A1", "A2", "A3"]
    if decision == "uncertain":
        assert list(packet(calls[2])["candidates"]) == ["A2"]
    assert checked(result) == (
        ["divorce", "divorce_date", "spouse"] if decision == "confirmed" else ["spouse"]
    )


def test_primary_divorce_rejected(tmp_path):
    source = f"{DAD} и {MOM} развелись в 1952 году."
    result, _ = send(
        tmp_path, source, {"confirmed": ["F2"], "rejected": ["F1"]}, {"rejected": ["F1"]}
    )
    assert not checked(result)


def test_replay_cannot_publish_orphan_date(tmp_path):
    result = exercise(tmp_path, UNION, accept)
    assert checked(result) == ["divorce", "divorce_date", "spouse"]
    state = result.reviews[0].semantic_window
    state.v4_evidence = [row for row in state.v4_evidence if row[0] != "divorce"]
    facts = rebuild(result.request, [state])[1]
    assert set(facts) == {f.id for f in result.facts if f.predicate == "spouse"}


def test_dependency_key_uses_pair_and_occurrence():
    from genealogy_extraction.semantic_v41 import divorce_key

    event = divorce_key(("divorce", "P01", "P02", None, 0, 50))
    assert event == divorce_key(("divorce_date", "P02", "P01", "1920", 0, 50))
    assert event != divorce_key(("divorce_date", "P01", "P03", "1920", 0, 50))
    assert event != divorce_key(("divorce_date", "P01", "P02", "1920", 0, 100))


def test_plan_is_unrelated_to_existing_adoptive_role(tmp_path):
    assert checked(exercise(tmp_path, ADOPT + " Приёмный отец планировал переезд.", accept)) == [
        "adoptive_parent"
    ]

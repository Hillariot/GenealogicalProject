"""Invented explicit role lists, not model accuracy or benchmark tuning."""

import pytest
from test_semantic_v43 import checked, run

DAD = "Константина Васильевича Мельникова"
KID1 = "Полина Константиновна Мельникова"
KID2 = "Леонид Константинович Мельников"
LIST = f"Дети {DAD}: {KID1}, {KID2}."
NUMBERED = f"У {DAD} было двое детей: {KID1} и {KID2}."
ADULT1 = "Андрей Ильич Котов"
ADULT2 = "Лидия Павловна Котова"
CHILD1 = "Ирина Андреевна Котова"
CHILD2 = "Лев Андреевич Котов"
JOINT = f"{ADULT1} и {ADULT2} были родителями двух детей: {CHILD1} и {CHILD2}."


@pytest.mark.parametrize("text", [LIST, NUMBERED])
def test_named_single_parent_list_needs_explicit_proposal_and_review(tmp_path, text):
    rows = [("parent", DAD, child, text) for child in (KID1, KID2)]
    result, calls = run(tmp_path, text, rows, primary_vote="uncertain")
    checked(result, [("parent", child, DAD) for child in (KID1, KID2)])
    assert len(calls) == 2  # discovery, independent Reviewer
    assert len(result.reviews[0].semantic_window.v4_relation_reviews) == 2
    assert all(f.source_refs[0].quote == text for f in result.facts)


def test_group_scope_does_not_invent_unproposed_edges(tmp_path):
    result, calls = run(tmp_path, LIST, [("parent", DAD, KID1, LIST)], primary_vote="uncertain")
    checked(result, [("parent", KID1, DAD)])
    assert len(calls) == 2
    assert len(result.reviews[0].semantic_window.v4_relation_reviews) == 1


def test_joint_explicit_parent_list_does_not_infer_spouse(tmp_path):
    rows = [
        ("parent", adult, child, JOINT) for adult in (ADULT1, ADULT2) for child in (CHILD1, CHILD2)
    ]
    result, calls = run(tmp_path, JOINT, rows, primary_vote="uncertain")
    checked(result, [(k, b, a) for k, a, b, _ in rows])
    assert len(calls) == 2
    assert len(result.reviews[0].semantic_window.v4_relation_reviews) == 4


@pytest.mark.parametrize(
    "kind,a,b",
    [
        ("parent", KID1, DAD),
        ("parent", KID1, KID2),
        ("spouse", DAD, KID1),
        ("biological_parent", DAD, KID1),
        ("adoptive_parent", DAD, KID1),
    ],
)
def test_role_group_does_not_authorize_wrong_direction_or_type(tmp_path, kind, a, b):
    result, _ = run(tmp_path, LIST, [(kind, a, b, LIST)], primary_vote="uncertain")
    checked(result, [])


@pytest.mark.parametrize(
    "text",
    [
        f"Дети {DAD}: {KID1}, свидетель {KID2}.",
        f"Дети {DAD}: {KID1}, {KID2}?",
        f"Дети {DAD}: {KID1}, {KID2} — сведения неверны.",
        f"У {DAD} было трое детей: {KID1} и {KID2}.",
        f"Дети {DAD}: {KID1}, {KID1}.",
        f"Дети {DAD}: {KID1}, {KID2}, но не установлено родство.",
    ],
)
def test_ambiguous_malformed_or_negated_group_remains_closed(tmp_path, text):
    result, _ = run(tmp_path, text, [("parent", DAD, KID1, text)], primary_vote="uncertain")
    checked(result, [])


def test_clipped_group_never_hides_another_participant(tmp_path):
    clipped = f"Дети {DAD}: {KID1}"
    result, _ = run(tmp_path, LIST, [("parent", DAD, KID1, clipped)], primary_vote="uncertain")
    checked(result, [])


def test_joint_group_spouse_needs_its_own_event(tmp_path):
    result, _ = run(tmp_path, JOINT, [("spouse", ADULT1, ADULT2, JOINT)], primary_vote="uncertain")
    checked(result, [])


def test_reviewer_denial_still_removes_group_proposal(tmp_path):
    result, calls = run(
        tmp_path,
        LIST,
        [("parent", DAD, KID1, LIST)],
        primary_vote="uncertain",
        review_vote="rejected",
    )
    checked(result, [])
    assert len(calls) == 2


def test_group_without_primary_proposal_or_reviewer_publishes_nothing(tmp_path):
    a = tmp_path / "no-primary"
    a.mkdir()
    result, calls = run(a, LIST)
    checked(result, [])
    assert len(calls) == 1
    b = tmp_path / "no-reviewer"
    b.mkdir()
    result, calls = run(b, LIST, [("parent", DAD, KID1, LIST)], review=0)
    checked(result, [])
    assert len(calls) == 1


def test_repeated_named_groups_cannot_bind_across_clauses(tmp_path):
    text = LIST + " " + JOINT
    result, _ = run(tmp_path, text, [("parent", DAD, CHILD1, text)], primary_vote="uncertain")
    checked(result, [])


def test_later_source_denial_removes_group_parent_proposal(tmp_path):
    text = LIST + " Документ подтверждает отсутствие отцовства."
    result, _ = run(tmp_path, text, [("parent", DAD, KID1, LIST)], primary_vote="uncertain")
    checked(result, [])


def test_unrelated_negative_clause_does_not_deny_explicit_group_parent(tmp_path):
    text = LIST + " Константин Васильевич Мельников не служил в армии."
    result, _ = run(tmp_path, text, [("parent", DAD, KID1, LIST)], primary_vote="uncertain")
    checked(result, [("parent", KID1, DAD)])


@pytest.mark.parametrize(
    "text",
    [
        f"Биологические дети {DAD}: {KID1}, {KID2}.",
        f"Приемные дети {DAD}: {KID1}, {KID2}.",
        f"Усыновленные дети {DAD}: {KID1}, {KID2}.",
        f"Дети {DAD}: {KID1}, дети {KID2}: {CHILD1}.",
        f"Дети {DAD}: {KID1} (сын {CHILD1}), {KID2}.",
        f"Дети {DAD}: {KID1} и его сын {KID2}.",
        f"Дети {DAD}: Константин Васильевич Мельников, {KID1}.",
    ],
)
def test_qualified_nested_or_morphologically_ambiguous_group_never_becomes_generic_parent(
    tmp_path, text
):
    result, _ = run(tmp_path, text, [("parent", DAD, KID1, text)], primary_vote="uncertain")
    checked(result, [])


def test_short_shared_names_do_not_authorize_group_partition(tmp_path):
    text = "Дети Константина: Полина и Леонид."
    result, _ = run(
        tmp_path, text, [("parent", "Константина", "Полина", text)], primary_vote="uncertain"
    )
    checked(result, [])

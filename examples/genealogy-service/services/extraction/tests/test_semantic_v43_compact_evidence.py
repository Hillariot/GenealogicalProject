"""Invented source statements and scripted packets; no model quality claims."""

import json

import pytest
from test_semantic_v43 import checked, run

PARENT = "Александр Яковлевич Белов"
CHILD = "Вадим Александрович Белов"
SENTENCE = f"Первым из сыновей Александра Яковлевича Белова в книге назван {CHILD}."
MULTI = f"{PARENT}. Его первым сыном в книге записан {CHILD}."


@pytest.mark.parametrize("q", ["S1:S2", "S01:S02"])
def test_explicit_passage_range_keeps_both_source_occurrences(tmp_path, q):
    expected = [("parent", CHILD, PARENT)]
    exact_dir = tmp_path / "exact"
    exact_dir.mkdir()
    original, original_calls = run(
        exact_dir, MULTI, [("parent", PARENT, CHILD, MULTI)], primary_vote="uncertain"
    )
    checked(original, expected)
    ranged_dir = tmp_path / "range"
    ranged_dir.mkdir()
    ranged, calls = run(ranged_dir, MULTI, [("parent", PARENT, CHILD, q)], primary_vote="uncertain")
    checked(ranged, expected)
    assert ranged.facts == original.facts
    assert len(calls) == len(original_calls) == 2
    assert ranged.diagnostics.semantic_stages["semantic_43"]["passage_reference"] == 1
    assert len(ranged.reviews[0].semantic_window.v4_relation_reviews) == 1
    assert ranged.facts[0].source_refs[0].quote == MULTI


@pytest.mark.parametrize("a,b", [("p1", "P0002"), (" P01 ", "p02")])
def test_syntactic_person_id_aliases_do_not_guess_an_identity(tmp_path, a, b):
    result, calls = run(tmp_path, SENTENCE, [("parent", a, b, "S1")], primary_vote="uncertain")
    checked(result, [("parent", CHILD, "Александра Яковлевича Белова")])
    assert len(calls) == 2
    assert result.diagnostics.semantic_stages["semantic_43"]["normalized_mention"] == 2


@pytest.mark.parametrize(
    "a,b,q",
    [
        ("P01", "P02", "S2:S1"),  # reverse range
        ("P01", "P02", "S1:S99"),  # nonexistent range
        ("P01", "P02", "S2"),  # excludes the parent occurrence
        ("1", "P02", "S1:S2"),  # bare positional ID forbidden
        (PARENT.upper(), "P02", "S1:S2"),  # no name guessing
        (" " + PARENT + " ", "P02", "S1:S2"),  # even exact name spelling is not an ID
        ("P99", "P02", "S1:S2"),  # unknown occurrence
        ("P02", "P01", "S1:S2"),  # reverse relation
    ],
)
def test_invalid_address_or_range_cannot_authorize_relation(tmp_path, a, b, q):
    result, _ = run(tmp_path, MULTI, [("parent", a, b, q)], primary_vote="uncertain")
    checked(result, [])


def test_compact_reference_still_requires_independent_review(tmp_path):
    result, calls = run(
        tmp_path,
        MULTI,
        [("parent", PARENT, CHILD, "S1:S2")],
        primary_vote="uncertain",
        review_vote="rejected",
    )
    checked(result, [])
    assert len(calls) == 2


@pytest.mark.parametrize("q", [MULTI, "S1:S2"])
def test_explicit_possessive_role_vetoes_reverse_direction_before_review(tmp_path, q):
    result, calls = run(tmp_path, MULTI, [("parent", "P02", "P01", q)], primary_vote="uncertain")
    checked(result, [])
    assert len(calls) == 1


def test_inflected_possessive_parent_role_has_opposite_direction(tmp_path):
    text = f"{CHILD}. Его отцом в книге назван {PARENT}."
    result, calls = run(
        tmp_path, text, [("parent", PARENT, CHILD, "S1:S2")], primary_vote="uncertain"
    )
    checked(result, [("parent", CHILD, PARENT)])
    assert len(calls) == 2


def test_range_cannot_skip_a_third_named_participant(tmp_path):
    third = "Георгий Данилович Соловьев"
    text = f"{PARENT}. {third} приехал. Его первым сыном в книге записан {CHILD}."
    result, _ = run(tmp_path, text, [("parent", PARENT, CHILD, "S1:S3")], primary_vote="uncertain")
    checked(result, [])


def test_addressed_repeated_quote_remains_ambiguous(tmp_path):
    text = SENTENCE + " " + SENTENCE
    result, _ = run(tmp_path, text, [("parent", "P01", "P02", "S1")], primary_vote="uncertain")
    checked(result, [])


def test_compact_reference_reduces_scripted_response_bytes_not_measured_model_tokens():
    row = dict(k="parent", a="P01", b="P02", v=None, q=MULTI)
    literal = json.dumps(row, ensure_ascii=False).encode("utf-8")
    short = json.dumps(dict(row, q="S1:S2"), ensure_ascii=False).encode("utf-8")
    assert len(short) < len(literal)

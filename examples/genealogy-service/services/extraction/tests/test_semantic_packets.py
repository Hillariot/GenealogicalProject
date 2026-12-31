"""Independent fixed transcripts through the HTTP adapter and production scheduler."""

import pytest
from genealogy_extraction.semantic import rebuild
from genealogy_extraction.semantic_resume import ContinueSemantic
from test_semantic import completion
from test_semantic_coverage import published
from test_semantic_v42 import exercise, packet, stats

X = "Зоя Олеговна Рябова"
Y = "Олег Фомич Рябов"
Z = "Людмила Романовна Белова"
LABELS = f"Ребёнок: {X}. Биологический отец: {Y}. Биологическая мать: {Z}."
UNION = f"{Y} и {Z} поженились 12 июня 1928 года."
LINK = f"{Y} был назван отцом Зои Олеговны Рябовой."
PAIR = (Y, Z)
CASES = [
    (LABELS, {}, [("biological_parent", X, a) for a in PAIR]),
    (
        f"Ребёнок: {X}. Приёмный отец: {Y}. Приёмная мать: {Z}.",
        {},
        [("adoptive_parent", X, a) for a in PAIR],
    ),
    (
        f"Родители Зои Олеговны Рябовой — {Y} и {Z}.",
        {},
        [("parent", "Зои Олеговны Рябовой", a) for a in PAIR],
    ),
    (
        f"Муж: {Y}. Жена: {Z}. Брак расторгнут в 1949 году.",
        {},
        [("spouse", Z, Y), ("divorce", Z, Y), ("divorce_date", "1949")],
    ),
    (f"{Z} после замужества стала носить фамилию Рябова.", {}, [("married_surname", "Рябова")]),
    (
        LINK,
        {"additional_facts": [dict(k="parent", a=" p001 ", b="p2", v=None, q=LINK)]},
        [("parent", "Зои Олеговны Рябовой", Y)],
    ),
]


def send(tmp_path, text, *replies, **kwargs):
    calls = []
    responses = iter(replies)

    def answer(host, body):
        calls.append(body)
        return completion(next(responses))

    return exercise(tmp_path, text, answer, **kwargs), calls


@pytest.mark.parametrize("text,initial,expected", CASES)
def test_new_source_proposals(tmp_path, text, initial, expected):
    result, calls = send(
        tmp_path, text, initial, {"confirmed": ["A1", "A2", "A3"][: len(expected)]}
    )
    assert sorted(published(result)) == sorted(expected)
    assert len(calls) == 2
    assert stats(result)["reviewer_accepted"] == len(expected)
    assert all(
        d["reason"] == "reviewer_confirmed"
        for d in result.diagnostics.semantic_decisions
        if "subject" in d
    )
    assert set(rebuild(result.request, [r.semantic_window for r in result.reviews])[1]) == {
        f.id for f in result.facts
    }
    assert all(f.source_refs[0].quote in text for f in result.facts)


def test_request_schema_and_decision_mapping(tmp_path):
    result, calls = send(
        tmp_path, UNION, dict(confirmed=[" f01 "], uncertain=["F2"]), dict(confirmed=["F002"])
    )
    assert len(result.facts) == 2 and stats(result)["normalized_vote"] == 2
    assert {d["reason"] for d in result.diagnostics.semantic_decisions} == {
        "primary_confirmed",
        "reviewer_confirmed",
    }
    for body, keys in zip(calls, [["F1", "F2"], ["F2"]], strict=True):
        data = packet(body)
        schema = body["response_format"]["schema"]["properties"]
        for decision in ("confirmed", "rejected", "uncertain"):
            assert schema[decision]["items"]["enum"] == keys
        for fid, (_kind, a, b, _v, s, e) in data["candidates"].items():
            assert data["quotes"][data["evidence"][fid]["quote"]] == data["text"][s:e]
            assert data["evidence"][fid]["participants"] == {a: Y, b: Z}
    fields = calls[0]["response_format"]["schema"]["properties"]["additional_facts"]["items"][
        "properties"
    ]
    assert fields["a"]["enum"] == fields["b"]["anyOf"][0]["enum"] == ["P01", "P02"]
    assert "additional_facts" not in calls[1]["response_format"]["schema"]["properties"]


def test_resume_narrow_review_keeps_answered_siblings(tmp_path):
    calls = []
    replies = iter([{}, {"confirmed": ["A1"], "uncertain": ["A2"]}, {"confirmed": ["A2"]}])

    def answer(_, body):
        calls.append(list(packet(body)["candidates"]))
        return completion(next(replies))

    with pytest.raises(ContinueSemantic):
        exercise(tmp_path, LABELS, answer, review=1)
    result = exercise(tmp_path, LABELS, answer, review=1)
    assert calls == [[], ["A1", "A2"], ["A2"]]
    assert stats(result)["focused_review"] == 1 and len(result.facts) == 2
    assert exercise(tmp_path, LABELS, answer, review=1).facts == result.facts


def test_wrong_namespace_and_nonresponse_are_not_confirmation(tmp_path):
    result, calls = send(tmp_path, LABELS, {}, {"confirmed": ["A1", "P02"]}, {"uncertain": ["A2"]})
    assert len(calls) == 3
    assert list(published(result)) == [("biological_parent", X, Y)]
    assert stats(result)["invalid_address"] == 1
    assert result.reviews[0].status == "completed"
    coverage = result.diagnostics.semantic_stages["coverage"]
    assert coverage["completed_windows"] == coverage["unresolved_windows"] == 1
    assert coverage["verified_chars"] == coverage["verified_windows"] == 0


@pytest.mark.parametrize(
    "text",
    [
        f"Ребёнок: {X}. Биологический отец: {Y}. Отец: {Z}.",
        f"Возможно, родители Зои Олеговны Рябовой — {Y} и {Z}.",
        f"{Z} после замужества собиралась носить фамилию Рябова.",
        f"Родители {X} — {Y} и {Z}.",
    ],
)
def test_no_invention(tmp_path, text):
    result, _ = send(tmp_path, text, {}, {"confirmed": ["A1", "A2"]})
    assert not result.facts
    assert stats(result)["cue_without_candidate"] == 1


def test_failure_categories(tmp_path):
    result, _ = send(
        tmp_path,
        LINK,
        {
            "additional_facts": [
                {},
                ["parent", "P20", "P02", None, LINK],
                ["parent", "P02", "P01", None, LINK],
                ["parent", "P01", "P02", None, "invented"],
            ]
        },
    )
    assert not result.facts
    values = stats(result)
    assert (
        values["invalid_address"]
        == values["unsupported"]
        == values["invalid_quote"]
        == values["format_failure"]
        == 1
    )
    assert values["generation_failure"] == 0


def test_duplicate_alias_cannot_override_rejection(tmp_path):
    result, _ = send(tmp_path, LABELS, {}, {"confirmed": ["a001"], "rejected": ["A1", "A2"]})
    assert not result.facts
    assert stats(result)["conflicting_votes"] == 1


def test_technical_source_recovery_has_distinct_label(tmp_path):
    source = "Зоя Олеговна Рябова родилась 4 апреля 1930 года."
    result, _ = send(tmp_path, source, {}, {})
    assert stats(result)["fallback_accepted"] == 1
    assert [
        (d["decision"], d["reason"])
        for d in result.diagnostics.semantic_decisions
        if "subject" in d
    ] == [("recovered", "explicit_source_event")]


def test_no_fabricated_votes_when_catalog_empty(tmp_path):
    result, calls = send(tmp_path, LABELS, {}, {"rejected": ["A1", "A2"]})
    assert not result.facts
    assert list(calls[0]["response_format"]["schema"]["properties"]) == ["additional_facts"]
    assert packet(calls[1])["quotes"] == {"Q1": LABELS}
    assert stats(result)["additional_rejected"] == 2


def test_failure_of_generation_is_not_a_vote(tmp_path):
    import httpx

    result = exercise(tmp_path, LABELS, lambda *_: httpx.Response(503), durable=False, retries=0)
    assert not result.facts
    assert stats(result)["generation_failure"] > 0
    assert not stats(result).get("reviewer_accepted")

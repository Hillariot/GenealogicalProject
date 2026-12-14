"""Standard Qwen evidence replay with synthetic typed prose; no LLM inference."""

import json

import pytest
from genealogy_extraction.core import identifier
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_matching.adapters import from_extraction
from test_qwen import client, source
from test_qwen_quality import claim, mention

A = "Роман Лесков"
B = "Нина Светлова"
C = "Олег Лесков"
D = "Вера Мирова"
E = "Ирина Лескова"
MARRIAGE = f"{A} и {B} поженились"
BIRTH = f"У {A} и {B} родился сын {C}"
NEXT = f"{C} — отец {E}"
SECOND = f"{A} был женат на {D}"
TEXT = f"{MARRIAGE}. {BIRTH}. {NEXT}. В другой семье {SECOND}."
MENTIONS = [
    mention("a1", A, MARRIAGE),
    mention("b1", B, MARRIAGE),
    mention("a2", A, f"У {A}"),
    mention("b2", B, f"{B} родился"),
    mention("c1", C, f"сын {C}"),
    mention("c2", C, f"{C} — отец"),
    mention("e", E, NEXT),
    mention("other", A, SECOND),
    mention("d", D, SECOND),
]
VALID = [
    claim("a1", "spouse", B, MARRIAGE, "b1"),
    claim("c1", "parent", A, BIRTH, "a2"),
    claim("c1", "parent", B, BIRTH, "b2"),
    claim("e", "father", C, NEXT, "c2"),
    claim("other", "spouse", D, SECOND, "d"),
]
WRONG = [
    claim("c2", "father", E, NEXT, "e"),  # backwards
    claim("a1", "spouse", D, SECOND, "d"),  # wrong namesake
    claim("e", "mother", C, NEXT, "c2"),  # wrong role
    claim("e", "father", C, f"отец {E}", "c2"),  # target absent
    claim("c1", "father", A, BIRTH, "a2"),  # parents' roles not stated
]


def test_standard_prose_projects_five_explicit_edges_and_adapter_uses_source_spans():
    runtime, _ = client({"mentions": MENTIONS, "facts": VALID + WRONG}, review_max_calls=0)
    result = QwenExtractor(runtime).extract(source(TEXT, "other"))
    converted = from_extraction(result)
    spans = {sp.entity_id: sp.start for sp in result.spans}
    edges = {
        (fact.predicate, spans[fact.subject_id], spans[fact.related_mention_id])
        for fact in converted.facts
        if fact.related_mention_id
    }
    assert edges == {
        ("spouse", TEXT.index(MARRIAGE), TEXT.index(B)),
        ("parent", TEXT.index(C), TEXT.index(A, TEXT.index(BIRTH))),
        ("parent", TEXT.index(C), TEXT.index(B, TEXT.index(BIRTH))),
        ("father", TEXT.index(E), TEXT.index(NEXT)),
        ("spouse", TEXT.index(SECOND), TEXT.index(D)),
    }
    assert len({m.id for m in result.mentions if m.original_text == A}) == 3
    assert all(m.person_id is None for m in result.mentions)


def test_reviewer_supplies_fact_by_verified_occurrence_id_without_redeclaring_people():
    text = f"{MARRIAGE}. В другой семье {SECOND}."
    request = source(text, "other")
    subject = identifier(request, "person", 0, len(A))
    target_at = text.index(B)
    target = identifier(request, "person", target_at, target_at + len(B))
    seen = []

    def reply(body):
        user_text = body["messages"][1]["content"].removesuffix("/no_think").strip()
        payload = json.loads(user_text)
        if "verified_mention_anchors" in payload:
            seen.extend(payload["verified_mention_anchors"])
            return {"mentions": [], "facts": [claim(subject, "spouse", B, MARRIAGE, target)]}
        return {
            "mentions": [MENTIONS[i] for i in (0, 1, 7, 8)],
            "facts": [claim("bad-id", "spouse", B, MARRIAGE, "b1")],
        }

    runtime, _ = client(reply, review_max_calls=1)
    result = QwenExtractor(runtime).extract(request)
    assert subject in {x["id"] for x in seen}
    (actual,) = result.facts
    assert actual.subject_id == subject and target in actual.depends_on_ids
    assert result.diagnostics.accepted_changes == 1
    assert result.reviews[0].termination_reason == "completed"


@pytest.mark.parametrize(
    ("text", "predicate", "subject", "target"),
    [
        (f"{A} и {B} не поженились.", "spouse", A, B),
        (f"Предположительно {A} и {B} поженились.", "spouse", A, B),
        (f"{A} — отец {C}?", "father", C, A),
        (f"У {A} родился сын {C}?", "parent", C, A),
        (f"{A} и {B} поженились с другими.", "spouse", A, B),
        (f"{A} — приёмный отец {C}.", "father", C, A),
        (f"{A} и {B} жили рядом.", "spouse", A, B),
    ],
)
def test_standard_does_not_infer_relations(text, predicate, subject, target):
    runtime, _ = client(
        {
            "mentions": [mention("s", subject), mention("t", target)],
            "facts": [claim("s", predicate, target, text, "t")],
        },
        review_max_calls=0,
    )
    assert not QwenExtractor(runtime).extract(source(text, "other")).facts


def test_unclassified_historical_paste_uses_bounded_reviewer_and_preserves_flags():
    text = f"Семейная хроника\n{NEXT}."
    runtime, _ = client(
        {
            "mentions": [mention("c", C), mention("e", E)],
            "facts": [claim("e", "father", C, NEXT, "c")],
        },
        review_max_calls=2,
    )
    result = QwenExtractor(runtime).extract(source(text, "metric_book"))
    (fact,) = result.facts
    (record,) = result.records
    assert "no_reliable_record_boundary" in record.issues and record.uncertain
    assert fact.status == "proposed"
    (bound,) = from_extraction(result).facts
    assert bound.related_mention_id in record.mention_ids
    assert bound.related_mention_id != bound.subject_id


def test_prose_adapter_never_rebinds_a_forged_target_with_same_name():
    runtime, _ = client({"mentions": MENTIONS, "facts": [VALID[-1]]}, review_max_calls=0)
    result = QwenExtractor(runtime).extract(source(TEXT, "other"))
    data = result.model_dump()
    first, *_, other = [m.id for m in result.mentions if m.original_text == A]
    assert data["facts"][0]["subject_id"] == other
    data["facts"][0]["subject_id"] = first
    data["facts"][0]["depends_on_ids"] = [
        first if dep == other else dep for dep in data["facts"][0]["depends_on_ids"]
    ]
    dataset = from_extraction(data)
    assert dataset.facts[0].related_mention_id is None

"""Fixed-response comparisons for name history and selective Hybrid fallback."""

import pytest
from genealogy_extraction.hybrid.hybrid_adaptive import AdaptiveHybridExtractor
from genealogy_extraction.hybrid.hybrid_v3 import HybridV3Extractor
from genealogy_extraction.qwen_extraction import QwenExtractor
from test_qwen import client, source
from test_qwen_quality import claim, mention

PERSON = "Анна Петровна Воронова"


@pytest.mark.parametrize("extractor_class", [QwenExtractor, AdaptiveHybridExtractor])
def test_explicit_surnames_are_source_facts_not_spouse_inferences(extractor_class):
    maiden = f"До замужества {PERSON} носила фамилию Соколова"
    married = f"{PERSON} после брака носила фамилию Воронова"
    unsupported = f"{PERSON} вышла замуж за Ивана Крылова"
    reply = {
        "mentions": [
            mention("a", PERSON, maiden),
            mention("b", PERSON, married),
            mention("c", PERSON, unsupported),
        ],
        "facts": [
            claim("a", "maiden_surname", "Соколова", maiden),
            claim("b", "married_surname", "Воронова", married),
            claim("c", "married_surname", "Крылова", unsupported),
            claim("a", "married_surname", "Соколова", maiden),
            claim("b", "married_surname", "Воронова", "после брака носила фамилию Воронова"),
        ],
    }
    run, _ = client(reply, review_max_calls=0)
    result = extractor_class(run).extract(source(f"{maiden}. {married}. {unsupported}.", "other"))
    assert {(f.predicate, f.value.original) for f in result.facts} == {
        ("maiden_surname", "Соколова"),
        ("married_surname", "Воронова"),
    }
    assert {f.source_refs[0].quote for f in result.facts} == {maiden, married}
    assert len({m.id for m in result.mentions}) == 3


def test_hybrid_retries_only_empty_named_record_with_same_fixed_single_replies():
    named = f"На собрании выступала {PERSON}."
    neutral = "В районе начались полевые работы."
    req = source(f"{named}\n\n{neutral}", "newspaper")

    def reply(body):
        import json

        payload = json.loads(body["messages"][1]["content"].removesuffix("/no_think").strip())
        if "records" in payload:
            return {
                "records": [
                    {"record_id": rec["record_id"], "mentions": [], "facts": []}
                    for rec in payload["records"]
                ]
            }
        return {
            "mentions": [mention("a", PERSON)]
            if any(PERSON in x for x in payload["segments"])
            else [],
            "facts": [],
        }

    results = []
    calls = []
    for cls in (QwenExtractor, HybridV3Extractor):
        run, trace = client(reply, review_max_calls=0)
        results.append(cls(run).extract(req))
        calls.append(sum(route.endswith("/chat/completions") for route, _ in trace))
    assert [len(r.mentions) for r in results] == [1, 1]
    assert results[0].mentions == results[1].mentions
    assert "batch_rejected_units=1" in " ".join(results[1].limitations)
    assert calls == [2, 2]

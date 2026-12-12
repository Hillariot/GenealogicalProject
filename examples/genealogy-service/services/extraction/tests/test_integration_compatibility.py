from copy import deepcopy

from genealogy_extraction.compatibility import semantic_result
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.qwen_extraction import QwenExtractor
from test_qwen import client, source


def test_telemetry_does_not_change_semantic_identity():
    a = {
        "facts": [],
        "reviews": [{"findings": [], "cache_hit": False, "termination_reason": "completed"}],
        "diagnostics": {"generation_seconds": 1},
        "limitations": ["source", "Reviewer calls: 1"],
    }
    b = deepcopy(a)
    b["reviews"][0].update(cache_hit=True, termination_reason="cache_hit")
    b["diagnostics"]["generation_seconds"] = 2
    b["limitations"][-1] = "Reviewer calls: 0"
    assert semantic_result(a) == semantic_result(b)
    b["facts"].append({"value": "different"})
    assert semantic_result(a) != semantic_result(b)


def test_old_artifact_and_explicit_new_version_roundtrip():
    request = source("текст")
    import hashlib

    old = ExtractionResult(
        request=request,
        text_sha256=hashlib.sha256(request.text.encode()).hexdigest(),
        mentions=[],
        facts=[],
        spans=[],
        limitations=[],
    )
    assert old.schema_version == "1.0"
    assert ExtractionResult.model_validate_json(old.model_dump_json()) == old
    runtime, _ = client({"mentions": [], "facts": []})
    new = QwenExtractor(runtime).extract(request)
    assert new.schema_version == "1.1"
    assert ExtractionResult.model_validate_json(new.model_dump_json()) == new


def test_hybrid_parent_budget_avoids_extra_preflight_after_limit():
    from genealogy_extraction.hybrid.hybrid_extractor import HybridQwenExtractor
    from genealogy_extraction.review_runtime import ReviewBudget
    from test_qwen import prompts

    output = {
        "mentions": [
            {"id": "m", "name": "Иван Петрович Сидоров", "quote": "Иван Петрович Сидоров"}
        ],
        "facts": [],
    }
    runtime, calls = client(output, retries=0)
    extractor = HybridQwenExtractor(runtime)
    budget = ReviewBudget(1)
    extractor.review_budget = budget
    for page in (1, 2):
        result = extractor.extract(source("Иван Петрович Сидоров родился 1860 года", page=page))
        assert result.mentions
    assert budget.used == 1
    assert len(prompts(calls)) == 3 and len(calls) == 9
    assert result.reviews[0].termination_reason == "budget_exhausted"


def test_hybrid_outage_opens_shared_document_review_circuit():
    import httpx
    from genealogy_extraction.hybrid.hybrid_extractor import HybridQwenExtractor
    from genealogy_extraction.review_runtime import ReviewBudget
    from test_qwen import prompts

    def reply(body):
        if "Дополнительная независимая проверка" in body["messages"][0]["content"]:
            return httpx.Response(503)
        return {
            "mentions": [
                {"id": "m", "name": "Иван Петрович Сидоров", "quote": "Иван Петрович Сидоров"}
            ],
            "facts": [],
        }

    runtime, calls = client(reply, retries=0)
    extractor = HybridQwenExtractor(runtime)
    budget = ReviewBudget(8)
    extractor.review_budget = budget
    for page in (1, 2):
        result = extractor.extract(source("Иван Петрович Сидоров родился 1860 года", page=page))
        assert result.mentions
    assert budget.unavailable and budget.used == 1
    assert len(prompts(calls)) == 3 and len(calls) == 9
    assert result.reviews[0].termination_reason == "provider_circuit_open"

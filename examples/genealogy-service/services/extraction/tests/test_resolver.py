"""Resolver and request-control regressions on the existing offline Qwen fixtures."""

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.qwen import QwenSettings
from genealogy_extraction.qwen_extraction import ExtractedRecord, QwenExtractor, project
from genealogy_extraction.resolver import resolve_review
from genealogy_extraction.review_runtime import ReviewBudget
from genealogy_extraction.segmentation import RecordUnit
from pydantic import ValidationError
from test_qwen import client, prompt_input, prompts, source
from test_qwen_quality import claim, mention

NAME = "Иван Петрович Сидоров"


def reviewing(body):
    return "Дополнительная независимая проверка" in body["messages"][0]["content"]


def birth(text=None, *, confidence=None):
    text = text or NAME + " родился 1860"
    person = mention("p", NAME)
    if confidence is not None:
        person["confidence"] = confidence
    return {"mentions": [person], "facts": [claim("p", "birth_date", "1860", text)]}


def pair(text, initial, reviewed, **settings):
    runtime, calls = client(lambda b: reviewed if reviewing(b) else initial, **settings)
    return QwenExtractor(runtime).extract(source(text, "other")), calls


def test_initial_source_fact_survives_an_empty_reviewer_and_confidence_is_not_upgraded():
    initial = birth(confidence=0.2)
    result, calls = pair(NAME + " родился 1860", initial, {"mentions": [], "facts": []})
    assert len(prompts(calls)) == 2 and result.facts[0].value.value == "1860"
    assert result.mentions[0].confidence == 0.2
    assert result.facts[0].status == "proposed"
    assert result.diagnostics.accepted_changes == 0
    assert any(f.assessment == "doubtful" for f in result.reviews[0].findings)


@pytest.mark.parametrize(
    "bad",
    [
        "not JSON",
        {"mentions": [], "facts": [], "extra": True},
        httpx.Response(503),
        httpx.Response(400),
    ],
)
def test_bad_additional_stage_keeps_all_initial_evidence(bad):
    result, calls = pair(NAME + " родился 1860", birth(confidence=0.2), bad, retries=3)
    assert len(prompts(calls)) == 2  # Additional retries default to zero, independently of primary.
    assert len(result.mentions) == len(result.facts) == 1
    assert result.facts[0].value.original == "1860"
    assert result.diagnostics.review_calls == 1
    assert result.reviews[0].termination_reason in {"invalid_output", "provider_unavailable"}


def test_valid_items_from_a_partial_reviewer_are_accepted_but_a_fabricated_date_is_not():
    text = NAME + " родился 1860; Дата смерти: 1900"
    initial = {"mentions": [mention("p", NAME)], "facts": []}
    reviewed = {
        **initial,
        "facts": [
            claim("p", "birth_date", "1860", NAME + " родился 1860"),
            claim("p", "birth_date", "1999", text),
        ],
    }
    result, _ = pair(text, initial, reviewed)
    assert [f.value.value for f in result.facts] == ["1860"]
    assert result.reviews[0].status == "partial"
    assert result.diagnostics.accepted_changes == result.diagnostics.rejected_changes == 1


def test_alternative_dates_retain_both_source_quotes_and_stable_initial_ids():
    text = f"Запись №1. Рождение\nРодившийся: {NAME}\nДата рождения: 1860\nДата рождения: 1862"
    people = [mention("p", NAME)]
    a = {"mentions": people, "facts": [claim("p", "birth_date", "1860", "Дата рождения: 1860")]}
    b = {"mentions": people, "facts": [claim("p", "birth_date", "1862", "Дата рождения: 1862")]}
    runtime, calls = client(lambda body: b if reviewing(body) else a)
    result = QwenExtractor(runtime).extract(source(text))
    assert len(prompts(calls)) == 2 and {f.value.value for f in result.facts} == {"1860", "1862"}
    left, right = result.facts
    assert left.contradicts_ids == [right.id] and right.contradicts_ids == [left.id]
    assert "1860" in left.source_refs[0].quote and "1862" in right.source_refs[0].quote
    assert left.id not in result.reviews[0].accepted_ids
    assert all(f.status == "proposed" for f in result.facts)


def test_resolver_rechecks_tampered_proposals_and_does_not_mutate_primary():
    text = NAME + " родился 1860"
    request, unit = source(text, "other"), RecordUnit([(0, len(text))])
    initial = project(request, unit, ExtractedRecord.model_validate(birth(confidence=0.2)))
    original = copy.deepcopy(initial)
    reviewed = copy.deepcopy(initial)
    next(iter(reviewed.facts.values()))[0].value.value = "1999"
    next(iter(reviewed.facts.values()))[0].value.original = "1999"
    resolution = resolve_review(request, unit, initial, reviewed)
    assert initial == original
    assert len(resolution.projection.facts) == 1 and resolution.rejected_ids
    assert next(iter(resolution.projection.facts.values()))[0].value.value == "1860"


def test_repeated_facts_and_inverse_relations_do_not_create_duplicates():
    text = "Пётръ сынъ Иванъ"
    people = [mention("c", "Пётръ"), mention("p", "Иванъ")]
    a = {"mentions": people, "facts": [claim("c", "parent", "Иванъ", text, "p")]}
    b = {"mentions": people, "facts": [claim("p", "child", "Пётръ", text, "c")]}
    request, unit = source(text, "other"), RecordUnit([(0, len(text))])
    first, second = [project(request, unit, ExtractedRecord.model_validate(x)) for x in (a, b)]
    result = resolve_review(request, unit, first, second)
    assert len(result.projection.mentions) == 2 and len(result.projection.facts) == 1
    assert result.reasons["duplicate_fact"] == 1 and not result.accepted_ids


def test_partial_and_full_names_at_same_occurrence_are_not_two_people():
    text = NAME
    result, _ = pair(
        text,
        {"mentions": [mention("p", "Иван")], "facts": []},
        {"mentions": [mention("q", NAME)], "facts": []},
    )
    assert len(result.mentions) == 1 and result.mentions[0].original_text == "Иван"
    assert result.reviews[0].resolution_reasons["name_change_requires_researcher"] == 1
    assert result.reviews[0].rejected_ids


def test_same_name_in_two_distinct_occurrences_is_preserved_separately():
    a, b = "Свидетель: " + NAME, "Поручитель: " + NAME
    text = a + "; " + b
    initial = {"mentions": [mention("a", NAME, a)], "facts": []}
    reviewed = {"mentions": [*initial["mentions"], mention("b", NAME, b)], "facts": []}
    result, _ = pair(text, initial, reviewed)
    assert len(result.mentions) == len({m.id for m in result.mentions}) == 2
    assert all(m.person_id is None for m in result.mentions)


def test_priority_spends_the_last_call_on_a_later_chronological_conflict():
    low = f"Запись №1. Рождение\nРодившийся: {NAME}\nДата рождения: 1860"
    high_name = "Пётр Иванович Козлов"
    high = f"Запись №2. Смерть\nУмерший: {high_name} родился 1900\nДата смерти: 1890"

    def reply(body):
        (text,) = prompt_input(body)["segments"]
        if text == low:
            return {"mentions": [mention("p", NAME)], "facts": []}
        return {
            "mentions": [mention("p", high_name)],
            "facts": [
                claim("p", "birth_date", "1900", high_name + " родился 1900"),
                claim("p", "death_date", "1890", "Дата смерти: 1890"),
            ],
        }

    runtime, calls = client(reply, review_max_calls=1)
    result = QwenExtractor(runtime).extract(source(low + "\n" + high))
    assert [p["segments"] for p in prompts(calls)] == [[low], [high], [high]]
    assert result.diagnostics.review_calls == 1 and result.diagnostics.selected_records == 2
    assert [r.termination_reason for r in result.reviews] == ["budget_exhausted", "completed"]
    assert result.reviews[1].priority > result.reviews[0].priority


@pytest.mark.parametrize("limit", [0, 1, 2])
def test_physical_completion_budget_includes_transient_retries(limit):
    runtime, calls = client(
        lambda body: httpx.Response(503) if reviewing(body) else birth(confidence=0.2),
        review_max_calls=limit,
        review_retries=1,
    )
    result = QwenExtractor(runtime).extract(source(NAME + " родился 1860", "other"))
    assert len(prompts(calls)) == 1 + limit
    assert result.diagnostics.review_calls == limit
    assert result.facts[0].value.value == "1860"
    assert (
        result.reviews[0].termination_reason
        == {0: "disabled", 1: "budget_exhausted", 2: "provider_unavailable"}[limit]
    )


def test_explicit_shared_budget_can_bound_several_extract_calls():
    runtime, calls = client(birth(confidence=0.2))
    budget = ReviewBudget(1)
    extractor = QwenExtractor(runtime, review_budget=budget)
    a = extractor.extract(source(NAME + " родился 1860", "other", page=1))
    b = extractor.extract(source(NAME + " родился 1860", "other", page=2))
    assert a.diagnostics.review_calls == 1 and b.diagnostics.review_calls == 0
    assert b.reviews[0].termination_reason == "budget_exhausted"
    assert len(prompts(calls)) == 3


def test_unchanged_review_reuses_cache_across_extractors_with_the_same_client():
    runtime, calls = client(birth(confidence=0.2))
    request = source(NAME + " родился 1860", "other")
    a, b = [QwenExtractor(runtime).extract(request) for _ in range(2)]
    assert len(prompts(calls)) == 3  # Primary is still independently run; only review is cached.
    assert b.diagnostics.cache_hits == 1 and b.diagnostics.review_calls == 0
    assert a.mentions == b.mentions and a.facts == b.facts and a.spans == b.spans
    assert b.reviews[0].termination_reason == "cache_hit"


@pytest.mark.parametrize("change", ["text", "version", "page", "source", "model", "initial"])
def test_cache_does_not_cross_changed_input_or_provider_settings(change):
    low_confidence = [0.2]
    runtime, calls = client(lambda _: birth(confidence=low_confidence[0]))
    request = source(NAME + " родился 1860", "other")
    QwenExtractor(runtime).extract(request)
    if change == "text":
        request = request.model_copy(update={"text": request.text + "."})
    elif change == "model":
        runtime.settings = runtime.settings.model_copy(update={"model": "other-model"})
    elif change == "initial":
        low_confidence[0] = 0.1
    else:
        key = {"version": "input_version_id", "page": "page_id", "source": "source_id"}[change]
        request = request.model_copy(update={key: "changed"})
    result = QwenExtractor(runtime).extract(request)
    assert len(prompts(calls)) == 4 and result.diagnostics.cache_hits == 0


def test_expired_or_disabled_cache_does_not_reuse_an_old_review(monkeypatch):
    from genealogy_extraction import review_runtime

    now = [100.0]
    monkeypatch.setattr(review_runtime, "monotonic", lambda: now[0])
    runtime, calls = client(birth(confidence=0.2), review_cache_ttl_seconds=1)
    request = source(NAME + " родился 1860", "other")
    QwenExtractor(runtime).extract(request)
    now[0] += 2
    QwenExtractor(runtime).extract(request)
    assert len(prompts(calls)) == 4
    runtime, calls = client(birth(confidence=0.2), review_cache_entries=0)
    for _ in range(2):
        QwenExtractor(runtime).extract(request)
    assert len(prompts(calls)) == 4 and not runtime.review_cache.entries


def test_concurrent_identical_reviews_share_a_single_completion():
    barrier = Barrier(2)

    def reply(body):
        if not reviewing(body):
            barrier.wait(timeout=5)
        return birth(confidence=0.2)

    runtime, calls = client(reply, parallel_requests=2)
    request = source(NAME + " родился 1860", "other")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: QwenExtractor(runtime).extract(request), range(2)))
    assert len(prompts(calls)) == 3
    assert sum(r.diagnostics.cache_hits for r in results) == 1


def test_provider_usage_is_recorded_without_document_text_in_technical_logs(caplog):
    output = birth(confidence=0.2)

    def reply(body):
        if not reviewing(body):
            return output
        return httpx.Response(
            200,
            json={
                "usage": {"prompt_tokens": 40, "completion_tokens": 20},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(output)}}],
            },
        )

    runtime, _ = client(reply)
    with caplog.at_level("INFO", logger="genealogy_extraction.qwen_extraction"):
        result = QwenExtractor(runtime).extract(source(NAME + " родился 1860", "other"))
    stats = result.diagnostics
    assert (
        stats.prompt_tokens == 40 and stats.completion_tokens == 20 and stats.preflight_tokens == 30
    )
    assert stats.generation_seconds >= 0
    assert NAME not in caplog.text and "1860" not in caplog.text
    assert "calls=1" in caplog.text
    assert ExtractionResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(
    "settings",
    [
        {"review_max_calls": -1},
        {"review_max_calls": 101},
        {"review_retries": 2},
        {"review_cache_entries": -1},
        {"review_cache_ttl_seconds": 0},
    ],
)
def test_review_configuration_limits_are_validated(settings):
    with pytest.raises(ValidationError):
        QwenSettings(**settings)


def test_provider_outage_stops_remaining_additional_calls_without_losing_primary_records():
    a = f"Запись №1. Рождение\nРодившийся: {NAME}\nДата рождения: 1860"
    other = "Николай Петрович Козлов"
    b = f"Запись №2. Рождение\nРодившийся: {other}\nДата рождения: 1870"

    def reply(body):
        if reviewing(body):
            return httpx.Response(503)
        (segment,) = prompt_input(body)["segments"]
        return {"mentions": [mention("p", NAME if segment == a else other)], "facts": []}

    runtime, calls = client(reply)
    result = QwenExtractor(runtime).extract(source(a + "\n" + b))
    assert len(result.mentions) == 2 and len(prompts(calls)) == 3
    assert result.diagnostics.review_calls == 1
    assert result.diagnostics.termination_counts == {
        "provider_unavailable": 1,
        "provider_circuit_open": 1,
    }


def test_invalid_reviewer_output_is_not_cached_as_a_success():
    runtime, calls = client(lambda b: "not JSON" if reviewing(b) else birth(confidence=0.2))
    request = source(NAME + " родился 1860", "other")
    for _ in range(2):
        result = QwenExtractor(runtime).extract(request)
        assert result.reviews[0].status == "partial"
    assert len(prompts(calls)) == 4 and not runtime.review_cache.entries


def test_conflicting_explicit_parent_roles_remain_source_cited_alternatives():
    text = "Запись №1. Рождение\nРодившийся: Пётръ\nРодители: Иванъ"
    people = [mention("c", "Пётръ"), mention("p", "Иванъ")]
    # The source supplies an unspecified parent; speculative father/mother claims
    # must be rejected by the reused proof rather than create two family edges.
    a = {
        "mentions": [{**x, "confidence": 0.2} for x in people],
        "facts": [claim("c", "parent", "Иванъ", "Родители: Иванъ", "p")],
    }
    b = {
        "mentions": people,
        "facts": [
            claim("c", "father", "Иванъ", "Родители: Иванъ", "p"),
            claim("c", "mother", "Иванъ", "Родители: Иванъ", "p"),
        ],
    }
    runtime, _ = client(lambda body: b if reviewing(body) else a)
    result = QwenExtractor(runtime).extract(source(text))
    assert [f.predicate for f in result.facts] == ["parent"]
    assert result.diagnostics.rejected_changes == 2
    assert result.reviews[0].status == "partial"
    assert all(f.status == "proposed" for f in result.facts)


def test_two_source_fathers_are_kept_as_alternatives_without_identity_merging():
    text = "Запись №1. Рождение\nРодившийся: Пётръ\nОтец: Иванъ\nОтец: Павелъ"
    people = [mention("c", "Пётръ"), mention("i", "Иванъ"), mention("p", "Павелъ")]
    initial = {
        "mentions": [{**x, "confidence": 0.2} for x in people],
        "facts": [claim("c", "father", "Иванъ", "Отец: Иванъ", "i")],
    }
    reviewed = {"mentions": people, "facts": [claim("c", "father", "Павелъ", "Отец: Павелъ", "p")]}
    runtime, _ = client(lambda body: reviewed if reviewing(body) else initial)
    result = QwenExtractor(runtime).extract(source(text))
    assert len(result.mentions) == 3 and len(result.facts) == 2
    left, right = result.facts
    assert left.contradicts_ids == [right.id] and right.contradicts_ids == [left.id]
    assert {f.value.original for f in result.facts} == {"Иванъ", "Павелъ"}
    assert all(f.status == "proposed" for f in result.facts)


def test_new_fact_dependencies_are_visible_to_existing_graph_update_and_manual_decision_survives(
    monkeypatch,
):
    from genealogy_matching import names
    from genealogy_matching.adapters import from_extraction
    from genealogy_matching.graph import GraphInput, GraphRelation, build_graph, plan_update
    from genealogy_matching.relationships.models import ProvenanceRef, RelationshipSpec

    monkeypatch.setattr(names, "_personal_forms", lambda *a: ())
    other = "Петр Иванович Сидоров"
    text = NAME + " родился 1860; Свидетель: " + other
    people = [mention("p", NAME), mention("q", other)]
    runtime, _ = client({"mentions": people, "facts": []}, review_max_calls=0)
    primary = QwenExtractor(runtime).extract(source(text, "other"))
    reviewed = {
        "mentions": people,
        "facts": [claim("p", "birth_date", "1860", NAME + " родился 1860")],
    }
    resolved, _ = pair(text, {"mentions": people, "facts": []}, reviewed)
    old, new = from_extraction(primary), from_extraction(resolved)
    version = old.inputs[0]
    ref = ProvenanceRef(
        source_id=version.source_id,
        document_id=version.document_id,
        page_id=version.page_id,
        input_version_id=version.id,
        text_sha256=version.sha256,
        quote=text,
    )
    decision = GraphRelation(
        relation_id="manual-parent",
        revision_id="manual-revision",
        subject_id=old.mentions[0].id,
        object_id=old.mentions[1].id,
        relationship=RelationshipSpec(kind="parent"),
        origin="manual",
        status="confirmed",
        current=True,
        source_refs=(ref,),
    )
    original_decision = decision.model_dump_json()
    snapshot = build_graph(
        GraphInput(datasets=(old,), relations=(decision,), source_revision="before")
    )
    latest = GraphInput(datasets=(new,), relations=(decision,), source_revision="after")
    plan = plan_update(snapshot, latest)
    assert resolved.facts[0].id in plan.changed_ids
    assert "manual-parent" in plan.affected_relation_ids
    assert decision.model_dump_json() == original_decision
    assert snapshot.edges[0].assertions[0].status == "confirmed"
    assert set(resolved.facts[0].depends_on_ids) == {version.id, resolved.mentions[0].id}


def test_a_new_source_literal_with_no_personal_context_is_held_for_researcher():
    text = NAME + " родился 1860; Уездный Суд"
    reviewed = {
        **birth(confidence=0.2),
        "mentions": [mention("p", NAME), mention("court", "Уездный Суд")],
    }
    result, _ = pair(text, birth(confidence=0.2), reviewed)
    assert len(result.mentions) == 1
    assert result.reviews[0].resolution_reasons["suspicious_new_person"] == 1
    assert result.diagnostics.rejected_changes == 1


def test_distant_subject_anchor_does_not_make_an_existing_proven_date_unacceptable():
    filler = "Примечание: " + "служебный текст " * 130
    text = f"Запись №1. Рождение\nРодившийся: {NAME}\n{filler}\nДата рождения: 1860"
    initial = {"mentions": [mention("p", NAME)], "facts": []}
    reviewed = {**initial, "facts": [claim("p", "birth_date", "1860", "Дата рождения: 1860")]}
    runtime, _ = client(lambda b: reviewed if reviewing(b) else initial)
    result = QwenExtractor(runtime).extract(source(text))
    assert len(result.facts) == 1 and len(result.facts[0].source_refs[0].quote) > 1500


def test_cache_eviction_keeps_memory_bounded():
    runtime, calls = client(birth(confidence=0.2), review_cache_entries=1)
    for page in [1, 2, 1]:
        QwenExtractor(runtime).extract(source(NAME + " родился 1860", "other", page=page))
    assert len(prompts(calls)) == 6 and len(runtime.review_cache.entries) == 1


def test_one_shared_budget_is_hard_even_for_concurrent_pages():
    barrier = Barrier(2)

    def reply(body):
        if not reviewing(body):
            barrier.wait(timeout=5)
        return birth(confidence=0.2)

    runtime, calls = client(reply, parallel_requests=2)
    budget = ReviewBudget(1)

    def extract(page):
        return QwenExtractor(runtime, review_budget=budget).extract(
            source(NAME + " родился 1860", "other", page=page)
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(extract, [1, 2]))
    assert len(prompts(calls)) == 3 and budget.used == 1
    assert sum(r.diagnostics.review_calls for r in results) == 1


def test_diagnostic_rejections_count_each_invalid_model_item():
    reviewed = {**birth(), "facts": [{"subject": "p"}, {"predicate": "birth_date"}]}
    result, _ = pair(NAME + " родился 1860", birth(confidence=0.2), reviewed)
    assert result.diagnostics.rejected_changes == 2
    assert result.diagnostics.sent_records == 1 and result.diagnostics.review_calls == 1
    assert result.reviews[0].resolution_reasons["invalid_model_items"] == 2
    assert len(result.facts) == 1

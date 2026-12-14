"""Offline LLM boundary, source verification, and per-occurrence resume regressions."""

import json
import os
from pathlib import Path

import httpx
import pytest
from genealogy_extraction.benchmark import load_cases
from genealogy_extraction.evidence_values import display_name
from genealogy_extraction.hybrid import AdaptiveHybridExtractor
from genealogy_extraction.paired_benchmark import compare, experiment, replay_transport
from genealogy_extraction.qwen import (
    QwenClient,
    QwenContextExceeded,
    QwenInvalidOutput,
    QwenResponseError,
    QwenSettings,
)
from genealogy_extraction.qwen_extraction import ExtractedRecord, QwenExtractor
from genealogy_extraction.raw_responses import ResponseCapture
from test_qwen import client, source
from test_qwen_quality import claim, mention

EXPERIMENT = Path(__file__).parents[1] / "experiment"
EMPTY = {"mentions": [], "facts": []}


def wire(body):
    return json.loads(body["messages"][1]["content"].removesuffix("/no_think").strip())


def test_independent_openai_reviewer_repairs_bad_json_within_budget():
    name = "Артём Андреевич Крылов"
    text = f"{name} родился 1907 года."
    seen = []

    def answer(body):
        seen.append(body)
        if body["model"] == "extract":
            return {"mentions": [mention("a", name)], "facts": []}
        if len(seen) == 2:
            return "{"
        (anchor,) = wire(body)["verified_mention_anchors"]
        return {"mentions": [], "facts": [claim(anchor["id"], "birth_date", "1907", text)]}

    runtime, _ = client(
        answer,
        model="extract",
        review_max_calls=2,
        review_repair_attempts=1,
        reviewer={
            "protocol": "openai",
            "model": "review",
            "context_tokens": 131072,
            "prompt_suffix": "Только проверка",
            "output_token_parameter": "max_completion_tokens",
        },
    )
    result = QwenExtractor(runtime).extract(source(text, "other"))
    assert [b["model"] for b in seen] == ["extract", "review", "review"]
    assert result.diagnostics.review_calls == 2
    assert result.diagnostics.sent_records == 1
    assert result.reviews[0].termination_reason == "completed"
    assert result.facts[0].value.value == "1907"
    assert "Предыдущий ответ" in seen[-1]["messages"][0]["content"]
    assert "Только проверка" in seen[-1]["messages"][0]["content"]
    for body in seen[1:]:
        assert "cache_prompt" not in body and "chat_template_kwargs" not in body
        assert "/no_think" not in body["messages"][1]["content"]
        assert "max_completion_tokens" in body
        fmt = body["response_format"]["json_schema"]
        assert fmt["strict"] and fmt["schema"]["additionalProperties"] is False
        for schema in fmt["schema"]["$defs"].values():
            assert set(schema["required"]) == set(schema["properties"])


def test_tokenizer_and_context_are_bound_to_the_selected_model():
    requests = []

    def server(request):
        requests.append(request.url.path)
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "wrong", "max_model_len": 32},
                        {"id": "local-nemotron", "max_model_len": 65536},
                    ]
                },
            )
        data = json.loads(request.content)
        assert data["model"] == "local-nemotron" and data["add_generation_prompt"]
        return httpx.Response(200, json={"count": 7700, "max_model_len": 8192})

    settings = QwenSettings(
        url="http://local.invalid",
        model="local-nemotron",
        protocol="openai",
        tokenizer="vllm",
        discover_context=True,
        context_tokens=131072,
        max_tokens=1024,
    )
    runtime = QwenClient(settings, transport=httpx.MockTransport(server))
    with pytest.raises(QwenContextExceeded):
        runtime.complete("Instruction", {}, ExtractedRecord)
    assert requests == ["/v1/models", "/tokenize"]


@pytest.mark.parametrize("kind", ["object", "off"])
def test_openai_only_server_without_any_extra_endpoints(kind):
    runtime, calls = client(
        EMPTY, protocol="openai", model="local", context_tokens=32768, json_mode=kind
    )
    runtime.complete("Extract", {}, ExtractedRecord)
    ((path, body),) = calls
    assert path == "/v1/chat/completions"
    assert ("response_format" in body) == (kind == "object")
    assert "Схема JSON" in body["messages"][0]["content"]


@pytest.mark.parametrize("extractor_class", [QwenExtractor, AdaptiveHybridExtractor])
def test_resume_runs_only_deferred_occurrences_and_rejects_changed_inputs(extractor_class):
    names = ["Иван Михайлович Орлов", "Вера Ивановна Николаева", "Мария Андреевна Волкова"]
    lines = [f"{name} родилась {1900 + i} года." for i, name in enumerate(names)]
    lines[0] = lines[0].replace("родилась", "родился")
    request = source("\n\n".join(lines), "metric_book")
    reviewed = []

    def answer(body):
        payload = wire(body)

        def entities(line):
            return [{"name": names[lines.index(line)], "quote": line}]

        if "records" in payload:
            return {
                "records": [
                    {"record_id": row["record_id"], "mentions": entities(row["segments"][0])}
                    for row in payload["records"]
                ]
            }
        (line,) = payload["segments"]
        if "verified_mention_anchors" not in payload:
            return {"mentions": entities(line)}
        if "Дополнительная независимая" not in body["messages"][0]["content"]:
            return {"facts": []}
        reviewed.append(line)
        return {
            "mentions": [],
            "facts": [claim("p1", "birth_date", str(1900 + lines.index(line)), line)],
        }

    runtime, calls = client(answer, staged_prose=True, review_max_calls=2, review_repair_attempts=1)
    first = extractor_class(runtime).extract(request)
    assert len(first.facts) == 2 and first.reviews[-1].status == "deferred"
    assert "Неполная проверка NLP" in " ".join(first.limitations)
    calls.clear()
    provider = extractor_class(runtime)
    provider.resume_from = first
    second = provider.extract(request)
    assert reviewed == lines
    assert sum(path.endswith("completions") for path, _ in calls) == 1
    assert second.reviews[:2] == first.reviews[:2] and len(second.facts) == 3
    assert all(r.status == "completed" for r in second.reviews)
    assert "Неполная проверка NLP" not in " ".join(second.limitations)
    provider.resume_from = first
    with pytest.raises(QwenInvalidOutput):
        provider.extract(request.model_copy(update={"input_version_id": "new-version"}))


def test_staged_facts_reject_inconsistent_endpoints_and_preserve_good_items():
    text = "Андрей Мельников — отец Ивана Мельникова."
    names = ["Ивана Мельникова", "Андрей Мельников"]

    def answer(body):
        payload = wire(body)
        if "verified_mention_anchors" not in payload:
            return {"mentions": [{"name": n, "quote": text} for n in names]}
        assert [x["name"] for x in payload["verified_mention_anchors"]] == names[::-1]
        return {
            "facts": [
                claim("p2", "father", None, text, "p1"),
                claim("p2", "father", "Пётр Мельников", text, "p1"),
                claim("p1", "father", None, text, "p2"),
                claim("p2", "father", None, text, "invented"),
                {"predicate": "invented"},
            ]
        }

    runtime, _ = client(answer, staged_prose=True, review_max_calls=0)
    result = QwenExtractor(runtime).extract(source(text, "other"))
    (fact,) = result.facts
    assert fact.value.original == names[1]
    assert fact.subject_id == result.mentions[0].id
    assert all(m.person_id is None for m in result.mentions)
    assert result.reviews[0].status == "deferred"


def test_invalid_batch_id_falls_back_to_both_independent_sources():
    names = ["Антон Котов", "Пётр Волков"]

    def answer(body):
        payload = wire(body)
        if "records" in payload:
            return {"records": [{"record_id": "r0", "mentions": []}] * 2}
        if "verified_mention_anchors" in payload:
            return {"facts": []}
        text = payload["segments"][0]
        return {"mentions": [{"name": text, "quote": text}]}

    runtime, _ = client(answer, staged_prose=True, review_max_calls=0)
    provider = AdaptiveHybridExtractor(runtime)
    result = provider.extract(source("\n\n".join(names), "other"))
    assert [m.original_text for m in result.mentions] == names
    assert provider.batch_stats["batch_failures"] == 1


def test_dictionary_display_keeps_gender_and_does_not_change_source_or_ids():
    pytest.importorskip("pymorphy3")
    assert display_name("Анной Смирновой") == "Анна Смирнова"
    assert display_name("Ивана Андреевича Орлова") == "Иван Андреевич Орлов"
    assert display_name("А. Орловой") == "А. Орловой"
    # Both indeclinable Анне and the dative of Анна are present in the dictionary.
    assert display_name("Анне Смирновой") == "Анне Смирновой"
    text = "Иван Орлов женился на Ольге Мироновой."
    reply = {
        "mentions": [mention("a", "Иван Орлов"), mention("b", "Ольге Мироновой")],
        "facts": [claim("a", "spouse", "Ольге Мироновой", text, "b")],
    }
    results = [
        QwenExtractor(
            client(reply, normalize_inflected_names=value, review_max_calls=0)[0]
        ).extract(source(text, "other"))
        for value in (False, True)
    ]
    assert results[1].mentions[1].name.value == "Ольга Миронова"
    assert results[1].mentions[1].original_text == "Ольге Мироновой"
    assert results[0].spans == results[1].spans and results[0].facts == results[1].facts


def test_capture_off_by_default_and_rejects_insecure_directory(tmp_path):
    runtime, _ = client("{")
    assert runtime.capture is None
    with pytest.raises(QwenResponseError):
        runtime.complete("Extract", {}, ExtractedRecord)
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        ResponseCapture(tmp_path, 120)


@pytest.mark.skipif(os.name != "posix", reason="POSIX-only private capture directory")
def test_capture_precedes_json_validation_and_expires(tmp_path, caplog):
    directory = tmp_path.resolve()
    directory.chmod(0o700)
    runtime, _ = client(
        "private-broken-json", raw_response_directory=directory, raw_response_ttl_seconds=30
    )
    with pytest.raises(QwenResponseError):
        runtime.complete("Extract", {}, ExtractedRecord)
    (item,) = directory.glob("*.response")
    assert "private-broken-json" in item.read_text()
    assert "private-broken-json" not in caplog.text
    assert item.stat().st_mode & 0o777 == 0o600
    unrelated = directory / "other.response"
    unrelated.touch()
    os.utime(item, (1, 1))
    runtime.capture.prune()
    assert not item.exists() and unrelated.exists()


def test_benchmark_includes_failures_and_only_pairs_complete_runs_at_equal_recall():
    cases = list(load_cases(EXPERIMENT / "narrative-gold.json"))
    transport = replay_transport(EXPERIMENT / "narrative-replay.json")
    settings = QwenSettings(url="http://synthetic.invalid", staged_prose=True)
    runs = [experiment(cases, settings, mode, 1, 64, transport) for mode in ("standard", "hybrid")]
    assert compare(runs)[0]["same_recall"]
    assert runs[0]["total_tokens"] is None
    assert runs[1]["generations"] < runs[0]["generations"]
    assert runs[1]["groups"]["other_dates"]["fn"] == 1
    assert runs[1]["groups"]["parents"]["fp"] == 0
    truncated = experiment(cases, settings, "hybrid", 1, 1, transport)
    assert not truncated["complete"] and truncated["groups"]["people_occurrences"]["fn"] > 0
    assert not compare([runs[0], truncated])


def test_verified_inflected_occurrence_preserves_exact_source_and_rejects_namesake():
    pytest.importorskip("pymorphy3")
    text = "Ольге Мироновой написали. Второе письмо Ольге Мироновой."
    reply = {
        "mentions": [
            mention("ambiguous", "Ольга Миронова", text),
            mention("exact", "Ольга Миронова", "Второе письмо Ольге Мироновой."),
        ],
        "facts": [],
    }
    runtime, _ = client(reply, normalize_inflected_names=True, review_max_calls=0)
    result = QwenExtractor(runtime).extract(source(text, "other"))
    (person,) = result.mentions
    assert person.original_text == "Ольге Мироновой"
    assert result.spans[0].start == text.rindex(person.original_text)


def test_weighted_page_budget_carries_unspent_calls_and_respects_parent():
    from genealogy_extraction.review_runtime import ReviewBudget, page_budget, review_weights

    requests = [
        source("Письмо.", "other"),
        source("В 1901 году у Ивана родился сын Пётр." * 30, "other"),
    ]
    weights = review_weights(requests)
    job = ReviewBudget(8)
    first = page_budget(job, weights[0], sum(weights))
    assert 0 < first.limit < 4
    next_page = page_budget(job, weights[1], weights[1])
    assert next_page.remaining == 8
    for _ in range(8):
        next_page.reserve()
    assert job.exhausted and first.exhausted


def test_reviewer_does_not_spend_last_call_on_repair_before_next_fragment():
    texts = ["Иван Павлович Котов родился 1907 года.", "Анна Петровна Сокова родилась 1909 года."]
    seen = []

    def answer(body):
        payload = wire(body)
        (line,) = payload["segments"]
        if "verified_mention_anchors" not in payload:
            return {"mentions": [{"name": " ".join(line.split()[:3]), "quote": line}]}
        if "Дополнительная независимая" in body["messages"][0]["content"]:
            seen.append(line)
            return "bad JSON"
        return {"facts": []}

    runtime, _ = client(answer, review_repair_attempts=1, staged_prose=True, review_max_calls=2)
    result = QwenExtractor(runtime).extract(source("\n\n".join(texts), "other"))
    assert seen == texts
    assert result.diagnostics.termination_counts == {"invalid_output": 2}
    assert result.diagnostics.review_calls == 2


def test_empty_review_does_not_confirm_anchors_or_erase_mentions():
    text = "Пётр Иванович Громов и Анна Павловна Фролова поженились."
    names = ["Пётр Иванович Громов", "Анна Павловна Фролова"]

    def answer(body):
        if "verified_mention_anchors" not in wire(body):
            return {"mentions": [{"name": n, "quote": text} for n in names]}
        if "Дополнительная независимая" in body["messages"][0]["content"]:
            return EMPTY
        return {"facts": []}

    runtime, _ = client(answer, staged_prose=True)
    result = QwenExtractor(runtime).extract(source(text, "other"))
    assert [m.original_text for m in result.mentions] == names
    (review,) = result.reviews
    assert "missing_information" in review.reasons
    assert not review.mentions and not review.facts
    assert not any(f.code == "source_supported" for f in review.findings)


@pytest.mark.parametrize("suffix", [" дома.", "?", " в гостях."])
def test_birth_location_or_question_cannot_prove_parentage(suffix):
    child, adult = "Иван Миронов", "Анны Савиной"
    text = f"{child} родился у {adult}{suffix}"
    runtime, _ = client(
        {
            "mentions": [mention("a", child), mention("b", adult)],
            "facts": [claim("a", "parent", adult, text, "b")],
        },
        review_max_calls=0,
    )
    result = QwenExtractor(runtime).extract(source(text, "other"))
    assert len(result.mentions) == 2 and not result.facts


def test_token_budget_stops_before_generation_and_reports_incomplete_usage():
    case = next(iter(load_cases(EXPERIMENT / "narrative-gold.json")))
    settings = QwenSettings(url="http://synthetic.invalid", staged_prose=True)
    transport = replay_transport(EXPERIMENT / "narrative-replay.json")
    for mode in ("standard", "hybrid"):
        run = experiment([case], settings, mode, 1, 50, transport, token_cap=1)
        assert not run["complete"] and run["generations"] == 0
        assert run["total_tokens"] is None
        assert run["cases"][0]["status"] == "CallCapReached"


def test_unassigned_text_outside_reviewer_limits_is_partial():
    text = "Семейное письмо " * 120 + " Пётр Сергеевич Фролов."
    runtime, calls = client(EMPTY)
    result = QwenExtractor(runtime).extract(source(text, "metric_book"))
    assert not calls and not result.reviews
    assert "часть исходных фрагментов не обработана" in " ".join(result.limitations)


def test_local_tokenizer_limit_is_not_overridden_by_profile(monkeypatch, tmp_path):
    class LocalTokenizer:
        model_max_length = 700

        def apply_chat_template(self, messages, **kwargs):
            assert kwargs["tokenize"] and kwargs["add_generation_prompt"]
            return [7] * 650

    monkeypatch.setattr("genealogy_extraction.qwen._local_tokenizer", lambda path: LocalTokenizer())
    runtime, calls = client(EMPTY, tokenizer="local", tokenizer_path=tmp_path, max_tokens=128)
    with pytest.raises(QwenContextExceeded):
        runtime.complete("Extract", {}, ExtractedRecord)
    assert not calls


def test_benchmark_measures_usage_and_preflight_per_request():
    def handle(request):
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"count": 100, "max_model_len": 8192})
        return httpx.Response(
            200,
            json={
                "usage": {"prompt_tokens": 100, "completion_tokens": 17},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(EMPTY)}}],
            },
        )

    settings = QwenSettings(url="http://local.invalid", protocol="openai", tokenizer="vllm")
    cases = list(load_cases(EXPERIMENT / "narrative-gold.json"))
    run = experiment(
        cases, settings, "standard", 1, 64, httpx.MockTransport(handle), token_cap=10000
    )
    assert run["total_tokens"] == run["generations"] * 117 > 0
    assert run["http_requests"] == 2 * run["generations"]


def test_synthetic_seven_scopes_distinguish_partial_answers_from_bad_json():
    # A repeated family name and a valid JSON proposal with an unknown endpoint.
    # This demonstrates one possible failure mode, not the unavailable live payload.
    adult, child = "Сергей Петрович Рощин", "Нины Сергеевны Рощиной"
    line = f"{adult} — отец {child}."
    request = source("\n\n".join([line] * 7), "metric_book")
    response = {
        "mentions": [mention("a", adult), mention("c", child)],
        "facts": [claim("c", "father", adult, line, "unknown")],
    }
    standard = QwenExtractor(client(response)[0]).extract(request)
    hybrid = AdaptiveHybridExtractor(client(response)[0])
    original = hybrid.extract(request)
    assert hybrid.selected_mode == "original" and not hybrid.batch_stats["batch_attempts"]
    assert standard.diagnostics.termination_counts == {"invalid_output": 7}
    assert original.diagnostics.termination_counts == {"invalid_output": 4, "budget_exhausted": 3}
    assert len(standard.mentions) == 7 and len(original.mentions) == 4
    assert standard.reviews[0].resolution_reasons["suspicious_new_person"] == 1
    assert {m.id for m in original.mentions} < {m.id for m in standard.mentions}
    assert not standard.facts and not original.facts

    def staged(body):
        payload = wire(body)
        mentions = [{"name": n, "quote": line} for n in (child, adult)]
        if "records" in payload:
            return {
                "records": [
                    {"record_id": record["record_id"], "mentions": mentions}
                    for record in payload["records"]
                ]
            }
        if "verified_mention_anchors" in payload:
            return {"facts": [claim("p2", "father", None, line, "p1")]}
        return {"mentions": mentions}

    for cls in (QwenExtractor, AdaptiveHybridExtractor):
        extractor = cls(client(staged, staged_prose=True)[0])
        result = extractor.extract(request)
        assert len(result.mentions) == 14 and len(result.facts) == 7
        from genealogy_matching.adapters import from_extraction

        assert len({f.subject_id for f in result.facts}) == 7
        assert len({f.related_mention_id for f in from_extraction(result).facts}) == 7
        data = result.model_dump()
        data["limitations"] = []
        assert all(f.related_mention_id is None for f in from_extraction(data).facts)
        data = result.model_dump()
        first, second = data["facts"][:2]
        first["depends_on_ids"][-1] = second["depends_on_ids"][-1]
        assert from_extraction(data).facts[0].related_mention_id is None
        assert all(m.person_id is None for m in result.mentions)
        if cls is AdaptiveHybridExtractor:
            assert extractor.selected_mode == "narrative"
            assert extractor.batch_stats["batch_hits"] == 7

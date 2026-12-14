"""Reproducible request-budget checks without a live Qwen server."""

import json

import httpx
import pytest
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.qwen import QwenClient, QwenSettings, QwenUnavailable, _wire_schema
from genealogy_extraction.qwen_extraction import ExtractedRecord, QwenExtractor
from test_qwen import source

EMPTY = {"mentions": [], "facts": []}


def successful_response():
    return httpx.Response(
        200,
        json={
            "model": "qwen-physical-id",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(EMPTY)}}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 12},
        },
    )


def simulator(*, fast_fail=False, timeout=False, check=None, mode="schema"):
    paths, bodies = [], []

    def transport(request):
        path = request.url.path
        paths.append(path)
        bodies.append(json.loads(request.content))
        if check:
            check(path)
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 40})
        if timeout:
            raise httpx.ReadTimeout("fake stalled model", request=request)
        if fast_fail and paths.count(path) == 1:
            return httpx.Response(503)
        return successful_response()

    runtime = QwenClient(
        QwenSettings(
            url="http://qwen.invalid/v1",
            model="deployment-alias",
            json_mode=mode,
            retries=1,
            review_max_calls=0,
        ),
        transport=httpx.MockTransport(transport),
    )
    return runtime, paths, bodies


def test_temporary_server_failure_retries_without_repeating_exact_preflight():
    runtime, paths, bodies = simulator(fast_fail=True)
    artifact = QwenExtractor(runtime).extract(source("Пустая служебная строка.", "other"))
    assert paths == ["/apply-template", "/tokenize"] + ["/v1/chat/completions"] * 2
    assert bodies[-1] == bodies[-2]
    assert artifact.diagnostics.total_generation_calls == 2
    assert artifact.diagnostics.total_prompt_tokens == 40
    assert artifact.diagnostics.total_preflight_seconds >= 0
    assert artifact.diagnostics.requested_model == "deployment-alias"
    assert artifact.diagnostics.reported_models == ["qwen-physical-id"]
    assert artifact.extractor == "qwen-1.0"
    legacy = {**artifact.model_dump(), "extractor": "qwen3-8b-1.0"}
    legacy.pop("diagnostics")
    assert ExtractionResult.model_validate(legacy).diagnostics is None


def test_uncertain_generation_timeout_never_sends_duplicate_generation():
    runtime, paths, _ = simulator(timeout=True)
    with pytest.raises(QwenUnavailable):
        runtime.complete("instruction", {"segments": ["prose"]}, ExtractedRecord)
    assert paths.count("/v1/chat/completions") == 1


def test_cancel_after_template_does_not_tokenize_or_generate():
    cancelled = False

    def observe(path):
        nonlocal cancelled
        cancelled = path == "/apply-template"

    def check():
        if cancelled:
            raise TimeoutError("page cancelled")

    runtime, paths, _ = simulator(check=observe)
    with pytest.raises(TimeoutError):
        runtime.complete("instruction", {"segments": ["prose"]}, ExtractedRecord, cancelled=check)
    assert paths == ["/apply-template"]


def test_compaction_preserves_source_and_schema_constraints():
    runtime, _, bodies = simulator(mode="object")
    payload = {"segments": ["В тексте  две  паузы.\nСтрока."]}
    runtime.complete("rules", payload, ExtractedRecord)
    messages = bodies[0]["messages"]
    compact = messages[0]["content"].split("Схема JSON: ")[1]
    assert json.loads(compact) == _wire_schema(ExtractedRecord.model_json_schema())
    assert json.loads(messages[1]["content"].removesuffix("/no_think")) == payload
    schema = {
        "title": "metadata",
        "properties": {"title": {"title": "annotation", "type": "string"}},
    }
    assert _wire_schema(schema) == {"properties": {"title": {"type": "string"}}}


def test_inflight_response_body_is_closed_at_next_chunk_on_cancel():
    cancelled = False
    closed = False
    paths = []

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal cancelled
            yield b"{"
            cancelled = True
            yield b"}"
            pytest.fail("A third chunk must not be read after cancellation")

        def close(self):
            nonlocal closed
            closed = True

    def transport(request):
        path = request.url.path
        paths.append(path)
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        return httpx.Response(200, stream=Body())

    def check():
        if cancelled:
            raise TimeoutError("page cancelled")

    client = QwenClient(
        QwenSettings(url="http://qwen.invalid/v1"), transport=httpx.MockTransport(transport)
    )
    with pytest.raises(TimeoutError):
        client.complete("rules", {"segments": ["text"]}, ExtractedRecord, cancelled=check)
    assert closed and paths.count("/v1/chat/completions") == 1

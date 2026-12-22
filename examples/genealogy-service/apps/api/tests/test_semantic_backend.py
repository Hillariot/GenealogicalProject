import asyncio
import json
from threading import Event

import httpx
import pytest
from genealogy_api import pipeline
from genealogy_api.config import Settings
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.qwen import ModelProfile, QwenClient, QwenSettings
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_extraction.semantic import MODE, SemanticExtractor


@pytest.mark.parametrize("unsupported", [False, True])
def test_semantic_runs_through_backend_validation_and_fingerprint(monkeypatch, unsupported):
    def handle(request):
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "recorded"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        assert request.url.path == "/v1/chat/completions"
        assert json.loads(request.content)["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "people": [
                                        [1, "Яков Давыдович Нестеров", "1890-01-05", None],
                                        *(
                                            [[2, "Пётр Андреевич Тихов", "1860-01-01", None]]
                                            if unsupported
                                            else []
                                        ),
                                    ],
                                    "parents": [],
                                    "marriages": [],
                                    "surname_changes": [],
                                }
                            )
                        },
                    }
                ]
            },
        )

    qwen = QwenSettings(url="http://local.invalid")
    client = QwenClient(qwen, transport=httpx.MockTransport(handle))
    monkeypatch.setattr(pipeline, "qwen_client", lambda settings: client)
    common = dict(postgres_password="test", qwen=qwen, _env_file=None)
    default = Settings(**common)
    assert type(pipeline.extraction_provider(default)) is QwenExtractor

    monkeypatch.setenv("NLP_EXTRACTION_MODE", "semantic")
    settings = Settings(**common)
    assert isinstance(pipeline.extraction_provider(settings), SemanticExtractor)
    request = ExtractionRequest(
        text="Яков Давыдович Нестеров родился 5 января 1890 года.",
        document_type="other",
        document_id="doc",
        page_id="page",
        source_id="source",
        input_version_id="v1",
    )
    result = pipeline.extract_page(request, settings=settings, cancelled=Event())
    data = result.model_dump_json()
    assert MODE in result.limitations
    assert [f.value.value for f in ExtractionResult.model_validate_json(data).facts] == [
        "1890-01-05"
    ]
    assert pipeline.compatible_extraction(result.model_dump(), settings)
    from genealogy_extraction.compatibility import (
        SEMANTIC_PREVIOUS_IMPLEMENTATIONS,
        processing_fingerprint,
    )

    for version in SEMANTIC_PREVIOUS_IMPLEMENTATIONS:
        legacy = result.model_dump()
        legacy["limitations"] = [
            value for value in legacy["limitations"] if not value.startswith("NLP fingerprint:")
        ] + [f"NLP fingerprint: {processing_fingerprint(settings, version)}"]
        assert pipeline.compatible_extraction(legacy, settings)
        assert not pipeline.compatible_extraction(
            legacy, settings.model_copy(update={"nlp_model_revision": "changed"})
        )
    assert not pipeline.compatible_extraction(result.model_dump(), default)
    assert not pipeline.incomplete_extraction(result)
    assert bool(result.diagnostics.reason_counts) == unsupported


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize("pooled", [False, True])
async def test_worker_deadline_returns_grounded_checkpoint_and_restarts_reviewer(
    monkeypatch, tmp_path, pooled
):
    person = "Яков Давыдович Нестеров"
    text = f"{person} родился 5 января 1890 года."
    entered = Event()
    release = Event()
    exited = Event()
    calls = []

    def handle(request):
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "recorded"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        assert request.url.path == "/v1/chat/completions"
        payload = json.loads(request.content)
        model = payload["model"]
        if pooled:
            assert model == "nemotron"
            model = "reviewer" if len(payload["messages"]) == 2 else "extractor"
        calls.append(model)
        if model == "reviewer":
            if calls.count(model) == 1:
                entered.set()
                release.wait(timeout=5)
                exited.set()
            content = {"text": "5 января 1890 года", "start": text.index("5 января")}
        else:
            content = {
                "people": [[1, person, "1890-01-06", None]],
                "parents": [],
                "marriages": [],
                "surname_changes": [],
            }
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(content)},
                    }
                ]
            },
        )

    if pooled:
        monkeypatch.setenv(
            "QWEN__SEMANTIC_POOL",
            json.dumps(
                dict(
                    database=str(tmp_path / "shared.db"),
                    endpoints=[
                        dict(
                            url=f"http://server-{i}.invalid",
                            model="nemotron",
                            disable_qwen_thinking=True,
                        )
                        for i in range(2)
                    ],
                )
            ),
        )
        qwen = Settings(postgres_password="test", _env_file=None).qwen
        assert len(qwen.semantic_pool.endpoints) == 2
    else:
        qwen = QwenSettings(url="http://local.invalid", reviewer=ModelProfile(model="reviewer"))
    client = QwenClient(qwen, transport=httpx.MockTransport(handle))
    monkeypatch.setattr(pipeline, "qwen_client", lambda settings: client)
    settings = Settings(
        postgres_password="test",
        qwen=qwen,
        nlp_extraction_mode="semantic",
        nlp_page_timeout_seconds=1,
        _env_file=None,
    )
    request = ExtractionRequest(
        text=text,
        document_type="other",
        document_id="doc",
        page_id="page",
        source_id="source",
        input_version_id="v1",
    )
    initial = asyncio.create_task(pipeline.bounded_extract_page(request, None, settings))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        checkpoint = await initial
    finally:
        release.set()
    assert await asyncio.to_thread(exited.wait, 3)
    assert checkpoint.reviews[0].status == "partial"
    assert checkpoint.reviews[0].termination_reason == "review_cancelled"
    assert checkpoint.reviews[0].semantic_window.phase == "review_pending"
    assert len(checkpoint.mentions) == 1
    assert not checkpoint.facts

    completed = await pipeline.bounded_extract_page(request, None, settings, resume_from=checkpoint)
    assert calls == ["extractor" if pooled else "qwen3-8b", "reviewer", "reviewer"]
    assert completed.mentions == checkpoint.mentions
    assert [f.value.value for f in completed.facts] == ["1890-01-05"]
    assert completed.reviews[0].status == "completed"


def test_empty_pool_environment_retains_single_endpoint(monkeypatch):
    monkeypatch.setenv("QWEN__SEMANTIC_POOL", "")
    monkeypatch.setenv("QWEN__URL", "http://original.invalid")
    settings = Settings(postgres_password="test", nlp_extraction_mode="semantic", _env_file=None)
    assert settings.qwen.semantic_pool is None
    assert settings.qwen.url == "http://original.invalid"

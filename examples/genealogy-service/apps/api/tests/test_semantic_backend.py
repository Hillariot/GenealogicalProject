import json
from threading import Event

import httpx
from genealogy_api import pipeline
from genealogy_api.config import Settings
from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.qwen import QwenClient, QwenSettings
from genealogy_extraction.qwen_extraction import QwenExtractor
from genealogy_extraction.semantic import MODE, SemanticExtractor


def test_semantic_runs_through_backend_validation_and_fingerprint(monkeypatch):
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
                                    "people": [[1, "Яков Давыдович Нестеров", "1890-01-05", None]],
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
    assert not pipeline.compatible_extraction(result.model_dump(), default)

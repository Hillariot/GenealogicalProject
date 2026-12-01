"""Run GPU OCR through the usual queue, extraction, relationship and result APIs."""

from unittest.mock import AsyncMock

import httpx
import pytest
from genealogy_api import pipeline, relationship_pipeline
from genealogy_api.worker import run_delivery
from genealogy_extraction import BaselineExtractor
from test_a04_integration import PAGE_TEXT
from test_database import empty_store as empty_store
from test_database import store as store
from test_extraction_pipeline import document, execute
from test_queue import deliveries, run
from test_remote_ocr import (
    HANDLER,
    NODE,
    TOKEN,
    gateway_page,
    install_transport,
    line_scan,
    remote_settings,
)
from test_results import api as api
from test_results import q as q
from test_results import r as r
from test_uploads import upload


@pytest.fixture
def redis_endpoint():
    return None, False


def test_worker_settings_and_local_rapidocr_remain_selectable(tmp_path):
    settings = remote_settings(ocr_node_url=NODE + "/")
    assert settings.ocr_node_url == NODE
    assert settings.ocr_profile is None and settings.ocr_weights_root is None
    pipeline.check_configuration(settings)
    with pytest.raises(ValueError, match="OCR_NODE_TOKEN"):
        pipeline.check_configuration(remote_settings(ocr_node_token=None))
    assert remote_settings(ocr_node_engine="crnn").ocr_node_engine == "crnn"

    with pytest.raises(ValueError, match="requires OCR_CATALOG_PATH"):
        remote_settings(ocr_node_url="")
    local = remote_settings(
        ocr_node_url="",
        ocr_node_token="",
        ocr_profile="rapidocr",
        ocr_catalog_path=tmp_path / "catalog.json",
        ocr_weights_root=tmp_path,
    )
    assert local.ocr_node_url is None and local.ocr_profile == "rapidocr"


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_worker_recovers_gpu_page_and_api_reads_results_without_gpu_token(r, monkeypatch):
    # The API uses its usual settings and database. Only Worker is opted into remote OCR.
    r.service.settings = r.settings.model_copy(
        update={
            "processing_handler": HANDLER,
            "auto_relationship_inference": True,
            "nlp_extraction_enabled": True,
            "ocr_node_url": NODE,
            "ocr_node_token": remote_settings().ocr_node_token,
        }
    )
    monkeypatch.setattr(pipeline, "extraction_provider", lambda settings: BaselineExtractor())
    relationships = AsyncMock(wraps=relationship_pipeline.process)
    monkeypatch.setattr(relationship_pipeline, "process", relationships)
    local_process = AsyncMock(side_effect=AssertionError("unexpected local OCR"))
    monkeypatch.setattr(pipeline, "run_process", local_process)
    responses = iter(
        [
            httpx.Response(200, json=gateway_page(PAGE_TEXT)),
            httpx.Response(503),
            httpx.Response(200, json=gateway_page("Архивная опись.")),
        ]
    )
    requests = []

    def gateway(request):
        requests.append(request)
        return next(responses)

    install_transport(monkeypatch, gateway)
    doc = document(r, 2, replay=False, kind="metric_book")
    job_id, _ = execute(r, doc, kind="integration", success=False)
    job_path = f"/api/v1/jobs/{job_id}"
    queued = r.client.get(job_path).json()
    assert queued["status"] == "queued"
    assert queued["attempts"][0]["failure_code"] == "OCR_NODE_UNAVAILABLE"

    assert run(run_delivery(deliveries(r)[-1], r.service, pipeline.process))
    assert len(requests) == 3
    local_process.assert_not_called()
    finished = r.client.get(job_path).json()
    assert finished["status"] == "completed"
    relationships.assert_awaited()
    path = f"/api/v1/documents/{doc['id']}"
    response = r.client.get(path + "/ocr")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed"
    assert response.json()["pages"][0]["result"]["recognized_text"] == PAGE_TEXT
    assert response.json()["pages"][0]["result"]["provider"] == "gpu-node-manuscript"
    assert TOKEN not in response.text
    structured = r.client.get(path + "/structured").json()
    assert structured["pages"][0]["status"] == "available"
    assert any(fact["predicate"] == "birth_date" for fact in structured["pages"][0]["facts"])


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_gpu_comparison_keeps_its_own_versions_and_primary_extraction(r, monkeypatch):
    _, raw = line_scan()
    monkeypatch.setattr(r.storage, "max_dimension", 200)
    monkeypatch.setattr(r.storage, "max_pixels", 25_000)
    response = upload(r, content=raw, fields={"kind": "metric_book", "title": "Synthetic ledger"})
    assert response.status_code == 201, response.text
    doc = response.json()
    document_id, page_id = doc["id"], doc["pages"][0]["id"]
    r.service.settings = r.settings.model_copy(
        update={
            "processing_handler": HANDLER,
            "ocr_node_url": NODE,
            "ocr_node_token": remote_settings().ocr_node_token,
            "ocr_node_compare_engines": ["crnn", "kansallis"],
            "ocr_node_compare_document_id": document_id,
            "auto_relationship_inference": False,
            "nlp_extraction_enabled": True,
        }
    )
    monkeypatch.setattr(pipeline, "extraction_provider", lambda settings: BaselineExtractor())
    calls = []

    def gateway(request):
        engine = request.url.path.rsplit("/", 1)[-1]
        calls.append(engine)
        if engine == "manuscript":
            return httpx.Response(200, json=gateway_page("Основная страница"))
        if engine == "crnn":
            if calls.count("crnn") == 1:
                return httpx.Response(
                    200, json=gateway_page("Сохранённая строка", engine=engine, scope="line")
                )
            return httpx.Response(503)
        return httpx.Response(
            200, json=gateway_page(f"Сравнение {calls.count(engine)}", engine=engine, scope="line")
        )

    install_transport(monkeypatch, gateway)
    job, _ = execute(r, doc, kind="integration")
    assert r.client.get(f"/api/v1/jobs/{job}").json()["status"] == "completed"
    assert calls == ["manuscript", "crnn", "crnn", "kansallis", "kansallis", "kansallis"]
    path = f"/api/v1/documents/{document_id}"
    history = r.client.get(path + "/results").json()["artifacts"]
    artifacts = {artifact["kind"]: artifact for artifact in history}
    primary = artifacts["recognition"]
    assert artifacts["extraction"]["parent_version_id"] == primary["id"]
    assert r.client.get(path + "/ocr").json()["pages"][0]["artifact_version_id"] == primary["id"]
    crnn = artifacts["recognition_comparison:crnn"]
    assert crnn["payload"]["data"]["status"] == "partial"
    assert crnn["payload"]["data"]["text"] == "Сохранённая строка"
    assert crnn["payload"]["data"]["errors"][0]["code"] == "OCR_NODE_UNAVAILABLE"
    kansallis = artifacts["recognition_comparison:kansallis"]
    observed = r.client.get(path + f"/pages/{page_id}/ocr", params={"version_id": kansallis["id"]})
    assert observed.status_code == 200, observed.text
    assert observed.json()["result"]["recognized_text"] == "Сравнение 1\nСравнение 2\nСравнение 3"

    # A subsequent primary run never replaces comparison or former primary artifacts.
    r.service.settings = r.service.settings.model_copy(
        update={"ocr_node_engine": "kansallis", "ocr_node_compare_engines": []}
    )
    calls.clear()
    execute(r, doc, kind="integration")
    assert calls == ["kansallis"] * 3
    for old in (primary, crnn, kansallis):
        assert r.client.get(path + "/results/" + old["id"]).json() == old

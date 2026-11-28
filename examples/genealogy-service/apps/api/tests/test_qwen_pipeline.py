import json
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from genealogy_api import pipeline, relationship_pipeline
from genealogy_api.services import matches
from genealogy_extraction.qwen import QwenClient, QwenSettings
from genealogy_matching import names
from test_database import empty_store as empty_store
from test_database import store as store
from test_extraction_pipeline import artifacts, document, execute
from test_matches import matching as matching
from test_matches import pair
from test_remote_ocr import gateway_page, install_transport, remote_settings
from test_results import api as api
from test_results import q as q
from test_results import r as r


@pytest.fixture(autouse=True)
def morphology_when_available(monkeypatch):
    if find_spec("pymorphy3") is None:
        # These tests exercise API/Worker and Qwen integration. Keep the existing
        # blocking and ranking logic, with no dictionary lemmatization on this host.
        monkeypatch.setattr(names, "_personal_forms", lambda *args: ())


@pytest.fixture
def redis_endpoint():
    return None, False


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
@pytest.mark.parametrize("mode", ["recognition", "disabled", "unavailable", "success"])
def test_qwen_processing_states_keep_ocr_available(r, monkeypatch, mode):
    r.service.settings = remote_settings(
        file_storage_root=r.settings.file_storage_root,
        result_storage_root=r.settings.result_storage_root,
        nlp_extraction_enabled=mode != "disabled",
        auto_relationship_inference=True,
        processing_max_attempts=1,
        qwen=QwenSettings(url="http://qwen.invalid" if mode == "success" else None),
    )
    text = "Петровъ Иванъ Петровичъ родился 1860 года."
    install_transport(monkeypatch, lambda request: httpx.Response(200, json=gateway_page(text)))
    relationship_job = AsyncMock(
        side_effect=AssertionError("Qwen extraction must not publish a graph")
    )
    monkeypatch.setattr(relationship_pipeline, "process", relationship_job)
    calls = []

    def fake_server(request):
        calls.append(request.url.path)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "prompt"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2]})
        name = "Петровъ Иванъ Петровичъ"
        response = {
            "mentions": [{"id": "p1", "name": name, "quote": name}],
            "facts": [
                {
                    "subject": "p1",
                    "related": None,
                    "value": "1860 года",
                    "predicate": "birth_date",
                    "quote": text,
                }
            ],
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(response)}}]
            },
        )

    if mode == "success":
        monkeypatch.setattr(
            pipeline,
            "qwen_client",
            lambda settings: QwenClient(settings, transport=httpx.MockTransport(fake_server)),
        )
    doc = document(r, replay=False, kind="metric_book")
    job_id, _ = execute(
        r,
        doc,
        kind="recognition" if mode == "recognition" else "integration",
        success=mode in {"recognition", "success"},
    )
    state = r.client.get(f"/api/v1/jobs/{job_id}").json()
    response = r.client.get(f"/api/v1/documents/{doc['id']}/ocr").json()
    assert response["pages"][0]["result"]["recognized_text"] == text
    history = {item["kind"]: item for item in artifacts(r, doc)["artifacts"]}
    assert "recognition" in history
    if mode == "success":
        extraction = history["extraction"]
        assert extraction["parent_version_id"] == history["recognition"]["id"]
        assert extraction["payload"]["data"]["facts"][0]["status"] == "proposed"
        assert calls[-1] == "/v1/chat/completions"
    else:
        assert "extraction" not in history and not calls
    if mode == "disabled":
        assert state["attempts"][0]["failure_code"] == "NLP_EXTRACTION_DISABLED"
    if mode == "unavailable":
        assert state["attempts"][0]["failure_code"] == "QWEN_UNAVAILABLE"
    relationship_job.assert_not_called()


def test_qwen_assessment_reuses_candidates_without_updating_decisions(matching, monkeypatch):
    m = matching
    source, candidate, proposal = pair(m)
    details = m.client.get(f"/api/v1/matches/{proposal}").json()
    saved_decision = m.client.post(
        f"/api/v1/matches/{proposal}/decision",
        json={"action": "confirm", "revision_id": details["revision_id"]},
    )
    assert saved_decision.status_code == 200, saved_decision.text
    saved = m.client.get(f"/api/v1/matches/{proposal}").json()
    url = f"/api/v1/mentions/{source['mention_id']}/matches/assessment"
    assert m.client.post(url).status_code == 503
    m.app.state.settings = m.settings.model_copy(update={"nlp_matching_enabled": True})
    received = []

    def complete(prompt, payload, model):
        received.append(payload)
        left = payload["left"]["mention_id"]
        right = payload["right"]["mention_id"]
        assert (left, right) == (source["mention_id"], candidate["mention_id"])
        return model.model_validate(
            {
                "decision": "same_person",
                "supporting": [{"left_id": left, "right_id": right, "reason": "Совпадает ФИО"}],
                "conflicts": [],
            }
        )

    monkeypatch.setattr(matches, "qwen_client", lambda settings: SimpleNamespace(complete=complete))
    response = m.client.post(url, params={"limit": 1})
    assert response.status_code == 200, response.text
    assert len(received) == 1
    result = response.json()
    assert result["merge_performed"] is False
    assert result["items"][0]["status"] == "proposed"
    assert (
        result["items"][0]["supporting"][0]["right_sources"][0]["quote"]
        == "Петровъ Иванъ Петровичъ"
    )
    assert m.client.get(f"/api/v1/matches/{proposal}").json() == saved

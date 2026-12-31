"""Existing llama.cpp client -> real worker/storage -> authenticated REST; no network."""

import json
from pathlib import Path

import httpx
import pytest
import yaml
from genealogy_api import dispatcher, pipeline, worker
from genealogy_api.config import Settings
from genealogy_api.models import JobOutbox, MatchDecision, ProcessingJobAttempt
from genealogy_api.services import matches
from genealogy_extraction.qwen import QwenClient, QwenSettings
from pydantic import ValidationError
from sqlalchemy import func, select
from test_database import empty_store as empty_store
from test_database import store as store
from test_extraction_pipeline import artifacts, document
from test_matches import matching as matching
from test_queue import run
from test_qwen_pipeline import morphology_when_available as morphology_when_available
from test_remote_ocr import gateway_page, install_transport, remote_settings
from test_results import api as api
from test_results import q as q
from test_results import r as r

ROOT = Path(__file__).resolve().parents[5]
NAME = "Петровъ Иванъ Петровичъ"
TEXT = NAME + " родился 1860 года."


@pytest.fixture
def redis_endpoint():
    return None, False


class LlamaAPI:
    def __init__(self):
        self.mode = "success"
        self.chat = []
        self.requests = []
        self.fail_second_completion = False

    def __call__(self, request):
        self.requests.append(request)
        if self.mode == "connection":
            raise httpx.ConnectError("private upstream detail", request=request)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "formatted prompt"})
        if request.url.path == "/tokenize":
            return httpx.Response(
                200, json={"tokens": list(range(4096)) if self.mode == "context" else [1, 2]}
            )
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        source = json.loads(body["messages"][1]["content"].removesuffix("\n/no_think"))
        self.chat.append(source)
        if self.mode == "timeout":
            raise httpx.ReadTimeout("private timeout detail", request=request)
        if self.mode == "unavailable" or (self.fail_second_completion and len(self.chat) == 2):
            return httpx.Response(503, json={"error": "private model detail"})
        if self.mode == "busy_once" and len(self.chat) == 1:
            return httpx.Response(429, json={"error": "busy"})
        if self.mode == "invalid_envelope":
            return httpx.Response(200, content=b"not JSON")
        if self.mode == "length":
            return httpx.Response(200, json={"choices": [{"finish_reason": "length"}]})
        if "left" in source:
            result = {"decision": "uncertain", "supporting": [], "conflicts": []}
        else:
            result = {
                "mentions": [{"id": "p1", "name": NAME, "quote": NAME}],
                "facts": [
                    {
                        "subject": "p1",
                        "related": None,
                        "value": "1860 года",
                        "predicate": "birth_date",
                        "quote": TEXT,
                    }
                ],
            }
        content = "{" if self.mode == "invalid_json" else json.dumps(result, ensure_ascii=False)
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        )


@pytest.fixture
def nlp(r, monkeypatch):
    settings = remote_settings(
        file_storage_root=r.settings.file_storage_root,
        result_storage_root=r.settings.result_storage_root,
        qwen=QwenSettings(url="http://nlp.internal:8080/v1", retries=0),
        nlp_extraction_enabled=True,
        nlp_matching_enabled=False,
        processing_max_attempts=1,
        retry_base_seconds=0,
        retry_max_seconds=0,
        job_lease_seconds=3600,
        job_heartbeat_seconds=1,
    )
    r.settings = r.service.settings = r.results.settings = r.app.state.settings = settings
    r.llama = LlamaAPI()
    r.ocr_calls = []
    r.ocr_texts = [TEXT]

    def ocr(request):
        r.ocr_calls.append(request)
        return httpx.Response(
            200, json=gateway_page(r.ocr_texts[min(len(r.ocr_calls) - 1, len(r.ocr_texts) - 1)])
        )

    install_transport(monkeypatch, ocr)
    client = QwenClient(settings.qwen, transport=httpx.MockTransport(r.llama))
    monkeypatch.setattr(pipeline, "qwen_client", lambda settings: client)
    monkeypatch.setattr(matches, "qwen_client", lambda settings: client)
    r.qwen_client = client
    return r


def delivery(app, job_id):
    with app.engine.connect() as connection:
        return connection.scalar(
            select(JobOutbox.id)
            .join(ProcessingJobAttempt, ProcessingJobAttempt.id == JobOutbox.attempt_id)
            .where(ProcessingJobAttempt.job_id == job_id)
            .order_by(ProcessingJobAttempt.attempt_number.desc())
            .limit(1)
        )


def start(app, doc, *, kind="integration", completed=True):
    response = app.client.post(f"/api/v1/documents/{doc['id']}/process", json={"kind": kind})
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    assert run(worker.run_delivery(delivery(app, job_id), app.service)) is completed
    return app.client.get(f"/api/v1/jobs/{job_id}").json()


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
@pytest.mark.parametrize(
    "mode,code",
    [
        ("timeout", "QWEN_UNAVAILABLE"),
        ("connection", "QWEN_UNAVAILABLE"),
        ("unavailable", "QWEN_UNAVAILABLE"),
        ("context", "QWEN_CONTEXT_EXCEEDED"),
        ("invalid_json", "QWEN_INVALID_OUTPUT"),
        ("invalid_envelope", "QWEN_INVALID_OUTPUT"),
    ],
)
def test_model_errors_preserve_ocr_and_expose_only_safe_errors(nlp, mode, code, caplog):
    app = nlp
    app.llama.mode = mode
    doc = document(app, replay=False, kind="metric_book")
    job = start(app, doc, completed=False)
    assert job["attempts"][0]["failure_code"] == code
    saved = artifacts(app, doc)
    assert saved["total"] == 1 and saved["artifacts"][0]["kind"] == "recognition"
    response = app.client.get(f"/api/v1/documents/{doc['id']}/ocr")
    assert (
        response.status_code == 200
        and response.json()["pages"][0]["result"]["recognized_text"] == TEXT
    )
    public = json.dumps(job) + response.text + caplog.text
    assert "private upstream detail" not in public and "private model detail" not in public
    assert "private timeout detail" not in public


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_existing_http_client_retries_capacity_failure_and_saves_real_results(nlp, monkeypatch):
    app = nlp
    settings = app.settings.model_copy(
        update={"qwen": app.settings.qwen.model_copy(update={"retries": 1})}
    )
    app.settings = app.service.settings = app.app.state.settings = settings
    client = QwenClient(settings.qwen, transport=httpx.MockTransport(app.llama))
    monkeypatch.setattr(pipeline, "qwen_client", lambda settings: client)
    monkeypatch.setattr("genealogy_extraction.qwen.sleep", lambda _: None)
    app.llama.mode = "busy_once"
    doc = document(app, replay=False, kind="metric_book")
    job = start(app, doc)
    assert job["status"] == "completed" and len(app.llama.chat) == 2
    saved = artifacts(app, doc)
    assert saved["total"] == 2
    extraction = next(row for row in saved["artifacts"] if row["kind"] == "extraction")
    assert extraction["payload"]["data"]["facts"][0]["status"] == "proposed"
    structured = app.client.get(f"/api/v1/documents/{doc['id']}/structured")
    assert structured.status_code == 200 and structured.json()["pages"][0]["facts"]
    for request in app.llama.requests:
        assert request.url.host == "nlp.internal"
        assert request.extensions["timeout"]["read"] == settings.qwen.timeout_seconds
        assert request.extensions["timeout"]["connect"] == settings.qwen.connect_timeout_seconds


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_worker_retry_reuses_successful_pages_and_ocr(nlp):
    app = nlp
    settings = app.settings.model_copy(update={"processing_max_attempts": 2})
    app.settings = app.service.settings = app.app.state.settings = settings
    app.llama.fail_second_completion = True
    doc = document(app, count=2, replay=False, kind="metric_book")
    job = start(app, doc, completed=False)
    before = artifacts(app, doc)
    assert before["total"] == 3
    assert job["attempt_count"] == 2 and job["status"] == "queued"
    app.llama.fail_second_completion = False
    assert run(worker.run_delivery(delivery(app, job["id"]), app.service, pipeline.process))
    after = artifacts(app, doc)
    assert after["total"] == 4
    assert {row["id"] for row in before["artifacts"]} <= {row["id"] for row in after["artifacts"]}
    assert len(app.ocr_calls) == 2 and len(app.llama.chat) == 3
    assert not run(worker.run_delivery(delivery(app, job["id"]), app.service, pipeline.process))
    assert artifacts(app, doc) == after and len(app.llama.chat) == 3


@pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
def test_newspaper_worker_publishes_verified_evidence_when_another_article_fails(nlp):
    app = nlp
    failed_article = "Редакция объявила об открытии школы."
    text = f"ЗАМЕТКА\n{TEXT}\n\nОБЪЯВЛЕНИЕ\n{failed_article}"
    app.ocr_texts = [text]
    app.llama.fail_second_completion = True
    doc = document(app, replay=False, kind="newspaper")

    job = start(app, doc, completed=False)

    assert job["status"] == "failed"
    assert job["attempts"][0]["failure_code"] == "EXTRACTION_PARTIAL"
    assert [prompt["segments"] for prompt in app.llama.chat] == [[TEXT], [failed_article]]
    saved = {row["kind"]: row for row in artifacts(app, doc)["artifacts"]}
    recognition = saved["recognition"]
    extraction = saved["extraction"]
    assert extraction["parent_version_id"] == recognition["id"]
    data = extraction["payload"]["data"]
    assert data["request"]["input_version_id"] == recognition["id"]
    assert [mention["original_text"] for mention in data["mentions"]] == [NAME]
    (fact,) = data["facts"]
    assert fact["source_refs"][0]["quote"] == TEXT
    assert recognition["id"] in fact["depends_on_ids"]
    assert data["records"][1]["issues"] == ["qwen_unavailable"]
    structured = app.client.get(f"/api/v1/documents/{doc['id']}/structured")
    assert structured.status_code == 200 and structured.json()["pages"][0]["facts"]
    ocr = app.client.get(f"/api/v1/documents/{doc['id']}/ocr")
    assert ocr.json()["pages"][0]["result"]["recognized_text"] == text


@pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
def test_newspaper_worker_reports_exhausted_generation_budget(nlp):
    app = nlp
    app.llama.mode = "length"
    doc = document(app, replay=False, kind="newspaper")

    job = start(app, doc, completed=False)

    assert job["attempts"][0]["failure_code"] == "QWEN_GENERATION_LIMIT"
    assert [prompt["segments"] for prompt in app.llama.chat] == [[TEXT]]
    assert [row["kind"] for row in artifacts(app, doc)["artifacts"]] == ["recognition"]


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_frozen_reextraction_reuses_identical_result_and_keeps_confirmed_decision(nlp):
    app = nlp
    a, b = (
        document(app, replay=False, kind="metric_book"),
        document(app, replay=False, kind="metric_book"),
    )
    start(app, a)
    start(app, b)
    mention = app.client.get("/api/v1/mentions", params={"document_id": a["id"]}).json()["items"][
        0
    ]["mention_id"]
    pairs = app.client.post(f"/api/v1/mentions/{mention}/matches", json={})
    assert pairs.status_code == 200 and pairs.json()["match_ids"], pairs.text
    pid = pairs.json()["match_ids"][0]
    detail = app.client.get(f"/api/v1/matches/{pid}").json()
    decision = app.client.post(
        f"/api/v1/matches/{pid}/decision",
        json={"action": "confirm", "revision_id": detail["revision_id"]},
    )
    assert decision.status_code == 200, decision.text
    confirmed = app.client.get(f"/api/v1/matches/{pid}").json()
    before = artifacts(app, a)
    start(app, a, kind="extraction")
    assert artifacts(app, a) == before
    assert app.client.get(f"/api/v1/matches/{pid}").json() == confirmed
    with app.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(MatchDecision)) == 1


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
@pytest.mark.parametrize(
    "extract_enabled,match_enabled", [(False, False), (True, False), (False, True), (True, True)]
)
def test_nlp_flags_control_independent_existing_stages(nlp, extract_enabled, match_enabled):
    app = nlp
    a, b = (
        document(app, replay=False, kind="metric_book"),
        document(app, replay=False, kind="metric_book"),
    )
    start(app, a)
    start(app, b)
    mention = app.client.get("/api/v1/mentions", params={"document_id": a["id"]}).json()["items"][
        0
    ]["mention_id"]
    settings = app.settings.model_copy(
        update={"nlp_extraction_enabled": extract_enabled, "nlp_matching_enabled": match_enabled}
    )
    app.settings = app.service.settings = app.app.state.settings = settings
    before = len(app.llama.chat)
    assessment = app.client.post(
        f"/api/v1/mentions/{mention}/matches/assessment", params={"limit": 1}
    )
    assert assessment.status_code == (200 if match_enabled else 503), assessment.text
    assert len(app.llama.chat) == before + int(match_enabled)
    if match_enabled:
        assert assessment.json()["items"][0]["status"] == "proposed"
    before = len(app.llama.chat)
    job = start(app, a, kind="extraction", completed=extract_enabled)
    assert len(app.llama.chat) == before + int(extract_enabled)
    if not extract_enabled:
        assert job["attempts"][0]["failure_code"] == "NLP_EXTRACTION_DISABLED"


def test_all_existing_qwen_settings_reach_api_worker_and_dispatcher(monkeypatch):
    values = {
        "URL": "http://nlp.internal:8080/v1",
        "MODEL": "qwen-custom",
        "CONTEXT_TOKENS": "8192",
        "MAX_TOKENS": "2048",
        "TEMPERATURE": "0.2",
        "TIMEOUT_SECONDS": "90",
        "CONNECT_TIMEOUT_SECONDS": "4",
        "RETRIES": "2",
        "PARALLEL_REQUESTS": "2",
        "JSON_MODE": "object",
    }
    for key, value in values.items():
        monkeypatch.setenv("QWEN__" + key, value)
    settings = [
        factory(_env_file=None, postgres_password="config-test")
        for factory in (Settings, worker.Settings, dispatcher.Settings)
    ]
    assert settings[0].qwen == settings[1].qwen == settings[2].qwen
    assert (
        settings[0].qwen.url == "http://nlp.internal:8080"
        and settings[0].qwen.model == "qwen-custom"
    )
    for key in values:
        assert getattr(settings[0].qwen, key.lower()) == getattr(
            QwenSettings(**{key.lower(): value for key, value in values.items()}), key.lower()
        )
    with pytest.raises(ValidationError):
        QwenSettings(context_tokens=1024, max_tokens=1024)
    with pytest.raises(ValidationError):
        QwenSettings(url="http://user:password@nlp.internal")


def test_compose_forwards_qwen_settings_and_keeps_local_nlp_opt_in():
    root = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    infra = yaml.safe_load(
        (ROOT / "examples/genealogy-service/infra/compose.yaml").read_text(encoding="utf-8")
    )
    fields = {"QWEN__" + name.upper() for name in QwenSettings.model_fields}
    for compose in (root, infra):
        for name in ("api", "worker", "dispatcher"):
            env = compose["services"][name]["environment"]
            assert fields <= env.keys()
            assert {key: env[key] for key in fields} == {
                key: compose["services"]["api"]["environment"][key] for key in fields
            }
            assert env["QWEN__URL"] == "${QWEN__URL:-}"
            assert env["NLP_EXTRACTION_ENABLED"] == "${NLP_EXTRACTION_ENABLED:-false}"
            assert env["NLP_MATCHING_ENABLED"] == "${NLP_MATCHING_ENABLED:-false}"
    assert "qwen" not in root["services"]


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_saved_text_worker_needs_no_ocr_gateway_and_changed_text_gets_new_version(nlp):
    app = nlp
    doc = document(app, replay=False, kind="metric_book")
    start(app, doc)
    before = artifacts(app, doc)
    values = app.settings.model_dump()
    values.update(
        processing_handler="genealogy_api.pipeline:process_extraction",
        ocr_node_url=None,
        ocr_node_token=None,
    )
    settings = Settings(_env_file=None, **values)
    app.settings = app.service.settings = app.app.state.settings = settings
    start(app, doc, kind="extraction")
    assert artifacts(app, doc) == before and len(app.ocr_calls) == 1
    original = next(row for row in before["artifacts"] if row["kind"] == "recognition")
    corrected = app.client.post(
        f"/api/v1/documents/{doc['id']}/results/{original['id']}/corrections",
        json={
            "correction_id": "nlp-current-text",
            "based_on_sha256": original["sha256"],
            "text": TEXT + " Проверено исследователем.",
        },
    )
    assert corrected.status_code == 201, corrected.text
    start(app, doc, kind="extraction")
    after = artifacts(app, doc)
    assert after["total"] == 4 and len(app.ocr_calls) == 1
    assert any(
        row["kind"] == "extraction" and row["parent_version_id"] == corrected.json()["id"]
        for row in after["artifacts"]
    )
    unsupported = start(app, doc, kind="recognition", completed=False)
    assert unsupported["attempts"][0]["failure_code"] == "HANDLER_PERMANENT"


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_identical_reextraction_reuses_both_pages_of_continued_record(nlp):
    app = nlp
    app.ocr_texts = ["Запись №12. Рождение\n" + TEXT, "Продолжение записи №12. Рождение\n" + TEXT]
    doc = document(app, count=2, replay=False, kind="metric_book")
    start(app, doc)
    before = artifacts(app, doc)
    pages = sorted(
        (row for row in before["artifacts"] if row["kind"] == "extraction"),
        key=lambda row: row["payload"]["data"]["request"]["page_number"],
    )
    assert len(pages) == 2
    first, second = (row["payload"]["data"]["records"][0] for row in pages)
    assert second["continuation_of"] and first["id"] == second["id"]
    start(app, doc, kind="extraction")
    assert artifacts(app, doc) == before and len(app.ocr_calls) == 2


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
@pytest.mark.parametrize(
    "mode", ["timeout", "connection", "unavailable", "context", "invalid_json", "invalid_envelope"]
)
def test_matching_model_errors_return_safe_http_without_changing_results(nlp, mode):
    app = nlp
    a, b = (
        document(app, replay=False, kind="metric_book"),
        document(app, replay=False, kind="metric_book"),
    )
    start(app, a)
    start(app, b)
    mention = app.client.get("/api/v1/mentions", params={"document_id": a["id"]}).json()["items"][
        0
    ]["mention_id"]
    before = artifacts(app, a), artifacts(app, b)
    app.app.state.settings = app.settings.model_copy(update={"nlp_matching_enabled": True})
    app.llama.mode = mode
    response = app.client.post(
        f"/api/v1/mentions/{mention}/matches/assessment", params={"limit": 1}
    )
    expected = 422 if mode == "context" else 502 if mode.startswith("invalid_") else 503
    assert response.status_code == expected, response.text
    assert "private" not in response.text
    assert (artifacts(app, a), artifacts(app, b)) == before
    with app.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(MatchDecision)) == 0


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_review_budget_is_shared_across_job_pages_and_keeps_primary_results(nlp, monkeypatch):
    app = nlp
    config = app.settings.qwen.model_copy(update={"review_max_calls": 1})
    app.settings = app.service.settings = app.app.state.settings = app.settings.model_copy(
        update={"qwen": config, "processing_max_attempts": 2}
    )
    completions = []

    def model(request):
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "test"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2]})
        body = json.loads(request.content)
        reviewing = "Дополнительная независимая проверка" in body["messages"][0]["content"]
        completions.append(reviewing)
        result = {"mentions": [{"id": "p", "name": NAME, "quote": NAME}], "facts": []}
        if reviewing:
            result["facts"].append(
                {
                    "subject": "p",
                    "predicate": "birth_date",
                    "value": "1860",
                    "quote": TEXT,
                    "related": None,
                }
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}]
            },
        )

    client = QwenClient(config, transport=httpx.MockTransport(model))
    monkeypatch.setattr(pipeline, "qwen_client", lambda settings: client)
    doc = document(app, count=2, replay=False, kind="metric_book")
    state = start(app, doc, completed=False)
    assert state["status"] == "failed"
    assert state["attempts"][0]["failure_code"] == "EXTRACTION_PARTIAL"
    extracted = [
        row["payload"]["data"]
        for row in artifacts(app, doc)["artifacts"]
        if row["kind"] == "extraction"
    ]
    assert len(extracted) == 2 and all(len(row["mentions"]) == 1 for row in extracted)
    assert sum(row["diagnostics"]["review_calls"] for row in extracted) == 1
    assert completions.count(True) == 1 and len(completions) == 3
    assert sum(len(row["facts"]) for row in extracted) == 1
    assert {review["termination_reason"] for row in extracted for review in row["reviews"]} == {
        "completed",
        "budget_exhausted",
    }
    assert all(f["status"] == "proposed" for row in extracted for f in row["facts"])
    before_retry = len(app.ocr_calls)
    run(app.service.retry(state["id"]))
    assert run(worker.run_delivery(delivery(app, state["id"]), app.service))
    assert completions == [False, True, False, True]
    assert len(app.ocr_calls) == before_retry
    saved = [r for r in artifacts(app, doc)["artifacts"] if r["kind"] == "extraction"]
    assert len(saved) == 3
    assert sum(bool(row["payload"]["data"]["facts"]) for row in saved) == 2


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
@pytest.mark.parametrize("mode", ["standard", "hybrid"])
def test_corrected_prose_keeps_verified_relationship_dependencies_through_publication(
    nlp, monkeypatch, mode
):
    from genealogy_matching.adapters import from_extraction

    app = nlp
    doc = document(app, replay=False, kind="metric_book")
    start(app, doc)
    original = next(row for row in artifacts(app, doc)["artifacts"] if row["kind"] == "recognition")
    adult, child = "Сергей Миронов", "Ивана Миронова"
    text = f"{adult} — отец {child}."
    corrected = app.client.post(
        f"/api/v1/documents/{doc['id']}/results/{original['id']}/corrections",
        json={"correction_id": "family-prose", "based_on_sha256": original["sha256"], "text": text},
    )
    assert corrected.status_code == 201
    config = QwenSettings(
        url="http://local.invalid", protocol="openai", staged_prose=True, context_tokens=16384
    )
    settings = app.settings.model_copy(update={"qwen": config, "nlp_extraction_mode": mode})
    app.settings = app.service.settings = app.app.state.settings = settings
    requests = []

    def model(request):
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        payload = json.loads(body["messages"][1]["content"])
        requests.append(payload)
        if "verified_mention_anchors" in payload:
            assert [a["name"] for a in payload["verified_mention_anchors"]] == [adult, child]
            answer = {
                "facts": [
                    {
                        "subject": "p2",
                        "related": "p1",
                        "predicate": "father",
                        "value": None,
                        "quote": text,
                    }
                ]
            }
        else:
            answer = {"mentions": [{"name": name, "quote": text} for name in (child, adult)]}
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]
            },
        )

    client = QwenClient(config, transport=httpx.MockTransport(model))
    monkeypatch.setattr(pipeline, "qwen_client", lambda settings: client)
    start(app, doc, kind="extraction")
    (extraction,) = [
        row
        for row in artifacts(app, doc)["artifacts"]
        if row["parent_version_id"] == corrected.json()["id"] and row["kind"] == "extraction"
    ]
    data = extraction["payload"]["data"]
    assert len(requests) == 2 and len(app.ocr_calls) == 1
    (fact,) = data["facts"]
    mentions = {m["original_text"]: m["id"] for m in data["mentions"]}
    assert fact["subject_id"] == mentions[child] and fact["status"] == "proposed"
    assert mentions[adult] in fact["depends_on_ids"] and fact["source_refs"][0]["quote"] == text
    (bound,) = from_extraction(data).facts
    assert bound.related_mention_id == mentions[adult]


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
@pytest.mark.parametrize(
    ("case_id", "parents", "marriages"), [("chronicle", 18, 5), ("control", 3, 1)]
)
def test_semantic_chronicles_reach_published_proposed_graph(
    nlp, monkeypatch, case_id, parents, marriages
):
    from collections import Counter

    from genealogy_extraction.semantic_benchmark import replay_transport
    from genealogy_matching import from_artifact
    from genealogy_matching.graph import GraphInput, build_graph
    from genealogy_matching.graph.adapters import from_relation_read
    from test_uploads import upload

    path = (
        ROOT
        / "examples/genealogy-service/services/extraction/tests/fixtures/semantic-research.json"
    )
    case = json.loads(path.read_text(encoding="utf-8"))[case_id]
    source = case["gold"]["text"]
    doc = upload(
        nlp,
        filename="chronicle.txt",
        content=source.encode(),
        fields={"kind": "other", "title": "Synthetic Semantic control"},
    )
    assert doc.status_code == 201, doc.text
    doc = doc.json()
    qwen = QwenSettings(url="http://local.invalid", review_max_calls=0)
    settings = nlp.settings.model_copy(
        update={
            "qwen": qwen,
            "nlp_extraction_mode": "semantic",
            "auto_relationship_inference": True,
        }
    )
    nlp.settings = nlp.service.settings = nlp.results.settings = nlp.app.state.settings = settings
    requests = []
    replay = replay_transport(case)

    def send(request):
        requests.append(request.url.path)
        return replay.handle_request(request)

    client = QwenClient(qwen, transport=httpx.MockTransport(send))
    monkeypatch.setattr(pipeline, "qwen_client", lambda settings: client)
    job = start(nlp, doc, kind="extraction")
    assert job["status"] == "completed" and job["stage"] == "relationships"
    assert requests.count("/v1/chat/completions") == 1 and not nlp.ocr_calls
    (saved,) = [row for row in artifacts(nlp, doc)["artifacts"] if row["kind"] == "extraction"]
    dataset = from_artifact(saved)
    response = nlp.client.get(
        "/api/v1/relationships", params={"document_id": doc["id"], "limit": 100}
    )
    assert response.status_code == 200, response.text
    listing = response.json()
    assert listing["total"] == len(listing["items"]) == parents + marriages
    graph = build_graph(
        GraphInput(
            datasets=(dataset,),
            relations=tuple(from_relation_read(item) for item in listing["items"]),
            source_revision=dataset.inputs[0].sha256,
        )
    )
    edges = graph.projection()
    assert Counter(edge.relationship.kind for edge in edges) == {
        "parent": parents,
        "spouse": marriages,
    }
    assert sorted(
        edge.relationship.date.value for edge in edges if edge.relationship.kind == "spouse"
    ) == sorted(row[2] for row in case["gold"]["marriages"])
    assert len(graph.nodes) == len(case["gold"]["people"])
    assert all(len(node.mention_ids) == 1 and node.person_id is None for node in graph.nodes)
    for edge in edges:
        assert all(assertion.status == "proposed" for assertion in edge.assertions)
        assert any(
            ref.start is not None
            and ref.quote == source[ref.start : ref.end]
            and len(ref.mention_ids) == 2
            for assertion in edge.assertions
            for ref in assertion.source_refs
        )


@pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
@pytest.mark.parametrize("from_model", [False, True])
def test_v4_worker_keeps_job_version_and_publishes_review_graph(
    nlp, tmp_path, monkeypatch, from_model
):
    from genealogy_extraction.qwen import SemanticPool

    app = nlp
    app.ocr_texts = [
        "Лев Петрович Громов и Анна Ильинична Громова поженились. Их дочь Ирина Львовна Громова. "
        "Антон Петрович Орлов не был отцом Ивана Антоновича Орлова."
    ]
    if from_model:
        app.ocr_texts[0] += (
            "\n\nРодители Лидии Яковлевны Тумановой — Яков Ефимович Туманов и Роза Львовна Туманова."
        )
    cfg = app.settings.qwen.model_copy(
        update={
            "semantic_version": "4.0",
            "review_max_calls": 0,
            "semantic_pool": SemanticPool(
                endpoints=[dict(url="http://fixture.invalid", model="test", json_mode="object")],
                database=tmp_path / "v4.sqlite",
            ),
        }
    )
    settings = app.settings.model_copy(
        update={"nlp_extraction_mode": "semantic", "qwen": cfg, "auto_relationship_inference": True}
    )
    app.settings = app.service.settings = app.results.settings = app.app.state.settings = settings

    prompts = []

    def mock(request):
        path = request.url.path
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 16})
        if path == "/slots":
            return httpx.Response(200, json=[{"is_processing": False}])
        assert path == "/v1/chat/completions"
        prompts.append(json.loads(request.content)["messages"][0]["content"])
        rows = [["P07", "P06"], ["P08", "P06"]] if "4.0/2 parent" in prompts[-1] else []
        return httpx.Response(
            200,
            json={
                "model": "test",
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps({"rows": rows})}}
                ],
            },
        )

    monkeypatch.setattr(
        pipeline, "qwen_client", lambda qwen: QwenClient(qwen, transport=httpx.MockTransport(mock))
    )
    doc = document(app, replay=False, kind="metric_book")
    response = app.client.post(
        f"/api/v1/documents/{doc['id']}/process", json={"kind": "integration"}
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["semantic_progress"]["engine"] == "4.0"

    changed = settings.model_copy(
        update={"qwen": cfg.model_copy(update={"semantic_version": "3.3.6"})}
    )
    app.settings = app.service.settings = app.results.settings = app.app.state.settings = changed
    assert run(worker.run_delivery(delivery(app, job["id"]), app.service))
    published = app.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert published["semantic_outcome"] == "completed_with_review"
    assert published["semantic_progress"]["engine"] == "4.0"
    assert len(prompts) == (2 if from_model else 1)
    assert any("semantic-v4.0/2 constraint" in msg for msg in prompts)
    assert "engine_contract" not in published["semantic_progress"]
    assert (
        published["semantic_progress"]["verified_chars"]
        < published["semantic_progress"]["analyzed_chars"]
    )
    assert published["semantic_progress"]["review_items"][0]["kind"] == "constraint"
    output = artifacts(app, doc)
    extraction = next(row for row in output["artifacts"] if row["kind"] == "extraction")
    assert extraction["parent_version_id"] == published["semantic_source_version"]
    expected = ["parent"] * (4 if from_model else 2) + ["spouse"]
    assert sorted(f["predicate"] for f in extraction["payload"]["data"]["facts"]) == expected
    matches = app.client.get("/api/v1/relationships?include_low_confidence=true").json()["items"]
    assert sorted(item["type"] for item in matches) == expected


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
@pytest.mark.parametrize("version", ["4.1", "4.2", "4.3"])
def test_worker_pins_neural_revision_and_reports_safe_metrics(nlp, tmp_path, monkeypatch, version):
    from genealogy_extraction.qwen import SemanticPool

    app = nlp
    app.ocr_texts = ["Лев Петрович Громов и Анна Ильинична Громова поженились."]
    cfg = app.settings.qwen.model_copy(
        update={
            "semantic_version": version,
            "review_max_calls": 1,
            "semantic_pool": SemanticPool(
                endpoints=[dict(url="http://fixture.invalid", model="test")],
                database=tmp_path / "v42.sqlite",
            ),
        }
    )
    settings = app.settings.model_copy(update={"nlp_extraction_mode": "semantic", "qwen": cfg})
    app.settings = app.service.settings = app.results.settings = app.app.state.settings = settings

    def answer(request):
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 16})
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        discovery = "additional_facts" in body.get("response_format", {}).get("schema", {}).get(
            "properties", {}
        )
        reply = (
            {"additional_facts": []} if version == "4.3" and discovery else {"uncertain": ["F1"]}
        )
        return httpx.Response(
            200,
            json={
                "model": "test",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(reply)},
                    }
                ],
                "usage": {"prompt_tokens": 60, "completion_tokens": 12},
            },
        )

    monkeypatch.setattr(
        pipeline,
        "qwen_client",
        lambda qwen: QwenClient(qwen, transport=httpx.MockTransport(answer)),
    )
    doc = document(app, replay=False, kind="metric_book")
    response = app.client.post(
        f"/api/v1/documents/{doc['id']}/process", json={"kind": "integration"}
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["semantic_progress"]["engine"] == version
    changed = settings.model_copy(
        update={"qwen": cfg.model_copy(update={"semantic_version": "4.0"})}
    )
    app.settings = app.service.settings = app.results.settings = app.app.state.settings = changed
    assert run(worker.run_delivery(delivery(app, job["id"]), app.service))
    published = app.client.get(f"/api/v1/jobs/{job['id']}").json()
    progress = published["semantic_progress"]
    assert progress["engine"] == version and progress["verification"]["uncertain"] == 1
    assert progress["review_items"][0]["kind"] == "uncertain"
    assert progress["model_nodes"][0]["prompt_tokens"] == 120
    assert not any(
        token in str(progress) for token in ("fixture.invalid", "Громов", "engine_contract")
    )

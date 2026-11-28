"""In-process workflow and failure recovery with synthetic scans and offline dependencies."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from genealogy_api import pipeline
from genealogy_api.json_storage import JsonStorage
from genealogy_api.models import JobOutbox, MatchingMention, RelationProposal
from genealogy_api.processing import TransientProcessingError
from genealogy_api.repositories.queue import QueueRepository, aware
from genealogy_api.services.openlist import OpenListSource
from genealogy_api.services.results import ResultService
from genealogy_api.users import manage
from genealogy_api.worker import run_delivery
from genealogy_extraction.core import ExtractionResult
from genealogy_extraction.records import link_continuations
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from starlette.concurrency import run_in_threadpool
from test_a04_integration import PAGE_TEXT, search_from_local_index, use_baseline
from test_database import empty_store as empty_store
from test_database import store as store
from test_extraction_pipeline import artifacts, configure, document, execute
from test_fix01 import browser_login
from test_queue import deliveries, run
from test_results import api as api
from test_results import q as q
from test_results import r as r
from test_uploads import image_bytes

pytestmark = pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)


@pytest.fixture
def redis_endpoint():
    return None, False


def job_state(r, job_id):
    response = r.client.get(f"/api/v1/jobs/{job_id}")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("failed_step", ["ocr", "extraction"])
def test_cookie_workflow_retries_only_unfinished_work(r, tmp_path, monkeypatch, failed_step):
    texts = [PAGE_TEXT, "Архивная опись."]
    configure(r, tmp_path, monkeypatch, texts=texts, failed_ocr_pages={2})
    failed_ocr = pipeline.recognize_page
    use_baseline(r, tmp_path, monkeypatch, texts=texts)
    search_from_local_index(r, monkeypatch)
    login = browser_login(r).json()
    ocr = pipeline.recognize_page
    extract = pipeline.extract_page
    ocr_pages, extraction_pages = [], []
    repaired = False

    async def recognize(args, work, settings, page, catalog):
        ocr_pages.append(page.page_number)
        if failed_step == "ocr" and not repaired and page.page_number == 2:
            return await failed_ocr(args, work, settings, page, catalog)
        return await ocr(args, work, settings, page, catalog)

    def extract_page(request, previous=None, **kwargs):
        extraction_pages.append(request.page_number)
        if failed_step == "extraction" and not repaired and request.page_number == 2:
            raise ValueError("private NLP diagnostics")
        return extract(request, previous, **kwargs)

    monkeypatch.setattr(pipeline, "recognize_page", recognize)
    monkeypatch.setattr(pipeline, "extract_page", extract_page)

    # The original client owns the application lifespan. A second cookie jar
    # restores the session against that same running ASGI application.
    fresh = TestClient(
        r.app,
        base_url="https://testserver",
        backend_options={"loop_factory": asyncio.SelectorEventLoop},
    )
    try:
        fresh.cookies.update(r.client.cookies)
        restored = fresh.get("/api/v1/auth/session").json()
        assert restored == login
        r.client.headers["X-CSRF-Token"] = restored["csrf_token"]
        doc = document(r, 2, replay=False)
        job_id, first_delivery = execute(r, doc, kind="integration", success=False)
        failed = job_state(r, job_id)
        assert failed["status"] == "failed"
        assert failed["stage"] == ("recognition" if failed_step == "ocr" else "extraction")
        assert failed["attempts"][0]["failure_code"] == (
            "OCR_PARTIAL" if failed_step == "ocr" else "EXTRACTION_PARTIAL"
        )
        assert "private" not in str(failed)
        before = artifacts(r, doc)
        assert before["total"] == 3
        assert fresh.post(f"/api/v1/jobs/{job_id}/retry").status_code == 403
        fresh.headers["X-CSRF-Token"] = restored["csrf_token"]
        retry = fresh.post(f"/api/v1/jobs/{job_id}/retry")
        assert retry.status_code == 202 and retry.json()["attempt_count"] == 2
        assert fresh.post(f"/api/v1/jobs/{job_id}/retry").status_code == 409
    finally:
        fresh.close()

    repaired = True
    second_delivery = deliveries(r)[-1]
    assert run(run_delivery(second_delivery, r.service, pipeline.process))
    assert not run(run_delivery(first_delivery, r.service, pipeline.process))
    assert not run(run_delivery(second_delivery, r.service, pipeline.process))
    finished = job_state(r, job_id)
    assert [attempt["status"] for attempt in finished["attempts"]] == ["failed", "completed"]
    assert finished["stage"] == "relationships"
    assert ocr_pages == ([1, 2, 2] if failed_step == "ocr" else [1, 2])
    assert extraction_pages == ([1, 2] if failed_step == "ocr" else [1, 2, 2])

    after = artifacts(r, doc)
    assert after["total"] == (5 if failed_step == "ocr" else 4)
    assert all(old in after["artifacts"] for old in before["artifacts"])
    with r.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(MatchingMention)) == 3
        assert connection.scalar(select(func.count()).select_from(RelationProposal)) == 1
    path = f"/api/v1/documents/{doc['id']}"
    assert r.client.get(path + "/ocr").json()["status"] == "completed"
    structured = r.client.get(path + "/structured").json()
    assert all(page["status"] == "available" for page in structured["pages"])
    assert structured["relationships_status"] == "current"
    assert any(fact["predicate"] == "birth_date" for fact in structured["pages"][0]["facts"])

    provider = AsyncMock()
    source = OpenListSource(id="synthetic-1", title="Фикстура", url="https://archive.invalid/1")
    provider.search.side_effect = [ConnectionError("private endpoint"), [source]]
    r.app.state.openlist_provider = provider
    openlist = "/api/v1/openlist/search"
    failed = r.client.post(openlist, json={"name": "Сидоров"})
    assert failed.status_code == 503
    assert failed.json() == {"error": "Open List is temporarily unavailable"}
    assert r.client.post(openlist, json={"name": "Сидоров"}).json() == {
        "items": [source.model_dump(mode="json")]
    }

    run(manage(r.database, "set-role", login="api-researcher", role="viewer"))
    assert r.client.get("/api/v1/auth/session").status_code == 401
    r.client.headers["X-CSRF-Token"] = browser_login(r).json()["csrf_token"]
    assert r.client.get("/api/v1/auth/session").json()["user"]["role"] == "viewer"
    assert r.client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 403
    assert r.client.post(path + "/process").status_code == 403
    assert r.client.post(openlist, json={"name": "Сидоров"}).status_code == 403
    query = {
        "name": {"surname": "Сидоров"},
        "sources": [{"field": "document_id", "value": doc["id"]}],
    }
    found = r.client.post("/api/v1/archive-search", json=query)
    assert found.status_code == 200, found.text
    (hit,) = found.json()["items"]
    evidence = hit["evidence"]
    assert evidence["quote"] == "Сидоров Иван Иванович"
    assert r.client.get(evidence["image_url"]).content == image_bytes()
    assert (
        r.client.get(evidence["text_url"]).json()["id"]
        == structured["pages"][0]["input_version_id"]
    )
    assert provider.search.await_count == 2


@pytest.mark.parametrize("failure", ["storage", "database", "ocr_timeout", "extraction_timeout"])
def test_temporary_failure_delays_attempt_and_resumes_from_saved_results(
    r, tmp_path, monkeypatch, failure
):
    original_ocr = pipeline.recognize_page
    use_baseline(r, tmp_path, monkeypatch, texts=[PAGE_TEXT])
    settings = r.settings.model_copy(update={"retry_base_seconds": 5, "retry_max_seconds": 8})
    r.settings = r.service.settings = r.app.state.settings = settings
    now = datetime.now(UTC) + timedelta(seconds=2)

    async def clock(self):
        return now

    monkeypatch.setattr(QueueRepository, "now", clock)
    ocr = pipeline.recognize_page
    extract = pipeline.extract_page
    put = JsonStorage.put
    record = ResultService._record
    errors = 0

    def fail_put(storage, payload):
        nonlocal errors
        if payload["stage"] == "extraction" and errors == 0:
            errors += 1
            # Fail the actual storage boundary after recognition has committed.
            with monkeypatch.context() as patch:
                patch.setattr(
                    "genealogy_api.json_storage.os.link", Mock(side_effect=OSError("private path"))
                )
                return put(storage, payload)
        return put(storage, payload)

    async def fail_database(service, session, *args, **kwargs):
        nonlocal errors
        result = await record(service, session, *args, **kwargs)
        if result.artifact_kind == "extraction" and errors == 0:
            errors += 1
            raise OperationalError(None, None, RuntimeError("private database details"))
        return result

    async def timeout_ocr(args, work, settings, page, catalog):
        nonlocal errors
        if errors == 0:
            errors += 1
            with monkeypatch.context() as patch:
                patch.setattr(pipeline, "run_process", AsyncMock(side_effect=TimeoutError()))
                return await original_ocr(args, work, settings, page, catalog)
        return await ocr(args, work, settings, page, catalog)

    def timeout_extraction(request, previous=None, **kwargs):
        nonlocal errors
        if errors == 0:
            errors += 1
            raise TimeoutError("private timeout")
        return extract(request, previous, **kwargs)

    if failure == "storage":
        monkeypatch.setattr(JsonStorage, "put", fail_put)
        code = "RESULT_STORAGE_UNAVAILABLE"
    elif failure == "database":
        monkeypatch.setattr(ResultService, "_record", fail_database)
        code = "DATABASE_UNAVAILABLE"
    elif failure == "ocr_timeout":
        monkeypatch.setattr(pipeline, "recognize_page", timeout_ocr)
        code = "OCR_TIMEOUT"
    else:
        monkeypatch.setattr(pipeline, "extract_page", timeout_extraction)
        code = "EXTRACTION_TEMPORARY"

    doc = document(r, replay=False)
    job_id, _ = execute(r, doc, kind="integration", success=False)
    queued = job_state(r, job_id)
    assert queued["status"] == "queued" and queued["attempt_count"] == 2
    assert queued["attempts"][0]["failure_code"] == code
    assert "private" not in str(queued)
    before = artifacts(r, doc)
    assert before["total"] == 1 and before["artifacts"][0]["kind"] == "recognition"

    delivery = deliveries(r)[-1]
    with r.engine.connect() as connection:
        available = connection.scalar(
            select(JobOutbox.available_at).where(JobOutbox.id == delivery)
        )
    assert aware(available) == now + timedelta(seconds=5)
    assert not run(run_delivery(delivery, r.service, pipeline.process))
    now = aware(available)
    assert run(run_delivery(delivery, r.service, pipeline.process))
    assert job_state(r, job_id)["status"] == "completed"
    after = artifacts(r, doc)
    assert after["total"] == (3 if failure == "ocr_timeout" else 2)
    assert before["artifacts"][0] in after["artifacts"]


def test_storage_failure_exhausts_budget_without_republishing_ocr(r, tmp_path, monkeypatch):
    use_baseline(r, tmp_path, monkeypatch, texts=[PAGE_TEXT])
    put = JsonStorage.put

    def unavailable(storage, payload):
        if payload["stage"] == "extraction":
            with monkeypatch.context() as patch:
                patch.setattr(
                    "genealogy_api.json_storage.os.link",
                    Mock(side_effect=OSError("internal path")),
                )
                return put(storage, payload)
        return put(storage, payload)

    monkeypatch.setattr(JsonStorage, "put", unavailable)
    doc = document(r, replay=False)
    job_id, _ = execute(r, doc, kind="integration", success=False)
    for _ in range(r.settings.processing_max_attempts - 1):
        assert not run(run_delivery(deliveries(r)[-1], r.service, pipeline.process))
    final = job_state(r, job_id)
    assert final["status"] == "failed" and final["attempt_count"] == final["max_attempts"]
    assert {attempt["failure_code"] for attempt in final["attempts"]} == {
        "RESULT_STORAGE_UNAVAILABLE"
    }
    assert r.client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 409
    assert artifacts(r, doc)["total"] == 1
    assert len(deliveries(r)) == final["max_attempts"]


@pytest.mark.parametrize("failed_page", [1, 2])
def test_record_continuation_reuses_or_refreshes_prior_evidence(
    r, tmp_path, monkeypatch, failed_page
):
    heading = "Запись №12. Рождение"
    texts = [heading + "\n" + PAGE_TEXT, "Продолжение записи №12. Рождение"]
    use_baseline(r, tmp_path, monkeypatch, texts=texts)
    baseline = pipeline.extract_page
    outage = True

    def extract_record(request, previous=None, **kwargs):
        if outage and request.page_number == failed_page:
            raise ValueError("Synthetic extraction failure")
        data = baseline(request, **kwargs).model_dump()
        continuation = request.page_number == 2
        quote = request.text.splitlines()[0]
        marker = {"start": 0, "end": len(quote)}
        data["records"] = [
            {
                "id": "record-" + str(request.page_number),
                "label": "12",
                "record_type": "birth",
                "marker": marker,
                "evidence": [marker],
                "source_refs": [
                    {
                        "source_id": request.source_id,
                        "document_id": request.document_id,
                        "page_id": request.page_id,
                        "quote": quote,
                    }
                ],
                "mention_ids": [],
                "continued": continuation,
                "uncertain": continuation,
                "issues": ["continuation_without_prior_page"] if continuation else [],
            }
        ]
        result = ExtractionResult.model_validate(data)
        return link_continuations([previous, result])[-1] if previous else result

    monkeypatch.setattr(pipeline, "extract_page", extract_record)
    doc = document(r, 2, replay=False, kind="metric_book")
    job_id, _ = execute(r, doc, kind="integration", success=False)
    before = artifacts(r, doc)
    assert before["total"] == 3
    assert r.client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 202
    outage = False
    assert run(run_delivery(deliveries(r)[-1], r.service, pipeline.process))
    after = artifacts(r, doc)
    assert after["total"] == (5 if failed_page == 1 else 4)
    page_one, page_two = (
        next(
            item
            for item in after["artifacts"]
            if item["page_id"] == page["id"] and item["kind"] == "extraction"
        )
        for page in doc["pages"]
    )
    (record,) = page_two["payload"]["data"]["records"]
    reference = record["continuation_of"]
    assert record["id"] == page_one["payload"]["data"]["records"][0]["id"]
    assert reference["input_version_id"] == page_one["parent_version_id"]
    assert reference["source_ref"]["quote"] == heading
    assert all(version in after["artifacts"] for version in before["artifacts"])


def test_automatic_retry_preserves_a_correction_waiting_for_frozen_extraction(
    r, tmp_path, monkeypatch
):
    use_baseline(r, tmp_path, monkeypatch, texts=[PAGE_TEXT])
    doc = document(r, replay=False)
    execute(r, doc, kind="integration")
    path = f"/api/v1/documents/{doc['id']}"
    recognition = next(a for a in artifacts(r, doc)["artifacts"] if a["kind"] == "recognition")
    response = r.client.post(path + "/process", json={"kind": "extraction"})
    assert response.status_code == 202
    job_id = response.json()["id"]
    corrected_text = PAGE_TEXT + "\nИсправленный источник."
    edited = []

    def correct_text():
        correction = r.client.post(
            f"{path}/results/{recognition['id']}/corrections",
            json={
                "correction_id": "a043-deferred-correction",
                "based_on_sha256": recognition["sha256"],
                "text": corrected_text,
            },
        )
        assert correction.status_code == 201, correction.text
        edited.append(correction.json()["id"])

    async def correct_while_running(context):
        await run_in_threadpool(correct_text)
        raise TransientProcessingError()

    assert not run(run_delivery(deliveries(r)[-1], r.service, correct_while_running))
    assert job_state(r, job_id)["rerun_requested"] is True
    assert run(run_delivery(deliveries(r)[-1], r.service, pipeline.process)), job_state(r, job_id)
    (followup,) = [
        item for item in r.client.get(path + "/jobs").json() if item["status"] == "queued"
    ]
    assert followup["kind"] == "extraction"
    assert run(run_delivery(deliveries(r)[-1], r.service, pipeline.process))
    page = r.client.get(path + "/structured").json()["pages"][0]
    assert page["status"] == "available"
    assert page["input_version_id"] == edited[0]


def test_broker_failure_is_visible_in_document_history_and_recovers(r, tmp_path, monkeypatch):
    use_baseline(r, tmp_path, monkeypatch, texts=[PAGE_TEXT])
    doc = document(r, replay=False)
    path = f"/api/v1/documents/{doc['id']}"
    response = r.client.post(path + "/process", json={"kind": "integration"})
    assert response.status_code == 202
    job_id = response.json()["id"]
    transport = Mock()
    transport.publish.side_effect = ConnectionError("private broker connection")
    assert run(r.service.dispatch_once(transport)) == 0
    (listed,) = r.client.get(path + "/jobs").json()
    assert listed == job_state(r, job_id)
    assert listed["dispatch_error"] == "Queue is temporarily unavailable"
    assert listed["status"] == "queued" and listed["attempt_count"] == 1
    with r.engine.begin() as connection:
        connection.execute(JobOutbox.__table__.update().values(next_publish_at=datetime.now(UTC)))
    assert run(r.service.dispatch_once(r.transport)) == 1
    assert job_state(r, job_id)["dispatch_error"] is None
    assert run(run_delivery(deliveries(r)[-1], r.service, pipeline.process))
    assert job_state(r, job_id)["status"] == "completed"

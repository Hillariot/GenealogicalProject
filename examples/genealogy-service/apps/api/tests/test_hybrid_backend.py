"""Packaged Hybrid -> existing worker/storage/REST; upstream calls are mocked."""

import asyncio
import time
from threading import Event

import pytest
import test_qwen_backend as backend
from genealogy_api import pipeline
from genealogy_api.config import Settings
from genealogy_extraction import ExtractionRequest
from genealogy_extraction.hybrid import AdaptiveHybridExtractor
from genealogy_extraction.qwen_extraction import QwenExtractor
from pydantic import ValidationError
from test_qwen_backend import (
    api as api,
)
from test_qwen_backend import (
    empty_store as empty_store,
)
from test_qwen_backend import (
    morphology_when_available as morphology_when_available,
)
from test_qwen_backend import (
    nlp as nlp,
)
from test_qwen_backend import (
    q as q,
)
from test_qwen_backend import (
    r as r,
)
from test_qwen_backend import (
    redis_endpoint as redis_endpoint,
)
from test_qwen_backend import (
    store as store,
)


@pytest.fixture
def hybrid(nlp):
    settings = nlp.settings.model_copy(update={"nlp_extraction_mode": "hybrid"})
    nlp.settings = nlp.service.settings = nlp.results.settings = nlp.app.state.settings = settings
    return nlp


def test_configuration_and_factory_are_opt_in(monkeypatch):
    settings = Settings(postgres_password="test", _env_file=None)
    assert type(pipeline.extraction_provider(settings)) is QwenExtractor
    monkeypatch.setenv("NLP_EXTRACTION_MODE", "hybrid")
    monkeypatch.setenv("HYBRID_MAX_REVIEWS", "0")
    # Experimental global switches cannot activate persistent data reuse.
    monkeypatch.setenv("ISTOKI_HYBRID_CACHE_ENABLED", "true")
    hybrid = Settings(postgres_password="test", _env_file=None)
    provider = pipeline.extraction_provider(hybrid)
    assert isinstance(provider, AdaptiveHybridExtractor)
    assert provider.max_reviews == 0
    assert not provider.reuse.cache_enabled and not provider.reuse.memory_enabled
    with pytest.raises(ValidationError):
        Settings(postgres_password="test", nlp_extraction_mode="unknown", _env_file=None)
    with pytest.raises(ValidationError):
        Settings(postgres_password="test", nlp_page_timeout_seconds=0, _env_file=None)


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
@pytest.mark.parametrize(
    "mode,code",
    [
        ("timeout", "QWEN_UNAVAILABLE"),
        ("invalid_json", "QWEN_INVALID_OUTPUT"),
        ("context", "QWEN_CONTEXT_EXCEEDED"),
    ],
)
def test_hybrid_errors_preserve_ocr(hybrid, mode, code, caplog):
    backend.test_model_errors_preserve_ocr_and_expose_only_safe_errors(hybrid, mode, code, caplog)


@pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
def test_hybrid_worker_retries_only_unsaved_pages(hybrid):
    backend.test_worker_retry_reuses_successful_pages_and_ocr(hybrid)


@pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
def test_hybrid_preserves_researcher_decisions(hybrid):
    backend.test_frozen_reextraction_reuses_identical_result_and_keeps_confirmed_decision(hybrid)


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_hybrid_saved_text_needs_no_ocr_and_corrections_create_versions(hybrid):
    backend.test_saved_text_worker_needs_no_ocr_gateway_and_changed_text_gets_new_version(hybrid)


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_page_deadline_retries_without_publishing_late_result(hybrid, monkeypatch):
    settings = hybrid.settings.model_copy(
        update={"nlp_page_timeout_seconds": 0.02, "processing_max_attempts": 2}
    )
    hybrid.settings = hybrid.service.settings = hybrid.results.settings = (
        hybrid.app.state.settings
    ) = settings
    original = pipeline.extract_page
    cancellations = []

    def slow(*args, **kwargs):
        cancellations.append(kwargs["cancelled"])
        assert kwargs["cancelled"].wait(2)
        return original(*args, **kwargs)

    monkeypatch.setattr(pipeline, "extract_page", slow)
    doc = backend.document(hybrid, replay=False, kind="metric_book")
    job = backend.start(hybrid, doc, completed=False)
    assert job["status"] == "queued" and job["attempt_count"] == 2
    assert cancellations[0].is_set()
    assert backend.artifacts(hybrid, doc)["total"] == 1  # OCR remains; no late extraction
    assert not hybrid.llama.chat
    monkeypatch.setattr(pipeline, "extract_page", original)
    # Recovery checks behavior, not a 20 ms host performance assumption.
    recovered = hybrid.settings.model_copy(update={"nlp_page_timeout_seconds": 1})
    hybrid.settings = hybrid.service.settings = hybrid.results.settings = (
        hybrid.app.state.settings
    ) = recovered
    assert backend.run(
        backend.worker.run_delivery(
            backend.delivery(hybrid, job["id"]), hybrid.service, pipeline.process
        )
    )
    assert backend.artifacts(hybrid, doc)["total"] == 2
    assert len(hybrid.ocr_calls) == 1


def test_job_cancellation_stops_next_model_request(monkeypatch):
    cancelled = Event()
    called = []

    class Client:
        settings = object()

        def complete(self, *args, **kwargs):
            called.append(True)
            cancelled.set()
            return object()

    client = pipeline.CancellableNLPClient(Client(), cancelled)
    with pytest.raises(TimeoutError):
        client.complete("prompt", {}, object)
    with pytest.raises(TimeoutError):
        client.complete("prompt", {}, object)
    assert called == [True]

    events = []

    def blocking(*args, **kwargs):
        events.append(kwargs["cancelled"])
        time.sleep(0.04)

    monkeypatch.setattr(pipeline, "extract_page", blocking)

    async def cancel_job():
        settings = Settings(postgres_password="test", _env_file=None)
        task = asyncio.create_task(pipeline.bounded_extract_page(None, None, settings))
        while not events:
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert events[0].is_set()

    asyncio.run(cancel_job())


def test_result_must_match_frozen_request(monkeypatch):
    request = ExtractionRequest(
        document_id="doc", page_id="page", source_id="source", input_version_id="v1", text=""
    )
    from genealogy_extraction.core import BaselineExtractor

    result = BaselineExtractor().extract(request.model_copy(update={"document_id": "other"}))

    class Provider:
        def extract(self, request):
            return result

    monkeypatch.setattr(pipeline, "extraction_provider", lambda settings: Provider())
    with pytest.raises(ValueError, match="frozen request"):
        pipeline.extract_page(request, settings=Settings(postgres_password="test", _env_file=None))


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_modes_can_switch_back_without_api_or_storage_migration(hybrid):
    doc = backend.document(hybrid, replay=False, kind="metric_book")
    backend.start(hybrid, doc)
    before = backend.artifacts(hybrid, doc)
    assert before["total"] == 2
    for mode in ["standard", "hybrid"]:
        settings = hybrid.settings.model_copy(update={"nlp_extraction_mode": mode})
        hybrid.settings = hybrid.service.settings = hybrid.results.settings = (
            hybrid.app.state.settings
        ) = settings
        backend.start(hybrid, doc, kind="extraction")
        current = backend.artifacts(hybrid, doc)
        assert current["total"] == before["total"] + 1
        before = current
    assert len(hybrid.ocr_calls) == 1
    assert hybrid.client.get(f"/api/v1/documents/{doc['id']}/structured").status_code == 200
    assert hybrid.client.get("/api/v1/mentions", params={"document_id": doc["id"]}).json()["items"]


def test_compose_propagates_hybrid_configuration():
    import yaml

    for path in [
        backend.ROOT / "compose.yaml",
        backend.ROOT / "examples/genealogy-service/infra/compose.yaml",
    ]:
        services = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]
        for name in ["api", "worker", "dispatcher"]:
            env = services[name]["environment"]
            assert env["NLP_EXTRACTION_MODE"] == "${NLP_EXTRACTION_MODE:-standard}"
            assert env["NLP_PAGE_TIMEOUT_SECONDS"] == "${NLP_PAGE_TIMEOUT_SECONDS:-180}"
            assert env["HYBRID_MAX_REVIEWS"] == "${HYBRID_MAX_REVIEWS:-4}"
            for key, default in {
                "NLP_HYBRID_CACHE_ENABLED": "false",
                "NLP_HYBRID_MEMORY_ENABLED": "false",
                "NLP_MODEL_REVISION": "",
                "HYBRID_MAX_MEMORY_ITEMS": "256",
                "HYBRID_MAX_MEMORY_CHARS": "900",
                "NLP_CACHE_MAX_ENTRIES": "128",
                "NLP_CACHE_MAX_BYTES": "1048576",
                "NLP_CACHE_TTL_SECONDS": "900",
            }.items():
                assert env[key] == "${" + key + ":-" + default + "}"


def test_backend_adapter_preserves_structured_ocr_and_batches(monkeypatch):
    import json
    import re
    from pathlib import Path

    from genealogy_extraction.hybrid.hybrid_batch import BatchResult
    from genealogy_extraction.qwen import QwenSettings

    request = ExtractionRequest.model_validate_json(
        (Path(__file__).parent / "fixtures/hybrid-structured.json").read_bytes()
    )
    batches = []

    class Client:
        settings = QwenSettings(context_tokens=4096, max_tokens=2048)

        def complete(self, instruction, payload, response_type):
            def record(value):
                names = re.findall("Иванов|Петров|Сидоров|Кузнецов", "\n".join(value["segments"]))
                return {
                    "mentions": [
                        {"id": f"m{i}", "name": name, "quote": name} for i, name in enumerate(names)
                    ],
                    "facts": [],
                }

            if response_type is BatchResult:
                batches.append(payload)
                data = {
                    "records": [
                        {"record_id": r["record_id"], **record(r)} for r in payload["records"]
                    ]
                }
            else:
                data = record(payload)
            return response_type.model_validate(data)

    monkeypatch.setattr(pipeline, "qwen_client", lambda settings: Client())
    settings = Settings(
        postgres_password="test",
        nlp_extraction_mode="hybrid",
        hybrid_min_batch_chars=1,
        hybrid_min_batch_units=2,
        hybrid_max_reviews=0,
        _env_file=None,
    )
    result = pipeline.extract_page(request, settings=settings)
    assert batches and len(result.mentions) == 8 and result.locations
    assert result.request == request
    assert result.request.structure == json.loads(request.model_dump_json())["structure"]
    assert all(location.fragment in request.fragments for location in result.locations)
    assert pipeline.compatible_extraction(result.model_dump(mode="json"), settings)
    assert not pipeline.compatible_extraction(
        result.model_dump(mode="json"),
        settings.model_copy(update={"nlp_extraction_mode": "standard"}),
    )


def claimed_reuse_context(app, doc, *, kind="integration"):
    from genealogy_api.processing import ProcessingContext

    response = app.client.post(f"/api/v1/documents/{doc['id']}/process", json={"kind": kind})
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    claimed = backend.run(app.service.claim(backend.delivery(app, job_id)))
    assert claimed
    job, attempt, document_id, kind, pages, token = claimed

    async def stage(_):
        pass

    return ProcessingContext(
        job,
        attempt,
        document_id,
        kind,
        pages,
        token,
        None,
        stage,
        app.results,
        reuse_user_id=backend.run(app.service.reuse_principal(job, token)),
    )


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_managed_cache_scope_fencing_and_transactional_document_delete(hybrid):
    from dataclasses import replace

    from genealogy_api.models import NLPCacheEntry
    from genealogy_api.processing import LeaseLost
    from genealogy_api.services.nlp_cache import CacheBuffer, ManagedNLPCache
    from sqlalchemy import func, select

    context = claimed_reuse_context(hybrid, backend.document(hybrid, replay=False))
    assert context.reuse_user_id == "api-researcher"
    cache = ManagedNLPCache(hybrid.results)
    key, snapshot = "a" * 64 + "/" + "b" * 64 + ".json", "c" * 64
    pending = CacheBuffer()
    pending.write(key, {"verified": "source"})
    assert backend.run(cache.commit(context, snapshot, pending))
    assert backend.run(cache.snapshot(context, snapshot)).read(key) == {"verified": "source"}
    with pytest.raises(LeaseLost):
        backend.run(cache.commit(replace(context, execution_token="stale"), snapshot, pending))
    assert not backend.run(cache.commit(replace(context, reuse_user_id=None), snapshot, pending))
    deleted = hybrid.client.delete(f"/api/v1/documents/{context.document_id}")
    assert deleted.status_code == 200, deleted.text
    with hybrid.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(NLPCacheEntry)) == 0
    with pytest.raises(LeaseLost):
        backend.run(cache.commit(context, snapshot, pending))


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_cancelled_and_legacy_jobs_never_commit_reuse(hybrid):
    from dataclasses import replace

    from genealogy_api.models import NLPCacheEntry, ProcessingJob
    from genealogy_api.processing import LeaseLost
    from genealogy_api.services.nlp_cache import CacheBuffer, ManagedNLPCache
    from sqlalchemy import func, select, update

    context = claimed_reuse_context(hybrid, backend.document(hybrid, replay=False))
    cache = ManagedNLPCache(hybrid.results)
    buffer = CacheBuffer()
    buffer.write("a" * 64 + "/" + "b" * 64 + ".json", {"data": "private"})
    cancelled = Event()
    cancelled.set()
    with pytest.raises(LeaseLost):
        backend.run(cache.commit(context, "c" * 64, buffer, cancelled))
    with hybrid.engine.begin() as c:
        c.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == context.job_id)
            .values(reuse_user_id=None)
        )
    assert (
        backend.run(hybrid.service.reuse_principal(context.job_id, context.execution_token)) is None
    )
    assert not backend.run(cache.commit(replace(context, reuse_user_id=None), "c" * 64, buffer))
    with hybrid.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(NLPCacheEntry)) == 0


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_managed_cache_invalidates_snapshot_and_expires(hybrid):
    from datetime import timedelta

    from genealogy_api.models import NLPCacheEntry
    from genealogy_api.repositories.queue import QueueRepository
    from genealogy_api.services.nlp_cache import CacheBuffer, ManagedNLPCache
    from sqlalchemy import func, select, update

    context = claimed_reuse_context(hybrid, backend.document(hybrid, replay=False))
    cache = ManagedNLPCache(hybrid.results)
    key = "a" * 64 + "/" + "b" * 64 + ".json"
    buffer = CacheBuffer()
    buffer.write(key, {"data": "source"})
    backend.run(cache.commit(context, "c" * 64, buffer))
    with pytest.raises(FileNotFoundError):
        backend.run(cache.snapshot(context, "d" * 64)).read(key)
    backend.run(cache.commit(context, "d" * 64, buffer))

    async def expire():
        async with hybrid.database.transaction() as s:
            now = await QueueRepository(s).now()
            await s.execute(update(NLPCacheEntry).values(expires_at=now - timedelta(seconds=1)))

    backend.run(expire())
    backend.run(cache.cleanup())
    with hybrid.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(NLPCacheEntry)) == 0


def test_cache_buffer_bounds_and_private_reviewer_clear():
    from genealogy_api.services.nlp_cache import CacheBuffer
    from genealogy_extraction.review_runtime import ReviewCache

    buffer = CacheBuffer(max_bytes=32)
    key = "a" * 64 + "/" + "b" * 64 + ".json"
    buffer.write(key, {"data": "x" * 100})
    assert not buffer.changes
    with pytest.raises(ValueError):
        buffer.write("../escape", {})
    cache = ReviewCache()
    cache.put("x", {"private": "source"})
    cache.clear()
    assert cache.get("x") is None


def reuse_settings(app, **changes):
    settings = app.settings.model_copy(
        update={
            "nlp_extraction_mode": "hybrid",
            "nlp_hybrid_cache_enabled": True,
            "nlp_hybrid_memory_enabled": True,
            "nlp_model_revision": "test-immutable-weights",
            **changes,
        }
    )
    app.settings = app.service.settings = app.results.settings = app.app.state.settings = settings
    return settings


@pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
def test_backend_document_cache_memory_and_semantic_replay(hybrid):
    from genealogy_api.models import NLPCacheEntry
    from sqlalchemy import func, select

    reuse_settings(hybrid)
    doc = backend.document(hybrid, count=2, replay=False, kind="metric_book")
    backend.start(hybrid, doc)
    before = backend.artifacts(hybrid, doc)
    calls = len(hybrid.llama.chat)
    assert calls == 2 and "context_memory" not in hybrid.llama.chat[0]
    assert hybrid.llama.chat[1]["context_memory"]
    backend.start(hybrid, doc, kind="extraction")
    assert len(hybrid.llama.chat) == calls
    assert backend.artifacts(hybrid, doc) == before
    assert not hybrid.qwen_client.review_cache.entries
    with hybrid.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(NLPCacheEntry)) == 2


@pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
def test_backend_reuse_isolates_users_documents_and_model_revision(hybrid):
    from auth_test_helpers import HASH, PASSWORD
    from genealogy_api.models import NLPCacheEntry, User
    from sqlalchemy import select

    reuse_settings(hybrid)
    first = backend.document(hybrid, replay=False, kind="metric_book")
    backend.start(hybrid, first)
    with hybrid.engine.begin() as c:
        c.execute(
            User.__table__.insert().values(
                id="bob", login="bob", password_hash=HASH, role="researcher", is_active=True
            )
        )
    login = hybrid.client.post("/api/v1/auth/login", json={"login": "bob", "password": PASSWORD})
    assert login.status_code == 200
    hybrid.client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
    backend.start(hybrid, first, kind="extraction")
    assert len(hybrid.llama.chat) == 2 and "context_memory" not in hybrid.llama.chat[-1]
    with hybrid.engine.connect() as c:
        assert set(c.scalars(select(NLPCacheEntry.user_id))) == {"api-researcher", "bob"}
    reuse_settings(hybrid, nlp_model_revision="test-other-weights")
    backend.start(hybrid, first, kind="extraction")
    assert len(hybrid.llama.chat) == 3
    second = backend.document(hybrid, replay=False, kind="metric_book")
    backend.start(hybrid, second)
    assert len(hybrid.llama.chat) == 4 and "context_memory" not in hybrid.llama.chat[-1]
    deletion = hybrid.client.delete(f"/api/v1/documents/{first['id']}")
    assert deletion.status_code == 200, deletion.text
    with hybrid.engine.connect() as c:
        assert set(c.scalars(select(NLPCacheEntry.document_id))) == {second["id"]}


@pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
def test_late_page_cache_cannot_commit_after_timeout(hybrid, monkeypatch):
    from genealogy_api.models import NLPCacheEntry
    from sqlalchemy import func, select

    reuse_settings(hybrid, nlp_page_timeout_seconds=0.25, processing_max_attempts=2)
    original = pipeline.extract_page
    release = Event()
    entered = Event()

    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        entered.set()
        release.wait(2)
        return result

    monkeypatch.setattr(pipeline, "extract_page", delayed)
    doc = backend.document(hybrid, replay=False, kind="metric_book")
    job = backend.start(hybrid, doc, completed=False)
    assert entered.is_set() and job["status"] == "queued"
    with hybrid.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(NLPCacheEntry)) == 0
    release.set()
    monkeypatch.setattr(pipeline, "extract_page", original)
    assert backend.run(
        backend.worker.run_delivery(backend.delivery(hybrid, job["id"]), hybrid.service)
    )
    with hybrid.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(NLPCacheEntry)) == 1
    assert len(hybrid.ocr_calls) == 1


@pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
def test_late_page_cache_cannot_resurrect_deleted_document(hybrid, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from genealogy_api.models import NLPCacheEntry
    from sqlalchemy import func, select

    reuse_settings(hybrid)
    original = pipeline.extract_page
    entered, release = Event(), Event()

    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        entered.set()
        release.wait(5)
        return result

    monkeypatch.setattr(pipeline, "extract_page", delayed)
    doc = backend.document(hybrid, replay=False, kind="metric_book")
    response = hybrid.client.post(
        f"/api/v1/documents/{doc['id']}/process", json={"kind": "integration"}
    )
    assert response.status_code == 202
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            backend.run,
            backend.worker.run_delivery(
                backend.delivery(hybrid, response.json()["id"]), hybrid.service
            ),
        )
        try:
            assert entered.wait(5)
            deletion = hybrid.client.delete(f"/api/v1/documents/{doc['id']}")
            assert deletion.status_code == 200, deletion.text
        finally:
            release.set()
        assert future.result(timeout=10) is False
    with hybrid.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(NLPCacheEntry)) == 0


def test_complete_review_cancel_stops_physical_retries():
    import httpx
    from genealogy_extraction.qwen import QwenClient, QwenSettings
    from genealogy_extraction.qwen_extraction import ExtractedRecord
    from genealogy_extraction.review_runtime import ReviewBudget

    cancelled, calls = Event(), []

    def server(request):
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "test"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        calls.append(request)
        cancelled.set()
        return httpx.Response(429)

    client = QwenClient(
        QwenSettings(url="http://test.invalid", review_retries=1),
        transport=httpx.MockTransport(server),
    )
    client = pipeline.CancellableNLPClient(client, cancelled)
    budget = ReviewBudget(2)
    with pytest.raises(TimeoutError):
        client.complete_review(
            "test", {}, ExtractedRecord, reserve=budget.reserve, telemetry=lambda _: None
        )
    assert budget.used == len(calls) == 1


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_retry_rebuilds_memory_from_successful_frozen_pages(hybrid):
    reuse_settings(hybrid)
    backend.test_worker_retry_reuses_successful_pages_and_ocr(hybrid)
    assert hybrid.llama.chat[1]["context_memory"] == hybrid.llama.chat[2]["context_memory"]


@pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
def test_document_memory_cannot_supply_a_missing_source_date(hybrid):
    reuse_settings(hybrid)
    hybrid.ocr_texts = [backend.TEXT, backend.NAME + " отмечен в списке."]
    doc = backend.document(hybrid, count=2, replay=False, kind="metric_book")
    job = backend.start(hybrid, doc, completed=False)
    assert job["attempts"][0]["failure_code"] == "EXTRACTION_PARTIAL"
    pages = [
        a["payload"]["data"]
        for a in backend.artifacts(hybrid, doc)["artifacts"]
        if a["kind"] == "extraction"
    ]
    assert len(pages) == 2
    pages.sort(key=lambda page: page["request"]["page_number"])
    assert len(pages[0]["facts"]) == 1 and not pages[1]["facts"]
    assert any(payload.get("context_memory") for payload in hybrid.llama.chat[1:])


def test_reuse_configuration_requires_explicit_immutable_revision():
    for changes in [
        {"nlp_hybrid_cache_enabled": True},
        {"nlp_extraction_mode": "hybrid", "nlp_hybrid_memory_enabled": True},
        {
            "nlp_extraction_mode": "hybrid",
            "nlp_hybrid_cache_enabled": True,
            "nlp_model_revision": "   ",
        },
    ]:
        with pytest.raises(ValidationError):
            Settings(postgres_password="test", _env_file=None, **changes)
    settings = Settings(postgres_password="test", _env_file=None)
    assert not settings.nlp_hybrid_cache_enabled and not settings.nlp_hybrid_memory_enabled

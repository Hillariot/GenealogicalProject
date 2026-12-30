"""PostgreSQL + optional REAL Redis/RQ process tests; FakeRedis is labeled fallback."""

import asyncio
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import fakeredis
import pytest
from genealogy_api.models import (
    Document,
    JobOutbox,
    ProcessingJob,
    ProcessingJobAttempt,
    StoredFile,
)
from genealogy_api.processing import HandlerResult, LeaseLost, TransientProcessingError
from genealogy_api.queue_transport import RQTransport
from genealogy_api.services.queue import JobQueueService
from genealogy_api.worker import run_delivery
from processing_test_handlers import success
from redis import Redis
from sqlalchemy import event, func, select, text
from test_database import empty_store as empty_store
from test_database import store as store
from test_uploads import api as api
from test_uploads import upload

ROOT = Path(__file__).resolve().parents[1]


def run(coro):
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        return runner.run(coro)


@pytest.fixture(scope="session")
def redis_endpoint():
    real = os.getenv("GENEALOGY_TEST_REDIS_URL")
    if real:
        yield real, True
        return
    if os.getenv("GENEALOGY_TEST_REDIS_EMULATOR") != "1":
        yield None, False
        return
    server = fakeredis.TcpFakeServer(("127.0.0.1", 0))
    server.daemon_threads = True
    server.block_on_close = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"redis://127.0.0.1:{server.server_address[1]}/15", False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.fixture
def q(api, redis_endpoint, request):
    base_api = api
    settings = base_api.settings.model_copy(
        update={
            "processing_enabled": True,
            "processing_handler": "processing_test_handlers:success",
            "processing_timeout_seconds": 2,
            "worker_job_timeout_seconds": 30,
            "job_lease_seconds": 3,
            "job_heartbeat_seconds": 0.1,
            "retry_base_seconds": 0,
            "retry_max_seconds": 0,
            "outbox_redelivery_seconds": 0.01,
            "queue_name": "a014_" + uuid4().hex,
            "queue_socket_timeout_seconds": 0.2,
        }
    )
    base_api.app.state.settings = settings
    base_api.settings = settings
    base_api.service = JobQueueService(base_api.database, base_api.storage, settings)
    raw, is_real = redis_endpoint
    if (
        not is_real
        and "worker_process" not in request.node.name
        and "tcp_transport" not in request.node.name
        and "dispatcher_process" not in request.node.name
    ):
        raw = None  # Routine unit cases use explicit in-memory fakeredis; process cases use TCP.
    if raw:
        from urllib.parse import urlparse

        parsed = urlparse(raw)
        if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.path != "/15":
            pytest.fail("Redis integration requires an explicit disposable loopback DB 15")
        connection = Redis.from_url(raw, socket_timeout=10, socket_connect_timeout=5, protocol=2)
        assert connection.ping()
    else:
        connection = fakeredis.FakeRedis()
    base_api.real_redis = is_real
    base_api.queue_url = raw
    base_api.process_transport = bool(raw)
    base_api.transport = RQTransport(settings, connection)
    try:
        yield base_api
    finally:
        try:
            # Delete only this fixture queue; avoid optional Lua in emulator cleanup.
            base_api.transport.connection.delete(base_api.transport.queue.key)
        finally:
            base_api.transport.close()


def create(q):
    doc = upload(q).json()
    response = q.client.post(f"/api/v1/documents/{doc['id']}/process")
    assert response.status_code == 202, response.text
    return doc, response.json()


def deliveries(q):
    with q.engine.connect() as c:
        return list(c.scalars(select(JobOutbox.id).order_by(JobOutbox.created_at)))


def due(q):
    with q.engine.begin() as c:
        c.execute(JobOutbox.__table__.update().values(next_publish_at=text("CURRENT_TIMESTAMP")))


def test_manual_status_delivery_and_success(q):
    doc, job = create(q)
    assert job["status"] == "queued" and job["attempt_count"] == 1
    assert q.client.get(f"/api/v1/jobs/{job['id']}").status_code == 200
    assert run(q.service.dispatch_once(q.transport)) == 1
    queued = q.transport.queue.get_jobs()
    assert queued[0].func_name == "genealogy_api.worker.execute_delivery"
    assert tuple(queued[0].args) == (deliveries(q)[0],)
    assert run(run_delivery(deliveries(q)[0], q.service, success))
    result = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert result["status"] == "completed" and result["finished_at"]
    assert result["attempt_count"] == 1
    assert "lease_token" not in result and "traceback" not in str(result)
    assert q.client.get(f"/api/v1/documents/{doc['id']}/jobs").json()[0]["id"] == job["id"]


def test_disabled_and_unconfigured_do_not_fake_completion(q):
    settings = q.settings.model_copy(
        update={"processing_enabled": False, "processing_handler": None}
    )
    q.app.state.settings = settings
    service = JobQueueService(q.database, q.storage, settings)
    doc, job = create(q)
    assert job["stage"] == "awaiting_handler"
    assert run(service.dispatch_once(q.transport)) == 0
    assert run(run_delivery(deliveries(q)[0], service, success)) is False
    assert q.client.get(f"/api/v1/jobs/{job['id']}").json()["status"] == "queued"
    enabled = JobQueueService(
        q.database,
        q.storage,
        q.settings.model_copy(update={"processing_handler": "missing_handler:no_handler"}),
    )
    assert run(run_delivery(deliveries(q)[0], enabled)) is False
    result = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert result["status"] == "failed"
    assert result["attempts"][0]["failure_code"] == "HANDLER_CONFIGURATION"


def test_handler_failure_sanitization_and_manual_retry(q):
    _, job = create(q)

    async def failing(context):
        raise RuntimeError("password=secret /private/system/path")

    assert not run(run_delivery(deliveries(q)[0], q.service, failing))
    result = q.client.get(f"/api/v1/jobs/{job['id']}")
    assert result.json()["status"] == "failed"
    assert "secret" not in result.text and "/private" not in result.text
    retry = q.client.post(f"/api/v1/jobs/{job['id']}/retry")
    assert retry.status_code == 202 and retry.json()["attempt_count"] == 2
    assert run(run_delivery(deliveries(q)[-1], q.service, success))
    assert q.client.post(f"/api/v1/jobs/{job['id']}/retry").status_code == 409


def test_temporary_retry_and_exhaustion(q):
    _, job = create(q)

    async def temporary(context):
        raise TransientProcessingError("untrusted upstream error text")

    for _ in range(3):
        assert not run(run_delivery(deliveries(q)[-1], q.service, temporary))
    status = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert status["status"] == "failed" and status["attempt_count"] == 3
    assert [a["status"] for a in status["attempts"]] == ["failed"] * 3
    assert q.client.post(f"/api/v1/jobs/{job['id']}/retry").status_code == 409
    assert len(deliveries(q)) == 3


def test_transient_then_success_and_duplicate_delivery(q):
    _, job = create(q)
    calls = 0

    async def handler(context):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TransientProcessingError()
        return await success(context)

    first = deliveries(q)[0]
    assert not run(run_delivery(first, q.service, handler))
    assert not run(run_delivery(first, q.service, handler))
    assert run(run_delivery(deliveries(q)[-1], q.service, handler))
    assert not run(run_delivery(deliveries(q)[-1], q.service, handler))
    assert calls == 2
    state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert [a["status"] for a in state["attempts"]] == ["failed", "completed"]


def test_redis_failure_and_loss_are_recoverable(q):
    _, job = create(q)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        bad_settings = q.settings.model_copy(update={"redis_url": f"redis://127.0.0.1:{port}/15"})
        bad = RQTransport(bad_settings)
        try:
            assert run(q.service.dispatch_once(bad)) == 0
        finally:
            bad.close()
    assert len(deliveries(q)) == 1
    state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert (
        state["status"] == "queued"
        and state["dispatch_error"] == "Queue is temporarily unavailable"
    )
    due(q)
    assert run(q.service.dispatch_once(q.transport)) == 1
    q.transport.connection.delete(
        q.transport.queue.key
    )  # Only this test's private queue, not FLUSHDB.
    due(q)
    assert run(q.service.dispatch_once(q.transport)) == 1
    assert run(run_delivery(deliveries(q)[0], q.service, success))


def test_expired_lease_recovery_fences_old_worker(q):
    _, job = create(q)
    first = deliveries(q)[0]
    claim = run(q.service.claim(first))
    token = claim[-1]
    with q.engine.begin() as c:
        c.execute(
            ProcessingJob.__table__.update()
            .where(ProcessingJob.id == job["id"])
            .values(lease_expires_at=text("CURRENT_TIMESTAMP"))
        )
    assert run(q.service.recover()) == 1
    assert not run(
        q.service.finish(
            job["id"], token, result=HandlerResult(completed=True, stage="handler_completed")
        )
    )

    async def recovered(context):
        with pytest.raises(LeaseLost):
            await q.service.heartbeat(job["id"], token)
        return await success(context)

    assert run(run_delivery(deliveries(q)[-1], q.service, recovered))
    state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert state["attempt_count"] == 2 and state["status"] == "completed"
    assert state["attempts"][0]["failure_code"] == "WORKER_INTERRUPTED"


def test_timeout_and_none_result_fail(q):
    _, job = create(q)

    async def no_result(context):
        return None

    assert not run(run_delivery(deliveries(q)[0], q.service, no_result))
    assert q.client.post(f"/api/v1/jobs/{job['id']}/retry").status_code == 202

    async def slow(context):
        await asyncio.sleep(10)

    assert not run(run_delivery(deliveries(q)[-1], q.service, slow))
    state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert state["attempts"][1]["failure_code"] == "HANDLER_TIMEOUT"
    assert state["status"] == "queued"


def test_unknown_and_invalid_requests(q):
    assert q.client.post("/api/v1/documents/missing/process").status_code == 404
    assert q.client.get("/api/v1/jobs/missing").status_code == 404
    assert q.client.post("/api/v1/jobs/missing/retry").status_code == 404
    doc, job = create(q)
    assert q.client.post(f"/api/v1/documents/{doc['id']}/process").status_code == 409
    assert q.client.post(f"/api/v1/jobs/{job['id']}/retry").status_code == 409
    assert (
        q.client.post(
            f"/api/v1/documents/{doc['id']}/process", json={"kind": "unknown"}
        ).status_code
        == 422
    )
    assert (
        q.client.post(
            f"/api/v1/documents/{doc['id']}/process", json={"handler": "untrusted:code"}
        ).status_code
        == 422
    )


def test_concurrent_manual_requests_postgresql(q):
    if q.engine.dialect.name != "postgresql":
        pytest.skip("Concurrent document locking is verified on PostgreSQL")
    doc = upload(q).json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(
            pool.map(
                lambda _: q.client.post(f"/api/v1/documents/{doc['id']}/process").status_code,
                range(2),
            )
        )
    assert sorted(statuses) == [202, 409]
    assert len(deliveries(q)) == 1


def test_auto_upload_and_pending_barrier(q, monkeypatch):
    settings = q.settings.model_copy(update={"auto_process_uploads": True})
    q.app.state.settings = settings
    original_complete = q.storage.complete
    monkeypatch.setattr(q.storage, "complete", lambda staged: None)
    doc = upload(q).json()
    jobs = q.client.get(f"/api/v1/documents/{doc['id']}/jobs").json()
    assert len(jobs) == 1 and jobs[0]["status"] == "queued"
    service = JobQueueService(q.database, q.storage, settings)
    assert run(service.dispatch_once(q.transport)) == 0
    assert run(service.claim(deliveries(q)[0])) is None
    from genealogy_api.file_storage import FileMetadata, StagedFile

    with q.engine.connect() as c:
        row = c.execute(select(StoredFile.__table__)).mappings().one()
    original_complete(
        StagedFile(
            FileMetadata(row["storage_key"], row["size_bytes"], row["mime_type"], row["sha256"])
        )
    )
    due(q)
    assert run(service.dispatch_once(q.transport)) == 1
    assert run(run_delivery(deliveries(q)[0], service, success))


def test_auto_upload_rollback_removes_outbox(q):
    q.app.state.settings = q.settings.model_copy(update={"auto_process_uploads": True})
    failed = False

    def fail_commit(connection):
        nonlocal failed
        if not failed:
            failed = True
            raise RuntimeError("injected failed upload commit")

    event.listen(q.database.engine.sync_engine, "commit", fail_commit)
    assert upload(q).status_code == 500
    with q.engine.connect() as c:
        for model in [Document, StoredFile, ProcessingJob, ProcessingJobAttempt, JobOutbox]:
            assert c.scalar(select(func.count()).select_from(model)) == 0
    assert not [p for p in q.root.glob("*") if p.is_file()]


def test_new_page_during_run_plans_followup(q):
    settings = q.settings.model_copy(update={"auto_process_uploads": True})
    q.app.state.settings = settings
    service = JobQueueService(q.database, q.storage, settings)
    doc = upload(q).json()
    claim = run(service.claim(deliveries(q)[0]))
    added = upload(q, url=f"/api/v1/documents/{doc['id']}/pages", fields={"page_number": "2"})
    assert added.status_code == 201, added.text
    assert run(
        service.finish(
            claim[0], claim[-1], result=HandlerResult(completed=True, stage="handler_completed")
        )
    )
    jobs = q.client.get(f"/api/v1/documents/{doc['id']}/jobs").json()
    assert sorted(j["status"] for j in jobs) == ["completed", "queued"]
    new = run(service.claim(deliveries(q)[-1]))
    assert len(new[4]) == 2


def test_partial_unique_index_and_migration_data_preservation(empty_store):
    from alembic import command
    from alembic.config import Config

    engine = empty_store[0]
    with engine.begin() as c:
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "0001_a012")
        c.execute(
            text("INSERT INTO documents(id,kind,title) VALUES ('legacy','other','Retain source')")
        )
        c.execute(
            text(
                "INSERT INTO processing_jobs(id,document_id,kind,status,stage) VALUES ('old-job','legacy','recognition','queued','pending')"
            )
        )
    with engine.begin() as c:
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")
    with engine.connect() as c:
        assert c.scalar(text("SELECT title FROM documents WHERE id='legacy'")) == "Retain source"
        assert c.scalar(text("SELECT max_attempts FROM processing_jobs WHERE id='old-job'")) == 3


@contextmanager
def worker_process(
    q,
    tmp_path,
    handler="processing_test_handlers:success",
    lease=10,
    component="worker",
    processing_timeout=30,
    job_timeout=45,
):
    if not q.process_transport or q.engine.dialect.name != "postgresql":
        pytest.skip(
            "Separate RQ process requires real PostgreSQL and a configured TCP broker (real or explicitly emulated)"
        )
    url = q.engine.url
    env = os.environ.copy()
    env.update(
        POSTGRES_HOST=url.host,
        POSTGRES_PORT=str(url.port),
        POSTGRES_USER=url.username,
        POSTGRES_PASSWORD=url.password or "test",
        POSTGRES_DB=url.database,
        POSTGRES_SCHEMA=q.args["options"].split("=")[1],
        REDIS_URL=q.queue_url,
        FILE_STORAGE_ROOT=str(q.root),
        PROCESSING_ENABLED="true",
        AUTO_PROCESS_UPLOADS="false",
        PROCESSING_HANDLER=handler,
        PROCESSING_TIMEOUT_SECONDS=str(processing_timeout),
        WORKER_JOB_TIMEOUT_SECONDS=str(job_timeout),
        JOB_LEASE_SECONDS=str(lease),
        JOB_HEARTBEAT_SECONDS="0.2",
        QUEUE_NAME=q.settings.queue_name,
        QUEUE_SOCKET_TIMEOUT_SECONDS="10",
        PYTHONPATH=os.pathsep.join([str(ROOT / "src"), str(ROOT / "tests")]),
    )
    logpath = tmp_path / f"rq-{component}.log"
    with logpath.open("wb") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "genealogy_api." + component,
                "--burst" if component == "worker" else "--once",
            ],
            cwd=tmp_path,
            env=env,
            shell=False,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )

        def kill():
            if process.poll() is None:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        shell=False,
                        timeout=15,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                    )
                else:
                    # RQ starts the work horse in its own process group. Killing
                    # the parent group alone leaves the lease heartbeat running.
                    # A unique session is created above. On Linux, enumerate
                    # that session even when procfs lacks task/*/children.
                    for entry in Path("/proc").glob("[0-9]*"):
                        pid = int(entry.name)
                        try:
                            if pid != process.pid and os.getsid(pid) == process.pid:
                                os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=15)

        try:
            yield process, logpath, kill
        finally:
            kill()


def test_real_rq_worker_process(q, tmp_path):
    _, job = create(q)
    assert run(q.service.dispatch_once(q.transport)) == 1
    with worker_process(q, tmp_path) as (process, log, kill):
        assert process.wait(timeout=90) == 0, log.read_text(errors="replace")
    assert q.client.get(f"/api/v1/jobs/{job['id']}").json()["status"] == "completed", log.read_text(
        errors="replace"
    )


def test_killed_worker_recovery_with_tcp_transport(q, tmp_path):
    _, job = create(q)
    assert run(q.service.dispatch_once(q.transport)) == 1
    with worker_process(q, tmp_path, "processing_test_handlers:slow", lease=3) as (
        process,
        log,
        kill,
    ):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
            if state["status"] == "running" and state["stage"] == "recognition":
                break
            if process.poll() is not None:
                pytest.fail(log.read_text(errors="replace"))
            time.sleep(0.1)
        else:
            pytest.fail("Worker did not claim the test job")
        kill()
    time.sleep(3.5)
    assert run(q.service.recover()) == 1
    due(q)
    assert run(q.service.dispatch_once(q.transport)) == 1
    with worker_process(q, tmp_path) as (process, log, kill):
        assert process.wait(timeout=90) == 0, log.read_text(errors="replace")
    state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert state["status"] == "completed" and state["attempt_count"] == 2
    assert state["attempts"][0]["failure_code"] == "WORKER_INTERRUPTED"


def test_dispatcher_process_publishes_durable_intent(q, tmp_path):
    _, job = create(q)
    with worker_process(q, tmp_path, component="dispatcher") as (process, log, kill):
        assert process.wait(timeout=90) == 0, log.read_text(errors="replace")
    assert q.transport.queue.count == 1
    with q.engine.connect() as connection:
        assert connection.scalar(select(JobOutbox.publication_count)) == 1
    assert q.client.get(f"/api/v1/jobs/{job['id']}").json()["status"] == "queued"


def test_duplicate_legacy_active_jobs_abort_without_data_loss(empty_store):
    from alembic import command
    from alembic.config import Config

    engine = empty_store[0]
    with engine.begin() as connection:
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0001_a012")
        connection.execute(
            text("INSERT INTO documents(id,kind,title) VALUES ('legacy','other','Retain')")
        )
        for identifier in ["one", "two"]:
            connection.execute(
                text(
                    "INSERT INTO processing_jobs(id,document_id,kind,status,stage) VALUES (:id,'legacy','recognition','queued','pending')"
                ),
                {"id": identifier},
            )
    with pytest.raises(RuntimeError, match="Multiple legacy active jobs"):
        with engine.begin() as connection:
            cfg = Config(str(ROOT / "alembic.ini"))
            cfg.attributes["connection"] = connection
            command.upgrade(cfg, "head")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM processing_jobs")) == 2
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0001_a012"


def test_processing_does_not_rewrite_originals_or_versions(q):
    from genealogy_api.models import ArtifactVersion

    doc, job = create(q)
    original = doc["pages"][0]["original_file"]
    with q.engine.begin() as connection:
        connection.execute(
            ArtifactVersion.__table__.insert().values(
                id="test-retained-version",
                document_id=doc["id"],
                attempt_id=job["attempts"][0]["id"],
                file_id=original["id"],
                artifact_kind="explicit_test_fixture",
                origin="automatic",
            )
        )
    assert run(run_delivery(deliveries(q)[0], q.service, success))
    with q.engine.connect() as connection:
        assert connection.scalar(select(ArtifactVersion.file_id)) == original["id"]
        assert connection.scalar(select(StoredFile.sha256)) == original["sha256"]
    assert (
        q.client.get(doc["pages"][0]["image_url"]).headers["etag"] == '"' + original["sha256"] + '"'
    )


@pytest.mark.parametrize(
    "outcome",
    [
        "success",
        "repeat",
        "calls",
        "tokens",
        "cycles",
        "restart",
        "repeat_restart",
        "cancel",
        "legacy332",
        "legacy333",
        "legacy336",
    ],
)
def test_semantic_explicit_retry_reprocesses_only_rejected_window(
    q, monkeypatch, tmp_path, outcome
):
    import json
    from hashlib import sha256
    from time import monotonic

    import httpx
    from genealogy_api import pipeline
    from genealogy_api.models import SemanticUnit
    from genealogy_api.pipeline import IncompleteExtraction
    from genealogy_api.semantic_store import SemanticStore
    from genealogy_extraction.core import ExtractionRequest
    from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
    from genealogy_extraction.semantic_contract import PROMPT

    doc, job = create(q)
    names = [
        "Яков Давыдович Нестеров",
        "Иван Петрович Орлов",
        "Анна Ивановна Соколова",
        "Пётр Иванович Волков",
    ]
    lengths = [1300, 1300, 1302, 1281]
    spouse = "Вера Львовна Волкова"
    paragraphs = []
    for name, length in zip(names, lengths, strict=True):
        body = name + " родился 5 января 1890 года."
        if name == names[-1]:
            body += f" {name} и {spouse} обвенчались 5 марта 1910 года."
        paragraphs.append(body + " " * (length - len(body) - 2) + "\n\n")
    pool = SemanticPool(
        database=tmp_path / "unused",
        endpoints=[dict(url="http://local.invalid", context_tokens=4096)],
        max_calls=8,
        max_job_calls=6 if outcome == "calls" else 20,
        max_job_tokens=9232 if outcome == "tokens" else 32000000,
        max_cycles=1 if outcome == "cycles" else 512,
    )
    settings = q.settings.model_copy(
        update={
            "qwen": QwenSettings(semantic_pool=pool, review_max_calls=0),
            "nlp_extraction_mode": "semantic",
            "processing_timeout_seconds": 10,
        }
    )
    q.app.state.settings = q.service.settings = settings
    request = ExtractionRequest(
        document_id=doc["id"],
        page_id=doc["pages"][0]["id"],
        source_id="source",
        input_version_id="v1",
        document_type="other",
        text="".join(paragraphs),
    )
    assert len(request.text) == 5183
    posts = []
    results = []
    started = threading.Event()
    release = threading.Event()
    cancel_next = False
    repeat = outcome in ("repeat", "repeat_restart")

    def handle(req):
        if req.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "mock"})
        if req.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        if req.url.path == "/slots":
            return httpx.Response(200, json=[{"is_processing": False}])
        assert req.url.path == "/v1/chat/completions"
        source = json.loads(req.content)["messages"][0]["content"].removeprefix(PROMPT)
        included = [name for name in names if name in source]
        posts.append(included)
        bad = len(included) > 1 or (included == [names[-1]] and (len(posts) <= 6 or repeat))
        if cancel_next and len(posts) == 7:
            started.set()
            assert release.wait(5)
        answer = dict(
            people=[] if len(included) > 1 else [[1, included[0], "1890-01-05", None]],
            parents=[],
            marriages=[[1, 999, None]] if bad else [],
            surname_changes=[],
        )
        if included == [names[-1]] and not bad:
            answer["people"] = [[names[-1], "1890-01-05", None], [spouse, None, None]]
            answer["marriages"] = [[names[-1], spouse, "1910-03-05"]]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(answer),
                        },
                    }
                ]
            },
        )

    monkeypatch.setattr(
        pipeline,
        "qwen_client",
        lambda _: QwenClient(settings.qwen, transport=httpx.MockTransport(handle)),
    )

    async def handler(ctx):
        store = SemanticStore(ctx, pool, monotonic() + 8)
        result = await pipeline.bounded_extract_page(request, None, settings, semantic_store=store)
        results.append(result)
        if pipeline.incomplete_extraction(result):
            raise IncompleteExtraction()
        return HandlerResult(completed=True, stage="extraction")

    def status():
        return q.client.get(f"/api/v1/jobs/{job['id']}").json()

    def retry():
        return q.client.post(f"/api/v1/jobs/{job['id']}/retry")

    assert not run(run_delivery(deliveries(q)[-1], q.service, handler))
    assert len(posts) == 6 and len(results[0].facts) == 4
    assert results[0].diagnostics.semantic_covered_chars == 3902
    assert results[0].reviews[-1].termination_reason == "invalid_output"
    assert results[0].diagnostics.semantic_attempts[-1]["schema_errors"] == [
        {"path": "marriages.0.1", "code": "semantic_relation_id"}
    ]
    assert status()["semantic_progress"]["completed"] == 3
    with q.engine.begin() as conn:
        progress = conn.scalar(
            select(ProcessingJob.semantic_progress).where(ProcessingJob.id == job["id"])
        )
        rows = dict(
            conn.execute(
                select(SemanticUnit.unit, SemanticUnit.payload).where(
                    SemanticUnit.job_id == job["id"]
                )
            ).all()
        )
        assert rows["plan"] == [
            [0, 1300, "recovery_child"],
            [1300, 2600, "recovery_child"],
            [2600, 3902, "recovery_child"],
            [3902, 5183, "recovery_child"],
        ]
        journal_key = progress["key"]
        if outcome in ("legacy332", "legacy333"):
            # Recreate an actual older rejection: no candidate state or facts
            # were retained at the failing window. Completed sibling rows survive.
            digest = sha256(request.model_dump_json().encode())
            digest.update(settings.qwen.model_dump_json().encode())
            digest.update(
                b"5f8478e5075e51752184ae416c80bb056199d315ab8daab34e816f77180705bc"
                if outcome == "legacy332"
                else b"854be10b63fd97e8a856b1529449fd7b8b26ca2dd278bb560b170e81315d3abe"
            )
            journal_key = "progress:" + digest.hexdigest()
            rejected = rows["3902"]
            rejected["output"][0].update(status="deferred", issues=[], findings=[])
            rejected["output"][0].pop("semantic_window")
            rejected["output"][1:3] = [{}, {}]
            rejected["output"][3].update(
                semantic_stages={}, semantic_decisions=[], reason_counts={}
            )
            if outcome == "legacy332":
                rejected.pop("retry_epoch", None)
            conn.execute(
                SemanticUnit.__table__.update()
                .where(SemanticUnit.job_id == job["id"], SemanticUnit.unit == "3902")
                .values(payload=rejected)
            )
            conn.execute(
                SemanticUnit.__table__.update()
                .where(SemanticUnit.job_id == job["id"])
                .values(fingerprint=journal_key)
            )
            progress["key"] = journal_key
            progress.update(facts=3, mentions=3, extracted=3)
            if outcome == "legacy332":
                for field in (
                    "retry_pending",
                    "restored_completed",
                    "active_seconds",
                    "active_seconds_partial",
                ):
                    progress.pop(field, None)
            conn.execute(
                ProcessingJob.__table__.update()
                .where(ProcessingJob.id == job["id"])
                .values(semantic_progress=progress)
            )
        elif outcome == "legacy336":
            from genealogy_extraction.compatibility import SEMANTIC_PREVIOUS_IMPLEMENTATIONS

            digest = sha256(request.model_dump_json().encode())
            digest.update(settings.qwen.model_dump_json().encode())
            digest.update(SEMANTIC_PREVIOUS_IMPLEMENTATIONS[0].encode())
            journal_key = "progress:" + digest.hexdigest()
            conn.execute(
                SemanticUnit.__table__.update()
                .where(SemanticUnit.job_id == job["id"])
                .values(fingerprint=journal_key)
            )
            progress["key"] = journal_key
            conn.execute(
                ProcessingJob.__table__.update()
                .where(ProcessingJob.id == job["id"])
                .values(semantic_progress=progress)
            )

    if outcome in ("calls", "cycles"):
        assert retry().status_code == 409
        assert status()["attempt_count"] == 1 and len(posts) == 6
        assert status()["semantic_progress"]["exhausted_reason"] == outcome
        return

    assert retry().status_code == 202
    if outcome in ("restart", "repeat_restart"):

        async def crashed(ctx):
            if outcome == "repeat_restart":
                with pytest.raises(IncompleteExtraction):
                    await handler(ctx)
            else:
                store = SemanticStore(ctx, pool, monotonic() + 8)
                await asyncio.to_thread(store.open, journal_key)
            raise LeaseLost()

        assert not run(run_delivery(deliveries(q)[-1], q.service, crashed))
        with q.engine.begin() as conn:
            conn.execute(
                ProcessingJob.__table__.update()
                .where(ProcessingJob.id == job["id"])
                .values(lease_expires_at=text("CURRENT_TIMESTAMP"))
            )
        assert run(q.service.recover()) == 1
        with q.engine.begin() as conn:
            conn.execute(
                JobOutbox.__table__.update().values(available_at=text("CURRENT_TIMESTAMP"))
            )
        assert status()["attempt_count"] == 2
    if outcome == "cancel":
        cancel_next = True

        async def cancelled(ctx):
            task = asyncio.create_task(handler(ctx))
            try:
                assert await asyncio.to_thread(started.wait, 5)
                await q.service.cancel_semantic(ctx.job_id)
            finally:
                release.set()
            await task

        assert not run(run_delivery(deliveries(q)[-1], q.service, cancelled))
        assert status()["semantic_progress"]["phase"] == "cancelled"
        assert len(posts) == 7
        assert retry().status_code == 202

    completed = run(run_delivery(deliveries(q)[-1], q.service, handler))
    current = status()
    assert current["attempt_count"] == (3 if outcome == "cancel" else 2)
    assert current["semantic_progress"]["restored"] == 4
    assert current["semantic_progress"]["restored_completed"] == 3
    if outcome in ("restart", "repeat_restart", "cancel"):
        assert current["semantic_progress"]["active_seconds_partial"]
    assert (
        current["semantic_progress"]["active_seconds"]
        <= current["semantic_progress"]["seconds"] + 0.1
    )
    if outcome == "tokens":
        assert not completed and len(posts) == 6
        assert current["semantic_progress"]["exhausted_reason"] == "tokens"
        assert retry().status_code == 409
        return
    assert posts[6:] == [[names[-1]]] * (2 if outcome == "cancel" else 1)
    final = results[-1]
    if repeat:
        assert not completed and final.diagnostics.semantic_covered_chars == 3902
        assert current["semantic_progress"]["retry_pending"] == 1
        assert final.facts == results[0].facts
    else:
        assert completed and final.diagnostics.semantic_covered_chars == 5183
        assert current["semantic_progress"]["retry_pending"] == 0
        assert len(final.facts) == 6 and len({fact.id for fact in final.facts}) == 6
        assert all(fact in final.facts for fact in results[0].facts)


def test_semantic_cycle_retains_projection_and_attempt(q, monkeypatch, tmp_path):
    import json
    from time import monotonic

    import httpx
    from genealogy_api import pipeline
    from genealogy_api.models import SemanticUnit
    from genealogy_api.semantic_store import SemanticStore
    from genealogy_extraction.core import ExtractionRequest
    from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool

    doc, job = create(q)
    pool = SemanticPool(
        database=tmp_path / "unused",
        endpoints=[dict(url="http://local.invalid", context_tokens=4096)],
        window_max_chars=128,
        max_calls=1,
        checkpoint_ttl=0,
    )
    settings = q.settings.model_copy(
        update={"qwen": QwenSettings(semantic_pool=pool), "nlp_extraction_mode": "semantic"}
    )
    calls = []

    def handle(req):
        if req.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "mock"})
        if req.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        assert req.url.path == "/v1/chat/completions"
        calls.append(req.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                dict(
                                    people=[[1, "Яков Давыдович Нестеров", "1890-01-05", None]],
                                    parents=[],
                                    marriages=[],
                                    surname_changes=[],
                                )
                            )
                        },
                    }
                ]
            },
        )

    monkeypatch.setattr(
        pipeline,
        "qwen_client",
        lambda _: QwenClient(settings.qwen, transport=httpx.MockTransport(handle)),
    )
    body = "Яков Давыдович Нестеров родился 5 января 1890 года. Сведения из архива."

    async def handler(ctx):
        req = ExtractionRequest(
            source_id="source",
            document_id=doc["id"],
            page_id=ctx.page_ids[0],
            input_version_id="v1",
            document_type="other",
            text="\n\n".join([body] * 4),
        )
        store = SemanticStore(ctx, pool, monotonic() + 10)
        result = await pipeline.bounded_extract_page(req, None, settings, semantic_store=store)
        assert result.diagnostics.semantic_covered_chars == len(req.text)
        assert len(result.facts) == 1
        return HandlerResult(completed=True, stage="extraction")

    for index in range(4):
        old = deliveries(q)[0]
        assert run(run_delivery(old, q.service, handler))
        assert not run(run_delivery(old, q.service, handler))
        state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
        assert state["attempt_count"] == 1 and state["status"] == (
            "completed" if index == 3 else "queued"
        )
        assert "Нестеров" not in str(state) and "progress:" not in str(state)
        assert state["semantic_progress"]["completed"] == index + 1
        assert state["semantic_progress"]["restored"] == index
        assert state["semantic_progress"]["checked_people"] == index + 1
        assert state["semantic_progress"]["checked_claims"] == index + 1
        assert state["semantic_progress"]["metrics"]["generation_calls"] == 1
        assert state["semantic_progress"]["final_facts"] == (1 if index == 3 else None)
        assert len(calls) == index + 1
        if (
            index == 0
            and q.engine.dialect.name == "postgresql"
            and os.getenv("GENEALOGY_TEST_RESTART_GATE")
        ):
            # External harness controls only disposable loopback test instances.
            gate = Path(os.environ["GENEALOGY_TEST_RESTART_GATE"])
            assert q.real_redis
            with q.engine.connect() as conn:
                stamp = conn.scalar(text("select pg_postmaster_start_time()"))
            client = q.transport.connection
            old = client.info("server")["run_id"]
            client.connection_pool.disconnect()
            gate.touch(exist_ok=False)
            for _ in range(120):
                if gate.with_suffix(".ready").is_file():
                    break
                time.sleep(0.5)
            assert gate.with_suffix(".ready").is_file()
            with q.engine.connect() as conn:
                assert stamp != conn.scalar(text("select pg_postmaster_start_time()"))
            assert old != client.info("server")["run_id"]
            assert run(q.service.dispatch_once(q.transport)) == 1
    with q.engine.begin() as c:
        assert not c.scalar(select(func.count()).select_from(SemanticUnit))


def test_semantic_late_release_is_ticket_fenced(q):
    from time import monotonic

    from genealogy_api.semantic_store import SemanticStore
    from genealogy_extraction.qwen import SemanticPool
    from genealogy_extraction.semantic_queue import Admission

    create(q)
    pool = SemanticPool(redis_env="NOT_READ", endpoints=[dict(url="http://local.invalid")])

    async def handler(ctx):
        store = SemanticStore(ctx, pool, monotonic() + 10)
        queue = Admission(pool, store, None, lambda: None)
        host, first = await asyncio.to_thread(queue.acquire, "extract", set(), "first")
        store.enabled = False
        with pytest.raises(LeaseLost):
            await asyncio.to_thread(store.open, "stale")
        assert await asyncio.to_thread(queue.release, host, first)
        current = SemanticStore(ctx, pool, monotonic() + 10)
        new = Admission(pool, current, None, lambda: None)
        _, second = await asyncio.to_thread(new.acquire, "extract", set(), "second")
        assert not await asyncio.to_thread(queue.release, host, first)
        assert (await asyncio.to_thread(new.status))[host]["busy"]
        assert await asyncio.to_thread(new.release, host, second, True, True)
        assert (await asyncio.to_thread(new.status))[host]["quarantined"]
        return await success(ctx)

    assert run(run_delivery(deliveries(q)[0], q.service, handler))


@pytest.mark.parametrize("reason", ["cancel", "lost", "task", "inflight"])
def test_semantic_small_job_recovers_cancelled_slots(q, reason, monkeypatch):
    import json
    from time import monotonic

    import httpx
    from genealogy_api import pipeline
    from genealogy_api.semantic_store import SemanticStore
    from genealogy_extraction.core import ExtractionRequest
    from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool
    from genealogy_extraction.semantic_queue import Admission

    create(q)
    large = deliveries(q)[0]
    create(q)
    (small,) = set(deliveries(q)) - {large}
    pool = SemanticPool(
        redis_env="NOT_READ",
        endpoints=[dict(url=f"http://node{i}.invalid", timeout_seconds=300) for i in range(2)],
        deadline_seconds=2,
        window_max_chars=128,
    )
    settings = q.settings.model_copy(
        update={"qwen": QwenSettings(semantic_pool=pool), "nlp_extraction_mode": "semantic"}
    )
    probes = set()
    generated = []
    pending = set()
    drain = threading.Event()
    both = threading.Event()
    short = threading.Event()

    def handle(req):
        if req.url.path == "/slots":
            probes.add(req.url.host)
            busy = reason == "inflight" and req.url.host == "node0.invalid"
            return httpx.Response(200, json=[{"is_processing": busy}])
        if req.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "short"})
        if req.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        trace = req.extensions["trace"]
        trace("http11.send_request_headers.started", {})
        trace("http11.send_request_body.complete", {})
        if not short.is_set():
            if req.url.host == "node1.invalid":
                trace(
                    "http11.receive_response_headers.complete", {"return_value": (b"HTTP/1.1", 200)}
                )
            pending.add(req.url.host)
            if len(pending) == 2:
                both.set()
            assert drain.wait(8)
        else:
            assert req.url.host in probes
            generated.append(req.url.host)
            trace("http11.receive_response_headers.complete", {"return_value": (b"HTTP/1.1", 200)})
        answer = dict(people=[], parents=[], marriages=[], surname_changes=[])
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]
            },
        )

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(
        pipeline, "qwen_client", lambda _: QwenClient(settings.qwen, transport=transport)
    )

    async def interrupted(ctx):
        store = SemanticStore(ctx, pool, monotonic() + 10)
        if reason == "inflight":
            request = ExtractionRequest(
                source_id="source",
                document_id=ctx.document_id,
                page_id=ctx.page_ids[0],
                input_version_id="v1",
                text=("Длинная запись о семье. " * 4 + "\n\n") * 100,
            )
            task = asyncio.create_task(
                pipeline.bounded_extract_page(request, None, settings, semantic_store=store)
            )
            try:
                assert await asyncio.to_thread(both.wait, 1.5)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            raise LeaseLost()
        await asyncio.to_thread(store.open, "large")
        admission = Admission(pool, store, transport, lambda: None)
        for operation in ("a", "b"):
            await asyncio.to_thread(admission.acquire, "extract", set(), operation)
        if reason == "cancel":
            await q.service.cancel_semantic(ctx.job_id)
        elif reason == "lost":

            def expire_lease():
                with q.engine.begin() as conn:
                    conn.execute(
                        ProcessingJob.__table__.update()
                        .where(ProcessingJob.id == ctx.job_id)
                        .values(lease_expires_at=text("CURRENT_TIMESTAMP"))
                    )

            # A concurrent heartbeat may hold the PostgreSQL row lock. Let
            # its event loop finish instead of blocking it with a sync UPDATE.
            await asyncio.to_thread(expire_lease)
        else:
            with monkeypatch.context() as patch:

                def cancel(*args, **kwargs):
                    raise asyncio.CancelledError

                patch.setattr(pipeline, "extract_page", cancel)
                with pytest.raises(asyncio.CancelledError):
                    await pipeline.bounded_extract_page(None, None, settings, semantic_store=store)
        raise LeaseLost()

    async def next_job(ctx):
        store = SemanticStore(ctx, pool, monotonic() + 5)
        request = ExtractionRequest(
            source_id="source",
            document_id=ctx.document_id,
            page_id=ctx.page_ids[0],
            input_version_id="v1",
            text="Короткая запись о семье.",
        )
        await pipeline.bounded_extract_page(request, None, settings, semantic_store=store)
        return await success(ctx)

    try:
        assert not run(run_delivery(large, q.service, interrupted))
        short.set()
        assert run(run_delivery(small, q.service, next_job))
    finally:
        drain.set()
    assert len(generated) == 1
    if reason == "inflight":
        assert generated == ["node1.invalid"]
        assert probes == {"node1.invalid"}
        assert len(pending) == 2


def test_semantic_crash_fences_old_owner_and_invalidates_changed_input(q):
    from time import monotonic

    from genealogy_api.semantic_store import SemanticStore
    from genealogy_extraction.qwen import SemanticPool

    _, job = create(q)
    crashed = []
    pool = SemanticPool(redis_env="NOT_READ", endpoints=[dict(url="http://local.invalid")])

    async def handler(ctx):
        store = SemanticStore(ctx, pool, monotonic() + 10)
        assert await asyncio.to_thread(store.open, "version-a") == (None, [])
        await asyncio.to_thread(
            store.save, {"0": {"verified": 1}}, [[0, 5]], {"phase": "grounding", "completed": 1}
        )
        crashed.append(ctx)
        raise LeaseLost()

    assert not run(run_delivery(deliveries(q)[0], q.service, handler))
    # Expire only after the old heartbeat has stopped. A stale writer then
    # competes with the replacement attempt, not its own heartbeat task.
    with q.engine.begin() as conn:
        conn.execute(
            ProcessingJob.__table__.update()
            .where(ProcessingJob.id == job["id"])
            .values(lease_expires_at=text("CURRENT_TIMESTAMP"))
        )
    assert run(q.service.recover()) == 1

    async def late_write():
        store = SemanticStore(crashed[0], pool, monotonic() + 10)
        store.key = "version-a"
        with pytest.raises(LeaseLost):
            await asyncio.to_thread(store.save, {"0": {"verified": 0}}, None, {"completed": 0})

    run(late_write())

    async def resume(ctx):
        store = SemanticStore(ctx, pool, monotonic() + 10)
        assert await asyncio.to_thread(store.open, "version-a") == ([[0, 5]], [{"verified": 1}])
        assert await asyncio.to_thread(store.open, "version-b") == (None, [])
        return await success(ctx)

    assert run(run_delivery(deliveries(q)[-1], q.service, resume))


@pytest.mark.parametrize("legacy_index", [0, 1, 2, 3])
def test_previous_journal_is_reused_with_original_fingerprint_and_budget(q, legacy_index):
    from time import monotonic
    from types import SimpleNamespace

    from genealogy_api.semantic_store import SemanticStore
    from genealogy_extraction.core import ExtractionRequest
    from genealogy_extraction.qwen import QwenSettings, SemanticPool
    from genealogy_extraction.semantic_scheduler import Journal

    _, job = create(q)
    pool = SemanticPool(redis_env="NOT_READ", endpoints=[dict(url="http://local.invalid")])

    async def handler(ctx):
        store = SemanticStore(ctx, pool, monotonic() + 10)
        request = ExtractionRequest(
            source_id="source",
            document_id=ctx.document_id,
            page_id=ctx.page_ids[0],
            input_version_id="v1",
            text="Текст.",
        )
        journal = Journal(
            SimpleNamespace(store=store, config=pool, settings=QwenSettings(semantic_pool=pool)),
            request,
        )
        legacy = journal.compatible_keys[legacy_index]
        await asyncio.to_thread(store.open, legacy)
        await asyncio.to_thread(store.reserve, 100, "extract")
        await asyncio.to_thread(
            store.save, {"0": {"verified": 1}}, [[0, 6]], {"phase": "grounding", "completed": 1}
        )
        assert await asyncio.to_thread(store.open, journal.key, journal.compatible_keys) == (
            [[0, 6]],
            [{"verified": 1}],
        )
        assert store.key == legacy != journal.key
        return await success(ctx)

    assert run(run_delivery(deliveries(q)[0], q.service, handler))
    progress = q.client.get(f"/api/v1/jobs/{job['id']}").json()["semantic_progress"]
    assert progress["calls"] == 1 and progress["tokens"] == 100


def test_v337_snapshot_exports_frozen_postgres_data_without_writes(q, monkeypatch):
    from time import monotonic
    from types import SimpleNamespace

    from genealogy_api.models import SemanticUnit
    from genealogy_api.pipeline import IncompleteExtraction
    from genealogy_api.semantic_store import SemanticStore
    from genealogy_extraction.qwen import QwenSettings, SemanticPool

    if q.engine.dialect.name != "postgresql":
        pytest.skip("The acceptance exporter explicitly requires read-only PostgreSQL")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "services/extraction"))
    from export_semantic_v337 import export

    source = "Синтетический текст для проверки." + " " * (
        5183 - len("Синтетический текст для проверки.")
    )
    doc = upload(
        q,
        content=source.encode(),
        filename="synthetic.txt",
        fields={"kind": "other", "title": "Synthetic"},
    ).json()
    job = q.client.post(
        f"/api/v1/documents/{doc['id']}/process", json={"kind": "extraction"}
    ).json()
    pool = SemanticPool(
        redis_env="NOT_READ",
        endpoints=[
            dict(url="http://fixture.invalid:18183"),
            dict(url="http://fixture.invalid:18184"),
        ],
    )

    async def handler(ctx):
        store = SemanticStore(ctx, pool, monotonic() + 10)
        await asyncio.to_thread(store.open, "progress:synthetic")
        await asyncio.to_thread(store.reserve, 100, "extract")
        await asyncio.to_thread(
            store.save, {"0": {"verified": 1}}, [[0, 5183]], {"phase": "grounding"}
        )
        raise IncompleteExtraction()

    assert not run(run_delivery(deliveries(q)[-1], q.service, handler))

    def database_rows():
        with q.engine.connect() as conn:
            return (
                conn.execute(select(ProcessingJob.__table__).where(ProcessingJob.id == job["id"]))
                .mappings()
                .all(),
                conn.execute(
                    select(ProcessingJobAttempt.__table__).where(
                        ProcessingJobAttempt.job_id == job["id"]
                    )
                )
                .mappings()
                .all(),
                conn.execute(select(SemanticUnit.__table__).where(SemanticUnit.job_id == job["id"]))
                .mappings()
                .all(),
            )

    before = database_rows()
    url = q.engine.url
    settings = q.settings.model_copy(
        update={
            "postgres_host": url.host,
            "postgres_port": url.port,
            "postgres_db": url.database,
            "postgres_user": url.username,
            "postgres_schema": q.args["options"].split("=", 1)[1],
            "qwen": QwenSettings(semantic_pool=pool),
        }
    )
    args = SimpleNamespace(
        target_job=job["id"],
        target_version=None,
        reference_job=None,
        reference_version=None,
        check_idle=False,
    )
    snapshot = export(settings, args)
    assert snapshot["target"]["request"]["text"] == source
    assert snapshot["target"]["journal"]["fingerprint"] == "progress:synthetic"
    assert snapshot["target"]["journal"]["rows"] == {"0": {"verified": 1}}
    assert (
        snapshot["target"]["journal"]["calls"] == 1
        and snapshot["target"]["journal"]["tokens"] == 100
    )
    assert database_rows() == before
    with q.engine.begin() as conn:
        conn.execute(
            ProcessingJob.__table__.update()
            .where(ProcessingJob.id == job["id"])
            .values(input_version_ids=None)
        )
    before_unfrozen = database_rows()
    assert export(settings, args)["target"]["request"] == snapshot["target"]["request"]
    assert database_rows() == before_unfrozen


@pytest.mark.parametrize("running", [True, False])
def test_semantic_cancellation_revokes_lease_and_delivery(q, running):
    _, job = create(q)
    token = run(q.service.claim(deliveries(q)[0]))[-1]
    with q.engine.begin() as c:
        c.execute(
            ProcessingJob.__table__.update()
            .where(ProcessingJob.id == job["id"])
            .values(semantic_progress={"phase": "grounding", "completed": 2})
        )
    if not running:
        assert run(q.service.continue_semantic(job["id"], token))
    response = q.client.post(f"/api/v1/jobs/{job['id']}/cancel")
    assert response.status_code == 200
    assert response.json()["semantic_progress"]["phase"] == "cancelled"
    assert not run(q.service.continue_semantic(job["id"], token))
    assert not run(q.service.claim(deliveries(q)[0]))
    assert not run(
        q.service.finish(job["id"], token, result=HandlerResult(completed=True, stage="extraction"))
    )


def test_relationship_cancellation_fences_old_worker_and_preserves_semantic_budget(q):
    from types import SimpleNamespace

    from genealogy_api.processing import LeaseLost
    from genealogy_api.services.relationships import RelationshipService

    doc, job = create(q)
    token = run(q.service.claim(deliveries(q)[0]))[-1]
    run(q.service.heartbeat(job["id"], token, "relationships"))
    with q.engine.begin() as c:
        c.execute(
            ProcessingJob.__table__.update()
            .where(ProcessingJob.id == job["id"])
            .values(
                semantic_progress={"phase": "completed", "exhausted_reason": "calls", "calls": 6},
                relationship_progress={
                    "phase": "running",
                    "scope": "document",
                    "groups_completed": 1,
                    "groups_total": 2,
                },
            )
        )
    cancelled = q.client.post(f"/api/v1/jobs/{job['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    state = cancelled.json()
    assert state["attempts"][0]["failure_code"] == "RELATIONSHIPS_CANCELLED"
    assert state["relationship_progress"]["phase"] == "cancelled"
    assert state["relationship_progress"]["groups_completed"] == 1
    assert state["semantic_progress"]["calls"] == 6
    with pytest.raises(LeaseLost):
        run(q.service.heartbeat(job["id"], token, "relationships"))
    retried = q.client.post(f"/api/v1/jobs/{job['id']}/retry")
    assert retried.status_code == 202, retried.text
    assert retried.json()["attempt_count"] == 2
    assert retried.json()["semantic_progress"]["calls"] == 6
    assert run(q.service.claim(deliveries(q)[-1]))[-1] != token
    stale = SimpleNamespace(
        results=SimpleNamespace(queue=q.service),
        job_id=job["id"],
        document_id=doc["id"],
        execution_token=token,
        attempt_id=state["attempts"][0]["id"],
    )
    with pytest.raises(LeaseLost):
        run(RelationshipService(q.database, q.settings).begin_stage(stale, "document"))


def test_semantic_stall_guard_and_uncommitted_save(q):
    from time import monotonic

    from genealogy_api.semantic_store import SemanticStore
    from genealogy_extraction.qwen import SemanticPool
    from genealogy_extraction.semantic_resume import ContinueSemantic

    _, job = create(q)
    pool = SemanticPool(
        redis_env="NOT_READ", endpoints=[dict(url="http://local.invalid")], max_stalled_cycles=1
    )

    async def stalled(ctx):
        store = SemanticStore(ctx, pool, monotonic() + 10)
        assert await asyncio.to_thread(store.open, "scope") == (None, [])

        async def abort(session, data, now):
            from genealogy_api.models import SemanticUnit

            data["completed"] = 99
            session.add(
                SemanticUnit(
                    job_id=ctx.job_id, fingerprint="scope", unit="0", payload={"verified": 1}
                )
            )
            await session.flush()
            raise RuntimeError("interrupted")

        with pytest.raises(RuntimeError, match="interrupted"):
            await asyncio.to_thread(store.transact, abort)
        raise ContinueSemantic()

    assert run(run_delivery(deliveries(q)[0], q.service, stalled))
    state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert (
        state["semantic_progress"]["completed"] == 0 and state["semantic_progress"]["stalls"] == 1
    )
    from genealogy_api.models import SemanticUnit

    with q.engine.begin() as conn:
        assert not conn.scalar(select(func.count()).select_from(SemanticUnit))
        conn.execute(JobOutbox.__table__.update().values(available_at=text("CURRENT_TIMESTAMP")))
    assert not run(run_delivery(deliveries(q)[0], q.service, stalled))
    state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
    assert state["attempt_count"] == 1
    assert state["attempts"][0]["failure_code"] == "SEMANTIC_EXHAUSTED"


def test_semantic_42_progress_inside_window(q, monkeypatch, tmp_path):
    """A packet can be the only durable progress in one queue delivery."""
    import json
    from time import monotonic

    import httpx
    from genealogy_api import pipeline
    from genealogy_api.semantic_store import SemanticStore
    from genealogy_extraction.core import ExtractionRequest
    from genealogy_extraction.qwen import QwenClient, QwenSettings, SemanticPool

    doc, job = create(q)
    pool = SemanticPool(
        database=tmp_path / "unused",
        endpoints=[dict(url="http://local.invalid")],
        max_calls=1,
        max_stalled_cycles=1,
    )
    settings = q.settings.model_copy(
        update={
            "qwen": QwenSettings(semantic_pool=pool, semantic_version="4.2"),
            "nlp_extraction_mode": "semantic",
            "processing_timeout_seconds": 10,
        }
    )
    q.app.state.settings = q.service.settings = settings
    calls = []

    def handle(req):
        if req.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "mock"})
        if req.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        assert req.url.path == "/v1/chat/completions"
        body = json.loads(req.content)
        calls.append(body["messages"][0]["content"])
        vote = {"uncertain" if len(calls) == 1 else "confirmed": ["F1"]}
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(vote)}}]},
        )

    monkeypatch.setattr(
        pipeline,
        "qwen_client",
        lambda _: QwenClient(settings.qwen, transport=httpx.MockTransport(handle)),
    )
    results = []

    async def handler(ctx):
        req = ExtractionRequest(
            source_id="source",
            document_id=doc["id"],
            page_id=ctx.page_ids[0],
            input_version_id="v1",
            document_type="other",
            text="Виктор Ильич Мишин родился 12 марта 1877 года.",
        )
        store = SemanticStore(ctx, pool, monotonic() + 10)
        results.append(
            await pipeline.bounded_extract_page(req, None, settings, semantic_store=store)
        )
        return HandlerResult(completed=True, stage="extraction")

    for status in ("queued", "completed"):
        assert run(run_delivery(deliveries(q)[0], q.service, handler))
        state = q.client.get(f"/api/v1/jobs/{job['id']}").json()
        assert state["status"] == status and state["attempt_count"] == 1
        assert not state["semantic_progress"].get("stalls")
    assert len(calls) == 2 and calls[0] != calls[1]
    assert len(results) == 1 and len(results[0].facts) == 1

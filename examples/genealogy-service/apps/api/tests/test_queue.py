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

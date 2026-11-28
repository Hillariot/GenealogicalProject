"""A real PostgreSQL regression for the worker's DOCX publication and heartbeat."""

import asyncio
from threading import Event

import pytest
from genealogy_api.models import ArtifactVersion, Document, ProcessingJob
from genealogy_api.pipeline import extract_page, process
from genealogy_api.processing import HandlerResult
from genealogy_api.repositories.queue import QueueRepository
from genealogy_api.services.matches import prepare_records
from genealogy_api.worker import run_delivery
from genealogy_extraction import BaselineExtractor
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from test_database import empty_store as empty_store
from test_database import store as store
from test_imp01_imports import docx, results
from test_queue import deliveries, run
from test_results import make_payload, start
from test_results import q as q
from test_results import r as r
from test_results import redis_endpoint as redis_endpoint
from test_uploads import api as api
from test_uploads import upload


@pytest.mark.parametrize("empty_store", ["postgres"], indirect=True)
def test_docx_worker_renews_lease_during_extraction_and_locked_publication(r, monkeypatch):
    r.settings = r.service.settings = r.app.state.settings = r.settings.model_copy(
        update={
            "job_heartbeat_seconds": 0.1,
            "nlp_extraction_enabled": True,
            "job_lease_seconds": 3,
            "processing_timeout_seconds": 15,
        }
    )
    monkeypatch.setattr(
        "genealogy_api.pipeline.extraction_provider", lambda settings: BaselineExtractor()
    )

    def unexpected_ocr(*args):
        pytest.fail("A DOCX upload must use its saved source text")

    monkeypatch.setattr("genealogy_api.pipeline.recognize_page", unexpected_ocr)
    upload_response = upload(r, content=docx(), filename="archive.docx")
    assert upload_response.status_code == 201, upload_response.text
    document = upload_response.json()
    request = r.client.post(
        f"/api/v1/documents/{document['id']}/process", json={"kind": "integration"}
    )
    assert request.status_code == 202, request.text
    job_id = request.json()["id"]
    (delivery,) = deliveries(r)

    extracting, indexing, release_extractor, release_index = (Event() for _ in range(4))

    def slow_extract(*args, **kwargs):
        extracting.set()
        assert release_extractor.wait(8)
        return extract_page(*args, **kwargs)

    def slow_index(*args):
        indexing.set()
        assert release_index.wait(8)
        return prepare_records(*args)

    monkeypatch.setattr("genealogy_api.pipeline.extract_page", slow_extract)
    monkeypatch.setattr("genealogy_api.services.matches.prepare_records", slow_index)

    # Keep this real PostgreSQL statement timeout short so the regression fails quickly.
    @event.listens_for(r.database.engine.sync_engine, "begin")
    def short_timeout(connection):
        connection.exec_driver_sql("SET LOCAL statement_timeout = '400ms'")

    original_heartbeat = r.service.heartbeat
    cancelled = []

    async def heartbeat(*args, **kwargs):
        try:
            return await original_heartbeat(*args, **kwargs)
        except OperationalError as exc:
            cancelled.append((exc.orig.sqlstate, exc.statement))
            raise

    monkeypatch.setattr(r.service, "heartbeat", heartbeat)

    async def stamp():
        async with r.database.transaction() as session:
            return await session.scalar(
                select(ProcessingJob.heartbeat_at).where(ProcessingJob.id == job_id)
            )

    async def exercise():
        task = asyncio.create_task(run_delivery(delivery, r.service, process))
        try:
            assert await asyncio.to_thread(extracting.wait, 5)
            first = await stamp()
            async with asyncio.timeout(3):
                while (await stamp()) <= first:
                    await asyncio.sleep(0.03)
            release_extractor.set()
            assert await asyncio.to_thread(indexing.wait, 6)

            # Index preparation is inside the publication transaction. Confirm it really
            # owns the document lock and the extraction is invisible to other sessions.
            async with r.database.transaction() as session:
                assert not await session.scalar(
                    select(ArtifactVersion.id).where(
                        ArtifactVersion.document_id == document["id"],
                        ArtifactVersion.artifact_kind == "extraction",
                    )
                )
            with pytest.raises(OperationalError) as exc:
                async with r.database.transaction() as session:
                    await session.execute(
                        select(Document.id)
                        .where(Document.id == document["id"])
                        .with_for_update(nowait=True)
                    )
            assert exc.value.orig.sqlstate == "55P03"
            previous = await stamp()
            await asyncio.sleep(0.65)
            assert not cancelled, cancelled
            assert not task.done()
            assert (await stamp()) > previous
        finally:
            release_extractor.set()
            release_index.set()
            completed = await task
        assert completed is True
        assert not await run_delivery(delivery, r.service, process)

    run(exercise())
    dto = r.client.get(f"/api/v1/jobs/{job_id}").json()
    assert (dto["status"], dto["stage"], dto["attempt_count"]) == ("completed", "extraction", 1)
    artifacts = results(r, document["id"])
    assert set(artifacts) == {"source_text", "extraction"}
    extracted = artifacts["extraction"]
    assert extracted["parent_version_id"] == artifacts["source_text"]["id"]
    data = extracted["payload"]["data"]
    assert data["mentions"][0]["name"]["value"] == "Петров Иван Петрович"
    assert any(
        fact["predicate"] == "birth_date" and fact["value"]["value"] == "1860"
        for fact in data["facts"]
    )
    with r.engine.connect() as connection:
        revisions = connection.scalars(
            select(ArtifactVersion.id).where(
                ArtifactVersion.document_id == document["id"],
                ArtifactVersion.artifact_kind == "extraction",
            )
        ).all()
    assert revisions == [extracted["id"]]


@pytest.mark.parametrize("empty_store", ["postgres"], indirect=True)
def test_heartbeat_publication_and_finish_release_contended_locks(r, monkeypatch):
    _, context = start(r)
    page_id = context.page_ids[0]
    data = make_payload(r, context, page_id)
    final = HandlerResult(completed=True, stage="recognition")
    lock_document = QueueRepository.lock_document
    job_for_update = QueueRepository.job_for_update

    async def exercise():
        document_locked = asyncio.Event()
        publish_result = asyncio.Event()
        heartbeat_locked = asyncio.Event()
        renew_lease = asyncio.Event()
        publisher_waits_for_job = asyncio.Event()
        finisher_waits_for_document = asyncio.Event()
        publisher = pulse = finisher = None

        async def observed_document_lock(repo, document_id):
            task = asyncio.current_task()
            if task is finisher:
                finisher_waits_for_document.set()
            document = await lock_document(repo, document_id)
            if task is publisher and not document_locked.is_set():
                document_locked.set()
                await publish_result.wait()
            return document

        async def observed_job_lock(repo, job_id):
            task = asyncio.current_task()
            if task is publisher:
                publisher_waits_for_job.set()
            locked = await job_for_update(repo, job_id)
            if task is pulse:
                heartbeat_locked.set()
                await renew_lease.wait()
            return locked

        monkeypatch.setattr(QueueRepository, "lock_document", observed_document_lock)
        monkeypatch.setattr(QueueRepository, "job_for_update", observed_job_lock)
        try:
            async with asyncio.timeout(10):
                publisher = asyncio.create_task(
                    r.results.publish(context, page_id, "recognition", data)
                )
                await document_locked.wait()
                pulse = asyncio.create_task(
                    r.service.heartbeat(context.job_id, context.execution_token)
                )
                await heartbeat_locked.wait()
                finisher = asyncio.create_task(
                    r.service.finish(context.job_id, context.execution_token, result=final)
                )
                await finisher_waits_for_document.wait()
                publish_result.set()
                await publisher_waits_for_job.wait()
                assert all(not task.done() for task in (publisher, pulse, finisher))
                renew_lease.set()
                payload, _, finished = await asyncio.gather(publisher, pulse, finisher)
                assert finished is True
                return payload
        finally:
            publish_result.set()
            renew_lease.set()
            tasks = [task for task in (publisher, pulse, finisher) if task is not None]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    saved = run(exercise())
    artifact = run(r.results.get(context.document_id, saved["artifact_version_id"]))
    assert artifact.payload["data"]["status"] == "completed"
    assert run(r.service.get(context.job_id)).status == "completed"

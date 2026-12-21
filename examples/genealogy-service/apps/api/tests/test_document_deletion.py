"""FIX-02 deletion on disposable DB/FS; real constraints, no production inputs."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
from genealogy_api.deletion_models import DocumentDeletion, DocumentPurgeScope, PendingFileDeletion
from genealogy_api.models import (
    ArtifactVersion,
    Base,
    Document,
    DocumentPage,
    JobOutbox,
    MatchingMention,
    MatchingRecord,
    ProcessingJob,
    RelationRun,
    StoredFile,
    User,
)
from genealogy_api.processing import HandlerResult, LeaseLost
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.auth import Principal
from genealogy_api.services.document_deletion import DocumentDeletionService
from genealogy_api.worker import run_delivery
from sqlalchemy import event, func, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import pair, seed_page
from test_queue import create, deliveries, run
from test_queue import q as q
from test_queue import redis_endpoint as redis_endpoint
from test_relationships import TEXT, parent
from test_results import context, make_payload
from test_results import r as r
from test_uploads import api as api
from test_uploads import count, objects, upload


def remove(api, document_id):
    return api.client.delete("/api/v1/documents/" + document_id)


def snapshot(api, document_id):
    with api.engine.connect() as c:
        return c.execute(select(Document).where(Document.id == document_id)).first()


def test_delete_pages_originals_and_repeat_without_touching_other_document(api):
    first = upload(api).json()
    other = upload(api).json()
    added = upload(api, url=f"/api/v1/documents/{first['id']}/pages", fields={"page_number": "2"})
    assert added.status_code == 201
    other_before = api.client.get("/api/v1/documents/" + other["id"]).json()
    other_bytes = api.client.get(other["pages"][0]["image_url"]).content
    response = remove(api, first["id"])
    assert response.status_code == 200, response.text
    assert response.json() == {
        "document_id": first["id"],
        "deleted": True,
        "cleanup_pending": False,
    }
    assert api.client.get("/api/v1/documents/" + first["id"]).status_code == 404
    assert api.client.get(first["pages"][0]["image_url"]).status_code == 404
    assert api.client.get("/api/v1/documents").json()["total"] == 1
    assert api.client.get("/api/v1/documents/" + other["id"]).json() == other_before
    assert api.client.get(other["pages"][0]["image_url"]).content == other_bytes
    assert count(api, DocumentPage) == count(api, StoredFile) == len(objects(api)) == 1
    assert count(api, DocumentPurgeScope) == count(api, PendingFileDeletion) == 0
    assert remove(api, first["id"]).json() == response.json()
    assert remove(api, "never-existed").status_code == 404
    with api.engine.begin() as c:
        # PostgreSQL RAISE EXCEPTION reports P0001, SQLite RAISE(ABORT)
        # reports an integrity violation. Require the exact tombstone trigger.
        error = DBAPIError if c.dialect.name == "postgresql" else IntegrityError
        with pytest.raises(error, match="deleted document ID cannot be reused") as raised:
            c.execute(
                Document.__table__.insert().values(
                    id=first["id"], kind="other", title="Must not resurrect"
                )
            )
        if c.dialect.name == "postgresql":
            assert raised.value.orig.sqlstate == "P0001"


def test_permissions_and_cookie_csrf_are_checked_before_deletion(api):
    doc = upload(api).json()
    token = api.client.headers.pop("Authorization")
    assert remove(api, doc["id"]).status_code == 401
    api.client.headers["Authorization"] = token
    with api.engine.begin() as c:
        c.execute(update(User).values(role="viewer"))
    assert remove(api, doc["id"]).status_code == 403
    with api.engine.begin() as c:
        c.execute(update(User).values(role="researcher"))
    from test_fix01 import browser_login

    session = browser_login(api).json()
    assert remove(api, doc["id"]).status_code == 403
    assert (
        api.client.delete(
            "/api/v1/documents/" + doc["id"], headers={"X-CSRF-Token": "forged"}
        ).status_code
        == 403
    )
    assert snapshot(api, doc["id"]) is not None
    result = api.client.delete(
        "/api/v1/documents/" + doc["id"], headers={"X-CSRF-Token": session["csrf_token"]}
    )
    assert result.status_code == 200


def test_ocr_extraction_indexes_relationship_history_and_blobs_removed(matching):
    m = matching
    page, pid, detail = parent(m)
    response = remove(m, page["document_id"])
    assert response.status_code == 200, response.text
    assert response.json()["cleanup_pending"] is False
    for name in [
        "documents",
        "document_pages",
        "stored_files",
        "artifact_versions",
        "artifact_payloads",
        "processing_jobs",
        "processing_job_attempts",
        "job_outbox",
        "matching_mentions",
        "matching_records",
        "matching_keys",
        "matching_pages",
        "relation_runs",
        "relation_proposals",
        "relation_revisions",
        "relation_dependencies",
        "relation_evidence",
        "relation_decisions",
        "search_pages",
        "search_mentions",
        "search_text_chunks",
    ]:
        with m.engine.connect() as c:
            assert c.scalar(select(func.count()).select_from(Base.metadata.tables[name])) == 0, name
    assert not objects(m)
    assert not list(m.settings.result_storage_root.glob("json_*"))
    assert m.client.get("/api/v1/relationships/" + pid).status_code == 404
    assert (
        m.client.get(
            f"/api/v1/documents/{page['document_id']}/results/{page['text_id']}"
        ).status_code
        == 404
    )


def test_other_document_mentions_facts_and_blobs_survive_match_unlink(matching):
    m = matching
    a, b, pair_id = pair(m)
    # Create actual cross-document suggestions and their immutable evidence.
    assert m.client.get("/api/v1/matches/" + pair_id).status_code == 200
    with m.engine.connect() as c:
        before = c.execute(
            select(MatchingRecord).where(MatchingRecord.document_id == b["document_id"])
        ).all()
        mentions = list(
            c.scalars(select(MatchingMention.id).where(MatchingMention.page_id == b["page_id"]))
        )
    remaining_payload = m.client.get(
        f"/api/v1/documents/{b['document_id']}/results/{b['extraction_id']}"
    ).json()
    result = remove(m, a["document_id"])
    assert result.status_code == 200, result.text
    with m.engine.connect() as c:
        assert (
            c.execute(
                select(MatchingRecord).where(MatchingRecord.document_id == b["document_id"])
            ).all()
            == before
        )
        assert (
            list(
                c.scalars(select(MatchingMention.id).where(MatchingMention.page_id == b["page_id"]))
            )
            == mentions
        )
    assert (
        m.client.get(f"/api/v1/documents/{b['document_id']}/results/{b['extraction_id']}").json()
        == remaining_payload
    )
    assert m.client.get("/api/v1/documents/" + b["document_id"]).status_code == 200


def test_shared_blob_is_retained_for_other_document(api):
    a = upload(api).json()
    b = upload(api).json()
    shared_id = a["pages"][0]["original_file"]["id"]
    with api.engine.begin() as c:
        c.execute(
            update(DocumentPage)
            .where(DocumentPage.id == b["pages"][0]["id"])
            .values(original_file_id=shared_id)
        )
    original = api.client.get(b["pages"][0]["image_url"]).content
    result = remove(api, a["id"])
    assert result.status_code == 200, result.text
    assert api.client.get(b["pages"][0]["image_url"]).content == original
    with api.engine.connect() as c:
        assert c.scalar(select(StoredFile.id).where(StoredFile.id == shared_id)) == shared_id


@pytest.mark.parametrize("running", [False, True])
def test_queued_and_claimed_delivery_cannot_publish_or_resurrect_after_delete(r, running):
    doc, job = create(r)
    delivery = deliveries(r)[0]
    claimed = run(r.service.claim(delivery)) if running else None
    ctx = context(r, claimed) if claimed else None
    payload = make_payload(r, ctx, ctx.page_ids[0]) if ctx else None
    result = remove(r, doc["id"])
    assert result.status_code == 200, result.text
    assert run(r.service.claim(delivery)) is None
    if ctx:
        with pytest.raises(LeaseLost):
            run(r.results.publish(ctx, ctx.page_ids[0], "recognition", payload))
        assert (
            run(
                r.service.finish(
                    ctx.job_id,
                    ctx.execution_token,
                    result=HandlerResult(completed=True, stage="recognition"),
                )
            )
            is False
        )
        with pytest.raises(LeaseLost):
            run(r.service.heartbeat(ctx.job_id, ctx.execution_token))
    assert (
        count(r, Document)
        == count(r, ProcessingJob)
        == count(r, JobOutbox)
        == count(r, ArtifactVersion)
        == 0
    )
    assert count(r, DocumentDeletion) == 1


def test_running_worker_late_result_is_fenced(r):
    doc, job = create(r)
    delivery = deliveries(r)[0]
    actor = Principal("api-researcher", "api-researcher", "researcher", "test-only")

    async def exercise():
        started = asyncio.Event()
        release = asyncio.Event()

        async def handler(ctx):
            started.set()
            await release.wait()
            await ctx.report_stage("recognition")
            return HandlerResult(completed=True, stage="recognition")

        task = asyncio.create_task(run_delivery(delivery, r.service, handler))
        await started.wait()
        result = await DocumentDeletionService(r.database, r.storage, r.settings).delete(
            doc["id"], actor
        )
        release.set()
        assert result["deleted"] and not await task

    run(exercise())
    assert count(r, Document) == count(r, ArtifactVersion) == 0


def test_cleanup_failure_is_durable_and_repeated_delete_retries_only_owned_files(api, monkeypatch):
    doc = upload(api).json()
    original = objects(api)[0]
    original_bytes = original.read_bytes()
    real = api.storage.remove

    def fail(_):
        raise ServiceError(503, "test storage unavailable")

    monkeypatch.setattr(api.storage, "remove", fail)
    result = remove(api, doc["id"])
    assert result.status_code == 200 and result.json()["cleanup_pending"] is True
    assert original.read_bytes() == original_bytes and count(api, PendingFileDeletion) == 1
    assert snapshot(api, doc["id"]) is None
    monkeypatch.setattr(api.storage, "remove", real)
    result = remove(api, doc["id"])
    assert result.status_code == 200 and result.json()["cleanup_pending"] is False
    assert not original.exists() and count(api, PendingFileDeletion) == 0


def test_db_failure_rolls_back_data_and_does_not_unlink_files(matching):
    m = matching
    page = seed_page(m, "Петров Иван Петрович родился 1860 года")
    before = {
        p: p.read_bytes() for p in [*objects(m), *m.settings.result_storage_root.glob("json_*")]
    }

    def fail(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("DELETE FROM documents"):
            raise IntegrityError("simulated conflict", {}, Exception("test-only"))

    event.listen(m.engine, "before_cursor_execute", fail)
    # Async engine has its own event target for actual HTTP transactions.
    event.listen(m.database.engine.sync_engine, "before_cursor_execute", fail)
    try:
        result = remove(m, page["document_id"])
        assert result.status_code == 409, result.text
    finally:
        event.remove(m.engine, "before_cursor_execute", fail)
        event.remove(m.database.engine.sync_engine, "before_cursor_execute", fail)
    assert snapshot(m, page["document_id"]) is not None
    assert count(m, DocumentDeletion) == count(m, DocumentPurgeScope) == 0
    assert all(path.read_bytes() == data for path, data in before.items())
    assert remove(m, page["document_id"]).status_code == 200


def test_ambiguous_shared_analysis_is_preserved_and_deletion_is_refused(matching):
    m = matching
    a = seed_page(m, TEXT)
    b = seed_page(m, TEXT)
    response = m.client.post(
        "/api/v1/relationships/infer", json={"mention_ids": [a["mention_id"], b["mention_id"]]}
    )
    assert response.status_code == 200, response.text
    before = count(m, RelationRun)
    result = remove(m, a["document_id"])
    assert result.status_code == 409, result.text
    assert "общими генеалогическими" in result.json()["error"]
    assert count(m, Document) == 2 and count(m, RelationRun) == before
    assert count(m, DocumentDeletion) == 0


def test_concurrent_repeat_is_idempotent(api):
    doc = upload(api).json()
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: remove(api, doc["id"]), range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    assert count(api, DocumentDeletion) == 1 and count(api, Document) == 0


def test_cleanup_cannot_follow_forged_path_or_remove_unrelated_file(api, tmp_path):
    doc = upload(api).json()
    victim = tmp_path / "unrelated"
    victim.write_bytes(b"keep")
    with api.engine.begin() as c:
        c.execute(update(StoredFile).values(storage_key="../unrelated"))
    result = remove(api, doc["id"])
    assert result.status_code == 200 and result.json()["cleanup_pending"] is True
    assert victim.read_bytes() == b"keep"
    assert count(api, PendingFileDeletion) == 1


def test_concurrent_documents_sharing_a_blob_retire_it_only_after_last_reference(api):
    a = upload(api).json()
    b = upload(api).json()
    shared_id = a["pages"][0]["original_file"]["id"]
    with api.engine.begin() as c:
        c.execute(
            update(DocumentPage)
            .where(DocumentPage.id == b["pages"][0]["id"])
            .values(original_file_id=shared_id)
        )
        key = c.scalar(select(StoredFile.storage_key).where(StoredFile.id == shared_id))
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda doc: remove(api, doc["id"]), [a, b]))
    assert [r.status_code for r in responses] == [200, 200]
    assert count(api, Document) == 0
    with api.engine.connect() as c:
        assert c.scalar(select(StoredFile.id).where(StoredFile.id == shared_id)) is None
    assert not (api.root / key).exists()

"""Upload, process, index and retrieve cited evidence through ASGI with local fixtures."""

from unittest.mock import AsyncMock

import pytest
from genealogy_api.models import SearchPageIndex
from genealogy_api.pipeline import process
from genealogy_api.routes import archive_search
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.archive_search import ArchiveSearchService
from genealogy_api.worker import run_delivery
from genealogy_extraction import BaselineExtractor
from genealogy_search import backend_person_search, combined_search
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from test_database import empty_store as empty_store
from test_database import store as store
from test_extraction_pipeline import artifacts, configure, document, execute
from test_queue import deliveries, run
from test_relationships import TEXT
from test_results import api as api
from test_results import q as q
from test_results import r as r
from test_uploads import image_bytes, upload

pytestmark = pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)

PAGE_TEXT = f"{TEXT}\nСидоров Иван Иванович родился 1860 года."


@pytest.fixture
def redis_endpoint():
    return None, False  # The inherited queue fixture uses in-memory FakeRedis.


def use_baseline(r, tmp_path, monkeypatch, *, texts):
    configure(r, tmp_path, monkeypatch, texts=texts)
    # Existing deterministic extractor. This test exercises data flow, independently of NER.
    monkeypatch.setattr("genealogy_api.pipeline.person_extractor", BaselineExtractor)


def search_from_local_index(r, monkeypatch):
    service = ArchiveSearchService(r.database, r.settings)
    load_page = backend_person_search(service.results).load_page

    async def search(query, *, cursor):
        # Replace PostgreSQL candidate selection only. Resolve and rank real indexed artifacts.
        async with r.database.transaction() as session:
            rows = (
                await session.execute(
                    select(SearchPageIndex.__table__).where(SearchPageIndex.current.is_(True))
                )
            ).mappings()
            pages = [await load_page(session, row) for row in rows]
        return combined_search(pages, query, cursor=cursor)

    monkeypatch.setattr(service.engine, "search", search)
    monkeypatch.setattr(archive_search, "service", lambda request: service)
    return service


def test_processing_search_and_original_share_immutable_evidence(r, tmp_path, monkeypatch):
    use_baseline(r, tmp_path, monkeypatch, texts=[PAGE_TEXT])
    doc = document(r, replay=False)
    job_id, delivery = execute(r, doc, kind="integration")
    assert r.client.get(f"/api/v1/jobs/{job_id}").json()["stage"] == "relationships"

    page = r.client.get(f"/api/v1/documents/{doc['id']}/structured").json()["pages"][0]
    assert page["status"] == "available"
    assert len(page["mentions"]) == 3
    fact = next(f for f in page["facts"] if f["predicate"] == "birth_date")
    assert fact["value"]["value"] == "1860"
    relations = r.client.get("/api/v1/relationships?include_low_confidence=true").json()["items"]
    parent = next(relation for relation in relations if relation["type"] == "parent")
    assert parent["status"] == "proposed"
    assert {ref["input_version_id"] for ref in parent["source_refs"]} == {page["input_version_id"]}
    assert {ref["page_id"] for ref in fact["source_refs"]} == {page["page_id"]}
    versions = artifacts(r, doc)
    assert versions["total"] == 2
    recognition = next(item for item in versions["artifacts"] if item["kind"] == "recognition")
    assert recognition["payload"]["data"]["text"] == PAGE_TEXT
    assert page["input_version_id"] == recognition["id"]

    service = search_from_local_index(r, monkeypatch)
    query = {
        "name": {"surname": "Сидоров"},
        "sources": [{"field": "document_id", "value": doc["id"]}],
    }
    response = r.client.post("/api/v1/archive-search", json=query)
    assert response.status_code == 200, response.text
    (hit,) = response.json()["items"]
    evidence = hit["evidence"]
    assert evidence["quote"] == "Сидоров Иван Иванович"
    assert evidence["input_version_id"] == recognition["id"]
    assert evidence["page_id"] == page["page_id"]
    assert r.client.get(evidence["text_url"]).json() == recognition
    assert r.client.get(evidence["image_url"]).content == image_bytes()
    assert r.client.get(hit["extraction_url"]).json()["id"] == page["artifact_version_id"]
    assert r.client.get(hit["document_api_url"]).json()["id"] == doc["id"]

    # The archive can change between candidate selection and source hydration.
    monkeypatch.setattr(service, "coordinates", AsyncMock(side_effect=ServiceError(404, "gone")))
    assert r.client.post("/api/v1/archive-search", json=query).status_code == 409
    assert not run(run_delivery(delivery, r.service, process))
    assert artifacts(r, doc) == versions


@pytest.mark.parametrize("active_kind", ["running_integration", "queued_extraction"])
def test_auto_upload_during_another_job_gets_ocr(r, tmp_path, monkeypatch, active_kind):
    use_baseline(r, tmp_path, monkeypatch, texts=[PAGE_TEXT, "Историческая опись."])
    doc = document(r, replay=False)
    if active_kind == "queued_extraction":
        execute(r, doc, kind="integration")
    kind = "integration" if active_kind == "running_integration" else "extraction"
    active = r.client.post(f"/api/v1/documents/{doc['id']}/process", json={"kind": kind})
    assert active.status_code == 202, active.text
    delivery = deliveries(r)[-1]
    settings = r.settings.model_copy(update={"auto_process_uploads": True})
    r.settings = r.service.settings = r.app.state.settings = settings

    def add_page():
        added = upload(r, url=f"/api/v1/documents/{doc['id']}/pages", fields={"page_number": "2"})
        assert added.status_code == 201, added.text

    async def handle(context):
        if active_kind == "running_integration":
            await run_in_threadpool(add_page)
        return await process(context)

    if active_kind == "queued_extraction":
        add_page()
    assert run(run_delivery(delivery, r.service, handle))
    jobs = r.client.get(f"/api/v1/documents/{doc['id']}/jobs").json()
    (followup,) = [job for job in jobs if job["status"] == "queued"]
    assert followup["kind"] == "integration"
    assert run(run_delivery(deliveries(r)[-1], r.service, process))
    state = r.client.get(f"/api/v1/documents/{doc['id']}/structured").json()
    assert len(state["pages"]) == 2
    assert all(page["status"] == "available" for page in state["pages"])

"""Persistent search tests. PostgreSQL cases use only the existing loopback *_test fixture."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from genealogy_api.models import (
    ArtifactPayload,
    ArtifactVersion,
    Document,
    SearchBackfill,
    SearchMentionIndex,
    SearchPageIndex,
    SearchTextChunk,
)
from genealogy_api.services.search_index import SearchIndexService, refresh_page
from sqlalchemy import func, select, text, update
from test_database import config
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import seed_page
from test_queue import q as q
from test_queue import redis_endpoint as redis_endpoint
from test_queue import run
from test_results import make_payload, start
from test_results import r as r
from test_structured import body, page, post
from test_uploads import api as api


def pg_only(engine):
    if engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL assertion; SQLite is not PostgreSQL validation")


def index_service(m):
    return SearchIndexService(m.database, m.results)


def complete(m, run_id=None):
    for _ in range(20):
        result = run(index_service(m).backfill(run_id=run_id, limit=1))
        run_id = result.run_id
        if result.completed:
            return result
    raise AssertionError("Fixture backfill did not complete within bound")


def test_upgrade_from_previous_head_preserves_data(empty_store):
    engine = empty_store[0]
    pg_only(engine)
    with engine.begin() as c:
        cfg = config()
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "0007_ocr03_page_scope")
        c.execute(Document.__table__.insert().values(id="keep", kind="other", title="Keep"))
        command.upgrade(cfg, "head")
        assert c.scalar(text("SELECT title FROM documents WHERE id='keep'")) == "Keep"
        assert (
            c.scalar(text("SELECT version_num FROM alembic_version"))
            == "0014_a052_job_page_integrity"
        )
        indices = (
            c.execute(
                text(
                    "SELECT indexdef FROM pg_indexes WHERE schemaname=current_schema() AND tablename IN ('search_mentions','search_text_chunks')"
                )
            )
            .scalars()
            .all()
        )
        assert sum("USING gin" in value for value in indices) == 2


def test_all_ocr_pages_without_mentions_are_fulltext_indexed(r):
    pg_only(r.engine)
    doc, ctx = start(r, 3)
    for pid in ctx.page_ids:
        payload = make_payload(r, ctx, pid, text="Объявленіе въ селѣ. Архивная опись.")
        run(r.results.publish(ctx, pid, "recognition", payload))
    with r.engine.connect() as c:
        states = (
            c.execute(
                select(SearchPageIndex.__table__).where(SearchPageIndex.document_id == doc["id"])
            )
            .mappings()
            .all()
        )
        assert len(states) == 3 and all(v["current"] and v["extraction_id"] is None for v in states)
        assert c.scalar(select(func.count()).select_from(SearchMentionIndex)) == 0
        hits = c.scalar(
            text(
                "SELECT count(*) FROM search_text_chunks c JOIN search_pages p USING(page_id) WHERE p.current AND c.search_vector @@ plainto_tsquery('simple','селе')"
            )
        )
        assert hits == 3
        assert c.scalar(select(func.count()).select_from(ArtifactVersion)) == 3
    first = complete(r)
    second = complete(r)
    assert first.failed == second.failed == 0 and second.changed == 0
    with r.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(SearchPageIndex)) == 3


def test_corrections_update_effective_names_facts_and_preserve_originals(matching):
    m = matching
    pg_only(m.engine)
    seeded = seed_page(m, "Петров Иван Петрович родился около 1860 года")
    before = page(m, seeded)
    with m.engine.connect() as c:
        original = c.execute(
            select(ArtifactPayload.artifact_version_id, ArtifactPayload.payload)
        ).all()
        state = c.execute(select(SearchPageIndex.__table__)).mappings().one()
        assert state["current"] and state["extraction_id"] == before["artifact_version_id"]
        before_fingerprint = state["fingerprint"]
    request = body(before, seeded["mention_id"])
    request["value"]["value"] = "Сидоровъ Иванъ Петровичъ"
    assert post(m, seeded, request).status_code == 201
    reviewed = page(m, seeded)
    fact = next(f for f in reviewed["facts"] if f["predicate"] == "birth_date")
    request = body(
        reviewed,
        fact["id"],
        correction_id="fact-edit",
        operation="fact_value",
        value={"precision": "approximate", "value": "1862", "original": "около 1862"},
    )
    assert post(m, seeded, request).status_code == 201
    with m.engine.connect() as c:
        row = c.execute(select(SearchMentionIndex.__table__)).mappings().one()
        state = c.execute(select(SearchPageIndex.__table__)).mappings().one()
        assert (
            state["current"]
            and state["fingerprint"] != before_fingerprint
            and len(state["correction_ids"]) == 2
        )
        assert row["normalized_name"] == "сидоров иван петрович"
        assert row["original_name"] == "Петров Иван Петрович"
        assert next(f for f in row["facts"] if f["id"] == fact["id"])["value"]["value"] == "1862"
        assert (
            c.scalar(
                text(
                    "SELECT count(*) FROM search_mentions WHERE search_vector @@ plainto_tsquery('simple','сидоров')"
                )
            )
            == 1
        )
        for id, payload in original:
            assert (
                c.scalar(
                    select(ArtifactPayload.payload).where(ArtifactPayload.artifact_version_id == id)
                )
                == payload
            )


def test_text_correction_drops_only_old_search_mentions(matching):
    m = matching
    pg_only(m.engine)
    seeded = seed_page(m, "Петров Иван Петрович")
    state = page(m, seeded)
    text_id = state["input_version_id"]
    original = m.client.get(f"/api/v1/documents/{seeded['document_id']}/results/{text_id}").json()
    response = m.client.post(
        f"/api/v1/documents/{seeded['document_id']}/results/{text_id}/corrections",
        json={
            "correction_id": "new-text",
            "based_on_sha256": original["sha256"],
            "text": "Исправленная архивная опись",
        },
    )
    assert response.status_code == 201, response.text
    with m.engine.connect() as c:
        row = c.execute(select(SearchPageIndex.__table__)).mappings().one()
        assert (
            row["current"]
            and row["text_id"] == response.json()["id"]
            and row["extraction_id"] is None
        )
        assert c.scalar(select(func.count()).select_from(SearchMentionIndex)) == 0
        assert c.scalar(text("SELECT count(*) FROM matching_records")) > 0
        assert c.scalar(select(func.count()).select_from(ArtifactVersion)) == 3
        assert c.scalar(select(SearchTextChunk.original_text)) == "Исправленная архивная опись"


def test_backfill_resumes_after_transaction_crash_and_metadata_invalidation(matching, monkeypatch):
    import genealogy_api.services.search_index as module

    m = matching
    pg_only(m.engine)
    seed_page(m, "Петров Иван Петрович")
    seed_page(m, "Иванов Иван Иванович")
    initial = run(index_service(m).backfill(limit=1))
    with m.engine.begin() as c:
        c.execute(update(Document).values(title="Updated archive title"))
        assert (
            c.scalar(
                select(func.count())
                .select_from(SearchPageIndex)
                .where(SearchPageIndex.current.is_(True))
            )
            == 0
        )
    original = module.refresh_safely

    async def crash(*args):
        await original(*args)
        raise RuntimeError("Synthetic crash before cursor commit")

    monkeypatch.setattr(module, "refresh_safely", crash)
    with pytest.raises(RuntimeError, match="crash"):
        run(index_service(m).backfill(run_id=initial.run_id, limit=1))
    with m.engine.connect() as c:
        assert (
            c.scalar(select(SearchBackfill.cursor).where(SearchBackfill.id == initial.run_id))
            == initial.cursor
        )
    monkeypatch.setattr(module, "refresh_safely", original)
    assert complete(m, initial.run_id).failed == 0
    assert complete(m).failed == 0  # a new bounded sweep repairs earlier metadata changes too
    with m.engine.connect() as c:
        states = c.execute(select(SearchPageIndex.current, SearchPageIndex.source_metadata)).all()
        assert all(current and meta["title"] == "Updated archive title" for current, meta in states)


def test_concurrent_refresh_is_idempotent_and_does_not_duplicate(matching):
    m = matching
    pg_only(m.engine)
    seeded = seed_page(m, "Петров Иван Петрович")
    pid = seeded["page_id"]

    async def refresh():
        async with m.database.transaction() as s:
            return await refresh_page(s, pid, m.results)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: run(refresh()), range(2)))
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(SearchPageIndex)) == 1
        assert c.scalar(select(func.count()).select_from(SearchMentionIndex)) == 1
        assert c.scalar(select(func.count()).select_from(SearchTextChunk)) == 1
        assert c.scalar(select(SearchPageIndex.current))


def test_projection_failure_preserves_artifact_and_retries(matching, monkeypatch):
    import genealogy_api.services.search_index as module

    m = matching
    pg_only(m.engine)
    original = module.refresh_page

    async def fail(*args):
        await original(*args)
        raise ValueError("Synthetic projection failure")

    monkeypatch.setattr(module, "refresh_page", fail)
    seeded = seed_page(m, "Петров Иван Петрович")
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(ArtifactVersion)) == 2
        row = c.execute(select(SearchPageIndex.__table__)).mappings().one()
        assert (
            row["state"] == "failed" and not row["current"] and row["error_code"] == "INDEX_FAILED"
        )
    monkeypatch.setattr(module, "refresh_page", original)
    assert complete(m).failed == 0
    with m.engine.connect() as c:
        assert c.scalar(
            select(SearchPageIndex.current).where(SearchPageIndex.page_id == seeded["page_id"])
        )


@pytest.mark.parametrize("limit", [0, 101, True, -1])
def test_backfill_requires_bounded_integer_limit(matching, limit):
    with pytest.raises(ValueError):
        run(index_service(matching).backfill(limit=limit))


def test_late_worker_extraction_cannot_replace_corrected_text(r):
    from genealogy_extraction import BaselineExtractor, ExtractionRequest

    pg_only(r.engine)
    doc, ctx = start(r)
    pid = ctx.page_ids[0]
    payload = make_payload(r, ctx, pid, text="Петров Иван Петрович")
    original = run(r.results.publish(ctx, pid, "recognition", payload))
    old_id = original["artifact_version_id"]
    version = r.client.get(f"/api/v1/documents/{doc['id']}/results/{old_id}").json()
    corrected = r.client.post(
        f"/api/v1/documents/{doc['id']}/results/{old_id}/corrections",
        json={
            "correction_id": "race-correction",
            "based_on_sha256": version["sha256"],
            "text": "Исправленная опись",
        },
    )
    assert corrected.status_code == 201, corrected.text
    result = BaselineExtractor().extract(
        ExtractionRequest(
            document_id=doc["id"],
            page_id=pid,
            source_id=payload["source"]["ids"]["source_id"],
            input_version_id=old_id,
            text="Петров Иван Петрович",
        )
    )
    run(r.results.publish(ctx, pid, "extraction", result.model_dump(mode="json"), parent_id=old_id))
    with r.engine.connect() as c:
        state = c.execute(select(SearchPageIndex.__table__)).mappings().one()
        assert (
            state["current"]
            and state["text_id"] == corrected.json()["id"]
            and state["extraction_id"] is None
        )
        assert c.scalar(select(func.count()).select_from(SearchMentionIndex)) == 0
        assert c.scalar(select(SearchTextChunk.original_text)) == "Исправленная опись"


def test_archive_edits_mark_stale_and_backfill_restores(matching):
    from genealogy_api.models import ArchiveReference

    m = matching
    pg_only(m.engine)
    seed_page(m, "Петров Иван Петрович")
    with m.engine.begin() as c:
        c.execute(update(ArchiveReference).values(fond="Updated-fond"))
        assert c.scalar(select(SearchPageIndex.current)) is False
    assert run(index_service(m).repair(limit=1))["failed"] == 0
    with m.engine.connect() as c:
        state = c.execute(select(SearchPageIndex.__table__)).mappings().one()
        assert state["current"] and state["source_metadata"]["archive"]["fond"] == "Updated-fond"


def test_prelock_orm_cache_cannot_publish_old_metadata_as_current(matching):
    m = matching
    pg_only(m.engine)
    seeded = seed_page(m, "Петров Иван Петрович")

    async def exercise():
        async with m.database.transaction() as session:
            cached = await session.get(Document, seeded["document_id"])
            previous = cached.title
            with m.engine.begin() as connection:
                connection.execute(
                    update(Document)
                    .where(Document.id == cached.id)
                    .values(title="Concurrent source metadata")
                )
            assert cached.title == previous
            await refresh_page(session, seeded["page_id"], m.results)

    run(exercise())
    with m.engine.connect() as connection:
        row = connection.execute(select(SearchPageIndex.__table__)).mappings().one()
        assert row["current"] and row["source_metadata"]["title"] == "Concurrent source metadata"

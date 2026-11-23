"""C-03.3 end-to-end library search on existing immutable results, no new routes."""

import pytest
from genealogy_api.models import Document, SearchMentionIndex, SearchPageIndex
from genealogy_api.services.search_index import SearchIndexService
from genealogy_search import (
    IndexEvidenceError,
    SearchQuery,
    StaleSearchCursor,
    backend_fulltext_search,
)
from genealogy_search.indexing import CHUNK_SIZE, chunks
from sqlalchemy import func, select, text, update
from test_database import empty_store as empty_store
from test_database import store as store
from test_queue import q as q
from test_queue import redis_endpoint as redis_endpoint
from test_queue import run
from test_results import make_payload, start
from test_results import r as r
from test_uploads import api as api


def postgres(r):
    if r.engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL required; SQLite does not validate this FTS adapter")
    return backend_fulltext_search(r.results)


def publish(r, ctx, page_id, value):
    return run(
        r.results.publish(ctx, page_id, "recognition", make_payload(r, ctx, page_id, text=value))
    )["artifact_version_id"]


@pytest.mark.parametrize("kind", ["newspaper", "metric_book", "revision_list"])
def test_corpus_all_pages_types_ocr_only_and_verified_refs(r, kind):
    search = postgres(r)
    doc, ctx = start(r, 3)
    with r.engine.begin() as c:
        c.execute(update(Document).where(Document.id == doc["id"]).values(kind=kind))
    original = "😀 Объявленіе въ селѣ. Объявленіе въ селѣ."
    versions = {pid: publish(r, ctx, pid, original) for pid in ctx.page_ids}
    result = run(search.search(SearchQuery(text="объявление селе", document_type=kind)))
    assert result.schema_version == "c-03.3"
    assert all(hit.schema_version == "c-03.3" for hit in result.items)
    assert len(result.items) == 3 and result.next_cursor is None
    assert len({h.page_id for h in result.items}) == 3
    for hit in result.items:
        assert (hit.page_id, hit.input_version_id) in versions.items()
        assert hit.document_id == doc["id"] and hit.source_id
        assert hit.kind == "ocr_text" and hit.mention_id is None
        assert hit.quote == original[hit.start : hit.end]
        assert [h.quote for h in hit.highlights] == ["Объявленіе", "селѣ"]
        assert hit.text_url.endswith("/" + versions[hit.page_id])
    with r.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(SearchMentionIndex)) == 0
    assert not run(search.search(SearchQuery(text="селе", document_type="other"))).items
    assert not run(search.search(SearchQuery(text="селе", source_id="unknown"))).items
    assert (
        len(
            run(
                search.search(
                    SearchQuery(
                        text="селе", source_id=result.items[0].source_id, document_id=doc["id"]
                    )
                )
            ).items
        )
        == 3
    )


def test_phrase_prefix_and_words_across_chunks_on_long_page(r):
    search = postgres(r)
    _, ctx = start(r)
    phrase = "селѣ " + "Іоаннъ " * 35
    value = (
        "Начало "
        + ("обычное " * 3000)[: CHUNK_SIZE - 167]
        + " "
        + phrase
        + "обычное " * 3000
        + "Конец"
    )
    assert not any(phrase in chunk.text for chunk in chunks(value))
    publish(r, ctx, ctx.page_ids[0], value)
    assert run(search.search(SearchQuery(text="начало конец"))).items
    assert run(search.search(SearchQuery(text=phrase.strip(), mode="exact"))).items
    assert run(search.search(SearchQuery(text='"селе Иоанн"'))).items
    assert not run(search.search(SearchQuery(text="селе Иоанн", mode="exact"))).items
    assert not run(search.search(SearchQuery(text='"конец начало"'))).items
    assert run(search.search(SearchQuery(text="нач"), prefix=True)).items
    assert not run(search.search(SearchQuery(text="чал"), prefix=True)).items
    assert not run(search.search(SearchQuery(text="селом"))).items


@pytest.mark.parametrize("sort", ["score_desc", "source_asc"])
def test_keyset_pagination_is_bounded_stable_and_has_no_duplicates(r, sort):
    postgres(r)
    _, ctx = start(r, 5)
    for pid in ctx.page_ids:
        publish(r, ctx, pid, "Газета Газета Газета")
    search = backend_fulltext_search(r.results, candidate_budget=2)
    query = SearchQuery(text="газета", limit=1, sort=sort)
    cursor, pages = None, []
    for _ in range(8):
        batch = run(search.search(query, cursor=cursor))
        assert batch.examined_pages <= 2 and len(batch.items) <= 1
        pages.extend(h.page_id for h in batch.items)
        cursor = batch.next_cursor
        if cursor is None:
            break
    assert pages == sorted(ctx.page_ids) and len(set(pages)) == 5
    first = run(search.search(query))
    with r.engine.begin() as c:
        c.execute(update(Document).values(title="changed snapshot"))
    with pytest.raises(StaleSearchCursor):
        run(search.search(query, cursor=first.next_cursor))


def test_exact_false_positives_do_not_exhaust_corpus(r):
    postgres(r)
    _, ctx = start(r, 5)
    ordered = sorted(ctx.page_ids)
    for i, pid in enumerate(ordered):
        publish(r, ctx, pid, "Село старое Иоанн" if i < 4 else "Село Иоанн")
    search = backend_fulltext_search(r.results, candidate_budget=2)
    query = SearchQuery(text="Село Иоанн", mode="exact")
    cursor = None
    for i in range(3):
        batch = run(search.search(query, cursor=cursor))
        assert batch.examined_pages <= 2
        if i < 2:
            assert not batch.items and batch.next_cursor is not None
        else:
            assert [h.page_id for h in batch.items] == [ordered[-1]]
            assert batch.next_cursor is None
        cursor = batch.next_cursor


def test_correction_version_stale_index_and_repair(r):
    search = postgres(r)
    doc, ctx = start(r)
    pid = ctx.page_ids[0]
    old = publish(r, ctx, pid, "Въ селѣ старое объявленіе")
    before = run(search.search(SearchQuery(text="объявление"))).items[0]
    artifact = r.client.get(f"/api/v1/documents/{doc['id']}/results/{old}").json()
    corrected = r.client.post(
        f"/api/v1/documents/{doc['id']}/results/{old}/corrections",
        json={
            "correction_id": "c033-correction",
            "based_on_sha256": artifact["sha256"],
            "text": "Исправленная архивная опись",
        },
    )
    assert corrected.status_code == 201, corrected.text
    assert not run(search.search(SearchQuery(text="объявление"))).items
    after = run(search.search(SearchQuery(text="опись"))).items[0]
    assert after.input_version_id == corrected.json()["id"] != before.input_version_id
    assert after.text_sha256 != before.text_sha256 and after.quote == "Исправленная архивная опись"
    old_again = r.client.get(f"/api/v1/documents/{doc['id']}/results/{old}").json()
    assert old_again["payload"]["data"]["text"] == before.quote
    with r.engine.begin() as c:
        c.execute(update(Document).where(Document.id == doc["id"]).values(title="New title"))
    assert not run(search.search(SearchQuery(text="опись"))).items
    stale = run(search.search(SearchQuery(text="опись", include_stale=True))).items
    assert len(stale) == 1 and not stale[0].current
    assert run(SearchIndexService(r.database, r.results).repair())["changed"] == 1
    assert run(search.search(SearchQuery(text="опись"))).items[0].current


def test_sql_injection_special_characters_and_no_results(r):
    search = postgres(r)
    _, ctx = start(r)
    publish(r, ctx, ctx.page_ids[0], "Архивная опись")
    for value in ["несуществующее", "'!@#$%^&*()--", "'; DROP TABLE documents; SELECT 1 --"]:
        result = run(search.search(SearchQuery(text=value)))
        assert not result.items and result.next_cursor is None
    with r.engine.connect() as c:
        assert c.scalar(text("SELECT count(*) FROM documents")) == 1
        assert c.scalar(select(SearchPageIndex.current)) is True


def test_postgres_morphology_is_measured_not_assumed(r):
    postgres(r)
    with r.engine.connect() as c:
        simple, russian = c.execute(
            text("SELECT to_tsvector('simple', 'село селом'), to_tsvector('russian', 'село селом')")
        ).one()
        assert "село" in simple and "селом" in simple
        assert simple != russian
        assert (
            c.scalar(
                text("SELECT to_tsvector('russian','село') @@ plainto_tsquery('russian','селом')")
            )
            is True
        )
        # Russian Snowball does not provide C-01's deterministic historical fold.
        assert (
            c.scalar(
                text("SELECT to_tsvector('russian','селѣ') @@ plainto_tsquery('russian','селе')")
            )
            is False
        )


def test_other_page_cannot_supply_a_similar_quote(r):
    search = postgres(r)
    _, ctx = start(r, 2)
    first, second = ctx.page_ids
    publish(r, ctx, first, "Архивная опись")
    other_version = publish(r, ctx, second, "Архивная опись")
    with r.engine.begin() as c:
        c.execute(
            update(SearchPageIndex)
            .where(SearchPageIndex.page_id == first)
            .values(text_id=other_version)
        )
    with pytest.raises(IndexEvidenceError):
        run(search.search(SearchQuery(text="опись")))

"""Synthetic local PostgreSQL and existing Backend fixtures; no API source changes."""

import pytest
from genealogy_api.models import Document, SearchPageIndex
from genealogy_api.services.search_index import SearchIndexService
from genealogy_search import (
    IndexEvidenceError,
    NameSearchConfig,
    SearchQuery,
    StaleSearchCursor,
    backend_person_search,
)
from sqlalchemy import select, update
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import seed_page
from test_queue import run
from test_uploads import api as api


def ready(m, config=None):
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real local PostgreSQL only")
    result = run(SearchIndexService(m.database, m.results).backfill(limit=100))
    assert result.completed and result.failed == 0
    return backend_person_search(m.results, config=config)


def test_two_structured_homonyms_and_independent_ocr_channel(matching):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")
    first = seed_page(m, "Петров Иван Иванович родился 1860 года")
    second = seed_page(m, "Петров Иван Иванович родился 1870 года")

    def no_mentions(data):
        data.update(mentions=[], facts=[], spans=[])
        return data

    third = seed_page(m, "Петрoв Иван Иванович", raw_extraction=no_mentions)
    search = ready(m)
    batch = run(search.search(SearchQuery(surname="Петров", given_name="Иван", mode="fuzzy")))
    assert len(batch.items) == 3
    structured = [h for h in batch.items if h.kind == "extracted_mention"]
    assert {h.mention_id for h in structured} == {first["mention_id"], second["mention_id"]}
    assert len({h.document_id for h in structured}) == 2
    alternatives = run(
        search.search(SearchQuery(surname="Сидоров", alternative_spellings=("Петров",)))
    )
    assert {h.mention_id for h in alternatives.items} == {first["mention_id"], second["mention_id"]}
    assert all("name_variant" in h.analysis.explanations for h in alternatives.items)
    only = next(h for h in batch.items if h.page_id == third["page_id"])
    assert only.kind == "ocr_text" and only.mention_id is None
    assert only.quote == third["text"][only.start : only.end]
    assert not run(search.search(SearchQuery(surname="Сидоров", mode="fuzzy"))).items
    assert (
        len(
            run(
                search.search(SearchQuery(surname="Петров", document_id=first["document_id"]))
            ).items
        )
        == 1
    )
    assert not run(search.search(SearchQuery(surname="Петров", source_id="missing"))).items


@pytest.mark.parametrize("sort", ["score_desc", "source_asc"])
def test_bounded_keyset_and_within_page_pagination_no_lost_occurrences(matching, sort):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")

    def no_mentions(data):
        data.update(mentions=[], facts=[], spans=[])
        return data

    for _ in range(3):
        seed_page(m, "Петров. Петров. Петров.", raw_extraction=no_mentions)
    search = ready(m, NameSearchConfig(candidate_budget=1))
    query = SearchQuery(surname="Петров", limit=2, sort=sort)
    cursor, found = None, []
    for _ in range(12):
        batch = run(search.search(query, cursor=cursor))
        assert batch.examined_pages <= 1 and len(batch.items) <= 2
        found.extend((h.page_id, h.start) for h in batch.items)
        cursor = batch.next_cursor
        if cursor is None:
            break
    assert len(found) == len(set(found)) == 9 and cursor is None


def test_digest_and_snapshot_changes_fail_closed(matching):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")
    seed = seed_page(m, "Петров Иван Иванович")
    seed_page(m, "Петров Иван Иванович")
    search = ready(m)
    query = SearchQuery(surname="Петров", limit=1)
    first = run(search.search(query))
    assert first.next_cursor
    with m.engine.begin() as c:
        c.execute(update(Document).values(title="changed metadata"))
    with pytest.raises(StaleSearchCursor):
        run(search.search(query, cursor=first.next_cursor))
    with m.engine.begin() as c:
        row = (
            c.execute(
                select(SearchPageIndex.__table__).where(SearchPageIndex.page_id == seed["page_id"])
            )
            .mappings()
            .one()
        )
        metadata = {**row["source_metadata"], "text_sha256": "0" * 64}
        c.execute(
            update(SearchPageIndex)
            .where(SearchPageIndex.page_id == seed["page_id"])
            .values(current=True, state="current", source_metadata=metadata)
        )
    with pytest.raises(IndexEvidenceError):
        run(search.search(SearchQuery(surname="Петров", document_id=seed["document_id"])))


def test_structured_review_pending_is_visible_without_relabelling_original(matching):
    from test_structured import body, page, post

    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")
    seed = seed_page(m, "Петров Иван Петрович родился 1860 года")
    search = ready(m)
    before = page(m, seed)
    request = body(before, seed["mention_id"])
    request["value"]["value"] = "Сидоров Иван Петрович"
    assert post(m, seed, request).status_code == 201
    new = run(search.search(SearchQuery(surname="Сидоров")))
    assert not new.items and new.review_pending_pages == 1
    old = run(search.search(SearchQuery(surname="Петров")))
    assert old.review_pending_pages == 1
    assert old.items and all(h.kind == "ocr_text" and h.mention_id is None for h in old.items)

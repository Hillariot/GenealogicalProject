"""C-03.5 on real migrated PostgreSQL with immutable Backend/C-02 artifacts."""

import pytest
from genealogy_api.models import Document, RelationRevision
from genealogy_api.services.search_index import SearchIndexService
from genealogy_search import (
    CombinedConfig,
    CombinedQuery,
    DateCriterion,
    KinshipCriterion,
    NameCriterion,
    PlaceCriterion,
    SearchBudgetExceeded,
    SourceCriterion,
    StaleSearchCursor,
    TextCriterion,
    backend_combined_search,
)
from sqlalchemy import event, select, update
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import seed_page
from test_queue import run
from test_relationships import decide, parent
from test_uploads import api as api


def ready(m, config=None):
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Requires actual local PostgreSQL")
    result = run(SearchIndexService(m.database, m.results).backfill(limit=100))
    assert result.completed and result.failed == 0
    return backend_combined_search(m.results, config=config)


def test_combined_dates_sources_text_and_homonyms(matching):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")
    a = seed_page(m, "Петров Иван Иванович родился около 1860 года")
    b = seed_page(m, "Петров Иван Иванович родился 1890 года")
    c = seed_page(m, "Петров Иван Иванович")
    search = ready(m)
    q = CombinedQuery(
        name=NameCriterion(surname="Петров"),
        text=TextCriterion(text="Иван"),
        dates=(DateCriterion(semantic="birth", date=dict(value="1862", precision="exact")),),
    )
    result = run(search.search(q))
    assert len(result.items) == 3
    assert result.items[0].evidence.mention_id == a["mention_id"]
    negative = next(h for h in result.items if h.evidence.mention_id == b["mention_id"])
    missing = next(h for h in result.items if h.evidence.mention_id == c["mention_id"])
    assert negative.relevance.negatives and missing.relevance.missing
    assert not missing.relevance.negatives
    q = CombinedQuery(
        name=q.name,
        dates=q.dates,
        sources=(SourceCriterion(field="document_id", value=a["document_id"]),),
    )
    assert len(run(search.search(q)).items) == 1
    # FTS anchor works without a name; archive source has no extracted person date.
    assert len(run(search.search(CombinedQuery(text=TextCriterion(text="Петров Иван")))).items) == 3
    strict = CombinedQuery(
        name=q.name,
        dates=(
            DateCriterion(
                semantic="document",
                date=dict(value="1862", precision="exact"),
                requirement="required",
            ),
        ),
    )
    assert not run(search.search(strict)).items


def test_pool_ranking_pagination_and_changed_snapshot(matching):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")
    seeds = [
        seed_page(m, f"Петров Иван Иванович родился {year} года") for year in (1860, 1870, 1880)
    ]
    search = ready(m)
    q = CombinedQuery(
        name=NameCriterion(surname="Петров"),
        dates=(DateCriterion(semantic="birth", date=dict(value="1860", precision="exact")),),
        limit=1,
    )
    cursor = None
    ids = []
    first = None
    for _ in range(4):
        result = run(search.search(q, cursor=cursor))
        first = first or result
        ids.extend(h.evidence.mention_id for h in result.items)
        cursor = result.next_cursor
        if not cursor:
            break
    assert len(ids) == len(set(ids)) == 3 and ids[0] == seeds[0]["mention_id"]
    assert not result.truncated
    with m.engine.begin() as conn:
        conn.execute(update(Document).values(title="new version"))
    with pytest.raises(StaleSearchCursor):
        run(search.search(q, cursor=first.next_cursor))


def test_candidate_truncation_and_sql_count_do_not_join_entire_family(matching):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")
    for _ in range(3):
        seed_page(m, "Петров Иван Иванович")
    search = ready(m, CombinedConfig(candidate_budget=1))
    statements = []

    def capture(conn, cursor, sql, parameters, context, many):
        statements.append(sql)

    event.listen(m.database.engine.sync_engine, "before_cursor_execute", capture)
    try:
        result = run(search.search(CombinedQuery(name=NameCriterion(surname="Петров"))))
    finally:
        event.remove(m.database.engine.sync_engine, "before_cursor_execute", capture)
    assert result.truncated and result.examined_pages == 1 and len(result.items) == 1
    assert len(statements) <= 18
    assert not any("relation_proposals" in s for s in statements)
    assert any("LIMIT" in s and "search_pages" in s for s in statements)


def test_confirmed_proposed_rejected_read_from_real_c02_decisions(matching, monkeypatch):
    import genealogy_api.services.relationships as module

    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")
    _, pid, d = parent(m)
    search = ready(m)
    q = CombinedQuery(
        relatives=(
            KinshipCriterion(
                role="parent", mention_id=d["source_endpoint"], requirement="required"
            ),
        )
    )
    assert not run(search.search(q)).items
    optional = q.model_copy(
        update={
            "relatives": (q.relatives[0].model_copy(update={"requirement": "preferred"}),),
            "include_proposed_relationships": True,
        }
    )
    proposed = run(search.search(optional))
    assert any(h.relevance.uncertain for h in proposed.items)
    response, _ = decide(m, d)
    assert response.status_code == 200, response.text
    monkeypatch.setattr(
        module, "infer_relationships", lambda *a, **k: pytest.fail("Search must never infer")
    )
    confirmed = run(search.search(q))
    assert {h.evidence.mention_id for h in confirmed.items} == {d["target_endpoint"]}
    h = confirmed.items[0]
    assert h.relationships[0].decision_id and h.relationships[0].revision_id == d["revision_id"]
    # A newer automatic revision cannot substitute the reviewed biological qualifier.
    with m.engine.begin() as conn:
        row = (
            conn.execute(
                select(RelationRevision.__table__).where(RelationRevision.id == d["revision_id"])
            )
            .mappings()
            .one()
        )
        changed = {
            **row["result"],
            "relationship": {
                **row["result"]["relationship"],
                "kind": "adoptive_parent",
                "parentage": "unknown",
                "adoption_basis": "explicit_adoption",
            },
        }
        conn.execute(
            RelationRevision.__table__.insert().values(
                id="c035-new-rev",
                proposal_id=pid,
                run_id=row["run_id"],
                revision=2,
                fingerprint="c035-new-fingerprint",
                confidence=99,
                result=changed,
            )
        )
    reviewed = run(search.search(q)).items[0].relationships[0]
    assert reviewed.relationship.kind == "parent" and reviewed.revision_id == d["revision_id"]
    current = m.client.get("/api/v1/relationships/" + pid).json()
    response, _ = decide(m, current, action="reject")
    assert response.status_code == 200, response.text
    assert not run(search.search(q)).items


def test_input_budget_stops_before_large_response_and_unknown_place_strict(matching):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL only")
    seed_page(m, "Петров Иван Иванович родился 1860 года")
    search = ready(m, CombinedConfig(input_byte_budget=1000))
    with pytest.raises(SearchBudgetExceeded):
        run(search.search(CombinedQuery(name=NameCriterion(surname="Петров"))))
    search = ready(m)
    assert not run(
        search.search(
            CombinedQuery(
                places=(PlaceCriterion(semantic="birth", value="Москва", requirement="required"),)
            )
        )
    ).items


def test_time_budget_also_bounds_async_loader():
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from genealogy_search import PostgresCombinedSearch

    class Result:
        def mappings(self):
            return self

        def all(self):
            return [{"page_id": "p"}]

    class Session:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, *args, **kw):
            return Result()

        async def scalar(self, *args):
            return "snapshot"

    class Database:
        @asynccontextmanager
        async def transaction(self):
            yield Session()

    async def load(*args):
        await asyncio.sleep(1)
        pytest.fail("Loader should have been cancelled")

    search = PostgresCombinedSearch(
        Database(), load, config=CombinedConfig(time_budget_seconds=0.01)
    )
    with pytest.raises(SearchBudgetExceeded, match="времени"):
        asyncio.run(search.search(CombinedQuery(name=NameCriterion(surname="Петров"))))

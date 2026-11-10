"""C-02.7/8 acceptance over real endpoints; PG uses the guarded disposable fixture."""

import json
import multiprocessing
from uuid import uuid4

import pytest
from genealogy_api.models import RelationDecision, RelationRevision, RelationRun
from sqlalchemy import create_engine, event, func, select, text
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import seed_page
from test_relationships import TEXT, decide, detail, infer, parent
from test_uploads import api as api


def test_search_sort_pagination_and_rejected_filter(matching):
    m = matching
    first, pid, d = parent(m)
    second = seed_page(m, "Сидоров Павел Иванович — муж Сидорова Анна Петровна.")
    infer(m, second)
    query = {
        "include_low_confidence": True,
        "include_stale": True,
        "sort": "confidence_desc",
        "limit": 1,
    }
    rows = m.client.get("/api/v1/relationships", params=query).json()
    assert rows["total"] == 2 and len(rows["items"]) == 1
    next_page = m.client.get("/api/v1/relationships", params={**query, "offset": 1}).json()
    assert next_page["items"][0]["id"] != rows["items"][0]["id"]
    assert rows["items"][0]["confidence_percent"] >= next_page["items"][0]["confidence_percent"]
    found = m.client.get(
        "/api/v1/relationships", params={"q": "петров иван", "sort": "newest"}
    ).json()
    assert [x["id"] for x in found["items"]] == [pid]
    assert m.client.get("/api/v1/relationships?q=not-found").json()["total"] == 0
    assert decide(m, d, "reject")[0].status_code == 200
    assert pid not in [
        x["id"]
        for x in m.client.get("/api/v1/relationships?include_rejected=false").json()["items"]
    ]
    assert (
        m.client.get("/api/v1/relationships?status=rejected&include_rejected=false").json()[
            "items"
        ][0]["id"]
        == pid
    )
    assert m.client.get("/api/v1/relationships?sort=unsafe").status_code == 422


def test_generation_is_independent_of_runtime_display_threshold(matching, monkeypatch):
    import genealogy_api.services.relationships as module

    m = matching
    monkeypatch.setattr(module, "CONFIG", module.CONFIG.model_copy(update={"direct_weight": 1}))
    page, pid, d = parent(m)
    assert 0 <= d["confidence_percent"] < 35
    with m.engine.connect() as c:
        before = c.scalar(select(func.count()).select_from(RelationRevision))
    m.app.state.settings = m.settings.model_copy(update={"relationship_publication_threshold": 99})
    assert m.client.get("/api/v1/relationships").json()["total"] == 0
    listed = m.client.get("/api/v1/relationships?include_low_confidence=true").json()
    assert listed["publication_threshold"] == 99 and listed["items"][0]["id"] == pid
    m.app.state.settings = m.settings.model_copy(update={"relationship_publication_threshold": 0})
    assert m.client.get("/api/v1/relationships").json()["total"] == 1
    m.app.state.settings = m.settings.model_copy(update={"relationship_publication_threshold": 99})
    assert decide(m, d)[0].status_code == 200
    assert m.client.get("/api/v1/relationships").json()["items"][0]["id"] == pid
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(RelationRevision)) == before
    assert infer(m, page)["relationship_ids"] == [pid]


def test_mention_picker_read_only_auth_and_manual_independent(matching):
    from auth_test_helpers import HASH, PASSWORD
    from genealogy_api.models import User

    m = matching
    seed_page(m, "Петров Иван Петрович. Сидорова Анна Ивановна.")
    listing = m.client.get("/api/v1/mentions?limit=1").json()
    assert listing["total"] == 2 and len(listing["items"]) == 1
    other = m.client.get("/api/v1/mentions?limit=1&offset=1").json()["items"][0]
    first = listing["items"][0]
    assert first["mention_id"] != other["mention_id"]
    found = m.client.get("/api/v1/mentions", params={"q": "Петров"}).json()
    assert found["total"] == 1
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(RelationRun)) == 0
    r = m.client.post(
        "/api/v1/relationships/manual",
        json={
            "request_id": uuid4().hex,
            "subject_mention_id": first["mention_id"],
            "object_mention_id": other["mention_id"],
            "relationship": {"kind": "spouse"},
            "assertion": "Independent research without an automatic proposal",
        },
    )
    assert r.status_code == 201 and r.json()["confidence_percent"] is None
    m.client.headers.pop("Authorization")
    assert m.client.get("/api/v1/mentions").status_code == 401
    with m.engine.begin() as c:
        c.execute(
            User.__table__.insert().values(
                id="viewer", login="viewer", role="viewer", password_hash=HASH
            )
        )
    token = m.client.post(
        "/api/v1/auth/login", json={"login": "viewer", "password": PASSWORD}
    ).json()["access_token"]
    m.client.headers["Authorization"] = "Bearer " + token
    assert m.client.get("/api/v1/mentions").status_code == 200
    assert m.client.post("/api/v1/matches/index").status_code == 403
    assert m.client.get("/api/v1/mentions?q=%25").json()["total"] == 0


def test_manual_contradiction_warns_preserves_claim_and_previous_decision(matching):
    m = matching
    _, pid, d = parent(m)
    assert decide(m, d)[0].status_code == 200
    r = m.client.post(
        "/api/v1/relationships/manual",
        json={
            "request_id": uuid4().hex,
            "subject_mention_id": d["target_endpoint"],
            "object_mention_id": d["source_endpoint"],
            "relationship": {"kind": "parent"},
            "assertion": "Conflicting historical claim; preserve it",
        },
    )
    assert r.status_code == 201, r.text
    data = r.json()
    assert (
        data["result"]["warnings"]
        and data["result"]["assertion"] == "Conflicting historical claim; preserve it"
    )
    assert detail(m, pid)["status"] == "confirmed"
    assert m.client.get(f"/api/v1/relationships/{pid}/history").json()["decision_total"] == 1


def test_list_query_count_does_not_grow_per_edge_or_run(matching, record_property):
    m = matching
    parent(m)
    statements = []

    def count(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(m.database.engine.sync_engine, "before_cursor_execute", count)
    try:
        assert m.client.get("/api/v1/relationships").status_code == 200
        one = len(statements)
        # Different runs/documents are important: a per-run freshness cache alone is N+1.
        for _ in range(3):
            parent(m)
        statements.clear()
        response = m.client.get("/api/v1/relationships")
        assert response.status_code == 200, response.text
        four = len(statements)
        assert len(response.json()["items"]) == 4
        assert four == one, (one, four)
        record_property("relationship_list_selects_1_and_4_runs", json.dumps([one, four]))
    finally:
        event.remove(m.database.engine.sync_engine, "before_cursor_execute", count)


def read_history_process(url, args, pid, output):
    # Fresh process and fresh connection; this is not a PostgreSQL server restart.
    engine = create_engine(url, connect_args=args, hide_parameters=True)
    try:
        with engine.connect() as c:
            output.put(
                (
                    c.scalar(
                        select(func.count())
                        .select_from(RelationRevision)
                        .where(RelationRevision.proposal_id == pid)
                    ),
                    c.scalar(
                        select(func.count())
                        .select_from(RelationDecision)
                        .where(RelationDecision.proposal_id == pid)
                    ),
                )
            )
    finally:
        engine.dispose()


def test_postgres_plan_and_history_after_new_process(matching, record_property):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real PostgreSQL plans/process persistence require PostgreSQL")
    _, pid, d = parent(m)
    assert decide(m, d)[0].status_code == 200
    with m.engine.connect() as c:
        plan = c.execute(
            text(
                "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) SELECT id FROM relation_proposals WHERE subject_id=:mid OR object_id=:mid"
            ),
            {"mid": d["source_endpoint"]},
        ).scalar()
        record_property("postgres_relationship_lookup_plan", json.dumps(plan))
        names = set(
            c.scalars(
                text(
                    "SELECT indexname FROM pg_indexes WHERE schemaname=current_schema() AND tablename='relation_proposals'"
                )
            )
        )
        assert {"ix_relation_proposals_subject_id", "ix_relation_proposals_object_id"} <= names
    ctx = multiprocessing.get_context("spawn")
    output = ctx.Queue()
    process = ctx.Process(target=read_history_process, args=(m.engine.url, m.args, pid, output))
    try:
        process.start()
        assert output.get(timeout=30) == (1, 1)
        process.join(timeout=10)
        assert process.exitcode == 0
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=10)
        output.close()


def test_auto_false_leaves_stage_without_relationships_but_explicit_infer_works(matching):
    from genealogy_api.models import JobOutbox, ProcessingJob
    from genealogy_api.processing import HandlerResult
    from genealogy_api.services.jobs import ProcessingJobService
    from genealogy_api.services.queue import JobQueueService
    from genealogy_api.worker import run_delivery
    from test_queue import run

    m = matching
    page = seed_page(m, TEXT)

    async def finish():
        async with m.database.transaction() as s:
            job = await s.scalar(
                select(ProcessingJob).where(ProcessingJob.document_id == page["document_id"])
            )
            await ProcessingJobService(s).start(job.id, "extraction")
            await ProcessingJobService(s).finish(job.id)

    run(finish())
    settings = m.settings.model_copy(
        update={
            "auto_relationship_inference": False,
            "processing_enabled": True,
            "processing_handler": "test-only:unused",
        }
    )
    queue = JobQueueService(m.database, m.storage, settings)
    job = run(queue.request(page["document_id"], "extraction"))
    with m.engine.connect() as c:
        delivery = c.scalar(select(JobOutbox.id))

    async def extracted(context):
        return HandlerResult(completed=True, stage="extraction")

    assert run(run_delivery(delivery, queue, extracted))
    assert run(queue.get(job.id)).stage == "extraction"
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(RelationRun)) == 0
    assert infer(m, page)["relationship_ids"]


def test_fifty_source_pairs_paginate_without_duplicates_and_report_latency(
    matching, record_property
):
    from time import perf_counter

    m = matching
    page = seed_page(m, "\n".join([TEXT] * 50))
    started = perf_counter()
    generated = infer(m, page)
    inference_seconds = perf_counter() - started
    assert len(generated["relationship_ids"]) == 50
    ids = []
    durations = []
    for offset in (0, 20, 40):
        started = perf_counter()
        response = m.client.get(
            "/api/v1/relationships",
            params={
                "document_id": page["document_id"],
                "limit": 20,
                "offset": offset,
                "sort": "confidence_desc",
            },
        )
        durations.append(perf_counter() - started)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total"] == 50
        ids.extend(item["id"] for item in body["items"])
    assert len(ids) == len(set(ids)) == 50
    assert set(ids) == set(generated["relationship_ids"])
    assert m.client.get("/api/v1/relationships?limit=101").status_code == 422
    record_property(
        "api_100_mentions_50_relationships",
        json.dumps(
            {
                "inference_seconds": inference_seconds,
                "list_page_seconds": durations,
                "note": "synthetic local measurement; not a production SLA",
            }
        ),
    )

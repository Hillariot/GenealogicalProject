"""C-02 persisted integration. PostgreSQL cases opt in through the shared guarded fixture."""

from uuid import uuid4

import pytest
from genealogy_api.models import RelationDecision, RelationProposal, RelationRevision, RelationRun
from genealogy_api.schemas.relationships import (
    InferRequest,
)
from pydantic import ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import seed_page
from test_uploads import api as api

TEXT = "Петров Иван Петрович — сын Петров Петр Иванович."


def infer(m, page, **kw):
    r = m.client.post(
        "/api/v1/relationships/infer", json={"document_id": page["document_id"], **kw}
    )
    assert r.status_code == 200, r.text
    return r.json()


def detail(m, pid):
    r = m.client.get("/api/v1/relationships/" + pid)
    assert r.status_code == 200, r.text
    return r.json()


def parent(m):
    page = seed_page(m, TEXT)
    result = infer(m, page)
    assert result["relationship_ids"], result
    pid = next(i for i in result["relationship_ids"] if detail(m, i)["type"] == "parent")
    return page, pid, detail(m, pid)


def decide(m, d, action="confirm", **kw):
    body = {
        "revision_id": d["revision_id"],
        "expected_decision_version": d["decision_version"],
        "request_id": uuid4().hex,
        "action": action,
        **kw,
    }
    return m.client.post(f"/api/v1/relationships/{d['id']}/decision", json=body), body


def test_inference_sources_replay_and_graph(matching, monkeypatch):
    m = matching
    page, pid, d = parent(m)
    again = infer(m, page)
    assert pid in again["relationship_ids"] and detail(m, pid)["revision"] == 1
    assert d["endpoint_kind"] == "mention" and d["status"] == "proposed" and d["current"]
    assert d["confidence_percent"] < 100 and d["origin"] == "automatic"
    assert d["source_endpoint"] != d["target_endpoint"]
    for ref in d["source_refs"]:
        assert ref["page_id"] == page["page_id"]
        assert ref["extraction_version_id"] == page["extraction_id"]
        assert ref["input_version_id"] == page["text_id"]
        assert ref["quote"] in page["text"] and ref["archive_description"] is not None
        for key in ("image_url", "text_url", "extraction_url"):
            assert m.client.get(ref[key]).status_code == 200
    import genealogy_api.services.relationships as service

    monkeypatch.setattr(service, "infer_relationships", lambda *a: pytest.fail("GET inferred"))
    assert (
        m.client.get(
            "/api/v1/relationships", params={"participant_id": d["target_endpoint"]}
        ).json()["total"]
        >= 1
    )
    structured = m.client.get(f"/api/v1/documents/{page['document_id']}/structured").json()
    assert structured["relationships_status"] == "current"
    assert (
        structured["tree_status"] == "pending"
        and structured["pipeline_status"] == "incomplete_module_c"
    )


def test_time_budget_result_is_not_published_as_complete(matching, monkeypatch):
    import genealogy_api.services.relationships as service
    import genealogy_matching.relationships.inference as inference

    page = seed_page(matching, TEXT)
    readings = iter([1024.0])
    monkeypatch.setattr(
        inference, "monotonic", lambda: next(readings, 1024.0 + service.CONFIG.time_budget_seconds)
    )
    response = matching.client.post(
        "/api/v1/relationships/infer", json={"document_id": page["document_id"]}
    )
    assert response.status_code == 422, response.text
    assert "budget" in response.text
    with matching.engine.connect() as connection:
        for model in (RelationRun, RelationProposal, RelationRevision):
            assert connection.scalar(select(func.count()).select_from(model)) == 0


def test_large_scope_publishes_bounded_runs_and_reuses_all_revisions(matching):
    page = seed_page(matching, "\n".join([TEXT] * 53))
    result = infer(matching, page)
    assert len(result["relationship_ids"]) == 53
    assert len(result["run_ids"]) >= 2
    again = infer(matching, page)
    assert again == result
    with matching.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(RelationRevision)) == 53
        rows = connection.execute(select(RelationRun.result)).scalars().all()
        assert sum(len(row["proposals"]) for row in rows) == 53
        assert all(len(row["proposals"]) <= 500 for row in rows)


def test_large_scope_recovers_committed_group_after_interruption(matching, monkeypatch):
    from genealogy_api.services.relationships import RelationshipService

    page = seed_page(matching, "\n".join([TEXT] * 53))
    original = RelationshipService.publish_inference

    async def interrupt(self, session, body, context, by_page, links, manifest, *args, **kwargs):
        if manifest.get("batch", {}).get("number") == 2:
            raise RuntimeError("synthetic worker interruption")
        return await original(
            self, session, body, context, by_page, links, manifest, *args, **kwargs
        )

    monkeypatch.setattr(RelationshipService, "publish_inference", interrupt)
    response = matching.client.post(
        "/api/v1/relationships/infer", json={"document_id": page["document_id"]}
    )
    assert response.status_code == 500
    with matching.engine.connect() as connection:
        persisted = connection.scalar(select(RelationRun.id))
        assert persisted
        assert connection.scalar(select(func.count()).select_from(RelationRun)) == 1
    assert (
        matching.client.get(f"/api/v1/documents/{page['document_id']}/structured").json()[
            "relationships_status"
        ]
        == "pending"
    )
    monkeypatch.setattr(RelationshipService, "publish_inference", original)
    recovered = infer(matching, page)
    assert recovered["run_ids"][0] == persisted
    assert len(recovered["relationship_ids"]) == 53
    with matching.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(RelationRevision)) == 53
    assert (
        matching.client.get(f"/api/v1/documents/{page['document_id']}/structured").json()[
            "relationships_status"
        ]
        == "current"
    )


def test_decisions_idempotence_conflict_and_append_only(matching):
    m = matching
    _, pid, d = parent(m)
    r, body = decide(m, d)
    assert r.status_code == 200, r.text
    assert m.client.post(f"/api/v1/relationships/{pid}/decision", json=body).json() == r.json()
    conflict, _ = decide(m, d, "reject")
    assert conflict.status_code == 409
    current = detail(m, pid)
    r2, _ = decide(m, current, "reject")
    assert r2.status_code == 200
    h = m.client.get(f"/api/v1/relationships/{pid}/history").json()
    assert h["decision_total"] == 2
    assert [d["previous_status"] for d in h["decisions"]] == ["proposed", "confirmed"]
    assert all(d["reviewer_id"] == "api-researcher" for d in h["decisions"])
    for table in (
        "relation_runs",
        "relation_revisions",
        "relation_evidence",
        "relation_dependencies",
        "relation_decisions",
    ):
        with pytest.raises(DBAPIError), m.engine.begin() as c:
            c.execute(text(f"DELETE FROM {table}"))
    with pytest.raises(DBAPIError), m.engine.begin() as c:
        c.execute(
            update(RelationProposal).where(RelationProposal.id == pid).values(origin="manual")
        )


def manual_body(d, **kw):
    return {
        "request_id": uuid4().hex,
        "subject_mention_id": d["source_endpoint"],
        "object_mention_id": d["target_endpoint"],
        "relationship": {"kind": "spouse"},
        "assertion": "Researcher manual assertion",
        **kw,
    }


def test_manual_without_automatic_proposal_authorship_and_marriages(matching):
    m = matching
    page = seed_page(m, "Петров Иван Петрович. Сидорова Анна Ивановна.")
    with m.engine.connect() as c:
        from genealogy_api.models import MatchingMention

        mids = list(c.scalars(select(MatchingMention.id)))
    assert len(mids) == 2
    body = {
        "request_id": uuid4().hex,
        "subject_mention_id": mids[0],
        "object_mention_id": mids[1],
        "relationship": {"kind": "spouse", "date": {"value": "1890", "precision": "exact"}},
        "assertion": "Manual historical assertion",
        "source_page_id": page["page_id"],
    }
    r = m.client.post("/api/v1/relationships/manual", json=body)
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["origin"] == "manual" and d["author_id"] == "api-researcher"
    assert d["confidence_percent"] is None and d["status"] == "confirmed"
    assert m.client.post("/api/v1/relationships/manual", json=body).json()["id"] == d["id"]
    other = {
        **body,
        "request_id": uuid4().hex,
        "relationship": {"kind": "spouse", "date": {"value": "1895", "precision": "exact"}},
    }
    assert m.client.post("/api/v1/relationships/manual", json=other).status_code == 201
    listed = m.client.get("/api/v1/relationships", params={"min_confidence": 100}).json()["items"]
    assert len(listed) == 2
    assert len({x["marriage_event"] for x in listed}) == 2
    forged = {**body, "author_id": "other"}
    assert m.client.post("/api/v1/relationships/manual", json=forged).status_code == 422
    missing = {**body, "request_id": uuid4().hex, "object_mention_id": "missing"}
    assert m.client.post("/api/v1/relationships/manual", json=missing).status_code == 404


def test_authentication_roles_and_forgery(matching):
    from auth_test_helpers import HASH, PASSWORD
    from genealogy_api.models import User

    m = matching
    page, pid, d = parent(m)
    assert decide(m, d, reviewer_id="forged")[0].status_code == 422
    m.client.headers.pop("Authorization")
    assert m.client.get("/api/v1/relationships").status_code == 401
    assert m.client.get(f"/api/v1/relationships/{pid}/history").status_code == 401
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
    assert m.client.get(f"/api/v1/relationships/{pid}").status_code == 200
    assert (
        m.client.post(
            "/api/v1/relationships/infer", json={"document_id": page["document_id"]}
        ).status_code
        == 403
    )
    assert decide(m, d)[0].status_code == 403
    assert m.client.post("/api/v1/relationships/manual", json=manual_body(d)).status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"document_id": "doc", "mention_ids": ["m"]},
        {"mention_ids": ["m", "m"]},
        {"mention_ids": ["m"] * 101},
        {"document_id": "../a"},
    ],
)
def test_infer_schemas_bounded(body):
    with pytest.raises(ValidationError):
        InferRequest.model_validate(body)


def test_reject_stale_reprocess_preserves_history(matching):
    m = matching
    page, pid, d = parent(m)
    r, _ = decide(m, d, "reject")
    assert r.status_code == 200
    base = m.client.get(f"/api/v1/documents/{page['document_id']}/results/{page['text_id']}").json()
    correction = m.client.post(
        f"/api/v1/documents/{page['document_id']}/results/{page['text_id']}/corrections",
        json={
            "correction_id": "c",
            "based_on_sha256": base["sha256"],
            "text": page["text"] + " Исправлено.",
        },
    )
    assert correction.status_code == 201, correction.text
    stale = detail(m, pid)
    assert not stale["current"] and stale["status"] == "rejected"
    assert decide(m, stale, "confirm")[0].status_code == 409
    assert (
        m.client.post(
            "/api/v1/relationships/infer", json={"document_id": page["document_id"]}
        ).status_code
        == 409
    )
    assert m.client.get(f"/api/v1/relationships/{pid}/history").json()["decision_total"] == 1


def test_unrelated_page_does_not_stale(matching):
    m = matching
    _, pid, _ = parent(m)
    seed_page(m, "Сидоров Алексей Иванович")
    assert detail(m, pid)["current"]


@pytest.mark.parametrize("kind", ["adoptive_parent", "sibling"])
def test_manual_adoption_and_symmetric_orientation(matching, kind):
    m = matching
    _, _, d = parent(m)
    body = manual_body(d, relationship={"kind": kind})
    r = m.client.post("/api/v1/relationships/manual", json=body)
    assert r.status_code == 201, r.text
    edge = r.json()
    assert edge["type"] == kind
    if kind == "sibling":
        assert edge["source_endpoint"] < edge["target_endpoint"]
        reverse = {
            **body,
            "request_id": uuid4().hex,
            "subject_mention_id": body["object_mention_id"],
            "object_mention_id": body["subject_mention_id"],
        }
        assert m.client.post("/api/v1/relationships/manual", json=reverse).status_code == 409


def test_low_confidence_stored_separately_from_display(matching, monkeypatch):
    import genealogy_api.services.relationships as module

    m = matching
    monkeypatch.setattr(
        module,
        "CONFIG",
        module.CONFIG.model_copy(update={"direct_weight": 1, "publication_threshold": 99}),
    )
    _, pid, d = parent(m)
    assert d["confidence_percent"] < 99
    assert m.client.get("/api/v1/relationships").json()["total"] == 0
    assert m.client.get("/api/v1/relationships?include_low_confidence=true").json()["total"] > 0
    assert decide(m, d)[0].status_code == 200
    assert pid in [x["id"] for x in m.client.get("/api/v1/relationships").json()["items"]]


def test_structured_fact_reprocess_retains_decision_and_old_revision(matching):
    from test_structured import body, post
    from test_structured import page as structured_page

    m = matching
    page = seed_page(m, TEXT + " Возраст: 30 лет.")
    output = infer(m, page)
    pid = next(i for i in output["relationship_ids"] if detail(m, i)["type"] == "parent")
    old = detail(m, pid)
    assert decide(m, old, "reject")[0].status_code == 200
    state = structured_page(m, page)
    fact = next(f for f in state["facts"] if f["predicate"] == "age")
    correction = body(
        state,
        fact["id"],
        operation="fact_value",
        value={"value": "31", "precision": "exact", "original": "31"},
    )
    r = post(m, page, correction)
    assert r.status_code == 201, r.text
    assert not detail(m, pid)["current"]
    infer(m, page)
    new = detail(m, pid)
    assert new["revision"] == 2 and new["status"] == "rejected" and new["current"]
    assert new["reviewed_revision_id"] == old["revision_id"]
    assert r.json()["id"] in new["result"]["dependency_ids"]
    history = m.client.get(new["history_url"]).json()
    assert history["revision_total"] == 2 and history["decision_total"] == 1
    assert history["revisions"][0]["result"] == old["result"]
    assert decide(m, old)[0].status_code == 409


def test_confirmed_kinship_uses_real_decisions_and_cited_inputs(matching):
    m = matching
    page = seed_page(m, "Петров Петр Иванович. Петров Иван Петрович. Петров Алексей Петрович.")
    from genealogy_api.models import MatchingMention

    with m.engine.connect() as c:
        mids = list(c.scalars(select(MatchingMention.id).order_by(MatchingMention.id)))
    assert len(mids) == 3
    assert not infer(m, page)["relationship_ids"]
    parents = []
    for child in mids[1:]:
        r = m.client.post(
            "/api/v1/relationships/manual",
            json={
                "request_id": uuid4().hex,
                "subject_mention_id": mids[0],
                "object_mention_id": child,
                "relationship": {"kind": "parent"},
                "assertion": "Independent researcher review",
                "source_page_id": page["page_id"],
            },
        )
        assert r.status_code == 201, r.text
        parents.append(r.json())
    assert (
        m.client.get(f"/api/v1/documents/{page['document_id']}/structured").json()[
            "relationships_status"
        ]
        == "stale"
    )
    output = infer(m, page)
    siblings = [
        detail(m, pid) for pid in output["relationship_ids"] if detail(m, pid)["type"] == "sibling"
    ]
    assert len(siblings) == 1
    h = [m.client.get(p["history_url"]).json()["decisions"][0]["id"] for p in parents]
    assert set(h) <= set(siblings[0]["result"]["dependency_ids"])
    assert siblings[0]["status"] == "proposed"
    assert decide(m, detail(m, parents[0]["id"]), "reject")[0].status_code == 200
    assert detail(m, siblings[0]["id"])["freshness"] == "stale"
    forged = m.client.post(
        "/api/v1/relationships/infer",
        json={
            "document_id": page["document_id"],
            "confirmed_links": [{"researcher_id": "arbitrary"}],
        },
    )
    assert forged.status_code == 422


def test_source_filter_period_pagination_and_safe_errors(matching):
    m = matching
    page, pid, d = parent(m)
    for year in ["1890", "1900"]:
        r = m.client.post(
            "/api/v1/relationships/manual",
            json=manual_body(
                d, relationship={"kind": "spouse", "date": {"value": year, "precision": "exact"}}
            ),
        )
        assert r.status_code == 201
    params = {
        "type": "spouse",
        "document_id": page["document_id"],
        "source_id": page["source_id"],
        "period_from": "1890",
        "period_to": "1890",
        "limit": 1,
    }
    r = m.client.get("/api/v1/relationships", params=params)
    assert r.status_code == 200 and r.json()["total"] == 1
    assert not m.client.get("/api/v1/relationships", params={**params, "offset": 1}).json()["items"]
    assert m.client.get("/api/v1/relationships/no-such-id").status_code == 404
    assert m.client.get(f"/api/v1/relationships/{pid}/history?limit=0").status_code == 422
    wrong_page = m.client.post(
        "/api/v1/relationships/manual", json=manual_body(d, source_page_id="another-page")
    )
    assert wrong_page.status_code == 422


def test_parallel_inference_and_decisions_no_duplicates(matching):
    from concurrent.futures import ThreadPoolExecutor

    from genealogy_api.schemas.relationships import InferRequest, RelationDecisionRequest
    from genealogy_api.service_errors import ServiceError
    from genealogy_api.services.auth import Principal
    from genealogy_api.services.relationships import RelationshipService
    from test_queue import run

    m = matching
    page = seed_page(m, TEXT)
    principal = Principal("api-researcher", "api-researcher", "researcher", "test-only")
    service = RelationshipService(m.database, m.settings)

    def inference(_):
        return run(service.infer(InferRequest(document_id=page["document_id"]), principal))

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(inference, range(2)))
    assert results[0] == results[1]
    d = detail(m, results[0]["relationship_ids"][0])

    def decision(action):
        try:
            run(
                service.decide(
                    d["id"],
                    RelationDecisionRequest(
                        revision_id=d["revision_id"],
                        expected_decision_version=0,
                        request_id=uuid4().hex,
                        action=action,
                    ),
                    principal,
                )
            )
            return 200
        except ServiceError as e:
            return e.status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(decision, ["confirm", "reject"])) == [200, 409]
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(RelationRun)) == 1
        assert c.scalar(select(func.count()).select_from(RelationRevision)) == len(
            results[0]["relationship_ids"]
        )
        assert c.scalar(select(func.count()).select_from(RelationDecision)) == 1


def test_worker_publication_retry_and_lease_fence(matching, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from genealogy_api.models import JobOutbox, ProcessingJob
    from genealogy_api.processing import ProcessingContext
    from genealogy_api.services.documents import OriginalImageService
    from genealogy_api.services.queue import JobQueueService
    from genealogy_api.worker import run_delivery
    from test_queue import run

    m = matching
    page = seed_page(m, TEXT)
    # The seed fixture creates a queued extraction provenance job; retire it as a real completed attempt.
    from genealogy_api.services.jobs import ProcessingJobService

    async def setup():
        async with m.database.transaction() as session:
            job = await session.scalar(
                select(ProcessingJob).where(ProcessingJob.document_id == page["document_id"])
            )
            await ProcessingJobService(session).start(job.id, "extraction")
            await ProcessingJobService(session).finish(job.id)

    run(setup())
    settings = m.settings.model_copy(
        update={
            "processing_enabled": True,
            "processing_handler": "genealogy_api.relationship_pipeline:process",
            "auto_relationship_inference": True,
        }
    )
    queue = JobQueueService(m.database, m.storage, settings)
    job = run(queue.request(page["document_id"], "genealogy"))
    with m.engine.connect() as c:
        delivery = c.scalar(select(JobOutbox.id))
    # A crash before publication is recoverable through the existing lease/attempt/outbox.
    claim = run(queue.claim(delivery))
    with m.engine.begin() as c:
        c.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == job.id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert run(queue.recover()) == 1
    with m.engine.connect() as c:
        second = c.scalar(select(JobOutbox.id).where(JobOutbox.id != delivery))
    # retry uses configured backoff; make the test delivery immediately due.
    with m.engine.begin() as c:
        c.execute(
            update(JobOutbox).where(JobOutbox.id == second).values(available_at=datetime.now(UTC))
        )
    assert run(run_delivery(second, queue))
    assert not run(run_delivery(second, queue))
    state = run(queue.get(job.id))
    assert (
        state.status == "completed" and state.stage == "relationships" and state.attempt_count == 2
    )
    assert state.attempts[0].failure_code == "WORKER_INTERRUPTED"
    assert (
        m.client.get(f"/api/v1/documents/{page['document_id']}/structured").json()["tree_status"]
        == "pending"
    )
    with m.engine.connect() as c:
        count = c.scalar(select(func.count()).select_from(RelationRun))
    from genealogy_api.processing import LeaseLost
    from genealogy_api.services.relationships import RelationshipService

    async def report(stage):
        pass

    from genealogy_api.services.results import ResultService

    ctx = ProcessingContext(
        *claim[:5],
        claim[-1],
        OriginalImageService(m.database, m.storage),
        report,
        ResultService(m.database, settings, queue),
    )
    with pytest.raises(LeaseLost):
        run(
            RelationshipService(m.database, settings).infer(
                InferRequest(document_id=page["document_id"]), context=ctx
            )
        )
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(RelationRun)) == count


def test_auto_corrections_use_existing_outbox(matching):
    from genealogy_api.models import JobOutbox, ProcessingJob
    from genealogy_api.services.jobs import ProcessingJobService
    from test_queue import run
    from test_structured import body, post
    from test_structured import page as structured_page

    m = matching
    page, _, d = parent(m)

    async def finish_seed():
        async with m.database.transaction() as session:
            job = await session.scalar(
                select(ProcessingJob).where(ProcessingJob.document_id == page["document_id"])
            )
            await ProcessingJobService(session).start(job.id, "extraction")
            await ProcessingJobService(session).finish(job.id)

    run(finish_seed())
    m.app.state.settings = m.settings.model_copy(update={"auto_relationship_inference": True})
    state = structured_page(m, page)
    request = body(state, page["mention_id"])
    r = post(m, page, request)
    assert r.status_code == 201, r.text
    with m.engine.connect() as c:
        assert (
            c.scalar(select(ProcessingJob.kind).where(ProcessingJob.status == "queued"))
            == "genealogy"
        )
        assert c.scalar(select(func.count()).select_from(JobOutbox)) == 1
    assert post(m, page, request).status_code == 201
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(JobOutbox)) == 1


@pytest.mark.parametrize("operation", ["infer", "decision"])
def test_real_postgresql_multiprocess_races(matching, operation):
    import multiprocessing

    from relationship_process import race

    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Multi-process row locking requires real opt-in PostgreSQL")
    page = seed_page(m, TEXT)
    if operation == "decision":
        d = detail(m, infer(m, page)["relationship_ids"][0])
        bodies = [
            {
                "id": d["id"],
                "revision_id": d["revision_id"],
                "expected_decision_version": 0,
                "request_id": uuid4().hex,
                "action": action,
            }
            for action in ("confirm", "reject")
        ]
    else:
        bodies = [{"document_id": page["document_id"]}] * 2
    ctx = multiprocessing.get_context("spawn")
    start, output = ctx.Event(), ctx.Queue()
    processes = [
        ctx.Process(
            target=race,
            args=(
                operation,
                m.engine.url.set(drivername="postgresql+psycopg"),
                m.args,
                (str(m.settings.file_storage_root), str(m.settings.result_storage_root)),
                body,
                start,
                output,
            ),
        )
        for body in bodies
    ]
    try:
        for process in processes:
            process.start()
        start.set()
        results = [output.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=30)
            assert process.exitcode == 0
        if operation == "infer":
            assert [r[0] for r in results] == [200, 200], results
            assert results[0][1] == results[1][1]
        else:
            assert sorted(r[0] for r in results) == [200, 409], results
            with m.engine.connect() as c:
                assert c.scalar(select(func.count()).select_from(RelationDecision)) == 1
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=10)
        output.close()


def test_crash_before_commit_rolls_back_and_retry_is_idempotent(matching, monkeypatch):
    from genealogy_api.services.relationships import RelationshipService

    m = matching
    page = seed_page(m, TEXT)
    original = RelationshipService.save_revision

    async def crash(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError("test crash after revision flush")

    monkeypatch.setattr(RelationshipService, "save_revision", crash)
    r = m.client.post("/api/v1/relationships/infer", json={"document_id": page["document_id"]})
    assert r.status_code == 500 and r.json() == {"error": "Internal server error"}
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(RelationRun)) == 0
        assert c.scalar(select(func.count()).select_from(RelationProposal)) == 0
    monkeypatch.setattr(RelationshipService, "save_revision", original)
    result = infer(m, page)
    assert result == infer(m, page)


def test_migration_0005_to_0006_preserves_existing_ledgers(empty_store):
    from alembic import command
    from genealogy_api.models import (
        ArtifactPayload,
        ArtifactVersion,
        Document,
        DocumentPage,
        MatchDecision,
        MatchingMention,
        MatchingPage,
        MatchingRecord,
        MatchProposal,
        MatchRevision,
        ProcessingJob,
        ProcessingJobAttempt,
        StoredFile,
        User,
    )
    from test_database import config

    engine = empty_store[0]
    with engine.begin() as c:
        cfg = config()
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "0005_c015")
        c.execute(
            User.__table__.insert().values(
                id="reviewer", login="retained", role="researcher", password_hash="retained-hash"
            )
        )
        # Seed the historical schema without defaults from the current ORM.
        c.execute(
            text(
                "INSERT INTO documents(id,kind,title,source_id) "
                "VALUES ('doc','metric_book','Retained document','src')"
            )
        )
        for fid in ("original", "ocr-file", "extraction-file"):
            c.execute(
                StoredFile.__table__.insert().values(
                    id=fid,
                    storage_key=fid,
                    mime_type="application/json",
                    size_bytes=7,
                    sha256="a" * 64,
                )
            )
        c.execute(
            DocumentPage.__table__.insert().values(
                id="page", document_id="doc", page_number=1, original_file_id="original"
            )
        )
        c.execute(
            ProcessingJob.__table__.insert().values(
                id="job", document_id="doc", kind="extraction", status="queued", stage="pending"
            )
        )
        c.execute(
            ProcessingJobAttempt.__table__.insert().values(
                id="attempt",
                job_id="job",
                document_id="doc",
                attempt_number=1,
                status="queued",
                stage="pending",
            )
        )
        for aid, kind, parent in [
            ("ocr", "recognition", None),
            ("extraction", "extraction", "ocr"),
        ]:
            c.execute(
                ArtifactVersion.__table__.insert().values(
                    id=aid,
                    document_id="doc",
                    page_id="page",
                    attempt_id="attempt",
                    file_id=aid + "-file",
                    artifact_kind=kind,
                    origin="automatic",
                    parent_version_id=parent,
                )
            )
            c.execute(
                ArtifactPayload.__table__.insert().values(
                    artifact_version_id=aid, payload={"unchanged": "Исторический текст", "id": aid}
                )
            )
        c.execute(
            MatchingPage.__table__.insert().values(
                page_id="page", extraction_id="extraction", text_id="ocr"
            )
        )
        for mid in ("m1", "m2"):
            c.execute(MatchingMention.__table__.insert().values(id=mid, page_id="page"))
            c.execute(
                MatchingRecord.__table__.insert().values(
                    id="r" + mid,
                    mention_id=mid,
                    document_id="doc",
                    page_id="page",
                    extraction_id="extraction",
                    text_id="ocr",
                    source_signature="s",
                    prepared={"retained": mid},
                )
            )
        c.execute(
            MatchProposal.__table__.insert().values(
                id="match", left_mention_id="m1", right_mention_id="m2", status="confirmed"
            )
        )
        c.execute(
            MatchRevision.__table__.insert().values(
                id="revision",
                proposal_id="match",
                revision=1,
                fingerprint="fp",
                left_record_id="rm1",
                right_record_id="rm2",
                score=40,
                result={"retained": True},
            )
        )
        c.execute(
            MatchDecision.__table__.insert().values(
                id="decision",
                proposal_id="match",
                revision_id="revision",
                reviewer_id="reviewer",
                action="confirm",
                previous_status="proposed",
                reason="retained",
            )
        )
        tables = [
            User,
            Document,
            DocumentPage,
            StoredFile,
            ArtifactVersion,
            ArtifactPayload,
            MatchingMention,
            MatchingRecord,
            MatchProposal,
            MatchRevision,
            MatchDecision,
        ]
        from sqlalchemy import MetaData, Table

        historical = MetaData()
        projections = {
            t.__tablename__: Table(t.__tablename__, historical, autoload_with=c) for t in tables
        }
        before = {
            name: list(c.execute(select(table)).mappings()) for name, table in projections.items()
        }
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")
        after = {
            name: list(c.execute(select(table)).mappings()) for name, table in projections.items()
        }
        assert after == before


def test_correction_during_analysis_is_serialized_and_old_output_is_stale(matching, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    import genealogy_api.services.relationships as module

    m = matching
    page = seed_page(m, TEXT)
    base = m.client.get(f"/api/v1/documents/{page['document_id']}/results/{page['text_id']}").json()
    original = module.infer_relationships
    started, release = threading.Event(), threading.Event()

    def paused(*args):
        started.set()
        assert release.wait(5)
        return original(*args)

    monkeypatch.setattr(module, "infer_relationships", paused)
    with ThreadPoolExecutor(2) as pool:
        analysis = pool.submit(infer, m, page)
        assert started.wait(5)
        correction = pool.submit(
            m.client.post,
            f"/api/v1/documents/{page['document_id']}/results/{page['text_id']}/corrections",
            json={
                "correction_id": "during-analysis",
                "based_on_sha256": base["sha256"],
                "text": page["text"] + " Исправлено.",
            },
        )
        time.sleep(0.1)
        release.set()
        output = analysis.result(timeout=10)
        r = correction.result(timeout=10)
    assert r.status_code == 201, r.text
    assert all(not detail(m, pid)["current"] for pid in output["relationship_ids"])
    assert m.client.get("/api/v1/relationships").json()["total"] == 0


def test_expired_fence_after_computation_rolls_back_everything(matching, monkeypatch):
    import time
    from datetime import UTC, datetime, timedelta

    import genealogy_api.services.relationships as module
    from genealogy_api.models import JobOutbox, ProcessingJob
    from genealogy_api.processing import LeaseLost, ProcessingContext
    from genealogy_api.services.documents import OriginalImageService
    from genealogy_api.services.jobs import ProcessingJobService
    from genealogy_api.services.queue import JobQueueService
    from genealogy_api.services.results import ResultService
    from test_queue import run

    m = matching
    page = seed_page(m, TEXT)

    async def finish_seed():
        async with m.database.transaction() as session:
            job = await session.scalar(
                select(ProcessingJob).where(ProcessingJob.document_id == page["document_id"])
            )
            await ProcessingJobService(session).start(job.id, "extraction")
            await ProcessingJobService(session).finish(job.id)

    run(finish_seed())
    settings = m.settings.model_copy(
        update={
            "processing_enabled": True,
            "processing_handler": "genealogy_api.relationship_pipeline:process",
        }
    )
    queue = JobQueueService(m.database, m.storage, settings)
    job = run(queue.request(page["document_id"], "genealogy"))
    with m.engine.connect() as c:
        delivery = c.scalar(select(JobOutbox.id))
    claim = run(queue.claim(delivery))
    original = module.infer_relationships

    def delayed(*args):
        # Expire the DB-clock fence while computation is in progress.
        time.sleep(0.4)
        return original(*args)

    monkeypatch.setattr(module, "infer_relationships", delayed)
    with m.engine.begin() as c:
        c.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == job.id)
            .values(lease_expires_at=datetime.now(UTC) + timedelta(seconds=0.2))
        )

    async def report(stage):
        pass

    ctx = ProcessingContext(
        *claim[:5],
        claim[-1],
        OriginalImageService(m.database, m.storage),
        report,
        ResultService(m.database, settings, queue),
    )
    with pytest.raises(LeaseLost):
        run(
            module.RelationshipService(m.database, settings).infer(
                InferRequest(document_id=page["document_id"]), context=ctx
            )
        )
    with m.engine.connect() as c:
        for model in (RelationRun, RelationProposal, RelationRevision):
            assert c.scalar(select(func.count()).select_from(model)) == 0


def test_document_scope_detects_new_unprocessed_pages(matching):
    from test_uploads import image_bytes

    m = matching
    page, pid, _ = parent(m)
    r = m.client.post(
        f"/api/v1/documents/{page['document_id']}/pages",
        files={"file": ("second.png", image_bytes(), "application/octet-stream")},
        data={"page_number": "2"},
    )
    assert r.status_code == 201, r.text
    assert not detail(m, pid)["current"]
    state = m.client.get(f"/api/v1/documents/{page['document_id']}/structured").json()
    assert state["relationships_status"] == "stale" and state["tree_status"] == "pending"


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_decision_version": -1},
        {"action": "automatic-confirm"},
        {"request_id": "../bad"},
        {"reviewer_id": "forged"},
    ],
)
def test_decision_schema_rejects_unsafe_requests(changes):
    from genealogy_api.schemas.relationships import RelationDecisionRequest

    with pytest.raises(ValidationError):
        RelationDecisionRequest.model_validate(
            {
                "revision_id": "r1",
                "expected_decision_version": 0,
                "request_id": "request-1",
                "action": "confirm",
                **changes,
            }
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"assertion": "   "},
        {"object_mention_id": "m1"},
        {"author_id": "forged"},
        {"relationship": {"kind": "parent", "parentage": "adoptive"}},
        {"relationship": {"kind": "spouse", "event_id": "a" * 201}},
    ],
)
def test_manual_schema_preserves_semantics_and_bounds(changes):
    from genealogy_api.schemas.relationships import ManualRelationRequest

    with pytest.raises(ValidationError):
        ManualRelationRequest.model_validate(
            {
                "request_id": "manual-1",
                "subject_mention_id": "m1",
                "object_mention_id": "m2",
                "relationship": {"kind": "parent"},
                "assertion": "Reviewed",
                **changes,
            }
        )


def test_queued_genealogy_promotes_to_corrected_extraction(matching):
    from genealogy_api.models import JobOutbox, ProcessingJob
    from genealogy_api.services.jobs import ProcessingJobService
    from genealogy_api.services.queue import JobQueueService
    from test_queue import run

    m = matching
    page = seed_page(m, TEXT)

    async def finish_seed():
        async with m.database.transaction() as session:
            job = await session.scalar(
                select(ProcessingJob).where(ProcessingJob.document_id == page["document_id"])
            )
            await ProcessingJobService(session).start(job.id, "extraction")
            await ProcessingJobService(session).finish(job.id)

    run(finish_seed())
    settings = m.settings.model_copy(update={"auto_relationship_inference": True})
    m.app.state.settings = settings
    queue = JobQueueService(m.database, m.storage, settings)
    job = run(queue.request(page["document_id"], "genealogy"))
    base = m.client.get(f"/api/v1/documents/{page['document_id']}/results/{page['text_id']}").json()
    r = m.client.post(
        f"/api/v1/documents/{page['document_id']}/results/{page['text_id']}/corrections",
        json={
            "correction_id": "queued-correction",
            "based_on_sha256": base["sha256"],
            "text": page["text"] + " Коррекция.",
        },
    )
    assert r.status_code == 201, r.text
    with m.engine.connect() as c:
        row = c.execute(
            select(ProcessingJob.kind, ProcessingJob.input_version_ids).where(
                ProcessingJob.id == job.id
            )
        ).one()
        assert row.kind == "extraction" and row.input_version_ids == [r.json()["id"]]
        assert c.scalar(select(func.count()).select_from(JobOutbox)) == 1


def test_worker_chains_extraction_into_relationships_without_feedback(matching):
    from genealogy_api.models import JobOutbox, ProcessingJob
    from genealogy_api.processing import HandlerResult
    from genealogy_api.services.jobs import ProcessingJobService
    from genealogy_api.services.queue import JobQueueService
    from genealogy_api.worker import run_delivery
    from test_queue import run

    m = matching
    page = seed_page(m, TEXT)

    async def finish_seed():
        async with m.database.transaction() as session:
            job = await session.scalar(
                select(ProcessingJob).where(ProcessingJob.document_id == page["document_id"])
            )
            await ProcessingJobService(session).start(job.id, "extraction")
            await ProcessingJobService(session).finish(job.id)

    run(finish_seed())
    settings = m.settings.model_copy(
        update={
            "auto_relationship_inference": True,
            "processing_enabled": True,
            "processing_handler": "test-only:unused",
        }
    )
    queue = JobQueueService(m.database, m.storage, settings)
    job = run(queue.request(page["document_id"], "extraction"))
    with m.engine.connect() as c:
        delivery = c.scalar(select(JobOutbox.id))

    async def extracted(context):
        # Synthetic trusted handler over the already persisted extraction; no OCR/model claim.
        return HandlerResult(completed=True, stage="extraction")

    assert run(run_delivery(delivery, queue, extracted))
    state = run(queue.get(job.id))
    assert state.stage == "relationships" and state.status == "completed"
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(RelationRun)) == 1
        assert (
            c.scalar(
                select(func.count())
                .select_from(ProcessingJob)
                .where(ProcessingJob.status.in_(["queued", "running"]))
            )
            == 0
        )
        assert c.scalar(select(func.count()).select_from(JobOutbox)) == 1


def test_new_algorithm_qualifiers_cannot_replace_confirmed_semantics(matching, monkeypatch):
    import genealogy_api.services.relationships as module
    from test_structured import body, post
    from test_structured import page as structured_page

    m = matching
    page = seed_page(m, TEXT + " Возраст: 30 лет.")
    pid = next(i for i in infer(m, page)["relationship_ids"] if detail(m, i)["type"] == "parent")
    old = detail(m, pid)
    assert decide(m, old)[0].status_code == 200
    state = structured_page(m, page)
    fact = next(f for f in state["facts"] if f["predicate"] == "age")
    assert (
        post(
            m,
            page,
            body(
                state,
                fact["id"],
                operation="fact_value",
                value={"value": "31", "precision": "exact"},
            ),
        ).status_code
        == 201
    )
    original = module.infer_relationships

    def future_algorithm(*args):
        result = original(*args)
        # Deliberately simulate a changed automatic semantic qualifier. It has no human review.
        return result.model_copy(
            update={
                "proposals": tuple(
                    p.model_copy(
                        update={
                            "relationship": p.relationship.model_copy(
                                update={"parentage": "biological"}
                            )
                        }
                    )
                    if p.relationship.kind == "parent"
                    else p
                    for p in result.proposals
                )
            }
        )

    monkeypatch.setattr(module, "infer_relationships", future_algorithm)
    infer(m, page)
    current = detail(m, pid)
    assert current["status"] == "confirmed" and current["current"]
    assert current["result"]["relationship"]["parentage"] == "biological"
    assert current["parentage"] == "unknown" and current["relationship"]["parentage"] == "unknown"
    assert current["reviewed_revision_id"] == old["revision_id"]
    assert current["reviewed_evidence_current"] is False
    assert current["reviewed_source_refs"] == old["source_refs"]


def test_graph_snapshot_matches_authorized_catalogue_before_and_after_review(matching):
    page, pid, row = parent(matching)
    url = "/api/v1/relationships"
    for reviewed in (False, True):
        if reviewed:
            response, _ = decide(matching, row)
            assert response.status_code == 200
        scope = {"document_id": page["document_id"], "participant_id": row["source_endpoint"]}
        full = matching.client.get(
            url, params={**scope, "include_stale": True, "include_low_confidence": True}
        ).json()
        result = matching.client.get(url + "/graph/snapshot", params=scope)
        assert result.status_code == 200
        graph = result.json()
        assert graph["publication_threshold"] == full["publication_threshold"]
        assert graph["total"] == full["total"] == len(graph["items"])
        assert [x["id"] for x in graph["items"]] == [x["id"] for x in full["items"]]
        assert pid in {x["id"] for x in graph["items"]}
        for edge, original in zip(graph["items"], full["items"], strict=True):
            assert "input_versions" not in edge
            assert edge == {key: original[key] for key in edge}

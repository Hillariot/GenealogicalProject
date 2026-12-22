"""C-01 integration with real auth, database transactions and stored extraction; synthetic unless labelled replay."""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from genealogy_api.models import (
    ArtifactVersion,
    Document,
    MatchDecision,
    MatchingPage,
    MatchingRecord,
    MatchProposal,
    MatchRevision,
    ProcessingJob,
    ProcessingJobAttempt,
    User,
)
from genealogy_api.services.matches import MatchingService
from genealogy_api.services.results import ResultService
from genealogy_extraction import BaselineExtractor, ExtractionRequest
from sqlalchemy import event, func, select, update
from sqlalchemy.exc import DBAPIError
from test_database import empty_store as empty_store
from test_database import store as store
from test_queue import run
from test_uploads import api as api
from test_uploads import upload

ROOT = Path(__file__).resolve().parents[5]


@pytest.fixture
def matching(api, tmp_path):
    api.settings = api.settings.model_copy(update={"result_storage_root": tmp_path / "results"})
    api.app.state.settings = api.settings
    api.matching = MatchingService(api.database, api.settings)
    api.results = ResultService(api.database, api.settings)
    return api


def seed_page(m, text, label=None, raw_extraction=None, *, valid_ocr=False):
    doc = upload(m).json()
    page = doc["pages"][0]["id"]
    token = label or uuid4().hex
    job_id, attempt_id = "job-" + token, "attempt-" + token
    with m.engine.begin() as c:
        source = c.scalar(select(Document.source_id).where(Document.id == doc["id"]))
        if source is None:
            source = "source-" + token
            c.execute(update(Document).where(Document.id == doc["id"]).values(source_id=source))
        c.execute(
            ProcessingJob.__table__.insert().values(
                id=job_id,
                document_id=doc["id"],
                kind="extraction",
                status="queued",
                stage="pending",
            )
        )
        c.execute(
            ProcessingJobAttempt.__table__.insert().values(
                id=attempt_id,
                job_id=job_id,
                document_id=doc["id"],
                attempt_number=1,
                status="queued",
                stage="pending",
            )
        )
    text_id = "text-" + token
    extraction_id = "extract-" + token
    request = ExtractionRequest(
        document_id=doc["id"], page_id=page, source_id=source, input_version_id=text_id, text=text
    )
    extraction = BaselineExtractor().extract(request).model_dump(mode="json")
    if raw_extraction:
        extraction = raw_extraction(extraction)
    snapshot = {
        "id": source,
        "title": doc["title"],
        "kind": "other",
        "url": None,
        "original_text": text,
        "archive_description": {
            k: None for k in ["repository", "fond", "inventory", "file", "sheets", "description"]
        },
    }

    recognition_data = None
    if valid_ocr:
        from types import SimpleNamespace

        from genealogy_api.services.documents import OriginalImageService
        from test_results import make_payload

        ctx = SimpleNamespace(
            attempt_id=attempt_id,
            document_id=doc["id"],
            originals=OriginalImageService(m.database, m.storage),
        )
        recognition_data = make_payload(m, ctx, page, text=text)

    async def write():
        async with m.database.transaction() as s:
            await m.results._record(
                s,
                text_id,
                doc["id"],
                page,
                "recognition",
                {
                    "stage": "recognition",
                    "source_snapshot": snapshot,
                    "data": recognition_data
                    or {
                        "status": "completed",
                        "quality_status": "not_evaluated",
                        "processing_id": token,
                        "source": {
                            "ids": {"source_id": source, "document_id": doc["id"], "page_id": page},
                            "image_id": "fixture-image",
                            "image": {"sha256": "0" * 64},
                        },
                        "attempts": [
                            {
                                "attempt_id": "fixture-attempt",
                                "result_sha256": "0" * 64,
                                "result": {
                                    "recognized_text": text,
                                    "regions": [],
                                    "model_id": "fixture-only",
                                    "model_version": "fixture",
                                    "status": "success",
                                    "runtime": {"seconds": 0},
                                },
                            }
                        ],
                    },
                },
                attempt_id=attempt_id,
            )
            envelope = {
                "schema_version": "1.0",
                "stage": "extraction",
                "document_id": doc["id"],
                "page_id": page,
                "artifact_version_id": extraction_id,
                "input_version_id": text_id,
                "source_snapshot": snapshot,
                "data": extraction,
            }
            await m.results._record(
                s,
                extraction_id,
                doc["id"],
                page,
                "extraction",
                envelope,
                attempt_id=attempt_id,
                parent_id=text_id,
            )

    run(write())
    return {
        "document_id": doc["id"],
        "page_id": page,
        "text_id": text_id,
        "extraction_id": extraction_id,
        "attempt_id": attempt_id,
        "mention_id": extraction["mentions"][0]["id"] if extraction["mentions"] else None,
        "text": text,
        "source_id": source,
    }


def search(m, name="Петров Иван Петрович", **body):
    response = m.client.post("/api/v1/matches/search", json={"name": name, **body})
    assert response.status_code == 200, response.text
    return response.json()


def refresh(m, mid):
    response = m.client.post(f"/api/v1/mentions/{mid}/matches", json={})
    assert response.status_code == 200, response.text
    return response.json()


def detail(m, pid):
    response = m.client.get("/api/v1/matches/" + pid)
    assert response.status_code == 200, response.text
    return response.json()


def pair(m):
    a = seed_page(m, "Петров Иван Петрович родился 1860 года; место рождения: Тула", "old")
    b = seed_page(m, "Петровъ Иванъ Петровичъ родился 1860 года; место рождения: Тула", "new")
    ids = refresh(m, a["mention_id"])["match_ids"]
    assert len(ids) == 1
    return a, b, ids[0]


def test_search_global_rank_sources_and_two_person_demonstration(matching):
    m = matching
    a, b, pid = pair(m)
    other = seed_page(
        m, "Сидоров Алексей Иванович родился 1880 года; место рождения: Самара", "other"
    )
    seed_page(m, "Петров Иван Петрович родился 1900 года; место рождения: Москва", "wrong")
    found = search(
        m,
        facts=[
            {"predicate": "birth_date", "value": {"value": "1860", "precision": "exact"}},
            {"predicate": "birth_place", "value": {"value": "Тула", "precision": "exact"}},
        ],
    )
    assert {x["candidate"]["mention_id"] for x in found["items"][:2]} == {
        a["mention_id"],
        b["mention_id"],
    }
    first = found["items"][0]
    assert first["candidate"]["person_id"] is None
    assert first["candidate"]["record"]["record"]["mention"]["source_refs"][0]["source_id"] in {
        a["source_id"],
        b["source_id"],
    }
    assert m.client.get(first["candidate"]["image_url"]).status_code == 200
    second = search(m, "Сидоров Алексей Иванович", document_id=other["document_id"])
    assert second["items"][0]["candidate"]["mention_id"] == other["mention_id"]
    d = detail(m, pid)
    for action, expected in [("confirm", "confirmed"), ("reject", "rejected")]:
        response = m.client.post(
            f"/api/v1/matches/{pid}/decision",
            json={"action": action, "revision_id": d["revision_id"]},
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == expected and response.json()["merge_performed"] is False
    saved = detail(m, pid)
    assert [x["previous_status"] for x in saved["decisions"]] == ["proposed", "confirmed"]
    assert all(x["reviewer_id"] == "api-researcher" for x in saved["decisions"])
    write_evidence(
        "synthetic-demo",
        {
            "synthetic": True,
            "input": {"name": "Петров Иван Петрович", "birth_date": "1860", "birth_place": "Тула"},
            "search": found,
            "second_query": second,
            "proposal": saved,
        },
    )
    assert saved["left"]["record"]["record"]["mention"]["source_refs"][0]["quote"]
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(Document)) == 4
        assert c.scalar(select(func.count()).select_from(MatchingRecord)) == 4


@pytest.mark.parametrize(
    "name",
    [
        "Петров Иван Петрович",
        "Петровъ Иванъ Петровичъ",
        "Петр0в Иван Петрович",
        "Петров Иван",
        "Петров",
    ],
)
def test_name_variants_and_incomplete_search(matching, name):
    a = seed_page(matching, "Петров Иван Петрович родился 1860 года")
    assert search(matching, name)["items"][0]["candidate"]["mention_id"] == a["mention_id"]


def test_name_search_relevance_before_pagination(matching, monkeypatch):
    names = [
        "Неборак Егор",
        "Неборак Сергей",
        "Неборакъ Иванъ",
        "Ветлугин Борис Петрович",
        "Ветлугинъ Иванъ",
        "Фёдоров Алексей",
        "Иванов Пётр",
        "Иван Петров",
        "Кузнец0в Павел",
        "Кузьмин Павел",
        "Семёновъ Ѳеодоръ",
        "Семёнова Мария",
        "Бородин Пётр",
    ]

    def extracted(data):
        request = data["request"]
        data.update(mentions=[], spans=[], facts=[], locations=[])
        start = 0
        for i, name in enumerate(names):
            mid = f"search-regression-{i}"
            data["mentions"].append(
                {
                    "id": mid,
                    "name": {"value": name, "original": name, "precision": "exact"},
                    "original_text": name,
                    "source_refs": [
                        {
                            **{k: request[k] for k in ("source_id", "document_id", "page_id")},
                            "quote": name,
                        }
                    ],
                }
            )
            data["spans"].append({"entity_id": mid, "start": start, "end": start + len(name)})
            start += len(name) + 1
        return data

    seed_page(matching, "\n".join(names), raw_extraction=extracted)
    cases = {
        "Неборак": {0, 1, 2},
        "Борис": {3},
        "Ветлугин": {3, 4},
        "Федоров": {5},
        "Иванов": {6},
        "Кузнецов": {8},
        "Феодор Семенов": {10},
    }
    # The v3.3.4 output accepted every current candidate with score >= 0.
    # Measure that exact ranking rule on the same extracted records and keys.
    import genealogy_api.services.matches as matching_module
    from genealogy_matching.ranking import Explanation

    baseline = {}
    with monkeypatch.context() as patch:
        patch.setattr(
            matching_module,
            "name_search_relevance",
            lambda *_: Explanation(code="BASELINE", description="Baseline", kind="uncertain"),
        )
        for query in cases:
            baseline[query] = search(matching, query)
    assert baseline["Неборак"]["total"] > len(cases["Неборак"])
    before_true = before_returned = after_true = expected_total = 0
    for query, indices in cases.items():
        expected = {names[i] for i in indices}
        first = search(matching, query, limit=1)
        result = search(matching, query)
        actual = {
            item["candidate"]["record"]["record"]["mention"]["name"]["value"]
            for item in result["items"]
        }
        assert actual == expected, (query, expected, actual)
        assert first["total"] == result["total"] == len(expected)
        assert all(
            item["comparison"]["explanations"][0]["code"].startswith("SEARCH_NAME_")
            for item in result["items"]
        )
        old_names = {
            item["candidate"]["record"]["record"]["mention"]["name"]["value"]
            for item in baseline[query]["items"]
        }
        before_true += len(expected & old_names)
        before_returned += len(old_names)
        after_true += len(actual & expected)
        expected_total += len(expected)
    print(
        f"NAME_SEARCH_QUALITY baseline={before_true}/{before_returned} recall={before_true}/{expected_total} after={after_true}/{expected_total}"
    )


def test_filters_pagination_and_bounds(matching):
    m = matching
    a, b, _ = pair(m)
    all_results = search(m, limit=1)
    next_page = search(m, limit=1, offset=1)
    assert all_results["total"] == 2 and all_results["items"][0] != next_page["items"][0]
    assert search(m, source_id=a["source_id"])["total"] == 1
    assert search(m, document_id=b["document_id"])["total"] == 1
    assert search(m, min_score=100)["total"] == 0
    assert search(m, offset=199)["items"] == []
    for body in [
        {"name": "Иван", "limit": 101},
        {"name": "Иван", "offset": 200},
        {"name": "x" * 513},
        {"name": "Иван", "reviewer_id": "fake"},
        {
            "name": "Иван",
            "facts": [
                {"predicate": "birth_date", "value": {"precision": "exact", "value": "1860-19-44"}}
            ],
        },
    ]:
        assert m.client.post("/api/v1/matches/search", json=body).status_code == 422


def test_canonical_idempotence_and_rejection_preserved(matching):
    m = matching
    a, b, pid = pair(m)
    d = detail(m, pid)
    assert (
        m.client.post(
            f"/api/v1/matches/{pid}/decision",
            json={"action": "reject", "revision_id": d["revision_id"]},
        ).status_code
        == 200
    )
    for mid in (a["mention_id"], b["mention_id"], a["mention_id"]):
        assert refresh(m, mid)["match_ids"] == [pid]
    again = detail(m, pid)
    assert again["status"] == "rejected" and again["revision_id"] == d["revision_id"]
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(MatchProposal)) == 1
        assert c.scalar(select(func.count()).select_from(MatchRevision)) == 1
        assert c.scalar(select(func.count()).select_from(MatchDecision)) == 1


def test_auth_roles_and_author_spoofing(matching):
    m = matching
    a, b, pid = pair(m)
    d = detail(m, pid)
    write_paths = [
        ("/api/v1/matches/index", {}),
        (f"/api/v1/mentions/{a['mention_id']}/matches", {}),
        (f"/api/v1/matches/{pid}/decision", {"action": "confirm", "revision_id": d["revision_id"]}),
    ]
    reads = [
        f"/api/v1/mentions/{a['mention_id']}",
        f"/api/v1/mentions/{a['mention_id']}/matches",
        f"/api/v1/matches/{pid}",
        f"/api/v1/matches/{pid}/revisions",
    ]
    token = m.client.headers.pop("Authorization")
    query = {"name": "Петров Иван Петрович", "document_id": a["document_id"]}
    assert m.client.post("/api/v1/matches/search", json=query).status_code == 401
    for path in reads:
        assert m.client.get(path).status_code == 401
    for path, body in write_paths:
        assert m.client.post(path, json=body).status_code == 401
    m.client.headers["Authorization"] = token
    assert (
        m.client.post(
            f"/api/v1/matches/{pid}/decision",
            json={"action": "confirm", "revision_id": d["revision_id"], "reviewer_id": "someone"},
        ).status_code
        == 422
    )
    with m.engine.begin() as c:
        c.execute(update(User).where(User.id == "api-researcher").values(role="viewer"))
    found = search(m, **query)
    assert [item["candidate"]["mention_id"] for item in found["items"]] == [a["mention_id"]]
    assert all(item["match_id"] is None for item in found["items"])
    for path in reads:
        assert m.client.get(path).status_code == 200
    for path, body in write_paths:
        assert m.client.post(path, json=body).status_code == 403


def correct(m, page, text):
    with m.engine.connect() as c:
        from genealogy_api.models import StoredFile

        sha = c.scalar(
            select(StoredFile.sha256)
            .join(ArtifactVersion, ArtifactVersion.file_id == StoredFile.id)
            .where(ArtifactVersion.id == page["text_id"])
        )
    response = m.client.post(
        f"/api/v1/documents/{page['document_id']}/results/{page['text_id']}/corrections",
        json={"correction_id": "c-" + uuid4().hex, "based_on_sha256": sha, "text": text},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_correction_stale_and_late_extraction_never_current(matching):
    m = matching
    a, b, pid = pair(m)
    d = detail(m, pid)
    assert (
        m.client.post(
            f"/api/v1/matches/{pid}/decision",
            json={"action": "confirm", "revision_id": d["revision_id"]},
        ).status_code
        == 200
    )
    old = run(m.results.get(a["document_id"], a["extraction_id"]))
    correction = correct(m, a, "Петров Иван Петрович родился 1861 года")
    stale = detail(m, pid)
    assert (
        stale["current"] is False
        and stale["status"] == "confirmed"
        and len(stale["decisions"]) == 1
    )
    assert (
        m.client.post(
            f"/api/v1/matches/{pid}/decision",
            json={"action": "reject", "revision_id": d["revision_id"]},
        ).status_code
        == 409
    )
    assert m.client.post(f"/api/v1/mentions/{a['mention_id']}/matches", json={}).status_code == 409

    # Simulate an old frozen worker arriving after a correction, with its original immutable input.
    next_attempt(m, a)

    async def late():
        async with m.database.transaction() as s:
            payload = old.payload.copy()
            payload["artifact_version_id"] = "late-extraction"
            await m.results._record(
                s,
                "late-extraction",
                a["document_id"],
                a["page_id"],
                "extraction",
                payload,
                attempt_id=a["attempt_id"],
                parent_id=a["text_id"],
            )

    run(late())
    assert detail(m, pid)["current"] is False
    assert all(x["candidate"]["page_id"] != a["page_id"] for x in search(m)["items"])
    assert run(m.results.get(a["document_id"], a["extraction_id"])).payload == old.payload
    assert correction["id"] != a["text_id"]


def test_structured_revision_and_new_evidence_preserves_decision(matching):
    m = matching
    a, b, pid = pair(m)
    d = detail(m, pid)
    m.client.post(
        f"/api/v1/matches/{pid}/decision",
        json={"action": "reject", "revision_id": d["revision_id"]},
    )
    old = run(m.results.get(a["document_id"], a["extraction_id"]))

    next_attempt(m, a)

    async def revise():
        async with m.database.transaction() as s:
            payload = json.loads(json.dumps(old.payload))
            payload["artifact_version_id"] = "new-structured-version"
            for fact in payload["data"]["facts"]:
                if fact["predicate"] == "birth_date":
                    fact["value"]["precision"] = "approximate"
                    fact["revision"] += 1
            await m.results._record(
                s,
                "new-structured-version",
                a["document_id"],
                a["page_id"],
                "extraction",
                payload,
                attempt_id=a["attempt_id"],
                parent_id=a["text_id"],
            )

    run(revise())
    assert detail(m, pid)["current"] is False
    refresh(m, a["mention_id"])
    updated = detail(m, pid)
    assert updated["current"] and updated["revision"] == 2 and updated["status"] == "rejected"
    assert updated["decisions"][0]["revision_id"] == d["revision_id"]
    assert (
        m.client.post(
            f"/api/v1/matches/{pid}/decision",
            json={"action": "confirm", "revision_id": d["revision_id"]},
        ).status_code
        == 409
    )
    revisions = m.client.get(f"/api/v1/matches/{pid}/revisions").json()["items"]
    assert len(revisions) == 2 and revisions[0]["comparison"] == d["comparison"]


def test_source_metadata_change_marks_proposal_stale(matching):
    m = matching
    a, b, pid = pair(m)
    with m.engine.begin() as c:
        c.execute(
            update(Document)
            .where(Document.id == a["document_id"])
            .values(title="Changed source title")
        )
    assert detail(m, pid)["current"] is False
    assert m.client.get(f"/api/v1/mentions/{a['mention_id']}").json()["current"] is False


def test_reads_do_not_recompute_and_sql_count_is_bounded(matching, monkeypatch):
    m = matching
    a, b, pid = pair(m)
    import genealogy_api.services.matches as service

    def forbidden(*args, **kwargs):
        raise AssertionError("GET must never rank")

    monkeypatch.setattr(service, "compare_records", forbidden)
    queries = []

    def capture(conn, cursor, statement, params, context, many):
        queries.append(statement)

    event.listen(m.database.engine.sync_engine, "before_cursor_execute", capture)
    try:
        listing = m.client.get(f"/api/v1/mentions/{a['mention_id']}/matches")
        assert listing.status_code == 200
        # Authentication + five batched read statements; independent of result count.
        assert len(queries) <= 9
        assert not any(
            q.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for q in queries
        )
    finally:
        event.remove(m.database.engine.sync_engine, "before_cursor_execute", capture)


def test_append_only_evidence_and_decisions(matching):
    m = matching
    a, b, pid = pair(m)
    d = detail(m, pid)
    m.client.post(
        f"/api/v1/matches/{pid}/decision",
        json={"action": "reject", "revision_id": d["revision_id"]},
    )
    for model, column, value in [
        (MatchRevision, "score", 50),
        (MatchingRecord, "source_signature", "different"),
        (MatchDecision, "reason", "rewrite"),
    ]:
        with pytest.raises(DBAPIError, match="append-only"):
            with m.engine.begin() as c:
                c.execute(update(model).values(**{column: value}))


def test_index_backfill_is_explicit_and_paginated(matching):
    m = matching
    a = seed_page(m, "Петров Иван Петрович")
    seed_page(m, "Сидоров Алексей Иванович")
    # Simulate a 0004 database: projections were not present before this deployment.
    with m.engine.begin() as c:
        c.execute(MatchingPage.__table__.delete())
    assert m.client.post("/api/v1/matches/search", json={"name": "Петров"}).status_code == 409
    first = m.client.post("/api/v1/matches/index?limit=1").json()
    assert first["complete"] is False and first["next_after_page_id"]
    last = m.client.post(
        "/api/v1/matches/index", params={"limit": 1, "after_page_id": first["next_after_page_id"]}
    ).json()
    assert last["complete"] is True
    assert search(m)["items"][0]["candidate"]["mention_id"] == a["mention_id"]
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(MatchingRecord)) == 2


def test_ext02_real_extraction_persists_normalized_alternatives_without_changing_mentions(matching):
    pytest.importorskip("natasha")
    from genealogy_extraction import person_extractor
    from genealogy_matching.names import NORMALIZER_VERSION

    m = matching
    text = "В газете сообщили об Іоанне Ивановиче Петрове."

    def extracted(data):
        return (
            person_extractor()
            .extract(ExtractionRequest.model_validate(data["request"]))
            .model_dump(mode="json")
        )

    page = seed_page(m, text, raw_extraction=extracted)
    artifact_before = run(m.results.get(page["document_id"], page["extraction_id"])).model_dump(
        mode="json"
    )
    response = m.client.get(f"/api/v1/mentions/{page['mention_id']}")
    assert response.status_code == 200, response.text
    card = response.json()
    name = card["record"]["name"]
    assert name["original"] == "Іоанне Ивановиче Петрове"
    assert name["key"] == "иоанне ивановиче петрове"
    assert name["normalizer_version"] == NORMALIZER_VERSION
    variants = {v["value"] for v in name["variants"]}
    assert {"иоанн иванович петров", "иван иванович петров"} <= variants
    mention = card["record"]["record"]["mention"]
    assert mention["name"]["original"] == mention["name"]["value"] == "Іоанне Ивановиче Петрове"
    assert mention["person_id"] is None
    assert mention["source_refs"][0]["quote"] == "Іоанне Ивановиче Петрове"
    found = search(m, "Иван Иванович Петров")
    assert any(item["candidate"]["mention_id"] == page["mention_id"] for item in found["items"])
    assert all(item["comparison"]["status"] == "proposed" for item in found["items"])
    # Reading and searching never rewrite OCR/extraction evidence or create identity decisions.
    assert (
        run(m.results.get(page["document_id"], page["extraction_id"])).model_dump(mode="json")
        == artifact_before
    )
    with m.engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(MatchDecision)) == 0


def next_attempt(m, page):
    with m.engine.begin() as c:
        previous = c.execute(
            select(ProcessingJobAttempt.job_id, ProcessingJobAttempt.attempt_number).where(
                ProcessingJobAttempt.id == page["attempt_id"]
            )
        ).one()
        identifier = "attempt-" + uuid4().hex
        c.execute(
            ProcessingJobAttempt.__table__.insert().values(
                id=identifier,
                job_id=previous.job_id,
                document_id=page["document_id"],
                attempt_number=previous.attempt_number + 1,
                status="queued",
                stage="pending",
            )
        )
    page["attempt_id"] = identifier


def test_candidate_budget_and_real_sql_plan(matching):
    m = matching
    seed_page(m, "\n".join("Петров Иван Петрович" for _ in range(230)))
    captured = []

    def capture(conn, cursor, statement, params, context, many):
        if "FROM matching_keys" in statement:
            captured.append((statement, params))

    event.listen(m.database.engine.sync_engine, "before_cursor_execute", capture)
    try:
        found = search(m, limit=100)
    finally:
        event.remove(m.database.engine.sync_engine, "before_cursor_execute", capture)
    assert found["checked_candidates"] == 200 and found["truncated"] is True
    assert len(found["items"]) == 100 and found["total"] == 200
    assert captured
    if m.engine.dialect.name == "sqlite":
        with m.engine.connect() as c:
            plan = c.exec_driver_sql("EXPLAIN QUERY PLAN " + captured[0][0], captured[0][1]).all()
        assert "ix_matching_keys_lookup" in str(plan)


def test_query_facts_variants_and_unknown_evidence(matching):
    m = matching
    target = seed_page(
        m,
        "Петров Иван Петрович родился 1860 года; место рождения: Тула; отец: Петров Петр Иванович",
    )
    seed_page(m, "Петров Иван Петрович родился 1900 года; место рождения: Москва")
    found = search(
        m,
        "Петр0в Иван Петрович",
        variants=["Петров Иван Петрович"],
        facts=[
            {
                "predicate": "birth_date",
                "value": {"earliest": "1858", "latest": "1862", "precision": "range"},
            },
            {"predicate": "birth_place", "value": {"value": "Тула", "precision": "exact"}},
            {
                "predicate": "father",
                "value": {"value": "Петров Петр Иванович", "precision": "exact"},
            },
            {"predicate": "death_date", "value": {"precision": "unknown"}},
        ],
    )
    assert found["items"][0]["candidate"]["mention_id"] == target["mention_id"]
    comparison = found["items"][0]["comparison"]
    assert any(e["code"] == "LOCATION_MATCH" for e in comparison["explanations"])
    assert any(e["code"] == "DEATH_DATE_MISSING" for e in comparison["explanations"])


def test_bulk_preparation_matches_single_record(matching):
    from genealogy_matching.adapters import from_artifact
    from genealogy_matching.preparation import prepare_record, prepare_records

    m = matching
    page = seed_page(
        m, "Петров Иван Петрович родился 1860 года\nСидоров Алексей Иванович родился 1880 года"
    )
    dataset = from_artifact(
        run(m.results.get(page["document_id"], page["extraction_id"])).model_dump(mode="json")
    )
    assert prepare_records(dataset) == tuple(
        prepare_record(dataset, mention.id) for mention in dataset.mentions
    )


def write_evidence(name, data):
    import os

    output = os.getenv("GENEALOGY_MATCHING_EVIDENCE_DIR")
    if not output:
        return
    folder = Path(output).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / (name + ".json")
    temporary = destination.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8"
    )
    os.replace(temporary, destination)


def test_saved_real_ocr_replay_two_preselected_queries(matching):
    import hashlib
    from io import BytesIO

    from genealogy_api.models import ArchiveReference, DocumentPage, StoredFile

    m = matching
    capture_path = ROOT / "docs/integration/a016/real-chain.json"
    capture = json.loads(capture_path.read_text(encoding="utf-8"))
    artifacts = capture["results"]["artifacts"]
    extractions = [a for a in artifacts if a["kind"] == "extraction"]
    recognitions = [a for a in artifacts if a["kind"] == "recognition"]
    snapshot = extractions[0]["payload"]["source_snapshot"]
    document_id = capture["job"]["document_id"]
    attempt_id = capture["job"]["attempts"][0]["id"]
    m.storage.max_bytes = 10_000_000
    m.storage.max_pixels = 100_000_000
    m.storage.max_dimension = 20000
    images = {}
    for image in (ROOT / "tests/ocr_benchmark/images").glob("*.jpg"):
        data = image.read_bytes()
        images[hashlib.sha256(data).hexdigest()] = (image, data)
    stored = []
    for artifact in recognitions:
        original_path, data = images[artifact["payload"]["data"]["image_sha256"]]
        staged = m.storage.stage(BytesIO(data))
        m.storage.publish(staged)
        m.storage.complete(staged)
        stored.append((artifact, staged.metadata, original_path))
    with m.engine.begin() as c:
        c.execute(
            Document.__table__.insert().values(
                id=document_id, kind="newspaper", title=snapshot["title"], source_id=snapshot["id"]
            )
        )
        c.execute(
            ArchiveReference.__table__.insert().values(
                id="replay-archive", document_id=document_id, **snapshot["archive_description"]
            )
        )
        for number, (artifact, metadata, _path) in enumerate(stored, 1):
            fid = "replay-file-" + str(number)
            c.execute(
                StoredFile.__table__.insert().values(
                    id=fid,
                    storage_key=metadata.key,
                    size_bytes=metadata.size,
                    sha256=metadata.sha256,
                    mime_type=metadata.mime_type,
                )
            )
            c.execute(
                DocumentPage.__table__.insert().values(
                    id=artifact["page_id"],
                    document_id=document_id,
                    page_number=number,
                    original_file_id=fid,
                )
            )
        c.execute(
            ProcessingJob.__table__.insert().values(
                id=capture["job"]["id"],
                document_id=document_id,
                kind="integration",
                status="queued",
                stage="replay-fixture",
            )
        )
        c.execute(
            ProcessingJobAttempt.__table__.insert().values(
                id=attempt_id,
                job_id=capture["job"]["id"],
                document_id=document_id,
                attempt_number=1,
                status="queued",
                stage="replay-fixture",
            )
        )

    async def replay():
        async with m.database.transaction() as session:
            for artifact in recognitions:
                # Public OCR projection replay only; this is not a new model run or original raw envelope.
                payload = dict(artifact["payload"])
                public = payload["data"]
                payload["data"] = {
                    "status": public["status"],
                    "quality_status": public["quality_status"],
                    "processing_id": public["processing_id"],
                    "source": {
                        "ids": public["source_ids"],
                        "image_id": public["image_id"],
                        "image": {"sha256": public["image_sha256"]},
                    },
                    "attempts": [
                        {
                            "attempt_id": model["attempt_id"],
                            "result_sha256": model["result_sha256"],
                            "result": {
                                "recognized_text": public["text"],
                                "regions": public["regions"],
                                "model_id": model["model_id"],
                                "model_version": model["model_version"],
                                "status": model["status"],
                                "runtime": {"seconds": model["seconds"]},
                            },
                        }
                        for model in public["models"]
                    ],
                }
                await m.results._record(
                    session,
                    artifact["id"],
                    document_id,
                    artifact["page_id"],
                    "recognition",
                    payload,
                    attempt_id=attempt_id,
                )
            for artifact in extractions:
                await m.results._record(
                    session,
                    artifact["id"],
                    document_id,
                    artifact["page_id"],
                    "extraction",
                    artifact["payload"],
                    attempt_id=attempt_id,
                    parent_id=artifact["parent_version_id"],
                )

    run(replay())
    controls = ["Хромова Екатерина Андреевна", "Брочкина Анна Мироновна"]
    evidence = []
    for name in controls:
        result = search(m, name)
        candidate = result["items"][0]["candidate"]
        assert candidate["record"]["record"]["mention"]["name"]["value"] == name
        assert candidate["record"]["record"]["mention"]["source_refs"][0]["quote"] == name
        assert candidate["person_id"] is None and candidate["current"]
        exact_text = m.client.get(candidate["text_url"])
        assert exact_text.status_code == 200
        assert (
            candidate["record"]["record"]["mention"]["name"]["value"]
            in exact_text.json()["payload"]["data"]["text"]
        )
        image = m.client.get(candidate["image_url"])
        assert image.status_code == 200
        expected = next(
            meta.sha256
            for artifact, meta, path in stored
            if artifact["page_id"] == candidate["page_id"]
        )
        assert hashlib.sha256(image.content).hexdigest() == expected
        evidence.append(
            {
                "query": name,
                "candidate": candidate,
                "comparison": result["items"][0]["comparison"],
                "image_sha256": expected,
            }
        )
    mids = refresh(m, evidence[0]["candidate"]["mention_id"])["match_ids"]
    assert mids
    d = detail(m, mids[0])
    response = m.client.post(
        f"/api/v1/matches/{mids[0]}/decision",
        json={
            "action": "reject",
            "revision_id": d["revision_id"],
            "reason": "Technical replay exercise; not a historical identity review",
        },
    )
    assert response.status_code == 200
    saved = detail(m, mids[0])
    assert saved["decisions"][0]["reviewer_id"] == "api-researcher"
    with m.engine.connect() as c:
        assert c.scalar(select(func.count()).select_from(MatchingRecord)) == 16
    for artifact in extractions:
        assert run(m.results.get(document_id, artifact["id"])).payload == artifact["payload"]
    write_evidence(
        "historical-replay",
        {
            "database": m.engine.dialect.name,
            "capture": capture_path.relative_to(ROOT).as_posix(),
            "capture_sha256": hashlib.sha256(capture_path.read_bytes()).hexdigest(),
            "real_saved_ocr": True,
            "new_ocr_run": False,
            "archive_attribution_verified": False,
            "historical_identity_labels_available": False,
            "mentions": 16,
            "controls": evidence,
            "technical_decision": saved["decisions"],
            "historical_accuracy_metrics": None,
        },
    )


@pytest.mark.parametrize("size", [100, 1000])
def test_synthetic_sql_scaling_and_metrics(matching, size):
    import hashlib
    import statistics
    import time

    from genealogy_matching.evaluation import RetrievalCase, retrieval_metrics

    m = matching
    controls = ["Петров Иван Петрович", "Сидоров Алексей Иванович"]
    names = list(controls)
    alphabet = "абвгдежзиклмнопрстуфхцчш"
    for i in range(size - 2):
        surname = (
            "".join(
                alphabet[b % len(alphabet)] for b in hashlib.sha256(str(i).encode()).digest()[:12]
            )
            + "ов"
        )
        names.append(surname.capitalize() + " Иван Петрович")
    start = time.perf_counter()
    seed_page(m, "\n".join(names))
    build = time.perf_counter() - start
    with m.engine.connect() as c:
        stored = list(c.execute(select(MatchingRecord.mention_id, MatchingRecord.prepared)))
    # Labels follow the generated identities, fixed before any search, no manual corrections.
    expected = {
        name: next(
            mid for mid, record in stored if record["record"]["mention"]["name"]["value"] == name
        )
        for name in controls
    }
    cases = []
    times = []
    queries = []

    def capture(conn, cursor, statement, params, context, many):
        if "FROM matching_keys" in statement:
            queries.append((statement, params))

    event.listen(m.database.engine.sync_engine, "before_cursor_execute", capture)
    try:
        for name in controls:
            for _ in range(3):
                start = time.perf_counter()
                result = search(m, name, limit=5)
                times.append(time.perf_counter() - start)
            ranked = tuple(item["candidate"]["mention_id"] for item in result["items"])
            assert ranked[0] == expected[name]
            assert result["checked_candidates"] <= 200
            cases.append(RetrievalCase(frozenset({expected[name]}), ranked))
    finally:
        event.remove(m.database.engine.sync_engine, "before_cursor_execute", capture)
    plan = None
    if m.engine.dialect.name == "sqlite":
        with m.engine.connect() as c:
            plan = [
                list(row)
                for row in c.exec_driver_sql("EXPLAIN QUERY PLAN " + queries[0][0], queries[0][1])
            ]
        assert "ix_matching_keys_lookup" in str(plan)
    measured = {
        "database": m.engine.dialect.name,
        "synthetic": True,
        "historical_accuracy": False,
        "records": size,
        "build_seconds": build,
        "search_median_seconds": statistics.median(times),
        "search_min_seconds": min(times),
        "search_max_seconds": max(times),
        "max_compared": 200,
        "metrics_at_1": retrieval_metrics(tuple(cases), 1),
        "metrics_at_5": retrieval_metrics(tuple(cases), 5),
        "sql_query_plan": plan,
        "sql": queries[0][0],
    }
    write_evidence("benchmark-" + m.engine.dialect.name + "-" + str(size), measured)


def test_selected_current_extraction_survives_late_old_worker(matching):
    m = matching
    a, b, pid = pair(m)
    old = run(m.results.get(a["document_id"], a["extraction_id"]))
    correction = correct(m, a, "Петров Иван Петрович родился 1862 года")
    next_attempt(m, a)
    request = ExtractionRequest(
        document_id=a["document_id"],
        page_id=a["page_id"],
        source_id=a["source_id"],
        input_version_id=correction["id"],
        text=correction["payload"]["data"]["text"],
    )
    extracted = BaselineExtractor().extract(request).model_dump(mode="json")

    async def corrected():
        async with m.database.transaction() as s:
            payload = {
                **old.payload,
                "artifact_version_id": "correct-current",
                "input_version_id": correction["id"],
                "data": extracted,
                "source_snapshot": correction["payload"]["source_snapshot"],
            }
            await m.results._record(
                s,
                "correct-current",
                a["document_id"],
                a["page_id"],
                "extraction",
                payload,
                attempt_id=a["attempt_id"],
                parent_id=correction["id"],
            )

    run(corrected())
    mid = extracted["mentions"][0]["id"]
    assert m.client.get(f"/api/v1/mentions/{mid}").json()["current"] is True
    next_attempt(m, a)

    async def old_worker():
        async with m.database.transaction() as s:
            payload = {**old.payload, "artifact_version_id": "late-old-after-current"}
            await m.results._record(
                s,
                "late-old-after-current",
                a["document_id"],
                a["page_id"],
                "extraction",
                payload,
                attempt_id=a["attempt_id"],
                parent_id=a["text_id"],
            )

    run(old_worker())
    assert m.client.get(f"/api/v1/mentions/{mid}").json()["current"] is True
    assert detail(m, pid)["current"] is False
    assert (
        next(x for x in search(m)["items"] if x["candidate"]["mention_id"] == mid)["candidate"][
            "extraction_version_id"
        ]
        == "correct-current"
    )


def test_compact_projection_keeps_identical_scores_and_version_references(matching):
    from genealogy_matching.adapters import from_artifact
    from genealogy_matching.preparation import PreparedRecord, prepare_record
    from genealogy_matching.ranking import compare_records

    m = matching
    a, b, _ = pair(m)
    full = []
    compact = []
    for page in [a, b]:
        artifact = run(m.results.get(page["document_id"], page["extraction_id"])).model_dump(
            mode="json"
        )
        full.append(prepare_record(from_artifact(artifact), page["mention_id"]))
        card = m.client.get(f"/api/v1/mentions/{page['mention_id']}").json()
        assert "text" not in card["record"]["inputs"][0]
        assert "original_text" not in card["record"]["source_snapshot"]
        assert card["record"]["inputs"][0]["sha256"] == full[-1].inputs[0].sha256
        assert (
            m.client.get(card["extraction_url"]).json()["payload"]["data"]["request"]["text"]
            == page["text"]
        )
        compact.append(PreparedRecord.model_validate(card["record"]))
    assert compare_records(*full) == compare_records(*compact)

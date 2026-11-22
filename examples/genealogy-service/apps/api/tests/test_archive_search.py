"""C-03.6 HTTP contract, real auth and opt-in migrated local PostgreSQL.

SQLite cases exercise auth/validation/unsupported-backend behavior only; successful
retrieval always runs against the real guarded PostgreSQL fixture.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from genealogy_api.models import (
    ArtifactVersion,
    Document,
    MatchDecision,
    MatchProposal,
    MatchRevision,
    ProcessingJob,
    RelationDecision,
    RelationProposal,
    SearchPageIndex,
    User,
)
from genealogy_api.schemas.archive_search import ArchiveSearchRequest, ArchiveSearchResponse
from genealogy_api.services.search_index import SearchIndexService
from genealogy_search import CombinedConfig
from sqlalchemy import event, func, select, text, update
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import pair, seed_page
from test_queue import q as q
from test_queue import redis_endpoint as redis_endpoint
from test_queue import run
from test_relationships import decide, parent
from test_results import make_payload, start
from test_results import r as r
from test_uploads import api as api

PATH = "/api/v1/archive-search"
NAME = {"name": {"surname": "Петров"}}


def postgres(m):
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Retrieval requires actual local PostgreSQL, never simulated with SQLite")


def backfill(m):
    result = run(SearchIndexService(m.database, m.results).backfill(limit=100))
    assert result.completed and not result.failed


def search(m, body=None):
    response = m.client.post(PATH, json=body or NAME)
    assert response.status_code == 200, response.text
    ArchiveSearchResponse.model_validate(response.json())
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()


def counts(m):
    with m.engine.connect() as conn:
        return [
            conn.scalar(select(func.count()).select_from(model))
            for model in (
                ArtifactVersion,
                MatchProposal,
                MatchRevision,
                MatchDecision,
                RelationProposal,
                RelationDecision,
                ProcessingJob,
            )
        ]


def test_auth_researcher_viewer_anonymous_revoked_no_url_token(api, monkeypatch):
    import genealogy_api.routes.archive_search as route

    original = route.service
    monkeypatch.setattr(route, "service", lambda *a: pytest.fail("Denied request reached search"))
    authorization = api.client.headers.pop("Authorization")
    assert api.client.post(PATH, json=NAME).status_code == 401
    raw = authorization.split()[1]
    assert (
        api.client.post(
            PATH + "?access_token=" + raw, json=NAME, headers={"Cookie": "access_token=" + raw}
        ).status_code
        == 401
    )
    api.client.headers["Authorization"] = authorization
    with api.engine.begin() as conn:
        conn.execute(update(User).values(role="viewer"))
    assert api.client.post(PATH, json=NAME).status_code == 403
    with api.engine.begin() as conn:
        conn.execute(update(User).values(role="researcher"))
    monkeypatch.setattr(route, "service", original)
    response = api.client.post(PATH, json=NAME)
    assert response.status_code == (200 if api.engine.dialect.name == "postgresql" else 503)
    with api.engine.begin() as conn:
        conn.execute(update(User).values(is_active=False))
    assert api.client.post(PATH, json=NAME).status_code == 401


def test_validation_and_stream_size_limit(api):
    invalid = [
        {},
        {"name": {"surname": " "}},
        {**NAME, "limit": 0},
        {**NAME, "limit": 101},
        {**NAME, "limit": True},
        {**NAME, "limit": "1"},
        {**NAME, "sort": "random"},
        {**NAME, "cursor": "junk"},
        {**NAME, "cursor": "x" * 2049},
        {**NAME, "reviewer_id": "forged"},
        {**NAME, "candidate_budget": 999999},
        {"text": {"text": "x" * 10001}},
        {"text": {"text": "word", "matching_mode": "fuzzy"}},
        {"name": {"surname": "Иванов", "matching_mode": "anything"}},
        {"name": {"surname": "Петров", "alternative_spellings": ["Иванов"] * 9}},
        {"sources": [{"field": "source_id", "value": "../../secret"}]},
        {"sources": [{"field": "document_type", "value": "unknown-kind"}]},
        {"relatives": [{"role": "parent", "mention_id": "m" * 201}]},
        {"places": [{"semantic": "birth", "value": "Москва"}] * 13},
        {"dates": [{"semantic": "birth", "date": {"precision": "exact", "value": "1860-02-31"}}]},
        {
            "dates": [
                {
                    "semantic": "birth",
                    "date": {"precision": "range", "earliest": "1900", "latest": "1800"},
                }
            ]
        },
        {"dates": [{"semantic": "birth", "date": {"precision": "exact", "value": "yesterday"}}]},
    ]
    for body in invalid:
        response = api.client.post(PATH, json=body)
        assert response.status_code == 422, (body, response.text)
        assert response.json() == {"error": "Request validation failed"}
    assert api.client.post(PATH, content=b"{").status_code == 422
    response = api.client.post(PATH, content=b" " * 65537)
    assert response.status_code == 413
    response = api.client.post(PATH, content=iter([b" " * 32768, b" " * 32769]))
    assert response.status_code == 413, response.text
    assert api.client.post(PATH, content=b"{}", headers={"Content-Length": "-1"}).status_code == 400


def test_missing_explicit_resources_have_404(api):
    for body in (
        {"sources": [{"field": "document_id", "value": "missing"}]},
        {"sources": [{"field": "source_id", "value": "missing"}]},
        {"relatives": [{"role": "parent", "mention_id": "missing"}]},
    ):
        assert api.client.post(PATH, json=body).status_code == 404
    assert api.client.get("/api/v1/matches/missing").status_code == 404


def test_openapi_contract_is_from_existing_app(api):
    schema = api.app.openapi()
    operation = schema["paths"][PATH]["post"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert {"200", "401", "403", "404", "409", "413", "422", "503"} <= operation["responses"].keys()
    request = schema["components"]["schemas"]["ArchiveSearchRequest"]
    assert request["additionalProperties"] is False
    assert request["properties"]["limit"]["maximum"] == 100
    assert request["properties"]["sort"]["const"] == "score_desc"
    assert "/api/v1/matches/search" in schema["paths"]
    assert api.client.get(PATH).status_code == 405
    assert api.client.get("/openapi.json").status_code == 404


def test_real_postgres_mentions_filters_source_links_and_no_writes(matching, caplog, monkeypatch):
    m = matching
    postgres(m)
    first = seed_page(m, "Петров Иван Петрович родился около 1860 года; место рождения: Тула")
    seed_page(m, "Петров Иван Петрович родился 1900 года; место рождения: Москва")
    backfill(m)
    before = counts(m)
    from genealogy_api.services.matches import MatchingService
    from genealogy_api.services.relationships import RelationshipService

    def forbidden(*args, **kwargs):
        pytest.fail("Search invoked maintenance or inference")

    for cls, methods in (
        (SearchIndexService, ("backfill", "repair")),
        (MatchingService, ("search", "refresh")),
        (RelationshipService, ("infer",)),
    ):
        for method in methods:
            monkeypatch.setattr(cls, method, forbidden)
    statements = []

    def capture(conn, cursor, sql, parameters, context, many):
        statements.append(sql)

    event.listen(m.database.engine.sync_engine, "before_cursor_execute", capture)
    body = {
        **NAME,
        "text": {"text": "Петров"},
        "dates": [
            {
                "semantic": "birth",
                "date": {"precision": "range", "earliest": "1861", "latest": "1862"},
                "requirement": "required",
            }
        ],
        "places": [{"semantic": "birth", "value": "Тула", "requirement": "required"}],
        "sources": [{"field": "document_type", "value": "metric_book"}],
    }
    try:
        result = search(m, body)
    finally:
        event.remove(m.database.engine.sync_engine, "before_cursor_execute", capture)
    assert len(result["items"]) == 1 and result["matched_in_pool"] == 1
    assert result["algorithm_version"] == "c-03.5-1" and not result["has_more"]
    assert not result["truncated"] and result["parameters"]["dates"]
    hit = result["items"][0]
    h = hit["evidence"]
    assert h["mention_id"] == first["mention_id"]
    assert h["original_name"] and h["kind"] == "extracted_mention"
    assert h["quote"] == first["text"][h["start"] : h["end"]]
    assert (
        h["input_version_id"] == first["text_id"]
        and h["extraction_version_id"] == first["extraction_id"]
    )
    assert h["archive_description"] is not None and hit["relevance"]["positives"]
    assert hit["document_url"] == "/documents/" + first["document_id"]
    for url in (
        hit["document_api_url"],
        h["image_url"],
        h["text_url"],
        hit["extraction_url"],
        hit["match_review"]["matches_url"],
    ):
        assert "token" not in url and m.client.get(url).status_code == 200
    assert counts(m) == before
    from genealogy_search.combined_postgres import combined_candidate_sql

    sql, params = combined_candidate_sql(
        ArchiveSearchRequest.model_validate(body).search_query(), CombinedConfig()
    )
    with m.engine.connect() as conn:
        plan = conn.execute(
            text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql), params
        ).scalar_one()[0]
    assert plan["Plan"]["Node Type"] == "Limit"
    assert plan["Plan"]["Actual Rows"] <= 31
    assert len(statements) < 40
    assert any("REPEATABLE READ, READ ONLY" in s for s in statements)
    assert not any(
        s.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE"} and "auth_sessions" not in s
        for s in statements
    )
    assert "Петров" not in caplog.text
    token = m.client.headers.pop("Authorization")
    assert m.client.get(h["image_url"]).status_code == 401
    assert m.client.get(h["text_url"]).status_code == 401
    m.client.headers["Authorization"] = token
    assert search(m, body)["items"][0]["hit_id"] == hit["hit_id"]
    for precision in ("exact", "approximate"):
        variant = {
            **body,
            "dates": [
                {
                    "semantic": "birth",
                    "date": {"precision": precision, "value": "1862"},
                    "requirement": "required",
                }
            ],
        }
        assert search(m, variant)["items"]
    assert not search(
        m,
        {
            "name": {"surname": "Петров"},
            "sources": [{"field": "source_id", "value": first["source_id"]}],
            "places": [{"semantic": "birth", "value": "Москва", "requirement": "required"}],
        },
    )["items"]
    for mode in ("exact", "normal", "fuzzy"):
        assert search(
            m,
            {
                "name": {
                    "surname": "Петров",
                    "matching_mode": mode,
                    "alternative_spellings": ["Петровъ"],
                }
            },
        )["items"]
    assert not search(m, {"text": {"text": "'; DROP TABLE documents; SELECT 1 --"}})["items"]
    assert (
        m.client.post(
            PATH, json={"sources": [{"field": "source_id", "value": "x';DROP"}]}
        ).status_code
        == 422
    )


def test_real_postgres_stable_paging_changed_snapshot_and_stale_index(matching):
    m = matching
    postgres(m)
    pages = [seed_page(m, "Петров Иван Петрович") for _ in range(3)]
    backfill(m)
    first = search(m, {**NAME, "limit": 1})
    ids, cursor = [first["items"][0]["hit_id"]], first["next_cursor"]
    while cursor:
        batch = search(m, {**NAME, "limit": 1, "cursor": cursor})
        ids.extend(h["hit_id"] for h in batch["items"])
        cursor = batch["next_cursor"]
    assert len(ids) == len(set(ids)) == 3
    assert (
        m.client.post(
            PATH, json={"text": {"text": "Иван"}, "cursor": first["next_cursor"]}
        ).status_code
        == 409
    )
    with m.engine.begin() as conn:
        conn.execute(
            update(Document).where(Document.id == pages[0]["document_id"]).values(title="changed")
        )
    assert m.client.post(PATH, json={**NAME, "cursor": first["next_cursor"]}).status_code == 409
    assert len(search(m)["items"]) == 2
    stale = search(m, {**NAME, "include_stale": True})
    old = next(h for h in stale["items"] if h["evidence"]["document_id"] == pages[0]["document_id"])
    assert not old["evidence"]["current"] and old["match_review"]["state"] == "stale_evidence"
    # Explicit concurrent maintenance is allowed; HTTP search never starts it.
    with ThreadPoolExecutor(max_workers=1) as pool:
        repair = pool.submit(run, SearchIndexService(m.database, m.results).repair())
        response = m.client.post(PATH, json=NAME)
        assert response.status_code == 200, response.text
        assert repair.result()["changed"] == 1
    assert len(search(m)["items"]) == 3
    with m.engine.begin() as conn:
        conn.execute(
            update(SearchPageIndex)
            .where(SearchPageIndex.page_id == pages[0]["page_id"])
            .values(text_id=pages[1]["text_id"])
        )
    assert m.client.post(PATH, json=NAME).status_code == 409


def test_real_postgres_review_uses_existing_checked_c01_pair(matching):
    m = matching
    postgres(m)
    a, _, pid = pair(m)
    backfill(m)
    before = counts(m)
    result = search(m)
    hit = next(h for h in result["items"] if h["evidence"]["mention_id"] == a["mention_id"])
    review = hit["match_review"]
    assert review["state"] == "mention_pair_review" and not review["can_decide_hit"]
    pairs = m.client.get(review["matches_url"]).json()["items"]
    assert pid in {p["id"] for p in pairs}
    assert counts(m) == before
    detail = m.client.get("/api/v1/matches/" + pid).json()
    decision_url = "/api/v1/matches/" + pid + "/decision"
    assert (
        m.client.post(decision_url, json={"action": "confirm", "revision_id": "wrong"}).status_code
        == 409
    )
    for action, expected in (("confirm", "confirmed"), ("reject", "rejected")):
        response = m.client.post(
            decision_url, json={"action": action, "revision_id": detail["revision_id"]}
        )
        assert response.status_code == 200 and response.json()["status"] == expected
        assert response.json()["merge_performed"] is False
        saved = counts(m)
        assert search(m)["items"]
        assert counts(m) == saved
    history = m.client.get("/api/v1/matches/" + pid).json()
    assert [d["action"] for d in history["decisions"]] == ["confirm", "reject"]
    assert all(d["reviewer_id"] == "api-researcher" for d in history["decisions"])
    assert not history["merge_performed"]


def test_real_postgres_relative_status_filters_reuse_c02_decision(matching):
    m = matching
    postgres(m)
    _, pid, detail = parent(m)
    backfill(m)
    body = {
        "relatives": [
            {"role": "parent", "mention_id": detail["source_endpoint"], "requirement": "required"}
        ]
    }
    before = counts(m)
    assert not search(m, body)["items"]
    preferred = {
        "relatives": [{**body["relatives"][0], "requirement": "preferred"}],
        "include_proposed_relationships": True,
    }
    assert any(h["relevance"]["uncertain"] for h in search(m, preferred)["items"])
    assert counts(m) == before
    confirmed, _ = decide(m, detail)
    assert confirmed.status_code == 200, confirmed.text
    found = search(m, body)["items"]
    assert {h["evidence"]["mention_id"] for h in found} == {detail["target_endpoint"]}
    edge = found[0]["relationships"][0]
    assert edge["status"] == "confirmed" and edge["revision_id"] == detail["revision_id"]
    assert edge["decision_id"]
    current = m.client.get("/api/v1/relationships/" + pid).json()
    rejected, _ = decide(m, current, action="reject")
    assert rejected.status_code == 200
    assert not search(m, {**body, "include_proposed_relationships": True})["items"]


def test_real_postgres_explicit_incompleteness_and_budget_errors(matching, monkeypatch):
    import genealogy_api.routes.archive_search as route

    m = matching
    postgres(m)
    for _ in range(3):
        seed_page(m, "Петров Иван Петрович")
    backfill(m)
    from genealogy_api.services.archive_search import ArchiveSearchService

    service = ArchiveSearchService(m.database, m.settings)
    service.engine.config = CombinedConfig(candidate_budget=1)
    monkeypatch.setattr(route, "service", lambda request: service)
    result = search(m)
    assert result["truncated"] and result["truncation_reasons"] and result["candidate_budget"] == 1
    assert result["matched_in_pool"] == 1 and "corpus" in result["scope"]
    service.engine.config = CombinedConfig(input_byte_budget=1000)
    response = m.client.post(PATH, json=NAME)
    assert response.status_code == 422 and "budget" in response.json()["error"]


def test_real_postgres_ocr_only_verified_coordinates_and_correction(r):
    postgres(r)
    doc, ctx = start(r)
    pid = ctx.page_ids[0]
    value = "Архивная опись"
    payload = make_payload(r, ctx, pid, text=value)
    # Add geometry to this synthetic OCR outcome before immutable publication.
    from genealogy_ocr.data import digest_json

    attempt = payload["attempts"][-1]
    attempt["result"]["regions"] = [
        {
            "region_id": "word-1",
            "reading_order": 0,
            "bbox": [0, 0, 8, 8],
            "recognized_text": value,
        }
    ]
    attempt["result_sha256"] = digest_json(attempt["result"])
    version = run(r.results.publish(ctx, pid, "recognition", payload))["artifact_version_id"]
    before = counts(r)
    result = search(r, {"text": {"text": "опись"}})
    assert len(result["items"]) == 1
    hit = result["items"][0]
    h = hit["evidence"]
    assert h["kind"] == "ocr_text" and h["mention_id"] is None and h["original_name"] is None
    assert h["input_version_id"] == version and h["extraction_version_id"] is None
    assert hit["match_review"]["state"] == "ocr_only" and hit["match_review"]["matches_url"] is None
    assert not hit["match_review"]["can_decide_hit"] and hit["extraction_url"] is None
    assert h["quote"] == value and h["region"] is not None
    assert h["region"]["quote"] == value and h["region"]["bbox"] == [0, 0, 8, 8]
    assert counts(r) == before
    artifact = r.client.get(h["text_url"]).json()
    corrected = r.client.post(
        h["text_url"] + "/corrections",
        json={
            "correction_id": "c036-correction",
            "based_on_sha256": artifact["sha256"],
            "text": "Исправленная опись",
        },
    )
    assert corrected.status_code == 201, corrected.text
    after = search(r, {"text": {"text": "опись"}})["items"][0]
    assert after["evidence"]["input_version_id"] == corrected.json()["id"]
    assert after["hit_id"] != hit["hit_id"] and after["evidence"]["region"] is None
    assert r.client.get(h["text_url"]).json()["payload"]["data"]["text"] == value


def test_engine_failures_have_safe_http_errors(api, monkeypatch):
    from unittest.mock import AsyncMock

    import genealogy_api.routes.archive_search as route
    from genealogy_api.services.archive_search import ArchiveSearchService
    from genealogy_search import IndexEvidenceError, SearchBudgetExceeded, StaleSearchCursor
    from pydantic import TypeAdapter, ValidationError

    service = ArchiveSearchService(api.database, api.settings)
    monkeypatch.setattr(route, "service", lambda request: service)
    try:
        TypeAdapter(int).validate_python("private-stored-value")
    except ValidationError as exc:
        serialization_error = exc
    for failure, code in (
        (IndexEvidenceError("private-stored-value"), 409),
        (StaleSearchCursor("private-stored-value"), 409),
        (SearchBudgetExceeded("private-stored-value"), 422),
        (serialization_error, 409),
        (NotImplementedError("private-stored-value"), 503),
    ):
        service.engine.search = AsyncMock(side_effect=failure)
        response = api.client.post(PATH, json=NAME)
        assert response.status_code == code, response.text
        assert "private-stored-value" not in response.text
        assert set(response.json()) == {"error"}

"""Real sessions, persisted evidence and several users; no network or model inference."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from auth_test_helpers import HASH, PASSWORD
from fastapi.testclient import TestClient
from genealogy_api.document_access import AccessibleDatabase, DocumentPolicy
from genealogy_api.models import Document, MatchingPage, OpenListReview, User
from genealogy_api.routes import archive_search
from genealogy_search import combined_search
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import aliased
from test_database import empty_store as empty_store
from test_database import store as store
from test_fix01 import browser_login
from test_matches import matching as matching
from test_matches import seed_page
from test_openlist_imports import approve, preview, select_fields
from test_openlist_integration import enabled_api as enabled_api
from test_openlist_integration import upstream as upstream
from test_openlist_reviews import comparison as comparison
from test_queue import run
from test_structured import body as structured_body
from test_uploads import api as api
from test_uploads import image_bytes


@pytest.fixture
def users(matching):
    app = matching
    with app.engine.begin() as connection:
        connection.execute(
            User.__table__.insert(),
            [
                {
                    "id": "second-researcher",
                    "login": "second",
                    "role": "researcher",
                    "password_hash": HASH,
                    "is_active": True,
                },
                {
                    "id": "catalogue-viewer",
                    "login": "viewer",
                    "role": "viewer",
                    "password_hash": HASH,
                    "is_active": True,
                },
            ],
        )
    clients = []
    for login in ("second", "viewer"):
        client = TestClient(app.app, backend_options={"loop_factory": asyncio.SelectorEventLoop})
        response = client.post("/api/v1/auth/login", json={"login": login, "password": PASSWORD})
        assert response.status_code == 200, response.text
        client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
        clients.append(client)
    app.other, app.viewer = clients
    try:
        yield app
    finally:
        for client in clients:
            client.close()


def create(client, *, visibility="shared", title="Public source"):
    response = client.post(
        "/api/v1/documents",
        data={"kind": "metric_book", "title": title, "visibility": visibility},
        files={"file": ("scan.png", image_bytes(), "image/png")},
    )
    assert response.status_code == 201, response.text
    return response.json()


def private_evidence(app, text_value="Петров Иван Петрович родился 1860 года."):
    source = seed_page(app, text_value, valid_ocr=True)
    # Fixture-only: existing evidence builders predate the HTTP visibility field.
    with app.engine.begin() as connection:
        connection.execute(
            update(Document)
            .where(Document.id == source["document_id"])
            .values(visibility="private", owner_id="api-researcher")
        )
    return source


def test_creation_owner_is_session_identity_and_shared_catalogue_survives(users):
    app = users
    private = create(app.client, visibility="private", title="Private A")
    other = create(app.other, visibility="private", title="Private B")
    shared = create(app.client)
    assert private["visibility"] == "private" and private["owner_id"] == "api-researcher"
    assert other["owner_id"] == "second-researcher"
    assert shared["visibility"] == "shared"
    for client in (app.client, app.other, app.viewer):
        assert client.get(f"/api/v1/documents/{shared['id']}").status_code == 200
    assert app.other.get(f"/api/v1/documents/{private['id']}").status_code == 404
    assert app.client.get(f"/api/v1/documents/{other['id']}").status_code == 404
    forged = app.client.post(
        "/api/v1/documents",
        data={
            "kind": "other",
            "title": "forged",
            "visibility": "private",
            "owner_id": "second-researcher",
        },
        files={"file": ("scan.png", image_bytes(), "image/png")},
    )
    assert forged.status_code == 422
    assert (
        app.viewer.post(
            "/api/v1/documents", data={}, files={"file": ("scan.png", image_bytes())}
        ).status_code
        == 403
    )
    assert app.viewer.delete(f"/api/v1/documents/{shared['id']}").status_code == 403


def test_private_document_all_related_reads_and_writes_are_isolated(users):
    app = users
    source = private_evidence(app)
    root = f"/api/v1/documents/{source['document_id']}"
    page = source["page_id"]
    paths = [
        root,
        root + "/pages",
        root + f"/pages/{page}/image",
        root + f"/pages/{page}/original",
        root + "/results",
        root + f"/results/{source['text_id']}",
        root + f"/results/{source['extraction_id']}",
        root + "/ocr",
        root + f"/pages/{page}/ocr",
        root + "/structured",
        root + "/structured/corrections",
        root + "/jobs",
        "/api/v1/mentions/" + source["mention_id"],
        "/api/v1/jobs/job-" + source["attempt_id"].removeprefix("attempt-"),
    ]
    for path in paths:
        owner = app.client.get(path)
        assert owner.status_code == 200, (path, owner.text)
        for client in (app.other, app.viewer):
            denied = client.get(path)
            assert denied.status_code == 404, (path, denied.text)
            assert source["text"] not in denied.text
            assert denied.headers["cache-control"] == "private, no-store"
    for path, payload in [
        (paths[-1] + "/cancel", {}),
        (root + "/process", {}),
        (root + f"/pages/{page}/ocr/reprocess", {}),
        (root + "/reprocess", {"input_version_ids": [source["text_id"]]}),
    ]:
        response = app.other.post(path, json=payload)
        assert response.status_code == 404, (path, response.text)
    added = app.other.post(
        root + "/pages",
        data={"page_number": "2"},
        files={"file": ("scan.png", image_bytes(), "image/png")},
    )
    assert added.status_code == 404
    assert app.other.delete(root).status_code == 404
    owner_added = app.client.post(
        root + "/pages",
        data={"page_number": "2"},
        files={"file": ("scan.png", image_bytes(), "image/png")},
    )
    assert owner_added.status_code == 201, owner_added.text


def test_document_filtering_precedes_count_limit_offset_and_aliases(users):
    app = users
    shared = create(app.client)
    own = create(app.other, visibility="private", title="Own private")
    hidden = [create(app.client, visibility="private", title=f"Hidden {i}") for i in range(3)]
    with app.engine.begin() as connection:
        connection.execute(
            Document.__table__.insert().values(id="legacy-shared", kind="other", title="Legacy")
        )
    expected = {shared["id"], own["id"], "legacy-shared"}
    seen = []
    for offset in range(3):
        response = app.other.get("/api/v1/documents", params={"limit": 1, "offset": offset})
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 3
        seen.extend(row["id"] for row in response.json()["items"])
        assert all(item["id"] not in response.text for item in hidden)
    assert set(seen) == expected
    assert app.other.get("/api/v1/documents?kind=metric_book").json()["total"] == 2
    scoped = AccessibleDatabase(app.database, "second-researcher")

    async def aliases():
        async with scoped.transaction() as session:
            alias = aliased(Document)
            return set(await session.scalars(select(alias.id)))

    assert run(aliases()) == expected


def test_search_mentions_and_pair_histories_never_disclose_hidden_counterparts(users):
    app = users
    public = seed_page(app, "Петров Иван Петрович родился 1860 года.", valid_ocr=True)
    private = private_evidence(app)
    created = app.client.post(f"/api/v1/mentions/{public['mention_id']}/matches", json={})
    assert created.status_code == 200, created.text
    pair_ids = created.json()["match_ids"]
    assert pair_ids
    for pid in pair_ids:
        assert app.client.get("/api/v1/matches/" + pid).status_code == 200
        for suffix in ("", "/revisions"):
            assert app.other.get("/api/v1/matches/" + pid + suffix).status_code == 404
    for client in (app.other, app.viewer):
        people = client.get("/api/v1/mentions", params={"limit": 1})
        assert people.status_code == 200, people.text
        assert people.json()["total"] == 1
        assert people.json()["items"][0]["mention_id"] == public["mention_id"]
        result = client.post(
            "/api/v1/matches/search", json={"name": "Петров Иван Петрович", "limit": 1}
        )
        assert result.status_code == 200, result.text
        assert result.json()["total"] == result.json()["checked_candidates"] == 1
        assert (
            private["document_id"] not in result.text and private["mention_id"] not in result.text
        )
        pairs = client.get(f"/api/v1/mentions/{public['mention_id']}/matches")
        assert pairs.status_code == 200 and pairs.json()["total"] == 0
    # A missing index in a hidden document cannot break another user's search.
    with app.engine.begin() as connection:
        connection.execute(delete(MatchingPage).where(MatchingPage.page_id == private["page_id"]))
    assert (
        app.other.post("/api/v1/matches/search", json={"name": "Петров Иван Петрович"}).status_code
        == 200
    )


def test_relationships_hide_entire_cross_document_provenance(users):
    app = users
    public = seed_page(app, "Петров Иван Петрович — сын Петров Петр Иванович.", valid_ocr=True)
    private = private_evidence(app, "Сидоров Сидор Сидорович родился 1870 года.")
    mentions = app.client.get("/api/v1/mentions").json()["items"]
    response = app.client.post(
        "/api/v1/relationships/infer", json={"mention_ids": [row["mention_id"] for row in mentions]}
    )
    assert response.status_code == 200, response.text
    ids = response.json()["relationship_ids"]
    assert ids
    for pid in ids:
        detail = app.client.get("/api/v1/relationships/" + pid)
        assert detail.status_code == 200, detail.text
        assert private["page_id"] in detail.text
        for client in (app.other, app.viewer):
            assert client.get("/api/v1/relationships/" + pid).status_code == 404
            assert client.get("/api/v1/relationships/" + pid + "/history").status_code == 404
    snapshot = "/api/v1/relationships/graph/snapshot"
    visible = app.client.get(snapshot)
    assert visible.status_code == 200 and visible.json()["total"] == len(ids)
    for client in (app.other, app.viewer):
        for scope in (
            {},
            {"document_id": public["document_id"]},
            {"document_id": private["document_id"]},
            {"participant_id": public["mention_id"]},
        ):
            result = client.get(snapshot, params=scope)
            assert result.status_code == 200
            assert result.json()["total"] == 0 and result.json()["items"] == []
            assert private["page_id"] not in result.text
    listing = app.other.get("/api/v1/relationships?include_stale=true&include_low_confidence=true")
    assert listing.status_code == 200 and listing.json()["total"] == 0
    assert app.other.get(f"/api/v1/documents/{public['document_id']}/structured").status_code == 200
    assert (
        app.other.post(
            "/api/v1/relationships/infer", json={"document_id": private["document_id"]}
        ).status_code
        == 404
    )


def test_archive_search_filters_candidates_before_the_budget(users, monkeypatch):
    app = users
    postgres = app.engine.dialect.name == "postgresql"
    public = seed_page(app, "Петров Иван Петрович родился 1860 года.", valid_ocr=True)
    private = private_evidence(app)
    original = archive_search.service

    def service(request):
        current = original(request)
        if postgres:
            current.engine.config = current.engine.config.model_copy(update={"candidate_budget": 1})
            return current

        async def search(query, *, cursor):
            async with current.database.transaction() as session:
                # Same raw search source and existing evidence loader, with a
                # deterministic candidate budget of one. Hidden row sorts first.
                rows = (
                    (
                        await session.execute(
                            text(
                                "SELECT p.* FROM search_pages p WHERE p.current "
                                "ORDER BY CASE WHEN p.document_id=:hidden THEN 0 ELSE 1 END LIMIT :take"
                            ),
                            {"hidden": private["document_id"], "take": 1},
                        )
                    )
                    .mappings()
                    .all()
                )
                # The SQLite fixture supplies the same index rows as the PostgreSQL engine.
                decoded = [
                    {
                        **row,
                        "source_metadata": json.loads(row["source_metadata"]),
                        "correction_ids": json.loads(row["correction_ids"]),
                    }
                    for row in rows
                ]
                pages = [await current.engine.load_page(session, row) for row in decoded]
            return combined_search(pages, query, cursor=cursor)

        current.engine.search = search
        return current

    monkeypatch.setattr(archive_search, "service", service)
    for client in (app.other, app.viewer):
        response = client.post("/api/v1/archive-search", json={"text": {"text": "Петров"}})
        assert response.status_code == 200, response.text
        assert response.json()["items"][0]["evidence"]["document_id"] == public["document_id"]
        assert private["document_id"] not in response.text
        restricted = client.post(
            "/api/v1/archive-search",
            json={
                "text": {"text": "Петров"},
                "sources": [{"field": "document_id", "value": private["document_id"]}],
            },
        )
        assert restricted.status_code == 404, restricted.text


def test_audit_and_delete_replay_preserve_privacy_after_source_deletion(users):
    app = users
    private = create(app.client, visibility="private", title="Private audit source")
    review_id = uuid4().hex
    with app.engine.begin() as connection:
        connection.execute(
            OpenListReview.__table__.insert().values(
                id=review_id,
                document_id=private["id"],
                mention_id="audit-mention",
                local_record_id="record",
                external_page_id=1,
                source_id="external",
                source_title="Private audit source",
                source_url="https://example.invalid/1",
                revision_id=1,
                content_sha256="0" * 64,
                reviewer_id="api-researcher",
                reviewer_login="api-researcher",
                sequence=1,
                status="confirmed",
            )
        )
    path = "/api/v1/openlist/decisions?mention_id=audit-mention"
    assert len(app.client.get(path).json()["items"]) == 1
    assert app.other.get(path).json()["items"] == []
    root = f"/api/v1/documents/{private['id']}"
    assert app.client.delete(root).status_code == 200
    assert app.client.delete(root).status_code == 200
    assert app.other.delete(root).status_code == 404
    assert len(app.client.get(path).json()["items"]) == 1
    assert app.other.get(path).json()["items"] == []


def test_session_local_scope_does_not_cross_contaminate_users(users):
    app = users
    first = create(app.client, visibility="private", title="First")
    second = create(app.other, visibility="private", title="Second")

    def fetch(client):
        response = client.get("/api/v1/documents")
        assert response.status_code == 200, response.text
        return {row["id"] for row in response.json()["items"]}

    with ThreadPoolExecutor(max_workers=2) as pool:
        for _ in range(3):
            a, b = pool.submit(fetch, app.client), pool.submit(fetch, app.other)
            assert a.result() == {first["id"]}
            assert b.result() == {second["id"]}


def test_raw_postgres_search_scope_is_bound_and_cannot_silently_bypass_policy(empty_store):
    policy = DocumentPolicy("owner' OR true --", "postgresql")
    query = policy.scope_sql(
        text("SELECT p.page_id FROM search_pages p WHERE p.current ORDER BY p.page_id LIMIT :take")
    )
    assert "owner' OR true --" not in query.text
    assert "documents.visibility" in query.text and ":_document_acl_user" in query.text
    assert query.text.index("documents.visibility") < query.text.rindex("LIMIT :take")
    with pytest.raises(RuntimeError, match="Unsupported raw"):
        policy.scope_sql(text('SELECT * FROM "documents"'))


def test_private_cookie_session_keeps_csrf_and_viewer_read_only(users):
    app = users
    private = create(app.client, visibility="private")
    root = f"/api/v1/documents/{private['id']}"
    token = browser_login(app).json()["csrf_token"]
    assert app.client.get(root).status_code == 200
    assert app.client.post(root + "/process", json={}).status_code == 403
    assert (
        app.client.post(root + "/process", json={}, headers={"X-CSRF-Token": "wrong"}).status_code
        == 403
    )
    valid = app.client.post(root + "/process", json={}, headers={"X-CSRF-Token": token})
    assert valid.status_code == 202, valid.text
    with app.engine.begin() as connection:
        connection.execute(update(User).where(User.id == "api-researcher").values(role="viewer"))
    assert app.client.get(root).status_code == 200
    assert (
        app.client.post(root + "/process", json={}, headers={"X-CSRF-Token": token}).status_code
        == 403
    )
    assert app.other.get(root).status_code == 404


def test_foreign_private_text_cannot_be_corrected_or_used_as_processing_input(users):
    app = users
    hidden = private_evidence(app)
    shared = seed_page(app, "Иванов Иван Иванович родился 1900 года.", valid_ocr=True)
    root = f"/api/v1/documents/{hidden['document_id']}"
    artifact = app.client.get(root + f"/results/{hidden['text_id']}").json()
    response = app.other.post(
        root + f"/results/{hidden['text_id']}/corrections",
        json={
            "correction_id": "forbidden-correction",
            "based_on_sha256": artifact["sha256"],
            "text": "foreign edit",
        },
    )
    assert response.status_code == 404, response.text
    state = app.client.get(root + "/structured").json()["pages"][0]
    response = app.other.post(
        root + "/structured/corrections", json=structured_body(state, hidden["mention_id"])
    )
    assert response.status_code == 404, response.text
    response = app.other.post(
        f"/api/v1/documents/{shared['document_id']}/reprocess",
        json={"input_version_ids": [hidden["text_id"]]},
    )
    assert response.status_code in {404, 409}, response.text
    assert hidden["text"] not in response.text
    assert app.client.get(root + "/structured/corrections").json()["total"] == 0


def test_private_gedcom_import_has_separate_idempotency_from_shared_import(users):
    app = users
    raw = b"0 HEAD\n1 GEDC\n2 VERS 5.5.1\n1 CHAR UTF-8\n0 @I1@ INDI\n1 NAME John /Smith/\n0 TRLR\n"
    preview_response = app.client.post(
        "/api/v1/documents/gedcom/preview", files={"file": ("family.ged", raw)}
    )
    assert preview_response.status_code == 200, preview_response.text

    def confirm(visibility):
        response = app.client.post(
            "/api/v1/documents/gedcom/confirm",
            data={
                "kind": "other",
                "title": "Imported family",
                "visibility": visibility,
                "preview_sha256": preview_response.json()["sha256"],
            },
            files={"file": ("family.ged", raw)},
        )
        assert response.status_code == 201, response.text
        return response.json()

    shared, private = confirm("shared"), confirm("private")
    assert shared["id"] != private["id"]
    assert confirm("private")["id"] == private["id"]
    assert app.other.get(f"/api/v1/documents/{private['id']}").status_code == 404
    assert app.other.get(f"/api/v1/documents/{shared['id']}").status_code == 200


def test_openlist_import_and_receipt_inherit_private_source_access(comparison, users):
    app, payload = comparison
    assert app is users
    listing = app.client.get("/api/v1/mentions").json()["items"]
    source = next(
        row["document_id"] for row in listing if row["mention_id"] == payload["mention_id"]
    )
    with app.engine.begin() as connection:
        connection.execute(
            update(Document).where(Document.id == source).values(visibility="private")
        )
    review = approve(app, payload)
    assert (
        app.other.post(
            "/api/v1/openlist/imports/preview", json={"review_id": review["id"]}
        ).status_code
        == 404
    )
    plan = preview(app, review)
    selection = select_fields(review, plan, "occupation")
    response = app.client.post("/api/v1/openlist/imports/confirm", json=selection)
    assert response.status_code == 200, response.text
    saved = response.json()
    document = app.client.get(f"/api/v1/documents/{saved['document_id']}").json()
    assert document["visibility"] == "private" and document["owner_id"] == "api-researcher"
    assert app.other.get(f"/api/v1/documents/{saved['document_id']}").status_code == 404
    assert app.other.post("/api/v1/openlist/imports/confirm", json=selection).status_code == 404
    history = app.other.get(
        "/api/v1/openlist/imports", params={"mention_id": payload["mention_id"]}
    )
    assert history.status_code == 200 and history.json()["items"] == []

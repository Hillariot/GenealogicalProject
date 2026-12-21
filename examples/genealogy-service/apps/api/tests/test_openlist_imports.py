from hashlib import sha256
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.script import ScriptDirectory
from genealogy_api.document_text import OPENLIST
from genealogy_api.models import Document, MatchingRecord, OpenListImport, RelationProposal, User
from genealogy_api.service_errors import ServiceError
from sqlalchemy import inspect, text, update
from test_database import config
from test_database import empty_store as empty_store
from test_database import store as store
from test_openlist_integration import SOURCE
from test_openlist_integration import enabled_api as enabled_api
from test_openlist_integration import upstream as upstream
from test_openlist_reviews import comparison as comparison
from test_uploads import api as api
from test_uploads import count

pytestmark = pytest.mark.parametrize("empty_store", ["sqlite", "postgres"], indirect=True)
PREFIX = "/api/v1/openlist/imports"
DECISIONS = "/api/v1/openlist/decisions"


def test_migration_upgrades_b052_and_preserves_confirmed_review(empty_store):
    engine, _ = empty_store
    with engine.begin() as connection:
        cfg = config()
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0011_openlist_reviews")
        assert "openlist_imports" not in inspect(connection).get_table_names()
        connection.execute(text("INSERT INTO users (id, login) VALUES ('reviewer', 'reviewer')"))
        connection.execute(
            text(
                "INSERT INTO openlist_reviews "
                "(id, mention_id, local_record_id, external_page_id, source_id, source_title, source_url, "
                "revision_id, content_sha256, reviewer_id, reviewer_login, sequence, status) "
                "VALUES ('old', 'mention', 'local', 42, 'openlist:ru:42', 'Source', "
                "'https://ru.openlist.wiki/Synthetic_42', 7, :sha, 'reviewer', 'reviewer', 1, 'confirmed')"
            ),
            {"sha": "0" * 64},
        )
        command.upgrade(cfg, "head")
        assert (
            connection.scalar(text("SELECT version_num FROM alembic_version"))
            == ScriptDirectory.from_config(cfg).get_current_head()
        )
        assert connection.scalar(text("SELECT status FROM openlist_reviews")) == "confirmed"
        assert connection.scalar(text("SELECT snapshot_id FROM openlist_reviews")) is None
        assert {
            fk["referred_table"] for fk in inspect(connection).get_foreign_keys("openlist_imports")
        } == {"openlist_reviews", "users"}


def stub_card(upstream, *, revision=7, birth="1902"):
    reply = upstream.reply

    def handle(request):
        response = reply(request)
        if response.status_code != 200 or "revisions" not in request.url.params.get("prop", ""):
            return response
        wire = response.json()
        row = wire["query"]["pages"]["42"]["revisions"][0]
        row["revid"] = revision
        row["*"] = (
            "{{Формуляр|фамилия=Иванов|имя=Иван|варианты имени=Иоанн Иванов"
            f"|дата рождения={birth}|место рождения=Тула"
            "}}"
        )
        return httpx.Response(200, json=wire)

    upstream.handler = handle


def approve(app, payload, **changes):
    response = app.client.post(DECISIONS, json=payload | changes)
    assert response.status_code == 200, response.text
    return response.json()


def preview(app, review):
    response = app.client.post(f"{PREFIX}/preview", json={"review_id": review["id"]})
    assert response.status_code == 200, response.text
    return response.json()


def select_fields(review, plan, *predicates):
    return {
        "review_id": review["id"],
        "request_id": str(uuid4()),
        "preview_sha256": plan["preview_sha256"],
        "assertion_ids": [
            row["assertion"]["id"]
            for row in plan["items"]
            if row["assertion"]["predicate"] in predicates
        ],
    }


def test_imports_only_selected_fact_into_existing_index(comparison):
    app, payload = comparison
    review = approve(app, payload)
    plan = preview(app, review)
    assert count(app, Document) == count(app, MatchingRecord) == 1
    response = app.client.post(f"{PREFIX}/confirm", json=select_fields(review, plan, "occupation"))
    assert response.status_code == 200, response.text
    saved = response.json()
    assert len(saved["imported"]) == 1 and saved["review_id"] == review["id"]
    mention = app.client.get("/api/v1/mentions/" + saved["imported_mention_id"]).json()
    assert mention["person_id"] is None and mention["current"]
    assert mention["record"]["record"]["mention"]["name"]["precision"] == "unknown"
    assert [fact["predicate"] for fact in mention["record"]["record"]["facts"]] == ["occupation"]
    assert count(app, Document) == count(app, MatchingRecord) == 2
    assert count(app, RelationProposal) == 0
    original = app.client.get(
        f"/api/v1/documents/{saved['document_id']}/pages/{mention['page_id']}/original"
    )
    assert original.status_code == 200
    assert original.headers["content-type"].startswith(OPENLIST)
    assert sha256(original.content).hexdigest() == saved["provenance"]["content_sha256"]
    assert (
        app.client.post(
            f"/api/v1/documents/{saved['document_id']}/process", json={"kind": "integration"}
        ).status_code
        == 409
    )


def test_rejects_unconfirmed_decision_and_viewer(comparison, upstream):
    app, payload = comparison
    review = approve(app, payload, status="rejected")
    calls = len(upstream.calls)
    response = app.client.post(f"{PREFIX}/preview", json={"review_id": review["id"]})
    assert response.status_code == 409 and len(upstream.calls) == calls
    response = app.client.post(
        f"{PREFIX}/confirm",
        json={
            "review_id": review["id"],
            "request_id": str(uuid4()),
            "preview_sha256": "0" * 64,
            "assertion_ids": ["anything"],
        },
    )
    assert response.status_code == 409 and len(upstream.calls) == calls
    with app.engine.begin() as connection:
        connection.execute(update(User).values(role="viewer"))
    assert app.client.post(f"{PREFIX}/preview", json={"review_id": review["id"]}).status_code == 403
    assert count(app, OpenListImport) == 0


def test_retries_and_repeat_selection_do_not_duplicate_evidence(comparison, upstream):
    app, payload = comparison
    review = approve(app, payload)
    body = select_fields(review, preview(app, review), "birth_place")
    response = app.client.post(f"{PREFIX}/confirm", json=body)
    assert response.status_code == 200, response.text
    calls = len(upstream.calls)
    assert app.client.post(f"{PREFIX}/confirm", json=body).json() == response.json()
    assert (
        app.client.post(f"{PREFIX}/confirm", json={**body, "assertion_ids": ["other"]}).status_code
        == 409
    )
    assert len(upstream.calls) == calls
    later = preview(app, review)
    assert next(item for item in later["items"] if item["assertion"]["predicate"] == "birth_place")[
        "already_imported"
    ]
    repeated = app.client.post(
        f"{PREFIX}/confirm", json=select_fields(review, later, "birth_place")
    )
    assert repeated.status_code == 200 and repeated.json()["imported"] == []
    assert count(app, Document) == count(app, MatchingRecord) == 2
    history = app.client.get(PREFIX, params={"mention_id": review["mention_id"]}).json()
    assert len(history["items"]) == 2 and sum(len(r["imported"]) for r in history["items"]) == 1


def test_preserves_primary_source_uncertainty_and_conflicting_evidence(comparison, upstream):
    app, payload = comparison
    stub_card(upstream, birth="около 1902")
    review = approve(app, payload)
    plan = preview(app, review)
    date = next(row for row in plan["items"] if row["assertion"]["predicate"] == "birth_date")
    assert date["differing_values"][0]["value"]["value"] == "1900"
    assert date["differing_values"][0]["value"]["precision"] == "approximate"
    assert "1902" in date["assertion"]["value"]["original"]
    local = app.client.get("/api/v1/mentions/" + review["mention_id"]).json()
    body = select_fields(review, plan, "birth_date", "alternative_name")
    response = app.client.post(f"{PREFIX}/confirm", json=body)
    assert response.status_code == 200, response.text
    saved = response.json()
    source = saved["provenance"]
    assert source["source"]["url"] == SOURCE and source["source"]["page_id"] == 42
    assert source["source_name"] == "Открытый список"
    assert source["revision_id"] == 7 and source["content_sha256"] == review["content_sha256"]
    assert source["retrieved_at"] and saved["author_id"] and saved["created_at"]
    details = source["provenance_details"]
    assert details["source_license"] == "CC BY-SA 3.0"
    assert details["revision_url"].endswith("curid=42&oldid=7")
    assert details["license_status"] == "site_text_terms"
    assert details["transformations"]
    artifact = app.client.get(
        f"/api/v1/documents/{saved['document_id']}/results/{saved['extraction_id']}"
    ).json()["payload"]
    assert artifact["source_snapshot"]["url"] == SOURCE
    assert artifact["openlist"]["review_id"] == review["id"]
    assert artifact["openlist"]["provenance_details"] == details
    facts = artifact["data"]["facts"]
    assert {f["predicate"] for f in facts} == {"birth_date", "alternative_name"}
    assert all(
        f["source_refs"][0]["quote"] in artifact["source_snapshot"]["original_text"] for f in facts
    )
    assert app.client.get("/api/v1/mentions/" + review["mention_id"]).json() == local


def test_rejects_new_upstream_revision_after_preview(comparison, upstream):
    app, payload = comparison
    review = approve(app, payload)
    body = select_fields(review, preview(app, review), "birth_date")
    stub_card(upstream, revision=8)
    response = app.client.post(f"{PREFIX}/confirm", json=body)
    assert response.status_code == 409 and "revision changed" in response.json()["error"]
    assert count(app, Document) == 1 and count(app, OpenListImport) == 0


def test_storage_failure_rolls_back_document_facts_and_receipt(comparison, monkeypatch):
    app, payload = comparison
    review = approve(app, payload)
    body = select_fields(review, preview(app, review), "birth_date")
    publish = app.storage.publish

    def fail(staged):
        if staged.metadata.mime_type == OPENLIST:
            raise ServiceError(503, "Synthetic storage failure")
        publish(staged)

    monkeypatch.setattr(app.storage, "publish", fail)
    assert app.client.post(f"{PREFIX}/confirm", json=body).status_code == 503
    assert count(app, Document) == count(app, MatchingRecord) == 1
    assert count(app, OpenListImport) == 0

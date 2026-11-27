from uuid import uuid4

import pytest
from genealogy_api.models import Document, MatchingRecord, MatchProposal, OpenListReview, User
from sqlalchemy import select, update
from test_database import empty_store as empty_store
from test_database import store as store
from test_openlist_integration import enabled_api as enabled_api
from test_openlist_integration import upstream as upstream
from test_uploads import api as api
from test_uploads import count, upload

pytestmark = pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)
DECISIONS = "/api/v1/openlist/decisions"


@pytest.fixture
def comparison(enabled_api):
    gedcom = (
        "0 HEAD\n1 GEDC\n2 VERS 5.5.1\n1 CHAR UTF-8\n"
        "0 @I1@ INDI\n1 NAME Иван /Иванов/\n1 BIRT\n2 DATE ABT 1900\n0 TRLR\n"
    ).encode()
    preview = upload(
        enabled_api,
        content=gedcom,
        filename="person.ged",
        fields={},
        url="/api/v1/documents/gedcom/preview",
    )
    assert preview.status_code == 200, preview.text
    saved = upload(
        enabled_api,
        content=gedcom,
        filename="person.ged",
        fields={
            "title": "Локальный источник",
            "kind": "other",
            "preview_sha256": preview.json()["sha256"],
        },
        url="/api/v1/documents/gedcom/confirm",
    )
    assert saved.status_code == 201, saved.text
    listing = enabled_api.client.get("/api/v1/mentions", params={"document_id": saved.json()["id"]})
    (local,) = listing.json()["items"]
    payload = {
        "request_id": str(uuid4()),
        "mention_id": local["mention_id"],
        "local_record_id": local["record_id"],
        "external_page_id": 42,
        "revision_id": 7,
        "status": "confirmed",
    }
    return enabled_api, payload


def test_confirm_records_exact_provenance_and_is_idempotent(comparison, upstream):
    app, payload = comparison
    response = app.client.post(DECISIONS, json=payload)
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["id"] == payload["request_id"] and row["status"] == "confirmed"
    assert row["local_record_id"] == payload["local_record_id"]
    assert row["source_id"] == "openlist:ru:42"
    assert row["revision_id"] == 7 and row["created_at"].endswith("Z")
    assert row["reviewer_id"] and row["reviewer_login"] and row["content_sha256"]
    assert upstream.calls[-1]["revids"] == "7"
    calls = len(upstream.calls)

    assert app.client.post(DECISIONS, json=payload).json() == row
    assert len(upstream.calls) == calls
    assert count(app, OpenListReview) == count(app, Document) == count(app, MatchingRecord) == 1
    assert count(app, MatchProposal) == 0
    with app.engine.connect() as connection:
        assert (
            connection.scalar(select(MatchingRecord.prepared))["record"]["mention"]["person_id"]
            is None
        )


def test_reject_and_reopen_append_history_and_require_latest_predecessor(comparison, upstream):
    app, payload = comparison
    response = app.client.post(DECISIONS, json=payload)
    assert response.status_code == 200, response.text
    first = response.json()
    calls = len(upstream.calls)
    next_request = {**payload, "request_id": str(uuid4()), "status": "rejected"}
    assert app.client.post(DECISIONS, json=next_request).status_code == 409
    response = app.client.post(DECISIONS, json={**next_request, "previous_id": first["id"]})
    assert response.status_code == 200, response.text
    second = response.json()
    assert second["previous_id"] == first["id"] and second["sequence"] == 2

    response = app.client.post(
        DECISIONS,
        json={
            **payload,
            "request_id": str(uuid4()),
            "previous_id": second["id"],
            "status": "undecided",
        },
    )
    assert response.status_code == 200, response.text
    history = app.client.get(DECISIONS, params={"mention_id": payload["mention_id"], "page_id": 42})
    assert [row["status"] for row in history.json()["items"]] == [
        "undecided",
        "rejected",
        "confirmed",
    ]
    assert len(upstream.calls) == calls
    assert app.client.post(DECISIONS, json=payload).json() == first
    assert count(app, OpenListReview) == 3


def test_viewer_cannot_decide_or_read_history(comparison, upstream):
    app, payload = comparison
    with app.engine.begin() as connection:
        connection.execute(update(User).values(role="viewer"))
    assert app.client.post(DECISIONS, json=payload).status_code == 403
    history = app.client.get(DECISIONS, params={"mention_id": payload["mention_id"]})
    assert history.status_code == 403
    assert not upstream.calls and count(app, OpenListReview) == 0


def test_history_survives_local_document_deletion(comparison):
    app, payload = comparison
    response = app.client.post(DECISIONS, json=payload)
    assert response.status_code == 200, response.text
    with app.engine.connect() as connection:
        document = connection.scalar(select(Document.id))
    assert app.client.delete(f"/api/v1/documents/{document}").status_code == 200
    assert count(app, MatchingRecord) == 0
    history = app.client.get(DECISIONS, params={"mention_id": payload["mention_id"]})
    assert history.json()["items"] == [response.json()]


def test_changed_local_record_cannot_be_reviewed(comparison, upstream):
    app, payload = comparison
    response = app.client.post(DECISIONS, json={**payload, "local_record_id": "older-record"})
    assert response.status_code == 409
    assert not upstream.calls and count(app, OpenListReview) == 0

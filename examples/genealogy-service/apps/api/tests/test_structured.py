"""Structured review over immutable extraction evidence: SQLite and opt-in PostgreSQL."""

import copy
from concurrent.futures import ThreadPoolExecutor

import pytest
from genealogy_api.models import ArtifactPayload, ArtifactVersion, User
from genealogy_api.schemas.structured import StructuredCorrectionRequest
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.structured import StructuredReviewService
from sqlalchemy import select, update
from sqlalchemy.exc import DBAPIError
from test_database import empty_store as empty_store
from test_database import store as store
from test_matches import matching as matching
from test_matches import seed_page
from test_queue import run
from test_uploads import api as api

TEXT = "Петров Иван Петрович родился около 1860 года; место рождения: Тула; пол: мужской"


def prepare(m):
    return seed_page(m, TEXT)


def page(m, seeded):
    response = m.client.get(f"/api/v1/documents/{seeded['document_id']}/structured")
    assert response.status_code == 200, response.text
    return response.json()["pages"][0]


def body(state, target, **changes):
    return {
        "correction_id": "structured-edit-001",
        "artifact_version_id": state["artifact_version_id"],
        "based_on_sha256": state["review"]["base_sha256"],
        "expected_revision": state["review"]["revision"],
        "operation": "mention_name",
        "target_id": target,
        "value": {
            "value": "Петровъ Иванъ Петровичъ",
            "precision": "exact",
            "earliest": None,
            "latest": None,
            "original": "Петровъ Иванъ Петровичъ",
        },
        **changes,
    }


def post(m, seeded, data):
    return m.client.post(
        f"/api/v1/documents/{seeded['document_id']}/structured/corrections", json=data
    )


def test_append_read_individual_facts_provenance_and_original_immutability(matching):
    m = matching
    seeded = prepare(m)
    before = page(m, seeded)
    original = copy.deepcopy(before["mentions"])
    request = body(before, seeded["mention_id"])
    response = post(m, seeded, request)
    assert response.status_code == 201, response.text
    saved = response.json()
    assert saved["author_id"] == "api-researcher" and saved["created_at"]
    assert saved["source_refs"] == original[0]["source_refs"]
    assert saved["source_refs"][0]["document_id"] == seeded["document_id"]
    assert saved["source_refs"][0]["page_id"] == seeded["page_id"]
    assert post(m, seeded, request).json()["id"] == saved["id"]
    current = page(m, seeded)
    assert current["mentions"] == original
    assert current["review"]["effective_mentions"][0]["name"]["value"] == request["value"]["value"]
    assert current["review"]["needs_recalculation"]
    assert current["review"]["revision"] != before["review"]["revision"]
    date = next(item for item in current["facts"] if item["predicate"] == "birth_date")
    edit = body(
        current,
        date["id"],
        correction_id="edit-date",
        operation="fact_value",
        value={"value": "1861", "precision": "approximate", "original": "около 1861 года"},
    )
    assert post(m, seeded, edit).status_code == 201
    later = page(m, seeded)
    changed = next(item for item in later["review"]["effective_facts"] if item["id"] == date["id"])
    assert changed["source_refs"] == date["source_refs"]
    assert (
        changed["value"]["precision"] == "approximate"
        and changed["revision"] == date["revision"] + 1
    )
    assert later["facts"] == before["facts"]
    history = m.client.get(
        f"/api/v1/documents/{seeded['document_id']}/structured/corrections?limit=1"
    ).json()
    assert history["total"] == 2 and len(history["items"]) == 1
    history2 = m.client.get(
        f"/api/v1/documents/{seeded['document_id']}/structured/corrections?limit=1&offset=1"
    ).json()
    assert history2["items"][0]["previous_value"] == original[0]["name"]
    with m.engine.connect() as connection:
        row = connection.execute(
            select(ArtifactPayload.payload).where(
                ArtifactPayload.artifact_version_id == seeded["extraction_id"]
            )
        ).scalar_one()
        assert row["data"]["mentions"] == original
    with pytest.raises(DBAPIError), m.engine.begin() as connection:
        connection.execute(
            update(ArtifactVersion)
            .where(ArtifactVersion.id == saved["id"])
            .values(author_id="fake")
        )


def test_conflicts_permissions_cross_document_and_validation(matching):
    m = matching
    a = prepare(m)
    state = page(m, a)
    data = body(state, a["mention_id"])
    b = prepare(m)
    foreign = page(m, b)
    assert post(m, a, {**data, "target_id": b["mention_id"]}).status_code == 404
    assert (
        post(m, a, {**data, "artifact_version_id": foreign["artifact_version_id"]}).status_code
        == 404
    )
    assert post(m, a, {**data, "based_on_sha256": "f" * 64}).status_code == 409
    assert post(m, a, {**data, "author_id": "fake"}).status_code == 422
    assert (
        post(m, a, {**data, "value": {"precision": "unknown", "value": "invented"}}).status_code
        == 422
    )
    assert post(m, a, data).status_code == 201
    assert post(m, a, {**data, "value": {**data["value"], "value": "Other"}}).status_code == 409
    assert post(m, a, {**data, "correction_id": "stale-editor"}).status_code == 409
    with m.engine.begin() as connection:
        connection.execute(update(User).where(User.id == "api-researcher").values(role="viewer"))
    assert post(m, a, {**data, "correction_id": "viewer"}).status_code == 403
    assert (
        m.client.get(f"/api/v1/documents/{a['document_id']}/structured/corrections").status_code
        == 200
    )


def test_new_fact_keeps_unknowns_and_manual_history_and_invalidates_matches(matching):
    m = matching
    a = prepare(m)
    state = page(m, a)
    request = body(
        state,
        a["mention_id"],
        operation="add_fact",
        predicate="death_place",
        value={"precision": "unknown", "value": None, "original": "место неизвестно"},
    )
    response = post(m, a, request)
    assert response.status_code == 201, response.text
    current = page(m, a)
    new = next(f for f in current["review"]["effective_facts"] if f["predicate"] == "death_place")
    assert (
        new["value"]["value"] is None and new["source_refs"] == state["mentions"][0]["source_refs"]
    )
    assert new["status"] == "proposed"
    # Public indexed mention remains available, but its matching assumptions are no longer current.
    response = m.client.get(f"/api/v1/mentions/{a['mention_id']}")
    assert response.status_code == 200, response.text
    assert not response.json()["current"]
    assert m.client.post(f"/api/v1/mentions/{a['mention_id']}/matches", json={}).status_code == 409


def test_concurrent_reviewers_require_exact_revision(matching):
    m = matching
    if m.engine.dialect.name != "postgresql":
        pytest.skip("Real SELECT FOR UPDATE requires PostgreSQL")
    a = prepare(m)
    state = page(m, a)
    service = StructuredReviewService(m.results)

    def save(number):
        request = StructuredCorrectionRequest.model_validate(
            body(state, a["mention_id"], correction_id=f"parallel-{number}")
        )
        try:
            run(service.correct(a["document_id"], request, "api-researcher"))
            return 201
        except ServiceError as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, [1, 2])) == [201, 409]

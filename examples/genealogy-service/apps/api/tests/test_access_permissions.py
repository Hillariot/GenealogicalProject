"""Role enforcement with persisted evidence and real in-process authentication."""

import pytest
from genealogy_api.models import User
from genealogy_api.users import manage
from sqlalchemy import update
from test_a04_integration import search_from_local_index
from test_archive_search import counts
from test_database import empty_store as empty_store
from test_database import store as store
from test_fix01 import browser_login
from test_matches import matching as matching
from test_matches import seed_page
from test_queue import run
from test_structured import body as structured_edit
from test_uploads import api as api
from test_uploads import image_bytes, upload


def test_operator_role_change_revokes_the_previous_session(api):
    browser_login(api)
    restored = api.client.get("/api/v1/auth/session")
    assert restored.json()["user"]["role"] == "researcher"

    run(manage(api.database, "set-role", login="api-researcher", role="viewer"))
    assert api.client.get("/api/v1/auth/session").status_code == 401
    assert browser_login(api).json()["user"]["role"] == "viewer"


@pytest.mark.parametrize("transport", ["bearer", "cookie"])
def test_session_role_controls_search_and_mutations(matching, monkeypatch, transport):
    m = matching
    postgres = m.engine.dialect.name == "postgresql"
    source = seed_page(m, "Петров Иван Петрович родился 1860 года.", valid_ocr=postgres)
    document = "/api/v1/documents/" + source["document_id"]
    text_path = f"{document}/results/{source['text_id']}"
    mention = "/api/v1/mentions/" + source["mention_id"]
    image = f"{document}/pages/{source['page_id']}/image"
    correction_path = document + "/structured/corrections"
    if not postgres:
        search_from_local_index(m, monkeypatch)
    archive_query = {"text": {"text": "Петров"}}
    person_query = {"name": "Петров Иван Петрович", "document_id": source["document_id"]}
    read_queries = (
        ("/api/v1/archive-search", archive_query),
        ("/api/v1/matches/search", person_query),
    )

    def read(path):
        response = m.client.get(path)
        assert response.status_code == 200, response.text
        return response.json()

    if transport == "cookie":
        csrf = browser_login(m).json()["csrf_token"]
        for path, query in read_queries:
            refused = m.client.post(path, json=query)
            assert refused.status_code == 403 and refused.json() == {
                "error": "CSRF validation failed"
            }
        m.client.headers["X-CSRF-Token"] = csrf
        assert read("/api/v1/auth/session")["csrf_token"] == csrf

    before = counts(m)
    structured = read(document + "/structured")
    edit = structured_edit(structured["pages"][0], source["mention_id"])
    results_by_role = []
    for role in ("researcher", "viewer"):
        with m.engine.begin() as connection:
            connection.execute(update(User).where(User.id == "api-researcher").values(role=role))
        assert read("/api/v1/auth/me")["role"] == role
        if transport == "cookie":
            assert read("/api/v1/auth/session")["user"]["role"] == role
        assert read(document)["id"] == source["document_id"]
        assert read(text_path)["payload"]["data"]["text"] == source["text"]
        assert read(mention)["mention_id"] == source["mention_id"]
        assert read(document + "/structured") == structured
        assert read("/api/v1/relationships")["items"] == []
        retrieved_image = m.client.get(image)
        assert retrieved_image.status_code == 200 and retrieved_image.content == image_bytes()
        hits = []
        for path, query in read_queries:
            response = m.client.post(path, json=query)
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "private, no-store"
            hits.append(response.json()["items"])
        archive_hit, person_hit = (items[0] for items in hits)
        assert archive_hit["evidence"]["input_version_id"] == source["text_id"]
        assert person_hit["candidate"]["mention_id"] == source["mention_id"]
        assert person_hit["match_id"] is None
        results_by_role.append(hits)
    assert results_by_role[0] == results_by_role[1]

    writes = [
        ("/api/v1/documents", {}),
        (document + "/pages", {}),
        (document + "/process", {"kind": "integration"}),
        (document + "/reprocess", {"input_version_ids": [source["text_id"]]}),
        (f"{document}/pages/{source['page_id']}/ocr/reprocess", {}),
        ("/api/v1/jobs/synthetic/retry", {}),
        (text_path + "/corrections", {}),
        (correction_path, edit),
        ("/api/v1/relationships/infer", {"document_id": source["document_id"]}),
        ("/api/v1/relationships/manual", {}),
        ("/api/v1/relationships/synthetic/decision", {}),
        ("/api/v1/matches/index", {}),
        (mention + "/matches", {}),
        ("/api/v1/matches/synthetic/decision", {}),
    ]
    for path, payload in writes:
        response = m.client.post(path, json=payload)
        assert response.status_code == 403, (path, response.text)
        assert response.json() == {"error": "Researcher role required"}
    assert m.client.delete(document).status_code == 403
    assert counts(m) == before
    assert read(document + "/structured") == structured

    with m.engine.begin() as connection:
        connection.execute(
            update(User).where(User.id == "api-researcher").values(role="researcher")
        )
    response = m.client.post(correction_path, json=edit)
    assert response.status_code == 201 and response.json()["author_id"] == "api-researcher"
    uploaded = upload(m)
    assert uploaded.status_code == 201
    assert m.client.post(f"/api/v1/documents/{uploaded.json()['id']}/process").status_code == 202

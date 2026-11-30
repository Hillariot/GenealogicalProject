"""Real Argon2, SQLite/PostgreSQL and HTTP dependency checks; no auth overrides."""

from datetime import UTC, datetime, timedelta

import pytest
from auth_test_helpers import HASH, PASSWORD
from genealogy_api.models import AuthSession, User
from genealogy_api.services.auth import digest
from sqlalchemy import func, select, text, update
from test_database import empty_store as empty_store
from test_database import store as store
from test_uploads import api as api
from test_uploads import upload


def credentials(api, login="api-researcher", password=PASSWORD):
    return api.client.post("/api/v1/auth/login", json={"login": login, "password": password})


def test_login_me_logout_verifier_and_no_secret_leaks(api, caplog):
    caplog.set_level("INFO")
    response = credentials(api)
    assert response.status_code == 200
    token = response.json()["access_token"]
    assert len(token) == 43 and response.headers["cache-control"] == "private, no-store"
    api.client.headers["Authorization"] = "Bearer " + token
    assert api.client.get("/api/v1/auth/me").json() == {
        "id": "api-researcher",
        "login": "api-researcher",
        "role": "researcher",
    }
    with api.engine.connect() as c:
        row = c.execute(select(AuthSession).where(AuthSession.token_hash == digest(token))).first()
        assert row and row.token_hash != token and row.credential_digest == digest(HASH)
    assert api.client.post("/api/v1/auth/logout").status_code == 204
    assert api.client.get("/api/v1/auth/me").status_code == 401
    assert token not in caplog.text and PASSWORD not in caplog.text and HASH not in caplog.text


def test_generic_bad_credentials_disabled_expired_and_changed_password(api):
    failures = [credentials(api, "absent").json(), credentials(api, password="wrong").json()]
    with api.engine.begin() as c:
        c.execute(update(User).where(User.id == "api-researcher").values(is_active=False))
    failures.append(credentials(api).json())
    assert failures[0] == failures[1] == failures[2] == {"error": "Invalid credentials or session"}
    assert api.client.get("/api/v1/documents").status_code == 401
    with api.engine.begin() as c:
        c.execute(update(User).values(is_active=True))
        c.execute(update(AuthSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert api.client.get("/api/v1/auth/me").status_code == 401
    new = credentials(api)
    api.client.headers["Authorization"] = "Bearer " + new.json()["access_token"]
    with api.engine.begin() as c:
        c.execute(update(User).values(password_hash=None))
    assert api.client.get("/api/v1/auth/me").status_code == 401
    assert credentials(api).status_code == 401


def test_all_data_routes_require_header_and_researcher_role(api):
    doc = upload(api).json()
    page = doc["pages"][0]
    writes = [
        ("/api/v1/documents", {}),
        (f"/api/v1/documents/{doc['id']}/pages", {}),
        (f"/api/v1/documents/{doc['id']}/process", {}),
        ("/api/v1/jobs/missing/retry", {}),
        (f"/api/v1/documents/{doc['id']}/reprocess", {"input_version_ids": ["missing"]}),
        (
            f"/api/v1/documents/{doc['id']}/results/missing/corrections",
            {
                "correction_id": "c",
                "based_on_sha256": "0" * 64,
                "editor_id": "someone",
                "text": "correction",
            },
        ),
    ]
    reads = [
        "/api/v1/documents",
        f"/api/v1/documents/{doc['id']}",
        f"/api/v1/documents/{doc['id']}/pages",
        page["image_url"],
        f"/api/v1/documents/{doc['id']}/results",
        f"/api/v1/documents/{doc['id']}/results/missing",
        f"/api/v1/documents/{doc['id']}/structured",
        f"/api/v1/documents/{doc['id']}/jobs",
        "/api/v1/jobs/missing",
    ]
    token = api.client.headers.pop("Authorization")
    for path in reads:
        assert api.client.get(path).status_code == 401, path
    for path, body in writes:
        assert api.client.post(path, json=body).status_code == 401, path
    assert api.client.get("/health/live").status_code == 200
    # Query params/cookies never authenticate, even with a valid token.
    raw = token.split()[1]
    assert (
        api.client.get(
            "/api/v1/documents",
            params={"access_token": raw},
            headers={"Cookie": f"access_token={raw}"},
        ).status_code
        == 401
    )
    api.client.headers["Authorization"] = token
    with api.engine.begin() as c:
        c.execute(update(User).where(User.id == "api-researcher").values(role="viewer"))
    assert api.client.get("/api/v1/auth/me").json()["role"] == "viewer"
    for path in reads:
        assert api.client.get(path).status_code in {200, 404}, path
    for path, body in writes:
        assert api.client.post(path, json=body).status_code == 403, path
    assert api.client.get(page["image_url"]).headers["cache-control"] == "private, no-store"


def test_throttle_shared_database_and_ignores_forwarded_peer(api):
    # Fixture already consumed one request. Throttle commits both allowed and denied attempts.
    api.app.state.settings = api.settings.model_copy(update={"auth_login_max_requests": 2})
    assert credentials(api, password="bad").status_code == 401
    assert credentials(api).status_code == 429
    assert (
        api.client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": "different-peer"},
            json={"login": "absent", "password": "wrong"},
        ).status_code
        == 429
    )
    with api.engine.connect() as c:
        assert c.scalar(text("SELECT requests FROM login_throttles")) == 4


def test_operator_users_preserve_ids_and_revoke_sessions(api):
    from genealogy_api.users import manage
    from test_queue import run

    run(manage(api.database, "create", "viewer-test", "viewer", "Different long test password"))
    with pytest.raises(ValueError):
        run(
            manage(
                api.database, "create", "viewer-test", "researcher", "Different long test password"
            )
        )
    with pytest.raises(ValueError):
        run(manage(api.database, "set-password", "viewer-test", password="short"))
    response = credentials(api, "viewer-test", "Different long test password")
    assert response.status_code == 200 and response.json()["user"]["role"] == "viewer"
    uid = response.json()["user"]["id"]
    api.client.headers["Authorization"] = "Bearer " + response.json()["access_token"]
    run(manage(api.database, "set-password", "viewer-test", password="Another long test password"))
    assert api.client.get("/api/v1/auth/me").status_code == 401
    assert credentials(api, "viewer-test", "Different long test password").status_code == 401
    assert credentials(api, "viewer-test", "Another long test password").json()["user"]["id"] == uid
    run(manage(api.database, "disable", "viewer-test"))
    assert credentials(api, "viewer-test", "Another long test password").status_code == 401


def test_migration_from_0003_preserves_existing_users_and_results(empty_store):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    engine = empty_store[0]
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    with engine.begin() as c:
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "0003_a015")
        c.execute(
            User.__table__.insert().values(
                id="retained-user", login="retained", role="viewer", is_active=True
            )
        )
        c.execute(text("INSERT INTO documents(id,kind,title) VALUES ('legacy','other','Retained')"))
    with engine.begin() as c:
        from genealogy_api.models import (
            ArtifactPayload,
            ArtifactVersion,
            DocumentPage,
            ProcessingJob,
            ProcessingJobAttempt,
            StoredFile,
        )

        for fid in ["legacy-image", "legacy-json"]:
            c.execute(
                StoredFile.__table__.insert().values(
                    id=fid,
                    storage_key=fid,
                    mime_type="application/json",
                    size_bytes=1,
                    sha256="0" * 64,
                )
            )
        c.execute(
            DocumentPage.__table__.insert().values(
                id="legacy-page",
                document_id="legacy",
                page_number=1,
                original_file_id="legacy-image",
            )
        )
        c.execute(
            ProcessingJob.__table__.insert().values(
                id="legacy-job",
                document_id="legacy",
                kind="recognition",
                status="queued",
                stage="pending",
            )
        )
        c.execute(
            ProcessingJobAttempt.__table__.insert().values(
                id="legacy-attempt",
                document_id="legacy",
                job_id="legacy-job",
                attempt_number=1,
                status="queued",
                stage="pending",
            )
        )
        c.execute(
            ArtifactVersion.__table__.insert().values(
                id="legacy-result",
                document_id="legacy",
                page_id="legacy-page",
                attempt_id="legacy-attempt",
                file_id="legacy-json",
                artifact_kind="recognition",
                origin="automatic",
            )
        )
        c.execute(
            ArtifactPayload.__table__.insert().values(
                artifact_version_id="legacy-result", payload={"retained": "unchanged"}
            )
        )
    with engine.begin() as c:
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "head")
        command.upgrade(cfg, "head")
        assert c.scalar(select(User.id)) == "retained-user"
        assert c.scalar(select(User.password_hash)) is None
        assert c.scalar(text("SELECT title FROM documents WHERE id='legacy'")) == "Retained"
        assert c.scalar(select(ArtifactPayload.payload)) == {"retained": "unchanged"}
        assert c.scalar(select(ArtifactVersion.id)) == "legacy-result"
        assert c.scalar(select(func.count()).select_from(AuthSession)) == 0
        assert (
            c.scalar(text("SELECT version_num FROM alembic_version"))
            == "0014_a052_job_page_integrity"
        )


def test_database_errors_are_safe_and_unknown_paths_are_not_logged(api, monkeypatch, caplog):
    from contextlib import asynccontextmanager

    from sqlalchemy.exc import OperationalError

    caplog.set_level("INFO")

    @asynccontextmanager
    async def unavailable():
        raise OperationalError(
            "secret-sql", {"password": "secret-password"}, RuntimeError("secret-internal-path")
        )
        yield

    monkeypatch.setattr(api.database, "transaction", unavailable)
    response = api.client.get("/api/v1/documents")
    assert response.status_code == 503 and response.json() == {
        "error": "Database temporarily unavailable"
    }
    assert api.client.get("/secret-path-credential").status_code == 404
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("genealogy_api"))
    for value in [
        "secret-password",
        "secret-sql",
        "secret-internal-path",
        "secret-path-credential",
    ]:
        assert value not in response.text + logs


def test_real_readiness_checks_migration_head_and_redis(api):
    import os

    from fastapi.testclient import TestClient
    from genealogy_api.main import create_app

    if api.engine.dialect.name != "postgresql" or not os.getenv("GENEALOGY_TEST_REDIS_URL"):
        pytest.skip("Explicit real PostgreSQL and Redis required for infrastructure probe")
    url = api.engine.url
    settings = api.settings.model_copy(
        update={
            "postgres_host": url.host,
            "postgres_port": url.port,
            "postgres_user": url.username,
            "postgres_db": url.database,
            "postgres_schema": api.args["options"].split("=")[1],
            "redis_url": os.environ["GENEALOGY_TEST_REDIS_URL"],
            "dependency_timeout_seconds": 5,
        }
    )
    # Native fixture cluster uses local trust; its supplied password is not an authentication claim.
    with TestClient(
        create_app(settings),
        backend_options={"loop_factory": __import__("asyncio").SelectorEventLoop},
    ) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").json() == {
            "status": "ok",
            "checks": {"postgres": "ok", "redis": "ok"},
        }
        with api.engine.begin() as c:
            original_heads = list(
                c.execute(text("SELECT version_num FROM alembic_version")).scalars()
            )
            c.execute(text("DELETE FROM alembic_version"))
            c.execute(text("INSERT INTO alembic_version (version_num) VALUES ('0003_a015')"))
        try:
            assert client.get("/health/ready").status_code == 503
            assert client.get("/health/live").status_code == 200
        finally:
            with api.engine.begin() as c:
                c.execute(text("DELETE FROM alembic_version"))
                for head in original_heads:
                    c.execute(
                        text("INSERT INTO alembic_version (version_num) VALUES (:head)"),
                        {"head": head},
                    )
        assert client.get("/health/ready").status_code == 200

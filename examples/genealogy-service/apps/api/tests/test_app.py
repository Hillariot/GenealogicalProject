import asyncio
import socket
import threading
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Query
from fastapi.testclient import TestClient
from genealogy_api.config import Settings
from genealogy_api.main import create_app
from genealogy_api.repositories.health import HealthRepository
from pydantic import ValidationError


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Tests must not use the network")

    # Windows asyncio uses socketpair internally for its event-loop wakeup pipe.
    # Permit only that stdlib operation; application connections remain blocked.
    internal = threading.local()
    original_connect = socket.socket.connect
    original_pair = socket.socketpair

    def connect(sock, *args, **kwargs):
        if getattr(internal, "socketpair", False):
            return original_connect(sock, *args, **kwargs)
        return forbidden(sock, *args, **kwargs)

    def socketpair(*args, **kwargs):
        internal.socketpair = True
        try:
            return original_pair(*args, **kwargs)
        finally:
            internal.socketpair = False

    monkeypatch.setattr(socket, "socketpair", socketpair)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.fixture
def settings():
    return Settings(
        _env_file=None, postgres_password="test-secret", dependency_timeout_seconds=0.02
    )


async def healthy():
    pass


async def unavailable():
    raise ConnectionError("test-secret")


async def slow():
    await asyncio.sleep(10)


def test_live_internal_schema_and_version(settings):
    app = create_app(settings, {"postgres": unavailable, "redis": unavailable})
    with TestClient(app) as client:
        assert client.get("/health/live").json() == {"status": "ok", "checks": {}}
        for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
            assert client.get(path).status_code == 404
        assert client.get("/api/v1").json() == {"name": "Genealogy API", "version": "0.1.0"}
        schema = app.openapi()
        assert {"/api/v1", "/health/live", "/health/ready"} <= schema["paths"].keys()


@pytest.mark.parametrize(
    "postgres,redis,code",
    [
        (healthy, healthy, 200),
        (unavailable, healthy, 503),
        (healthy, unavailable, 503),
        (unavailable, unavailable, 503),
        (slow, healthy, 503),
    ],
)
def test_readiness(settings, postgres, redis, code, caplog):
    with TestClient(create_app(settings, {"postgres": postgres, "redis": redis})) as client:
        response = client.get("/health/ready")
        assert response.status_code == code
        assert response.json() == {
            "status": "ok" if code == 200 else "degraded",
            "checks": {
                "postgres": "ok" if postgres is healthy else "unavailable",
                "redis": "ok" if redis is healthy else "unavailable",
            },
        }
        assert "test-secret" not in response.text + caplog.text


def test_cors(settings):
    with TestClient(create_app(settings, {"postgres": healthy, "redis": healthy})) as client:
        headers = {"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"}
        allowed = client.options("/api/v1", headers=headers)
        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
        headers["Origin"] = "https://untrusted.example"
        denied = client.options("/api/v1", headers=headers)
        assert denied.status_code == 400
        assert "access-control-allow-origin" not in denied.headers


def test_errors_and_request_logging(settings, caplog):
    app = create_app(settings, {"postgres": healthy, "redis": healthy})

    @app.get("/test/validation")
    async def validation(count: int = Query()):
        return {"count": count}

    @app.get("/test/error")
    async def error():
        raise RuntimeError("test-secret")

    with TestClient(app, raise_server_exceptions=False) as client:
        caplog.set_level("INFO")
        assert client.get("/missing").json() == {"error": "Not Found"}
        response = client.get("/test/validation?count=test-secret")
        assert response.status_code == 422
        assert response.json() == {"error": "Request validation failed"}
        response = client.get("/test/error")
        assert response.status_code == 500
        assert response.json() == {"error": "Internal server error"}
        assert "status=422" in caplog.text
        app_logs = "\n".join(
            r.getMessage() for r in caplog.records if r.name.startswith("genealogy_api")
        )
        assert "test-secret" not in app_logs
        assert "status=500" in app_logs


def test_environment(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("POSTGRES_PASSWORD=from-file\nAPP_NAME=From file\n", encoding="utf-8")
    monkeypatch.setenv("APP_NAME", "From environment")
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:5173"]')
    settings = Settings(_env_file=env)
    assert settings.app_name == "From environment"
    assert settings.postgres_password.get_secret_value() == "from-file"
    assert settings.cors_origins == ["http://localhost:5173"]
    assert "from-file" not in repr(settings)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, postgres_password="test", postgres_port=0)


def test_real_probe_commands(settings):
    async def run():
        redis = AsyncMock()
        redis.ping.return_value = True
        repository = HealthRepository(settings, redis)
        await repository.cache()
        redis.ping.assert_awaited_once()
        redis.ping.return_value = False
        with pytest.raises(RuntimeError):
            await repository.cache()

        cursor = AsyncMock()
        cursor.fetchall.return_value = [(head,) for head in repository.migration_heads]
        connection = AsyncMock()
        connection.cursor = lambda: cursor
        cursor.__aenter__.return_value = cursor
        connection.__aenter__.return_value = connection
        with patch(
            "genealogy_api.repositories.health.psycopg.AsyncConnection.connect",
            new_callable=AsyncMock,
        ) as connect:
            connect.return_value = connection
            await repository.postgres()
            cursor.execute.assert_awaited_once_with("SELECT version_num FROM alembic_version")
            connection.__aexit__.assert_awaited_once()
            assert connect.call_args.kwargs["password"] == "test-secret"

    asyncio.run(run())


def test_deployment_factory_has_no_public_documentation(monkeypatch, tmp_path):
    """Exercise the exact Docker/Uvicorn factory with environment-loaded settings."""
    import importlib
    import json
    from pathlib import Path

    dockerfile = Path(__file__).resolve().parents[1] / "Dockerfile"
    command = [
        line[4:]
        for line in dockerfile.read_text(encoding="utf-8").splitlines()
        if line.startswith("CMD ")
    ][-1]
    argv = json.loads(command)
    assert argv[0] == "uvicorn" and "--factory" in argv
    module, name = argv[1].split(":")
    monkeypatch.setenv("DOCS_ENABLED", "false")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only-docs-factory")
    monkeypatch.setenv("FILE_STORAGE_ROOT", str(tmp_path / "originals"))
    monkeypatch.setenv("RESULT_STORAGE_ROOT", str(tmp_path / "results"))
    app = getattr(importlib.import_module(module), name)()
    assert app.docs_url is app.redoc_url is app.openapi_url is None
    assert app.swagger_ui_oauth2_redirect_url is None
    assert not {"openapi", "swagger_ui_html", "swagger_ui_redirect", "redoc_html"} & {
        getattr(route, "name", None) for route in app.routes
    }
    paths = (
        "/docs",
        "/docs/",
        "/redoc",
        "/openapi.json",
        "/docs/oauth2-redirect",
        "/api/docs",
        "/api/redoc",
        "/api/openapi.json",
        "/api/v1/docs",
        "/api/v1/redoc",
        "/api/v1/openapi.json",
    )
    with TestClient(app) as client:
        for path in paths:
            assert client.get(path, follow_redirects=False).status_code == 404
        assert client.get("/health/live").status_code == 200
        assert client.get("/api/v1").status_code == 200
        assert client.get("/api/v1/documents").status_code == 401
    schema = app.openapi()
    assert "/api/v1/documents" in schema["paths"]
    assert "/api/v1/relationships" in schema["paths"]
    assert "/api/v1/auth/login" in schema["paths"]

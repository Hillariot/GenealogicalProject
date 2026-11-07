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


def test_live_docs_and_version(settings):
    app = create_app(settings, {"postgres": unavailable, "redis": unavailable})
    with TestClient(app) as client:
        assert client.get("/health/live").json() == {"status": "ok", "checks": {}}
        assert client.get("/docs").status_code == 200
        assert client.get("/api/v1").json() == {"name": "Genealogy API", "version": "0.1.0"}
        schema = client.get("/openapi.json").json()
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
        cursor.fetchone.return_value = ("0004_a016",)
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

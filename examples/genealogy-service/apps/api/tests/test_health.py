"""Read-only readiness probes against the deployed Alembic graph, without a DB."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from alembic.util import CommandError
from fastapi.testclient import TestClient
from genealogy_api.config import Settings
from genealogy_api.main import create_app
from genealogy_api.repositories.health import HealthRepository


def probe(monkeypatch, rows, config_path=None):
    settings = Settings(_env_file=None, postgres_password="test-secret", postgres_schema="test")
    if config_path is not None:
        settings.alembic_config_path = config_path
    repository = HealthRepository(settings, AsyncMock())
    cursor = AsyncMock()
    cursor.fetchall.return_value = rows
    cursor.__aenter__.return_value = cursor
    connection = AsyncMock()
    connection.cursor = lambda: cursor
    connection.__aenter__.return_value = connection
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr(
        "genealogy_api.repositories.health.psycopg.AsyncConnection.connect", connect
    )
    return settings, repository, cursor, connect


@pytest.mark.parametrize("applied", ["head", "old", "empty", "unknown", "extra"])
def test_readiness_uses_all_deployed_heads(monkeypatch, applied):
    settings, repository, cursor, connect = probe(monkeypatch, [])
    heads = repository.migration_heads
    assert heads
    cursor.fetchall.return_value = {
        "head": [(head,) for head in heads],
        "old": [("0005_c015",)],
        "empty": [],
        "unknown": [("future-or-foreign-revision",)],
        "extra": [(head,) for head in heads] + [("0005_c015",)],
    }[applied]

    async def healthy():
        pass

    with TestClient(
        create_app(settings, {"postgres": repository.postgres, "redis": healthy})
    ) as client:
        response = client.get("/health/ready")
        assert response.status_code == (200 if applied == "head" else 503)
        assert response.json()["checks"]["postgres"] == (
            "ok" if applied == "head" else "unavailable"
        )
        assert "test-secret" not in response.text
        assert client.get("/health/live").status_code == 200
    cursor.execute.assert_awaited_once_with("SELECT version_num FROM alembic_version")
    assert "search_path=test" in connect.call_args.kwargs["options"]


def migration_graph(tmp_path):
    directory = tmp_path / "migrations"
    versions = directory / "versions"
    versions.mkdir(parents=True)
    config = tmp_path / "alembic.ini"
    config.write_text("[alembic]\nscript_location = %(here)s/migrations\n", encoding="utf-8")
    # Loading the graph must never execute Alembic's environment or migrate the DB.
    (directory / "env.py").write_text(
        'raise AssertionError("env.py must not run")', encoding="utf-8"
    )
    (versions / "first.py").write_text(
        "revision = 'first'\ndown_revision = None\n", encoding="utf-8"
    )
    return config, versions


def test_new_migration_is_discovered_without_code_changes(monkeypatch, tmp_path):
    config, versions = migration_graph(tmp_path)
    _, repository, _, _ = probe(monkeypatch, [("first",)], config)
    asyncio.run(repository.postgres())
    (versions / "next.py").write_text(
        "revision = 'next'\ndown_revision = 'first'\n", encoding="utf-8"
    )
    # A deployed image is immutable; a fresh process/repository reads its own new graph.
    _, repository, cursor, _ = probe(monkeypatch, [("first",)], config)
    with pytest.raises(RuntimeError, match="revision is not ready"):
        asyncio.run(repository.postgres())
    cursor.fetchall.return_value = [("next",)]
    asyncio.run(repository.postgres())


def test_branched_graph_requires_every_head(monkeypatch, tmp_path):
    config, versions = migration_graph(tmp_path)
    for name in ("left", "right"):
        (versions / f"{name}.py").write_text(
            f"revision = '{name}'\ndown_revision = 'first'\n", encoding="utf-8"
        )
    _, repository, cursor, _ = probe(monkeypatch, [("left",)], config)
    with pytest.raises(RuntimeError):
        asyncio.run(repository.postgres())
    cursor.fetchall.return_value = [("right",), ("left",)]
    asyncio.run(repository.postgres())


@pytest.mark.parametrize("missing_table", [False, True])
def test_missing_or_unreadable_version_fails_closed(monkeypatch, missing_table):
    _, repository, cursor, _ = probe(monkeypatch, [])
    if missing_table:
        cursor.execute.side_effect = RuntimeError("missing alembic_version")
    with pytest.raises(RuntimeError):
        asyncio.run(repository.postgres())


def test_missing_graph_fails_closed_without_connecting(monkeypatch, tmp_path):
    _, repository, _, connect = probe(monkeypatch, [], tmp_path / "missing.ini")
    with pytest.raises(CommandError):
        asyncio.run(repository.postgres())
    connect.assert_not_awaited()


def test_empty_graph_fails_closed_without_connecting(monkeypatch, tmp_path):
    config, versions = migration_graph(tmp_path)
    (versions / "first.py").unlink()
    _, repository, _, connect = probe(monkeypatch, [], config)
    with pytest.raises(RuntimeError, match="no heads"):
        asyncio.run(repository.postgres())
    connect.assert_not_awaited()

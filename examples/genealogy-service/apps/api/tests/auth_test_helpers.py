"""Test-only real authentication, never a runtime bypass or production password."""

import secrets

from genealogy_api.models import User
from genealogy_api.services.auth import PASSWORDS

PASSWORD = secrets.token_urlsafe(24)
HASH = PASSWORDS.hash(PASSWORD)


def provision(client, engine):
    with engine.begin() as connection:
        connection.execute(
            User.__table__.insert().values(
                id="api-researcher",
                login="api-researcher",
                password_hash=HASH,
                role="researcher",
                is_active=True,
            )
        )
    response = client.post(
        "/api/v1/auth/login", json={"login": "api-researcher", "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    client.headers["Authorization"] = "Bearer " + response.json()["access_token"]


def document_database(api, monkeypatch):
    """Real DB, fault scope only for document service; authentication is still real and healthy."""
    from contextlib import asynccontextmanager

    import genealogy_api.routes.documents as routes
    from genealogy_api.database import Database
    from genealogy_api.services.documents import DocumentService

    database = Database(api.database.engine)
    transaction = database.transaction

    @asynccontextmanager
    async def marked():
        async with transaction() as session:
            connection = await session.connection()
            connection.info["test_document_transaction"] = True
            yield session

    database.transaction = marked
    monkeypatch.setattr(
        routes,
        "service",
        lambda request: DocumentService(database, api.storage, api.app.state.settings),
    )
    return database

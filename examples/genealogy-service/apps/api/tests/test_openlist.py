from unittest.mock import AsyncMock

import pytest
from genealogy_api.models import User
from genealogy_api.services.openlist import OpenListSource, OpenListUnavailable
from sqlalchemy import update
from test_database import empty_store as empty_store
from test_database import store as store
from test_uploads import api as api

pytestmark = pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)

PATH = "/api/v1/openlist/search"
QUERY = {"name": "  Иван Петров  ", "limit": 1}


def test_disabled_and_authorization_precede_provider_call(api):
    assert api.client.post(PATH, json=QUERY).status_code == 503
    adapter = AsyncMock()
    api.app.state.openlist_provider = adapter
    authorization = api.client.headers.pop("Authorization")
    assert api.client.post(PATH, json=QUERY).status_code == 401
    api.client.headers["Authorization"] = authorization
    with api.engine.begin() as connection:
        connection.execute(update(User).values(role="viewer"))
    assert api.client.post(PATH, json=QUERY).status_code == 403
    adapter.search.assert_not_called()


def test_provider_returns_read_only_validated_source_links(api):
    sources = [
        OpenListSource(id="test-1", title="Запись 1", url="https://archive.invalid/source/1"),
        OpenListSource(id="test-2", title="Запись 2", url="https://archive.invalid/source/2"),
    ]
    adapter = AsyncMock()
    adapter.search.return_value = sources
    api.app.state.openlist_provider = adapter
    response = api.client.post(PATH, json=QUERY)
    assert response.status_code == 200, response.text
    assert response.json() == {"items": [sources[0].model_dump(mode="json")]}
    assert response.headers["cache-control"] == "private, no-store"
    query = adapter.search.call_args.args[0]
    assert query.name == "Иван Петров" and query.limit == 1
    assert api.client.post(PATH, json={"name": " ", "limit": 51}).status_code == 422
    adapter.search.assert_awaited_once()


@pytest.mark.parametrize("failure", [OpenListUnavailable("private"), TimeoutError("private")])
def test_provider_failure_is_reported_without_internal_details(api, failure):
    adapter = AsyncMock()
    adapter.search.side_effect = failure
    api.app.state.openlist_provider = adapter
    response = api.client.post(PATH, json=QUERY)
    assert response.status_code == 503
    assert response.json() == {"error": "Open List is temporarily unavailable"}


def test_provider_cannot_return_a_link_with_credentials(api):
    adapter = AsyncMock()
    adapter.search.return_value = [
        {"id": "test-1", "title": "Запись 1", "url": "https://user:secret@archive.invalid"}
    ]
    api.app.state.openlist_provider = adapter
    response = api.client.post(PATH, json=QUERY)
    assert response.status_code == 502
    assert "secret" not in response.text

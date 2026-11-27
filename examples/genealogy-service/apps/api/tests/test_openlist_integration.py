import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from genealogy_api.config import Settings
from genealogy_api.main import create_app
from genealogy_api.models import User
from genealogy_api.services import openlist
from sqlalchemy import update
from test_database import empty_store as empty_store
from test_database import store as store
from test_uploads import api as api

pytestmark = pytest.mark.parametrize("empty_store", ["sqlite"], indirect=True)

PREFIX = "/api/v1/openlist"
AGENT = "IstokiTests/0.1 (contact@example.invalid)"
SOURCE = "https://ru.openlist.wiki/Synthetic_42"
CARD = (
    "{{Формуляр|фамилия=Иванов|имя=Иван|отчество=Петрович|дата рождения=1900"
    "|место рождения=Казань|профессия=учитель}}"
)
QUERY = {
    "criteria": {
        "surname": "Иванов",
        "given_name": "Иван",
        "patronymic": "Петрович",
        "dates": [{"semantic": "birth", "date": {"value": "1900", "precision": "exact"}}],
    },
    "places": [{"semantic": "birth", "value": "Казань"}],
}


def paraminfo():
    definitions = {
        "main": {"action": ["paraminfo", "query"], "format": ["json"], "maxlag": "integer"},
        "query": {
            "prop": ["info", "revisions"],
            "list": ["search"],
            "meta": ["siteinfo"],
            "pageids": "integer",
            "titles": "string",
            "revids": "integer",
        },
        "query+siteinfo": {"prop": ["general"]},
        "query+search": {
            "search": "string",
            "offset": "integer",
            "namespace": "namespace",
            "limit": "limit",
            "prop": ["snippet"],
        },
        "query+info": {"prop": ["url"]},
        "query+revisions": {
            "prop": ["ids", "timestamp", "content", "contentmodel"],
            "limit": "limit",
        },
    }
    return {
        "paraminfo": {
            "modules": [
                {
                    "path": path,
                    "parameters": [
                        {"name": name, "type": kind, "max": 50} for name, kind in params.items()
                    ],
                }
                for path, params in definitions.items()
            ],
        }
    }


class MediaWikiStub(httpx.MockTransport):
    def __init__(self):
        super().__init__(self.reply)
        self.calls = []
        self.closed = False
        self.rate_limited = False
        self.has_more = False

    async def aclose(self):
        self.closed = True
        await super().aclose()

    def reply(self, request):
        assert request.method == "GET"
        assert request.headers["User-Agent"] == AGENT
        assert "Authorization" not in request.headers
        params = request.url.params
        self.calls.append(params)
        page = {"pageid": 42, "ns": 0, "title": "Иванов Иван Петрович", "fullurl": SOURCE}
        if params["action"] == "paraminfo":
            return httpx.Response(200, json=paraminfo())
        if params.get("meta") == "siteinfo":
            return httpx.Response(
                200, json={"query": {"general": {"generator": "MediaWiki 1.30.0"}}}
            )
        if self.rate_limited:
            return httpx.Response(429, headers={"Retry-After": "1"})
        if params.get("list") == "search":
            payload = {"query": {"search": [page]}}
            if self.has_more:
                payload["continue"] = {
                    "sroffset": int(params.get("sroffset", 0)) + 1,
                    "continue": "-||",
                }
            return httpx.Response(200, json=payload)
        if "revisions" in params.get("prop", ""):
            page["revisions"] = [
                {
                    "revid": 7,
                    "timestamp": "2026-11-01T12:00:00Z",
                    "contentmodel": "wikitext",
                    "contentformat": "text/x-wiki",
                    "*": CARD,
                }
            ]
        return httpx.Response(200, json={"query": {"pages": {"42": page}}})


@pytest.fixture
def upstream(monkeypatch, tmp_path):
    monkeypatch.setenv("RESULT_STORAGE_ROOT", str(tmp_path / "results"))
    stub = MediaWikiStub()
    factory = openlist.MediaWikiClient
    monkeypatch.setattr(openlist, "MediaWikiClient", lambda config: factory(config, transport=stub))
    monkeypatch.setenv("OPENLIST_ENABLED", "true")
    monkeypatch.setenv("OPENLIST_USER_AGENT", AGENT)
    monkeypatch.setenv("OPENLIST_REQUESTS_PER_SECOND", "10")
    monkeypatch.setenv("OPENLIST_MAX_SEARCH_CALLS", "4")
    monkeypatch.setenv("OPENLIST_MAX_RETRIES", "0")
    return stub


@pytest.fixture
def enabled_api(upstream, api):
    return api


def test_advanced_search_returns_ranked_candidates_and_sources(enabled_api, upstream):
    assert not upstream.calls
    response = enabled_api.client.post(f"{PREFIX}/search/advanced", json=QUERY)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "complete" and result["errors"] == [], result["limitations"]
    (candidate,) = result["items"]
    assert candidate["relevance"]["score"] > 0
    relevance = candidate["relevance"]
    assert any(factor["criterion"] == "places[0]:birth" for factor in relevance["positives"])
    assert any(factor["criterion"] == "dates[0]:birth" for factor in relevance["uncertain"])
    assert candidate["identity_status"] == "unassessed"
    assert candidate["extraction"]["record"]["source"]["url"] == SOURCE


def test_get_historical_card_at_requested_revision(enabled_api, upstream):
    response = enabled_api.client.post(f"{PREFIX}/records", json={"page_id": 42, "revision_id": 7})
    assert response.status_code == 200, response.text
    card = response.json()
    assert card["classification"] == "person"
    assert card["record"]["revision_id"] == 7
    assert card["record"]["source"]["url"] == SOURCE
    assert card["record"]["assertions"]
    assert upstream.calls[-1]["revids"] == "7"


def test_rate_limit_returns_failed_search(enabled_api, upstream):
    upstream.rate_limited = True
    response = enabled_api.client.post(f"{PREFIX}/search/advanced", json=QUERY)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "failed" and result["truncated"] and not result["items"]
    assert result["errors"][0]["error"]["code"] == "rate_limited"
    assert result["errors"][0]["error"]["retryable"]
    assert result["errors"][0]["error"]["retry_after_seconds"] == 1
    assert result["limitations"]


def test_call_budget_returns_partial_search(enabled_api, upstream):
    upstream.has_more = True
    response = enabled_api.client.post(f"{PREFIX}/search/advanced", json=QUERY)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "partial" and result["truncated"] and result["items"], result
    assert result["search_calls"] == enabled_api.settings.openlist_max_search_calls
    assert result["limitations"]


def test_legacy_search_still_returns_links_with_managed_client(enabled_api):
    response = enabled_api.client.post(f"{PREFIX}/search", json={"name": "Иванов", "limit": 1})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "items": [{"id": "openlist:ru:42", "title": "Иванов Иван Петрович", "url": SOURCE}]
    }


def test_advanced_routes_require_researcher(enabled_api, upstream):
    with enabled_api.engine.begin() as connection:
        connection.execute(update(User).values(role="viewer"))
    assert enabled_api.client.post(f"{PREFIX}/search/advanced", json=QUERY).status_code == 403
    assert enabled_api.client.post(f"{PREFIX}/records", json={"page_id": 42}).status_code == 403
    assert not upstream.calls


def test_lifespan_closes_http_transport_and_keeps_startup_offline(upstream, empty_store, tmp_path):
    settings = Settings(
        _env_file=None, postgres_password="test", file_storage_root=tmp_path / "originals"
    )
    app = create_app(settings, database=AsyncMock())
    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}):
        paths = app.openapi()["paths"]
        assert f"{PREFIX}/search/advanced" in paths and f"{PREFIX}/records" in paths
        assert not upstream.calls and not upstream.closed
    assert upstream.closed

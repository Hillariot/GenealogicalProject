"""API access/limits and reuse of the existing verified prefix search."""

import asyncio
from types import SimpleNamespace

import pytest
from genealogy_api.schemas.archive_search import WordSearchRequest
from genealogy_api.services.archive_search import ArchiveSearchService
from genealogy_search.fulltext import FullTextResult, prepare_text, verified_matches
from genealogy_search.models import SearchQuery
from pydantic import ValidationError
from test_database import empty_store as empty_store
from test_database import store as store
from test_uploads import api as api

PATH = "/api/v1/archive-search/words"


def test_prefix_http_auth_validation_and_unavailable_database(api):
    token = api.client.headers.pop("Authorization")
    assert api.client.post(PATH, json={"text": "Петр"}).status_code == 401
    api.client.headers["Authorization"] = token
    for body in (
        {"text": "Пе"},
        {"text": '"Петров"'},
        {"text": "Петр", "limit": 51},
        {"text": "Петр", "document_id": "../private"},
        {"text": "Петр", "reviewer_id": "forged"},
    ):
        assert api.client.post(PATH, json=body).status_code == 422
    assert (
        api.client.post(
            PATH, content=b" " * 65537, headers={"Content-Type": "application/json"}
        ).status_code
        == 413
    )
    response = api.client.post(PATH, json={"text": "Петр"})
    assert response.status_code == (200 if api.engine.dialect.name == "postgresql" else 503)


def test_prefix_reuses_engine_and_preserves_filters(monkeypatch):
    import genealogy_api.services.archive_search as module

    seen = []
    expected = FullTextResult(items=(), next_cursor=None, examined_pages=0, candidate_budget=100)

    class Engine:
        async def search(self, query, **kwargs):
            seen.append((query, kwargs))
            return expected

    monkeypatch.setattr(module, "backend_fulltext_search", lambda results: Engine())
    service = object.__new__(ArchiveSearchService)
    service.results = SimpleNamespace()
    body = WordSearchRequest(text="Петр", document_id="doc-1", include_stale=True, limit=10)
    assert asyncio.run(service.words(body)) == expected
    query, options = seen[0]
    assert query.text == "Петр" and query.document_id == "doc-1" and query.include_stale
    assert options == {"prefix": True, "cursor": None}


def test_existing_prefix_matches_incomplete_historical_names_without_rewriting_quotes():
    prepared = prepare_text(SearchQuery(text="Петр"), prefix=True)
    text = "Иван Петровъ и Петрович"
    matches = verified_matches(text, prepared)
    assert matches
    # The existing engine returns exact Unicode intervals in the original text.
    assert all(text[start:end].startswith("Петр") for start, end in matches)
    with pytest.raises(ValidationError):
        WordSearchRequest(text="Пе")

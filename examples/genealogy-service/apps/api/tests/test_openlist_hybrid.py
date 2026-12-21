import asyncio
import hashlib
import os
from datetime import UTC, datetime
from io import BytesIO
from urllib.parse import urlsplit
from uuid import uuid4
from xml.sax.saxutils import escape

import psycopg
import pytest
from genealogy_api.config import Settings
from genealogy_api.models import Document, OpenListImport, User
from genealogy_api.services import openlist
from genealogy_openlist.local_index import LocalIndex
from genealogy_openlist.models import OpenListRecordRequest, OpenListSnapshot
from psycopg import sql
from sqlalchemy import update
from test_database import empty_store as empty_store
from test_database import store as store
from test_openlist_imports import approve, preview, select_fields
from test_openlist_integration import CARD, QUERY
from test_openlist_integration import upstream as upstream
from test_openlist_reviews import comparison as comparison
from test_uploads import api as api
from test_uploads import count

pytestmark = pytest.mark.parametrize("empty_store", ["postgres"], indirect=True)
PREFIX = "/api/v1/openlist"


@pytest.fixture
def snapshot(upstream, monkeypatch, empty_store):
    dsn = os.getenv("GENEALOGY_TEST_POSTGRES_URL", "").replace("postgresql+psycopg:", "postgresql:")
    if not dsn:
        pytest.skip("Explicit local PostgreSQL test database is required")
    url = urlsplit(dsn)
    if url.hostname not in {"127.0.0.1", "localhost"} or not url.path.endswith("_test"):
        pytest.fail("Use a disposable loopback test database")
    schema = "openlist_test_" + uuid4().hex
    index = LocalIndex(dsn, schema)
    index.initialize()
    monkeypatch.setenv("OPENLIST_SOURCE_MODE", "hybrid")
    monkeypatch.setenv("OPENLIST_LOCAL_DSN", dsn)
    monkeypatch.setenv("OPENLIST_LOCAL_SCHEMA", schema)

    def install(identifier, rid, content):
        body = (
            "<mediawiki><page><title>Иванов Иван Петрович</title><ns>0</ns><id>42</id>"
            f"<revision><id>{rid}</id><timestamp>2023-03-01T00:00:00Z</timestamp>"
            f"<text>{escape(content)}</text></revision></page></mediawiki>"
        ).encode()
        index.ingest(
            BytesIO(body),
            OpenListSnapshot(
                snapshot_id=identifier,
                captured_at=datetime(2023, 3, 1, tzinfo=UTC),
                archive_sha256=hashlib.sha256(body).hexdigest(),
                declared_license="CC BY-SA 4.0 (synthetic label)",
            ),
        )

    try:
        install("archive-one", 6, CARD.replace("1900", "1899"))
        install("archive-two", 8, CARD.replace("1900", "1901"))
        index.activate("archive-one")
        yield index
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def enabled_api(snapshot, api):
    return api


def test_hybrid_search_verifies_live_explicitly_and_imports_exact_archived_revision(
    comparison, upstream, snapshot
):
    app, payload = comparison
    search = app.client.post(f"{PREFIX}/search/advanced", json=QUERY)
    assert search.status_code == 200, search.text
    (candidate,) = search.json()["items"]
    record = candidate["extraction"]["record"]
    assert record["revision_id"] == 6 and candidate["relevance"]["score"] > 0
    assert record["provenance_details"]["snapshot"]["snapshot_id"] == "archive-one"
    assert not upstream.calls
    pinned = {"page_id": 42, "revision_id": 6, "snapshot_id": "archive-one"}
    assert (
        app.client.post(f"{PREFIX}/records", json=pinned).json()["record"]["content_sha256"]
        == record["content_sha256"]
    )
    assert not upstream.calls
    live = app.client.post(f"{PREFIX}/records", json={"page_id": 42}).json()["record"]
    assert live["revision_id"] == 7 and live["provenance_details"]["mode"] == "live"
    assert not any(params.get("list") == "search" for params in upstream.calls)

    upstream.rate_limited = True
    fallback = app.client.post(f"{PREFIX}/records", json={"page_id": 42}).json()["record"]
    assert fallback["revision_id"] == 6 and fallback["provenance_details"]["mode"] == "snapshot"
    assert any("could not be verified" in limitation for limitation in fallback["limitations"])
    calls = len(upstream.calls)
    missing_hash = app.client.post(
        f"{PREFIX}/decisions",
        json={**payload, "revision_id": 6, "snapshot_id": "archive-one"},
    )
    assert missing_hash.status_code == 422
    review = approve(
        app,
        payload,
        revision_id=6,
        snapshot_id="archive-one",
        content_sha256=record["content_sha256"],
    )
    assert review["snapshot_id"] == "archive-one"
    snapshot.activate("archive-two")
    plan = preview(app, review)
    assert plan["provenance"]["revision_id"] == 6
    body = select_fields(review, plan, "birth_date")
    confirmed = app.client.post(f"{PREFIX}/imports/confirm", json=body)
    assert confirmed.status_code == 200, confirmed.text
    receipt = confirmed.json()
    assert receipt["imported"][0]["assertion"]["value"]["value"] == "1899"
    assert receipt["provenance"]["provenance_details"]["snapshot"]["snapshot_id"] == "archive-one"
    assert app.client.post(f"{PREFIX}/imports/confirm", json=body).json() == receipt
    assert count(app, OpenListImport) == 1 and count(app, Document) == 2
    assert len(upstream.calls) == calls
    with app.engine.begin() as conn:
        conn.execute(update(User).values(role="viewer"))
    assert app.client.post(f"{PREFIX}/records", json=pinned).status_code == 403


def test_live_review_cannot_silently_import_an_archived_fallback(comparison, upstream):
    app, payload = comparison
    approved = approve(app, payload)
    assert approved["snapshot_id"] is None
    upstream.rate_limited = True
    response = app.client.post(f"{PREFIX}/imports/preview", json={"review_id": approved["id"]})
    assert response.status_code == 503
    assert count(app, OpenListImport) == 0 and count(app, Document) == 1


def test_local_mode_needs_no_upstream_client(snapshot, monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("A local-only configuration must not instantiate a MediaWiki client")

    monkeypatch.setattr(openlist, "MediaWikiClient", forbidden)
    monkeypatch.setenv("OPENLIST_SOURCE_MODE", "local")
    monkeypatch.delenv("OPENLIST_USER_AGENT")
    settings = Settings(_env_file=None, postgres_password="test")

    async def work():
        async with openlist.configure_openlist(settings) as (provider, adapter):
            sources = await provider.search(openlist.OpenListQuery(name="Иванов Иван"))
            assert len(sources) == 1
            card = await adapter.get_record(OpenListRecordRequest(page_id=42))
            assert (
                card.record.revision_id == 6 and card.record.provenance_details.mode == "snapshot"
            )

    asyncio.run(work())

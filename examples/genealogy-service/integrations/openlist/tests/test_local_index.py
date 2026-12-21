import asyncio
import hashlib
import os
import tracemalloc
from datetime import UTC, datetime
from io import BytesIO
from threading import Event
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4
from xml.sax.saxutils import escape

import pytest
from genealogy_openlist.adapter import OpenListBackendAdapter
from genealogy_openlist.contracts import OpenListAdapterError
from genealogy_openlist.local_xml import revisions
from genealogy_openlist.models import OpenListRecordRequest, OpenListSearchRequest, OpenListSnapshot
from genealogy_openlist.person_models import PersonSearchRequest
from genealogy_search.models import SearchQuery


def dump(count=3, *, later=False):
    pages = []
    for pid in range(1, count + 1):
        body = "{{Формуляр|фамилия=Ивановъ|имя=Иванъ|отчество=Петрович|варианты имени=Иоанн Петров|дата рождения=1900|место рождения=Тверь}}"
        title = f"Иванов Иван Петрович ({pid})"
        versions = [(pid * 10, body)]
        if later and pid == 1:
            versions.append((pid * 10 + 1, body.replace("Тверь", "Казань")))
        history = "".join(
            f"<revision><id>{rid}</id><timestamp>2023-03-01T00:00:00Z</timestamp>"
            f"<contributor><username>Fixture editor</username></contributor>"
            f"<model>wikitext</model><format>text/x-wiki</format><text>{escape(text)}</text>"
            "</revision>"
            for rid, text in versions
        )
        pages.append(f"<page><title>{title}</title><ns>0</ns><id>{pid}</id>{history}</page>")
    return (
        "<mediawiki xmlns='http://www.mediawiki.org/xml/export-0.10/'>"
        + "".join(pages)
        + "</mediawiki>"
    ).encode()


def manifest(identifier, body):
    return OpenListSnapshot(
        snapshot_id=identifier,
        captured_at=datetime(2023, 3, 1, tzinfo=UTC),
        archive_sha256=hashlib.sha256(body).hexdigest(),
        declared_license="CC BY-SA 4.0 (synthetic label)",
        declared_license_url="https://creativecommons.org/licenses/by-sa/4.0/",
    )


def test_xml_stream_preserves_revision_content_and_rejects_dtd():
    body = dump(later=True)
    digest = hashlib.sha256()
    parsed = [row for row in revisions(BytesIO(body), digest) if row is not None]
    assert digest.hexdigest() == hashlib.sha256(body).hexdigest()
    assert len(parsed) == 4 and parsed[0].revision_id == 10 and parsed[1].revision_id == 11
    assert "Казань" in parsed[1].content
    assert parsed[1].editor == "Fixture editor"
    with pytest.raises(ValueError, match="DTD"):
        list(
            revisions(
                BytesIO(
                    b'<!DOCTYPE mediawiki [<!ENTITY x SYSTEM "file:///test">]><mediawiki>&x;</mediawiki>'
                ),
                hashlib.sha256(),
            )
        )


def test_cancelled_local_read_cannot_return_a_completed_search(monkeypatch):
    pytest.importorskip("psycopg")
    from genealogy_openlist.local_index import LocalIndex, LocalOpenListAdapter

    started, release = Event(), Event()
    adapter = LocalOpenListAdapter(LocalIndex("unused"))

    def blocked(_request):
        started.set()
        assert release.wait(5)
        return "unexpected success"

    monkeypatch.setattr(adapter, "_search", blocked)

    async def work():
        task = asyncio.create_task(
            adapter.search(OpenListSearchRequest(criteria=SearchQuery(text="Иванов")))
        )
        try:
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()

    asyncio.run(work())


@pytest.fixture
def index():
    raw = os.getenv("GENEALOGY_TEST_POSTGRES_URL", "").replace("postgresql+psycopg:", "postgresql:")
    if not raw:
        pytest.skip("Explicit local PostgreSQL test database is required")
    url = urlsplit(raw)
    if url.hostname not in {"127.0.0.1", "localhost"} or not url.path.endswith("_test"):
        pytest.fail("Use a disposable loopback test database")
    psycopg = pytest.importorskip("psycopg")
    from genealogy_openlist.local_index import LocalIndex
    from psycopg import sql

    schema = "openlist_test_" + uuid4().hex
    store = LocalIndex(raw, schema)
    store.initialize()
    try:
        yield store
    finally:
        with psycopg.connect(raw) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def offline():
    # libpq uses only the explicitly configured loopback test database.
    # A real event loop is needed for asyncio.to_thread completion callbacks.
    yield


def test_index_pagination_exact_revision_atomic_switch_and_rollback(index):
    from genealogy_openlist.local_index import LocalOpenListAdapter

    first, second = dump(), dump(later=True)
    assert index.ingest(BytesIO(first), manifest("one", first)) == {
        "pages": 3,
        "revisions": 3,
        "persons": 3,
    }
    index.ingest(BytesIO(second), manifest("two", second))
    index.activate("one")
    adapter = LocalOpenListAdapter(index)
    request = OpenListSearchRequest(criteria=SearchQuery(text="Иванов Иван Тверь 1900", limit=2))

    async def work():
        initial = await adapter.search(request)
        assert len(initial.items) == 2 and initial.next_cursor
        assert all(hit.snapshot_id == "one" for hit in initial.items)
        following = await adapter.search(request.model_copy(update={"cursor": initial.next_cursor}))
        assert len(following.items) == 1
        assert {hit.source.page_id for hit in initial.items + following.items} == {1, 2, 3}
        card = await adapter.get_record(OpenListRecordRequest(title="Иванов_Иван_Петрович_(1)"))
        assert card.revision_id == 10
        assert card.provenance_details.license_status == "unverified_snapshot"
        assert card.provenance_details.snapshot.snapshot_id == "one"
        alternative = await adapter.search(
            OpenListSearchRequest(criteria=SearchQuery(text="Иоанн Петров", limit=3))
        )
        assert len(alternative.items) == 3
        index.activate("two")
        with pytest.raises(OpenListAdapterError, match="snapshot or search changed"):
            await adapter.search(request.model_copy(update={"cursor": initial.next_cursor}))
        current = await adapter.get_record(OpenListRecordRequest(page_id=1))
        assert current.revision_id == 11 and "Казань" in current.content
        archived = await adapter.get_record(
            OpenListRecordRequest(page_id=1, revision_id=10, snapshot_id="one")
        )
        assert (
            archived.content == card.content
            and archived.provenance_details.snapshot.snapshot_id == "one"
        )
        backend = OpenListBackendAdapter(adapter)
        found = await backend.search(
            PersonSearchRequest(criteria=SearchQuery(text="Иванов Иван", place="Казань", limit=3))
        )
        assert len(found.items) == 3
        assert len({candidate.source.page_id for candidate in found.items}) == 3
        assert found.items[0].source.page_id == 1
        index.activate("one")
        assert (await adapter.get_record(OpenListRecordRequest(page_id=1))).revision_id == 10

    asyncio.run(work())
    with pytest.raises(ValueError, match="checksum"):
        index.ingest(BytesIO(first), manifest("corrupt", second))
    with pytest.raises(ValueError, match="not installed"):
        index.activate("corrupt")
    with index.connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM snapshots").fetchone()["n"] == 2
        fields = conn.execute("SELECT names,dates,places FROM cards LIMIT 1").fetchone()
        assert (
            fields["names"]["surname"]
            and fields["dates"]["birth_date"]
            and fields["places"]["birth_place"]
        )


def test_synthetic_index_measurements(index):
    from genealogy_openlist.local_index import LocalOpenListAdapter

    body = dump(300)
    tracemalloc.start()
    began = perf_counter()
    try:
        counts = index.ingest(BytesIO(body), manifest("benchmark", body))
        build = perf_counter() - began
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    index.activate("benchmark")
    with index.connection() as conn:
        storage = conn.execute(
            "SELECT SUM(pg_total_relation_size(oid)) AS bytes FROM pg_class WHERE relnamespace = %s::regnamespace AND relkind='r'",
            (index.schema,),
        ).fetchone()["bytes"]
    adapter = LocalOpenListAdapter(index)
    request = OpenListSearchRequest(criteria=SearchQuery(text="Иванов Иван 1900", limit=10))

    async def measure():
        began = perf_counter()
        result = await adapter.search(request)
        assert len(result.items) == 10
        return perf_counter() - began

    elapsed = asyncio.run(measure())
    assert counts["persons"] == 300 and storage > 0
    print(
        f"LOCAL_INDEX pages=300 xml_bytes={len(body)} db_bytes={storage} build_seconds={build:.3f} search_seconds={elapsed:.3f} python_peak_bytes={peak}"
    )

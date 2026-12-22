"""Real local filesystem + SQLite and explicitly opt-in real PostgreSQL."""

import asyncio
import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.file_storage import FileMetadata, LocalFileStorage
from genealogy_api.main import create_app
from genealogy_api.models import ArchiveReference, Document, DocumentPage, ProcessingJob, StoredFile
from genealogy_api.routes.documents import OriginalResponse
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.documents import OpenedOriginal
from PIL import Image
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from starlette.requests import ClientDisconnect
from test_database import empty_store as empty_store
from test_database import store as store


def image_bytes(format="PNG", size=(8, 8)):
    out = BytesIO()
    Image.new("RGB", size, (34, 67, 89)).save(out, format=format)
    return out.getvalue()


@pytest.fixture
def api(store, tmp_path):
    engine, args = store
    driver = "sqlite+aiosqlite" if engine.dialect.name == "sqlite" else "postgresql+psycopg"
    database = Database(
        create_async_engine(
            engine.url.set(drivername=driver),
            connect_args=args,
            poolclass=NullPool,
            hide_parameters=True,
        )
    )
    if engine.dialect.name == "sqlite":
        event.listen(
            database.engine.sync_engine,
            "connect",
            lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"),
        )
    settings = Settings(
        _env_file=None,
        auto_relationship_inference=False,  # Legacy opt-out scenarios; EXT-06 tests enable the default.
        postgres_password="test",
        file_storage_root=tmp_path / "originals",
        max_upload_bytes=8192,
        max_image_pixels=4096,
        max_image_dimension=64,
    )

    async def healthy():
        pass

    app = create_app(settings, {"postgres": healthy, "redis": healthy}, database=database)
    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        from auth_test_helpers import provision

        provision(client, engine)
        yield SimpleNamespace(
            client=client,
            app=app,
            database=database,
            engine=engine,
            args=args,
            settings=settings,
            storage=app.state.file_storage,
            root=settings.file_storage_root,
        )


def upload(
    api, *, format="PNG", content=None, fields=None, url="/api/v1/documents", filename="scan.png"
):
    data = {"kind": "metric_book", "title": "Source " + chr(0x462)} if fields is None else fields
    return api.client.post(
        url,
        data=data,
        files={
            "file": (
                filename,
                image_bytes(format) if content is None else content,
                "application/octet-stream",
            )
        },
    )


def objects(api):
    return [p for p in api.root.glob("*") if p.is_file()]


def count(api, model):
    with api.engine.connect() as connection:
        return connection.scalar(select(func.count()).select_from(model))


def assert_empty(api):
    assert not objects(api)
    assert not list((api.root / ".staging").glob("*"))
    assert not list((api.root / ".pending").glob("*"))
    for model in [Document, DocumentPage, StoredFile, ArchiveReference, ProcessingJob]:
        assert count(api, model) == 0


@pytest.mark.parametrize(
    "format,mime", [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("TIFF", "image/tiff")]
)
def test_original_and_metadata_round_trip(api, format, mime):
    payload = image_bytes(format)
    fields = {
        "kind": "metric_book",
        "title": "Historical " + chr(0x462),
        "repository": "Archive",
        "fond": "123-A",
        "inventory": "2",
        "archive_file": "45 / verso",
        "archive_sheet": "2-ob.",
        "scan_number": "scan-A",
        "source_description": "Handwritten source",
    }
    result = upload(
        api,
        content=payload,
        fields=fields,
        filename="../../unsafe-name." + {"PNG": "png", "JPEG": "jpg", "TIFF": "tiff"}[format],
    )
    assert result.status_code == 201, result.text
    doc = result.json()
    assert doc["title"] == fields["title"]
    assert doc["archive_reference"]["file"] == "45 / verso"
    assert doc["archive_reference"]["sheets"] == "2-ob."
    page = doc["pages"][0]
    assert page["scan_number"] == "scan-A"
    original = page["original_file"]
    assert original["mime_type"] == mime and original["size_bytes"] == len(payload)
    assert original["sha256"] == hashlib.sha256(payload).hexdigest()
    assert "storage_key" not in result.text
    response = api.client.get(page["image_url"])
    assert response.status_code == 200 and response.content == payload
    assert response.headers["content-type"] == mime
    assert response.headers["etag"] == '"' + original["sha256"] + '"'
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "unsafe" not in response.headers["content-disposition"]
    assert api.client.get(f"/api/v1/documents/{doc['id']}").json() == doc
    assert api.client.get(f"/api/v1/documents/{doc['id']}/pages").json() == doc["pages"]
    assert len(objects(api)) == 1 and objects(api)[0].read_bytes() == payload
    assert count(api, ProcessingJob) == 0
    assert not list((api.root / ".pending").glob("*"))
    assert not list((api.root / ".staging").glob("*"))
    # A fresh adapter sees the retained file (real FS persistence, not a Docker claim).
    fresh = LocalFileStorage(api.root, max_bytes=8192, max_pixels=4096, max_dimension=64)
    meta = FileMetadata(objects(api)[0].name, len(payload), mime, original["sha256"])
    with fresh.open(meta) as handle:
        assert handle.read() == payload


def test_pages_pagination_filters_and_missing_resources(api):
    doc = upload(api).json()
    added = upload(
        api,
        url=f"/api/v1/documents/{doc['id']}/pages",
        fields={"page_number": "2", "archive_sheet": "sheet-II", "scan_number": "manual-2"},
    )
    assert added.status_code == 201, added.text
    assert added.json()["page_number"] == 2
    duplicate = upload(api, url=f"/api/v1/documents/{doc['id']}/pages", fields={"page_number": "2"})
    assert duplicate.status_code == 409
    assert len(objects(api)) == 2 and count(api, StoredFile) == 2
    other = upload(api, fields={"kind": "newspaper", "description": "Only description"}).json()
    assert other["title"] == "Only description"
    listing = api.client.get("/api/v1/documents?limit=1&offset=0").json()
    assert listing["total"] == 2 and len(listing["items"]) == 1
    assert (
        api.client.get("/api/v1/documents?kind=newspaper").json()["items"][0]["id"] == other["id"]
    )
    assert api.client.get("/api/v1/documents?offset=100").json()["items"] == []
    for query in ["limit=0", "limit=101", "offset=-1", "kind=unknown"]:
        assert api.client.get("/api/v1/documents?" + query).status_code == 422
    pages = api.client.get(f"/api/v1/documents/{doc['id']}/pages").json()
    assert [p["page_number"] for p in pages] == [1, 2]
    for path in [
        "/api/v1/documents/missing",
        "/api/v1/documents/missing/pages",
        f"/api/v1/documents/{doc['id']}/pages/missing/image",
        f"/api/v1/documents/{other['id']}/pages/{pages[0]['id']}/image",
    ]:
        assert api.client.get(path).status_code == 404
    missing = upload(api, url="/api/v1/documents/missing/pages", fields={"page_number": "1"})
    assert missing.status_code == 404
    assert len(objects(api)) == 3
    assert not list((api.root / ".staging").glob("*"))


def test_catalogue_batches_archive_and_latest_visible_status(api):
    from datetime import UTC, datetime, timedelta

    from genealogy_api.models import User

    now = datetime.now(UTC)
    with api.engine.begin() as conn:
        conn.execute(User.__table__.insert().values(id="catalogue-other", login="catalogue-other"))
        for i in range(60):
            identifier = f"catalogue-{i:03}"
            conn.execute(
                Document.__table__.insert().values(id=identifier, title=identifier, kind="other")
            )
            conn.execute(
                ArchiveReference.__table__.insert().values(document_id=identifier, fond=str(i))
            )
            conn.execute(
                ProcessingJob.__table__.insert().values(
                    document_id=identifier,
                    kind="integration",
                    status="queued",
                    stage="pending",
                    created_at=now - timedelta(seconds=5),
                )
            )
        conn.execute(
            ProcessingJob.__table__.insert().values(
                document_id="catalogue-000",
                kind="integration",
                status="completed",
                stage="handler_completed",
                created_at=now,
                started_at=now,
                finished_at=now,
            )
        )
        conn.execute(
            Document.__table__.insert().values(
                id="catalogue-private",
                title="Private",
                kind="other",
                visibility="private",
                owner_id="catalogue-other",
            )
        )
        conn.execute(
            ProcessingJob.__table__.insert().values(
                document_id="catalogue-private", kind="integration"
            )
        )
    sql_calls = []

    def observe(*_args):
        sql_calls.append(1)

    engine = api.database.engine.sync_engine
    event.listen(engine, "before_cursor_execute", observe)
    try:
        counts = []
        for limit in (10, 20, 50):
            sql_calls.clear()
            response = api.client.get(f"/api/v1/documents?limit={limit}")
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["total"] == 60 and len(data["items"]) == limit
            assert all(
                row["archive_reference"] and row["latest_job"]["status"] == "queued"
                for row in data["items"]
            )
            assert all("attempts" not in row["latest_job"] for row in data["items"])
            counts.append(len(sql_calls))
        assert len(set(counts)) == 1, counts
    finally:
        event.remove(engine, "before_cursor_execute", observe)


@pytest.mark.parametrize(
    "bad,status",
    [
        (b"", 415),
        (b"not an image", 415),
        (b"\x89PNG\r\n\x1a\ninvalid", 422),
        (image_bytes("GIF"), 415),
        (image_bytes("JPEG")[:200], 422),
        (b"x" * 9000, 413),
    ],
)
def test_invalid_uploads_leave_no_files_or_rows(api, bad, status):
    result = upload(api, content=bad)
    assert result.status_code == status, result.text
    assert_empty(api)


def test_image_dimensions_and_multiframe_rejected(api):
    for payload in [image_bytes(size=(65, 1)), image_bytes(size=(64, 65))]:
        assert upload(api, content=payload).status_code == 413
    out = BytesIO()
    Image.new("RGB", (3, 3)).save(
        out, format="TIFF", save_all=True, append_images=[Image.new("RGB", (3, 3))]
    )
    assert upload(api, content=out.getvalue()).status_code == 415
    assert_empty(api)


def test_invalid_metadata_and_multipart(api):
    for fields in [
        {"kind": "invented", "title": "x"},
        {"kind": "newspaper"},
        {"kind": "newspaper", "title": "x", "page_number": "0"},
        {"kind": "newspaper", "title": "x", "unknown": "extra"},
    ]:
        assert upload(api, fields=fields).status_code == 422
    assert api.client.post("/api/v1/documents", json={}).status_code == 415
    assert (
        api.client.post(
            "/api/v1/documents",
            headers={"Content-Type": "multipart/form-data"},
            content=b"no boundary",
        ).status_code
        == 400
    )
    fields = [
        ("kind", (None, "newspaper")),
        ("kind", (None, "metric_book")),
        ("title", (None, "x")),
        ("file", ("scan.png", image_bytes(), "image/png")),
    ]
    assert api.client.post("/api/v1/documents", files=fields).status_code == 422
    assert_empty(api)


def test_request_limit_counts_real_stream_bytes(api):
    header = b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="x"\r\nContent-Type: image/png\r\n\r\n'
    chunks = iter([header, b"x" * 100000, b"\r\n--boundary--\r\n"])
    result = api.client.post(
        "/api/v1/documents",
        content=chunks,
        headers={"Content-Type": "multipart/form-data; boundary=boundary", "Content-Length": "0"},
    )
    assert result.status_code == 413, result.text
    assert_empty(api)


@pytest.mark.parametrize("fault", ["write", "publish", "commit"])
def test_storage_and_commit_failure_compensation(api, monkeypatch, fault):
    from auth_test_helpers import document_database

    document_database(api, monkeypatch)
    if fault == "write":

        def fail_sync(*args):
            raise OSError("injected disk failure")

        monkeypatch.setattr("genealogy_api.file_storage.os.fsync", fail_sync)
    elif fault == "publish":
        original_link = __import__("os").link

        def fail_link(source, target, *args, **kwargs):
            if Path(target).parent == api.root:
                raise OSError("injected publication failure")
            return original_link(source, target, *args, **kwargs)

        monkeypatch.setattr("genealogy_api.file_storage.os.link", fail_link)
    else:
        failed = False

        def fail_commit(connection):
            nonlocal failed
            if not failed and connection.info.get("test_document_transaction"):
                failed = True
                raise RuntimeError("injected commit failure")

        event.listen(api.database.engine.sync_engine, "commit", fail_commit)
    result = upload(api)
    assert result.status_code == (500 if fault == "commit" else 503), result.text
    assert_empty(api)


def test_lost_commit_acknowledgement_keeps_committed_original(api, monkeypatch):
    from auth_test_helpers import document_database

    domain_database = document_database(api, monkeypatch)
    original_transaction = domain_database.transaction
    failed = False

    @asynccontextmanager
    async def uncertain():
        nonlocal failed
        async with original_transaction() as session:
            yield session
        if not failed:
            failed = True
            raise RuntimeError("simulated lost commit acknowledgement")

    monkeypatch.setattr(domain_database, "transaction", uncertain)
    assert upload(api).status_code == 500
    assert count(api, Document) == 1 and len(objects(api)) == 1
    assert len(list((api.root / ".pending").glob("*.json"))) == 1
    doc = api.client.get("/api/v1/documents").json()["items"][0]
    page = api.client.get(f"/api/v1/documents/{doc['id']}/pages").json()[0]
    assert api.client.get(page["image_url"]).content == image_bytes()


def test_integrity_missing_object_and_untrusted_key(api):
    doc = upload(api).json()
    url = doc["pages"][0]["image_url"]
    path = objects(api)[0]
    payload = path.read_bytes()
    path.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
    assert api.client.get(url).status_code == 503
    path.unlink()
    assert api.client.get(url).status_code == 503
    with api.engine.begin() as connection:
        connection.execute(StoredFile.__table__.update().values(storage_key="../../private.txt"))
    result = api.client.get(url)
    assert result.status_code == 503 and "private.txt" not in result.text


def test_image_stream_is_closed_and_openapi_is_typed(api, monkeypatch):
    doc = upload(api).json()
    handles = []
    original = api.storage.open

    def capture(*args, **kwargs):
        stream = original(*args, **kwargs)
        handles.append(stream)
        return stream

    monkeypatch.setattr(api.storage, "open", capture)
    assert api.client.get(doc["pages"][0]["image_url"]).status_code == 200
    assert handles and all(h.closed for h in handles)
    schema = api.app.openapi()
    multipart = schema["paths"]["/api/v1/documents"]["post"]["requestBody"]["content"][
        "multipart/form-data"
    ]["schema"]
    assert multipart["properties"]["file"]["format"] == "binary"
    assert "DocumentRead" in schema["components"]["schemas"]
    cors = api.client.options(
        "/api/v1/documents",
        headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST"},
    )
    assert cors.status_code == 200


def test_concurrent_page_numbers_postgresql(api):
    if api.engine.dialect.name != "postgresql":
        pytest.skip("Concurrent row locking is verified only on real PostgreSQL")
    doc = upload(api).json()

    def add():
        return upload(
            api, url=f"/api/v1/documents/{doc['id']}/pages", fields={"page_number": "2"}
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: add(), range(2))) == [201, 409]
    assert count(api, DocumentPage) == 2 and len(objects(api)) == 2
    assert not list((api.root / ".pending").glob("*"))


@pytest.mark.parametrize(
    "key",
    ["../secret", "..\\secret", "/etc/passwd", "C:\\secret", "%2e%2e", "", "a" * 31, "g" * 32],
)
def test_local_storage_rejects_untrusted_paths(tmp_path, key):
    storage = LocalFileStorage(tmp_path, max_bytes=8192, max_pixels=4096, max_dimension=64)
    with pytest.raises(ServiceError):
        storage.open(FileMetadata(key, 1, "image/png", "a" * 64))


def test_no_overwrite_existing_object(tmp_path):
    storage = LocalFileStorage(tmp_path, max_bytes=8192, max_pixels=4096, max_dimension=64)
    staged = storage.stage(BytesIO(image_bytes()))
    existing = tmp_path / staged.metadata.key
    existing.write_bytes(b"retained original")
    with pytest.raises(ServiceError):
        storage.publish(staged)
    storage.discard(staged)
    assert existing.read_bytes() == b"retained original"


def test_symlink_objects_are_rejected(tmp_path):
    root = tmp_path / "objects"
    root.mkdir()
    outside = tmp_path / "secret"
    outside.write_bytes(b"private")
    try:
        (root / ("a" * 32)).symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"OS does not grant symlink creation: {type(exc).__name__}")
    storage = LocalFileStorage(root, max_bytes=8192, max_pixels=4096, max_dimension=64)
    with pytest.raises(ServiceError):
        storage.open(FileMetadata("a" * 32, 7, "image/png", hashlib.sha256(b"private").hexdigest()))


def test_response_closes_file_on_disconnect():
    stream = BytesIO(b"original bytes")
    response = OriginalResponse(
        OpenedOriginal(FileMetadata("a" * 32, 14, "image/png", "a" * 64), stream)
    )

    async def run():
        async def send(message):
            raise OSError("client disconnected")

        async def receive():
            return {"type": "http.disconnect"}

        with pytest.raises(ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)

    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(run())
    assert stream.closed


def test_uncertain_database_retains_recoverable_intent(api, monkeypatch):
    from auth_test_helpers import document_database

    domain_database = document_database(api, monkeypatch)
    original_transaction = domain_database.transaction
    calls = 0

    @asynccontextmanager
    async def failing_database():
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("database unavailable during confirmation")
        async with original_transaction() as session:
            yield session

    def fail_commit(connection):
        if connection.info.get("test_document_transaction"):
            raise RuntimeError("commit failed before acknowledgement")

    event.listen(api.database.engine.sync_engine, "commit", fail_commit)
    monkeypatch.setattr(domain_database, "transaction", failing_database)
    assert upload(api).status_code == 500
    assert count(api, Document) == 0
    assert len(objects(api)) == 1 and len(list((api.root / ".pending").glob("*.json"))) == 1


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ"])
def test_compensation_waits_for_inflight_commit_postgresql(api, isolation):
    if api.engine.dialect.name != "postgresql":
        pytest.skip("Commit fencing requires real PostgreSQL advisory transaction locks")
    from genealogy_api.repositories.documents import DocumentRepository
    from genealogy_api.services.documents import DocumentService

    database = Database(api.database.engine.execution_options(isolation_level=isolation))
    staged = api.storage.stage(BytesIO(image_bytes()))
    api.storage.publish(staged)

    async def run():
        async with database.transaction() as session:
            await DocumentRepository(session).lock_upload(staged.metadata.key)
            original = StoredFile(
                id="id_" + staged.metadata.key,
                storage_key=staged.metadata.key,
                mime_type=staged.metadata.mime_type,
                size_bytes=staged.metadata.size,
                sha256=staged.metadata.sha256,
            )
            document = Document(kind="other", title="In-flight source")
            session.add(DocumentPage(document=document, page_number=1, original_file=original))
            await session.flush()
            confirmation = asyncio.create_task(
                DocumentService(database, api.storage)._compensate(staged)
            )
            await asyncio.sleep(0.1)
            assert not confirmation.done()
        await asyncio.wait_for(confirmation, timeout=5)

    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(run())
    assert count(api, Document) == 1 and len(objects(api)) == 1


def test_pixel_limit_independent_of_dimension_limit(api):
    api.storage.max_pixels = 16
    assert upload(api, content=image_bytes(size=(8, 8))).status_code == 413
    assert_empty(api)


def test_fresh_application_reads_persisted_state(api):
    doc = upload(api).json()
    database = Database(
        create_async_engine(
            api.database.engine.url, connect_args=api.args, poolclass=NullPool, hide_parameters=True
        )
    )

    async def healthy():
        pass

    fresh_app = create_app(api.settings, {"postgres": healthy, "redis": healthy}, database=database)
    with TestClient(
        fresh_app,
        headers=dict(api.client.headers),
        backend_options={"loop_factory": asyncio.SelectorEventLoop},
    ) as client:
        assert client.get(f"/api/v1/documents/{doc['id']}").json()["id"] == doc["id"]
        assert client.get(doc["pages"][0]["image_url"]).content == image_bytes()


def test_readback_detects_a_storage_write_corruption(api, monkeypatch):
    validate = api.storage._validate_image

    def corrupt_after_validation(path):
        mime = validate(path)
        payload = path.read_bytes()
        path.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
        return mime

    monkeypatch.setattr(api.storage, "_validate_image", corrupt_after_validation)
    assert upload(api).status_code == 503
    assert_empty(api)

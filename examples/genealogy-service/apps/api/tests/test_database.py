"""SQLite portability checks and opt-in REAL PostgreSQL checks, reported separately."""

import asyncio
import os
import sys
from collections.abc import Callable
from io import StringIO
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.models import (
    ArchiveReference,
    ArtifactVersion,
    Base,
    Document,
    DocumentPage,
    ProcessingJob,
    ProcessingJobAttempt,
    StoredFile,
    User,
)
from genealogy_api.repositories.documents import DocumentRepository
from genealogy_api.services.jobs import InvalidJobTransition, ProcessingJobService
from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[1]


def config():
    return Config(str(ROOT / "alembic.ini"))


def head_revision():
    return ScriptDirectory.from_config(config()).get_current_head()


def migrate(engine):
    with engine.begin() as connection:
        cfg = config()
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")


@pytest.fixture(params=["sqlite", "postgres"])
def empty_store(request, tmp_path):
    schema = None
    if request.param == "postgres":
        raw = os.getenv("GENEALOGY_TEST_POSTGRES_URL")
        if not raw:
            pytest.skip(
                "Real PostgreSQL unavailable: set GENEALOGY_TEST_POSTGRES_URL to a disposable loopback test database"
            )
        url = make_url(raw)
        if url.host not in {"localhost", "127.0.0.1"} or not (url.database or "").endswith("_test"):
            pytest.fail(
                "PostgreSQL tests require an explicit loopback database with name ending in _test"
            )
        schema = "a012_test_" + uuid4().hex
        admin = create_engine(url, hide_parameters=True, pool_pre_ping=True)
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        args = {"options": f"-csearch_path={schema}"}
    else:
        url = make_url("sqlite:///" + (tmp_path / "models.sqlite").as_posix())
        args = {}
        admin = None
    engine = create_engine(url, connect_args=args, hide_parameters=True, pool_pre_ping=True)
    if request.param == "sqlite":
        event.listen(
            engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON")
        )
    try:
        yield engine, args
    finally:
        engine.dispose()
        if schema:
            # Schema was generated here, never accepted from configuration.
            assert schema.startswith("a012_test_") and schema[10:].isalnum()
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


@pytest.fixture
def store(empty_store):
    migrate(empty_store[0])
    return empty_store


def run_case(store, action: Callable):
    engine, args = store
    driver = "sqlite+aiosqlite" if engine.dialect.name == "sqlite" else "postgresql+psycopg"
    async_engine = create_async_engine(
        engine.url.set(drivername=driver),
        connect_args=args,
        poolclass=NullPool,
        hide_parameters=True,
    )
    if driver == "sqlite+aiosqlite":
        event.listen(
            async_engine.sync_engine,
            "connect",
            lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"),
        )
    database = Database(async_engine)

    async def run():
        try:
            await action(database)
        finally:
            await database.close()

    # psycopg async requires a Selector loop on Windows.
    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        runner.run(run())


def file(identifier="file-1", **changes):
    values = dict(
        id=identifier,
        storage_key=f"original/{identifier}.tiff",
        mime_type="image/tiff",
        size_bytes=1024,
        sha256="a" * 64,
    )
    return StoredFile(**(values | changes))


async def seed(session):
    document = Document(id="doc-1", kind="metric_book", title="Metric book")
    session.add_all([document, file()])
    await session.flush()
    return document


def test_document_graph_and_archive(store):
    async def action(database):
        async with database.transaction() as session:
            document = Document(
                id="doc-1", kind="metric_book", title="Historical source", source_id="src-1"
            )
            document.archive_reference = ArchiveReference(
                repository="Archive",
                fond="123",
                inventory="2",
                file="45a",
                sheets="2-3 verso",
                description="Original notation preserved",
            )
            original = file()
            document.pages = [
                DocumentPage(
                    page_number=n,
                    original_file=original,
                    archive_sheet=f"{n} verso",
                    scan_number=f"scan-{n}",
                )
                for n in [2, 1]
            ]
            await DocumentRepository(session).add(document)
        async with database.transaction() as session:
            document = await DocumentRepository(session).get("doc-1")
            assert document.source_id == "src-1"
            assert document.created_at is not None and document.updated_at is not None
            assert document.archive_reference.file == "45a"
            assert document.archive_reference.sheets == "2-3 verso"
            assert [p.page_number for p in document.pages] == [1, 2]
            assert document.pages[0].original_file.sha256 == "a" * 64
            assert document.pages[1].scan_number == "scan-2"
            assert await DocumentRepository(session).get("missing") is None

    run_case(store, action)


def test_job_lifecycle_and_retry_history(store):
    async def action(database):
        async with database.transaction() as session:
            await seed(session)
            service = ProcessingJobService(session)
            job = await service.create("doc-1", "recognition")
            job_id = job.id
        async with database.transaction() as session:
            service = ProcessingJobService(session)
            await service.start(job_id, "recognition")
            await service.finish(job_id, error="Previous attempt failed")
        async with database.transaction() as session:
            service = ProcessingJobService(session)
            await service.retry(job_id)
            await service.start(job_id, "recognition")
            await service.finish(job_id)
        async with database.transaction() as session:
            attempts = (
                await session.scalars(
                    select(ProcessingJobAttempt)
                    .where(ProcessingJobAttempt.job_id == job_id)
                    .order_by(ProcessingJobAttempt.attempt_number)
                )
            ).all()
            assert [a.status for a in attempts] == ["failed", "completed"]
            assert [a.attempt_number for a in attempts] == [1, 2]
            assert attempts[0].error == "Previous attempt failed"
            assert attempts[0].finished_at is not None and attempts[1].finished_at is not None
            job = await session.get(ProcessingJob, job_id)
            assert job.status == "completed" and job.error is None
        with pytest.raises(InvalidJobTransition):
            async with database.transaction() as session:
                await ProcessingJobService(session).start(job_id, "recognition")

    run_case(store, action)


@pytest.mark.parametrize(
    "invalid",
    [
        "missing_document",
        "missing_file",
        "duplicate_page",
        "zero_page",
        "negative_size",
        "sha_length",
        "sha_nonhex",
        "bad_kind",
        "bad_role",
        "duplicate_archive",
        "duplicate_key",
        "bad_status",
        "bad_times",
        "bad_error",
        "delete_source",
        "attempt_document",
    ],
)
def test_constraints_and_rollback(store, invalid):
    async def action(database):
        async with database.transaction() as session:
            await seed(session)
        with pytest.raises(IntegrityError):
            async with database.transaction() as session:
                if invalid in {"missing_document", "missing_file", "duplicate_page", "zero_page"}:
                    session.add(
                        DocumentPage(
                            document_id="missing" if invalid == "missing_document" else "doc-1",
                            page_number=0 if invalid == "zero_page" else 1,
                            original_file_id="missing" if invalid == "missing_file" else "file-1",
                        )
                    )
                    if invalid == "duplicate_page":
                        session.add(
                            DocumentPage(
                                document_id="doc-1", page_number=1, original_file_id="file-1"
                            )
                        )
                elif invalid in {"negative_size", "sha_length", "sha_nonhex", "duplicate_key"}:
                    values = (
                        {"size_bytes": -1}
                        if invalid == "negative_size"
                        else (
                            {"sha256": "a"}
                            if invalid == "sha_length"
                            else (
                                {"sha256": "z" * 64}
                                if invalid == "sha_nonhex"
                                else {"storage_key": "original/file-1.tiff"}
                            )
                        )
                    )
                    session.add(file("file-2", **values))
                elif invalid == "bad_kind":
                    session.add(Document(kind="invented", title="Invalid"))
                elif invalid == "bad_role":
                    session.add(User(login="invalid", role="admin"))
                elif invalid == "duplicate_archive":
                    session.add_all(
                        [
                            ArchiveReference(document_id="doc-1"),
                            ArchiveReference(document_id="doc-1"),
                        ]
                    )
                elif invalid == "delete_source":
                    session.add(
                        DocumentPage(document_id="doc-1", page_number=1, original_file_id="file-1")
                    )
                    await session.flush()
                    await session.delete(await session.get(StoredFile, "file-1"))
                elif invalid == "attempt_document":
                    job = await ProcessingJobService(session).create("doc-1", "recognition")
                    session.add(Document(id="doc-2", kind="newspaper", title="Other"))
                    await session.flush()
                    session.add(
                        ProcessingJobAttempt(document_id="doc-2", job_id=job.id, attempt_number=2)
                    )
                else:
                    session.add(
                        ProcessingJob(
                            document_id="doc-1",
                            kind="recognition",
                            status="nonsense"
                            if invalid == "bad_status"
                            else ("running" if invalid == "bad_times" else "queued"),
                            error="unexpected" if invalid == "bad_error" else None,
                        )
                    )
                await session.flush()
        # A failed transaction neither leaks partial rows nor poisons the next session.
        async with database.transaction() as session:
            assert await session.scalar(select(func.count()).select_from(Document)) == 1
            assert await session.scalar(select(func.count()).select_from(DocumentPage)) == 0
            assert await session.scalar(select(func.count()).select_from(ProcessingJob)) == 0

    run_case(store, action)


def test_exception_and_cancellation_rollback(store):
    async def action(database):
        for error in [RuntimeError("abort"), asyncio.CancelledError()]:
            with pytest.raises(type(error)):
                async with database.transaction() as session:
                    session.add(Document(kind="revision_list", title="Must roll back"))
                    await session.flush()
                    raise error
        async with database.transaction() as session:
            assert await session.scalar(select(func.count()).select_from(Document)) == 0

    run_case(store, action)


def test_version_provenance_and_immutability(store):
    async def action(database):
        async with database.transaction() as session:
            await seed(session)
            session.add_all(
                [
                    User(id="researcher-1", login="researcher", role="researcher"),
                    file("result-1"),
                    file("correction-1"),
                ]
            )
            job = await ProcessingJobService(session).create("doc-1", "recognition")
            attempt = await session.scalar(
                select(ProcessingJobAttempt).where(ProcessingJobAttempt.job_id == job.id)
            )
            original = ArtifactVersion(
                id="version-1",
                document_id="doc-1",
                attempt_id=attempt.id,
                file_id="result-1",
                origin="automatic",
                artifact_kind="recognition",
            )
            session.add(original)
            await session.flush()
            session.add(
                ArtifactVersion(
                    id="version-2",
                    document_id="doc-1",
                    file_id="correction-1",
                    origin="researcher",
                    artifact_kind="recognition",
                    parent_version_id=original.id,
                    author_id="researcher-1",
                )
            )
        async with database.transaction() as session:
            correction = await session.get(ArtifactVersion, "version-2")
            assert correction.parent_version_id == "version-1"
            assert (await session.get(ArtifactVersion, "version-1")).file_id == "result-1"
        with pytest.raises(DBAPIError):
            async with database.transaction() as session:
                original = await session.get(ArtifactVersion, "version-1")
                original.file_id = "file-1"
                await session.flush()
        with pytest.raises(DBAPIError):
            async with database.transaction() as session:
                await session.delete(await session.get(ArtifactVersion, "version-2"))
                await session.flush()

    run_case(store, action)


@pytest.mark.parametrize("mismatch", ["page", "attempt", "parent", "author"])
def test_version_references_enforce_document_provenance(store, mismatch):
    async def action(database):
        with pytest.raises(IntegrityError):
            async with database.transaction() as session:
                await seed(session)
                session.add_all(
                    [Document(id="doc-2", kind="newspaper", title="Other"), file("result-1")]
                )
                await session.flush()
                session.add(
                    DocumentPage(
                        id="page-2", document_id="doc-2", page_number=1, original_file_id="file-1"
                    )
                )
                own_job = await ProcessingJobService(session).create("doc-1", "recognition")
                own_attempt = await session.scalar(
                    select(ProcessingJobAttempt).where(ProcessingJobAttempt.job_id == own_job.id)
                )
                job = await ProcessingJobService(session).create("doc-2", "recognition")
                attempt = await session.scalar(
                    select(ProcessingJobAttempt).where(ProcessingJobAttempt.job_id == job.id)
                )
                session.add(file("own-parent-file"))
                await session.flush()
                session.add(
                    ArtifactVersion(
                        id="own-parent",
                        document_id="doc-1",
                        file_id="own-parent-file",
                        artifact_kind="recognition",
                        origin="automatic",
                        attempt_id=own_attempt.id,
                    )
                )
                session.add(
                    ArtifactVersion(
                        id="parent-2",
                        document_id="doc-2",
                        file_id="file-1",
                        artifact_kind="recognition",
                        origin="automatic",
                        attempt_id=attempt.id,
                    )
                )
                await session.flush()
                session.add(
                    ArtifactVersion(
                        document_id="doc-1",
                        file_id="result-1",
                        origin="researcher" if mismatch == "author" else "automatic",
                        artifact_kind="recognition",
                        page_id="page-2" if mismatch == "page" else None,
                        attempt_id=None
                        if mismatch == "author"
                        else (attempt.id if mismatch == "attempt" else own_attempt.id),
                        parent_version_id="own-parent"
                        if mismatch == "author"
                        else ("parent-2" if mismatch == "parent" else None),
                        author_id="nonexistent" if mismatch == "author" else None,
                    )
                )
                await session.flush()

    run_case(store, action)


def test_migration_empty_upgrade_repeat_and_metadata(empty_store):
    engine = empty_store[0]
    assert inspect(engine).get_table_names() == []
    migrate(engine)
    with engine.begin() as connection:
        connection.execute(
            Document.__table__.insert().values(id="preserved", kind="other", title="Retain")
        )
    migrate(engine)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == head_revision()
        assert (
            connection.scalar(text("SELECT title FROM documents WHERE id='preserved'")) == "Retain"
        )
        differences = compare_metadata(
            MigrationContext.configure(connection, opts={"compare_type": True}), Base.metadata
        )
        assert differences == []
    with pytest.raises(RuntimeError, match="downgrade is disabled"):
        with engine.begin() as connection:
            cfg = config()
            cfg.attributes["connection"] = connection
            command.downgrade(cfg, "base")
    with engine.connect() as connection:
        assert (
            connection.scalar(text("SELECT title FROM documents WHERE id='preserved'")) == "Retain"
        )


def test_offline_postgresql_sql_and_safe_url(monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "p@ss:%word")
    settings = Settings(_env_file=None)
    assert settings.database_url.password == "p@ss:%word"
    assert "p@ss" not in str(settings.database_url)
    output = StringIO()
    cfg = Config(str(ROOT / "alembic.ini"), output_buffer=output)
    command.upgrade(cfg, "head", sql=True)
    sql = output.getvalue()
    assert "CREATE TABLE documents" in sql and "CREATE TABLE artifact_versions" in sql
    assert "CREATE TABLE openlist_reviews" in sql and "CREATE TABLE openlist_imports" in sql
    assert "CREATE TRIGGER artifact_versions_immutable" in sql
    assert "DROP TABLE" not in sql
    assert "p@ss" not in sql


def test_fastapi_session_dependency_and_shutdown(store):
    from unittest.mock import AsyncMock

    from fastapi import Depends
    from fastapi.testclient import TestClient
    from genealogy_api.database import get_session
    from genealogy_api.main import create_app
    from sqlalchemy.ext.asyncio import AsyncSession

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
    database.close = AsyncMock(wraps=database.close)

    async def healthy():
        pass

    app = create_app(
        Settings(_env_file=None, postgres_password="test"),
        {"postgres": healthy, "redis": healthy},
        database=database,
    )

    @app.post("/test/persist")
    async def persist(session: AsyncSession = Depends(get_session, scope="function")):
        session.add(Document(id="http-doc", kind="newspaper", title="Committed at dependency exit"))
        return {"id": "http-doc"}

    @app.get("/test/count")
    async def count(session: AsyncSession = Depends(get_session, scope="function")):
        return {"count": await session.scalar(select(func.count()).select_from(Document))}

    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        from auth_test_helpers import provision

        assert client.post("/test/persist").status_code == 401
        provision(client, engine)
        assert client.post("/test/persist").status_code == 200
        duplicate = client.post("/test/persist")
        assert duplicate.status_code == 500
        assert duplicate.json() == {"error": "Internal server error"}
        assert client.get("/test/count").json() == {"count": 1}
        assert client.get("/health/live").status_code == 200
    database.close.assert_awaited_once()


def test_concurrent_start_is_serialized_on_postgresql(store):
    if store[0].dialect.name != "postgresql":
        pytest.skip("SELECT FOR UPDATE semantics are tested only on PostgreSQL")

    async def action(database):
        async with database.transaction() as session:
            await seed(session)
            job = await ProcessingJobService(session).create("doc-1", "recognition")
            job_id = job.id

        async def start():
            try:
                async with database.transaction() as session:
                    await ProcessingJobService(session).start(job_id, "recognition")
                return "started"
            except InvalidJobTransition:
                return "rejected"

        assert sorted(await asyncio.gather(start(), start())) == ["rejected", "started"]
        async with database.transaction() as session:
            assert (await session.get(ProcessingJob, job_id)).status == "running"

    run_case(store, action)

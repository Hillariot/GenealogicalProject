"""Test launcher for the EXISTING FastAPI app; no new routes or runtime backend.

Only disposable SQLite or explicitly opted-in loopback PostgreSQL schemas are used.
Never imports production configuration or connects to Redis. Credentials come from
the test runner environment and are not written to files.
"""

import argparse
import asyncio
import json
import os
import socket
from pathlib import Path

import uvicorn
from alembic import command
from alembic.config import Config
from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.main import create_app
from genealogy_api.models import User
from genealogy_api.services.auth import PASSWORDS
from genealogy_api.services.jobs import ProcessingJobService
from sqlalchemy import create_engine, event
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

API_ROOT = Path(__file__).resolve().parents[3] / "api"


def test_root(raw: str) -> Path:
    root = Path(raw).resolve()
    runtime = Path(__file__).resolve().parents[2] / ".test-runtime"
    if not root.is_relative_to(runtime.resolve()) or root == runtime.resolve():
        raise ValueError("Fixture requires its own directory under apps/web/.test-runtime")
    root.mkdir(parents=True, exist_ok=True)
    # Local runtime artifacts are never delivery files.
    ignored = runtime / ".gitignore"
    if not ignored.exists():
        temporary = ignored.with_suffix(".tmp")
        temporary.write_text("*\n", encoding="utf-8")
        temporary.replace(ignored)
    return root


def pg_url(root: Path):
    from sqlalchemy.engine import make_url

    raw = os.environ.get("GENEALOGY_WEB_TEST_POSTGRES_URL")
    if not raw:
        return None
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost"} or not (url.database or "").endswith("_test"):
        raise ValueError(
            "Web tests require a disposable loopback PostgreSQL database ending in _test"
        )
    return url.set(drivername="postgresql+psycopg")


def schema_name(root: Path):
    import hashlib

    return "web_test_" + hashlib.sha256(root.name.encode()).hexdigest()[:20]


def database(root: Path) -> Database:
    url = pg_url(root)
    engine = create_async_engine(
        url if url else "sqlite+aiosqlite:///" + (root / "test.sqlite").as_posix(),
        connect_args={"options": "-csearch_path=" + schema_name(root)} if url else {},
        poolclass=NullPool,
        hide_parameters=True,
    )
    if not url:
        event.listen(
            engine.sync_engine,
            "connect",
            lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"),
        )
    return Database(engine)


def prepare(root: Path) -> None:
    url = pg_url(root)
    engine = create_engine(
        url if url else "sqlite:///" + (root / "test.sqlite").as_posix(),
        connect_args={"options": "-csearch_path=" + schema_name(root)} if url else {},
        hide_parameters=True,
    )
    if url:
        from sqlalchemy import text

        with engine.begin() as connection:
            connection.execute(text('CREATE SCHEMA "' + schema_name(root) + '"'))
    cfg = Config(str(API_ROOT / "alembic.ini"))
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")
        for role in ("viewer", "researcher"):
            connection.execute(
                User.__table__.insert().values(
                    id="web-test-" + role,
                    login="web-test-" + role,
                    role=role,
                    is_active=True,
                    password_hash=PASSWORDS.hash(os.environ["GENEALOGY_WEB_TEST_PASSWORD"]),
                )
            )
    engine.dispose()


async def transition(root: Path, job_id: str, state: str) -> None:
    db = database(root)
    try:
        async with db.transaction() as session:
            service = ProcessingJobService(session)
            if state == "running":
                await service.start(job_id, "recognizing")
            elif state == "completed":
                await service.finish(job_id)
            else:
                await service.finish(job_id, error="PROCESSING_FAILED")
    finally:
        await db.close()


async def seed_ocr(
    root: Path, document_id: str, relationships=False, synthetic_text: str | None = None
) -> list[str]:
    """Synthetic OCR fixtures, followed by the existing baseline extractor. No OCR model runs."""
    from genealogy_api.models import ArchiveReference, Document, DocumentPage, StoredFile
    from genealogy_api.services.results import ResultService, stable_id
    from genealogy_extraction import BaselineExtractor, ExtractionRequest
    from genealogy_ocr.adapters import EngineConfig
    from genealogy_ocr.api import OCRService, PageRequest
    from genealogy_ocr.contracts import Profile
    from genealogy_ocr.data import Result
    from PIL import Image
    from sqlalchemy import select

    db = database(root)
    settings = Settings(
        auth_cookie_secure=False,
        auto_relationship_inference=False,  # Synthetic workflows exercise explicit manual recompute.
        _env_file=None,
        postgres_password="unused-test-only",
        file_storage_root=root / "originals",
        result_storage_root=root / "results",
        processing_enabled=False,
        auto_process_uploads=False,
    )
    service = ResultService(db, settings)
    try:
        async with db.transaction() as session:
            document = await session.get(Document, document_id)
            if document is None:
                raise ValueError("Unknown disposable document")
            document.source_id = document.source_id or stable_id("source", document_id)
            source_id, title = document.source_id, document.title
            archive = await session.scalar(
                select(ArchiveReference).where(ArchiveReference.document_id == document_id)
            )
            archive_description = {
                key: getattr(archive, key, None)
                for key in ["repository", "fond", "inventory", "file", "sheets", "description"]
            }
            source_kind = (
                "archive"
                if archive and archive.repository
                else "newspaper"
                if document.kind == "newspaper"
                else "other"
            )
            jobs = ProcessingJobService(session)
            job = await jobs.create(document_id, "integration")
            job_id = job.id
            _, attempt = await jobs._locked(job_id)
            attempt_id = attempt.id
            await jobs.start(job_id, "recognizing")
            rows = list(
                await session.scalars(
                    select(DocumentPage)
                    .where(DocumentPage.document_id == document_id)
                    .order_by(DocumentPage.page_number)
                )
            )
            pages = []
            for page in rows:
                original = await session.get(StoredFile, page.original_file_id)
                pages.append((page.id, page.page_number, original.storage_key, original.sha256))
        ids = []
        for page_id, number, key, sha256 in pages:
            text = (
                "Петров Иван Петрович родился около 1860 года; место рождения: Тула. Буквы: ѣ, і, ѳ, ѵ.\nСтраница "
                + str(number)
            )
            if relationships:
                text = "Петров Иван Петрович — сын Петров Петр Иванович."
            if synthetic_text is not None:
                text = synthetic_text
            status = "success" if number == 1 else "partial"

            def executor(sample, image_root, config, weights, text=text, status=status):
                return Result(
                    schema_version="1.0",
                    engine="tesseract",
                    model_id="tesseract/rus",
                    model_version="synthetic-web-fixture-only",
                    image_id=sample.image_id,
                    image_sha256=sample.image.sha256,
                    synthetic=True,
                    recognized_text=text,
                    regions=[],
                    runtime={"seconds": 0, "includes_model_loading": False},
                    device={"kind": "cpu", "name": "cpu"},
                    configuration={"test_only": True},
                    status=status,
                    errors=[]
                    if status == "success"
                    else [{"code": "test", "message": "Synthetic partial fixture"}],
                )

            with Image.open(root / "originals" / key) as image:
                width, height = image.size
            request = PageRequest(
                processing_id=stable_id("fixture", page_id),
                source_ids={"source_id": source_id, "document_id": document_id, "page_id": page_id},
                image_id=stable_id("image", page_id),
                image={
                    "path": "synthetic-fixture-not-read",
                    "sha256": sha256,
                    "width": width,
                    "height": height,
                },
                document_type="metric_book",
                page_number=number,
                source={"description": "Synthetic web acceptance fixture"},
                orthography="prereform",
                synthetic=True,
                model="test",
            )
            data = (
                OCRService(
                    root,
                    root,
                    {"test": Profile(adapter=EngineConfig(engine="tesseract", weights="unused"))},
                    executor=executor,
                )
                .recognize_page(request)
                .model_dump(mode="json")
            )
            version_id = stable_id("web-fixture-ocr", page_id)
            snapshot = {
                "id": source_id,
                "kind": source_kind,
                "title": title,
                "url": None,
                "original_text": text,
                "archive_description": archive_description,
            }
            payload = {
                "schema_version": "1.0",
                "stage": "recognition",
                "document_id": document_id,
                "page_id": page_id,
                "artifact_version_id": version_id,
                "input_version_id": None,
                "source_snapshot": snapshot,
                "data": data,
            }
            async with db.transaction() as session:
                await service._record(
                    session,
                    version_id,
                    document_id,
                    page_id,
                    "recognition",
                    payload,
                    attempt_id=attempt_id,
                )
            ids.append(version_id)
            extraction = BaselineExtractor().extract(
                ExtractionRequest(
                    document_id=document_id,
                    page_id=page_id,
                    source_id=source_id,
                    input_version_id=version_id,
                    text=text,
                )
            )
            extraction.limitations.append("Synthetic web fixture; existing baseline extractor only")
            extracted_id = stable_id("web-fixture-extraction", page_id)
            extracted_payload = {
                "schema_version": "1.0",
                "stage": "extraction",
                "document_id": document_id,
                "page_id": page_id,
                "artifact_version_id": extracted_id,
                "input_version_id": version_id,
                "source_snapshot": snapshot,
                "data": extraction.model_dump(mode="json"),
            }
            async with db.transaction() as session:
                await service._record(
                    session,
                    extracted_id,
                    document_id,
                    page_id,
                    "extraction",
                    extracted_payload,
                    parent_id=version_id,
                    attempt_id=attempt_id,
                )
        async with db.transaction() as session:
            await ProcessingJobService(session).finish(
                job_id, error="OCR_PARTIAL" if len(pages) > 1 else None
            )
        return ids
    finally:
        await db.close()


async def extract_job(root: Path, job_id: str):
    """Test-only execution of the existing extractor against frozen inputs, no OCR."""
    from genealogy_api.models import ProcessingJob
    from genealogy_api.services.results import ResultService, stable_id, text_of
    from genealogy_extraction import BaselineExtractor, ExtractionRequest

    db = database(root)
    settings = Settings(
        auth_cookie_secure=False,
        auto_relationship_inference=False,  # Synthetic workflows exercise explicit manual recompute.
        _env_file=None,
        postgres_password="unused-test-only",
        file_storage_root=root / "originals",
        result_storage_root=root / "results",
    )
    results = ResultService(db, settings)
    try:
        async with db.transaction() as session:
            job = await session.get(ProcessingJob, job_id)
            if job is None or job.kind != "extraction" or job.status != "queued":
                raise ValueError("An owned queued extraction fixture job is required")
            document_id = job.document_id
            inputs = list(job.input_version_ids or [])
            jobs = ProcessingJobService(session)
            await jobs.start(job_id, "extracting")
            _, attempt = await jobs._locked(job_id)
            attempt_id = attempt.id
        for version_id in inputs:
            async with db.transaction() as session:
                version, _, payload = await results._load(session, version_id, document_id)
                page_id = version.page_id
                snapshot = payload["source_snapshot"]
                extracted = BaselineExtractor().extract(
                    ExtractionRequest(
                        document_id=document_id,
                        page_id=page_id,
                        source_id=snapshot["id"],
                        input_version_id=version_id,
                        text=text_of(payload),
                    )
                )
                extracted.limitations.append(
                    "Synthetic workflow fixture; no OCR model or queue worker ran"
                )
                artifact_id = stable_id(attempt_id, page_id, "extraction")
                envelope = {
                    "schema_version": "1.0",
                    "stage": "extraction",
                    "document_id": document_id,
                    "page_id": page_id,
                    "artifact_version_id": artifact_id,
                    "input_version_id": version_id,
                    "source_snapshot": snapshot,
                    "data": extracted.model_dump(mode="json"),
                }
                await results._record(
                    session,
                    artifact_id,
                    document_id,
                    page_id,
                    "extraction",
                    envelope,
                    parent_id=version_id,
                    attempt_id=attempt_id,
                )
        async with db.transaction() as session:
            await ProcessingJobService(session).finish(job_id)
    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("--job")
    parser.add_argument("--seed-ocr")
    parser.add_argument("--seed-relationships")
    parser.add_argument("--seed-tree")
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--extract-job")
    parser.add_argument("--state", choices=["running", "completed", "failed"])
    args = parser.parse_args()
    root = test_root(args.root)
    if args.cleanup:
        url = pg_url(root)
        if url:
            from sqlalchemy import text

            schema = schema_name(root)
            assert schema.startswith("web_test_") and len(schema) == 29
            engine = create_engine(url, hide_parameters=True)
            try:
                with engine.begin() as connection:
                    connection.execute(text('DROP SCHEMA IF EXISTS "' + schema + '" CASCADE'))
            finally:
                engine.dispose()
        return
    if args.seed_tree:
        from tree_seed import seed

        result = asyncio.run(seed(root, args.seed_tree), loop_factory=asyncio.SelectorEventLoop)
        print(json.dumps(result), flush=True)
        return
    if args.seed_relationships:
        ids = asyncio.run(
            seed_ocr(root, args.seed_relationships, relationships=True),
            loop_factory=asyncio.SelectorEventLoop,
        )
        print(json.dumps({"version_ids": ids, "synthetic_ocr": True}), flush=True)
        return
    if args.extract_job:
        asyncio.run(extract_job(root, args.extract_job), loop_factory=asyncio.SelectorEventLoop)
        return
    if args.seed_ocr:
        ids = asyncio.run(seed_ocr(root, args.seed_ocr), loop_factory=asyncio.SelectorEventLoop)
        print(json.dumps({"version_ids": ids}), flush=True)
        return
    if args.job:
        if not args.state:
            parser.error("--state is required with --job")
        asyncio.run(transition(root, args.job, args.state), loop_factory=asyncio.SelectorEventLoop)
        return
    if not os.environ.get("GENEALOGY_WEB_TEST_PASSWORD"):
        parser.error("GENEALOGY_WEB_TEST_PASSWORD is required")
    prepare(root)
    settings = Settings(
        auth_cookie_secure=False,
        auto_relationship_inference=False,  # Synthetic workflows exercise explicit manual recompute.
        _env_file=None,
        postgres_password="unused-test-only",
        file_storage_root=root / "originals",
        result_storage_root=root / "results",
        processing_enabled=False,
        auto_process_uploads=False,
    )

    async def healthy():
        pass

    app = create_app(settings, {"postgres": healthy, "redis": healthy}, database=database(root))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]
    print(json.dumps({"port": port}), flush=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    asyncio.run(
        uvicorn.Server(config).serve(sockets=[listener]), loop_factory=asyncio.SelectorEventLoop
    )


if __name__ == "__main__":
    main()

"""Test launcher for the EXISTING FastAPI app; no new routes or runtime backend.

Only a disposable SQLite database and originals directory are used. Never imports
production configuration or connects to PostgreSQL/Redis. Credentials come from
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
    return root


def database(root: Path) -> Database:
    engine = create_async_engine(
        "sqlite+aiosqlite:///" + (root / "test.sqlite").as_posix(),
        poolclass=NullPool,
    )
    event.listen(
        engine.sync_engine,
        "connect",
        lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"),
    )
    return Database(engine)


def prepare(root: Path) -> None:
    engine = create_engine("sqlite:///" + (root / "test.sqlite").as_posix())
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


async def seed_ocr(root: Path, document_id: str) -> list[str]:
    """Synthetic immutable fixtures only. No OCR model or extraction algorithm runs."""
    import hashlib

    from genealogy_api.models import Document, DocumentPage, StoredFile
    from genealogy_api.services.results import ResultService, stable_id
    from genealogy_extraction import ExtractionRequest, ExtractionResult
    from genealogy_ocr.adapters import EngineConfig
    from genealogy_ocr.api import OCRService, PageRequest
    from genealogy_ocr.contracts import Profile
    from genealogy_ocr.data import Result
    from PIL import Image
    from sqlalchemy import select

    db = database(root)
    settings = Settings(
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
            text = "Въ селѣ Ивановскомъ. Буквы: ѣ, і, ѳ, ѵ.\nСтраница " + str(number)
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
                "kind": "other",
                "title": title,
                "url": None,
                "original_text": text,
                "archive_description": {
                    key: None
                    for key in ["repository", "fond", "inventory", "file", "sheets", "description"]
                },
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
            extraction = ExtractionResult(
                request=ExtractionRequest(
                    document_id=document_id,
                    page_id=page_id,
                    source_id=source_id,
                    input_version_id=version_id,
                    text=text,
                ),
                text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                mentions=[],
                facts=[],
                spans=[],
                limitations=["Synthetic fixture only; no extraction engine ran"],
            )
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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("--job")
    parser.add_argument("--seed-ocr")
    parser.add_argument("--state", choices=["running", "completed", "failed"])
    args = parser.parse_args()
    root = test_root(args.root)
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

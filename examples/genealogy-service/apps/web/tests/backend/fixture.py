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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("--job")
    parser.add_argument("--state", choices=["running", "completed", "failed"])
    args = parser.parse_args()
    root = test_root(args.root)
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

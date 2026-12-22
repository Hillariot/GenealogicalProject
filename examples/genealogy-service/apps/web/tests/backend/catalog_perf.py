"""Disposable real API with synthetic catalogue and per-request SQL timings."""

import asyncio
import contextvars
import json
import socket
import sys
from datetime import UTC, datetime, timedelta
from time import perf_counter

import uvicorn
from fixture import database, prepare, test_root
from genealogy_api.config import Settings
from genealogy_api.main import create_app
from genealogy_api.models import ArchiveReference, Document, ProcessingJob
from sqlalchemy import event

timing = contextvars.ContextVar("catalog_timing", default=None)


async def seed(db, active):
    now = datetime.now(UTC)
    async with db.transaction() as session:
        for i in range(120):
            identifier = f"synthetic-{i:03}"
            created = now - timedelta(days=120 - i)
            session.add(
                Document(
                    id=identifier,
                    title=f"Синтетический документ {i:03}",
                    kind="other",
                    created_at=created,
                )
            )
            await session.flush()
            session.add(
                ArchiveReference(document_id=identifier, repository="Тестовый архив", fond=str(i))
            )
            running = i < active
            session.add(
                ProcessingJob(
                    document_id=identifier,
                    kind="integration",
                    status="queued" if running else "completed",
                    stage="pending" if running else "handler_completed",
                    created_at=created,
                    started_at=None if running else created,
                    finished_at=None if running else created,
                )
            )


def main():
    root = test_root(sys.argv[1])
    prepare(root)
    db = database(root)
    asyncio.run(seed(db, int(sys.argv[2])), loop_factory=asyncio.SelectorEventLoop)
    settings = Settings(
        _env_file=None,
        postgres_password="test-only",
        auth_cookie_secure=False,
        processing_enabled=False,
        auto_process_uploads=False,
        file_storage_root=root / "originals",
        result_storage_root=root / "results",
    )

    async def healthy():
        pass

    app = create_app(settings, {"postgres": healthy, "redis": healthy}, database=db)

    @event.listens_for(db.engine.sync_engine, "before_cursor_execute")
    def before(conn, cursor, statement, params, context, many):
        context.catalog_started = perf_counter()

    @event.listens_for(db.engine.sync_engine, "after_cursor_execute")
    def after(conn, cursor, statement, params, context, many):
        if (counts := timing.get()) is not None:
            counts[0] += 1
            counts[1] += perf_counter() - context.catalog_started

    @app.middleware("http")
    async def measure(request, call_next):
        counts = [0, 0.0]
        token = timing.set(counts)
        start = perf_counter()
        try:
            response = await call_next(request)
            response.headers["X-Test-SQL-Count"] = str(counts[0])
            response.headers["X-Test-SQL-Ms"] = str(counts[1] * 1000)
            response.headers["X-Test-API-Ms"] = str((perf_counter() - start) * 1000)
            return response
        finally:
            timing.reset(token)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    print(json.dumps({"port": listener.getsockname()[1]}), flush=True)
    asyncio.run(
        uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False)).serve(
            sockets=[listener]
        ),
        loop_factory=asyncio.SelectorEventLoop,
    )


if __name__ == "__main__":
    main()

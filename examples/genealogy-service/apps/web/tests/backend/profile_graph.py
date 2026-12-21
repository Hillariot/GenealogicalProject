"""Profile tree_seed data in the disposable SQLite fixture, including serialization."""

import asyncio
import os
import sys
import time

from fixture import Settings, database, test_root
from genealogy_api.document_access import AccessibleDatabase
from genealogy_api.models import Document
from genealogy_api.schemas.relationships import RelationList
from genealogy_api.services.relationships import RelationshipService
from sqlalchemy import event, select


async def main():
    if (
        len(sys.argv) != 3
        or sys.argv[2] not in ("before", "after")
        or os.getenv("GENEALOGY_WEB_TEST_POSTGRES_URL")
    ):
        raise SystemExit("Expected disposable SQLite fixture path and before|after")
    root = test_root(sys.argv[1])
    db = database(root)
    scoped = AccessibleDatabase(db, "web-test-researcher")
    async with scoped.transaction() as s:
        did = await s.scalar(
            select(Document.id).where(Document.title == "UX-03 синтетическое дерево 1000")
        )
    assert did
    service = RelationshipService(
        scoped,
        Settings(
            _env_file=None,
            postgres_password="unused-test-only",
            file_storage_root=root / "originals",
            result_storage_root=root / "results",
        ),
    )
    sql = []

    @event.listens_for(db.engine.sync_engine, "before_cursor_execute")
    def start(conn, cursor, stmt, params, ctx, many):
        ctx.start = time.perf_counter()

    @event.listens_for(db.engine.sync_engine, "after_cursor_execute")
    def stop(conn, cursor, stmt, params, ctx, many):
        sql.append((stmt[:45], time.perf_counter() - ctx.start))

    for _ in range(3):
        sql.clear()
        t = time.perf_counter()
        size = 0
        ids = set()
        compact = sys.argv[2] == "after"
        for offset in range(0, 999, 1000 if compact else 100):
            filters = dict(
                document_id=did,
                limit=1000 if compact else 100,
                offset=offset,
                include_low_confidence=True,
                include_stale=True,
                include_rejected=True,
            )
            data = await service.list(filters)
            if compact:
                from genealogy_api.schemas.relationships import GraphList

                model = GraphList
            else:
                model = RelationList
            size += len(model.model_validate(data).model_dump_json().encode())
            ids.update(row["id"] for row in data["items"])
            if not offset:
                print(sorted(sql, key=lambda p: -p[1])[:6], flush=True)
        assert len(ids) == 999
        print(
            "elapsed,sql count,sql time,bytes",
            time.perf_counter() - t,
            len(sql),
            sum(x[1] for x in sql),
            size,
            flush=True,
        )
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())

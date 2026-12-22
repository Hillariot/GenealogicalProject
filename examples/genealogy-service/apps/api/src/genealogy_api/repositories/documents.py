from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from genealogy_api.models import Document, DocumentPage, ProcessingJob, StoredFile


class DocumentRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def add(self, document: Document) -> Document:
        self.session.add(document)
        await self.session.flush()
        return document

    async def get(self, document_id: str) -> Document | None:
        result = await self.session.execute(
            select(Document)
            .where(Document.id == document_id)
            .options(
                selectinload(Document.pages).selectinload(DocumentPage.original_file),
                selectinload(Document.archive_reference),
            )
        )
        return result.scalar_one_or_none()

    async def lock_upload(self, key: str, *, confirm: bool = False) -> None:
        if self.session.get_bind().dialect.name == "postgresql":
            if confirm:
                # Even a deployment defaulting to REPEATABLE READ must observe the
                # original transaction AFTER waiting for its commit lock.
                await self.session.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            # A compensation query must wait for an uncertain original COMMIT to resolve.
            lock_id = int.from_bytes(bytes.fromhex(key[:16]), byteorder="big", signed=True)
            await self.session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_id})

    async def stored_file(self, file_id: str) -> StoredFile | None:
        return await self.session.get(StoredFile, file_id)

    async def lock_document(self, document_id: str) -> Document | None:
        if self.session.get_bind().dialect.name == "sqlite":
            # SQLite has no FOR UPDATE; acquire its writer lock without changing timestamps.
            await self.session.execute(
                text("UPDATE documents SET id=id WHERE id=:id"), {"id": document_id}
            )
        return await self.session.scalar(
            select(Document).where(Document.id == document_id).with_for_update()
        )

    async def has_page_number(self, document_id: str, number: int) -> bool:
        return (
            await self.session.scalar(
                select(DocumentPage.id).where(
                    DocumentPage.document_id == document_id, DocumentPage.page_number == number
                )
            )
            is not None
        )

    async def page(self, document_id: str, page_id: str) -> DocumentPage | None:
        return await self.session.scalar(
            select(DocumentPage)
            .where(DocumentPage.document_id == document_id, DocumentPage.id == page_id)
            .options(selectinload(DocumentPage.original_file))
        )

    async def list(
        self, *, kind: str | None, limit: int, offset: int
    ) -> tuple[list[Document], int]:
        query, count = select(Document), select(func.count()).select_from(Document)
        if kind is not None:
            query, count = query.where(Document.kind == kind), count.where(Document.kind == kind)
        total = await self.session.scalar(count)
        items = await self.session.scalars(
            query.options(selectinload(Document.archive_reference))
            .order_by(Document.created_at, Document.id)
            .offset(offset)
            .limit(limit)
        )
        return list(items), total

    async def catalogue_jobs(self, document_ids):
        if not document_ids:
            return {}
        job = ProcessingJob
        # Choose a single active or latest job per visible document in one query.
        rank = func.row_number().over(
            partition_by=job.document_id,
            order_by=(
                case((job.status.in_(("running", "queued")), 0), else_=1),
                job.created_at.desc(),
                job.id,
            ),
        )
        ranked = (
            select(
                job.document_id,
                job.id,
                job.kind,
                job.status,
                job.stage,
                job.semantic_progress["phase"].as_string().label("semantic_phase"),
                rank.label("rank"),
            )
            .where(job.document_id.in_(document_ids))
            .subquery()
        )
        rows = (await self.session.execute(select(ranked).where(ranked.c.rank == 1))).mappings()
        return {row["document_id"]: dict(row) for row in rows}

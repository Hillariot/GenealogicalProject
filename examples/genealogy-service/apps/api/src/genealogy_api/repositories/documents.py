from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from genealogy_api.models import Document, DocumentPage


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

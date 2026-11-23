import logging
from dataclasses import dataclass
from typing import BinaryIO

import anyio
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from genealogy_api.database import Database
from genealogy_api.file_storage import FileMetadata, FileStorage, StagedFile, filename_mime
from genealogy_api.models import ArchiveReference, Document, DocumentPage, StoredFile
from genealogy_api.repositories.documents import DocumentRepository
from genealogy_api.schemas.documents import (
    ArchiveRead,
    DocumentList,
    DocumentRead,
    DocumentSummary,
    DocumentUpload,
    FileRead,
    PageRead,
    PageUpload,
)
from genealogy_api.service_errors import ServiceError

logger = logging.getLogger(__name__)


def page_read(page: DocumentPage, original: StoredFile) -> PageRead:
    return PageRead(
        id=page.id,
        document_id=page.document_id,
        page_number=page.page_number,
        archive_sheet=page.archive_sheet,
        scan_number=page.scan_number,
        original_file=FileRead.model_validate(original),
        image_url=f"/api/v1/documents/{page.document_id}/pages/{page.id}/image",
    )


def document_read(document: Document) -> DocumentRead:
    return DocumentRead(
        id=document.id,
        kind=document.kind,
        title=document.title,
        description=document.description,
        created_at=document.created_at,
        updated_at=document.updated_at,
        archive_reference=ArchiveRead.model_validate(document.archive_reference)
        if document.archive_reference
        else None,
        pages=[page_read(p, p.original_file) for p in document.pages],
    )


@dataclass
class OpenedOriginal:
    metadata: FileMetadata
    stream: BinaryIO


class OriginalImageService:
    """Stable document/page access for HTTP and future B/Worker callers. Caller closes stream."""

    def __init__(self, database: Database, storage: FileStorage, *, verify: bool = True):
        self.database, self.storage, self.verify = database, storage, verify

    async def open(self, document_id: str, page_id: str) -> OpenedOriginal:
        async with self.database.transaction() as session:
            page = await DocumentRepository(session).page(document_id, page_id)
            if page is None:
                raise ServiceError(404, "Document page not found")
            original = page.original_file
            metadata = FileMetadata(
                original.storage_key, original.size_bytes, original.mime_type, original.sha256
            )
        stream = await run_in_threadpool(self.storage.open, metadata, verify=self.verify)
        return OpenedOriginal(metadata, stream)


class DocumentService:
    def __init__(self, database: Database, storage: FileStorage, settings=None):
        self.database, self.storage, self.settings = database, storage, settings

    async def _compensate(self, staged: StagedFile) -> None:
        if staged.published:
            try:
                async with self.database.transaction() as session:
                    repository = DocumentRepository(session)
                    await repository.lock_upload(staged.metadata.key, confirm=True)
                    original = await repository.stored_file("id_" + staged.metadata.key)
                if original is not None:
                    logger.error("Upload acknowledgement uncertain; original retained")
                    return
            except Exception:
                logger.error("Upload commit uncertain; original and pending intent retained")
                return
        try:
            await run_in_threadpool(self.storage.discard, staged)
        except Exception:
            logger.error("Upload compensation incomplete; pending intent retained")

    async def _upload(
        self,
        source: BinaryIO,
        metadata: PageUpload,
        document_id: str | None,
        filename: str | None = None,
    ):
        expected_mime = filename_mime(filename) if filename is not None else None
        staged = await run_in_threadpool(self.storage.stage, source)
        try:
            if expected_mime is not None and staged.metadata.mime_type != expected_mime:
                raise ServiceError(415, "Формат содержимого файла не соответствует расширению")
            async with self.database.transaction() as session:
                repository = DocumentRepository(session)
                await repository.lock_upload(staged.metadata.key)
                if document_id is None:
                    assert isinstance(metadata, DocumentUpload)
                    document = Document(
                        kind=metadata.kind,
                        title=metadata.title
                        if metadata.title and metadata.title.strip()
                        else metadata.description,
                        description=metadata.description,
                    )
                    document.archive_reference = ArchiveReference(
                        repository=metadata.repository,
                        fond=metadata.fond,
                        inventory=metadata.inventory,
                        file=metadata.archive_file,
                        sheets=metadata.archive_sheet,
                        description=metadata.source_description,
                    )
                    session.add(document)
                    await session.flush()
                else:
                    document = await repository.lock_document(document_id)
                    if document is None:
                        raise ServiceError(404, "Document not found")
                    if await repository.has_page_number(document_id, metadata.page_number):
                        raise ServiceError(409, "Page number already exists for this document")
                    document.updated_at = func.current_timestamp()
                original = StoredFile(
                    id="id_" + staged.metadata.key,
                    storage_key=staged.metadata.key,
                    mime_type=staged.metadata.mime_type,
                    size_bytes=staged.metadata.size,
                    sha256=staged.metadata.sha256,
                )
                page = DocumentPage(
                    document_id=document.id,
                    page_number=metadata.page_number,
                    archive_sheet=metadata.archive_sheet,
                    scan_number=metadata.scan_number,
                    original_file=original,
                )
                session.add(page)
                await session.flush()
                if document_id is None:
                    document = await DocumentRepository(session).get(document.id)
                    result = document_read(document)
                else:
                    result = page_read(page, original)
                await run_in_threadpool(self.storage.publish, staged)
                if self.settings is not None and self.settings.auto_process_uploads:
                    from genealogy_api.services.queue import JobQueueService

                    await JobQueueService(
                        self.database, self.storage, self.settings
                    ).create_in_session(session, document.id, automatic=True)
            await run_in_threadpool(self.storage.complete, staged)
            return result
        except BaseException:
            with anyio.CancelScope(shield=True):
                await self._compensate(staged)
            raise

    async def create(
        self, source: BinaryIO, metadata: DocumentUpload, *, filename: str | None = None
    ) -> DocumentRead:
        return await self._upload(source, metadata, None, filename)

    async def add_page(
        self,
        document_id: str,
        source: BinaryIO,
        metadata: PageUpload,
        *,
        filename: str | None = None,
    ) -> PageRead:
        try:
            return await self._upload(source, metadata, document_id, filename)
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
            if constraint == "uq_document_pages_document_id_page_number":
                raise ServiceError(409, "Page number already exists for this document") from exc
            raise

    async def get(self, document_id: str) -> DocumentRead:
        async with self.database.transaction() as session:
            document = await DocumentRepository(session).get(document_id)
            if document is None:
                raise ServiceError(404, "Document not found")
            return document_read(document)

    async def list(self, *, kind: str | None, limit: int, offset: int) -> DocumentList:
        async with self.database.transaction() as session:
            items, total = await DocumentRepository(session).list(
                kind=kind, limit=limit, offset=offset
            )
            return DocumentList(
                items=[DocumentSummary.model_validate(d) for d in items],
                total=total,
                limit=limit,
                offset=offset,
            )

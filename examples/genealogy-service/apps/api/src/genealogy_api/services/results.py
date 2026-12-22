"""Immutable artifacts. PostgreSQL owns publication; blobs precede commit and are never deleted on ambiguous commit."""

import hashlib
import json
from typing import get_args

from genealogy_ocr.api import PageOutcome
from genealogy_ocr.result import OCRDocumentResult
from sqlalchemy import case, func, select
from starlette.concurrency import run_in_threadpool

from genealogy_api.config import GPUOCREngine
from genealogy_api.document_text import IMPORT_MIMES
from genealogy_api.json_storage import JsonStorage
from genealogy_api.models import (
    ArtifactPayload,
    ArtifactVersion,
    Document,
    DocumentPage,
    ProcessingJobAttempt,
    StoredFile,
    User,
)
from genealogy_api.processing import LeaseLost
from genealogy_api.repositories.documents import DocumentRepository
from genealogy_api.repositories.queue import QueueRepository, aware
from genealogy_api.schemas.documents import ArchiveRead
from genealogy_api.schemas.results import ArtifactRead, OCRDocumentRead, OCRPageRead, ResultList
from genealogy_api.service_errors import ResultIntegrityError, ServiceError
from genealogy_api.services.documents import page_read

PUBLIC_OCR_ERRORS = {
    "timeout",
    "FileNotFoundError",
    "MODEL_VERSION_MISMATCH",
    "invalid_native_geometry",
    "generation_limit",
    "invalid_transcription_protocol",
    "OCR_PROCESS_FAILED",
    "OCR_INVALID_OUTPUT",
    "OCR_NODE_AUTH",
    "OCR_NODE_UNAVAILABLE",
    "OCR_NODE_REJECTED",
    "OCR_NODE_INVALID_OUTPUT",
    "LayoutUnavailable",
}


def recognition_kind(engine: GPUOCREngine | None) -> str:
    return f"recognition_comparison:{engine}" if engine else "recognition"


def stable_id(*parts):
    return (
        "id_"
        + hashlib.sha256(
            json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()[:32]
    )


def text_of(payload):
    if payload["stage"] in {"correction", "source_text"}:
        return payload["data"]["text"]
    if payload["stage"] == "recognition":
        data = payload["data"]
        chosen = data["attempts"][-1]["result"]
        return None if data["status"] == "failed" else chosen["recognized_text"]
    raise ServiceError(409, "Version does not contain source text")


def text_versions():
    """Usable text versions in priority order, with researcher corrections first."""
    return (
        select(ArtifactVersion)
        .join(ArtifactPayload, ArtifactPayload.artifact_version_id == ArtifactVersion.id)
        .where(
            ArtifactVersion.artifact_kind.in_(("correction", "source_text"))
            | (
                (ArtifactVersion.artifact_kind == "recognition")
                & (ArtifactPayload.payload["data"]["status"].as_string() != "failed")
            )
        )
        .order_by(
            case((ArtifactVersion.artifact_kind == "correction", 0), else_=1),
            ArtifactVersion.created_at.desc(),
            ArtifactVersion.id,
        )
    )


async def current_text_version(session, page_id):
    return await session.scalar(text_versions().where(ArtifactVersion.page_id == page_id).limit(1))


async def current_extraction(session, page_id, text_id):
    return await session.scalar(
        select(ArtifactVersion)
        .join(ArtifactPayload, ArtifactPayload.artifact_version_id == ArtifactVersion.id)
        .where(ArtifactVersion.page_id == page_id, ArtifactVersion.artifact_kind == "extraction")
        .order_by(
            case((ArtifactVersion.parent_version_id == text_id, 0), else_=1),
            ArtifactVersion.created_at.desc(),
            ArtifactVersion.id,
        )
        .limit(1)
    )


def source_snapshot(document, text):
    archive = document.archive_reference
    return {
        "id": document.source_id,
        "kind": "archive"
        if archive and archive.repository
        else "newspaper"
        if document.kind == "newspaper"
        else "other",
        "title": document.title,
        "url": None,
        "original_text": text,
        "archive_description": {
            key: getattr(archive, key, None)
            for key in ("repository", "fond", "inventory", "file", "sheets", "description")
        },
    }


def public_payload(payload):
    if payload["stage"] != "recognition":
        return payload
    data = payload["data"]
    chosen = data["attempts"][-1]["result"]
    comparison_details = (
        {"errors": [public_ocr_error(error["code"]) for error in chosen["errors"]]}
        if payload.get("comparison_engine")
        else {}
    )
    return {
        **{k: v for k, v in payload.items() if k != "data"},
        "data": {
            "status": data["status"],
            "quality_status": data["quality_status"],
            "processing_id": data["processing_id"],
            "source_ids": data["source"]["ids"],
            "image_id": data["source"]["image_id"],
            "image_sha256": data["source"]["image"]["sha256"],
            "text": chosen["recognized_text"],
            "regions": chosen["regions"],
            **comparison_details,
            "models": [
                {
                    "attempt_id": a["attempt_id"],
                    "model_id": a["result"]["model_id"],
                    "model_version": a["result"]["model_version"],
                    "status": a["result"]["status"],
                    "seconds": a["result"]["runtime"]["seconds"],
                    "result_sha256": a["result_sha256"],
                }
                for a in data["attempts"]
            ],
        },
    }


def public_ocr_error(code):
    return {
        "code": code if code in PUBLIC_OCR_ERRORS else "OCR_ERROR",
        "message": "OCR page processing failed",
    }


class ResultService:
    def __init__(self, database, settings, queue=None):
        self.database, self.settings, self.queue = database, settings, queue
        self.storage = JsonStorage(settings.result_storage_root, settings.max_result_bytes)

    async def _load(self, session, version_id, document_id=None):
        v = await session.get(ArtifactVersion, version_id)
        if v is None or (document_id and v.document_id != document_id):
            raise ServiceError(404, "Result version not found")
        file = await session.get(StoredFile, v.file_id)
        row = await session.get(ArtifactPayload, v.id)
        if row is None:
            raise ServiceError(409, "Legacy artifact has no structured result payload")
        data = await run_in_threadpool(self.storage.read_bytes, file.storage_key)
        if hashlib.sha256(data).hexdigest() != file.sha256 or len(data) != file.size_bytes:
            raise ResultIntegrityError()
        payload = json.loads(data)
        if payload != row.payload:
            raise ResultIntegrityError("Result metadata integrity check failed")
        return v, file, payload

    async def dto(self, session, version_id, document_id=None):
        v, f, p = await self._load(session, version_id, document_id)
        return ArtifactRead(
            id=v.id,
            document_id=v.document_id,
            page_id=v.page_id,
            attempt_id=v.attempt_id,
            kind=v.artifact_kind,
            origin=v.origin,
            parent_version_id=v.parent_version_id,
            sha256=f.sha256,
            created_at=v.created_at,
            payload=public_payload(p),
        )

    async def get(self, document_id, version_id):
        async with self.database.transaction() as session:
            return await self.dto(session, version_id, document_id)

    async def list(self, document_id, limit=50, offset=0):
        async with self.database.transaction() as session:
            if await session.get(Document, document_id) is None:
                raise ServiceError(404, "Document not found")
            query = (
                select(ArtifactVersion.id)
                .join(ArtifactPayload, ArtifactPayload.artifact_version_id == ArtifactVersion.id)
                .where(ArtifactVersion.document_id == document_id)
            )
            total = await session.scalar(select(func.count()).select_from(query.subquery()))
            ids = list(
                await session.scalars(
                    query.order_by(ArtifactVersion.created_at.desc(), ArtifactVersion.id)
                    .limit(limit)
                    .offset(offset)
                )
            )
            return ResultList(
                document_id=document_id,
                artifacts=[await self.dto(session, id) for id in ids],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def ocr(self, document_id, page_id=None, version_id=None):
        """Project immutable automatic results with the original page metadata."""
        async with self.database.transaction() as session:
            document = await DocumentRepository(session).get(document_id)
            if document is None:
                raise ServiceError(404, "Document not found")
            pages = [page for page in document.pages if page_id is None or page.id == page_id]
            if page_id is not None and not pages:
                raise ServiceError(404, "Document page not found")
            kinds = ["recognition"]
            if version_id is not None:
                kinds.extend(recognition_kind(engine) for engine in get_args(GPUOCREngine))
            latest = (
                select(
                    ArtifactVersion.id,
                    ArtifactVersion.page_id,
                    func.row_number()
                    .over(
                        partition_by=ArtifactVersion.page_id,
                        order_by=(ArtifactVersion.created_at.desc(), ArtifactVersion.id.desc()),
                    )
                    .label("rank"),
                )
                .join(ArtifactPayload, ArtifactPayload.artifact_version_id == ArtifactVersion.id)
                .where(
                    ArtifactVersion.document_id == document_id,
                    ArtifactVersion.page_id.in_([page.id for page in pages]),
                    ArtifactVersion.artifact_kind.in_(kinds),
                    ArtifactVersion.origin == "automatic",
                )
            )
            if version_id is not None:
                latest = latest.where(ArtifactVersion.id == version_id)
            latest = latest.subquery()
            versions = {
                row.page_id: row.id
                for row in (
                    await session.execute(
                        select(latest.c.page_id, latest.c.id).where(latest.c.rank == 1)
                    )
                )
            }
            if version_id is not None and page_id not in versions:
                raise ServiceError(404, "OCR version not found for this page")
            views = []
            for page in pages:
                info = page_read(page, page.original_file)
                version = versions.get(page.id)
                result = None
                if version is not None:
                    _, _, payload = await self._load(session, version, document_id)
                    outcome = PageOutcome.model_validate(payload["data"])
                    result = outcome.to_ocr_page_result(image_ref=info.image_url)
                    # Page order is owned by the document, including older artifacts.
                    result.page_number = info.page_number
                    for error in result.errors:
                        public = public_ocr_error(error.code)
                        error.code, error.message = public["code"], public["message"]
                views.append(OCRPageRead(page=info, artifact_version_id=version, result=result))
            if page_id is not None:
                return views[0]
            results = [view.result for view in views if view.result is not None]
            aggregate = None
            if results:
                statuses = {result.status for result in results}
                types = {result.document_type for result in results}
                aggregate = OCRDocumentResult(
                    document_id=document_id,
                    document_type=next(iter(types)) if len(types) == 1 else "mixed",
                    status=next(iter(statuses)) if len(statuses) == 1 else "partial",
                    pages=results,
                )
            return OCRDocumentRead(
                document_id=document_id,
                archive_reference=ArchiveRead.model_validate(document.archive_reference)
                if document.archive_reference
                else None,
                status="not_processed"
                if aggregate is None
                else "partial"
                if len(results) != sum(view.page.image_url is not None for view in views)
                else aggregate.status,
                pages=views,
                result=aggregate,
            )

    async def record_source_text(
        self, session, document, page, text, original, author_id, *, source_url=None
    ):
        user = await session.get(User, author_id)
        if user is None or not user.is_active or user.role != "researcher":
            raise ServiceError(403, "An active researcher record is required")
        version_id = stable_id("source-text", page.id, original.sha256)
        snapshot = source_snapshot(document, text)
        if source_url is not None:
            snapshot.update(kind="openlist", url=source_url)
        payload = {
            "schema_version": "1.0",
            "stage": "source_text",
            "document_id": document.id,
            "page_id": page.id,
            "artifact_version_id": version_id,
            "input_version_id": None,
            "data": {
                "text": text,
                "mime_type": original.mime_type,
                "original_sha256": original.sha256,
            },
            "source_snapshot": snapshot,
        }
        version = await self._record(
            session,
            version_id,
            document.id,
            page.id,
            "source_text",
            payload,
            author_id=author_id,
        )
        return version, snapshot

    async def _record(
        self,
        session,
        version_id,
        document_id,
        page_id,
        kind,
        payload,
        *,
        attempt_id=None,
        parent_id=None,
        author_id=None,
    ):
        if await QueueRepository(session).lock_document(document_id) is None:
            raise ServiceError(404, "Document not found")
        existing = await session.get(ArtifactVersion, version_id)
        if existing:
            old, _, data = await self._load(session, version_id, document_id)
            if data != payload or old.page_id != page_id:
                raise ServiceError(409, "Idempotency key has different content")
            return existing
        from genealogy_api.services.document_deletion import blob_lock

        prospective = "json_" + hashlib.sha256(self.storage.encode(payload)).hexdigest()
        await blob_lock(session, "result", prospective)
        key, size, sha = await run_in_threadpool(self.storage.put, payload)
        # Each version envelope has its own immutable provenance bytes.
        file = StoredFile(
            storage_key=key, mime_type="application/json", size_bytes=size, sha256=sha
        )
        session.add(file)
        await session.flush()
        from datetime import timedelta

        now = await QueueRepository(session).now()
        last = await session.scalar(
            select(func.max(ArtifactVersion.created_at)).where(
                ArtifactVersion.document_id == document_id
            )
        )
        if last is not None and aware(last) >= now:
            now = aware(last) + timedelta(microseconds=1)
        version = ArtifactVersion(
            created_at=now,
            id=version_id,
            document_id=document_id,
            page_id=page_id,
            attempt_id=attempt_id,
            file_id=file.id,
            artifact_kind=kind,
            origin="researcher" if author_id else "automatic",
            parent_version_id=parent_id,
            author_id=author_id,
        )
        session.add(version)
        await session.flush()
        session.add(ArtifactPayload(artifact_version_id=version_id, payload=payload))
        await session.flush()
        if page_id is not None and not payload.get("comparison_engine"):
            from genealogy_api.services.matches import sync_page

            await sync_page(session, page_id, self)
            from genealogy_api.services.search_index import refresh_safely

            await refresh_safely(session, page_id, self)
        if (
            kind in {"correction", "structured_correction"}
            and self.settings.auto_relationship_inference
        ):
            from genealogy_api.services.relationships import enqueue_analysis

            await enqueue_analysis(
                session,
                self.database,
                self.settings,
                document_id,
                "extraction" if kind == "correction" else "genealogy",
            )
        return version

    def _job_versions(self, context, page_id, stage):
        return (
            select(ArtifactVersion.id)
            .join(ProcessingJobAttempt, ProcessingJobAttempt.id == ArtifactVersion.attempt_id)
            .join(ArtifactPayload, ArtifactPayload.artifact_version_id == ArtifactVersion.id)
            .where(
                ProcessingJobAttempt.job_id == context.job_id,
                ArtifactVersion.document_id == context.document_id,
                ArtifactVersion.page_id == page_id,
                ArtifactVersion.artifact_kind == stage,
            )
            .order_by(
                ProcessingJobAttempt.attempt_number.desc(),
                ArtifactVersion.created_at.desc(),
                ArtifactVersion.id,
            )
            .limit(1)
        )

    async def published(
        self,
        context,
        page_id,
        stage,
        *,
        parent_id=None,
        comparison_engine: GPUOCREngine | None = None,
    ):
        kind = recognition_kind(comparison_engine) if comparison_engine else stage
        query = self._job_versions(context, page_id, kind)
        if parent_id is not None:
            query = query.where(ArtifactVersion.parent_version_id == parent_id)
        async with self.database.transaction() as session:
            version_id = await session.scalar(query)
            if version_id:
                _, _, payload = await self._load(session, version_id, context.document_id)
                if (
                    stage != "recognition"
                    or payload["worker_attempt_id"] == context.attempt_id
                    or payload["data"]["status"] == "completed"
                ):
                    return payload
        return None

    async def publish(
        self,
        context,
        page_id,
        stage,
        data,
        parent_id=None,
        *,
        comparison_engine: GPUOCREngine | None = None,
    ):
        if stage not in {"recognition", "extraction"} or page_id not in context.page_ids:
            raise ServiceError(409, "Unsupported page or result stage")
        if comparison_engine and (
            stage != "recognition"
            or self.settings.ocr_node_compare_document_id != context.document_id
            or comparison_engine not in self.settings.ocr_node_compare_engines
        ):
            raise ServiceError(409, "OCR comparison is not configured for this document")
        kind = recognition_kind(comparison_engine) if comparison_engine else stage
        if stage == "recognition":
            parsed = PageOutcome.model_validate(data)
            if (
                parsed.source.ids.document_id != context.document_id
                or parsed.source.ids.page_id != page_id
            ):
                raise ServiceError(409, "OCR payload source differs")
            if comparison_engine and (
                parsed.attempts[-1].result.engine != f"gpu-node-{comparison_engine}"
            ):
                raise ServiceError(409, "OCR comparison result engine differs")
            data = parsed.model_dump(mode="json")
        else:
            from genealogy_extraction import ExtractionResult

            parsed = ExtractionResult.model_validate(data)
            if (
                parsed.request.document_id != context.document_id
                or parsed.request.page_id != page_id
                or parsed.request.input_version_id != parent_id
            ):
                raise ServiceError(409, "Extraction payload input differs")
            data = parsed.model_dump(mode="json")
        async with self.database.transaction() as session:
            # Serialize document writes while leaving the job row available to heartbeat.
            if await QueueRepository(session).lock_document(context.document_id) is None:
                raise LeaseLost()
            job, attempt, _ = await self.queue._read_owned(
                session, context.job_id, context.execution_token
            )
            if (
                attempt.id != context.attempt_id
                or job.document_id != context.document_id
                or (job.ocr_page_id is not None and job.ocr_page_id != page_id)
            ):
                raise ServiceError(409, "Processing identity mismatch")
            page = await session.get(DocumentPage, page_id)
            if page is None or page.document_id != context.document_id:
                raise ServiceError(404, "Document page not found")
            if stage == "recognition":
                original = await session.get(StoredFile, page.original_file_id)
                processing_id = stable_id(
                    context.attempt_id, page_id, *([comparison_engine] if comparison_engine else [])
                )
                if (
                    not original.mime_type.startswith("image/")
                    or data["source"]["image"]["sha256"] != original.sha256
                    or data["processing_id"] != processing_id
                    or data["source"]["image_id"] != stable_id("image", page_id)
                ):
                    raise ServiceError(409, "OCR payload original/processing identity differs")
                if parent_id is not None:
                    raise ServiceError(409, "OCR cannot replace a text correction")
            elif parent_id is None or (
                job.kind == "extraction" and parent_id not in (job.input_version_ids or [])
            ):
                raise ServiceError(409, "Extraction input is not authorized by this job")
            version_id = stable_id(context.attempt_id, page_id, kind)
            payload = {
                "schema_version": "1.0",
                "stage": stage,
                "document_id": context.document_id,
                "page_id": page_id,
                "job_id": context.job_id,
                "worker_attempt_id": context.attempt_id,
                "artifact_version_id": version_id,
                "input_version_id": parent_id,
                "data": data,
            }
            if comparison_engine:
                payload["comparison_engine"] = comparison_engine
            if parent_id:
                parent, _, parent_payload = await self._load(
                    session, parent_id, context.document_id
                )
                if stage == "extraction" and data["request"]["text"] != text_of(parent_payload):
                    raise ServiceError(409, "Extraction text differs from immutable input")
                if stage == "extraction":
                    for record in parsed.records:
                        continuation = record.continuation_of
                        if continuation is None:
                            continue
                        previous_page = continuation.source_ref.page_id
                        if previous_page not in context.page_ids:
                            raise ServiceError(409, "Continuation page is outside this job")
                        previous_id = await session.scalar(
                            self._job_versions(context, previous_page, "extraction")
                        )
                        if (
                            previous_id is None
                            and job.kind == "extraction"
                            and continuation.input_version_id in (job.input_version_ids or [])
                        ):
                            # A preceding page may have reused an identical
                            # extraction from an earlier job. Only accept
                            # the input explicitly frozen by this job.
                            reusable = await current_extraction(
                                session, previous_page, continuation.input_version_id
                            )
                            previous_id = (
                                reusable.id
                                if reusable
                                and reusable.parent_version_id == continuation.input_version_id
                                else None
                            )
                        if previous_id is None:
                            raise ServiceError(409, "Continuation has no previous extraction")
                        _, _, prior = await self._load(session, previous_id, context.document_id)
                        from genealogy_extraction import ExtractionResult

                        previous = ExtractionResult.model_validate(prior["data"])
                        matched = [
                            item
                            for item in previous.records
                            if item.id == record.id
                            and item.label == record.label
                            and (
                                item.record_type == record.record_type
                                or record.record_type == "unknown"
                            )
                            and item.marker.start == continuation.start
                            and item.marker.end == continuation.end
                        ]
                        if (
                            len(matched) != 1
                            or continuation.input_version_id != previous.request.input_version_id
                            or previous.request.source_id != parsed.request.source_id
                            or previous.request.page_number is None
                            or parsed.request.page_number != previous.request.page_number + 1
                            or continuation.source_ref.quote
                            != previous.request.text[continuation.start : continuation.end]
                        ):
                            raise ServiceError(
                                409,
                                "Continuation evidence differs from the prior frozen extraction",
                            )
                if parent.page_id != page_id:
                    raise ServiceError(409, "Input belongs to another page")
                if (
                    stage == "extraction"
                    and job.kind in {"integration", "recognition"}
                    and parent.artifact_kind not in {"correction", "source_text"}
                    and not (
                        parent.artifact_kind == "recognition"
                        and parent_payload["job_id"] == job.id
                        and (
                            parent.attempt_id == context.attempt_id
                            or parent_payload["data"]["status"] == "completed"
                        )
                    )
                ):
                    raise ServiceError(409, "Extraction input is not authorized by this job")
            document = await DocumentRepository(session).get(context.document_id)
            if stage == "extraction" and (
                (
                    parsed.request.document_type is not None
                    and parsed.request.document_type != document.kind
                )
                or (
                    parsed.request.page_number is not None
                    and parsed.request.page_number != page.page_number
                )
            ):
                raise ServiceError(409, "Extraction document type or page number differs")
            if (
                data["source"]["ids"]["source_id"]
                if stage == "recognition"
                else data["request"]["source_id"]
            ) != document.source_id:
                raise ServiceError(409, "Payload source id differs")
            original_text = (
                data["attempts"][-1]["result"]["recognized_text"]
                if stage == "recognition"
                else data["request"]["text"]
            )
            payload["page_snapshot"] = {
                "page_number": page.page_number,
                "archive_sheet": page.archive_sheet,
                "scan_number": page.scan_number,
                "document_description": document.description,
            }
            payload["source_snapshot"] = source_snapshot(document, original_text or "")
            if stage == "extraction" and job.kind == "extraction":
                # Reprocessing the same frozen text is a no-op when both
                # the validated result and source metadata are unchanged.
                # Never deduplicate OCR execution identity or changed NLP.
                reusable = await current_extraction(session, page_id, parent_id)
                if reusable is not None:
                    _, _, saved = await self._load(session, reusable.id, context.document_id)
                    from genealogy_extraction.compatibility import semantic_result

                    if semantic_result(saved["data"]) == semantic_result(payload["data"]) and all(
                        saved.get(key) == payload.get(key)
                        for key in ("page_snapshot", "source_snapshot")
                    ):
                        await self.queue._owned(session, context.job_id, context.execution_token)
                        return saved
            await self._record(
                session,
                version_id,
                context.document_id,
                page_id,
                kind,
                payload,
                attempt_id=context.attempt_id,
                parent_id=parent_id,
            )
            # Re-evaluate database-clock lease AFTER writing/flushing and before allowing commit.
            await self.queue._owned(session, context.job_id, context.execution_token)
            return payload

    async def inputs(self, session, document_id, explicit=None, *, allow_partial=False):
        pages = list(
            await session.scalars(
                select(DocumentPage.id)
                .where(DocumentPage.document_id == document_id)
                .order_by(DocumentPage.page_number)
            )
        )
        selected = {}
        if explicit:
            ids = explicit
        else:
            ids = list(
                await session.scalars(
                    text_versions()
                    .where(ArtifactVersion.document_id == document_id)
                    .with_only_columns(ArtifactVersion.id)
                )
            )
        for id in ids:
            v, _, p = await self._load(session, id, document_id)
            if v.page_id in selected:
                if explicit:
                    raise ServiceError(409, "Duplicate page inputs")
                continue
            text = text_of(p)
            if text is not None:
                selected[v.page_id] = id
            elif explicit:
                raise ServiceError(409, "Input contains no OCR text")
        if not selected or (not allow_partial and set(selected) != set(pages)):
            raise ServiceError(409, "A text version is required for every document page")
        return [selected[page] for page in pages if page in selected]

    async def correction(self, document_id, parent_id, body, authenticated_user_id):
        if body.editor_id is not None and body.editor_id != authenticated_user_id:
            raise ServiceError(403, "Correction author must match authenticated user")
        async with self.database.transaction() as session:
            if await QueueRepository(session).lock_document(document_id) is None:
                raise ServiceError(404, "Document not found")
            parent, file, payload = await self._load(session, parent_id, document_id)
            text_of(payload)
            if payload["data"].get("mime_type") in IMPORT_MIMES:
                raise ServiceError(409, "Исходный файл фиксируется при импорте")
            if file.sha256 != body.based_on_sha256:
                raise ServiceError(409, "Correction base checksum differs")
            user = await session.get(User, authenticated_user_id)
            if user is None or not user.is_active or user.role != "researcher":
                raise ServiceError(403, "An active researcher record is required")
            id = stable_id(document_id, body.correction_id)
            data = {
                "schema_version": "1.0",
                "stage": "correction",
                "document_id": document_id,
                "page_id": parent.page_id,
                "artifact_version_id": id,
                "input_version_id": parent_id,
                "data": {
                    "text": body.text,
                    "editor_id": user.id,
                    "based_on_sha256": body.based_on_sha256,
                },
            }
            data["source_snapshot"] = {**payload["source_snapshot"], "original_text": body.text}
            await self._record(
                session,
                id,
                document_id,
                parent.page_id,
                "correction",
                data,
                parent_id=parent_id,
                author_id=user.id,
            )
            return await self.dto(session, id)

    async def structured(self, document_id):
        async with self.database.transaction() as session:
            document = await DocumentRepository(session).get(document_id)
            if document is None:
                raise ServiceError(404, "Document not found")
            from genealogy_api.services.structured import StructuredReviewService

            reviews = StructuredReviewService(self)
            items = []
            for page in document.pages:
                text = await current_text_version(session, page.id)
                text_id = text.id if text else None
                row = await current_extraction(session, page.id, text_id)
                if row is None:
                    items.append({"page_id": page.id, "status": "not_extracted"})
                    continue
                _, file, payload = await self._load(session, row.id, document_id)
                review = await reviews.project(session, row, file, payload)
                data = payload["data"]
                items.append(
                    {
                        "page_id": page.id,
                        "status": "stale" if text_id != row.parent_version_id else "available",
                        "artifact_version_id": row.id,
                        "review": review,
                        "input_version_id": row.parent_version_id,
                        "source": payload["source_snapshot"],
                        "page": {
                            "id": page.id,
                            "document_id": document_id,
                            "page_number": page.page_number,
                            "original_text": data["request"]["text"],
                            "image_reference": f"/api/v1/documents/{document_id}/pages/{page.id}/image",
                            "archive_sheet": payload.get("page_snapshot", {}).get(
                                "archive_sheet", page.archive_sheet
                            ),
                            "scan_number": payload.get("page_snapshot", {}).get(
                                "scan_number", page.scan_number
                            ),
                        },
                        "mentions": data["mentions"],
                        "facts": data["facts"],
                    }
                )
            from genealogy_api.models import RelationRun
            from genealogy_api.services.relationships import RelationshipService

            run = await session.scalar(
                select(RelationRun)
                .where(RelationRun.document_id == document_id)
                .order_by(RelationRun.created_at.desc(), RelationRun.id)
                .limit(1)
            )
            relationship_state = "pending"
            if run:
                relationship_state = (
                    "current"
                    if await RelationshipService(self.database, self.settings).current(session, run)
                    else "stale"
                )
                batch = run.manifest.get("batch")
                if batch and relationship_state == "current":
                    # Every group commits independently. A current first group is
                    # useful evidence but does not establish a complete analysis.
                    completed = await session.scalar(
                        select(func.count())
                        .select_from(RelationRun)
                        .where(
                            RelationRun.document_id == document_id,
                            RelationRun.manifest["batch"]["plan"].as_string() == batch["plan"],
                        )
                    )
                    if completed != batch["total"]:
                        relationship_state = "pending"
            return {
                "schema_version": "1.0",
                "document_id": document_id,
                "relationships_status": relationship_state,
                "relationships_url": f"/api/v1/relationships?document_id={document_id}",
                "tree_status": "pending",
                "genealogy_status": "matching_available",
                "pipeline_status": "incomplete_module_c",
                "pages": items,
            }

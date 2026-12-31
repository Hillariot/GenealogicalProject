import logging
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload
from starlette.concurrency import run_in_threadpool

from genealogy_api.document_text import IMPORT_MIMES
from genealogy_api.file_storage import FileMetadata
from genealogy_api.models import Document, JobOutbox, ProcessingJob, ProcessingJobAttempt
from genealogy_api.processing import SAFE_ERRORS, LeaseLost
from genealogy_api.repositories.documents import DocumentRepository
from genealogy_api.repositories.queue import QueueRepository, aware
from genealogy_api.schemas.jobs import AttemptRead, JobRead
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.jobs import ProcessingJobService

logger = logging.getLogger(__name__)
SAFE_STAGES = {
    "pending",
    "awaiting_handler",
    "handler_running",
    "handler_error",
    "worker_interrupted",
    "recognition",
    "person_mentions",
    "extraction",
    "relationships",
    "structured_records",
    "genealogy_tree",
    "handler_completed",
}
DISPATCH_ERRORS = {
    "JOB_HISTORY_INCOMPLETE": "Job attempt history requires reconciliation",
    "REDIS_UNAVAILABLE": "Queue is temporarily unavailable",
    "SOURCE_NOT_FINALIZED": SAFE_ERRORS["SOURCE_NOT_FINALIZED"],
}


def semantic_outcome(status, progress):
    if not progress or progress.get("engine") not in {"4.0", "4.1", "4.2", "4.3"}:
        return None
    if status in {"queued", "running"}:
        return "processing"
    if progress.get("phase") == "partial":
        return "partial"
    if status == "failed":
        return "failed"
    if status == "completed":
        return "completed_with_review" if progress.get("needs_review") else "completed"
    return None


class JobQueueService:
    def __init__(self, database, storage, settings):
        self.database, self.storage, self.settings = database, storage, settings

    async def ready_sources(self, session, document_id, page_id=None):
        document = await DocumentRepository(session).get(document_id)
        if document is None:
            raise ServiceError(404, "Document not found")
        pages = [page for page in document.pages if page_id is None or page.id == page_id]
        if page_id is not None and not pages:
            raise ServiceError(404, "Document page not found")
        if not pages:
            raise ServiceError(409, "Document has no original pages")
        for page in pages:
            f = page.original_file
            meta = FileMetadata(f.storage_key, f.size_bytes, f.mime_type, f.sha256)
            if not await run_in_threadpool(self.storage.is_finalized, meta):
                raise ServiceError(409, "Original images are not finalized")
        return tuple(page.id for page in pages)

    async def _outbox(self, session, attempt, available):
        row = JobOutbox(attempt_id=attempt.id, available_at=available, next_publish_at=available)
        session.add(row)
        await session.flush()
        return row

    async def create_in_session(
        self,
        session,
        document_id,
        kind=None,
        *,
        automatic=False,
        input_version_ids=None,
        ocr_page_id=None,
        reuse_user_id=None,
    ):
        kind = kind or (
            "integration"
            if self.settings.processing_handler == "genealogy_api.pipeline:process"
            and (not automatic or self.settings.nlp_extraction_enabled)
            else "recognition"
        )
        document = await DocumentRepository(session).get(document_id)
        if document is None:
            raise ServiceError(404, "Document not found")
        if kind != "genealogy" and any(
            p.original_file.mime_type in IMPORT_MIMES for p in document.pages
        ):
            raise ServiceError(409, "Сведения уже сохранены при подтверждении импорта")
        if ocr_page_id is not None and any(
            p.id == ocr_page_id and not p.original_file.mime_type.startswith("image/")
            for p in document.pages
        ):
            raise ServiceError(415, "Для текстовой страницы распознавание скана не требуется")
        if document.source_id is None:
            from genealogy_api.services.results import stable_id

            document.source_id = stable_id("source", document_id)
        repository = QueueRepository(session)
        from genealogy_api.models import User

        actor = (
            reuse_user_id if reuse_user_id is not None else getattr(self.database, "user_id", None)
        )
        user = await session.get(User, actor) if actor else None
        actor = (
            actor
            if user is not None
            and user.is_active
            and user.role == "researcher"
            and (document.visibility == "shared" or document.owner_id == actor)
            else None
        )
        active = await repository.active(document_id)
        if active:
            if not automatic:
                raise ServiceError(409, "Document already has an active processing job")
            if active.reuse_user_id != actor:
                active.reuse_user_id = (
                    None  # Mixed/unknown automatic principals cannot share reuse.
                )
            if (
                active.status == "running"
                or active.ocr_page_id is not None
                or (
                    kind in {"integration", "recognition"}
                    and active.kind in {"extraction", "genealogy"}
                )
            ):
                active.rerun_requested = True
            else:
                if self.settings.auto_relationship_inference and kind == "extraction":
                    if active.kind == "genealogy":
                        from genealogy_api.services.results import ResultService

                        active.kind = "extraction"
                        active.input_version_ids = await ResultService(
                            self.database, self.settings
                        ).inputs(session, document_id, allow_partial=True)
                    elif active.kind == "extraction":
                        # Preserve explicitly frozen inputs; a follow-up will consume the correction.
                        active.rerun_requested = True
                _, attempt = await ProcessingJobService(session)._locked(active.id)
                existing = await session.scalar(
                    select(JobOutbox).where(JobOutbox.attempt_id == attempt.id)
                )
                if existing is None:
                    await self._outbox(session, attempt, await repository.now())
            return active
        job = await ProcessingJobService(session).create(document_id, kind)
        job.reuse_user_id = actor
        job.ocr_page_id = ocr_page_id
        if kind == "extraction":
            from genealogy_api.services.results import ResultService

            job.input_version_ids = await ResultService(self.database, self.settings).inputs(
                session, document_id, input_version_ids, allow_partial=automatic
            )
        if (
            kind in {"integration", "extraction"}
            and self.settings.nlp_extraction_mode == "semantic"
            and self.settings.qwen.semantic_pool
            and self.settings.qwen.semantic_version != "3.3.8"
        ):
            job.semantic_progress = {
                "phase": "segmentation",
                "engine": self.settings.qwen.semantic_version,
            }
            if self.settings.qwen.semantic_version in {"4.0", "4.1", "4.2", "4.3"}:
                from genealogy_extraction.semantic_v4 import CONTRACT
                from genealogy_extraction.semantic_v41 import enabled

                job.semantic_progress["engine_contract"] = CONTRACT
                job.semantic_progress["engine_pinned"] = True
                if enabled(self.settings.qwen):
                    job.semantic_progress["engine"] = "4.1"
        job.max_attempts = self.settings.processing_max_attempts
        job.created_at = await repository.now()
        job, attempt = await ProcessingJobService(session)._locked(job.id)
        attempt.created_at = job.created_at
        job.stage = attempt.stage = (
            "pending" if self.settings.processing_enabled else "awaiting_handler"
        )
        await self._outbox(session, attempt, await repository.now())
        return job

    def _dto(self, job, dispatch_error=None):
        attempts = list(job.attempts)

        def safe_error(attempt):
            return (
                SAFE_ERRORS.get(attempt.failure_code, "Processing failed")
                if attempt.status == "failed"
                else None
            )

        progress = job.semantic_progress
        if progress and "active_seconds" not in progress:
            progress = dict(
                progress,
                active_seconds=progress.get("elapsed_cycle", 0),
                active_seconds_partial=bool(
                    progress.get("active_seconds_partial")
                    or progress.get("history")
                    or progress.get("metrics_cycle", 0) > 1
                ),
            )
        if progress and progress.get("start") and job.status in {"running", "queued"}:
            from time import time

            progress = dict(progress, seconds=max(0, time() - progress["start"]))
        if progress and job.status == "failed":
            progress = dict(progress, exhausted_reason=self._semantic_limit(progress))
        return JobRead(
            id=job.id,
            document_id=job.document_id,
            kind=job.kind,
            status=job.status,
            stage=job.stage if job.stage in SAFE_STAGES else "unknown",
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
            error=(safe_error(attempts[-1]) if attempts else "Processing failed")
            if job.status == "failed"
            else None,
            semantic_progress=progress,
            semantic_source_version=progress.get("source_version")
            if progress and progress.get("engine") in {"4.0", "4.1", "4.2", "4.3"}
            else None,
            semantic_outcome=semantic_outcome(job.status, progress),
            relationship_progress=job.relationship_progress,
            attempt_count=len(attempts),
            max_attempts=job.max_attempts,
            processing_enabled=self.settings.processing_enabled,
            rerun_requested=job.rerun_requested,
            dispatch_error=DISPATCH_ERRORS.get(dispatch_error),
            attempts=[
                AttemptRead(
                    id=a.id,
                    attempt_number=a.attempt_number,
                    status=a.status,
                    stage=a.stage if a.stage in SAFE_STAGES else "unknown",
                    created_at=a.created_at,
                    started_at=a.started_at,
                    finished_at=a.finished_at,
                    error=safe_error(a),
                    failure_code=a.failure_code if a.failure_code in SAFE_ERRORS else None,
                )
                for a in attempts
            ],
        )

    async def request(self, document_id, kind, input_version_ids=None, *, ocr_page_id=None):
        if ocr_page_id is not None and kind != "recognition":
            raise ServiceError(409, "Page scope requires an OCR job")
        async with self.database.transaction() as session:
            repo = QueueRepository(session)
            if await repo.lock_document(document_id) is None:
                raise ServiceError(404, "Document not found")
            await self.ready_sources(session, document_id, ocr_page_id)
            job = await self.create_in_session(
                session,
                document_id,
                kind,
                input_version_ids=input_version_ids,
                ocr_page_id=ocr_page_id,
            )
            job = await repo.job(job.id)
            return self._dto(job)

    async def reuse_principal(self, job_id, token):
        from genealogy_api.models import User

        async with self.database.transaction() as session:
            job, _, _ = await self._owned(session, job_id, token)
            document = await DocumentRepository(session).get(job.document_id)
            user = await session.get(User, job.reuse_user_id) if job.reuse_user_id else None
            if (
                document is not None
                and user is not None
                and user.is_active
                and user.role == "researcher"
                and (document.visibility == "shared" or document.owner_id == user.id)
            ):
                return user.id
            return None

    async def get(self, job_id):
        async with self.database.transaction() as session:
            job = await QueueRepository(session).job(job_id)
            if job is None:
                raise ServiceError(404, "Processing job not found")
            if not job.attempts:
                return self._dto(job, "JOB_HISTORY_INCOMPLETE")
            outbox = await session.scalar(
                select(JobOutbox).where(JobOutbox.attempt_id == job.attempts[-1].id)
            )
            return self._dto(job, outbox.error_code if outbox else None)

    async def document_jobs(self, document_id):
        async with self.database.transaction() as session:
            if await session.get(Document, document_id) is None:
                raise ServiceError(404, "Document not found")
            jobs = list(
                await session.scalars(
                    select(ProcessingJob)
                    .where(ProcessingJob.document_id == document_id)
                    .order_by(ProcessingJob.created_at.desc(), ProcessingJob.id)
                    .limit(100)
                    .options(selectinload(ProcessingJob.attempts))
                )
            )
            latest_attempt_ids = [job.attempts[-1].id for job in jobs if job.attempts]
            errors = dict(
                (
                    await session.execute(
                        select(JobOutbox.attempt_id, JobOutbox.error_code).where(
                            JobOutbox.attempt_id.in_(latest_attempt_ids),
                            JobOutbox.error_code.is_not(None),
                        )
                    )
                ).all()
            )
            return [
                self._dto(
                    job,
                    errors.get(job.attempts[-1].id) if job.attempts else "JOB_HISTORY_INCOMPLETE",
                )
                for job in jobs
            ]

    async def _retry(self, session, job, now, *, delayed=True):
        await ProcessingJobService(session).retry(job.id)
        job, attempt = await ProcessingJobService(session)._locked(job.id)
        attempt.created_at = now
        if job.kind in {"recognition", "integration"} and job.ocr_page_id is None:
            # These attempts read all available pages and current corrections again.
            job.rerun_requested = False
        job.stage = attempt.stage = (
            "pending" if self.settings.processing_enabled else "awaiting_handler"
        )
        delay = (
            min(
                self.settings.retry_base_seconds * 2 ** (attempt.attempt_number - 2),
                self.settings.retry_max_seconds,
            )
            if delayed
            else 0
        )
        await self._outbox(session, attempt, now + timedelta(seconds=delay))
        return job

    def _semantic_limit(self, progress):
        pool = self.settings.qwen.semantic_pool
        reason = progress.get("exhausted_reason")
        if not pool or reason:
            return reason
        if progress.get("cycles", 0) >= pool.max_cycles:
            return "cycles"
        if progress.get("stalls", 0) >= pool.max_stalled_cycles:
            return "stalls"
        # A partially grounded candidate may still finish without a call.
        if progress.get("retry_pending", 0) or (
            "retry_pending" not in progress and progress.get("phase") == "partial"
        ):
            if progress.get("calls", 0) >= pool.max_job_calls:
                return "calls"
            if progress.get("tokens", 0) >= pool.max_job_tokens:
                return "tokens"
        return None

    async def retry(self, job_id):
        async with self.database.transaction() as session:
            repo = QueueRepository(session)
            existing = await repo.job(job_id)
            if existing is not None and not existing.attempts:
                raise ServiceError(409, "Job attempt history requires reconciliation")
            locked = await repo.lock_job(job_id)
            if locked is None:
                raise ServiceError(404, "Processing job not found")
            job, attempt = locked
            if job.status != "failed":
                raise ServiceError(409, "Only failed processing jobs can be retried")
            progress = job.semantic_progress
            relationship_retry = job.kind == "genealogy" or attempt.failure_code in {
                "RELATIONSHIPS_PARTIAL",
                "RELATIONSHIPS_CANCELLED",
            }
            if not relationship_retry and progress and (reason := self._semantic_limit(progress)):
                raise ServiceError(409, f"Semantic resource limit reached ({reason})")
            if attempt.attempt_number >= job.max_attempts:
                raise ServiceError(
                    409, "Attempt limit reached; create a new processing job to run again"
                )
            active = await repo.active(job.document_id)
            if active is not None and active.id != job.id:
                raise ServiceError(409, "Document already has an active processing job")
            await self.ready_sources(session, job.document_id, job.ocr_page_id)
            job = await self._retry(session, job, await repo.now(), delayed=False)
            if progress and not relationship_retry:
                job.semantic_progress = dict(progress, retry_epoch=attempt.attempt_number + 1)
            return self._dto(await repo.job(job.id))

    async def claim(self, delivery_id):
        if not self.settings.processing_enabled:
            return None
        async with self.database.transaction() as session:
            repo = QueueRepository(session)
            job_id = await repo.delivery_job_id(delivery_id)
            if job_id is None:
                return None
            locked = await repo.lock_job(job_id)
            if locked is None:
                return None
            job, attempt = locked
            outbox = await repo.delivery(delivery_id)
            now = await repo.now()
            if (
                outbox is None
                or job.status != "queued"
                or attempt.id != outbox.attempt_id
                or outbox.consumed_at is not None
                or aware(outbox.available_at) > now
            ):
                return None
            try:
                pages = await self.ready_sources(session, job.document_id, job.ocr_page_id)
            except ServiceError:
                outbox.error_code = "SOURCE_NOT_FINALIZED"
                return None
            if job.kind == "extraction" and job.input_version_ids:
                from genealogy_api.models import ArtifactVersion

                frozen = list(
                    await session.scalars(
                        select(ArtifactVersion.page_id).where(
                            ArtifactVersion.id.in_(job.input_version_ids),
                            ArtifactVersion.document_id == job.document_id,
                        )
                    )
                )
                pages = tuple(p for p in pages if p in frozen)
            await ProcessingJobService(session).start(job.id, "handler_running", now=now)
            token = uuid4().hex
            job.lease_token, job.heartbeat_at = token, now
            job.lease_expires_at = now + timedelta(seconds=self.settings.job_lease_seconds)
            # Preserve a queued extraction's deferred correction intent through claim.
            outbox.consumed_at, outbox.error_code = now, None
            await session.flush()
            logger.info("Processing started job=%s attempt=%s", job.id, attempt.id)
            return job.id, attempt.id, job.document_id, job.kind, pages, token

    @staticmethod
    def _require_lease(locked, token, now):
        if locked is None:
            raise LeaseLost()
        job, attempt = locked
        if (
            job.status != "running"
            or job.lease_token != token
            or job.lease_expires_at is None
            or aware(job.lease_expires_at) <= now
        ):
            raise LeaseLost()
        return job, attempt, now

    async def _owned(self, session, job_id, token):
        repo = QueueRepository(session)
        locked = await repo.lock_job(job_id)
        return self._require_lease(locked, token, await repo.now())

    async def _read_owned(self, session, job_id, token):
        """Check ownership under the caller's document lock. Fence again before commit."""
        repo = QueueRepository(session)
        now = await repo.now()
        job = await repo.job(job_id)
        locked = (job, job.attempts[-1]) if job is not None else None
        return self._require_lease(locked, token, now)

    async def heartbeat(self, job_id, token, stage=None):
        if stage is not None and stage not in SAFE_STAGES:
            raise ValueError("Unsupported stage")
        async with self.database.transaction() as session:
            repo = QueueRepository(session)
            if session.get_bind().dialect.name == "postgresql":
                # Publication holds the document lock while preparing results and indexes.
                # Renewal only changes the owned job and, for a stage report, its attempt.
                try:
                    locked = await repo.job_for_update(job_id)
                except LookupError:
                    raise LeaseLost() from None
                job, attempt, now = self._require_lease(locked, token, await repo.now())
            else:
                # SQLite uses the document's no-op UPDATE to serialize writes.
                job, attempt, now = await self._owned(session, job_id, token)
            job.heartbeat_at, job.lease_expires_at = (
                now,
                now + timedelta(seconds=self.settings.job_lease_seconds),
            )
            if stage is not None:
                job.stage = attempt.stage = stage

    async def _followup_kind(self, session, job):
        from genealogy_api.models import ArtifactVersion, DocumentPage, MatchingPage

        built_in = self.settings.processing_handler == "genealogy_api.pipeline:process"
        if self.settings.auto_process_uploads:
            if job.ocr_page_id is not None:
                return None  # Use the same default as an automatic upload.
            if built_in:
                missing_text = await session.scalar(
                    select(DocumentPage.id)
                    .outerjoin(MatchingPage, MatchingPage.page_id == DocumentPage.id)
                    .where(
                        DocumentPage.document_id == job.document_id, MatchingPage.text_id.is_(None)
                    )
                    .limit(1)
                )
                if missing_text is not None:
                    # Extraction freezes usable text only. New scans need an OCR pass first.
                    return "integration" if self.settings.nlp_extraction_enabled else "recognition"
        if self.settings.auto_relationship_inference:
            stale = await session.scalar(
                select(DocumentPage.id)
                .outerjoin(MatchingPage, MatchingPage.page_id == DocumentPage.id)
                .outerjoin(ArtifactVersion, ArtifactVersion.id == MatchingPage.extraction_id)
                .where(
                    DocumentPage.document_id == job.document_id,
                    or_(
                        MatchingPage.extraction_id.is_(None),
                        ArtifactVersion.parent_version_id != MatchingPage.text_id,
                    ),
                )
                .limit(1)
            )
            if stale:
                return "extraction"
            if not self.settings.nlp_extraction_enabled:
                return "genealogy"
        if built_in:
            return "integration" if self.settings.nlp_extraction_enabled else "recognition"
        return job.kind

    async def cancel_semantic(self, job_id):
        async with self.database.transaction() as session:
            repo = QueueRepository(session)
            locked = await repo.lock_job(job_id)
            if locked is None:
                raise ServiceError(404, "Processing job not found")
            job, attempt = locked
            relationships = job.stage == "relationships" or job.kind == "genealogy"
            if (not job.semantic_progress and not relationships) or job.status not in {
                "queued",
                "running",
            }:
                raise ServiceError(409, "No active semantic analysis")
            now = await repo.now()
            was_running = job.status == "running"
            if job.status == "queued":
                await ProcessingJobService(session).start(
                    job_id, "relationships" if relationships else "extraction", now=now
                )
            code = "RELATIONSHIPS_CANCELLED" if relationships else "SEMANTIC_CANCELLED"
            await ProcessingJobService(session).finish(job_id, now=now, error=SAFE_ERRORS[code])
            if relationships:
                job.relationship_progress = dict(job.relationship_progress or {}, phase="cancelled")
            else:
                job.semantic_progress = dict(job.semantic_progress, phase="cancelled")
                if was_running:
                    job.semantic_progress["active_seconds_partial"] = True
                if job.semantic_progress.get("start"):
                    job.semantic_progress["seconds"] = max(
                        0, aware(now).timestamp() - job.semantic_progress["start"]
                    )
            attempt.failure_code = code
            intent = await session.scalar(
                select(JobOutbox).where(JobOutbox.attempt_id == attempt.id)
            )
            intent.consumed_at = now
            await session.flush()
            return self._dto(await repo.job(job_id))

    async def continue_semantic(self, job_id, token):
        # Keep the existing attempt, but invalidate both the lease and old RQ delivery.
        async with self.database.transaction() as session:
            try:
                job, attempt, now = await self._owned(session, job_id, token)
            except LeaseLost:
                return False
            await self._continue_semantic(session, job, attempt, now)
            return True

    @staticmethod
    async def _continue_semantic(session, job, attempt, now):
        progress = dict(job.semantic_progress or {})
        baseline = [progress.get(k, 0) for k in ("completed", "extracted", "total", "checked")]
        stalls = progress.get("stalls", 0) + 1 if progress.get("baseline") == baseline else 0
        delay = min(60, 2 ** min(6, stalls)) if stalls else 0
        progress.update(
            stalls=stalls, baseline=baseline, phase="waiting" if stalls else "continuation"
        )
        job.semantic_progress = progress
        for row in (job, attempt):
            row.status = "queued"
            row.started_at = None
            row.stage = "extraction"
        job.lease_token = job.lease_expires_at = job.heartbeat_at = None
        intent = await session.scalar(select(JobOutbox).where(JobOutbox.attempt_id == attempt.id))
        intent.id = "id_" + uuid4().hex
        intent.consumed_at = intent.last_published_at = intent.error_code = None
        intent.available_at = intent.next_publish_at = now + timedelta(seconds=delay)

    async def finish(
        self,
        job_id,
        token,
        *,
        result=None,
        failure_code=None,
        transient=False,
        exhausted_reason=None,
    ):
        async with self.database.transaction() as session:
            try:
                job, attempt, now = await self._owned(session, job_id, token)
            except LeaseLost:
                logger.warning("Stale processing result ignored job=%s", job_id)
                return False
            await ProcessingJobService(session).finish(
                job.id, now=now, error=SAFE_ERRORS[failure_code] if failure_code else None
            )
            if job.semantic_progress:
                job.semantic_progress = dict(
                    job.semantic_progress,
                    phase="completed"
                    if not failure_code
                    else "partial"
                    if failure_code == "EXTRACTION_PARTIAL"
                    else "interrupted",
                )
                if job.semantic_progress.get("start"):
                    job.semantic_progress["seconds"] = max(
                        0, aware(now).timestamp() - job.semantic_progress["start"]
                    )
                if exhausted_reason:
                    job.semantic_progress["exhausted_reason"] = exhausted_reason
                if not failure_code:
                    from sqlalchemy import delete

                    from genealogy_api.models import SemanticUnit

                    await session.execute(delete(SemanticUnit).where(SemanticUnit.job_id == job.id))
            if not failure_code:
                job.stage = attempt.stage = result.stage
            attempt.failure_code = failure_code
            if failure_code and transient and attempt.attempt_number < job.max_attempts:
                await self._retry(session, job, now)
            elif job.rerun_requested and (
                self.settings.auto_process_uploads or self.settings.auto_relationship_inference
            ):
                job.rerun_requested = False
                await (
                    session.flush()
                )  # Retire the active unique-index entry before follow-up creation.
                followup = await self._followup_kind(session, job)
                await self.create_in_session(
                    session,
                    job.document_id,
                    followup,
                    automatic=True,
                    reuse_user_id=job.reuse_user_id,
                )
            logger.info("Processing outcome job=%s code=%s", job.id, failure_code or "completed")
            return True

    async def recover(self, limit=50):
        async with self.database.transaction() as session:
            repo = QueueRepository(session)
            now = await repo.now()
            managed = select(ProcessingJobAttempt.job_id).join(
                JobOutbox, JobOutbox.attempt_id == ProcessingJobAttempt.id
            )
            ids = list(
                await session.scalars(
                    select(ProcessingJob.id)
                    .where(
                        ProcessingJob.status == "running",
                        ProcessingJob.id.in_(managed),
                        or_(
                            ProcessingJob.lease_expires_at.is_(None),
                            ProcessingJob.lease_expires_at <= now,
                        ),
                    )
                    .limit(limit)
                )
            )
        recovered = 0
        for job_id in ids:
            async with self.database.transaction() as session:
                repo = QueueRepository(session)
                locked = await repo.lock_job(job_id)
                if locked is None:
                    continue
                job, attempt = locked
                now = await repo.now()
                if job.status != "running" or (
                    job.lease_expires_at and aware(job.lease_expires_at) > now
                ):
                    continue
                pool = self.settings.qwen.semantic_pool
                if job.semantic_progress and pool:
                    # A lost delivery is recoverable on the same user attempt.
                    # The next delivery is still subject to the persisted guards.
                    progress = dict(job.semantic_progress, active_seconds_partial=True)
                    job.semantic_progress = progress
                    reason = self._semantic_limit(progress)
                    if reason in ("cycles", "stalls"):
                        code = "SEMANTIC_EXHAUSTED"
                        await ProcessingJobService(session).finish(
                            job.id, now=now, error=SAFE_ERRORS[code]
                        )
                        attempt.failure_code = code
                        job.semantic_progress = dict(
                            progress, phase="interrupted", exhausted_reason=reason
                        )
                        if progress.get("start"):
                            job.semantic_progress["seconds"] = max(
                                0, aware(now).timestamp() - progress["start"]
                            )
                    else:
                        await self._continue_semantic(session, job, attempt, now)
                    recovered += 1
                    continue
                await ProcessingJobService(session).finish(
                    job.id, error=SAFE_ERRORS["WORKER_INTERRUPTED"], now=now
                )
                attempt.failure_code = "WORKER_INTERRUPTED"
                if attempt.attempt_number < job.max_attempts:
                    await self._retry(session, job, now)
                recovered += 1
        return recovered

    async def dispatch_once(self, transport, limit=50):
        await self.recover(limit)
        if not self.settings.processing_enabled:
            return 0
        async with self.database.transaction() as session:
            now = await QueueRepository(session).now()
            ids = list(
                await session.scalars(
                    select(JobOutbox.id)
                    .where(
                        JobOutbox.consumed_at.is_(None),
                        JobOutbox.next_publish_at <= now,
                        JobOutbox.available_at <= now,
                    )
                    .order_by(JobOutbox.created_at)
                    .limit(limit)
                )
            )
        published = 0
        for delivery_id in ids:
            async with self.database.transaction() as session:
                repo = QueueRepository(session)
                job_id = await repo.delivery_job_id(delivery_id)
                if job_id is None:
                    continue
                job, attempt = await repo.lock_job(job_id)
                outbox = await repo.delivery(delivery_id)
                now = await repo.now()
                if (
                    outbox is None
                    or outbox.consumed_at is not None
                    or aware(outbox.next_publish_at) > now
                ):
                    continue
                if job.status != "queued" or outbox.attempt_id != attempt.id:
                    outbox.consumed_at = now
                    continue
                outbox.next_publish_at = now + timedelta(
                    seconds=self.settings.outbox_redelivery_seconds
                )
                try:
                    await self.ready_sources(session, job.document_id, job.ocr_page_id)
                except ServiceError:
                    outbox.error_code = "SOURCE_NOT_FINALIZED"
                    continue
                outbox.publication_count += 1
                try:
                    await run_in_threadpool(
                        transport.publish, delivery_id, outbox.publication_count
                    )
                except Exception as exc:
                    outbox.error_code = "REDIS_UNAVAILABLE"
                    logger.warning("Queue publication deferred (%s)", type(exc).__name__)
                else:
                    outbox.error_code, outbox.last_published_at = None, now
                    published += 1
        return published

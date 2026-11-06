from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from genealogy_api.models import ProcessingJob, ProcessingJobAttempt


class InvalidJobTransition(ValueError):
    pass


class ProcessingJobService:
    """Metadata transitions only; never dispatches work or commits the caller's transaction."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, document_id: str, kind: str) -> ProcessingJob:
        job = ProcessingJob(document_id=document_id, kind=kind, status="queued", stage="pending")
        self.session.add(job)
        await self.session.flush()
        self.session.add(
            ProcessingJobAttempt(
                document_id=document_id,
                job_id=job.id,
                attempt_number=1,
                status="queued",
                stage="pending",
            )
        )
        await self.session.flush()
        return job

    async def _locked(self, job_id: str) -> tuple[ProcessingJob, ProcessingJobAttempt]:
        job = await self.session.scalar(
            select(ProcessingJob)
            .where(ProcessingJob.id == job_id)
            .with_for_update()
            .options(selectinload(ProcessingJob.attempts))
            .execution_options(populate_existing=True)
        )
        if job is None:
            raise LookupError("Processing job not found")
        return job, job.attempts[-1]

    async def start(self, job_id: str, stage: str) -> ProcessingJob:
        job, attempt = await self._locked(job_id)
        if job.status != "queued":
            raise InvalidJobTransition("Only queued jobs can start")
        now = datetime.now(UTC)
        for row in (job, attempt):
            row.status, row.stage, row.started_at = "running", stage, now
        await self.session.flush()
        return job

    async def finish(self, job_id: str, *, error: str | None = None) -> ProcessingJob:
        job, attempt = await self._locked(job_id)
        if job.status != "running":
            raise InvalidJobTransition("Only running jobs can finish")
        now = datetime.now(UTC)
        for row in (job, attempt):
            row.status = "failed" if error is not None else "completed"
            row.finished_at, row.error = now, error
        await self.session.flush()
        return job

    async def retry(self, job_id: str) -> ProcessingJob:
        job, attempt = await self._locked(job_id)
        if job.status not in {"failed", "completed"}:
            raise InvalidJobTransition("Only finished jobs can be retried")
        self.session.add(
            ProcessingJobAttempt(
                document_id=job.document_id,
                job_id=job.id,
                attempt_number=attempt.attempt_number + 1,
                status="queued",
                stage="pending",
            )
        )
        job.status, job.stage = "queued", "pending"
        job.started_at = job.finished_at = job.error = None
        await self.session.flush()
        return job

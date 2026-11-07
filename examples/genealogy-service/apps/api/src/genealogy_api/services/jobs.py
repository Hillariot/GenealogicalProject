from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from genealogy_api.models import ProcessingJob, ProcessingJobAttempt
from genealogy_api.repositories.queue import QueueRepository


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
        return await QueueRepository(self.session).job_for_update(job_id)

    async def start(self, job_id: str, stage: str, *, now: datetime | None = None) -> ProcessingJob:
        job, attempt = await self._locked(job_id)
        if job.status != "queued":
            raise InvalidJobTransition("Only queued jobs can start")
        now = now or datetime.now(UTC)
        for row in (job, attempt):
            row.status, row.stage, row.started_at = "running", stage, now
        await self.session.flush()
        return job

    async def finish(
        self, job_id: str, *, error: str | None = None, now: datetime | None = None
    ) -> ProcessingJob:
        job, attempt = await self._locked(job_id)
        if job.status != "running":
            raise InvalidJobTransition("Only running jobs can finish")
        now = now or datetime.now(UTC)
        for row in (job, attempt):
            row.status = "failed" if error is not None else "completed"
            row.finished_at, row.error = now, error
        job.lease_token = job.lease_expires_at = job.heartbeat_at = None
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
        job.lease_token = job.lease_expires_at = job.heartbeat_at = None
        await self.session.flush()
        return job

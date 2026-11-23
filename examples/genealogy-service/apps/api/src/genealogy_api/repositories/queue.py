from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from genealogy_api.models import JobOutbox, ProcessingJob, ProcessingJobAttempt


def aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class QueueRepository:
    def __init__(self, session):
        self.session = session

    async def now(self):
        if self.session.get_bind().dialect.name == "postgresql":
            return aware(await self.session.scalar(select(func.clock_timestamp())))
        return datetime.now(UTC)

    async def lock_document(self, document_id):
        from genealogy_api.repositories.documents import DocumentRepository

        return await DocumentRepository(self.session).lock_document(document_id)

    async def lock_job(self, job_id):
        document_id = await self.session.scalar(
            select(ProcessingJob.document_id).where(ProcessingJob.id == job_id)
        )
        if document_id is None:
            return None
        if await self.lock_document(document_id) is None:
            return None
        return await self.job_for_update(job_id)

    async def active(self, document_id):
        return await self.session.scalar(
            select(ProcessingJob)
            .where(
                ProcessingJob.document_id == document_id,
                ProcessingJob.status.in_(["queued", "running"]),
            )
            .with_for_update()
        )

    async def delivery_job_id(self, delivery_id):
        return await self.session.scalar(
            select(ProcessingJobAttempt.job_id)
            .join(JobOutbox, JobOutbox.attempt_id == ProcessingJobAttempt.id)
            .where(JobOutbox.id == delivery_id)
        )

    async def delivery(self, delivery_id):
        return await self.session.scalar(
            select(JobOutbox)
            .where(JobOutbox.id == delivery_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def job(self, job_id):
        return await self.session.scalar(
            select(ProcessingJob)
            .where(ProcessingJob.id == job_id)
            .options(selectinload(ProcessingJob.attempts))
            .execution_options(populate_existing=True)
        )

    async def job_for_update(self, job_id):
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

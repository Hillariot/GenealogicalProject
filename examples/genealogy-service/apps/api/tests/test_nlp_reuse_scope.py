"""Portable scope tests: actual DB transactions, no file/model transport."""

from dataclasses import replace
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import pytest
from genealogy_api.config import Settings
from genealogy_api.document_access import AccessibleDatabase
from genealogy_api.models import Document, NLPCacheEntry, ProcessingJob, ProcessingJobAttempt, User
from genealogy_api.processing import HandlerResult, LeaseLost, ProcessingContext
from genealogy_api.repositories.queue import QueueRepository
from genealogy_api.services.jobs import ProcessingJobService
from genealogy_api.services.nlp_cache import CacheBuffer, ManagedNLPCache
from genealogy_api.services.queue import JobQueueService
from sqlalchemy import func, select
from test_database import empty_store as empty_store
from test_database import run_case
from test_database import store as store

KEY = "a" * 64 + "/" + "b" * 64 + ".json"


async def setup(database):
    async with database.transaction() as s:
        s.add_all([User(id=u, login=u, role="researcher") for u in ("alice", "bob")])
        await s.flush()
        s.add(
            Document(id="doc", title="Source", kind="other", owner_id="alice", visibility="shared")
        )
    settings = Settings(postgres_password="test", _env_file=None, auto_process_uploads=True)
    scoped = JobQueueService(AccessibleDatabase(database, "alice"), None, settings)
    async with scoped.database.transaction() as s:
        job = await scoped.create_in_session(s, "doc", "integration", automatic=True)
        assert job.reuse_user_id == "alice"
        job_id = job.id
    queue = JobQueueService(database, None, settings)

    async def activate():
        async with database.transaction() as s:
            now = await QueueRepository(s).now()
            job = await ProcessingJobService(s).start(job_id, "extraction", now=now)
            job.lease_token = "token"
            job.lease_expires_at = now + timedelta(seconds=120)
            attempt = await s.scalar(
                select(ProcessingJobAttempt)
                .where(ProcessingJobAttempt.job_id == job_id)
                .order_by(ProcessingJobAttempt.attempt_number.desc())
            )

        async def stage(_):
            pass

        return ProcessingContext(
            job_id,
            attempt.id,
            "doc",
            "integration",
            (),
            "token",
            None,
            stage,
            reuse_user_id=await queue.reuse_principal(job_id, "token"),
        )

    return queue, settings, job_id, activate


def test_scope_survives_retry_and_automatic_followup(store):
    async def action(database):
        queue, _, job_id, activate = await setup(database)
        assert (await activate()).reuse_user_id == "alice"
        assert await queue.finish(job_id, "token", failure_code="HANDLER_TEMPORARY", transient=True)
        assert (await activate()).reuse_user_id == "alice"
        async with database.transaction() as s:
            job = await queue.create_in_session(
                s, "doc", "integration", automatic=True, reuse_user_id="alice"
            )
            assert job.reuse_user_id == "alice" and job.rerun_requested
        assert await queue.finish(
            job_id, "token", result=HandlerResult(completed=True, stage="extraction")
        )
        async with database.transaction() as s:
            job = await s.scalar(select(ProcessingJob).where(ProcessingJob.status == "queued"))
            assert job.id != job_id and job.reuse_user_id == "alice"
            mixed = await queue.create_in_session(
                s, "doc", "integration", automatic=True, reuse_user_id="bob"
            )
            assert mixed.reuse_user_id is None

    run_case(store, action)


def test_cache_hard_scope_cancel_lease_and_invalidation(store):
    async def action(database):
        queue, settings, job_id, activate = await setup(database)
        context = await activate()
        cache = ManagedNLPCache(SimpleNamespace(database=database, settings=settings, queue=queue))
        buffer = CacheBuffer()
        buffer.write(KEY, {"source": "verified"})
        assert await cache.commit(context, "c" * 64, buffer)
        assert (await cache.snapshot(context, "c" * 64)).read(KEY) == {"source": "verified"}
        assert not await cache.commit(replace(context, reuse_user_id="bob"), "c" * 64, buffer)
        with pytest.raises(FileNotFoundError):
            (await cache.snapshot(replace(context, reuse_user_id="bob"), "c" * 64)).read(KEY)
        cancelled = Event()
        cancelled.set()
        with pytest.raises(LeaseLost):
            await cache.commit(context, "c" * 64, buffer, cancelled)
        with pytest.raises(LeaseLost):
            await cache.commit(replace(context, execution_token="stale"), "c" * 64, buffer)
        with pytest.raises(FileNotFoundError):
            (await cache.snapshot(context, "d" * 64)).read(KEY)
        async with database.transaction() as s:
            assert await s.scalar(select(func.count()).select_from(NLPCacheEntry)) == 0
            (await s.get(ProcessingJob, job_id)).reuse_user_id = None
        assert await queue.reuse_principal(job_id, "token") is None
        assert not await cache.commit(replace(context, reuse_user_id=None), "d" * 64, buffer)

    run_case(store, action)


def test_cache_access_rechecked_after_private_transfer_or_user_revocation(store):
    async def action(database):
        queue, settings, _, activate = await setup(database)
        context = await activate()
        cache = ManagedNLPCache(SimpleNamespace(database=database, settings=settings, queue=queue))
        buffer = CacheBuffer()
        buffer.write(KEY, {"source": "alice-private-response"})
        assert await cache.commit(context, "c" * 64, buffer)
        async with AccessibleDatabase(database, "bob").transaction() as s:
            # Even a shared document does not grant Bob access to Alice's response cache.
            assert list(await s.scalars(select(NLPCacheEntry))) == []
        async with database.transaction() as s:
            document = await s.get(Document, "doc")
            document.visibility, document.owner_id = "private", "bob"
        snapshot = await cache.snapshot(context, "c" * 64)
        assert not snapshot.authorized and not snapshot.entries
        assert not await cache.commit(context, "c" * 64, buffer)
        async with database.transaction() as s:
            document = await s.get(Document, "doc")
            document.visibility, document.owner_id = "shared", "alice"
            (await s.get(User, "alice")).is_active = False
        assert not (await cache.snapshot(context, "c" * 64)).authorized
        assert not await cache.commit(context, "c" * 64, buffer)

    run_case(store, action)

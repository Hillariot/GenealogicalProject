"""Bounded DB-backed NLP responses using the existing document lock and job fencing."""

import copy
import json
import re
from datetime import timedelta

from sqlalchemy import delete, select

from genealogy_api.models import Document, NLPCacheEntry, User
from genealogy_api.processing import LeaseLost
from genealogy_api.repositories.queue import QueueRepository

KEY = re.compile(r"[0-9a-f]{64}/[0-9a-f]{64}\.json")


class CacheBuffer:
    """A page thread only stages writes; it never commits durable data."""

    def __init__(self, entries=None, max_bytes=1048576):
        self.entries = copy.deepcopy(entries or {})
        self.changes = {}
        self.max_bytes = max_bytes
        self.authorized = False

    def _key(self, key):
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise ValueError("Invalid cache key")
        return key

    def read(self, key):
        key = self._key(key)
        value = self.changes.get(key, self.entries.get(key))
        if value is None:
            raise FileNotFoundError(key)
        return copy.deepcopy(value)

    def write(self, key, value):
        key = self._key(key)
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        # The buffer is bounded too, including a long page before its DB flush.
        if (
            len(encoded)
            + sum(
                len(json.dumps(v).encode())
                for k, v in self.changes.items()
                if v is not None and k != key
            )
            > self.max_bytes
        ):
            return
        self.changes[key] = copy.deepcopy(value)

    def path(self, key):
        key = self._key(key)
        buffer = self

        class Entry:
            def unlink(self, missing_ok=False):
                buffer.changes[key] = None

        return Entry()


class ManagedNLPCache:
    def __init__(self, results):
        self.database, self.settings, self.queue = results.database, results.settings, results.queue

    async def _scope(self, session, context):
        if not context.reuse_user_id:
            return False
        repo = QueueRepository(session)
        if await repo.lock_document(context.document_id) is None:
            raise LeaseLost()
        job, _, _ = await self.queue._owned(session, context.job_id, context.execution_token)
        document = await session.get(Document, context.document_id)
        actor = await session.get(User, context.reuse_user_id, with_for_update=True)
        return (
            job.reuse_user_id == context.reuse_user_id
            and actor is not None
            and actor.is_active
            and actor.role == "researcher"
            and document is not None
            and (document.visibility == "shared" or document.owner_id == actor.id)
        )

    async def snapshot(self, context, snapshot_id):
        entries = {}
        async with self.database.transaction() as session:
            if not await self._scope(session, context):
                return CacheBuffer(max_bytes=self.settings.nlp_cache_max_bytes)
            now = await QueueRepository(session).now()
            await session.execute(
                delete(NLPCacheEntry).where(
                    NLPCacheEntry.document_id == context.document_id,
                    NLPCacheEntry.user_id == context.reuse_user_id,
                    (NLPCacheEntry.snapshot_id != snapshot_id) | (NLPCacheEntry.expires_at <= now),
                )
            )
            rows = list(
                await session.scalars(
                    select(NLPCacheEntry)
                    .where(
                        NLPCacheEntry.document_id == context.document_id,
                        NLPCacheEntry.user_id == context.reuse_user_id,
                        NLPCacheEntry.snapshot_id == snapshot_id,
                        NLPCacheEntry.expires_at > now,
                    )
                    .order_by(NLPCacheEntry.updated_at.desc())
                    .limit(self.settings.nlp_cache_max_entries)
                )
            )
            total = 0
            for row in rows:
                total += row.size_bytes
                if total <= self.settings.nlp_cache_max_bytes:
                    entries[row.cache_key] = row.payload
        buffer = CacheBuffer(entries, self.settings.nlp_cache_max_bytes)
        buffer.authorized = True
        return buffer

    async def commit(self, context, snapshot_id, buffer, cancelled=None):
        def check():
            if cancelled is not None and cancelled.is_set():
                raise LeaseLost()

        check()
        async with self.database.transaction() as session:
            if not await self._scope(session, context):
                return False
            check()
            now = await QueueRepository(session).now()
            for key, value in buffer.changes.items():
                key = buffer._key(key)
                identity = (context.document_id, context.reuse_user_id, key)
                row = await session.get(NLPCacheEntry, identity)
                if value is None:
                    if row is not None:
                        await session.delete(row)
                    continue
                size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
                if size > self.settings.nlp_cache_max_bytes:
                    continue
                if row is None:
                    row = NLPCacheEntry(
                        document_id=context.document_id,
                        user_id=context.reuse_user_id,
                        cache_key=key,
                    )
                    session.add(row)
                row.snapshot_id, row.payload, row.size_bytes = (
                    snapshot_id,
                    copy.deepcopy(value),
                    size,
                )
                row.updated_at = now
                row.expires_at = now + timedelta(seconds=self.settings.nlp_cache_ttl_seconds)
            await session.flush()
            rows = list(
                await session.scalars(
                    select(NLPCacheEntry)
                    .where(
                        NLPCacheEntry.document_id == context.document_id,
                        NLPCacheEntry.user_id == context.reuse_user_id,
                    )
                    .order_by(NLPCacheEntry.updated_at.desc(), NLPCacheEntry.cache_key)
                )
            )
            total = 0
            for index, row in enumerate(rows):
                total += row.size_bytes
                if (
                    index >= self.settings.nlp_cache_max_entries
                    or total > self.settings.nlp_cache_max_bytes
                ):
                    await session.delete(row)
            await session.flush()
            check()
            await self.queue._owned(session, context.job_id, context.execution_token)
        return True

    async def cleanup(self, limit=100):
        async with self.database.transaction() as session:
            now = await QueueRepository(session).now()
            expired = list(
                await session.scalars(
                    select(NLPCacheEntry).where(NLPCacheEntry.expires_at <= now).limit(limit)
                )
            )
            for row in expired:
                await session.delete(row)

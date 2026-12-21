"""Bridge the synchronous scheduler to short lease-checked Worker transactions."""

import asyncio
from copy import deepcopy
from time import monotonic, time

from genealogy_extraction.semantic_queue import endpoint_id
from genealogy_extraction.semantic_resume import SemanticExhausted
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from genealogy_api.models import SemanticAdmission, SemanticUnit
from genealogy_api.processing import LeaseLost, TransientProcessingError
from genealogy_api.repositories.queue import QueueRepository, aware


class SemanticStore:
    def __init__(self, context, config, deadline):
        self.context = context
        self.loop = asyncio.get_running_loop()
        self.deadline = deadline
        self.config = config
        self.key = None
        self.enabled = True
        self.hosts = {endpoint_id(p) for p in config.endpoints}

    def seconds_left(self):
        return max(0, self.deadline - monotonic())

    def transact(self, action):
        if not self.enabled:
            raise LeaseLost()
        return self._wait(self.execute(action))

    def _wait(self, coroutine):
        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        except RuntimeError as error:
            coroutine.close()
            raise LeaseLost() from error
        try:
            return future.result(timeout=15)
        except (TimeoutError, SQLAlchemyError) as error:
            future.cancel()
            raise TransientProcessingError() from error

    async def execute(self, action):
        ctx = self.context
        async with ctx.results.database.transaction() as session:
            queue = ctx.results.queue
            job, attempt, now = await queue._owned(session, ctx.job_id, ctx.execution_token)
            if (
                job.document_id != ctx.document_id
                or attempt.id != ctx.attempt_id
                or not self.enabled
            ):
                raise LeaseLost()
            data = dict(job.semantic_progress or {})
            result = await action(session, data, now)
            if data != job.semantic_progress:
                job.semantic_progress = data
            await session.flush()
            if (
                not self.enabled
                or aware(job.lease_expires_at) <= await QueueRepository(session).now()
            ):
                raise LeaseLost()
            return result

    async def _admission(self, session, change):
        record = await session.get(SemanticAdmission, 1, with_for_update=True)
        state = deepcopy(record.state)
        value = change(state)
        if state != record.state:
            record.state = state
        return value

    def release_ticket(self, host, ticket, finish):
        # A delivery may have ended while HTTP was draining. Release is
        # fenced by Admission.release's live ticket, independently of job
        # ownership. Never give this path access to job or unit writes.
        def guarded(state):
            slot = state.get("slots", {}).get(host, {})
            if (
                host not in self.hosts
                or not ticket
                or slot.get("owner") != ticket
                or slot.get("until", 0) <= time()
            ):
                return False
            return finish({"slots": {host: slot}})

        async def release():
            async with self.context.results.database.transaction() as session:
                return await self._admission(session, guarded)

        return self._wait(release())

    def update(self, key, change, ttl=0):
        # A Redis flush must never turn an uncertain generation into a free slot.
        if key != "pool" or ttl:
            raise ValueError("Unexpected scheduler key")

        async def apply(session, data, now):
            return await self._admission(session, change)

        return self.transact(apply)

    def open(self, key):
        self.key = key

        async def restore(session, data, now):
            job = self.context.job_id
            rows = dict(
                (
                    await session.execute(
                        select(SemanticUnit.unit, SemanticUnit.payload).where(
                            SemanticUnit.job_id == job, SemanticUnit.fingerprint == key
                        )
                    )
                ).all()
            )
            if data.get("key") != key:
                for name in (
                    "completed",
                    "extracted",
                    "covered",
                    "total",
                    "facts",
                    "links",
                    "candidates",
                    "stalls",
                    "baseline",
                    "checked",
                    "checked_people",
                    "checked_claims",
                    "mass_absent",
                    "reason_counts",
                    "mentions",
                    "final_mentions",
                    "final_facts",
                    "final_links",
                    "restored",
                ):
                    data.pop(name, None)
                data["key"] = key
            if (
                data.get("cycles", 0) >= self.config.max_cycles
                or data.get("stalls", 0) >= self.config.max_stalled_cycles
            ):
                raise SemanticExhausted()
            data["phase"] = "restoring"
            data.setdefault("start", aware(now).timestamp())
            data["cycles"] = data.get("cycles", 0) + 1
            data["baseline"] = [
                data.get(k, 0) for k in ("completed", "extracted", "total", "checked")
            ]
            return rows.pop("plan", None), list(rows.values())

        return self.transact(restore)

    def reserve(self, tokens, role):
        async def charge(session, data, now):
            calls = data.get("calls", 0) + 1
            total = data.get("tokens", 0) + tokens
            if calls > self.config.max_job_calls or total > self.config.max_job_tokens:
                raise SemanticExhausted()
            data.update(
                calls=calls, tokens=total, phase="review" if role == "review" else "extraction"
            )

        self.transact(charge)

    def save(self, rows, plan, progress):
        async def save(session, data, now):
            if plan is not None:
                rows["plan"] = plan
            for unit, payload in rows.items():
                identity = (self.context.job_id, self.key, unit)
                row = await session.get(SemanticUnit, identity)
                if row is None:
                    session.add(
                        SemanticUnit(
                            job_id=identity[0], fingerprint=self.key, unit=unit, payload=payload
                        )
                    )
                else:
                    row.payload = payload
            # Keep one bounded numeric summary per cycle. No source or HTTP data.
            if data.get("metrics") and data.get("metrics_cycle") != data["cycles"]:
                data["history"] = [*data.get("history", [])[-31:], data["metrics"]]
            data["metrics_cycle"] = data["cycles"]
            data.update(progress)
            if data.get("baseline") == [
                data.get(k, 0) for k in ("completed", "extracted", "total", "checked")
            ]:
                data.setdefault("stalls", 0)
            else:
                data["stalls"] = 0
            data["seconds"] = max(0, aware(now).timestamp() - data["start"])
            admission = await session.get(SemanticAdmission, 1)
            slots = admission.state.get("slots", {})
            data["available"] = sum(
                not (
                    slot.get("dirty")
                    or slot.get("owner")
                    or slot.get("until", 0) > aware(now).timestamp()
                )
                for host in self.hosts
                for slot in [slots.get(host, {})]
            )

        self.transact(save)

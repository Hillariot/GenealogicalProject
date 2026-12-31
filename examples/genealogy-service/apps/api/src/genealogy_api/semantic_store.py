"""Bridge the synchronous scheduler to short lease-checked Worker transactions."""

import asyncio
from copy import deepcopy
from hashlib import sha256
from time import monotonic, time
from uuid import uuid4

from genealogy_extraction.semantic_queue import endpoint_id
from genealogy_extraction.semantic_resume import SemanticExhausted
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from genealogy_api.models import ProcessingJob, SemanticAdmission, SemanticUnit
from genealogy_api.processing import LeaseLost, TransientProcessingError
from genealogy_api.repositories.queue import QueueRepository, aware


class SemanticStore:
    def __init__(self, context, config, deadline):
        self.context = context
        self.loop = asyncio.get_running_loop()
        self.deadline = deadline
        self.started = monotonic()
        self.config = config
        self.key = None
        self.enabled = True
        self.scope = uuid4().hex
        self.drained = asyncio.Event()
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

    @staticmethod
    def _quarantine(slot):
        # Preserve the operation pin. Only an exclusive /slots probe can
        # return the physical endpoint to the pool.
        slot.update(owner=None, until=0, dirty=True, probing=False)
        slot.pop("delivery", None)

    async def close(self):
        self.enabled = False

        def detach(state):
            pending = False
            for slot in state.get("slots", {}).values():
                delivery = slot.get("delivery", {})
                if delivery.get("scope") != self.scope:
                    continue
                if slot.get("writing"):
                    delivery["retired"] = True
                    pending = True
                else:
                    self._quarantine(slot)
            return pending

        async with self.context.results.database.transaction() as session:
            pending = await self._admission(session, detach)
        if pending:
            # Keep the transaction bridge alive briefly for responses
            # already arriving while the delivery is being cancelled.
            try:
                await asyncio.wait_for(self.drained.wait(), timeout=1)
            except TimeoutError:
                pass

    async def _admission(self, session, change, now=None):
        if session.get_bind().dialect.name == "sqlite" and now is None:
            # close() and release_ticket() do not take the job lock. SQLite
            # ignores FOR UPDATE, so serialize their read-modify-write with
            # generation fences or a sibling can lose its writing flag.
            await session.execute(text("UPDATE semantic_admission SET id=id WHERE id=1"))
        record = await session.get(SemanticAdmission, 1, with_for_update=True)
        state = deepcopy(record.state)
        if now is not None:
            # Read committed ownership without locking another job after
            # admission (the normal lock order is job then admission).
            foreign = [
                s
                for h, s in state.get("slots", {}).items()
                if h in self.hosts
                and s.get("owner")
                and s.get("delivery")
                and not s.get("writing")
                and s["delivery"]["scope"] != self.scope
            ]
            if foreign:
                live = {
                    job: sha256(token.encode()).hexdigest()
                    for job, token in await session.execute(
                        select(ProcessingJob.id, ProcessingJob.lease_token).where(
                            ProcessingJob.id.in_({s["delivery"]["job"] for s in foreign}),
                            ProcessingJob.status == "running",
                            ProcessingJob.lease_token.is_not(None),
                            ProcessingJob.lease_expires_at > now,
                        )
                    )
                }
                for slot in foreign:
                    prior = slot["delivery"]
                    if prior.get("retired") or live.get(prior["job"]) != prior["lease"]:
                        self._quarantine(slot)
        value = change(state)
        for host, slot in state.get("slots", {}).items():
            if not slot.get("owner"):
                slot.pop("delivery", None)
            elif now is not None and slot["owner"] != record.state.get("slots", {}).get(
                host, {}
            ).get("owner"):
                slot["delivery"] = dict(
                    job=self.context.job_id,
                    scope=self.scope,
                    lease=sha256(self.context.execution_token.encode()).hexdigest(),
                )
        if state != record.state:
            record.state = state
        return value

    def release_ticket(self, host, ticket, finish):
        # A delivery may have ended while HTTP was draining. Release is
        # fenced by Admission.release's live ticket, independently of job
        # ownership. Never give this path access to job or unit writes.
        drained = False

        def guarded(state):
            nonlocal drained
            slot = state.get("slots", {}).get(host, {})
            if (
                host not in self.hosts
                or not ticket
                or slot.get("owner") != ticket
                or slot.get("until", 0) <= time()
            ):
                return False
            result = finish({"slots": {host: slot}})
            drained = not self.enabled and not any(
                item.get("writing") and item.get("delivery", {}).get("scope") == self.scope
                for item in state.get("slots", {}).values()
            )
            return result

        async def release():
            async with self.context.results.database.transaction() as session:
                result = await self._admission(session, guarded)
            if drained:
                self.drained.set()
            return result

        return self._wait(release())

    def update(self, key, change, ttl=0):
        # A Redis flush must never turn an uncertain generation into a free slot.
        if key != "pool" or ttl:
            raise ValueError("Unexpected scheduler key")

        async def apply(session, data, now):
            return await self._admission(session, change, now)

        return self.transact(apply)

    def open(self, key, compatible_keys=()):
        # Report the same pre-open setup time counted by PoolClient, using
        # the database wall clock and a worker-local monotonic duration.
        setup_seconds = monotonic() - self.started

        async def restore(session, data, now):
            # Reuse an explicitly compatible fingerprint for the exact request
            # and settings. Keep its original ledger and partition.
            previous = data.get("key")
            job = self.context.job_id
            fingerprints = (key, *compatible_keys)
            available_keys = set(
                await session.scalars(
                    select(SemanticUnit.fingerprint)
                    .where(SemanticUnit.job_id == job, SemanticUnit.fingerprint.in_(fingerprints))
                    .distinct()
                )
            )
            self.key = next(
                (candidate for candidate in fingerprints if candidate in available_keys), key
            )
            rows = dict(
                (
                    await session.execute(
                        select(SemanticUnit.unit, SemanticUnit.payload).where(
                            SemanticUnit.job_id == job, SemanticUnit.fingerprint == self.key
                        )
                    )
                ).all()
            )
            if previous != self.key:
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
                    "restored_completed",
                    "cpu_layout_seconds",
                    "needs_review",
                    "review_items",
                    "source_version",
                    "verified_chars",
                    "analyzed_chars",
                    "v4_submitted_chars",
                    "v4_rejected",
                    "verification",
                    "model_nodes",
                    "unconfirmed_claims",
                    "restored_tasks",
                    "unfinished_windows",
                    "retry_pending",
                ):
                    data.pop(name, None)
                data["key"] = self.key
            if data.get("cycles", 0) >= self.config.max_cycles:
                raise SemanticExhausted("cycles")
            if data.get("stalls", 0) >= self.config.max_stalled_cycles:
                raise SemanticExhausted("stalls")
            self.retry_epoch = data.get("retry_epoch", 0)
            self.splits = data.get("splits", 0)
            data["phase"] = "restoring"
            data.setdefault("start", aware(now).timestamp() - setup_seconds)
            data["cycles"] = data.get("cycles", 0) + 1
            data["baseline"] = [
                data.get(k, 0) for k in ("completed", "extracted", "total", "checked")
            ]
            return rows.pop("plan", None), list(rows.values())

        return self.transact(restore)

    def save_specialty(self, key, output):
        async def persist(session, data, now):
            identity = (self.context.job_id, self.key, key)
            if await session.get(SemanticUnit, identity) is None:
                # A new durable packet advances even an unfinished large window.
                # A replay or a failed transport must never reset the stall guard.
                if key.startswith("v42/"):
                    data.pop("baseline", None)
                    data["stalls"] = 0
                session.add(
                    SemanticUnit(
                        job_id=identity[0],
                        fingerprint=self.key,
                        unit=key,
                        payload=dict(specialty=key, **output),
                    )
                )

        self.transact(persist)

    def reserve(self, tokens, role):
        async def charge(session, data, now):
            calls = data.get("calls", 0) + 1
            total = data.get("tokens", 0) + tokens
            if calls > self.config.max_job_calls:
                raise SemanticExhausted("calls")
            if total > self.config.max_job_tokens:
                raise SemanticExhausted("tokens")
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
            if "active_seconds" not in data:
                # v3.3.2 retained only the last cycle duration. Older elapsed
                # time cannot be recovered from summed parallel node metrics.
                data["active_seconds"] = data.get("elapsed_cycle", 0)
                data.setdefault(
                    "active_seconds_partial",
                    bool(data.get("history") or data.get("metrics_cycle", 0) > 1),
                )
            if data.get("metrics") and data.get("metrics_cycle") != data["cycles"]:
                data["history"] = [*data.get("history", [])[-31:], data["metrics"]]
            elapsed = progress.get("elapsed_cycle", 0)
            previous = (
                data.get("elapsed_cycle", 0) if data.get("metrics_cycle") == data["cycles"] else 0
            )
            data["active_seconds"] += max(0, elapsed - previous)
            data["metrics_cycle"] = data["cycles"]
            if data.get("engine") in {"4.0", "4.1", "4.2", "4.3"}:
                if progress.get("final_facts") is not None:
                    progress["verified_facts"] = progress["final_facts"]
            if data.get("engine") in {"4.0", "4.1", "4.2", "4.3"} and getattr(
                self, "source_version", None
            ):
                data["source_version"] = str(self.source_version)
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

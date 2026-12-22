"""Bounded C-02 integration over verified artifacts and the existing occurrence registry.

Lock order: document IDs, page IDs, proposal, user. No GET performs inference.
All derived data is append-only; status changes require a separate researcher decision.
"""

from contextlib import asynccontextmanager
from time import perf_counter

from genealogy_matching.adapters import from_artifact
from genealogy_matching.models import Fact, MatchingDataset, Mention
from genealogy_matching.relationships import (
    ALGORITHM_VERSION,
    INFERENCE_VERSION,
    ConfirmedKinship,
    InferenceConfig,
    ProvenanceRef,
    build_context,
    infer_relationships,
)
from genealogy_matching.relationships.batches import RelationshipBatchLimit, publication_batches
from sqlalchemy import func, or_, select, text
from starlette.concurrency import run_in_threadpool

from genealogy_api.models import (
    ArtifactVersion,
    Document,
    DocumentPage,
    MatchDecision,
    MatchingMention,
    MatchingPage,
    RelationDecision,
    RelationDependency,
    RelationEvidence,
    RelationProposal,
    RelationRevision,
    RelationRun,
    User,
)
from genealogy_api.repositories.queue import QueueRepository, aware
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.matches import digest, lock_pages, signatures, sync_page
from genealogy_api.services.results import ResultService, stable_id
from genealogy_api.services.structured import StructuredReviewService

CONFIG = InferenceConfig(
    max_participants=100,
    max_hypotheses=500,
    max_evidence=1500,
    max_context_bytes=2_000_000,
    time_budget_seconds=2,
)
CONFIG_VERSION = "c026-1:" + digest(
    [ALGORITHM_VERSION, INFERENCE_VERSION, CONFIG.model_dump(mode="json")]
)
MAX_PAGES = 20
GLOBAL_CONFIG = CONFIG.model_copy(
    update={
        "max_participants": 1000,
        "max_hypotheses": 5000,
        "max_evidence": 15000,
        "max_context_bytes": 20_000_000,
        "time_budget_seconds": 30,
    }
)
BATCH_CONFIG_VERSION = "c026-batches-1:" + digest(
    [CONFIG_VERSION, GLOBAL_CONFIG.model_dump(mode="json")]
)


class RelationshipBudgetError(ServiceError):
    def __init__(self, reason, actual, limit):
        self.reason, self.actual, self.limit = reason, actual, limit
        super().__init__(
            422, f"Relationship budget exceeded ({reason}); actual={actual}, limit={limit}"
        )


async def enqueue_analysis(session, database, settings, document_id, kind="genealogy"):
    from genealogy_api.file_storage import LocalFileStorage
    from genealogy_api.services.queue import JobQueueService

    if not settings.auto_relationship_inference:
        return
    queue = JobQueueService(
        database,
        LocalFileStorage(
            settings.file_storage_root,
            max_bytes=settings.max_upload_bytes,
            max_pixels=settings.max_image_pixels,
            max_dimension=settings.max_image_dimension,
        ),
        settings,
    )
    await queue.create_in_session(session, document_id, kind, automatic=True)


class RelationshipService:
    def __init__(self, database, settings):
        self.database, self.settings = database, settings
        self.results = ResultService(database, settings)

    @asynccontextmanager
    async def write_transaction(self):
        async with self.database.transaction() as session:
            if session.get_bind().dialect.name == "sqlite":
                # SQLite ignores FOR UPDATE. Reserve its writer before reading decision versions.
                await session.execute(text("BEGIN IMMEDIATE"))
            yield session

    async def scope(self, session, body):
        query = select(DocumentPage.id)
        if body.document_id:
            if await session.get(Document, body.document_id) is None:
                raise ServiceError(404, "Document not found")
            query = query.where(DocumentPage.document_id == body.document_id)
        else:
            mentions = list(
                await session.scalars(
                    select(MatchingMention).where(MatchingMention.id.in_(body.mention_ids))
                )
            )
            if len(mentions) != len(body.mention_ids):
                raise ServiceError(404, "Indexed mention not found")
            query = query.where(DocumentPage.id.in_({m.page_id for m in mentions}))
        ids = list(await session.scalars(query.order_by(DocumentPage.id).limit(MAX_PAGES + 1)))
        if not ids or len(ids) > MAX_PAGES:
            count = await session.scalar(select(func.count()).select_from(query.subquery()))
            raise RelationshipBudgetError("pages", count, MAX_PAGES)
        return ids

    async def lock(self, session, pages):
        docs = list(
            await session.scalars(
                select(DocumentPage.document_id)
                .where(DocumentPage.id.in_(pages))
                .distinct()
                .order_by(DocumentPage.document_id)
            )
        )
        for did in docs:
            await QueueRepository(session).lock_document(did)
        await lock_pages(session, pages)

    async def actor(self, session, principal):
        user = await session.get(User, principal.id, with_for_update=True)
        if user is None or not user.is_active or user.role != "researcher":
            raise ServiceError(403, "Active researcher required")
        return user

    async def snapshot(self, session, pages):
        states = {
            s.page_id: s
            for s in await session.scalars(
                select(MatchingPage).where(MatchingPage.page_id.in_(pages))
            )
        }
        sigs = await signatures(session, pages)
        corrections = {p: [] for p in pages}
        for row in await session.scalars(
            select(ArtifactVersion)
            .where(
                ArtifactVersion.page_id.in_(pages),
                ArtifactVersion.artifact_kind == "structured_correction",
            )
            .order_by(ArtifactVersion.created_at, ArtifactVersion.id)
        ):
            corrections[row.page_id].append(row.id)
        return {
            pid: {
                "page_id": pid,
                "text_id": states[pid].text_id if pid in states else None,
                "extraction_id": states[pid].extraction_id if pid in states else None,
                "source_signature": sigs.get(pid),
                "correction_ids": corrections[pid],
            }
            for pid in sorted(pages)
        }

    async def match_state(self, session, mids):
        # Scores never establish identity. Decisions are version dependencies only.
        from genealogy_api.models import MatchProposal

        return [
            list(row)
            for row in (
                await session.execute(
                    select(MatchDecision.id, MatchDecision.proposal_id, MatchDecision.action)
                    .join(MatchProposal, MatchProposal.id == MatchDecision.proposal_id)
                    .where(
                        or_(
                            MatchProposal.left_mention_id.in_(mids),
                            MatchProposal.right_mention_id.in_(mids),
                        )
                    )
                    .order_by(MatchDecision.id)
                )
            ).all()
        ]

    async def review_state(self, session, mids):
        # This catalog versions the absence/presence of newly reviewed inputs for the whole stage.
        # Per-edge evidence only depends on reviewed links actually consumed by that edge's run.
        rows = (
            await session.execute(
                select(
                    RelationProposal.id, RelationProposal.status, RelationProposal.decision_version
                )
                .where(
                    RelationProposal.decision_version > 0,
                    or_(
                        RelationProposal.subject_id.in_(mids), RelationProposal.object_id.in_(mids)
                    ),
                )
                .order_by(RelationProposal.id)
                .limit(1001)
            )
        ).all()
        if len(rows) > 1000:
            raise RelationshipBudgetError("reviewed_edges", len(rows), 1000)
        return [list(row) for row in rows]

    async def current(self, session, run, stage=True):
        manifest = run.manifest
        if stage and "review_state" in manifest:
            if manifest["review_state"] != await self.review_state(
                session, manifest["mention_ids"]
            ):
                return False
        if run.document_id:
            page_ids = set(
                await session.scalars(
                    select(DocumentPage.id).where(DocumentPage.document_id == run.document_id)
                )
            )
            if page_ids != set(manifest["pages"]):
                return False
        now = await self.snapshot(session, manifest["pages"])
        if now != manifest["pages"]:
            return False
        if await self.match_state(session, manifest["mention_ids"]) != manifest["match_decisions"]:
            return False
        for pid, version in manifest["confirmed_decisions"].items():
            p = await session.get(RelationProposal, pid)
            if p is None or p.status != "confirmed" or p.decision_version != version:
                return False
        return True

    async def current_many(self, session, runs):
        """Read-only list freshness, with fixed query count rather than per-run lookups."""
        from genealogy_api.models import MatchProposal

        if not runs:
            return {}
        pages = {pid for run in runs.values() for pid in run.manifest["pages"]}
        if len(pages) > 2000:
            raise ServiceError(422, "Narrow filters; freshness budget is 2000 pages")
        snapshot = await self.snapshot(session, pages)
        documents = {run.document_id for run in runs.values() if run.document_id}
        document_pages = {did: set() for did in documents}
        for did, pid in (
            await session.execute(
                select(DocumentPage.document_id, DocumentPage.id).where(
                    DocumentPage.document_id.in_(documents)
                )
            )
        ).all():
            document_pages[did].add(pid)
        mids = {mid for run in runs.values() for mid in run.manifest["mention_ids"]}
        matches = (
            await session.execute(
                select(
                    MatchDecision.id,
                    MatchDecision.proposal_id,
                    MatchDecision.action,
                    MatchProposal.left_mention_id,
                    MatchProposal.right_mention_id,
                )
                .join(MatchProposal, MatchProposal.id == MatchDecision.proposal_id)
                .where(
                    or_(
                        MatchProposal.left_mention_id.in_(mids),
                        MatchProposal.right_mention_id.in_(mids),
                    )
                )
                .order_by(MatchDecision.id)
            )
        ).all()
        dependencies = {pid for run in runs.values() for pid in run.manifest["confirmed_decisions"]}
        reviewed = {
            p.id: p
            for p in await session.scalars(
                select(RelationProposal).where(RelationProposal.id.in_(dependencies))
            )
        }
        result = {}
        for rid, run in runs.items():
            manifest = run.manifest
            scope = set(manifest["mention_ids"])
            match_state = [list(row[:3]) for row in matches if row[3] in scope or row[4] in scope]
            result[rid] = (
                (not run.document_id or document_pages[run.document_id] == set(manifest["pages"]))
                and {pid: snapshot[pid] for pid in manifest["pages"]} == manifest["pages"]
                and match_state == manifest["match_decisions"]
                and all(
                    pid in reviewed
                    and reviewed[pid].status == "confirmed"
                    and reviewed[pid].decision_version == version
                    for pid, version in manifest["confirmed_decisions"].items()
                )
            )
        return result

    async def dataset(self, session, pages):
        data, by_page = [], {}
        for pid in pages:
            await sync_page(session, pid, self.results)
            state = await session.get(MatchingPage, pid)
            if not state or not state.extraction_id:
                raise ServiceError(409, "Page must be extracted before relationship analysis")
            dto = await self.results.dto(session, state.extraction_id)
            artifact = dto.model_dump(mode="json")
            if dto.parent_version_id != state.text_id:
                raise ServiceError(409, "Extraction is stale; re-extract current text first")
            ds = from_artifact(artifact)
            actual = (await signatures(session, [pid]))[pid]
            original = (await signatures(session, [pid], ds.source_snapshot))[pid]
            if actual != original:
                raise ServiceError(409, "Source metadata changed; re-extract before analysis")
            base, file, payload = await self.results._load(session, dto.id)
            review = await StructuredReviewService(self.results).project(
                session, base, file, payload
            )
            values = ds.model_dump()
            values["mentions"] = [
                Mention(**m, input_version_ids=(state.text_id,)) for m in review.effective_mentions
            ]
            bound_facts = {fact.id: fact for fact in ds.facts}
            values["facts"] = []
            for fact in review.effective_facts:
                effective = {
                    **fact,
                    "depends_on_ids": sorted(
                        set(fact["depends_on_ids"] + [fact["subject_id"], state.text_id])
                    ),
                }
                bound = bound_facts.get(fact["id"])
                # Keep the adapter's source-bound occurrence, unless the researcher
                # changed the relation assertion. Never resolve the edited value by name.
                if (
                    bound
                    and bound.subject_id == fact["subject_id"]
                    and bound.predicate == fact["predicate"]
                    and bound.value.model_dump(mode="json") == fact["value"]
                ):
                    effective["related_mention_id"] = bound.related_mention_id
                values["facts"].append(Fact.model_validate(effective))
            # Incoming person_id is not an identity proof.
            values["mentions"] = [
                m.model_copy(update={"person_id": None}) for m in values["mentions"]
            ]
            ds = MatchingDataset.model_validate(values)
            data.append(ds)
            by_page[pid] = ds
        participants = sum(len(d.mentions) for d in data)
        if participants > GLOBAL_CONFIG.max_participants:
            raise RelationshipBudgetError(
                "participants", participants, GLOBAL_CONFIG.max_participants
            )
        # Combined context deliberately has no single extraction/source metadata.
        # Persisted refs are hydrated from their own verified page, never a neighbouring page.
        merged = MatchingDataset(
            inputs=tuple(v for d in data for v in d.inputs),
            mentions=tuple(m for d in data for m in d.mentions),
            facts=tuple(f for d in data for f in d.facts),
            spans=tuple(s for d in data for s in d.spans),
            semantic_windows={
                version: windows for d in data for version, windows in d.semantic_windows.items()
            },
        )
        byte_count = len(merged.model_dump_json().encode())
        if byte_count > GLOBAL_CONFIG.max_context_bytes:
            raise RelationshipBudgetError(
                "input_bytes", byte_count, GLOBAL_CONFIG.max_context_bytes
            )
        return merged, by_page

    def hydrate(self, ref, by_page):
        ds = by_page[ref["page_id"]]
        v = ds.inputs[0]
        if (ref["source_id"], ref["document_id"], ref["input_version_id"], ref["text_sha256"]) != (
            v.source_id,
            v.document_id,
            v.id,
            v.sha256,
        ) or (ref["quote"] is not None and ref["quote"] not in v.text):
            raise ServiceError(409, "Evidence source does not match its input")
        return {
            **ref,
            "extraction_version_id": ds.extraction_version_id,
            "artifact_sha256": ds.artifact_sha256,
            "source_snapshot_sha256": digest(ds.source_snapshot),
            "archive_description": ds.source_snapshot["archive_description"],
            "source_url": ds.source_snapshot.get("url"),
            "image_url": f"/api/v1/documents/{v.document_id}/pages/{v.page_id}/image",
            "text_url": f"/api/v1/documents/{v.document_id}/results/{v.id}",
            "extraction_url": f"/api/v1/documents/{v.document_id}/results/{ds.extraction_version_id}",
        }

    async def latest(self, session, pid):
        return await session.scalar(
            select(RelationRevision)
            .where(RelationRevision.proposal_id == pid)
            .order_by(RelationRevision.revision.desc())
            .limit(1)
        )

    async def confirmed(self, session, dataset):
        mids = {m.id for m in dataset.mentions}
        rows = list(
            await session.scalars(
                select(RelationProposal)
                .where(
                    RelationProposal.status == "confirmed",
                    RelationProposal.subject_id.in_(mids),
                    RelationProposal.object_id.in_(mids),
                )
                .order_by(RelationProposal.id)
            )
        )
        links, versions = [], {}
        if len(rows) > 500:
            raise RelationshipBudgetError("confirmed_inputs", len(rows), 500)
        for p in rows:
            d = await session.scalar(
                select(RelationDecision).where(
                    RelationDecision.proposal_id == p.id,
                    RelationDecision.decision_version == p.decision_version,
                    RelationDecision.action == "confirm",
                )
            )
            if d is None:
                continue
            revision = await session.get(RelationRevision, d.revision_id)
            run = await session.get(RelationRun, revision.run_id)
            # Only exact currently available evidence can seed the algorithm.
            if not set(run.manifest["pages"]) <= {v.page_id for v in dataset.inputs}:
                continue
            if not await self.current(session, run, stage=False):
                continue
            refs = []
            for ref in revision.result["source_refs"]:
                refs.append(
                    ProvenanceRef.model_validate(
                        {k: v for k, v in ref.items() if k in ProvenanceRef.model_fields}
                    ).model_copy(
                        update={
                            "extraction_version_id": None,
                            "artifact_sha256": None,
                            "source_snapshot_sha256": None,
                            "archive_description": None,
                            "source_url": None,
                        }
                    )
                )
            if not refs:
                continue  # Uncited manual assertion is visible but cannot manufacture source evidence.
            try:
                link = ConfirmedKinship(
                    id=d.id,
                    subject_id=p.subject_id,
                    object_id=p.object_id,
                    relationship=revision.result["relationship"],
                    source_refs=tuple(refs),
                    confirmation={
                        "researcher_id": d.reviewer_id,
                        "basis": d.reason or "Authenticated researcher decision " + d.id,
                        "confirmed_at": aware(d.created_at),
                    },
                )
                build_context(dataset, confirmed_links=(link,))
            except ValueError:
                continue  # Former mention/fact/version cannot be carried into a new extraction.
            links.append(link)
            versions[p.id] = p.decision_version
        return tuple(links), versions

    async def save_revision(self, session, proposal, run, result, evidence):
        fp = digest([run.fingerprint, result])
        existing = await session.scalar(
            select(RelationRevision).where(
                RelationRevision.proposal_id == proposal.id, RelationRevision.fingerprint == fp
            )
        )
        if existing:
            return existing
        number = (
            await session.scalar(
                select(func.max(RelationRevision.revision)).where(
                    RelationRevision.proposal_id == proposal.id
                )
            )
            or 0
        ) + 1
        row = RelationRevision(
            id=stable_id("relation-revision", proposal.id, fp),
            proposal_id=proposal.id,
            run_id=run.id,
            revision=number,
            fingerprint=fp,
            confidence=result.get("confidence_percent"),
            result=result,
        )
        session.add(row)
        await session.flush()
        for page in run.manifest["pages"].values():
            session.add(
                RelationDependency(
                    revision_id=row.id,
                    page_id=page["page_id"],
                    extraction_id=page["extraction_id"],
                    text_id=page["text_id"],
                    fingerprint=digest(page),
                )
            )
        for e in evidence:
            session.add(RelationEvidence(revision_id=row.id, evidence_id=e["id"], payload=e))
        await session.flush()
        return row

    async def infer(self, body, principal=None, context=None):
        async with self.write_transaction() as session:
            pages = await self.scope(session, body)
            await self.lock(session, pages)
            if context:
                self.results.queue = context.results.queue
                job, attempt, _ = await self.results.queue._read_owned(
                    session, context.job_id, context.execution_token
                )
                if job.document_id != context.document_id or attempt.id != context.attempt_id:
                    raise ServiceError(409, "Processing identity mismatch")
            if principal:
                await self.actor(session, principal)
            dataset, by_page = await self.dataset(session, pages)
            links, versions = await self.confirmed(session, dataset)
            manifest = {
                "pages": await self.snapshot(session, pages),
                "mention_ids": sorted(m.id for m in dataset.mentions),
                "match_decisions": await self.match_state(
                    session, [m.id for m in dataset.mentions]
                ),
                "confirmed_decisions": versions,
                "review_state": await self.review_state(session, [m.id for m in dataset.mentions]),
                "selection": body.model_dump(mode="json"),
            }
            ctx = build_context(dataset, confirmed_links=links)
            if (
                len(dataset.mentions) <= CONFIG.max_participants
                and len(ctx.model_dump_json().encode()) <= CONFIG.max_context_bytes
            ):
                fp = digest([ctx.sha256, CONFIG_VERSION, manifest])
                result = await self.publish_inference(
                    session, body, context, by_page, links, manifest, ctx, fp
                )
                if context:
                    job, _, _ = await self.results.queue._owned(
                        session, context.job_id, context.execution_token
                    )
                    job.relationship_progress = {
                        "phase": "completed",
                        "scope": "document" if body.document_id else "pages",
                        "participants": len(dataset.mentions),
                        "groups_total": 1,
                        "groups_completed": 1,
                        "relationships": len(result["relationship_ids"]),
                    }
                return result
        # Release document/queue locks during CPU work. Each bounded publication
        # transaction rechecks the full frozen manifest and execution lease.
        return await self.infer_large(body, principal, context, by_page, links, manifest, ctx)

    @staticmethod
    def result_limit(result, ctx, config, elapsed):
        reason = result.truncation_reasons[0]
        observed = {
            "max_participants": (len(ctx.dataset.mentions), config.max_participants),
            "max_context_bytes": (len(ctx.model_dump_json().encode()), config.max_context_bytes),
            # The engine stops at these caps before grouping/deduplication. The
            # retained proposal count can be smaller than the attempted pool.
            "max_evidence": (config.max_evidence, config.max_evidence),
            "max_hypotheses": (config.max_hypotheses, config.max_hypotheses),
            "time_budget": (elapsed, config.time_budget_seconds),
        }
        actual, limit = observed.get(reason, (0, 0))
        return RelationshipBudgetError(reason, actual, limit)

    async def infer_large(self, body, principal, context, by_page, links, manifest, ctx):
        started = perf_counter()
        global_result = await run_in_threadpool(infer_relationships, ctx, GLOBAL_CONFIG)
        if global_result.truncated:
            raise self.result_limit(global_result, ctx, GLOBAL_CONFIG, perf_counter() - started)
        try:
            batches = publication_batches(
                global_result,
                participants=CONFIG.max_participants,
                hypotheses=CONFIG.max_hypotheses,
                evidence=CONFIG.max_evidence,
            )
        except RelationshipBatchLimit as exc:
            raise RelationshipBudgetError(exc.reason, exc.actual, exc.limit) from None
        plan = digest([ctx.sha256, BATCH_CONFIG_VERSION, manifest])
        ids, runs = [], []
        restored = 0
        for number, result in enumerate(batches, 1):
            if context:
                await context.report_stage("relationships")
            batch_manifest = {
                **manifest,
                "batch": {"plan": plan, "number": number, "total": len(batches)},
            }
            fp = digest([plan, number])
            async with self.write_transaction() as session:
                await self.lock(session, manifest["pages"])
                if principal:
                    await self.actor(session, principal)
                if context:
                    self.results.queue = context.results.queue
                    job, attempt, _ = await self.results.queue._read_owned(
                        session, context.job_id, context.execution_token
                    )
                    if job.document_id != context.document_id or attempt.id != context.attempt_id:
                        raise ServiceError(409, "Processing identity mismatch")
                frozen = RelationRun(document_id=body.document_id, manifest=manifest)
                if not await self.current(session, frozen):
                    raise ServiceError(409, "Inputs changed during analysis")
                existing = await session.scalar(
                    select(RelationRun.id).where(RelationRun.fingerprint == fp)
                )
                outcome = await self.publish_inference(
                    session,
                    body,
                    context,
                    by_page,
                    links,
                    batch_manifest,
                    ctx,
                    fp,
                    result=result,
                    config_version=BATCH_CONFIG_VERSION,
                    batch=True,
                )
                restored += int(existing is not None)
                ids.extend(outcome["relationship_ids"])
                runs.append(outcome["run_id"])
                if context:
                    job, attempt, _ = await self.results.queue._owned(
                        session, context.job_id, context.execution_token
                    )
                    job.relationship_progress = {
                        "phase": "completed" if number == len(batches) else "running",
                        "scope": "document" if body.document_id else "pages",
                        "participants": len(ctx.dataset.mentions),
                        "groups_total": len(batches),
                        "groups_completed": number,
                        "restored_groups": restored,
                        "relationships": len(set(ids)),
                        "seconds": perf_counter() - started,
                    }
        return {
            "run_id": runs[0],
            "run_ids": runs,
            "relationship_ids": sorted(set(ids)),
            "fingerprint": plan,
            "context_sha256": ctx.sha256,
            "truncated": False,
            "next_stage": "genealogy_tree_pending",
        }

    async def record_limit(self, context, error, progress=None):
        self.results.queue = context.results.queue
        async with self.write_transaction() as session:
            job, attempt, _ = await self.results.queue._owned(
                session, context.job_id, context.execution_token
            )
            if job.document_id != context.document_id or attempt.id != context.attempt_id:
                raise ServiceError(409, "Processing identity mismatch")
            job.relationship_progress = {
                **(progress or {}),
                "phase": "partial",
                "reason": error.reason,
                "actual": error.actual,
                "limit": error.limit,
            }

    async def begin_stage(self, context, scope):
        self.results.queue = context.results.queue
        async with self.write_transaction() as session:
            job, attempt, _ = await self.results.queue._owned(
                session, context.job_id, context.execution_token
            )
            if job.document_id != context.document_id or attempt.id != context.attempt_id:
                raise ServiceError(409, "Processing identity mismatch")
            job.relationship_progress = {"phase": "running", "scope": scope}

    async def publish_inference(
        self,
        session,
        body,
        context,
        by_page,
        links,
        manifest,
        ctx,
        fp,
        *,
        result=None,
        config_version=CONFIG_VERSION,
        batch=False,
    ):
        run = await session.scalar(select(RelationRun).where(RelationRun.fingerprint == fp))
        if run is not None and batch:
            ids = list(
                await session.scalars(
                    select(RelationRevision.proposal_id).where(RelationRevision.run_id == run.id)
                )
            )
            return {
                "run_id": run.id,
                "relationship_ids": ids,
                "fingerprint": fp,
                "context_sha256": ctx.sha256,
                "truncated": False,
                "next_stage": "genealogy_tree_pending",
            }
        if run is None:
            started = perf_counter()
            if result is None:
                result = await run_in_threadpool(infer_relationships, ctx, CONFIG)
            if result.truncated:
                raise self.result_limit(result, ctx, CONFIG, perf_counter() - started)
            run = RelationRun(
                id=stable_id("relation-run", fp),
                fingerprint=fp,
                created_at=await QueueRepository(session).now(),
                document_id=body.document_id,
                context_sha256=ctx.sha256,
                config_version=config_version,
                manifest=manifest,
                result=result.model_dump(mode="json"),
                attempt_id=context.attempt_id if context else None,
            )
            session.add(run)
            await session.flush()
        ids = []
        ev = {e["id"]: e for e in run.result["evidence"]}
        for raw in run.result["proposals"]:
            data = dict(raw)
            data["source_refs"] = [self.hydrate(r, by_page) for r in raw["source_refs"]]
            spec = raw["relationship"]
            a, b = raw["subject"]["mention_id"], raw["object"]["mention_id"]
            # Marriage events keep their own stable source event ID. Other semantic qualifiers
            # belong to revisions and never change the identity of a parent/child edge.
            event = ""
            if spec["kind"] == "spouse":
                event = stable_id(
                    "marriage-event",
                    sorted(
                        [
                            [
                                r["source_id"],
                                r["document_id"],
                                r["page_id"],
                                r["start"],
                                r["end"],
                                r["quote"],
                            ]
                            for r in raw["source_refs"]
                        ],
                        key=str,
                    ),
                )
                data["algorithm_event_id"] = spec.get("event_id")
                data["relationship"] = {**spec, "event_id": event}
            pid = stable_id("relation", a, b, spec["kind"], event, "automatic")
            proposal = await session.get(RelationProposal, pid, with_for_update=True)
            if proposal is None:
                proposal = RelationProposal(
                    id=pid,
                    subject_id=a,
                    object_id=b,
                    kind=spec["kind"],
                    event_key=event,
                    origin="automatic",
                )
                session.add(proposal)
                await session.flush()
            evidence = [
                {
                    **ev[eid],
                    "source_refs": [self.hydrate(r, by_page) for r in ev[eid]["source_refs"]],
                }
                for eid in raw["evidence_ids"]
            ]
            data["dependency_ids"] = sorted(
                set(raw["dependency_ids"])
                | {
                    i
                    for p in manifest["pages"].values()
                    for i in [p["extraction_id"], p["text_id"], *p["correction_ids"]]
                }
                | {link.id for link in links}
            )
            data["config_version"] = config_version
            await self.save_revision(session, proposal, run, data, evidence)
            ids.append(pid)
        if not await self.current(session, run):
            raise ServiceError(409, "Inputs changed during analysis")
        if context:
            self.results.queue = context.results.queue
            job, attempt, _ = await self.results.queue._owned(
                session, context.job_id, context.execution_token
            )
            if job.document_id != context.document_id or attempt.id != context.attempt_id:
                raise ServiceError(409, "Processing identity mismatch")
        return {
            "run_id": run.id,
            "relationship_ids": ids,
            "fingerprint": fp,
            "context_sha256": ctx.sha256,
            "truncated": False,
            "next_stage": "genealogy_tree_pending",
        }

    async def dto(self, session, p, revision=None, current=None, cache=None):
        revision = revision or await self.latest(session, p.id)
        run = await session.get(RelationRun, revision.run_id)
        if current is None:
            current = await self.current(session, run, stage=False)
        evidence = (
            cache["evidence"].get(revision.id, [])
            if cache
            else list(
                await session.scalars(
                    select(RelationEvidence)
                    .where(RelationEvidence.revision_id == revision.id)
                    .order_by(RelationEvidence.evidence_id)
                )
            )
        )
        decision = (
            cache["decisions"].get(p.id)
            if cache
            else await session.scalar(
                select(RelationDecision)
                .where(RelationDecision.proposal_id == p.id)
                .order_by(RelationDecision.decision_version.desc())
                .limit(1)
            )
        )
        reviewed = await session.get(RelationRevision, decision.revision_id) if decision else None
        reviewed_current = None
        if reviewed:
            reviewed_run = await session.get(RelationRun, reviewed.run_id)
            reviewed_current = (
                cache["freshness"][reviewed.run_id]
                if cache
                else await self.current(session, reviewed_run, stage=False)
            )
        # Human confirmation applies to the reviewed semantics, including biological/adoptive
        # qualifiers and dates. A newer algorithm snapshot may suggest different qualifiers.
        effective_spec = (
            reviewed.result["relationship"]
            if reviewed and p.status == "confirmed"
            else revision.result["relationship"]
        )
        return {
            "evidence": [{"current": current, **e.payload} for e in evidence],
            "input_versions": run.manifest,
            "relationship": effective_spec,
            "reviewed_relationship": reviewed.result["relationship"] if reviewed else None,
            "reviewed_evidence_current": reviewed_current,
            "reviewed_source_refs": reviewed.result["source_refs"] if reviewed else [],
            "reviewed_revision_id": decision.revision_id if decision else None,
            "id": p.id,
            "endpoint_kind": "mention",
            "source_endpoint": p.subject_id,
            "target_endpoint": p.object_id,
            "type": p.kind,
            "direction": {
                "parent": "parent_to_child",
                "adoptive_parent": "adoptive_parent_to_child",
                "spouse": "symmetric",
                "sibling": "symmetric",
            }[p.kind],
            "origin": p.origin,
            "author_id": p.author_id,
            "status": p.status,
            "decision_version": p.decision_version,
            "revision_id": revision.id,
            "revision": revision.revision,
            "freshness": "current" if current else "stale",
            "current": current,
            "evidence_current": current,
            "confidence_percent": revision.confidence,
            "result": revision.result,
            "input_fingerprint": run.fingerprint,
            "context_sha256": run.context_sha256,
            "config_version": run.config_version,
            "source_refs": revision.result["source_refs"],
            "marriage_event": effective_spec.get("event_id"),
            "parentage": effective_spec.get("parentage", "unknown"),
            "adoption_basis": effective_spec.get("adoption_basis", "unspecified"),
            "history_url": f"/api/v1/relationships/{p.id}/history",
        }

    async def detail(self, pid):
        async with self.database.transaction() as session:
            p = await session.get(RelationProposal, pid)
            if p is None:
                raise ServiceError(404, "Relationship not found")
            return await self.dto(session, p)

    async def list(self, filters):
        async with self.database.transaction() as session:
            display_threshold = self.settings.relationship_publication_threshold
            if display_threshold is None:
                display_threshold = CONFIG.publication_threshold
            latest = (
                select(
                    RelationRevision.proposal_id,
                    func.max(RelationRevision.revision).label("number"),
                )
                .group_by(RelationRevision.proposal_id)
                .subquery()
            )
            sql = (
                select(RelationProposal, RelationRevision)
                .join(latest, latest.c.proposal_id == RelationProposal.id)
                .join(
                    RelationRevision,
                    (RelationRevision.proposal_id == latest.c.proposal_id)
                    & (RelationRevision.revision == latest.c.number),
                )
            )
            if filters.get("participant_id"):
                sql = sql.where(
                    or_(
                        RelationProposal.subject_id == filters["participant_id"],
                        RelationProposal.object_id == filters["participant_id"],
                    )
                )
            for field, column in (
                ("type", RelationProposal.kind),
                ("status", RelationProposal.status),
            ):
                if filters.get(field):
                    sql = sql.where(column == filters[field])
            if not filters.get("include_rejected", True) and not filters.get("status"):
                sql = sql.where(RelationProposal.status != "rejected")
            threshold = filters.get("min_confidence") or 0
            if not filters.get("include_low_confidence"):
                threshold = max(threshold, display_threshold)
            sql = sql.where(
                or_(
                    RelationProposal.status == "confirmed",
                    RelationProposal.origin == "manual",
                    RelationRevision.confidence >= threshold,
                )
            )
            if filters.get("document_id") or filters.get("source_id"):
                deps = (
                    select(RelationDependency.revision_id)
                    .join(DocumentPage, DocumentPage.id == RelationDependency.page_id)
                    .join(Document, Document.id == DocumentPage.document_id)
                )
                if filters.get("document_id"):
                    deps = deps.where(Document.id == filters["document_id"])
                if filters.get("source_id"):
                    deps = deps.where(Document.source_id == filters["source_id"])
                # Probe dependencies of this revision. SQLite otherwise tries every
                # visible revision ID for each proposal via the composite index.
                sql = sql.where(
                    deps.where(RelationDependency.revision_id == RelationRevision.id)
                    .correlate(RelationRevision)
                    .exists()
                )
            # Paginate after freshness/period filtering. Bounded scan, explicit cursor-like offset.
            rows = (await session.execute(sql.order_by(RelationProposal.id).limit(1001))).all()
            if len(rows) > 1000:
                raise ServiceError(422, "Narrow filters; read budget is 1000 relationships")
            run_ids = {revision.run_id for _, revision in rows}
            runs = (
                {
                    run.id: run
                    for run in await session.scalars(
                        select(RelationRun).where(RelationRun.id.in_(run_ids))
                    )
                }
                if run_ids
                else {}
            )
            freshness = await self.current_many(session, runs)
            visible = []
            for p, revision in rows:
                current = freshness[revision.run_id]
                if not filters.get("include_stale") and not current and p.status == "proposed":
                    continue
                date = revision.result["relationship"].get("date", {})
                lo = date.get("earliest") or date.get("value")
                hi = date.get("latest") or date.get("value")
                if filters.get("period_from") and (not hi or hi[:4] < filters["period_from"]):
                    continue
                if filters.get("period_to") and (not lo or lo[:4] > filters["period_to"]):
                    continue
                query = filters.get("q", "").strip().casefold()
                if query:
                    result = revision.result
                    haystack = " ".join(
                        [
                            p.id,
                            p.subject_id,
                            p.object_id,
                            str(result.get("subject", {}).get("label", "")),
                            str(result.get("object", {}).get("label", "")),
                            *[str(ref.get("quote") or "") for ref in result.get("source_refs", [])],
                        ]
                    )
                    if query not in haystack.casefold():
                        continue
                visible.append((p, revision))
            sort = filters.get("sort", "id")
            if sort in {"confidence_desc", "confidence_asc"}:
                sign = -1 if sort == "confidence_desc" else 1
                visible.sort(
                    key=lambda row: (
                        row[1].confidence is None,
                        sign * (row[1].confidence or 0),
                        row[0].id,
                    )
                )
            elif sort == "newest":
                visible.sort(key=lambda row: (row[1].created_at, row[0].id), reverse=True)
            offset, limit = filters["offset"], filters["limit"]
            page = visible[offset : offset + limit]
            # Batch evidence and review state: query count does not grow per edge.
            pids, rids = [p.id for p, _ in page], [r.id for _, r in page]
            evidence = {}
            for item in await session.scalars(
                select(RelationEvidence)
                .where(RelationEvidence.revision_id.in_(rids))
                .order_by(RelationEvidence.evidence_id)
            ):
                evidence.setdefault(item.revision_id, []).append(item)
            decisions = {}
            for item in await session.scalars(
                select(RelationDecision)
                .join(
                    RelationProposal,
                    (RelationProposal.id == RelationDecision.proposal_id)
                    & (RelationProposal.decision_version == RelationDecision.decision_version),
                )
                .where(RelationDecision.proposal_id.in_(pids))
                .order_by(RelationDecision.decision_version)
            ):
                decisions[item.proposal_id] = item
            reviewed = list(
                await session.scalars(
                    select(RelationRevision).where(
                        RelationRevision.id.in_([d.revision_id for d in decisions.values()])
                    )
                )
            )
            reviewed_runs = list(
                await session.scalars(
                    select(RelationRun).where(
                        RelationRun.id.in_({r.run_id for r in reviewed} - set(runs))
                    )
                )
            )
            # Keep prefetched ORM instances alive throughout DTO rendering.
            runs.update({r.id: r for r in reviewed_runs})
            freshness.update(
                await self.current_many(session, {run.id: run for run in reviewed_runs})
            )
            cache = {"evidence": evidence, "decisions": decisions, "freshness": freshness}
            items = [
                await self.dto(session, p, revision, freshness[revision.run_id], cache=cache)
                for p, revision in page
            ]
            return {
                "items": items,
                "total": len(visible),
                "limit": limit,
                "offset": offset,
                "publication_threshold": display_threshold,
            }

    async def decide_in_session(self, session, p, revision, body, principal):
        user = await self.actor(session, principal)
        request_sha = digest([p.id, body.model_dump(mode="json")])
        old = await session.scalar(
            select(RelationDecision).where(
                RelationDecision.reviewer_id == user.id,
                RelationDecision.request_id == body.request_id,
            )
        )
        if old:
            if old.request_sha256 != request_sha:
                raise ServiceError(409, "Request ID already used with different decision")
            return {
                "id": p.id,
                "decision_id": old.id,
                "revision_id": old.revision_id,
                "decision_version": old.decision_version,
                "status": "confirmed" if old.action == "confirm" else "rejected",
                "_new_decision": False,
            }
        if body.revision_id != revision.id or body.expected_decision_version != p.decision_version:
            raise ServiceError(409, "Relationship changed; reload revision and decision version")
        run = await session.get(RelationRun, revision.run_id)
        if not await self.current(session, run, stage=False):
            raise ServiceError(409, "Evidence is stale; refresh before deciding")
        previous = p.status
        p.status = "confirmed" if body.action == "confirm" else "rejected"
        p.decision_version += 1
        d = RelationDecision(
            id=stable_id("relation-decision", user.id, body.request_id),
            proposal_id=p.id,
            revision_id=revision.id,
            decision_version=p.decision_version,
            reviewer_id=user.id,
            request_id=body.request_id,
            request_sha256=request_sha,
            action=body.action,
            previous_status=previous,
            reason=body.reason,
        )
        session.add(d)
        await session.flush()
        return {
            "id": p.id,
            "decision_id": d.id,
            "_new_decision": True,
            "revision_id": revision.id,
            "decision_version": p.decision_version,
            "status": p.status,
        }

    async def decide(self, pid, body, principal):
        async with self.write_transaction() as session:
            p = await session.get(RelationProposal, pid)
            if p is None:
                raise ServiceError(404, "Relationship not found")
            pages = list(
                await session.scalars(
                    select(MatchingMention.page_id).where(
                        MatchingMention.id.in_([p.subject_id, p.object_id])
                    )
                )
            )
            revision = await self.latest(session, pid)
            run = await session.get(RelationRun, revision.run_id)
            await self.lock(session, sorted(set(pages) | set(run.manifest["pages"])))
            await session.refresh(p, with_for_update=True)
            revision = await self.latest(session, pid)
            result = await self.decide_in_session(session, p, revision, body, principal)
            if result.pop("_new_decision", False):
                docs = await session.scalars(
                    select(DocumentPage.document_id)
                    .where(DocumentPage.id.in_(pages))
                    .distinct()
                    .order_by(DocumentPage.document_id)
                )
                for did in docs:
                    await enqueue_analysis(session, self.database, self.settings, did)
            return result

    async def manual(self, body, principal):
        from genealogy_api.schemas.relationships import InferRequest, RelationDecisionRequest

        async with self.write_transaction() as session:
            mids = [body.subject_mention_id, body.object_mention_id]
            pages = await self.scope(session, InferRequest(mention_ids=mids))
            await self.lock(session, pages)
            user = await self.actor(session, principal)
            pid = stable_id("manual-relation", user.id, body.request_id)
            old = await session.get(RelationProposal, pid)
            if old:
                revision = await self.latest(session, pid)
                if revision.result["request"] != body.model_dump(mode="json"):
                    raise ServiceError(409, "Manual request ID already has different content")
                return await self.dto(session, old, revision)
            used = await session.scalar(
                select(RelationDecision.id).where(
                    RelationDecision.reviewer_id == user.id,
                    RelationDecision.request_id == body.request_id,
                )
            )
            if used:
                raise ServiceError(409, "Request ID already used by a decision")
            dataset, by_page = await self.dataset(session, pages)
            if not set(mids) <= {m.id for m in dataset.mentions}:
                raise ServiceError(409, "Manual endpoints are not in current extraction")
            a, b = mids
            if body.relationship.kind in {"spouse", "sibling"}:
                a, b = sorted(mids)
            spec = body.relationship.model_dump(mode="json")
            # Explicit manual event ID required to distinguish repeated marriages; request ID is fallback.
            event = spec.get("event_id") or (body.request_id if spec["kind"] == "spouse" else "")
            if event:
                spec["event_id"] = event
            refs = []
            if body.source_page_id:
                if body.source_page_id not in by_page:
                    raise ServiceError(422, "Source page must belong to an endpoint")
                ds = by_page[body.source_page_id]
                for m in ds.mentions:
                    if m.id in mids:
                        v = ds.inputs[0]
                        ref = ProvenanceRef(
                            source_id=v.source_id,
                            document_id=v.document_id,
                            page_id=v.page_id,
                            input_version_id=v.id,
                            text_sha256=v.sha256,
                            mention_ids=(m.id,),
                            quote=m.source_refs[0].quote,
                        )
                        refs.append(self.hydrate(ref.model_dump(mode="json"), by_page))
            from types import SimpleNamespace

            from genealogy_matching.relationships import RelationshipSpec, validate_family

            existing = list(
                (
                    await session.execute(
                        select(RelationProposal, RelationRevision)
                        .join(
                            RelationDecision,
                            (RelationDecision.proposal_id == RelationProposal.id)
                            & (
                                RelationDecision.decision_version
                                == RelationProposal.decision_version
                            ),
                        )
                        .join(RelationRevision, RelationRevision.id == RelationDecision.revision_id)
                        .where(
                            RelationProposal.status == "confirmed",
                            or_(
                                RelationProposal.subject_id.in_(mids),
                                RelationProposal.object_id.in_(mids),
                            ),
                        )
                        .order_by(RelationProposal.id)
                        .limit(1001)
                    )
                ).all()
            )

            def edge(eid, subject, target, relationship):
                return SimpleNamespace(
                    id=eid,
                    subject=SimpleNamespace(person_id=None, key=subject),
                    object=SimpleNamespace(person_id=None, key=target),
                    relationship=RelationshipSpec.model_validate(relationship),
                )

            diagnostic_edges = [edge(pid, a, b, spec)] + [
                edge(p.id, p.subject_id, p.object_id, rev.result["relationship"])
                for p, rev in existing[:1000]
            ]
            warnings = [issue.description for issue in validate_family(diagnostic_edges)]
            if len(existing) > 1000:
                warnings.append(
                    "Проверка ограничена 1000 соседними связями; полный граф не проверен."
                )
            manifest = {
                "pages": await self.snapshot(session, pages),
                "mention_ids": sorted(mids),
                "match_decisions": await self.match_state(session, mids),
                "confirmed_decisions": {},
            }
            fp = digest([pid, body.model_dump(mode="json"), manifest])
            result = {
                "relationship": spec,
                "origin": "manual",
                "confidence_percent": None,
                "source_refs": refs,
                "warnings": warnings,
                "assertion": body.assertion,
                "comment": body.comment,
                "request": body.model_dump(mode="json"),
                "dependency_ids": sorted(
                    set(mids)
                    | {
                        i
                        for page in manifest["pages"].values()
                        for i in [page["text_id"], page["extraction_id"], *page["correction_ids"]]
                    }
                ),
                "context_sha256": digest(manifest),
                "config_version": "manual-1",
            }
            run = RelationRun(
                id=stable_id("relation-run", fp),
                fingerprint=fp,
                context_sha256=digest(manifest),
                created_at=await QueueRepository(session).now(),
                config_version="manual-1",
                manifest=manifest,
                result=result,
            )
            session.add(run)
            await session.flush()
            # Stable edge identity also prevents reversed symmetric manual duplicates.
            existing = await session.scalar(
                select(RelationProposal.id).where(
                    RelationProposal.subject_id == a,
                    RelationProposal.object_id == b,
                    RelationProposal.kind == spec["kind"],
                    RelationProposal.event_key == event,
                    RelationProposal.origin == "manual",
                )
            )
            if existing:
                raise ServiceError(409, "Manual relationship already exists")
            p = RelationProposal(
                id=pid,
                subject_id=a,
                object_id=b,
                kind=spec["kind"],
                event_key=event,
                origin="manual",
                author_id=user.id,
            )
            session.add(p)
            await session.flush()
            revision = await self.save_revision(session, p, run, result, [])
            decision = RelationDecisionRequest(
                revision_id=revision.id,
                expected_decision_version=0,
                request_id=body.request_id,
                action="confirm",
                reason=body.comment or body.assertion,
            )
            await self.decide_in_session(session, p, revision, decision, principal)
            docs = await session.scalars(
                select(DocumentPage.document_id)
                .where(DocumentPage.id.in_(pages))
                .distinct()
                .order_by(DocumentPage.document_id)
            )
            for did in docs:
                await enqueue_analysis(session, self.database, self.settings, did)
            return await self.dto(session, p, revision)

    async def history(self, pid, limit=20, offset=0):
        async with self.database.transaction() as session:
            if await session.get(RelationProposal, pid) is None:
                raise ServiceError(404, "Relationship not found")
            revisions = list(
                await session.scalars(
                    select(RelationRevision)
                    .where(RelationRevision.proposal_id == pid)
                    .order_by(RelationRevision.revision)
                    .limit(limit)
                    .offset(offset)
                )
            )
            decisions = list(
                await session.scalars(
                    select(RelationDecision)
                    .where(RelationDecision.proposal_id == pid)
                    .order_by(RelationDecision.decision_version)
                    .limit(limit)
                    .offset(offset)
                )
            )

            run_ids = {r.run_id for r in revisions}
            runs = (
                {
                    r.id: r
                    for r in await session.scalars(
                        select(RelationRun).where(RelationRun.id.in_(run_ids))
                    )
                }
                if run_ids
                else {}
            )
            freshness = await self.current_many(session, runs)

            def total(model):
                return select(func.count()).select_from(model).where(model.proposal_id == pid)

            return {
                "revisions": [
                    {
                        "id": r.id,
                        "revision": r.revision,
                        "created_at": r.created_at,
                        "run_id": r.run_id,
                        "current": freshness[r.run_id],
                        "freshness": "current" if freshness[r.run_id] else "stale",
                        "config_version": runs[r.run_id].config_version,
                        "fingerprint": r.fingerprint,
                        "result": r.result,
                    }
                    for r in revisions
                ],
                "decisions": [
                    {
                        k: getattr(d, k)
                        for k in (
                            "id",
                            "revision_id",
                            "decision_version",
                            "reviewer_id",
                            "action",
                            "previous_status",
                            "reason",
                            "created_at",
                        )
                    }
                    for d in decisions
                ],
                "revision_total": await session.scalar(total(RelationRevision)),
                "decision_total": await session.scalar(total(RelationDecision)),
                "limit": limit,
                "offset": offset,
            }

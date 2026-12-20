"""Exact, transactional document purge; filesystem work follows durable DB commit."""

import hashlib
import logging

from sqlalchemy import delete, insert, or_, select, text
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from genealogy_api.deletion_models import DocumentDeletion, DocumentPurgeScope, PendingFileDeletion
from genealogy_api.file_storage import FileMetadata
from genealogy_api.json_storage import JsonStorage
from genealogy_api.models import Base, User
from genealogy_api.repositories.documents import DocumentRepository
from genealogy_api.service_errors import ServiceError

logger = logging.getLogger(__name__)
TABLES = Base.metadata.tables


async def blob_lock(session, kind, key):
    if session.get_bind().dialect.name == "sqlite":
        await session.execute(
            text(
                "UPDATE pending_file_deletions SET storage_key=storage_key WHERE kind=:kind AND storage_key=:key"
            ),
            {"kind": kind, "key": key},
        )
    if session.get_bind().dialect.name == "postgresql":
        number = int.from_bytes(
            hashlib.sha256((kind + ":" + key).encode()).digest()[:8], "big", signed=True
        )
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": number})


class DocumentDeletionService:
    def __init__(self, database, storage, settings):
        self.database, self.storage, self.settings = database, storage, settings
        self.results = JsonStorage(settings.result_storage_root, settings.max_result_bytes)

    async def _ids(self, session, name, condition, field="id"):
        table = TABLES[name]
        return list(await session.scalars(select(table.c[field]).where(condition)))

    async def _purge(self, session, document_id, actor):
        t = TABLES
        pages = await self._ids(
            session, "document_pages", t["document_pages"].c.document_id == document_id
        )
        # Same document -> page lock order as publication and relationship operations.
        await session.execute(
            select(t["document_pages"].c.id)
            .where(t["document_pages"].c.id.in_(pages))
            .order_by(t["document_pages"].c.id)
            .with_for_update()
        )
        mentions = await self._ids(
            session, "matching_mentions", t["matching_mentions"].c.page_id.in_(pages)
        )
        records = await self._ids(
            session, "matching_records", t["matching_records"].c.document_id == document_id
        )
        versions = await self._ids(
            session, "artifact_versions", t["artifact_versions"].c.document_id == document_id
        )
        jobs = await self._ids(
            session, "processing_jobs", t["processing_jobs"].c.document_id == document_id
        )
        attempts = await self._ids(
            session,
            "processing_job_attempts",
            t["processing_job_attempts"].c.document_id == document_id,
        )
        mp = t["match_proposals"]
        rp = t["relation_proposals"]
        rr = t["relation_revisions"]
        runs = t["relation_runs"]
        matches = await self._ids(
            session,
            "match_proposals",
            or_(mp.c.left_mention_id.in_(mentions), mp.c.right_mention_id.in_(mentions)),
        )
        relations = await self._ids(
            session,
            "relation_proposals",
            or_(rp.c.subject_id.in_(mentions), rp.c.object_id.in_(mentions)),
        )
        revisions = await self._ids(session, "relation_revisions", rr.c.proposal_id.in_(relations))
        run_ids = list(
            set(
                await self._ids(
                    session,
                    "relation_runs",
                    or_(runs.c.document_id == document_id, runs.c.attempt_id.in_(attempts)),
                )
            )
            | set(await self._ids(session, "relation_revisions", rr.c.id.in_(revisions), "run_id"))
        )
        # Include zero-proposal bounded analyses: their exact page manifest is still provenance.
        from sqlalchemy import func

        if session.get_bind().dialect.name == "sqlite":
            manifest_pages = func.json_each(runs.c.manifest, "$.pages").table_valued("key", "value")
        else:
            manifest_pages = func.json_each(runs.c.manifest["pages"]).table_valued("key", "value")
        involved = select(manifest_pages.c.key).where(manifest_pages.c.key.in_(pages)).exists()
        run_ids = list(set(run_ids) | set(await self._ids(session, "relation_runs", involved)))
        manifests = list(
            (
                await session.execute(
                    select(runs.c.document_id, runs.c.manifest).where(runs.c.id.in_(run_ids))
                )
            ).all()
        )
        if any(
            (owner is not None and owner != document_id)
            or not set((manifest or {}).get("pages", {})).issubset(pages)
            for owner, manifest in manifests
        ):
            raise ServiceError(
                409,
                "Документ используется общими генеалогическими свидетельствами. Сначала разрешите связанные записи.",
            )
        # A run/evidence owned by surviving endpoints cannot be silently destroyed.
        ambiguous = await session.scalar(
            select(rr.c.id)
            .where(
                or_(
                    rr.c.run_id.in_(run_ids),
                    rr.c.id.in_(
                        select(t["relation_dependencies"].c.revision_id).where(
                            t["relation_dependencies"].c.page_id.in_(pages)
                        )
                    ),
                ),
                ~rr.c.proposal_id.in_(relations),
            )
            .limit(1)
        )
        if ambiguous:
            raise ServiceError(
                409,
                "Документ используется общими генеалогическими свидетельствами. Сначала разрешите связанные записи.",
            )
        file_ids = set(
            await self._ids(
                session, "document_pages", t["document_pages"].c.id.in_(pages), "original_file_id"
            )
        ) | set(
            await self._ids(
                session, "artifact_versions", t["artifact_versions"].c.id.in_(versions), "file_id"
            )
        )
        file_ids.update(
            value
            for value in await self._ids(
                session, "document_pages", t["document_pages"].c.id.in_(pages), "pdf_file_id"
            )
            if value is not None
        )
        files = list(
            (
                await session.execute(
                    select(t["stored_files"])
                    .where(t["stored_files"].c.id.in_(file_ids))
                    .order_by(t["stored_files"].c.id)
                    .with_for_update()
                )
            ).mappings()
        )
        scopes = {
            "artifact_versions": versions,
            "matching_mentions": mentions,
            "matching_records": records,
            "match_proposals": matches,
            "match_revisions": await self._ids(
                session, "match_revisions", t["match_revisions"].c.proposal_id.in_(matches)
            ),
            "relation_proposals": relations,
            "relation_revisions": revisions,
            "relation_runs": run_ids,
        }
        document = await DocumentRepository(session).get(document_id)
        session.add(
            DocumentDeletion(
                document_id=document_id,
                actor_id=actor.id,
                visibility=document.visibility,
                owner_id=document.owner_id,
            )
        )
        await session.flush()
        entries = [
            {"document_id": document_id, "table_name": name, "row_id": value}
            for name, values in scopes.items()
            for value in set(values)
        ]
        if entries:
            await session.execute(insert(DocumentPurgeScope), entries)
        # No unbounded cascades. Each predicate is derived from the selected document.
        await session.execute(
            delete(t["nlp_response_cache"]).where(
                t["nlp_response_cache"].c.document_id == document_id
            )
        )
        plan = [
            ("search_mentions", "page_id", pages),
            ("search_text_chunks", "page_id", pages),
            ("search_pages", "page_id", pages),
            ("match_decisions", "proposal_id", matches),
            ("match_revisions", "proposal_id", matches),
            ("match_proposals", "id", matches),
            ("relation_decisions", "proposal_id", relations),
            ("relation_evidence", "revision_id", revisions),
            ("relation_dependencies", "revision_id", revisions),
            ("relation_revisions", "id", revisions),
            ("relation_proposals", "id", relations),
            ("relation_runs", "id", run_ids),
            ("matching_keys", "record_id", records),
            ("matching_records", "id", records),
            ("matching_pages", "page_id", pages),
            ("matching_mentions", "id", mentions),
            ("artifact_payloads", "artifact_version_id", versions),
        ]
        for name, field, values in plan:
            await session.execute(delete(t[name]).where(t[name].c[field].in_(values)))
        # Child revisions before parents; foreign-key RESTRICT remains enabled.
        remaining = set(versions)
        while remaining:
            parents = set(
                await self._ids(
                    session,
                    "artifact_versions",
                    t["artifact_versions"].c.id.in_(remaining),
                    "parent_version_id",
                )
            )
            leaves = remaining - parents
            if not leaves:
                raise ServiceError(
                    409, "История документа содержит неоднозначные зависимости; удаление отменено."
                )
            await session.execute(
                delete(t["artifact_versions"]).where(t["artifact_versions"].c.id.in_(leaves))
            )
            remaining -= leaves
        for name, field, values in [
            ("job_outbox", "attempt_id", attempts),
            ("processing_job_attempts", "id", attempts),
            ("processing_jobs", "id", jobs),
            ("document_pages", "id", pages),
        ]:
            await session.execute(delete(t[name]).where(t[name].c[field].in_(values)))
        await session.execute(
            delete(t["archive_references"]).where(
                t["archive_references"].c.document_id == document_id
            )
        )
        await session.execute(delete(t["documents"]).where(t["documents"].c.id == document_id))
        for file in files:
            referenced = await session.scalar(
                select(t["document_pages"].c.id)
                .where(
                    or_(
                        t["document_pages"].c.original_file_id == file["id"],
                        t["document_pages"].c.pdf_file_id == file["id"],
                    )
                )
                .limit(1)
            )
            referenced = referenced or await session.scalar(
                select(t["artifact_versions"].c.id)
                .where(t["artifact_versions"].c.file_id == file["id"])
                .limit(1)
            )
            if referenced:
                continue  # Shared blob still belongs to another document.
            kind = "result" if file["mime_type"] == "application/json" else "original"
            session.add(
                PendingFileDeletion(
                    kind=kind,
                    storage_key=file["storage_key"],
                    document_id=document_id,
                    size_bytes=file["size_bytes"],
                    sha256=file["sha256"],
                    mime_type=file["mime_type"],
                )
            )
            await session.execute(
                delete(t["stored_files"]).where(t["stored_files"].c.id == file["id"])
            )
        await session.execute(
            delete(DocumentPurgeScope).where(DocumentPurgeScope.document_id == document_id)
        )

    async def delete(self, document_id, actor):
        try:
            async with self.database.transaction() as session:
                document = await DocumentRepository(session).lock_document(document_id)
                user = await session.get(User, actor.id, with_for_update=True)
                if user is None or not user.is_active or user.role != "researcher":
                    raise ServiceError(403, "Удаление доступно только действующему исследователю.")
                if document is None:
                    if await session.get(DocumentDeletion, document_id) is None:
                        raise ServiceError(404, "Document not found")
                else:
                    await self._purge(session, document_id, actor)
        except IntegrityError as exc:
            # Roll back every row/receipt; files have not been touched yet.
            raise ServiceError(
                409,
                "Связанные данные изменились или используются другими записями. Обновите список и повторите удаление.",
            ) from exc
        await self.cleanup(document_id=document_id)
        async with self.database.transaction() as session:
            pending = await session.scalar(
                select(PendingFileDeletion.storage_key)
                .where(PendingFileDeletion.document_id == document_id)
                .limit(1)
            )
        return {"document_id": document_id, "deleted": True, "cleanup_pending": pending is not None}

    async def cleanup(self, *, document_id=None, limit=100):
        async with self.database.transaction() as session:
            query = select(PendingFileDeletion.kind, PendingFileDeletion.storage_key)
            if document_id is not None:
                query = query.where(PendingFileDeletion.document_id == document_id)
            keys = list(
                await session.execute(
                    query.order_by(
                        PendingFileDeletion.document_id,
                        PendingFileDeletion.kind,
                        PendingFileDeletion.storage_key,
                    ).limit(limit)
                )
            )
        for kind, key in keys:
            try:
                async with self.database.transaction() as session:
                    await blob_lock(session, kind, key)
                    item = await session.get(PendingFileDeletion, (kind, key), with_for_update=True)
                    if item is None:
                        continue
                    # Recheck under the same lock used by result publication.
                    live = await session.scalar(
                        select(TABLES["stored_files"].c.id)
                        .where(TABLES["stored_files"].c.storage_key == key)
                        .limit(1)
                    )
                    if live is None:
                        if kind == "original":
                            metadata = FileMetadata(
                                key, item.size_bytes, item.mime_type, item.sha256
                            )
                            await run_in_threadpool(self.storage.remove, metadata)
                        else:
                            await run_in_threadpool(
                                self.results.remove, key, item.size_bytes, item.sha256
                            )
                    await session.delete(item)
            except Exception:
                # Durable intent is retained; never pretend deletion was rolled back.
                logger.warning("Document blob cleanup deferred")

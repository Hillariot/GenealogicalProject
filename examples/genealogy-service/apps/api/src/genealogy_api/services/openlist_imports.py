from io import BytesIO

import anyio
from genealogy_openlist.models import OpenListRecordRequest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from genealogy_api.document_text import OPENLIST
from genealogy_api.models import MatchingMention, OpenListImport, OpenListReview, User
from genealogy_api.repositories.documents import DocumentRepository
from genealogy_api.repositories.queue import aware
from genealogy_api.schemas.documents import DocumentUpload
from genealogy_api.schemas.openlist_imports import (
    OpenListImportedFact,
    OpenListImportHistory,
    OpenListImportItem,
    OpenListImportPreview,
    OpenListImportRead,
    OpenListImportSource,
)
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.genealogy_import import record_genealogy_import
from genealogy_api.services.matches import digest
from genealogy_api.services.openlist_evidence import NAME_PARTS, extraction
from genealogy_api.services.results import stable_id


def fingerprint(assertion):
    return digest([assertion.predicate, assertion.value.model_dump(mode="json"), assertion.quote])


def values_differ(left, right):
    fields = ("value", "precision", "earliest", "latest")
    calendars = (left.get("calendar", "unknown"), right.get("calendar", "unknown"))
    return any(left.get(key) != right.get(key) for key in fields) or (
        "unknown" not in calendars and calendars[0] != calendars[1]
    )


def local_evidence(local):
    record = local.prepared["record"]
    facts = [
        {
            "id": fact["id"],
            "predicate": fact["predicate"],
            "value": {**fact["value"], "calendar": fact.get("calendar", "unknown")},
        }
        for fact in record["facts"]
    ]
    mention = record["mention"]
    facts.append({"id": mention["id"], "predicate": "full_name", "value": mention["name"]})
    for predicate in NAME_PARTS:
        part = (mention.get("parts") or {}).get(predicate)
        if part:
            facts.append(
                {
                    "id": mention["id"],
                    "predicate": predicate,
                    "value": {"value": part, "precision": "exact"},
                }
            )
    return facts


class OpenListImportService:
    def __init__(self, documents, results, matching, load_record):
        self.documents = documents
        self.results = results
        self.database = results.database
        self.matching = matching
        self.load_record = load_record

    async def state(self, session, review_id, *, lock=False):
        review = await session.get(OpenListReview, str(review_id))
        if review is None:
            raise ServiceError(404, "Open List decision was not found")
        if lock and not await session.get(MatchingMention, review.mention_id, with_for_update=True):
            raise ServiceError(409, "Local mention changed; review the match again")
        latest = await session.scalar(
            select(OpenListReview.id)
            .where(
                OpenListReview.mention_id == review.mention_id,
                OpenListReview.external_page_id == review.external_page_id,
            )
            .order_by(OpenListReview.sequence.desc())
            .limit(1)
        )
        if review.status != "confirmed" or review.id != latest:
            raise ServiceError(409, "Latest Open List decision must confirm the match")
        local = await self.matching.record(session, review.mention_id)
        if (
            local.id != review.local_record_id
            or not (await self.matching.freshness(session, [local]))[local.id]
        ):
            raise ServiceError(409, "Local mention changed; review the match again")
        return review, local

    async def current_card(self, review):
        # Live decisions require a current-revision check. Archive decisions
        # pin the immutable snapshot and may be imported as historical evidence.
        criteria = OpenListRecordRequest(
            page_id=review.external_page_id,
            revision_id=review.revision_id if review.snapshot_id else None,
            snapshot_id=review.snapshot_id,
        )
        card = await self.load_record(criteria)
        record = card.record
        details = record.provenance_details
        snapshot = details.snapshot if details else None
        if (snapshot.snapshot_id if snapshot else None) != review.snapshot_id:
            raise ServiceError(503, "Reviewed Open List source could not be verified")
        if (
            card.classification != "person"
            or record.source.source_id != review.source_id
            or record.revision_id != review.revision_id
            or record.content_sha256 != review.content_sha256
        ):
            raise ServiceError(409, "Open List revision changed; review the match again")
        return card

    def receipts(self, mention_id):
        return select(OpenListImport).where(OpenListImport.mention_id == mention_id)

    async def plan(self, session, review, local, card):
        record = card.record
        details = record.provenance_details
        if details:
            details = details.model_copy(
                update={
                    "transformations": (
                        *details.transformations,
                        "Selected assertions; exact source revision retained.",
                    )
                }
            )
        provenance = OpenListImportSource(
            source=record.source,
            source_id=record.source.source_id,
            source_name=card.source_name,
            revision_id=record.revision_id,
            retrieved_at=record.retrieved_at,
            content_sha256=record.content_sha256,
            revision_timestamp=record.revision_timestamp,
            attribution=record.attribution,
            provenance_details=details,
        )
        existing = local_evidence(local)
        imported = set()
        for row in await session.scalars(
            self.receipts(local.mention_id).order_by(OpenListImport.created_at, OpenListImport.id)
        ):
            for entry in row.result["imported"]:
                a = entry["assertion"]
                if row.result["provenance"]["source_id"] == provenance.source_id:
                    imported.add(digest([a["predicate"], a["value"], a["quote"]]))
                existing.append(
                    {"id": entry["fact_id"], "predicate": a["predicate"], "value": a["value"]}
                )
        items = []
        for assertion in record.assertions:
            value = assertion.value.model_dump(mode="json")
            different = [
                {"id": fact["id"], "value": fact["value"]}
                for fact in existing
                if fact["predicate"] == assertion.predicate
                and value["precision"] != "unknown"
                and fact["value"]["precision"] != "unknown"
                and values_differ(value, fact["value"])
            ]
            items.append(
                OpenListImportItem(
                    assertion=assertion,
                    already_imported=fingerprint(assertion) in imported,
                    differing_values=different,
                )
            )
        return OpenListImportPreview(
            review_id=review.id,
            mention_id=local.mention_id,
            local_record_id=local.id,
            provenance=provenance,
            items=items,
            preview_sha256=digest(
                [
                    review.id,
                    local.id,
                    provenance.model_dump(mode="json", exclude={"retrieved_at"}),
                    [item.model_dump(mode="json") for item in items],
                ]
            ),
        )

    async def preview(self, review_id):
        async with self.database.transaction() as session:
            review, _ = await self.state(session, review_id)
        card = await self.current_card(review)
        async with self.database.transaction() as session:
            review, local = await self.state(session, review_id)
            return await self.plan(session, review, local, card)

    @staticmethod
    def receipt(row):
        return OpenListImportRead(
            id=row.id,
            review_id=row.review_id,
            mention_id=row.mention_id,
            author_id=row.author_id,
            created_at=aware(row.created_at),
            **row.result,
        )

    def replay(self, row, author, checksum):
        if row.author_id != author or row.request_sha256 != checksum:
            raise ServiceError(409, "Import request ID already has different content or author")
        return self.receipt(row)

    async def history(self, mention_id, offset, limit):
        async with self.database.transaction() as session:
            rows = list(
                await session.scalars(
                    self.receipts(mention_id)
                    .order_by(OpenListImport.created_at.desc(), OpenListImport.id.desc())
                    .offset(offset)
                    .limit(limit + 1)
                )
            )
            return OpenListImportHistory(
                items=[self.receipt(row) for row in rows[:limit]], has_more=len(rows) > limit
            )

    @staticmethod
    def selection(body, plan):
        if plan.preview_sha256 != body.preview_sha256:
            raise ServiceError(409, "Import preview changed; review the current evidence")
        offered = {item.assertion.id: item for item in plan.items}
        if any(aid not in offered for aid in body.assertion_ids):
            raise ServiceError(422, "Selected assertion is outside the preview")
        fresh, seen = [], set()
        for aid in body.assertion_ids:
            item = offered[aid]
            key = fingerprint(item.assertion)
            if not item.already_imported and key not in seen:
                fresh.append(item)
                seen.add(key)
        return fresh

    async def write_evidence(self, session, card, user, review, staged, selected, receipt_id, plan):
        repository = DocumentRepository(session)
        await repository.lock_upload(staged.metadata.key)
        # Keep evidence imported from a private local comparison private as well.
        from genealogy_api.models import Document

        local_document = None
        if review.document_id is not None:
            local_document = await session.get(Document, review.document_id)
            if local_document is None:
                raise ServiceError(404, "Document not found")
        metadata = DocumentUpload(
            visibility=local_document.visibility if local_document else "shared",
            kind="other",
            title=f"{card.source_name}: {card.record.source.title}",
            description=f"Карточка {review.external_page_id}, редакция {review.revision_id}",
        )
        document = await self.documents.new_document(
            session, metadata, stable_id("openlist-import-document", receipt_id), author_id=user.id
        )
        document.source_id = stable_id("source", document.id)
        page, original = await self.documents.add_original(session, document, metadata, staged)
        text_version, snapshot = await self.results.record_source_text(
            session,
            document,
            page,
            card.record.content,
            original,
            user.id,
            source_url=str(card.record.source.url),
        )
        parsed, mention_id, fact_ids = extraction(
            card, document, page, text_version, [item.assertion for item in selected]
        )
        imported = [
            OpenListImportedFact(
                fact_id=fact_ids[item.assertion.id],
                assertion=item.assertion,
                differing_values=item.differing_values,
            )
            for item in selected
        ]
        provenance = {
            **plan.provenance.model_dump(mode="json"),
            "import_id": receipt_id,
            "review_id": review.id,
            "local_mention_id": review.mention_id,
            "local_record_id": review.local_record_id,
            "imported": [fact.model_dump(mode="json") for fact in imported],
        }
        version = await record_genealogy_import(
            session,
            self.results,
            document,
            page,
            text_version,
            snapshot,
            user,
            namespace="openlist",
            provenance_key="openlist",
            provenance=provenance,
            extracted=parsed,
            ids={review.source_id: mention_id},
            relationships=[],
        )
        await run_in_threadpool(self.documents.storage.publish, staged)
        return {
            "document_id": document.id,
            "extraction_id": version.id,
            "imported_mention_id": mention_id,
            "imported": provenance["imported"],
        }

    async def confirm(self, body, principal):
        key = str(body.request_id)
        checksum = digest(body.model_dump(mode="json"))
        async with self.database.transaction() as session:
            if saved := await session.get(OpenListImport, key):
                return self.replay(saved, principal.id, checksum)
            review, local = await self.state(session, body.review_id)
        card = await self.current_card(review)
        async with self.database.transaction() as session:
            preflight = await self.plan(session, review, local, card)
        fresh = self.selection(body, preflight)
        staged = None
        if fresh:
            staged = await run_in_threadpool(
                self.documents.storage.stage,
                BytesIO(card.record.content.encode("utf-8")),
                text_mime=OPENLIST,
            )
        try:
            async with self.database.transaction() as session:
                if await DocumentRepository(session).lock_document(local.document_id) is None:
                    raise ServiceError(409, "Local document was removed")
                if saved := await session.get(OpenListImport, key):
                    response = self.replay(saved, principal.id, checksum)
                else:
                    review, local = await self.state(session, body.review_id, lock=True)
                    user = await session.get(User, principal.id, with_for_update=True)
                    if user is None or not user.is_active or user.role != "researcher":
                        raise ServiceError(403, "Active researcher required")
                    plan = await self.plan(session, review, local, card)
                    fresh = self.selection(body, plan)
                    data = {
                        "document_id": None,
                        "extraction_id": None,
                        "imported_mention_id": None,
                        "imported": [],
                    }
                    if fresh:
                        assert staged is not None
                        if staged.metadata.sha256 != card.record.content_sha256:
                            raise ServiceError(409, "Open List source hash differs")
                        data = await self.write_evidence(
                            session, card, user, review, staged, fresh, key, plan
                        )
                    row = OpenListImport(
                        id=key,
                        mention_id=local.mention_id,
                        review_id=review.id,
                        author_id=user.id,
                        request_sha256=checksum,
                        result={
                            **data,
                            "provenance": plan.provenance.model_dump(mode="json"),
                            "local_record_id": local.id,
                            "selected_assertion_ids": body.assertion_ids,
                        },
                    )
                    session.add(row)
                    await session.flush()
                    response = self.receipt(row)
            if staged:
                finish = (
                    self.documents.storage.complete
                    if staged.published
                    else self.documents.storage.discard
                )
                await run_in_threadpool(finish, staged)
            return response
        except BaseException as exc:
            if staged:
                with anyio.CancelScope(shield=True):
                    await self.documents._compensate(staged)
            if isinstance(exc, IntegrityError):
                async with self.database.transaction() as session:
                    if saved := await session.get(OpenListImport, key):
                        return self.replay(saved, principal.id, checksum)
            raise

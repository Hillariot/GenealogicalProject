from collections.abc import Awaitable, Callable

from genealogy_openlist.extraction_models import OpenListExtraction
from genealogy_openlist.models import OpenListRecordRequest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from genealogy_api.database import Database
from genealogy_api.models import MatchingMention, OpenListReview, User
from genealogy_api.schemas.openlist_reviews import (
    OpenListReviewList,
    OpenListReviewRead,
    OpenListReviewRequest,
)
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.auth import Principal
from genealogy_api.services.matches import MatchingService

RecordLoader = Callable[[OpenListRecordRequest], Awaitable[OpenListExtraction]]


class OpenListReviewService:
    def __init__(self, database: Database, matching: MatchingService):
        self.database = database
        self.matching = matching

    async def history(self, mention_id, page_id, offset, limit):
        query = select(OpenListReview).where(OpenListReview.mention_id == mention_id)
        if page_id is not None:
            query = query.where(OpenListReview.external_page_id == page_id).order_by(
                OpenListReview.sequence.desc()
            )
        else:
            query = query.order_by(
                OpenListReview.created_at.desc(),
                OpenListReview.sequence.desc(),
                OpenListReview.id.desc(),
            )
        async with self.database.transaction() as session:
            rows = list(await session.scalars(query.offset(offset).limit(limit + 1)))
            return OpenListReviewList(
                items=[OpenListReviewRead.model_validate(row) for row in rows[:limit]],
                has_more=len(rows) > limit,
            )

    @staticmethod
    def replay(row, body, principal):
        if row.reviewer_id != principal.id or (
            row.mention_id,
            row.local_record_id,
            row.external_page_id,
            row.revision_id,
            row.snapshot_id,
            row.status,
            row.previous_id,
        ) != (
            body.mention_id,
            body.local_record_id,
            body.external_page_id,
            body.revision_id,
            body.snapshot_id,
            body.status,
            str(body.previous_id) if body.previous_id else None,
        ):
            raise ServiceError(409, "Decision request ID is already in use")
        if body.content_sha256 is not None and row.content_sha256 != body.content_sha256:
            raise ServiceError(409, "Decision request has different source content")
        return OpenListReviewRead.model_validate(row)

    async def decide(
        self, body: OpenListReviewRequest, principal: Principal, load_record: RecordLoader
    ) -> OpenListReviewRead:
        key = str(body.request_id)
        pair = select(OpenListReview).where(
            OpenListReview.mention_id == body.mention_id,
            OpenListReview.external_page_id == body.external_page_id,
        )
        async with self.database.transaction() as session:
            if saved := await session.get(OpenListReview, key):
                return self.replay(saved, body, principal)
            local = await self.matching.record(session, body.mention_id)
            if local.id != body.local_record_id:
                raise ServiceError(409, "Local mention has changed; reopen the comparison")
            known = await session.scalar(
                pair.where(
                    OpenListReview.revision_id == body.revision_id,
                    OpenListReview.snapshot_id == body.snapshot_id,
                )
                .order_by(OpenListReview.sequence.desc())
                .limit(1)
            )
        # Never hold local DB locks during an external HTTP read.
        if known is None:
            card = await load_record(
                OpenListRecordRequest(
                    page_id=body.external_page_id,
                    revision_id=body.revision_id,
                    snapshot_id=body.snapshot_id,
                )
            )
            if card.classification != "person":
                raise ServiceError(
                    422, "Open List revision does not describe an identifiable subject"
                )
            record = card.record
            details = record.provenance_details
            snapshot = details.snapshot if details else None
            if (snapshot.snapshot_id if snapshot else None) != body.snapshot_id:
                raise ServiceError(409, "Source mode changed; review the exact archived snapshot")
            source = {
                "source_id": record.source.source_id,
                "source_title": record.source.title,
                "source_url": str(record.source.url),
                "content_sha256": record.content_sha256,
            }
        else:
            source = {
                name: getattr(known, name)
                for name in ("source_id", "source_title", "source_url", "content_sha256")
            }
        if body.content_sha256 is not None and source["content_sha256"] != body.content_sha256:
            raise ServiceError(409, "Open List content changed; reopen the comparison")

        try:
            async with self.database.transaction() as session:
                if not await session.get(MatchingMention, body.mention_id, with_for_update=True):
                    raise ServiceError(404, "Indexed mention not found")
                if saved := await session.get(OpenListReview, key):
                    return self.replay(saved, body, principal)
                reviewer = await session.get(User, principal.id, with_for_update=True)
                if reviewer is None or not reviewer.is_active or reviewer.role != "researcher":
                    raise ServiceError(403, "Researcher role required")
                local = await self.matching.record(session, body.mention_id)
                if (
                    local.id != body.local_record_id
                    or not (await self.matching.freshness(session, [local]))[local.id]
                ):
                    raise ServiceError(409, "Local mention has changed; reopen the comparison")
                latest = await session.scalar(
                    pair.order_by(OpenListReview.sequence.desc()).limit(1)
                )
                previous_id = str(body.previous_id) if body.previous_id else None
                if previous_id != (latest.id if latest else None):
                    raise ServiceError(409, "Decision has changed; reload the history")
                row = OpenListReview(
                    id=key,
                    previous_id=previous_id,
                    sequence=latest.sequence + 1 if latest else 1,
                    mention_id=body.mention_id,
                    local_record_id=body.local_record_id,
                    document_id=local.document_id,
                    external_page_id=body.external_page_id,
                    revision_id=body.revision_id,
                    snapshot_id=body.snapshot_id,
                    reviewer_id=reviewer.id,
                    reviewer_login=reviewer.login,
                    status=body.status,
                    **source,
                )
                session.add(row)
                await session.flush()
                return OpenListReviewRead.model_validate(row)
        except IntegrityError as exc:
            # Unique keys also protect concurrent requests in the SQLite runtime.
            async with self.database.transaction() as session:
                if saved := await session.get(OpenListReview, key):
                    return self.replay(saved, body, principal)
            raise ServiceError(409, "Decision has changed; reload the history") from exc

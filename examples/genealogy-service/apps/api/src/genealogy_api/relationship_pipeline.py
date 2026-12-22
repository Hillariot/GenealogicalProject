"""Bounded C-02 stage using existing scopes, immutable records and fencing tokens."""

import logging

from sqlalchemy import select

from genealogy_api.models import ArtifactVersion, DocumentPage, MatchingPage, MatchingRecord
from genealogy_api.processing import HandlerResult, PermanentProcessingError
from genealogy_api.schemas.relationships import InferRequest
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.relationships import RelationshipBudgetError, RelationshipService

logger = logging.getLogger(__name__)


class IncompleteRelationships(PermanentProcessingError):
    code = "RELATIONSHIPS_PARTIAL"


async def process(context, *, page_ids=None):
    await context.report_stage("relationships")
    service = RelationshipService(context.results.database, context.results.settings)
    scope_limit = None
    if page_ids is None:
        async with context.results.database.transaction() as session:
            states = list(
                await session.execute(
                    select(DocumentPage.id, MatchingPage.text_id, ArtifactVersion.parent_version_id)
                    .outerjoin(MatchingPage, MatchingPage.page_id == DocumentPage.id)
                    .outerjoin(ArtifactVersion, ArtifactVersion.id == MatchingPage.extraction_id)
                    .where(DocumentPage.document_id == context.document_id)
                    .order_by(DocumentPage.page_number)
                )
            )
        ready = [pid for pid, text, parent in states if text is not None and text == parent]
        if len(ready) == len(states) and ready:
            await service.begin_stage(context, "document")
            try:
                await service.infer(InferRequest(document_id=context.document_id), context=context)
                return HandlerResult(completed=True, stage="relationships")
            except RelationshipBudgetError as exc:
                scope_limit = exc
                logger.warning(
                    "Relationship budget reason=%s actual=%s limit=%s",
                    exc.reason,
                    exc.actual,
                    exc.limit,
                )
                # Keep the existing C-02 budgets. Large contexts use its existing
                # complete-page scopes; they never become an unbounded tree pass.
        page_ids = ready
        if not page_ids:
            if context.kind == "extraction":
                # An explicit extraction may finish against a historical input.
                # Relationships require the current text version and its extraction.
                return HandlerResult(completed=True, stage="extraction")
            raise ServiceError(409, "No current extracted pages are available")
    if page_ids:
        if scope_limit is None:
            await service.begin_stage(context, "pages")
        # Existing mention scopes select complete successful pages. Partial documents
        # must not lose usable evidence or acquire a false document-wide completion.
        async with context.results.database.transaction() as session:
            rows = list(
                await session.execute(
                    select(MatchingRecord.page_id, MatchingRecord.mention_id)
                    .join(MatchingPage, MatchingPage.page_id == MatchingRecord.page_id)
                    .where(
                        MatchingRecord.page_id.in_(page_ids),
                        MatchingRecord.document_id == context.document_id,
                        MatchingRecord.extraction_id == MatchingPage.extraction_id,
                    )
                    .order_by(MatchingRecord.page_id, MatchingRecord.mention_id)
                )
            )
        anchors = dict(rows)
        failed = scope_limit
        ids = set()
        groups = 0
        for page_id in page_ids:
            if page_id in anchors:
                try:
                    result = await service.infer(
                        InferRequest(mention_ids=[anchors[page_id]]), context=context
                    )
                    ids.update(result["relationship_ids"])
                    groups += len(result.get("run_ids") or [result["run_id"]])
                except RelationshipBudgetError as exc:
                    logger.warning(
                        "Relationship budget reason=%s actual=%s limit=%s",
                        exc.reason,
                        exc.actual,
                        exc.limit,
                    )
                    failed = failed or exc
        if failed:
            await service.record_limit(
                context,
                failed,
                {"scope": "pages", "groups_completed": groups, "relationships": len(ids)},
            )
            raise IncompleteRelationships()
    # This completes relationships only. Tree construction remains visibly pending.
    return HandlerResult(completed=True, stage="relationships")

"""C-02 stage using the existing Worker context, outbox and fencing token."""

from genealogy_api.processing import HandlerResult
from genealogy_api.schemas.relationships import InferRequest
from genealogy_api.services.relationships import RelationshipService


async def process(context):
    await context.report_stage("relationships")
    await RelationshipService(context.results.database, context.results.settings).infer(
        InferRequest(document_id=context.document_id), context=context
    )
    # This completes relationships only. Tree construction remains visibly pending.
    return HandlerResult(completed=True, stage="relationships")

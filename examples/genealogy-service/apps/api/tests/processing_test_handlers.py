"""TEST ONLY. These functions verify infrastructure, not OCR or genealogy processing."""

import asyncio

from genealogy_api.processing import HandlerResult, PermanentProcessingError


async def success(context):
    for page_id in context.page_ids:
        original = await context.originals.open(context.document_id, page_id)
        try:
            if not original.stream.read(8):
                raise PermanentProcessingError("Empty test fixture")
        finally:
            original.stream.close()
    await context.report_stage("recognition")
    return HandlerResult(completed=True, stage="handler_completed")


async def slow(context):
    await context.report_stage("recognition")
    await asyncio.sleep(120)
    return HandlerResult(completed=True, stage="handler_completed")

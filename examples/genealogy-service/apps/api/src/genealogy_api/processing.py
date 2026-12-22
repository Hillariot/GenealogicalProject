"""Typed extension point only; no production OCR/genealogy handler is included."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib import import_module
from inspect import iscoroutinefunction
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from genealogy_api.services.documents import OriginalImageService

SAFE_ERRORS = {
    "SEMANTIC_CANCELLED": "Semantic processing cancelled by researcher",
    "SEMANTIC_EXHAUSTED": "Semantic resource limit or repeated cycles without progress",
    "OCR_PARTIAL": "Some pages require review; full pipeline did not complete",
    "OCR_FAILED": "One or more pages could not be recognized",
    "OCR_TIMEOUT": "Page recognition exceeded its time limit",
    "OCR_NODE_UNAVAILABLE": "Remote page recognition is temporarily unavailable",
    "NLP_EXTRACTION_DISABLED": "Qwen extraction is disabled",
    "QWEN_UNAVAILABLE": "Qwen server is not configured or temporarily unavailable",
    "QWEN_CONTEXT_EXCEEDED": "A source record exceeds Qwen's context budget",
    "QWEN_GENERATION_LIMIT": "Qwen reached its generation limit before returning a complete result",
    "QWEN_INVALID_OUTPUT": "Qwen returned invalid or unsupported extraction evidence",
    "EXTRACTION_TEMPORARY": "Page extraction is temporarily unavailable",
    "RESULT_STORAGE_UNAVAILABLE": "Result storage is temporarily unavailable",
    "RESULT_INTEGRITY": "Stored results failed integrity verification",
    "DATABASE_UNAVAILABLE": "Processing database is temporarily unavailable",
    "EXTRACTION_PARTIAL": "Извлечение или проверка части фрагментов не завершена. Полученные результаты сохранены.",
    "RELATIONSHIPS_PARTIAL": "Some relationship scopes exceeded the analysis limits; available results were preserved",
    "RELATIONSHIPS_CANCELLED": "Relationship analysis cancelled by researcher",
    "UNSUPPORTED_STAGE": "This processing stage is not implemented",
    "HANDLER_TEMPORARY": "Processing is temporarily unavailable",
    "HANDLER_PERMANENT": "Processing failed",
    "HANDLER_CONFIGURATION": "Processing handler is not available",
    "HANDLER_TIMEOUT": "Processing exceeded its time limit",
    "WORKER_INTERRUPTED": "Worker execution was interrupted",
    "SOURCE_NOT_FINALIZED": "Original images are not finalized or available",
}


class TransientProcessingError(Exception):
    code = "HANDLER_TEMPORARY"


class PermanentProcessingError(Exception):
    pass


class LeaseLost(Exception):
    pass


class HandlerResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    completed: Literal[True]
    allow_relationship_followup: bool = True
    stage: Literal[
        "recognition",
        "person_mentions",
        "extraction",
        "relationships",
        "structured_records",
        "genealogy_tree",
        "handler_completed",
    ]


@dataclass(frozen=True)
class ProcessingContext:
    job_id: str
    attempt_id: str
    document_id: str
    kind: str
    page_ids: tuple[str, ...]
    execution_token: str
    originals: OriginalImageService
    report_stage: Callable[[str], Awaitable[None]]
    results: object | None = None
    reuse_user_id: str | None = None


class ProcessingHandler(Protocol):
    async def __call__(self, context: ProcessingContext) -> HandlerResult: ...


def load_handler(path: str) -> ProcessingHandler:
    module, name = path.split(":", 1)
    handler = getattr(import_module(module), name)
    if not iscoroutinefunction(handler):
        raise PermanentProcessingError("Configured handler must be async")
    return handler

"""One authenticated HTTP search entry point in the existing FastAPI application."""

import asyncio

from fastapi import APIRouter, Depends, Request
from genealogy_search.fulltext import FullTextResult

from genealogy_api.auth import current_user
from genealogy_api.schemas.archive_search import (
    ArchiveSearchRequest,
    ArchiveSearchResponse,
    WordSearchRequest,
)
from genealogy_api.schemas.health import ErrorResponse
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.archive_search import ArchiveSearchService

router = APIRouter(prefix="/api/v1", tags=["archive-search"])


def service(request):
    return ArchiveSearchService(request.state.database, request.app.state.settings)


@router.post(
    "/archive-search",
    dependencies=[Depends(current_user)],
    response_model=ArchiveSearchResponse,
    responses={code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409, 413, 422, 503)},
    summary="Search processed archive documents (authenticated read access)",
    description=(
        "Read-only C-03.5 search over existing C-03 indexes. No OCR, indexing, pair creation or decisions. "
        "Names: exact/normal/fuzzy; text: exact/normal. Dates/places/relatives default to preferred; "
        "use requirement=required for strict filters. Confirmed current C-02 relations by default; "
        "include_proposed_relationships is explicit opt-in, rejected/stale relations never prove kinship. "
        "Only score_desc is supported, with deterministic source/version tie breakers. "
        "Counts and ordering apply to the disclosed bounded pool; truncated signals incomplete coverage. "
        "Cursor continues that pool, and changed snapshots return 409. "
        "Use existing protected source endpoints with the Authorization header."
    ),
)
async def archive_search(body: ArchiveSearchRequest, request: Request) -> ArchiveSearchResponse:
    try:
        async with asyncio.timeout(15):
            return await service(request).search(body)
    except TimeoutError as exc:
        raise ServiceError(503, "Archive search deadline exceeded; narrow the query") from exc


@router.post(
    "/archive-search/words",
    dependencies=[Depends(current_user)],
    response_model=FullTextResult,
    responses={code: {"model": ErrorResponse} for code in (400, 401, 403, 409, 413, 422, 503)},
    summary="Поиск по началу слова в сохранённом тексте",
    description="Существующий движок C-03.3. Последнее слово — префикс от 3 символов; например, Петр находит Петровъ. Остальные слова ищутся целиком. Поддерживаются фильтры документа, источника и вида. Только доступные пользователю документы. Результат не устанавливает личность.",
)
async def word_search(body: WordSearchRequest, request: Request):
    try:
        async with asyncio.timeout(15):
            return await service(request).words(body)
    except TimeoutError as exc:
        raise ServiceError(503, "Archive search deadline exceeded; narrow the query") from exc

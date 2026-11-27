import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Request
from genealogy_openlist.backend_models import BackendOpenListAdapter, BackendSearchResult
from genealogy_openlist.contracts import OpenListAdapterError
from genealogy_openlist.extraction_models import OpenListExtraction
from genealogy_openlist.models import OpenListError, OpenListRecordRequest
from genealogy_openlist.person_models import PersonSearchRequest
from pydantic import ValidationError
from starlette.responses import JSONResponse

from genealogy_api.auth import researcher
from genealogy_api.schemas.health import ErrorResponse
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.openlist import (
    OpenListProvider,
    OpenListQuery,
    OpenListResults,
    OpenListUnavailable,
)


async def operation_slot(request: Request) -> AsyncIterator[None]:
    limiter = request.app.state.openlist_slots
    if limiter is None:
        yield
        return
    try:
        limiter.acquire_nowait()
    except anyio.WouldBlock as exc:
        raise ServiceError(429, "Open List is busy; retry later") from exc
    try:
        yield
    finally:
        limiter.release()


router = APIRouter(
    prefix="/api/v1/openlist",
    tags=["openlist"],
    dependencies=[Depends(researcher), Depends(operation_slot, scope="function")],
    responses={code: {"model": ErrorResponse} for code in (401, 403, 429, 502, 503)},
)


def provider(request: Request) -> OpenListProvider:
    configured = request.app.state.openlist_provider
    if configured is None:
        raise ServiceError(503, "Open List adapter is not configured")
    return configured


@router.post("/search", summary="Find external source references in Open List")
async def search(
    body: OpenListQuery, request: Request, adapter: Annotated[OpenListProvider, Depends(provider)]
) -> OpenListResults:
    try:
        async with asyncio.timeout(request.app.state.openlist_legacy_timeout):
            items = await adapter.search(body)
        if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
            raise ServiceError(502, "Open List returned invalid source references")
        return OpenListResults(items=list(items[: body.limit]))
    except (OpenListUnavailable, OSError) as exc:
        raise ServiceError(503, "Open List is temporarily unavailable") from exc
    except ValidationError as exc:
        raise ServiceError(502, "Open List returned invalid source references") from exc


def advanced_adapter(request: Request) -> BackendOpenListAdapter:
    adapter = request.app.state.openlist_adapter
    if adapter is None:
        raise ServiceError(503, "Open List adapter is not configured")
    return adapter


def external_error(exc: OpenListAdapterError) -> JSONResponse:
    error = exc.error
    status = {
        "unsupported_query": 422,
        "not_found": 404,
        "revision_unavailable": 404,
        "rate_limited": 429,
        "timeout": 503,
        "maxlag": 503,
        "unavailable": 503,
        "forbidden": 503,
    }.get(error.code, 502)
    return JSONResponse(error.model_dump(mode="json"), status_code=status)


@router.post(
    "/search/advanced",
    response_model=BackendSearchResult,
    responses={
        422: {"model": ErrorResponse | OpenListError},
        429: {"model": ErrorResponse | OpenListError},
        502: {"model": OpenListError},
        503: {"model": ErrorResponse | OpenListError},
    },
    summary="Search external historical records and rank the retrieved candidates",
)
async def advanced_search(
    body: PersonSearchRequest, adapter: Annotated[BackendOpenListAdapter, Depends(advanced_adapter)]
):
    try:
        return await adapter.search(body)
    except OpenListAdapterError as exc:
        return external_error(exc)


@router.post(
    "/records",
    response_model=OpenListExtraction,
    responses={
        404: {"model": OpenListError},
        422: {"model": ErrorResponse | OpenListError},
        429: {"model": ErrorResponse | OpenListError},
        502: {"model": OpenListError},
        503: {"model": ErrorResponse | OpenListError},
    },
    summary="Read a historical record or a specific upstream revision",
)
async def record(
    body: OpenListRecordRequest,
    adapter: Annotated[BackendOpenListAdapter, Depends(advanced_adapter)],
):
    try:
        return await adapter.get_record(body)
    except OpenListAdapterError as exc:
        return external_error(exc)

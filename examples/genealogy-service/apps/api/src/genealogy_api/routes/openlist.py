import asyncio
from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError

from genealogy_api.auth import researcher
from genealogy_api.schemas.health import ErrorResponse
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.openlist import (
    OpenListProvider,
    OpenListQuery,
    OpenListResults,
    OpenListUnavailable,
)

router = APIRouter(
    prefix="/api/v1/openlist",
    tags=["openlist"],
    dependencies=[Depends(researcher)],
    responses={code: {"model": ErrorResponse} for code in (401, 403, 502, 503)},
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
        async with asyncio.timeout(request.app.state.settings.dependency_timeout_seconds):
            items = await adapter.search(body)
        if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
            raise ServiceError(502, "Open List returned invalid source references")
        return OpenListResults(items=list(items[: body.limit]))
    except (OpenListUnavailable, OSError) as exc:
        raise ServiceError(503, "Open List is temporarily unavailable") from exc
    except ValidationError as exc:
        raise ServiceError(502, "Open List returned invalid source references") from exc

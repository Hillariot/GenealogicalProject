from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from genealogy_openlist.contracts import OpenListAdapterError

from genealogy_api.auth import researcher
from genealogy_api.routes.openlist import advanced_adapter, external_error, operation_slot
from genealogy_api.schemas.openlist_reviews import (
    OpenListReviewList,
    OpenListReviewRead,
    OpenListReviewRequest,
)
from genealogy_api.services.auth import Principal
from genealogy_api.services.matches import MatchingService
from genealogy_api.services.openlist_reviews import OpenListReviewService

router = APIRouter(prefix="/api/v1/openlist/decisions", tags=["openlist"])


def service(request: Request):
    db = request.app.state.database
    return OpenListReviewService(db, MatchingService(db, request.app.state.settings))


@router.get("", response_model=OpenListReviewList, dependencies=[Depends(researcher)])
async def history(
    request: Request,
    mention_id: Annotated[str, Query(min_length=1, max_length=200)],
    page_id: Annotated[int | None, Query(gt=0, le=9007199254740991)] = None,
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    return await service(request).history(mention_id, page_id, offset, limit)


@router.post("", response_model=OpenListReviewRead)
async def decide(
    body: OpenListReviewRequest,
    request: Request,
    user: Annotated[Principal, Depends(researcher)],
    _slot: Annotated[None, Depends(operation_slot, scope="function")],
):
    async def load_record(criteria):
        return await advanced_adapter(request).get_record(criteria)

    try:
        return await service(request).decide(body, user, load_record)
    except OpenListAdapterError as exc:
        return external_error(exc)

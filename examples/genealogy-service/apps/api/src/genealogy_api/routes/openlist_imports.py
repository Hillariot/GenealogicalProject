from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from genealogy_openlist.contracts import OpenListAdapterError

from genealogy_api.auth import researcher
from genealogy_api.routes.openlist import advanced_adapter, external_error, operation_slot
from genealogy_api.schemas.openlist_imports import (
    OpenListImportConfirm,
    OpenListImportHistory,
    OpenListImportPreview,
    OpenListImportPreviewRequest,
    OpenListImportRead,
)
from genealogy_api.services.auth import Principal
from genealogy_api.services.documents import DocumentService
from genealogy_api.services.matches import MatchingService
from genealogy_api.services.openlist_imports import OpenListImportService
from genealogy_api.services.results import ResultService

router = APIRouter(prefix="/api/v1/openlist/imports", tags=["openlist"])


def service(request: Request):
    db, settings = request.app.state.database, request.app.state.settings

    async def load_record(criteria):
        return await advanced_adapter(request).get_record(criteria)

    return OpenListImportService(
        DocumentService(db, request.app.state.file_storage, settings),
        ResultService(db, settings),
        MatchingService(db, settings),
        load_record,
    )


@router.get("", response_model=OpenListImportHistory, dependencies=[Depends(researcher)])
async def history(
    request: Request,
    mention_id: Annotated[str, Query(min_length=1, max_length=200)],
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    return await service(request).history(mention_id, offset, limit)


@router.post(
    "/preview",
    response_model=OpenListImportPreview,
    dependencies=[Depends(researcher), Depends(operation_slot, scope="function")],
)
async def preview(body: OpenListImportPreviewRequest, request: Request):
    try:
        return await service(request).preview(body.review_id)
    except OpenListAdapterError as exc:
        return external_error(exc)


@router.post("/confirm", response_model=OpenListImportRead)
async def confirm(
    body: OpenListImportConfirm,
    request: Request,
    user: Annotated[Principal, Depends(researcher)],
    _slot: Annotated[None, Depends(operation_slot, scope="function")],
):
    try:
        return await service(request).confirm(body, user)
    except OpenListAdapterError as exc:
        return external_error(exc)

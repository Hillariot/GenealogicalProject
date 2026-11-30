from fastapi import APIRouter, Depends, Query, Request

from genealogy_api.auth import researcher
from genealogy_api.schemas.jobs import JobRead
from genealogy_api.schemas.results import (
    ArtifactRead,
    CorrectionRequest,
    OCRDocumentRead,
    OCRPageRead,
    ReprocessRequest,
    ResultList,
    StructuredResult,
)
from genealogy_api.schemas.structured import (
    StructuredCorrectionList,
    StructuredCorrectionRead,
    StructuredCorrectionRequest,
)
from genealogy_api.services.auth import Principal
from genealogy_api.services.queue import JobQueueService
from genealogy_api.services.results import ResultService
from genealogy_api.services.structured import StructuredReviewService

router = APIRouter(prefix="/api/v1/documents", tags=["results"])


def service(request):
    return ResultService(request.state.database, request.app.state.settings)


@router.get("/{document_id}/ocr", response_model=OCRDocumentRead)
async def document_ocr(document_id: str, request: Request):
    return await service(request).ocr(document_id)


@router.get("/{document_id}/pages/{page_id}/ocr", response_model=OCRPageRead)
async def page_ocr(document_id: str, page_id: str, request: Request, version_id: str | None = None):
    return await service(request).ocr(document_id, page_id, version_id)


@router.get("/{document_id}/results", response_model=ResultList)
async def results(
    document_id: str,
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return await service(request).list(document_id, limit, offset)


@router.get("/{document_id}/results/{version_id}", response_model=ArtifactRead)
async def result(document_id: str, version_id: str, request: Request):
    return await service(request).get(document_id, version_id)


@router.post(
    "/{document_id}/results/{version_id}/corrections", response_model=ArtifactRead, status_code=201
)
async def correction(
    document_id: str,
    version_id: str,
    body: CorrectionRequest,
    request: Request,
    user: Principal = Depends(researcher),
):
    return await service(request).correction(document_id, version_id, body, user.id)


@router.post("/{document_id}/reprocess", response_model=JobRead, status_code=202)
async def reprocess(document_id: str, body: ReprocessRequest, request: Request):
    state = request.app.state
    return await JobQueueService(
        request.state.database, state.file_storage, state.settings
    ).request(document_id, "extraction", body.input_version_ids)


@router.post(
    "/{document_id}/structured/corrections",
    response_model=StructuredCorrectionRead,
    status_code=201,
)
async def structured_correction(
    document_id: str,
    body: StructuredCorrectionRequest,
    request: Request,
    user: Principal = Depends(researcher),
):
    return await StructuredReviewService(service(request)).correct(document_id, body, user.id)


@router.get("/{document_id}/structured/corrections", response_model=StructuredCorrectionList)
async def structured_corrections(
    document_id: str,
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    page_id: str | None = None,
):
    return await StructuredReviewService(service(request)).history(
        document_id, limit, offset, page_id
    )


@router.get("/{document_id}/structured", response_model=StructuredResult)
async def structured(document_id: str, request: Request):
    return await service(request).structured(document_id)

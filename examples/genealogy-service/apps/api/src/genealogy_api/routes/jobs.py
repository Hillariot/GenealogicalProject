from fastapi import APIRouter, Request

from genealogy_api.schemas.health import ErrorResponse
from genealogy_api.schemas.jobs import JobRead, ProcessRequest
from genealogy_api.services.queue import JobQueueService

router = APIRouter(
    prefix="/api/v1",
    tags=["processing"],
    responses={
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
)


def service(request):
    return JobQueueService(
        request.state.database, request.app.state.file_storage, request.app.state.settings
    )


@router.post("/documents/{document_id}/process", response_model=JobRead, status_code=202)
async def process(document_id: str, request: Request, body: ProcessRequest | None = None):
    """Поставить документ в очередь (researcher). Без обработчика возвращает processing_enabled=false и stage=awaiting_handler."""
    return await service(request).request(document_id, (body or ProcessRequest()).kind)


@router.post(
    "/documents/{document_id}/pages/{page_id}/ocr/reprocess",
    response_model=JobRead,
    status_code=202,
)
async def reprocess_page(document_id: str, page_id: str, request: Request):
    return await service(request).request(document_id, "recognition", ocr_page_id=page_id)


@router.get("/jobs/{job_id}", response_model=JobRead)
async def job_status(job_id: str, request: Request):
    """Получить состояние задания, доступность обработки и историю попыток."""
    return await service(request).get(job_id)


@router.post("/jobs/{job_id}/cancel", response_model=JobRead)
async def cancel_semantic(job_id: str, request: Request):
    """Остановить активный семантический анализ в доступном документе."""
    return await service(request).cancel_semantic(job_id)


@router.post("/jobs/{job_id}/retry", response_model=JobRead, status_code=202)
async def retry_job(job_id: str, request: Request):
    return await service(request).retry(job_id)


@router.get("/documents/{document_id}/jobs", response_model=list[JobRead])
async def document_jobs(document_id: str, request: Request):
    return await service(request).document_jobs(document_id)

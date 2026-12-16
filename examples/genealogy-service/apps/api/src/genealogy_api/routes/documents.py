from collections.abc import AsyncIterator
from typing import Literal

import anyio
from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.responses import StreamingResponse

from genealogy_api.auth import researcher
from genealogy_api.document_text import (
    CSV,
    DOCX,
    GEDCOM,
    MAX_TEXT_BYTES,
    OPENLIST,
    SQLITE,
    TABULAR_MIMES,
    TXT,
    read_bounded,
)
from genealogy_api.file_storage import PDF, filename_mime
from genealogy_api.gedcom import parse_gedcom
from genealogy_api.schemas.documents import (
    DocumentKind,
    DocumentList,
    DocumentRead,
    DocumentUpload,
    PageRead,
    PageUpload,
)
from genealogy_api.schemas.gedcom import GedcomPreview
from genealogy_api.schemas.health import ErrorResponse
from genealogy_api.schemas.tabular import TableMapping, TabularPreview, TabularReview
from genealogy_api.service_errors import ServiceError
from genealogy_api.services.auth import Principal
from genealogy_api.services.document_deletion import DocumentDeletionService
from genealogy_api.services.documents import DocumentService, OpenedOriginal, OriginalImageService
from genealogy_api.tabular import prepare_import
from genealogy_api.tabular_source import inspect_tables

router = APIRouter(
    prefix="/api/v1/documents",
    tags=["documents"],
    responses={code: {"model": ErrorResponse} for code in [400, 404, 408, 409, 413, 415, 503]},
)


def multipart_schema(model: type[BaseModel] | None = None) -> dict:
    schema = model.model_json_schema() if model else {"type": "object"}
    schema.setdefault("properties", {})["file"] = {"type": "string", "format": "binary"}
    schema.setdefault("required", []).append("file")
    return {
        "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": schema}}}
    }


async def upload_form(request: Request) -> AsyncIterator[FormData]:
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "multipart/form-data"
    ):
        raise ServiceError(415, "Expected multipart/form-data")
    async with request.app.state.upload_slots:
        try:
            with anyio.fail_after(request.app.state.settings.upload_timeout_seconds):
                async with request.form(max_files=1, max_fields=14, max_part_size=16384) as form:
                    keys = [key for key, _ in form.multi_items()]
                    if len(keys) != len(set(keys)):
                        raise ServiceError(422, "Duplicate multipart fields are not allowed")
                    if not isinstance(form.get("file"), UploadFile):
                        raise ServiceError(422, "Ожидается один файл")
                    yield form
        except TimeoutError as exc:
            raise ServiceError(408, "Upload timed out") from exc


def metadata(form, model):
    try:
        return model.model_validate({key: value for key, value in form.items() if key != "file"})
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc


def service(request: Request) -> DocumentService:
    return DocumentService(
        request.state.database, request.app.state.file_storage, request.app.state.settings
    )


@router.post(
    "", status_code=201, response_model=DocumentRead, openapi_extra=multipart_schema(DocumentUpload)
)
async def create_document(
    request: Request,
    form: FormData = Depends(upload_form, scope="function"),
    user: Principal = Depends(researcher),
):
    """Загрузить изображение, PDF или текст (researcher); нужен title или description.

    PDF преобразуется в последовательные PNG-страницы для существующего OCR.
    Исходный PDF сохраняется. Лимиты по умолчанию: 32 МиБ, 50 страниц,
    25 млн пикселей на страницу, 100 млн суммарно, 200 dpi, 45 секунд.
    Защищённые и повреждённые PDF отклоняются без частичного сохранения.
    """
    return await service(request).create(
        form["file"].file,
        metadata(form, DocumentUpload),
        filename=form["file"].filename or "",
        author_id=user.id,
    )


@router.post(
    "/{document_id}/pages",
    status_code=201,
    response_model=PageRead,
    openapi_extra=multipart_schema(PageUpload),
)
async def add_page(
    document_id: str,
    request: Request,
    form: FormData = Depends(upload_form, scope="function"),
    user: Principal = Depends(researcher),
):
    """Добавить изображение или все страницы PDF; ответ содержит первую добавленную страницу.

    Нумерация PDF начинается с page_number. Любое пересечение номеров отменяет весь импорт.
    Получить полный список после добавления: GET /documents/{document_id}/pages.
    """
    return await service(request).add_page(
        document_id,
        form["file"].file,
        metadata(form, PageUpload),
        filename=form["file"].filename or "",
        author_id=user.id,
    )


@router.get("", response_model=DocumentList)
async def list_documents(
    request: Request,
    kind: DocumentKind | None = Query(default=None, description="Вид исторического документа"),
    limit: int = Query(default=20, ge=1, le=100, description="Размер страницы каталога"),
    offset: int = Query(
        default=0, ge=0, le=9223372036854775807, description="Число пропускаемых документов"
    ),
):
    """Просмотреть общий каталог документов с фильтром вида и постраничной выдачей."""
    return await service(request).list(kind=kind, limit=limit, offset=offset)


async def gedcom_payload(request: Request, form: FormData):
    file = form["file"]
    if filename_mime(file.filename or "") != GEDCOM:
        raise ServiceError(415, "Выберите файл GEDCOM с расширением .ged или .gedcom")
    limit = min(request.app.state.settings.max_upload_bytes, MAX_TEXT_BYTES)
    content = await run_in_threadpool(read_bounded, file.file, limit)
    return await run_in_threadpool(parse_gedcom, content)


@router.post(
    "/gedcom/preview",
    response_model=GedcomPreview,
    dependencies=[Depends(researcher)],
    openapi_extra=multipart_schema(),
)
async def preview_gedcom(request: Request, form: FormData = Depends(upload_form, scope="function")):
    if set(form) != {"file"}:
        raise ServiceError(422, "Для предварительного просмотра требуется только файл GEDCOM")
    return (await gedcom_payload(request, form)).preview()


class ConfirmGedcom(DocumentUpload):
    kind: Literal["other"] = "other"
    preview_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post(
    "/gedcom/confirm",
    status_code=201,
    response_model=DocumentRead,
    openapi_extra=multipart_schema(ConfirmGedcom),
)
async def confirm_gedcom(
    request: Request,
    form: FormData = Depends(upload_form, scope="function"),
    user: Principal = Depends(researcher),
):
    body = metadata(form, ConfirmGedcom)
    parsed = await gedcom_payload(request, form)
    if parsed.digest != body.preview_sha256:
        raise ServiceError(409, "Файл изменился. Повторите предварительный просмотр GEDCOM")
    file = form["file"]
    await file.seek(0)
    return await service(request).import_structured(
        file.file, body, file.filename or "", parsed, user
    )


async def tabular_source(request: Request, form: FormData):
    file = form["file"]
    mime = filename_mime(file.filename or "")
    if mime not in TABULAR_MIMES:
        raise ServiceError(415, "Выберите файл CSV или SQLite")
    limit = min(request.app.state.settings.max_upload_bytes, MAX_TEXT_BYTES)
    return await run_in_threadpool(read_bounded, file.file, limit), mime


def parse_mapping(value: str):
    try:
        return TableMapping.model_validate_json(value)
    except ValidationError as exc:
        reason = exc.errors(include_input=False)[0]["msg"]
        raise ServiceError(422, f"Проверьте сопоставление полей: {reason}") from exc


class ReviewMapping(BaseModel):
    mapping: str = Field(min_length=2, max_length=8192)


class ConfirmTabular(DocumentUpload, ReviewMapping):
    kind: Literal["other"] = "other"
    review_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post(
    "/tabular/preview",
    response_model=TabularPreview,
    dependencies=[Depends(researcher)],
    openapi_extra=multipart_schema(),
)
async def preview_tabular(
    request: Request, form: FormData = Depends(upload_form, scope="function")
):
    if set(form) != {"file"}:
        raise ServiceError(422, "Для просмотра нужен один файл")
    content, mime = await tabular_source(request, form)
    return await run_in_threadpool(inspect_tables, content, mime)


@router.post(
    "/tabular/review",
    response_model=TabularReview,
    dependencies=[Depends(researcher)],
    openapi_extra=multipart_schema(ReviewMapping),
)
async def review_tabular(request: Request, form: FormData = Depends(upload_form, scope="function")):
    body = metadata(form, ReviewMapping)
    mapping = parse_mapping(body.mapping)
    content, mime = await tabular_source(request, form)
    plan = await run_in_threadpool(prepare_import, content, mime, mapping)
    return plan.review()


@router.post(
    "/tabular/confirm",
    status_code=201,
    response_model=DocumentRead,
    openapi_extra=multipart_schema(ConfirmTabular),
)
async def confirm_tabular(
    request: Request,
    form: FormData = Depends(upload_form, scope="function"),
    user: Principal = Depends(researcher),
):
    body = metadata(form, ConfirmTabular)
    mapping = parse_mapping(body.mapping)
    content, mime = await tabular_source(request, form)
    plan = await run_in_threadpool(prepare_import, content, mime, mapping)
    if plan.review_sha256 != body.review_sha256:
        raise ServiceError(409, "Файл или сопоставление изменились. Повторите проверку импорта")
    file = form["file"]
    await file.seek(0)
    return await service(request).import_structured(
        file.file, body, file.filename or "", plan, user
    )


class DocumentDeletionRead(BaseModel):
    document_id: str
    deleted: Literal[True]
    cleanup_pending: bool


@router.delete("/{document_id}", response_model=DocumentDeletionRead)
async def delete_document(
    document_id: str, request: Request, user: Principal = Depends(researcher)
):
    return await DocumentDeletionService(
        request.state.database, request.app.state.file_storage, request.app.state.settings
    ).delete(document_id, user)


@router.get("/{document_id}", response_model=DocumentRead)
async def get_document(document_id: str, request: Request):
    return await service(request).get(document_id)


@router.get("/{document_id}/pages", response_model=list[PageRead])
async def list_pages(document_id: str, request: Request):
    return (await service(request).get(document_id)).pages


class OriginalResponse(StreamingResponse):
    def __init__(self, opened: OpenedOriginal, *, download=False):
        self.opened = opened
        extension = {
            "image/jpeg": "jpg",
            "image/png": "png",
            "image/tiff": "tiff",
            "image/webp": "webp",
            "image/bmp": "bmp",
            TXT: "txt",
            CSV: "csv",
            SQLITE: "sqlite",
            GEDCOM: "ged",
            OPENLIST: "txt",
            DOCX: "docx",
            PDF: "pdf",
        }[opened.metadata.mime_type]
        super().__init__(
            iter(lambda: opened.stream.read(65536), b""),
            media_type=opened.metadata.mime_type,
            headers={
                "Content-Length": str(opened.metadata.size),
                "ETag": '"' + opened.metadata.sha256 + '"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'{"attachment" if download else "inline"}; filename="page.{extension}"',
            },
        )

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(self.opened.stream.close)


@router.get(
    "/{document_id}/pages/{page_id}/image",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                mime: {"schema": {"type": "string", "format": "binary"}}
                for mime in ["image/jpeg", "image/png", "image/tiff", "image/webp", "image/bmp"]
            }
        }
    },
)
async def get_image(document_id: str, page_id: str, request: Request):
    images = OriginalImageService(
        request.state.database,
        request.app.state.file_storage,
        verify=request.app.state.settings.verify_file_integrity_on_read,
    )
    opened = await images.open(document_id, page_id)
    if not opened.metadata.mime_type.startswith("image/"):
        opened.stream.close()
        raise ServiceError(415, "Эта страница содержит текстовый файл")
    return OriginalResponse(opened)


@router.get("/{document_id}/pages/{page_id}/original", response_class=StreamingResponse)
async def download_original(document_id: str, page_id: str, request: Request):
    originals = OriginalImageService(
        request.state.database,
        request.app.state.file_storage,
        verify=request.app.state.settings.verify_file_integrity_on_read,
    )
    return OriginalResponse(await originals.open(document_id, page_id), download=True)


@router.get(
    "/{document_id}/pages/{page_id}/pdf",
    response_class=StreamingResponse,
    responses={200: {"content": {PDF: {"schema": {"type": "string", "format": "binary"}}}}},
)
async def download_pdf(document_id: str, page_id: str, request: Request):
    """Скачать неизменённый PDF-источник страницы с теми же правами доступа."""
    originals = OriginalImageService(
        request.state.database,
        request.app.state.file_storage,
        verify=request.app.state.settings.verify_file_integrity_on_read,
    )
    return OriginalResponse(await originals.open(document_id, page_id, pdf=True), download=True)

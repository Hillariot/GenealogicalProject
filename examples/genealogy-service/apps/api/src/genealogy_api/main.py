import logging
from collections.abc import Mapping
from contextlib import asynccontextmanager

import anyio
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from genealogy_api import __version__
from genealogy_api.auth import document_access
from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.errors import install_handlers
from genealogy_api.file_storage import FileStorage, LocalFileStorage
from genealogy_api.repositories.health import HealthRepository
from genealogy_api.request_logging import RequestLoggingMiddleware
from genealogy_api.routes import (
    archive_search,
    auth,
    documents,
    health,
    jobs,
    matches,
    openlist,
    openlist_imports,
    openlist_reviews,
    relationships,
    results,
    v1,
)
from genealogy_api.schemas.health import ErrorResponse
from genealogy_api.services.health import HealthService, Probe
from genealogy_api.services.openlist import OpenListProvider, configure_openlist
from genealogy_api.upload_limits import UploadSizeLimitMiddleware

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    probes: Mapping[str, Probe] | None = None,
    database: Database | None = None,
    file_storage: FileStorage | None = None,
    *,
    openlist_provider: OpenListProvider | None = None,
) -> FastAPI:
    settings = settings or Settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.file_storage = (
            file_storage
            if file_storage is not None
            else LocalFileStorage(
                settings.file_storage_root,
                max_bytes=settings.max_upload_bytes,
                max_pixels=settings.max_image_pixels,
                max_dimension=settings.max_image_dimension,
            )
        )
        app.state.upload_slots = anyio.Semaphore(settings.max_concurrent_uploads)
        app.state.auth_slots = anyio.CapacityLimiter(settings.max_concurrent_password_checks)
        app.state.database = database if database is not None else Database.from_settings(settings)
        redis = Redis.from_url(
            str(settings.redis_url),
            socket_connect_timeout=settings.dependency_timeout_seconds,
            socket_timeout=settings.dependency_timeout_seconds,
        )
        repository = HealthRepository(settings, redis)
        app.state.health = HealthService(
            probes
            if probes is not None
            else {"postgres": repository.postgres, "redis": repository.cache},
            settings.dependency_timeout_seconds,
        )
        logger.info("API started")
        try:
            async with configure_openlist(settings) as managed:
                if managed is not None:
                    legacy, adapter = managed
                    app.state.openlist_provider = (
                        legacy if openlist_provider is None else openlist_provider
                    )
                    app.state.openlist_adapter = adapter
                    app.state.openlist_slots = anyio.CapacityLimiter(
                        settings.openlist_max_concurrent_operations
                    )
                    if openlist_provider is None:
                        app.state.openlist_legacy_timeout = (
                            settings.openlist_operation_timeout_seconds
                        )
                yield
        finally:
            app.state.openlist_provider = openlist_provider
            app.state.openlist_adapter = None
            app.state.openlist_slots = None
            app.state.openlist_legacy_timeout = settings.dependency_timeout_seconds
            try:
                await redis.aclose()
            finally:
                await app.state.database.close()
            logger.info("API stopped")

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
        description=(
            "REST API сервиса «Истоки»: исторические документы, упоминания, "
            "персоны и подтверждаемые исследователем связи. "
            "Войдите через POST /api/v1/auth/login и укажите access_token в Authorize. "
            "Общие документы видны авторизованным пользователям, приватные — только владельцу. "
            "viewer читает доступные документы и выполняет поисковые запросы; "
            "researcher также загружает документы и подтверждает изменения. "
            "При выключенной обработке задания ожидают обработчик (awaiting_handler). "
            "Публичные Swagger UI и OpenAPI отключаются через DOCS_ENABLED=false."
        ),
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        swagger_ui_oauth2_redirect_url=None,
        responses={422: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    )
    app.state.openlist_provider = openlist_provider
    app.state.openlist_adapter = None
    app.state.openlist_slots = None
    app.state.openlist_legacy_timeout = settings.dependency_timeout_seconds
    install_handlers(app)

    app.add_middleware(RequestLoggingMiddleware, error_handler=app.exception_handlers[Exception])

    app.add_middleware(UploadSizeLimitMiddleware, max_bytes=settings.max_upload_bytes + 65536)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
    )

    app.include_router(health.router)
    app.include_router(v1.router)
    app.include_router(auth.router)
    app.include_router(archive_search.router)
    app.include_router(matches.search_router)
    app.include_router(openlist.router)
    app.include_router(openlist_imports.router)
    app.include_router(openlist_reviews.router)
    for router in (
        documents.router,
        jobs.router,
        results.router,
        matches.router,
        relationships.router,
    ):
        app.include_router(router, dependencies=[Depends(document_access)])
    return app

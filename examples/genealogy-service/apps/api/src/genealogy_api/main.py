import logging
from collections.abc import Mapping
from contextlib import asynccontextmanager
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from genealogy_api import __version__
from genealogy_api.config import Settings
from genealogy_api.database import Database
from genealogy_api.errors import install_handlers
from genealogy_api.repositories.health import HealthRepository
from genealogy_api.routes import health, v1
from genealogy_api.schemas.health import ErrorResponse
from genealogy_api.services.health import HealthService, Probe

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    probes: Mapping[str, Probe] | None = None,
    database: Database | None = None,
) -> FastAPI:
    settings = settings or Settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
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
            yield
        finally:
            try:
                await redis.aclose()
            finally:
                await app.state.database.close()
            logger.info("API stopped")

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
        responses={422: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    )
    install_handlers(app)

    @app.middleware("http")
    async def request_log(request: Request, call_next):
        started = perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            # Consume handled errors so the ASGI server cannot log sensitive exception text.
            response = await app.exception_handlers[Exception](request, exc)
        logger.info(
            "%s %s status=%s duration_ms=%.1f",
            request.method,
            request.url.path,
            response.status_code,
            (perf_counter() - started) * 1000,
        )
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET"],
        allow_headers=["Content-Type"],
    )

    app.include_router(health.router)
    app.include_router(v1.router)
    return app

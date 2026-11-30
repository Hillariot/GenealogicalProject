from fastapi import APIRouter, Request, Response

from genealogy_api.schemas.health import Health

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live", response_model=Health)
async def live() -> Health:
    """Проверить, что процесс API работает; зависимости не опрашиваются."""
    return Health(status="ok")


@router.get("/ready", response_model=Health, responses={503: {"model": Health}})
async def ready(request: Request, response: Response) -> Health:
    """Проверить PostgreSQL, актуальность миграций Alembic и Redis; при неготовности вернуть 503."""
    result = await request.app.state.health.ready()
    response.status_code = 200 if result.status == "ok" else 503
    return result

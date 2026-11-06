from fastapi import APIRouter, Request

from genealogy_api import __version__
from genealogy_api.schemas.health import ServiceInfo

router = APIRouter(prefix="/api/v1", tags=["service"])


@router.get("", response_model=ServiceInfo)
async def service_info(request: Request) -> ServiceInfo:
    return ServiceInfo(name=request.app.title, version=__version__)

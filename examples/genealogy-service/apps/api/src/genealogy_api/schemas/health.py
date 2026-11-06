from typing import Literal

from pydantic import BaseModel


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, Literal["ok", "unavailable"]] = {}


class ServiceInfo(BaseModel):
    name: str
    version: str


class ErrorResponse(BaseModel):
    error: str

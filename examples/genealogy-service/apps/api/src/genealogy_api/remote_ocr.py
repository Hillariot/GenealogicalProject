"""Backend transport for the existing private GPU Manuscript page endpoint."""

import asyncio
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import Literal

import httpx
from genealogy_ocr.api import OCRService, PageOutcome, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Result
from genealogy_ocr.local import safe_path
from genealogy_ocr.service import failed
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from genealogy_api.config import Settings

REMOTE_PROFILE = "gpu-manuscript"
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class GatewayPage(BaseModel):
    engine: Literal["manuscript"]
    scope: Literal["page"]
    text: str
    model_version: str = Field(default="gpu-node-unversioned", min_length=1, max_length=256)


class RemoteOCRError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def node_token(settings: Settings) -> str:
    secret = settings.ocr_node_token
    token = secret.get_secret_value() if secret else ""
    if (
        len(token) < 32
        or not token.isascii()
        or not token.isprintable()
        or any(char.isspace() for char in token)
    ):
        raise ValueError("GPU Worker requires OCR_NODE_TOKEN with at least 32 ASCII characters")
    return token


def read_verified_image(page: PageRequest, work: Path) -> bytes:
    with safe_path(work, page.image.path).open("rb") as source:
        raw = source.read(MAX_IMAGE_BYTES + 1)
    if len(raw) > MAX_IMAGE_BYTES:
        raise RemoteOCRError("OCR_NODE_REJECTED", "Page exceeds the GPU Gateway's 32 MiB limit")
    if sha256(raw).hexdigest() != page.image.sha256:
        raise RemoteOCRError("OCR_NODE_REJECTED", "GPU OCR source checksum differs")
    return raw


async def request_page(settings: Settings, token: str, raw: bytes) -> GatewayPage:
    timeout = settings.ocr_page_timeout_seconds
    endpoint = f"{settings.ocr_node_url}/v1/ocr/{settings.ocr_node_engine}"
    body = bytearray()
    try:
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False) as client,
            client.stream(
                "POST",
                endpoint,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                files={"file": ("page", raw, "application/octet-stream")},
            ) as response,
        ):
            status = response.status_code
            if status in {401, 403}:
                raise RemoteOCRError("OCR_NODE_AUTH", "GPU Gateway rejected authorization")
            if status in {408, 504}:
                raise RemoteOCRError("timeout", "GPU Gateway timed out")
            if status == 429 or 500 <= status < 600:
                raise RemoteOCRError(
                    "OCR_NODE_UNAVAILABLE", "GPU Gateway is temporarily unavailable"
                )
            if status != 200:
                raise RemoteOCRError("OCR_NODE_REJECTED", "GPU Gateway rejected the OCR request")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise RemoteOCRError("OCR_NODE_INVALID_OUTPUT", "Unsupported GPU response encoding")
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise RemoteOCRError("OCR_NODE_INVALID_OUTPUT", "GPU response exceeds 2 MiB")
                body.extend(chunk)
    except (TimeoutError, httpx.TimeoutException):
        raise RemoteOCRError("timeout", "GPU Gateway timed out") from None
    except httpx.TransportError:
        raise RemoteOCRError(
            "OCR_NODE_UNAVAILABLE", "GPU Gateway is temporarily unavailable"
        ) from None

    try:
        return GatewayPage.model_validate_json(body)
    except ValidationError:
        raise RemoteOCRError(
            "OCR_NODE_INVALID_OUTPUT", "Invalid GPU Gateway page response"
        ) from None


async def recognize_remote_page(settings: Settings, page: PageRequest, work: Path) -> PageOutcome:
    token = node_token(settings)
    profile = Profile.model_validate(
        {
            "adapter": {
                "engine": "gpu-node-manuscript",
                "weights": "remote",
                "device": "cuda:0",
                "timeout_seconds": settings.ocr_page_timeout_seconds,
            }
        }
    )
    started = monotonic()
    try:
        raw = await run_in_threadpool(read_verified_image, page, work)
        response: GatewayPage | RemoteOCRError = await request_page(settings, token, raw)
    except RemoteOCRError as exc:
        response = exc

    def executor(sample, image_root, config, weights_root):
        seconds = monotonic() - started
        if isinstance(response, RemoteOCRError):
            return failed(sample, profile, response.code, str(response), seconds)
        return Result(
            schema_version="1.0",
            engine=config.engine,
            model_id=config.model_id,
            model_version=response.model_version,
            image_id=sample.image_id,
            image_sha256=sample.image.sha256,
            synthetic=sample.synthetic,
            recognized_text=response.text,
            regions=[],
            runtime={"seconds": seconds, "includes_model_loading": False},
            device={"kind": "cuda", "name": config.device},
            configuration={
                "transport": "private-gpu-node",
                "engine": response.engine,
                "geometry": "not_provided",
                "remote_version": response.model_version,
            },
            status="success",
            errors=[],
        )

    return OCRService(work, work, {page.model: profile}, executor=executor).recognize_page(page)

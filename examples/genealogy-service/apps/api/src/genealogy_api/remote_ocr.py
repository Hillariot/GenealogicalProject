"""Backend transport for the existing private GPU Gateway page and line endpoints."""

import asyncio
import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import monotonic
from typing import Literal

import httpx
from genealogy_ocr.api import OCRService, PageOutcome, PageRequest
from genealogy_ocr.contracts import Profile
from genealogy_ocr.data import Box, Result
from genealogy_ocr.layout import detect_layout
from genealogy_ocr.local import safe_path
from genealogy_ocr.service import failed
from PIL import Image
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from genealogy_api.config import GPUOCREngine, Settings

MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_WORKER_INPUT_BYTES = 20 * 1024 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
GPU_DEVICE = {"manuscript": "cuda:0", "crnn": "cuda:1", "kansallis": "cuda:2"}


def remote_profile(engine: GPUOCREngine) -> str:
    return f"gpu-{engine}"


class GatewayResult(BaseModel):
    engine: GPUOCREngine
    scope: Literal["page", "line"]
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
        raise RemoteOCRError("OCR_NODE_REJECTED", "Source exceeds the GPU OCR input limit")
    if sha256(raw).hexdigest() != page.image.sha256:
        raise RemoteOCRError("OCR_NODE_REJECTED", "GPU OCR source checksum differs")
    return raw


def decode_page(page: PageRequest, raw: bytes) -> Image.Image:
    try:
        with Image.open(BytesIO(raw)) as source:
            if (
                source.size != (page.image.width, page.image.height)
                or getattr(source, "n_frames", 1) != 1
            ):
                raise ValueError("Unexpected page dimensions or frame count")
            return source.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise RemoteOCRError("OCR_NODE_REJECTED", "Source cannot be decoded for line OCR") from None


def encode_line(raster: Image.Image, box: Box) -> bytes:
    with raster.crop(box) as crop, BytesIO() as output:
        crop.save(output, format="PNG")
        return output.getvalue()


async def request_image(
    client: httpx.AsyncClient,
    endpoint: str,
    engine: GPUOCREngine,
    scope: Literal["page", "line"],
    raw: bytes,
) -> GatewayResult:
    if len(raw) > MAX_WORKER_INPUT_BYTES:
        raise RemoteOCRError("OCR_NODE_REJECTED", "GPU Worker input exceeds 20 MiB")
    upload = (
        ("page", raw, "application/octet-stream")
        if scope == "page"
        else ("line.png", raw, "image/png")
    )
    body = bytearray()
    try:
        async with client.stream("POST", endpoint, files={"file": upload}) as response:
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
    except httpx.TimeoutException:
        raise RemoteOCRError("timeout", "GPU Gateway timed out") from None
    except httpx.TransportError:
        raise RemoteOCRError(
            "OCR_NODE_UNAVAILABLE", "GPU Gateway is temporarily unavailable"
        ) from None

    try:
        parsed = GatewayResult.model_validate_json(body)
    except ValidationError:
        raise RemoteOCRError("OCR_NODE_INVALID_OUTPUT", "Invalid GPU Gateway response") from None
    if parsed.engine != engine or parsed.scope != scope:
        raise RemoteOCRError(
            "OCR_NODE_INVALID_OUTPUT", "GPU reply engine or scope differs from request"
        )
    return parsed


async def recognize_remote_page(
    settings: Settings, page: PageRequest, work: Path, *, engine: GPUOCREngine | None = None
) -> PageOutcome:
    engine = engine or settings.ocr_node_engine
    scope = "page" if engine == "manuscript" else "line"
    endpoint = f"{settings.ocr_node_url}/v1/ocr/{engine}"
    timeout = settings.ocr_page_timeout_seconds
    profile = Profile.model_validate(
        {
            "adapter": {
                "engine": f"gpu-node-{engine}",
                "weights": "remote",
                "device": GPU_DEVICE[engine],
                "input_scope": scope,
                "timeout_seconds": timeout,
            }
        }
    )
    headers = {
        "Authorization": f"Bearer {node_token(settings)}",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    started = monotonic()
    reply, error, layout = None, None, None
    regions = []
    try:
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(
                timeout=timeout, trust_env=False, follow_redirects=False, headers=headers
            ) as client,
        ):
            raw = await run_in_threadpool(read_verified_image, page, work)
            if scope == "page":
                reply = await request_image(client, endpoint, engine, scope, raw)
            else:
                with await run_in_threadpool(decode_page, page, raw) as raster:
                    layout = await run_in_threadpool(detect_layout, raster, page.document_type)
                    if layout.status != "ready":
                        raise RemoteOCRError("LayoutUnavailable", layout.reason)
                    text_size = 0
                    text_limit = min(MAX_RESPONSE_BYTES, settings.max_result_bytes // 4)
                    for area in layout.areas:
                        for box in area.lines:
                            png = await run_in_threadpool(encode_line, raster, box)
                            line = await request_image(client, endpoint, engine, scope, png)
                            if reply is not None and line.model_version != reply.model_version:
                                raise RemoteOCRError(
                                    "OCR_NODE_INVALID_OUTPUT",
                                    "GPU model version changed within a page",
                                )
                            text_size += len(
                                json.dumps(line.text, ensure_ascii=False).encode("utf-8")
                            )
                            if text_size > text_limit:
                                raise RemoteOCRError(
                                    "OCR_NODE_INVALID_OUTPUT",
                                    "Combined GPU OCR text exceeds the page limit",
                                )
                            reply = line
                            order = len(regions)
                            regions.append(
                                {
                                    "region_id": f"fragment-{order:06d}",
                                    "bbox": box,
                                    "reading_order": order,
                                    "recognized_text": line.text,
                                }
                            )
    except TimeoutError:
        error = RemoteOCRError("timeout", "GPU Gateway timed out")
    except RemoteOCRError as exc:
        error = exc
    seconds = monotonic() - started
    configuration = {
        "transport": "private-gpu-node",
        "engine": engine,
        "geometry": "not_provided" if scope == "page" else "original_image_pixels",
    }
    if layout is not None:
        configuration["line_segmentation"] = layout.metadata()
    if reply is not None:
        configuration["remote_version"] = reply.model_version

    def executor(sample, image_root, config, weights_root):
        if reply is None:
            result = failed(sample, profile, error.code, str(error), seconds)
            result.configuration.update(configuration)
            result.runtime.includes_model_loading = False
            return result
        return Result(
            schema_version="1.0",
            engine=config.engine,
            model_id=config.model_id,
            model_version=reply.model_version,
            image_id=sample.image_id,
            image_sha256=sample.image.sha256,
            synthetic=sample.synthetic,
            recognized_text=reply.text
            if scope == "page"
            else "\n".join(region["recognized_text"] for region in regions),
            regions=regions,
            runtime={"seconds": seconds, "includes_model_loading": False},
            device={"kind": "cuda", "name": config.device},
            configuration=configuration,
            status="partial" if error else "success",
            errors=[{"code": error.code, "message": str(error)}] if error else [],
        )

    return OCRService(work, work, {page.model: profile}, executor=executor).recognize_page(page)

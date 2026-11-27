"""Private Istoki GPU-node gateway. Bind to loopback behind reverse SSH."""

import os
import secrets
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, File, Header, HTTPException, UploadFile

TOKEN = os.environ.get("ISTOKI_GPU_TOKEN", "")
if len(TOKEN) < 32:
    raise RuntimeError("ISTOKI_GPU_TOKEN must be at least 32 characters")
BACKENDS = {"manuscript": 8101, "crnn": 8102, "kansallis": 8103}
MAX_SIZE = 20 * 1024 * 1024


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(240.0, connect=3.0), trust_env=False
    ) as client:
        app.state.client = client
        yield


app = FastAPI(
    title="Istoki private GPU node",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def authorize(authorization: str | None):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Authentication required")
    if not secrets.compare_digest(authorization[7:], TOKEN):
        raise HTTPException(403, "Invalid token")


@app.get("/health")
async def health(authorization: str | None = Header(default=None)):
    authorize(authorization)
    states = {}
    for engine, port in BACKENDS.items():
        try:
            response = await app.state.client.get(f"http://127.0.0.1:{port}/health", timeout=3.0)
            states[engine] = (
                response.status_code == 200 and response.json().get("status") == "ready"
            )
        except (httpx.HTTPError, ValueError):
            states[engine] = False
    return {
        "node": "istoki-gpu",
        "engines": states,
        "status": "ready" if all(states.values()) else "degraded",
    }


@app.post("/v1/ocr/{engine}")
async def ocr(
    engine: str, file: UploadFile = File(...), authorization: str | None = Header(default=None)
):
    authorize(authorization)
    if engine not in BACKENDS:
        raise HTTPException(404, "Unknown OCR engine")
    # Read no more than the agreed page-size limit; do not log document contents.
    data = await file.read(MAX_SIZE + 1)
    if len(data) > MAX_SIZE:
        raise HTTPException(413, "Document exceeds 20 MiB")
    try:
        response = await app.state.client.post(
            f"http://127.0.0.1:{BACKENDS[engine]}/ocr",
            files={
                "file": (
                    file.filename or "image",
                    data,
                    file.content_type or "application/octet-stream",
                )
            },
        )
    except httpx.HTTPError as exc:
        raise HTTPException(503, "OCR engine unavailable") from exc
    if response.status_code != 200:
        raise HTTPException(
            503 if response.status_code >= 500 else response.status_code,
            "OCR engine rejected document",
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise HTTPException(502, "Invalid OCR engine response") from exc
    if payload.get("engine") != engine or not isinstance(payload.get("text"), str):
        raise HTTPException(502, "Invalid OCR engine payload")
    return {
        "engine": engine,
        "scope": payload.get("scope"),
        "model_version": payload.get("model_version", "gpu-node-unversioned"),
        "text": payload["text"],
    }

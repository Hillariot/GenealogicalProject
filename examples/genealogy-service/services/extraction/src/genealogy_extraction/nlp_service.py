"""Local experimental HTTP service over the existing extraction DTOs."""

from asyncio import Lock
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from genealogy_extraction.core import ExtractionRequest, ExtractionResult
from genealogy_extraction.experimental_result import GLiNERExtractionResult
from genealogy_extraction.providers import create_extractor

MAX_BODY_BYTES = 1024 * 1024
MAX_TEXT_CHARS = 100_000


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.extractor = await run_in_threadpool(create_extractor)
    app.state.busy = Lock()
    yield


app = FastAPI(title="Istoki experimental NLP", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/extract", response_model=GLiNERExtractionResult | ExtractionResult)
async def extract(http: Request):
    busy = http.app.state.busy
    if busy.locked():
        raise HTTPException(429, "An extraction is already running")
    async with busy:
        body = bytearray()
        async for chunk in http.stream():
            if len(body) + len(chunk) > MAX_BODY_BYTES:
                raise HTTPException(413, "Extraction request exceeds 1 MiB")
            body.extend(chunk)
        try:
            request = ExtractionRequest.model_validate_json(body)
        except ValidationError as exc:
            raise HTTPException(422, "Invalid ExtractionRequest") from exc
        if len(request.text) > MAX_TEXT_CHARS:
            raise HTTPException(413, "Send independent text sections of up to 100000 characters")
        return await run_in_threadpool(http.app.state.extractor.extract, request)

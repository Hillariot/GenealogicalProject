"""Small, bounded client for a local llama.cpp server."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from threading import BoundedSemaphore, Lock
from time import perf_counter, sleep
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from genealogy_extraction.review_runtime import ReviewCache

_run_telemetry = ContextVar("qwen_run_telemetry", default=None)


@contextmanager
def observe_qwen_run(observer):
    token = _run_telemetry.set(observer)
    try:
        yield
    finally:
        _run_telemetry.reset(token)


class QwenSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str | None = None
    model: str = Field(default="qwen3-8b", min_length=1, max_length=128)
    context_tokens: int = Field(default=4096, ge=512, le=32768)
    max_tokens: int = Field(default=1536, ge=64)
    temperature: float = Field(default=0, ge=0, le=2)
    timeout_seconds: float = Field(default=60, gt=0, le=300)
    connect_timeout_seconds: float = Field(default=3, gt=0, le=30)
    retries: int = Field(default=1, ge=0, le=3)
    review_max_calls: int = Field(default=8, ge=0, le=100)
    review_retries: int = Field(default=0, ge=0, le=1)
    review_cache_entries: int = Field(default=128, ge=0, le=1024)
    review_cache_ttl_seconds: float = Field(default=900, gt=0, le=86400)
    parallel_requests: int = Field(default=1, ge=1, le=8)
    json_mode: Literal["schema", "object", "off"] = "schema"

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        if value in (None, ""):
            return None
        url = urlsplit(value)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.port == 0
            or url.path.rstrip("/") not in {"", "/v1"}
            or any(char in value for char in "?#\\")
            or not value.isascii()
            or any(not char.isprintable() or char.isspace() for char in value)
        ):
            raise ValueError("Qwen URL must be an internal HTTP origin, optionally ending in /v1")
        return value.rstrip("/").removesuffix("/v1")

    @model_validator(mode="after")
    def check_context(self):
        if self.max_tokens >= self.context_tokens:
            raise ValueError("Qwen output tokens must leave space for the prompt")
        return self


class QwenUnavailable(ConnectionError):
    """Temporary network, capacity or server failure."""


class QwenInvalidOutput(ValueError):
    """The server rejected the request or returned unusable data."""


class QwenResponseError(QwenInvalidOutput):
    """Malformed generated content, eligible for a record-local repair."""

    def __init__(self, message, payload=None):
        super().__init__(message)
        self.payload = payload


class QwenGenerationLimit(QwenResponseError):
    """The server reported a truncated completion."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise QwenResponseError("Повторяющиеся ключи JSON")
        result[key] = value
    return result


def _reject_constant(_value):
    raise QwenResponseError("JSON содержит недопустимое числовое значение")


def _generated_response(content, response_type):
    try:
        data = json.loads(
            content, object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    except (ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, QwenResponseError):
            raise
        raise QwenResponseError("Ответ не является полным корректным JSON") from None
    try:
        return response_type.model_validate(data, strict=True)
    except ValidationError as exc:
        # Locations may contain arbitrary model-provided keys. Only echo known fields.
        fields = {
            "mentions",
            "facts",
            "id",
            "name",
            "quote",
            "subject",
            "predicate",
            "value",
            "related",
        }
        items = []
        for error in exc.errors(include_input=False, include_context=False, include_url=False)[:4]:
            path = ".".join(
                str(key) if isinstance(key, int) or key in fields else "?" for key in error["loc"]
            )
            items.append(f"{path or 'корень'} ({error['type']})")
        raise QwenResponseError("Нарушение схемы: " + ", ".join(items), data) from None


class QwenContextExceeded(ValueError):
    """The source unit cannot fit in the configured context."""


def _wire_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _wire_schema(node):
    """Strip generated title annotations without touching property names or constraints."""
    if not isinstance(node, dict):
        return node
    result = {}
    for key, value in node.items():
        if key == "title":
            continue
        if key in {"properties", "$defs", "patternProperties"}:
            value = {name: _wire_schema(schema) for name, schema in value.items()}
        elif key in {"items", "additionalProperties", "not"}:
            value = _wire_schema(value)
        elif key in {"anyOf", "allOf", "oneOf", "prefixItems"}:
            value = [_wire_schema(x) for x in value]
        result[key] = value
    return result


class QwenClient:
    def __init__(self, settings: QwenSettings, *, transport=None, telemetry=None):
        self.settings = settings
        self.telemetry = telemetry
        self.transport = transport
        self.slots = BoundedSemaphore(settings.parallel_requests)
        self.review_cache = ReviewCache(
            settings.review_cache_entries, settings.review_cache_ttl_seconds
        )

    def _post(self, client, path, data, cancelled=None):
        if cancelled:
            cancelled()
        if self.telemetry:
            self.telemetry({"path": path})
        limit = 4 * 1024 * 1024
        with client.stream("POST", path, json=data) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                if cancelled:
                    cancelled()
                if len(body) + len(chunk) > limit:
                    raise QwenInvalidOutput("Qwen response exceeds the size limit")
                body.extend(chunk)
        if cancelled:
            cancelled()
        return json.loads(body)

    def complete_review(
        self, instruction, source, response_type, *, reserve, telemetry, cancelled=None
    ):
        return self.complete(
            instruction,
            source,
            response_type,
            retries=self.settings.review_retries,
            reserve=reserve,
            telemetry=telemetry,
            cancelled=cancelled,
        )

    def complete(
        self,
        instruction,
        source,
        response_type,
        *,
        retries=None,
        reserve=None,
        telemetry=None,
        cancelled=None,
    ):
        settings = self.settings
        retries = settings.retries if retries is None else retries

        def emit(event):
            if self.telemetry:
                self.telemetry(event)
            if telemetry:
                telemetry(event)
            if observer := _run_telemetry.get():
                observer(event)

        if not settings.url:
            raise QwenUnavailable("Qwen endpoint is not configured")
        schema = _wire_schema(response_type.model_json_schema())
        if settings.json_mode != "schema":
            instruction += "\nСхема JSON: " + _wire_json(schema)
        messages = [
            {"role": "system", "content": instruction},
            {"role": "user", "content": _wire_json(source) + "\n/no_think"},
        ]
        template = {"messages": messages, "chat_template_kwargs": {"enable_thinking": False}}
        payload = {
            **template,
            "model": settings.model,
            "max_tokens": settings.max_tokens,
            "temperature": settings.temperature,
            "stream": False,
            "cache_prompt": False,
        }
        if settings.json_mode == "schema":
            payload["response_format"] = {"type": "json_schema", "schema": schema}
        elif settings.json_mode == "object":
            payload["response_format"] = {"type": "json_object"}
        if not self.slots.acquire(timeout=settings.connect_timeout_seconds):
            raise QwenUnavailable("Qwen request capacity exhausted")
        try:
            with httpx.Client(
                base_url=settings.url,
                timeout=httpx.Timeout(
                    settings.timeout_seconds, connect=settings.connect_timeout_seconds
                ),
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:

                def post(path, data):
                    if cancelled is None:
                        return self._post(client, path, data)
                    return self._post(client, path, data, cancelled=cancelled)

                preflight_done = False
                prompt = None
                generating = False
                for attempt in range(retries + 1):
                    try:
                        if cancelled:
                            cancelled()
                        generating = False
                        if not preflight_done:
                            preflight_started = perf_counter()
                            if prompt is None:
                                prompt = post("/apply-template", template)["prompt"]
                                if not isinstance(prompt, str) or not prompt:
                                    raise QwenInvalidOutput(
                                        "Qwen chat template did not return a prompt"
                                    )
                            tokens = post("/tokenize", {"content": prompt, "add_special": True})[
                                "tokens"
                            ]
                            if (
                                not isinstance(tokens, list)
                                or not tokens
                                or any(type(t) is not int for t in tokens)
                            ):
                                raise QwenInvalidOutput("Qwen tokenizer did not return token IDs")
                            emit({"preflight_tokens": len(tokens)})
                            if len(tokens) + settings.max_tokens > settings.context_tokens:
                                raise QwenContextExceeded("Record exceeds the Qwen context budget")
                            emit({"preflight_seconds": perf_counter() - preflight_started})
                            preflight_done = True
                        if cancelled:
                            cancelled()
                        if reserve:
                            reserve()
                        generating = True
                        started = perf_counter()
                        emit({"generation_calls": 1})
                        try:
                            response = post("/v1/chat/completions", payload)
                        finally:
                            emit({"generation_seconds": perf_counter() - started})
                        if self.telemetry or telemetry or _run_telemetry.get():
                            served = response.get("model") if isinstance(response, dict) else None
                            if (
                                isinstance(served, str)
                                and 0 < len(served) <= 256
                                and served.isprintable()
                            ):
                                emit({"served_model": served})
                            usage = response.get("usage") if isinstance(response, dict) else None
                            usage = usage if isinstance(usage, dict) else {}
                            emit(
                                {
                                    "prompt_tokens": usage.get("prompt_tokens"),
                                    "completion_tokens": usage.get("completion_tokens"),
                                }
                            )
                        choice = response["choices"][0]
                        if choice["finish_reason"] == "length":
                            raise QwenGenerationLimit(
                                f"Ответ оборван лимитом генерации ({settings.max_tokens} токенов)"
                            )
                        if choice["finish_reason"] != "stop":
                            raise QwenInvalidOutput("Qwen response did not finish normally")
                        return _generated_response(choice["message"]["content"], response_type)
                    except httpx.HTTPStatusError as exc:
                        status = exc.response.status_code
                        if generating and status in {408, 504}:
                            raise QwenUnavailable(
                                "Qwen generation status uncertain; retry the job"
                            ) from None
                        if status not in {408, 429} and status < 500:
                            raise QwenInvalidOutput("Qwen rejected the request") from None
                    except httpx.RequestError as exc:
                        # After a read/write disconnect generation may still be running.
                        # Do not submit a second copy automatically in that case.
                        if generating and not isinstance(
                            exc, (httpx.ConnectError, httpx.ConnectTimeout)
                        ):
                            raise QwenUnavailable(
                                "Qwen generation interrupted; retry the job"
                            ) from None
                    except (QwenContextExceeded, QwenInvalidOutput):
                        raise
                    except (ValueError, KeyError, IndexError, TypeError):
                        raise QwenInvalidOutput(
                            "Qwen returned invalid JSON or response schema"
                        ) from None
                    if attempt == retries:
                        raise QwenUnavailable("Qwen server is unavailable")
                    for _ in range(5 * 2**attempt):
                        if cancelled:
                            cancelled()
                        sleep(0.05)
        finally:
            self.slots.release()


_clients_lock = Lock()


@lru_cache(maxsize=8)
def _qwen_client(settings: QwenSettings) -> QwenClient:
    return QwenClient(settings)


def qwen_client(settings: QwenSettings) -> QwenClient:
    with _clients_lock:
        return _qwen_client(settings)

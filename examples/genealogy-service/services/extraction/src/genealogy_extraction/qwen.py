"""Bounded local OpenAI-compatible client with optional server capabilities."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import perf_counter, sleep
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from genealogy_extraction.raw_responses import ResponseCapture
from genealogy_extraction.review_runtime import ReviewCache

_capture_stage = ContextVar("capture_stage", default=None)
_run_telemetry = ContextVar("qwen_run_telemetry", default=None)


@contextmanager
def observe_qwen_run(observer):
    token = _run_telemetry.set(observer)
    try:
        yield
    finally:
        _run_telemetry.reset(token)


class ModelProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str | None = None
    model: str = Field(default="qwen3-8b", min_length=1, max_length=128)
    context_tokens: int = Field(default=4096, ge=512, le=2_000_000)
    max_tokens: int = Field(default=1536, ge=64)
    temperature: float = Field(default=0, ge=0, le=2)
    timeout_seconds: float = Field(default=60, gt=0, le=300)
    connect_timeout_seconds: float = Field(default=3, gt=0, le=30)
    protocol: Literal["llama_cpp", "openai"] = "llama_cpp"
    json_mode: Literal["schema", "object", "off"] = "schema"
    tokenizer: Literal["auto", "local", "estimate", "vllm"] = "auto"
    tokenizer_path: Path | None = None
    discover_context: bool = False
    output_token_parameter: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    disable_qwen_thinking: bool | None = None
    prompt_suffix: str = Field(default="", max_length=2000)

    @field_validator("tokenizer_path", "disable_qwen_thinking", mode="before")
    @classmethod
    def empty_override(cls, value):
        return None if value == "" else value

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
        if self.tokenizer == "local" and self.tokenizer_path is None:
            raise ValueError("A local tokenizer requires tokenizer_path")
        return self


class SemanticPool(BaseModel):
    """Explicit opt-in. Workers must share the same coordination store."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    endpoints: tuple[ModelProfile, ...] = Field(min_length=1)
    database: Path | None = None
    redis_env: str | None = Field(default=None, pattern="^[A-Za-z_][A-Za-z_0-9]*$")
    max_calls: int = Field(default=34, ge=1, le=4096)
    window_max_chars: int | None = Field(default=None, ge=128, le=24000, strict=True)
    max_tokens: int = Field(default=500000, ge=1)
    deadline_seconds: float = Field(default=170, gt=0, le=86400)
    retries: int = Field(default=1, ge=0, le=3)
    cooldown_seconds: float = Field(default=2, gt=0, le=300)
    metadata_ttl_seconds: float = Field(default=0, ge=0, le=60)
    max_job_calls: int = Field(default=4096, ge=1)
    max_job_tokens: int = Field(default=32000000, ge=1)
    max_cycles: int = Field(default=512, ge=1)
    max_stalled_cycles: int = Field(default=5, ge=1)
    max_backoff_seconds: float = Field(default=120, gt=0)
    unit_seconds: float = Field(default=600, gt=0)
    checkpoint_ttl: int = Field(default=3600, ge=0, le=86400)

    @model_validator(mode="after")
    def validate_pool(self):
        if (self.database is None) == (self.redis_env is None):
            raise ValueError("Choose one shared SQLite file or Redis environment variable")
        if self.database and not self.database.is_absolute():
            raise ValueError("Use an absolute coordination database path")
        urls = {str(httpx.URL(e.url)).rstrip("/") for e in self.endpoints if e.url}
        if len(urls) != len(self.endpoints):
            raise ValueError("Each endpoint needs a distinct HTTP origin")
        return self


class QwenSettings(ModelProfile):
    semantic_version: Literal["3.3.6", "3.3.8", "4.0", "4.1", "4.2", "4.3"] = Field(
        default="3.3.8", exclude=True
    )
    _semantic_pinned: bool = PrivateAttr(default=False)
    semantic_pool: SemanticPool | None = None

    retries: int = Field(default=1, ge=0, le=3)
    review_max_calls: int = Field(default=8, ge=0, le=100)
    review_retries: int = Field(default=0, ge=0, le=1)
    review_repair_attempts: int = Field(default=0, ge=0, le=1)
    review_cache_entries: int = Field(default=128, ge=0, le=1024)
    review_cache_ttl_seconds: float = Field(default=900, gt=0, le=86400)
    parallel_requests: int = Field(default=1, ge=1, le=8)
    reviewer: ModelProfile | None = None
    staged_prose: bool = False
    normalize_inflected_names: bool = False
    raw_response_directory: Path | None = None
    raw_response_ttl_seconds: int = Field(default=3600, ge=1, le=86400)

    @field_validator("raw_response_directory", "reviewer", "semantic_pool", mode="before")
    @classmethod
    def optional_setting(cls, value):
        if value == "":
            return None
        return value

    @field_validator("reviewer", "semantic_pool", mode="before")
    @classmethod
    def reviewer_json(cls, value):
        return json.loads(value) if isinstance(value, str) and value else value

    def for_semantic_job(self, version, *, pinned):
        settings = self.model_copy(update={"semantic_version": version})
        settings._semantic_pinned = pinned
        return settings

    def reviewer_settings(self):
        if self.reviewer is None:
            return self
        values = self.model_dump(exclude={"reviewer"})
        # A separate model must not inherit another tokenizer or its prompt overrides.
        values.update(self.reviewer.model_dump(exclude={"url"}))
        if self.reviewer.url is not None:
            values["url"] = self.reviewer.url
        return QwenSettings.model_validate(values)


class QwenUnavailable(ConnectionError):
    """Temporary network, capacity or server failure."""


class GenerationUncertain(QwenUnavailable):
    """The server may still own a running generation."""


class QwenInvalidOutput(ValueError):
    """The server rejected the request or returned unusable data."""


class QwenResponseError(QwenInvalidOutput):
    """Malformed generated content, eligible for a record-local repair."""

    def __init__(self, message, payload=None):
        super().__init__(message)
        self.payload = payload


class QwenGenerationLimit(QwenResponseError):
    """The server reported a truncated completion."""


class QwenJSONError(QwenResponseError):
    """Malformed or ambiguous JSON in generated content."""


class QwenSchemaError(QwenResponseError):
    """Parsed JSON does not conform to the response schema."""

    def __init__(self, message, payload=None, *, violations=()):
        super().__init__(message, payload)
        self.violations = violations


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise QwenJSONError("Повторяющиеся ключи JSON")
        result[key] = value
    return result


def _reject_constant(_value):
    raise QwenJSONError("JSON содержит недопустимое числовое значение")


def _generated_response(content, response_type, emit):
    started = perf_counter()
    try:
        data = json.loads(
            content, object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    except (ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, QwenResponseError):
            raise
        raise QwenJSONError("Ответ не является полным корректным JSON") from None
    finally:
        emit({"parse_seconds": perf_counter() - started})
    started = perf_counter()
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
            "schema_version",
            "people",
            "parents",
            "marriages",
            "surname_changes",
        }
        items = []
        violations = []
        for error in exc.errors(include_input=False, include_context=False, include_url=False)[:4]:
            path = ".".join(
                str(key) if isinstance(key, int) or key in fields else "?" for key in error["loc"]
            )
            items.append(f"{path or 'корень'} ({error['type']})")
            violations.append({"path": path or "$", "code": error["type"]})
        raise QwenSchemaError(
            "Нарушение схемы: " + ", ".join(items), data, violations=violations
        ) from None
    finally:
        emit({"validation_seconds": perf_counter() - started})


class QwenContextExceeded(ValueError):
    """The source unit cannot fit in the configured context."""


def _wire_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _wire_schema(node, *, strict=False):
    """Strip generated title annotations without touching property names or constraints."""
    if not isinstance(node, dict):
        return node
    result = {}
    for key, value in node.items():
        if key == "title" or (strict and key == "default"):
            continue
        if key in {"properties", "$defs", "patternProperties"}:
            value = {name: _wire_schema(schema, strict=strict) for name, schema in value.items()}
        elif key in {"items", "additionalProperties", "not"}:
            value = _wire_schema(value, strict=strict)
        elif key in {"anyOf", "allOf", "oneOf", "prefixItems"}:
            value = [_wire_schema(x, strict=strict) for x in value]
        result[key] = value
    if strict and "properties" in result:
        result["additionalProperties"] = False
        result["required"] = list(result["properties"])
    return result


@lru_cache(maxsize=4)
def _local_tokenizer(path):
    if not path.is_dir():
        raise QwenInvalidOutput("Local tokenizer directory does not exist")
    try:
        from transformers import AutoTokenizer

        return AutoTokenizer.from_pretrained(path, local_files_only=True, trust_remote_code=False)
    except (ImportError, OSError, ValueError) as exc:
        raise QwenInvalidOutput("Unable to load the configured local tokenizer") from exc


class QwenClient:
    compact = False
    metadata_cache = None
    prompt_cache = None
    drain_generation = False
    generation_trace = None

    def __init__(self, settings: QwenSettings, *, transport=None, telemetry=None):
        self.settings = settings
        self.telemetry = telemetry
        self.transport = transport
        self.capture = (
            ResponseCapture(settings.raw_response_directory, settings.raw_response_ttl_seconds)
            if settings.raw_response_directory is not None
            else None
        )
        self.reviewer = (
            QwenClient(settings.reviewer_settings(), transport=transport, telemetry=telemetry)
            if settings.reviewer is not None
            else self
        )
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
        drain = self.drain_generation and path == "/v1/chat/completions"
        trace = self.generation_trace if drain else None
        extensions = {"trace": trace} if trace else None
        if self.compact and not drain:
            extensions = dict(extensions or {}, timeout=self._preflight_timeout())
        with client.stream("POST", path, json=data, extensions=extensions) as response:
            if self.telemetry:
                self.telemetry({"http_status": response.status_code})
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                # The page can already have returned its checkpoint. Consume
                # the bounded non-streaming response in its worker before
                # releasing the fence, then discard it on cancellation.
                if cancelled and not drain:
                    cancelled()
                if len(body) + len(chunk) > limit:
                    if drain:
                        raise GenerationUncertain("Generation response exceeded read limit")
                    raise QwenInvalidOutput("Qwen response exceeds the size limit")
                body.extend(chunk)
        if self.telemetry and drain:
            self.telemetry({"response_complete": True})
        if path == "/v1/chat/completions" and self.capture and (capture := _capture_stage.get()):
            stage, capture_id = capture
            self.capture.save(body, stage, capture_id=capture_id)
        if cancelled:
            cancelled()
        try:
            return json.loads(body)
        except (ValueError, RecursionError):
            if path == "/v1/chat/completions":
                raise QwenJSONError("Некорректный JSON ответа API") from None
            raise

    def _preflight_timeout(self):
        # Metadata and tokenization must not inherit a minutes-long generation timeout.
        return httpx.Timeout(
            min(6, self.settings.timeout_seconds),
            connect=min(3, self.settings.connect_timeout_seconds),
        ).as_dict()

    def _context_limit(self, client):
        settings = self.settings
        if not settings.discover_context:
            return settings.context_tokens
        path = "/props" if settings.protocol == "llama_cpp" else "/v1/models"
        if self.metadata_cache is not None:
            cache, ttl = self.metadata_cache
            expires, limit = cache.get(settings.url, (0, 0))
            if perf_counter() < expires:
                if self.telemetry:
                    self.telemetry({"metadata_hits": 1})
                return limit
        if self.telemetry:
            self.telemetry({"metadata_path": path})
        extensions = {"timeout": self._preflight_timeout()} if self.compact else None
        with client.stream("GET", path, extensions=extensions) as response:
            if self.telemetry:
                self.telemetry({"http_status": response.status_code})
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > 1024 * 1024:
                    raise QwenInvalidOutput("Server metadata exceeds the size limit")
                body.extend(chunk)
        data = json.loads(body)
        if not isinstance(data, dict):
            raise QwenInvalidOutput("Invalid server metadata")
        if settings.protocol == "llama_cpp":
            info = data.get("default_generation_settings")
            limit = info.get("n_ctx") if isinstance(info, dict) else None
        else:
            models = [
                row
                for row in data["data"]
                if isinstance(row, dict) and row.get("id") == settings.model
            ]
            limit = models[0].get("max_model_len") if len(models) == 1 else None
        if type(limit) is not int or limit <= 0:
            raise QwenInvalidOutput("Server did not advertise context for the selected model")
        limit = min(limit, settings.context_tokens)
        if self.metadata_cache is not None:
            cache[settings.url] = perf_counter() + ttl, limit
        return limit

    def _count_prompt(self, post, template):
        if self.prompt_cache is None:
            return self._prompt_tokens(post, template)
        # One digest per endpoint in this page only. The client always performs
        # context admission even on a hit, and never caches estimated counts.
        cache, ttl, profile = self.prompt_cache
        key = sha256(profile + _wire_json(template).encode()).digest()
        if self.compact:
            # One request per physical endpoint under Admission. Cache digests only.
            cache = cache.setdefault(self.settings.url, {})
            entry = cache.get(key)
        else:
            entry = cache.get(self.settings.url)
        if entry and entry[0] == key and perf_counter() < entry[1]:
            if self.telemetry:
                self.telemetry({"tokenization_hits": 1})
            return entry[2]
        answer = self._prompt_tokens(post, template)
        if not answer[1]:
            if self.compact and len(cache) >= 32:
                cache.pop(next(iter(cache)))
            cache[key if self.compact else self.settings.url] = (key, perf_counter() + ttl, answer)
        return answer

    def _prompt_tokens(self, post, template):
        settings = self.settings
        if settings.tokenizer == "vllm":
            response = post(
                "/tokenize",
                {
                    "model": settings.model,
                    **template,
                    "add_generation_prompt": True,
                },
            )
            count, limit = response["count"], response["max_model_len"]
            if type(count) is not int or count < 1 or type(limit) is not int or limit < 1:
                raise QwenInvalidOutput("Server tokenizer returned invalid limits")
            return count, False, limit
        if settings.tokenizer == "local":
            tokenizer = _local_tokenizer(settings.tokenizer_path)
            try:
                template_kwargs = template.get("chat_template_kwargs", {})
                ids = tokenizer.apply_chat_template(
                    template["messages"],
                    tokenize=True,
                    add_generation_prompt=True,
                    return_dict=False,
                    **template_kwargs,
                )
            except (TypeError, ValueError) as exc:
                raise QwenInvalidOutput(
                    "Configured tokenizer has no compatible chat template"
                ) from exc
        elif settings.protocol == "llama_cpp" and (settings.tokenizer == "auto" or self.compact):
            prompt = post("/apply-template", template)["prompt"]
            if not isinstance(prompt, str) or not prompt:
                raise QwenInvalidOutput("Qwen chat template did not return a prompt")
            # Explicit estimate mode for byte-level BPE. Count the *rendered*
            # template, including framing. Near the limit always ask the server.
            if self.compact and settings.tokenizer == "estimate":
                bound = len(prompt.encode("utf-8")) + 64
                if bound + settings.max_tokens <= settings.context_tokens // 2:
                    return bound, True, settings.context_tokens
            ids = post("/tokenize", {"content": prompt, "add_special": True})["tokens"]
        else:
            # Generic OpenAI endpoints do not expose the tokenizer or the server template.
            # Budget one token per UTF-8 byte plus message framing, and label the estimate.
            size = sum(len(message["content"].encode("utf-8")) for message in template["messages"])
            return size + 64, True, settings.context_tokens
        if not isinstance(ids, list) or not ids or any(type(token) is not int for token in ids):
            raise QwenInvalidOutput("Tokenizer did not return token IDs")
        limit = settings.context_tokens
        if settings.tokenizer == "local":
            local_limit = getattr(tokenizer, "model_max_length", None)
            if type(local_limit) is int and local_limit > 0:
                limit = min(limit, local_limit)
        return len(ids), False, limit

    def complete_review(
        self,
        instruction,
        source,
        response_type,
        *,
        reserve,
        telemetry,
        cancelled=None,
        max_output_tokens=None,
    ):
        return self.reviewer.complete(
            instruction,
            source,
            response_type,
            retries=self.settings.review_retries if max_output_tokens is None else 0,
            max_output_tokens=max_output_tokens,
            capture_request=max_output_tokens is not None,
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
        wire_messages=None,
        max_output_tokens=None,
        capture_request=False,
    ):
        settings = self.settings
        output_tokens = min(settings.max_tokens, max_output_tokens or settings.max_tokens)
        json_mode = (
            "object"
            if wire_messages is not None and settings.json_mode != "off"
            else settings.json_mode
        )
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
        openai = settings.protocol == "openai"
        no_think = settings.disable_qwen_thinking
        if no_think is None:
            no_think = not openai and (
                wire_messages is not None or "qwen" in settings.model.casefold()
            )
        schema = None
        if wire_messages is None:
            schema = _wire_schema(
                response_type.model_json_schema(),
                strict=(openai or self.compact) and json_mode == "schema",
            )
            if self.compact:
                no_think = settings.disable_qwen_thinking is not False and not openai
            if settings.prompt_suffix:
                instruction += "\n" + settings.prompt_suffix
            if json_mode != "schema":
                instruction += "\nСхема JSON: " + _wire_json(schema)
            messages = [
                {"role": "system", "content": instruction},
                {
                    "role": "user",
                    "content": _wire_json(source) + ("\n/no_think" if no_think else ""),
                },
            ]
        else:
            messages = wire_messages
            if settings.prompt_suffix:
                messages = [
                    *messages[:-1],
                    {
                        **messages[-1],
                        "content": messages[-1]["content"] + "\n" + settings.prompt_suffix,
                    },
                ]
        template = {"messages": messages}
        if no_think:
            template["chat_template_kwargs"] = {"enable_thinking": False}
        payload = {
            **template,
            "model": settings.model,
            settings.output_token_parameter: output_tokens,
            "temperature": settings.temperature,
            "stream": False,
        }
        if not openai:
            payload["cache_prompt"] = False
        if json_mode == "schema":
            payload["response_format"] = (
                {
                    "type": "json_schema",
                    "json_schema": {
                        "name": response_type.__name__,
                        "strict": True,
                        "schema": schema,
                    },
                }
                if openai
                else {"type": "json_schema", "schema": schema}
            )
        elif json_mode == "object":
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
                generating = False
                for attempt in range(retries + 1):
                    try:
                        if cancelled:
                            cancelled()
                        generating = False
                        if not preflight_done:
                            preflight_started = perf_counter()
                            context_limit = self._context_limit(client)
                            token_start = perf_counter()
                            try:
                                count, estimated, tokenizer_limit = self._count_prompt(
                                    post, template
                                )
                            finally:
                                if self.compact:
                                    emit({"tokenization_seconds": perf_counter() - token_start})
                            context_limit = min(context_limit, tokenizer_limit)
                            emit(
                                {
                                    "preflight_tokens": count,
                                    "preflight_estimated": estimated,
                                    "context_limit": context_limit,
                                }
                            )
                            if (
                                self.compact
                                and count + output_tokens > context_limit
                                and context_limit - count >= 128
                            ):
                                output_tokens = context_limit - count
                                payload[settings.output_token_parameter] = output_tokens
                            if count + output_tokens > context_limit:
                                raise QwenContextExceeded(
                                    "Record exceeds the configured context budget"
                                )
                            emit({"preflight_seconds": perf_counter() - preflight_started})
                            preflight_done = True
                        if cancelled:
                            cancelled()
                        if reserve:
                            reserve()
                        generating = True
                        started = perf_counter()
                        emit(
                            {
                                "generation_calls": 1,
                                "token_reservation": count + output_tokens,
                            }
                        )
                        stage = (
                            "review"
                            if reserve
                            else {
                                "Entities": "entities",
                                "EntityBatch": "batch",
                                "AnchoredFacts": "facts",
                                "ExtractedRecord": "extract",
                                "BatchResult": "batch",
                                "SemanticResponse": "semantic",
                                "SemanticWireResponse": "semantic",
                                "SemanticV4Reply": "semantic",
                                "SemanticRecoveryResponse": "semantic",
                                "SemanticRelationRepair": "semantic",
                            }.get(response_type.__name__)
                        )
                        capture = (stage, uuid4().hex) if self.capture and stage else None
                        token = _capture_stage.set(capture)
                        try:
                            if capture and (stage == "semantic" or capture_request):
                                self.capture.save(
                                    _wire_json(payload).encode(),
                                    stage,
                                    kind="request",
                                    capture_id=capture[1],
                                )
                            response = post("/v1/chat/completions", payload)
                        finally:
                            _capture_stage.reset(token)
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
                        try:
                            choice = response["choices"][0]
                            reason = choice["finish_reason"]
                            if reason == "length":
                                raise QwenGenerationLimit(
                                    f"Ответ оборван лимитом генерации ({output_tokens} токенов)",
                                    choice["message"].get("content")
                                    if self.compact and not choice["message"].get("refusal")
                                    else None,
                                )
                            if reason != "stop":
                                raise QwenInvalidOutput("Model response did not finish normally")
                            message = choice["message"]
                            if message.get("refusal"):
                                raise QwenInvalidOutput("Model refused the requested completion")
                            content = message["content"]
                        except (KeyError, IndexError, TypeError, AttributeError):
                            raise QwenResponseError("Некорректный формат ответа API") from None
                        return _generated_response(content, response_type, emit)
                    except httpx.HTTPStatusError as exc:
                        if self.telemetry:
                            self.telemetry({"transport_error": type(exc).__name__})
                        status = exc.response.status_code
                        if generating and (
                            status in {408, 504} or (status == 502 and retries == 0)
                        ):
                            raise GenerationUncertain(
                                "Qwen generation status uncertain; retry the job"
                            ) from None
                        if status not in {408, 429} and status < 500:
                            raise QwenInvalidOutput("Qwen rejected the request") from None
                    except httpx.RequestError as exc:
                        if self.telemetry:
                            self.telemetry({"transport_error": type(exc).__name__})
                        # After a read/write disconnect generation may still be running.
                        # Do not submit a second copy automatically in that case.
                        if generating and not isinstance(
                            exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
                        ):
                            raise GenerationUncertain(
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

"""Bounded read-only HTTPX transport, owned by one serializing MediaWikiClient."""

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from .config import OpenListClientConfig
from .contracts import OpenListAdapterError
from .models import OpenListError

LOGGER = logging.getLogger(__name__)


def failure(code, message, **details):
    return OpenListAdapterError(OpenListError(code=code, message=message, **details))


def invalid(message="MediaWiki returned an invalid response"):
    return failure("invalid_response", message)


def retry_after(value: str | None, now: datetime) -> float | None:
    if not value or len(value) > 128:
        return None
    value = value.strip()
    try:
        if value.isascii() and value.isdigit():
            result = float(value)
        else:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            result = max(0, (date - now).total_seconds())
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


class ReadTransport:
    def __init__(
        self,
        config: OpenListClientConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        utcnow: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.config = config
        self.sleep, self.monotonic, self.utcnow = sleep, monotonic, utcnow
        self.next_request_at = 0.0
        self.use_maxlag = False
        self.client = httpx.AsyncClient(
            transport=transport,
            timeout=config.request_timeout_seconds,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": config.user_agent, "Accept": "application/json"},
        )

    async def request(self, operation: str, params: dict) -> dict:
        # No public arbitrary method/URL: the endpoint is fixed for this client.
        if params.get("action") not in {"query", "paraminfo"}:
            raise failure("unsupported_query", "Only MediaWiki query and paraminfo are permitted")
        params = {"format": "json", **params}
        if self.use_maxlag and self.config.maxlag is not None:
            params["maxlag"] = self.config.maxlag
        for attempt in range(self.config.max_retries + 1):
            delay = max(0, self.next_request_at - self.monotonic())
            if delay:
                await self.sleep(delay)
            self.next_request_at = self.monotonic() + 1 / self.config.requests_per_second
            try:
                return await self._once(params)
            except httpx.DecodingError:
                raise invalid("MediaWiki returned invalid encoded content") from None
            except httpx.TimeoutException:
                error = OpenListError(
                    code="timeout", message="MediaWiki request timed out", retryable=True
                )
            except httpx.TransportError:
                error = OpenListError(
                    code="unavailable", message="MediaWiki transport failed", retryable=True
                )
            except OpenListAdapterError as exc:
                error = exc.error
            if not error.retryable:
                raise OpenListAdapterError(error) from None
            pause = max(
                error.retry_after_seconds or 0,
                self.config.retry_base_seconds * 2**attempt,
                5 if error.code == "maxlag" else 0,
            )
            # Persist server cooldown even on exhaustion/cancellation or a later call.
            self.next_request_at = max(self.next_request_at, self.monotonic() + pause)
            LOGGER.info(
                "MediaWiki operation=%s attempt=%d code=%s", operation, attempt + 1, error.code
            )
            if attempt == self.config.max_retries or pause > self.config.max_retry_delay_seconds:
                raise OpenListAdapterError(error) from None
        raise AssertionError("Unreachable retry state")

    async def _once(self, params: dict) -> dict:
        async with self.client.stream("GET", str(self.config.api_url), params=params) as response:
            status = response.status_code
            delay = retry_after(response.headers.get("Retry-After"), self.utcnow())
            if status in {401, 403} or 300 <= status < 400:
                raise failure(
                    "forbidden", "MediaWiki access denied or redirected", http_status=status
                )
            if status == 429 or status in {500, 502, 503, 504}:
                raise failure(
                    "rate_limited" if status == 429 else "unavailable",
                    "MediaWiki is temporarily unavailable",
                    retryable=True,
                    http_status=status,
                    retry_after_seconds=delay,
                )
            if status != 200:
                raise failure("api_error", "MediaWiki HTTP request failed", http_status=status)
            media_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if media_type != "application/json":
                raise invalid("Expected a JSON MediaWiki response")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > self.config.max_response_bytes:
                    raise invalid("MediaWiki response exceeds the configured byte budget")
                body.extend(chunk)
            try:
                data = json.loads(body)
            except (ValueError, UnicodeError, RecursionError):
                raise invalid("MediaWiki returned malformed JSON") from None
            if not isinstance(data, dict):
                raise invalid()
            if "error" in data:
                error = data["error"]
                if not isinstance(error, dict) or not isinstance(error.get("code"), str):
                    raise invalid()
                upstream = error["code"]
                if not upstream or len(upstream) > 512:
                    raise invalid()
                code, retryable = "api_error", False
                if upstream == "maxlag":
                    code, retryable = "maxlag", True
                elif upstream == "ratelimited":
                    code, retryable = "rate_limited", True
                elif upstream.startswith("internal_api_error_"):
                    code, retryable = "unavailable", True
                elif upstream in {"search-text-disabled", "search-title-disabled"}:
                    raise failure(
                        "unsupported_query",
                        "Standard MediaWiki search is disabled; use a known page ID or title",
                        http_status=status,
                        upstream_code=upstream,
                    )
                elif upstream in {"readapidenied", "permissiondenied", "blocked", "badaccess"}:
                    code = "forbidden"
                elif upstream in {
                    "unknown_action",
                    "unknown_module",
                    "badvalue",
                    "paramvalidator-badvalue",
                }:
                    code = "unsupported_query"
                elif upstream in {"missingtitle", "nosuchpageid", "invalidtitle"}:
                    code = "not_found"
                elif upstream in {"badrevids", "nosuchrevid"}:
                    code = "revision_unavailable"
                raise failure(
                    code,
                    "MediaWiki reported an API error",
                    retryable=retryable,
                    retry_after_seconds=delay if retryable else None,
                    http_status=status,
                    upstream_code=upstream,
                )
            if data.get("warnings"):
                # An ignored parameter could silently change query semantics.
                raise failure(
                    "unsupported_query", "MediaWiki reported unsupported parameters or modules"
                )
            return data

import logging
from time import perf_counter

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)


class RequestLoggingMiddleware:
    """Pure ASGI: preserve stream errors/statuses and streaming response cleanup."""

    def __init__(self, app: ASGIApp, error_handler):
        self.app, self.error_handler = app, error_handler

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started, status, response_started = perf_counter(), 500, False

        async def logged_send(message):
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                status, response_started = message["status"], True
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"x-content-type-options"
                ]
                headers.append((b"x-content-type-options", b"nosniff"))
                if scope["path"].startswith("/api/"):
                    headers = [
                        (k, v) for k, v in headers if k.lower() not in {b"cache-control", b"pragma"}
                    ]
                    headers.extend(
                        [(b"cache-control", b"private, no-store"), (b"pragma", b"no-cache")]
                    )
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, logged_send)
        except Exception as exc:
            if response_started:
                raise
            response = await self.error_handler(Request(scope, receive), exc)
            await response(scope, receive, logged_send)
        finally:
            logger.info(
                "%s %r status=%s duration_ms=%.1f",
                scope["method"],
                getattr(scope.get("route"), "path", "<unmatched>"),
                status,
                (perf_counter() - started) * 1000,
            )

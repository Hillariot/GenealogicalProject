from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from genealogy_api.service_errors import ServiceError


class UploadSizeLimitMiddleware:
    """Count actual ASGI bytes, including absent or untrustworthy Content-Length."""

    def __init__(self, app: ASGIApp, max_bytes: int):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        is_search = scope.get("path") in {"/api/v1/archive-search", "/api/v1/archive-search/words"}
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or not (is_search or scope["path"].startswith("/api/v1/documents"))
        ):
            return await self.app(scope, receive, send)
        max_bytes = 65_536 if is_search else self.max_bytes
        error = (
            "Search request exceeds 65536 bytes"
            if is_search
            else "Upload exceeds the configured request limit"
        )
        lengths = Headers(scope=scope).getlist("content-length")
        try:
            length = int(lengths[0]) if lengths else 0
            if len(lengths) > 1 or length < 0:
                raise ValueError()
        except ValueError:
            return await JSONResponse({"error": "Invalid Content-Length"}, status_code=400)(
                scope, receive, send
            )
        if length > max_bytes:
            return await JSONResponse({"error": error}, status_code=413)(scope, receive, send)
        consumed = 0

        async def limited_receive():
            nonlocal consumed
            message = await receive()
            if message["type"] == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > max_bytes:
                    raise ServiceError(413, error)
            return message

        if is_search:
            # Buffer only this small JSON endpoint before FastAPI parses the body.
            # This also preserves 413 for chunked bodies (parser exceptions become 400).
            body = bytearray()
            try:
                while True:
                    message = await limited_receive()
                    if message["type"] != "http.request":
                        return
                    body.extend(message.get("body", b""))
                    if not message.get("more_body", False):
                        break
            except ServiceError as exc:
                return await JSONResponse({"error": exc.message}, status_code=exc.status_code)(
                    scope, receive, send
                )
            delivered = False

            async def buffered_receive():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await receive()

            return await self.app(scope, buffered_receive, send)
        await self.app(scope, limited_receive, send)

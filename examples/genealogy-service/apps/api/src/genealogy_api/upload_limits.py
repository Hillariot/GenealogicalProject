from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from genealogy_api.service_errors import ServiceError


class UploadSizeLimitMiddleware:
    """Count actual ASGI bytes, including absent or untrustworthy Content-Length."""

    def __init__(self, app: ASGIApp, max_bytes: int):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or not scope["path"].startswith("/api/v1/documents")
        ):
            return await self.app(scope, receive, send)
        lengths = Headers(scope=scope).getlist("content-length")
        try:
            length = int(lengths[0]) if lengths else 0
            if len(lengths) > 1 or length < 0:
                raise ValueError()
        except ValueError:
            return await JSONResponse({"error": "Invalid Content-Length"}, status_code=400)(
                scope, receive, send
            )
        if length > self.max_bytes:
            return await JSONResponse(
                {"error": "Upload exceeds the configured request limit"}, status_code=413
            )(scope, receive, send)
        consumed = 0

        async def limited_receive():
            nonlocal consumed
            message = await receive()
            if message["type"] == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > self.max_bytes:
                    raise ServiceError(413, "Upload exceeds the configured request limit")
            return message

        await self.app(scope, limited_receive, send)

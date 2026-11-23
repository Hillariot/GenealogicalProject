"""Browser transport for existing opaque server sessions; no new session store."""

import hashlib
import hmac

from fastapi import HTTPException, Request, Response


def cookie_name(settings):
    return "__Host-istoki_session" if settings.auth_cookie_secure else "istoki_session_local"


def csrf_token(token_hash: str) -> str:
    return hmac.new(bytes.fromhex(token_hash), b"istoki-csrf-v1", hashlib.sha256).hexdigest()


def check_csrf(request: Request, token_hash: str):
    supplied = request.headers.get("x-csrf-token", "")
    if not hmac.compare_digest(supplied.encode(), csrf_token(token_hash).encode()):
        raise HTTPException(403, "CSRF validation failed")


def set_session_cookie(response: Response, token: str, expires, settings):
    response.set_cookie(
        cookie_name(settings),
        token,
        max_age=settings.auth_session_seconds,
        expires=expires,
        path="/",
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
    )


def clear_session_cookie(response: Response, settings):
    response.delete_cookie(
        cookie_name(settings),
        path="/",
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
    )

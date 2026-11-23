from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from genealogy_api.services.auth import AuthService, Principal, unauthorized
from genealogy_api.session_cookies import check_csrf, cookie_name

bearer = HTTPBearer(
    auto_error=False, description="Expiring opaque token from POST /api/v1/auth/login"
)


async def current_user(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)
) -> Principal:
    settings = request.app.state.settings
    cookie = request.cookies.get(cookie_name(settings))
    using_cookie = credentials is None
    token = cookie if using_cookie else credentials.credentials
    if not token or (credentials is not None and credentials.scheme.lower() != "bearer"):
        raise unauthorized()
    user = await AuthService(request.app.state.database, settings).authenticate(token)
    if using_cookie and request.method not in {"GET", "HEAD", "OPTIONS"}:
        check_csrf(request, user.token_hash)
    return user


async def researcher(user: Principal = Depends(current_user)) -> Principal:
    if user.role != "researcher":
        raise HTTPException(403, "Researcher role required")
    return user


async def document_access(request: Request, user: Principal = Depends(current_user)):
    # Shared authenticated catalog, not document-owner ACLs. Every current data route uses this gate.
    if request.method not in {"GET", "HEAD", "OPTIONS"} and user.role != "researcher":
        raise HTTPException(403, "Researcher role required")

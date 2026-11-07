from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from genealogy_api.services.auth import AuthService, Principal, unauthorized

bearer = HTTPBearer(
    auto_error=False, description="Expiring opaque token from POST /api/v1/auth/login"
)


async def current_user(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized()
    return await AuthService(request.app.state.database, request.app.state.settings).authenticate(
        credentials.credentials
    )


async def researcher(user: Principal = Depends(current_user)) -> Principal:
    if user.role != "researcher":
        raise HTTPException(403, "Researcher role required")
    return user


async def document_access(request: Request, user: Principal = Depends(current_user)):
    # Shared authenticated catalog, not document-owner ACLs. Every current data route uses this gate.
    if request.method not in {"GET", "HEAD", "OPTIONS"} and user.role != "researcher":
        raise HTTPException(403, "Researcher role required")

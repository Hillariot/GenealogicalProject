from fastapi import APIRouter, Depends, HTTPException, Request, Response

from genealogy_api.auth import current_user
from genealogy_api.schemas.auth import LoginRequest, SessionRead, TokenRead, UserRead
from genealogy_api.services.auth import AuthService, Principal, digest, unauthorized
from genealogy_api.session_cookies import (
    clear_session_cookie,
    cookie_name,
    csrf_token,
    set_session_cookie,
)

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])


@router.post("/login", response_model=TokenRead | SessionRead)
async def login(body: LoginRequest, request: Request, response: Response):
    """Создать сессию. По умолчанию возвращает Bearer-токен; заголовок X-Session-Mode: cookie включает браузерную сессию."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    settings = request.app.state.settings
    browser = request.headers.get("x-session-mode") == "cookie"
    # A custom header forces a cross-origin preflight. CORS deliberately does not
    # permit cookie credentials or X-Session-Mode, including for login CSRF.
    if browser and request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "CSRF validation failed")
    service = AuthService(request.app.state.database, settings)
    result = await service.login(
        body, request.client.host if request.client else "unknown", request.app.state.auth_slots
    )
    if not browser:
        return result  # Existing non-browser Bearer API remains supported.
    previous = request.cookies.get(cookie_name(settings))
    if previous:
        try:
            await service.logout(await service.authenticate(previous))
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
    set_session_cookie(response, result.access_token, result.expires_at, settings)
    return SessionRead(
        user=result.user,
        expires_at=result.expires_at,
        csrf_token=csrf_token(digest(result.access_token)),
    )


@router.get("/session", response_model=SessionRead)
async def session(request: Request):
    settings = request.app.state.settings
    token = request.cookies.get(cookie_name(settings))
    if not token:
        raise unauthorized()
    user = await AuthService(request.app.state.database, settings).authenticate(token)
    return SessionRead(
        user=UserRead(id=user.id, login=user.login, role=user.role),
        expires_at=user.expires_at,
        csrf_token=csrf_token(user.token_hash),
    )


@router.get("/me", response_model=UserRead)
async def me(user: Principal = Depends(current_user)):
    """Получить текущую учётную запись и роль по действующей сессии."""
    return UserRead(id=user.id, login=user.login, role=user.role)


@router.post("/logout", status_code=204)
async def logout(request: Request, user: Principal = Depends(current_user)):
    """Отозвать текущую сессию и удалить браузерную cookie."""
    await AuthService(request.app.state.database, request.app.state.settings).logout(user)
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    clear_session_cookie(response, request.app.state.settings)
    return response

from fastapi import APIRouter, Depends, Request, Response

from genealogy_api.auth import current_user
from genealogy_api.schemas.auth import LoginRequest, TokenRead, UserRead
from genealogy_api.services.auth import AuthService, Principal

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])


@router.post("/login", response_model=TokenRead)
async def login(body: LoginRequest, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return await AuthService(request.app.state.database, request.app.state.settings).login(
        body, request.client.host if request.client else "unknown", request.app.state.auth_slots
    )


@router.get("/me", response_model=UserRead)
async def me(user: Principal = Depends(current_user)):
    return UserRead(id=user.id, login=user.login, role=user.role)


@router.post("/logout", status_code=204)
async def logout(request: Request, user: Principal = Depends(current_user)):
    await AuthService(request.app.state.database, request.app.state.settings).logout(user)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})

"""Authenticated mention matching; all writes require the existing researcher principal."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from genealogy_api.auth import current_user, researcher
from genealogy_api.schemas.health import ErrorResponse
from genealogy_api.schemas.matches import DecisionRequest, MatchSearch, RefreshMatches
from genealogy_api.services.auth import Principal
from genealogy_api.services.matches import MatchingService

router = APIRouter(prefix="/api/v1", tags=["matching"])
# This POST is a read-only ranked query. The matching router retains the write gate.
search_router = APIRouter(prefix="/api/v1", tags=["matching"])


def service(request):
    return MatchingService(request.app.state.database, request.app.state.settings)


@router.post("/matches/index")
async def index(
    request: Request,
    after_page_id: str = Query("", max_length=200),
    limit: int = Query(50, ge=1, le=100),
    user: Principal = Depends(researcher),
):
    return await service(request).index(after_page_id, limit)


@search_router.post(
    "/matches/search",
    dependencies=[Depends(current_user)],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
)
async def search(body: MatchSearch, request: Request):
    return await service(request).search(body)


@router.get("/mentions")
async def mentions(
    request: Request,
    q: str = Query("", max_length=200),
    document_id: str | None = Query(None, max_length=200),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000000),
    surname: str = Query("", max_length=200),
    place: str = Query("", max_length=200),
    period_from: int | None = Query(None, ge=1, le=9999),
    period_to: int | None = Query(None, ge=1, le=9999),
    confirmed: bool | None = Query(None),
    group_by: Literal["none", "surname", "place", "period", "confirmed"] = Query("none"),
):
    return await service(request).mentions(
        q,
        document_id,
        limit,
        offset,
        surname=surname,
        place=place,
        period_from=period_from,
        period_to=period_to,
        confirmed=confirmed,
        group_by=group_by,
    )


@router.get("/mentions/{mention_id}")
async def mention(mention_id: str, request: Request):
    return await service(request).mention(mention_id)


@router.get("/mentions/{mention_id}/matches")
async def matches(
    mention_id: str,
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
):
    return await service(request).list_matches(mention_id, limit, offset)


@router.post("/mentions/{mention_id}/matches")
async def refresh(
    mention_id: str, body: RefreshMatches, request: Request, user: Principal = Depends(researcher)
):
    return await service(request).refresh(mention_id, body.min_score)


@router.post("/mentions/{mention_id}/matches/assessment")
async def assess(
    mention_id: str,
    request: Request,
    limit: int = Query(3, ge=1, le=5),
    min_score: float = Query(0, ge=0, le=100),
    user: Principal = Depends(researcher),
):
    return await service(request).assess(mention_id, limit, min_score)


@router.get("/matches/{match_id}")
async def detail(
    match_id: str,
    request: Request,
    history_limit: int = Query(50, ge=1, le=100),
    history_offset: int = Query(0, ge=0, le=10000),
):
    return await service(request).detail(match_id, history_limit, history_offset)


@router.get("/matches/{match_id}/revisions")
async def revisions(
    match_id: str,
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
):
    return await service(request).revisions(match_id, limit, offset)


@router.post("/matches/{match_id}/decision")
async def decision(
    match_id: str, body: DecisionRequest, request: Request, user: Principal = Depends(researcher)
):
    return await service(request).decide(match_id, body, user)

"""Existing authenticated catalog, read-only viewers and researcher mutations."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from genealogy_api.auth import researcher
from genealogy_api.schemas.relationships import (
    DecisionRead,
    GraphList,
    InferenceRead,
    InferRequest,
    ManualRelationRequest,
    RelationDecisionRequest,
    RelationHistory,
    RelationList,
    RelationRead,
)
from genealogy_api.services.auth import Principal
from genealogy_api.services.relationships import RelationshipService

router = APIRouter(prefix="/api/v1/relationships", tags=["relationships"])


def service(request):
    return RelationshipService(request.state.database, request.app.state.settings)


@router.get("", response_model=RelationList)
async def relationships(
    request: Request,
    participant_id: str | None = Query(None, max_length=200),
    type: Literal["parent", "adoptive_parent", "spouse", "sibling"] | None = None,
    status: Literal["proposed", "confirmed", "rejected"] | None = None,
    min_confidence: float = Query(0, ge=0, le=100),
    include_low_confidence: bool = False,
    include_stale: bool = False,
    include_rejected: bool = True,
    q: str = Query("", max_length=200),
    sort: Literal["id", "confidence_desc", "confidence_asc", "newest"] = "id",
    document_id: str | None = Query(None, max_length=200),
    source_id: str | None = Query(None, max_length=200),
    period_from: str | None = Query(None, pattern=r"^[0-9]{4}$"),
    period_to: str | None = Query(None, pattern=r"^[0-9]{4}$"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
):
    filters = dict(locals())
    filters.pop("request")
    return await service(request).list(filters)


@router.get("/graph/snapshot", response_model=GraphList)
async def graph_snapshot(
    request: Request,
    participant_id: str | None = Query(None, max_length=200),
    document_id: str | None = Query(None, max_length=200),
):
    """One bounded read using the catalogue's ACL, freshness and review rules."""
    return await service(request).list(
        {
            "participant_id": participant_id,
            "document_id": document_id,
            "include_low_confidence": True,
            "include_stale": True,
            "include_rejected": True,
            "offset": 0,
            "limit": 1000,
        }
    )


@router.post("/infer", response_model=InferenceRead)
async def infer(body: InferRequest, request: Request, user: Principal = Depends(researcher)):
    return await service(request).infer(body, user)


@router.post("/manual", status_code=201, response_model=RelationRead)
async def manual(
    body: ManualRelationRequest, request: Request, user: Principal = Depends(researcher)
):
    return await service(request).manual(body, user)


@router.get("/{relationship_id}", response_model=RelationRead)
async def detail(relationship_id: str, request: Request):
    return await service(request).detail(relationship_id)


@router.post("/{relationship_id}/decision", response_model=DecisionRead)
async def decision(
    relationship_id: str,
    body: RelationDecisionRequest,
    request: Request,
    user: Principal = Depends(researcher),
):
    return await service(request).decide(relationship_id, body, user)


@router.get("/{relationship_id}/history", response_model=RelationHistory)
async def history(
    relationship_id: str,
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
):
    return await service(request).history(relationship_id, limit, offset)

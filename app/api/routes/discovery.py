"""Stage 1 (Discovery) FastAPI endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db, get_search_provider, require_ops_token
from app.core.config import Settings
from app.db.models import BlockedDomain, Competitor, DiscoveryRun
from app.services.discovery.providers import (
    SearchProvider,
    SearchProviderError,
)
from app.services.discovery.service import (
    add_blocklist_entry,
    delete_blocklist_entry,
    get_run_detail,
    list_blocklist,
    list_competitors,
    list_runs,
    run_discovery,
    set_competitor_selected,
)

router = APIRouter(
    prefix="/api/v1/discovery",
    tags=["discovery"],
    dependencies=[Depends(require_ops_token)],
)

BlockCategory = Literal["review", "listicle", "social", "video", "other"]
SearchRegion = Literal["india", "global"]
CompetitorRegion = Literal["india", "global", "both"]


class SearchRequestIn(BaseModel):
    category: str = Field(min_length=1, max_length=120)
    region: SearchRegion
    append_saas: bool = True


class CompetitorSelectionIn(BaseModel):
    is_selected: bool


class BlocklistEntryIn(BaseModel):
    domain: str = Field(min_length=1, max_length=255)
    category: BlockCategory
    reason: str | None = Field(default=None, max_length=255)


class BlockedHitOut(BaseModel):
    url: str
    domain: str
    title: str
    matched_rule: str
    category: str
    reason: str | None = None


class DiscoveryRunOut(BaseModel):
    id: UUID
    provider: str
    category: str
    region: str
    query: str
    append_saas: bool
    status: str
    raw_result_count: int
    blocked_count: int
    duplicate_count: int
    candidate_count: int
    error_message: str | None = None
    created_at: datetime


class CompetitorOut(BaseModel):
    id: UUID
    domain: str
    display_name: str
    discovered_region: str
    category: str
    source_url: str
    source_title: str | None = None
    source_snippet: str | None = None
    relevance_score: float | None = None
    is_selected: bool
    selected_at: datetime | None = None
    is_multi_product_domain: bool
    multi_product_reason: str | None = None
    observed_urls: list[str]
    created_at: datetime
    updated_at: datetime


class DiscoveryCandidateOut(CompetitorOut):
    rank: int
    merged_urls: list[str]
    duplicate_count: int


class DiscoveryRunDetailOut(BaseModel):
    run: DiscoveryRunOut
    candidates: list[DiscoveryCandidateOut]
    blocked_hits: list[BlockedHitOut]


class BlockedDomainOut(BaseModel):
    id: UUID
    domain: str
    category: str
    reason: str | None = None
    created_at: datetime


def _serialize_run(row: DiscoveryRun) -> DiscoveryRunOut:
    return DiscoveryRunOut(
        id=row.id,
        provider=row.provider,
        category=row.category,
        region=row.region,
        query=row.query,
        append_saas=row.append_saas,
        status=row.status,
        raw_result_count=row.raw_result_count,
        blocked_count=row.blocked_count,
        duplicate_count=row.duplicate_count,
        candidate_count=row.candidate_count,
        error_message=row.error_message,
        created_at=row.created_at,
    )


def _serialize_competitor(row: Competitor) -> CompetitorOut:
    return CompetitorOut(
        id=row.id,
        domain=row.domain,
        display_name=row.display_name,
        discovered_region=row.discovered_region,
        category=row.category,
        source_url=row.source_url,
        source_title=row.source_title,
        source_snippet=row.source_snippet,
        relevance_score=row.relevance_score,
        is_selected=row.is_selected,
        selected_at=row.selected_at,
        is_multi_product_domain=row.is_multi_product_domain,
        multi_product_reason=row.multi_product_reason,
        observed_urls=list(row.observed_urls or []),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _serialize_candidate(item: dict[str, Any]) -> DiscoveryCandidateOut:
    comp: Competitor = item["competitor"]
    return DiscoveryCandidateOut(
        **_serialize_competitor(comp).model_dump(),
        rank=int(item["rank"]),
        merged_urls=list(item["merged_urls"]),
        duplicate_count=int(item["duplicate_count"]),
    )


def _serialize_blocklist(row: BlockedDomain) -> BlockedDomainOut:
    return BlockedDomainOut(
        id=row.id,
        domain=row.domain,
        category=row.category,
        reason=row.reason,
        created_at=row.created_at,
    )


@router.post("/search", response_model=DiscoveryRunDetailOut)
def search_competitors(
    payload: SearchRequestIn,
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_app_settings),  # noqa: B008
    provider: SearchProvider = Depends(get_search_provider),  # noqa: B008
) -> DiscoveryRunDetailOut:
    """Run a discovery search, filter locally against blocked_domains, and persist results."""
    try:
        run, candidates, blocked_hits = run_discovery(
            db,
            provider,
            category=payload.category,
            region=payload.region,
            append_saas=payload.append_saas,
            max_results=settings.tavily_max_results,
            top_n=10,
            secrets=settings.secret_values(),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None
    except SearchProviderError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from None

    return DiscoveryRunDetailOut(
        run=_serialize_run(run),
        candidates=[_serialize_candidate(item) for item in candidates],
        blocked_hits=[BlockedHitOut(**hit) for hit in blocked_hits],
    )


@router.get("/runs", response_model=list[DiscoveryRunOut])
def get_discovery_runs(
    limit: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),  # noqa: B008
) -> list[DiscoveryRunOut]:
    """Return recent discovery searches, newest first."""
    return [_serialize_run(row) for row in list_runs(db, limit=limit)]


@router.get("/runs/{run_id}", response_model=DiscoveryRunDetailOut)
def get_discovery_run(
    run_id: UUID,
    db: Session = Depends(get_db),  # noqa: B008
) -> DiscoveryRunDetailOut:
    """Return a saved discovery run with its ranked candidates, merged URLs, and blocked hits."""
    detail = get_run_detail(db, run_id)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Discovery run not found.",
        )
    run, candidates, blocked_hits = detail
    return DiscoveryRunDetailOut(
        run=_serialize_run(run),
        candidates=[_serialize_candidate(item) for item in candidates],
        blocked_hits=[BlockedHitOut(**hit) for hit in blocked_hits],
    )


@router.get("/competitors", response_model=list[CompetitorOut])
def get_competitors(
    selected_only: bool = False,
    region: CompetitorRegion | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),  # noqa: B008
) -> list[CompetitorOut]:
    """List discovered or selected competitors."""
    rows = list_competitors(db, selected_only=selected_only, region=region, limit=limit)
    return [_serialize_competitor(row) for row in rows]


@router.patch("/competitors/{competitor_id}", response_model=CompetitorOut)
def update_competitor_selection(
    competitor_id: UUID,
    payload: CompetitorSelectionIn,
    db: Session = Depends(get_db),  # noqa: B008
) -> CompetitorOut:
    """Persist selection state for a single competitor domain."""
    row = set_competitor_selected(db, competitor_id, is_selected=payload.is_selected)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Competitor not found.",
        )
    return _serialize_competitor(row)


@router.get("/blocklist", response_model=list[BlockedDomainOut])
def get_blocklist(
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BlockedDomainOut]:
    """Return all editable blocklist entries."""
    return [_serialize_blocklist(row) for row in list_blocklist(db)]


@router.post(
    "/blocklist",
    response_model=BlockedDomainOut,
    status_code=status.HTTP_201_CREATED,
)
def create_blocklist_entry(
    payload: BlocklistEntryIn,
    db: Session = Depends(get_db),  # noqa: B008
) -> BlockedDomainOut:
    """Normalize and add a domain to the editable blocklist."""
    try:
        entry = add_blocklist_entry(
            db,
            raw_domain=payload.domain,
            category=payload.category,
            reason=payload.reason,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None
    except FileExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None
    return _serialize_blocklist(entry)


@router.delete("/blocklist/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_blocklist_entry(
    entry_id: UUID,
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Remove an entry from the editable blocklist."""
    deleted = delete_blocklist_entry(db, entry_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Blocklist entry not found.",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)

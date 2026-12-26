"""Health status and Stage 0 Celery smoke-job endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db, require_ops_token
from app.core.config import Settings, redact_text
from app.db.models import WorkerPing
from app.services.health import build_health_report
from app.workers.tasks import ping_worker

router = APIRouter(prefix="/api/v1", tags=["ops"])


class WorkerPingOut(BaseModel):
    id: UUID
    celery_task_id: str | None = None
    status: str
    requested_at: datetime
    completed_at: datetime | None = None
    worker_hostname: str | None = None
    duration_ms: int | None = None
    error_message: str | None = None


class PingQueuedResponse(BaseModel):
    id: UUID
    celery_task_id: str | None = None
    status: str


def _serialize_ping(row: WorkerPing) -> WorkerPingOut:
    return WorkerPingOut(
        id=row.id,
        celery_task_id=row.celery_task_id,
        status=row.status,
        requested_at=row.requested_at,
        completed_at=row.completed_at,
        worker_hostname=row.worker_hostname,
        duration_ms=row.duration_ms,
        error_message=row.error_message,
    )


@router.get("/health")
def health_check(
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_app_settings),  # noqa: B008
) -> JSONResponse:
    """Open liveness/readiness endpoint; never exposes secrets or DSNs."""
    report = build_health_report(db, settings)
    http_status = (
        status.HTTP_200_OK
        if report["status"] == "ok"
        else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    return JSONResponse(status_code=http_status, content=report)


@router.post(
    "/ops/ping-worker",
    response_model=PingQueuedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_ops_token)],
)
def trigger_worker_ping(
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_app_settings),  # noqa: B008
) -> PingQueuedResponse:
    """Insert a queued ``worker_pings`` row and dispatch the Celery smoke task."""
    ping = WorkerPing(id=uuid4(), status="queued")
    db.add(ping)
    db.commit()
    db.refresh(ping)

    try:
        async_result = ping_worker.delay(str(ping.id))
        ping.celery_task_id = str(async_result.id)
        db.commit()
    except Exception as exc:
        safe_err = redact_text(exc.__class__.__name__, secrets=settings.secret_values())
        ping.status = "failed"
        ping.completed_at = datetime.now(UTC)
        ping.error_message = f"Failed to enqueue task ({safe_err})"
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Could not enqueue Celery task ({safe_err}).",
        ) from None

    return PingQueuedResponse(
        id=ping.id,
        celery_task_id=ping.celery_task_id,
        status=ping.status,
    )


@router.get(
    "/ops/ping-worker/{ping_id}",
    response_model=WorkerPingOut,
    dependencies=[Depends(require_ops_token)],
)
def get_worker_ping(
    ping_id: UUID,
    db: Session = Depends(get_db),  # noqa: B008
) -> WorkerPingOut:
    """Return durable execution status for a single ``worker_pings`` row."""
    row = db.get(WorkerPing, ping_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Worker ping not found.")
    return _serialize_ping(row)


@router.get(
    "/ops/ping-worker",
    response_model=list[WorkerPingOut],
    dependencies=[Depends(require_ops_token)],
)
def list_worker_pings(
    db: Session = Depends(get_db),  # noqa: B008
) -> list[WorkerPingOut]:
    """Return the 10 most recent ``worker_pings`` records."""
    rows: list[Any] = list(
        db.execute(select(WorkerPing).order_by(desc(WorkerPing.requested_at)).limit(10)).scalars()
    )
    return [_serialize_ping(row) for row in rows]

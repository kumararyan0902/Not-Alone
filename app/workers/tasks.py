"""Stage 0 Celery background tasks."""

from __future__ import annotations

import socket
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings, redact_text
from app.db.models import WorkerPing
from app.db.session import get_session_factory
from app.workers.celery_app import celery_app

_MAX_ERROR_LEN = 500


def execute_ping_job(
    ping_id: str,
    *,
    session_factory: sessionmaker[Session] | Callable[[], Session],
    task_id: str | None = None,
    hostname: str | None = None,
    secrets: tuple[str, ...] = (),
    work_fn: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Execute one ``worker_pings`` job and persist its terminal status safely."""
    parsed_id = UUID(ping_id)
    resolved_host = (hostname or socket.gethostname())[:255]
    started = time.monotonic()

    with session_factory() as session:
        ping = session.get(WorkerPing, parsed_id)
        if ping is None:
            raise LookupError(f"worker_pings row not found: {ping_id}")
        if task_id and not ping.celery_task_id:
            ping.celery_task_id = task_id
        ping.worker_hostname = resolved_host
        session.commit()

    try:
        if work_fn is not None:
            work_fn()
    except Exception as exc:
        duration_ms = max(0, int((time.monotonic() - started) * 1000))
        safe_err = redact_text(str(exc) or exc.__class__.__name__, secrets=secrets)[
            :_MAX_ERROR_LEN
        ]
        with session_factory() as session:
            ping = session.get(WorkerPing, parsed_id)
            if ping is not None:
                ping.status = "failed"
                ping.completed_at = datetime.now(UTC)
                ping.worker_hostname = resolved_host
                ping.duration_ms = duration_ms
                ping.error_message = safe_err
                session.commit()
        raise

    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    completed_at = datetime.now(UTC)
    with session_factory() as session:
        ping = session.get(WorkerPing, parsed_id)
        if ping is None:
            raise LookupError(f"worker_pings row disappeared: {ping_id}")
        ping.status = "succeeded"
        ping.completed_at = completed_at
        ping.worker_hostname = resolved_host
        ping.duration_ms = duration_ms
        ping.error_message = None
        session.commit()

    return {
        "ping_id": str(parsed_id),
        "celery_task_id": task_id,
        "status": "succeeded",
        "worker_hostname": resolved_host,
        "duration_ms": duration_ms,
        "completed_at": completed_at.isoformat(),
    }


@celery_app.task(bind=True, name="not_alone.ping_worker")
def ping_worker(self: Any, ping_id: str) -> dict[str, Any]:
    """Verify end-to-end Celery -> Redis -> PostgreSQL execution."""
    settings = get_settings()
    return execute_ping_job(
        ping_id,
        session_factory=get_session_factory(),
        task_id=getattr(self.request, "id", None),
        hostname=getattr(self.request, "hostname", None),
        secrets=settings.secret_values(),
    )


@celery_app.task(bind=True, name="not_alone.echo_check")
def echo_check(self: Any, payload: str) -> dict[str, str | None]:
    """Side-effect-free echo task used for isolated broker/worker verification."""
    return {
        "echo": payload,
        "task_id": getattr(self.request, "id", None),
        "hostname": getattr(self.request, "hostname", None) or socket.gethostname(),
    }

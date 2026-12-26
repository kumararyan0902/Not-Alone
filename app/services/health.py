"""Health checks for API, PostgreSQL + migrations, Redis, and Celery worker."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from redis import Redis
from sqlalchemy import desc, select, text
from sqlalchemy.orm import Session

from app.core.config import REPO_ROOT, Settings, redact_text
from app.db.models import WorkerPing
from app.workers.celery_app import celery_app as default_celery_app


def _expected_alembic_head() -> str | None:
    try:
        cfg = AlembicConfig(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        heads = ScriptDirectory.from_config(cfg).get_heads()
        return heads[0] if len(heads) == 1 else (",".join(sorted(heads)) if heads else None)
    except Exception:
        return None


def check_database(session: Session, *, secrets: tuple[str, ...] = ()) -> dict[str, Any]:
    """Run ``SELECT 1`` and compare ``alembic_version`` against expected head."""
    t0 = time.monotonic()
    expected_head = _expected_alembic_head()
    try:
        session.execute(text("SELECT 1")).scalar_one()
        current_rev: str | None = None
        try:
            current_rev = session.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            ).scalar_one_or_none()
        except Exception:
            session.rollback()
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        migration_current = bool(expected_head and current_rev == expected_head)
        return {
            "status": "ok" if migration_current else "error",
            "latency_ms": latency_ms,
            "detail": (
                f"revision={current_rev} (head)"
                if migration_current
                else f"revision={current_rev} expected={expected_head}"
            ),
            "migration_revision": current_rev,
            "migration_expected_head": expected_head,
            "migration_current": migration_current,
        }
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        safe = redact_text(exc.__class__.__name__, secrets=secrets)
        return {
            "status": "error",
            "latency_ms": latency_ms,
            "detail": f"database unreachable ({safe})",
            "migration_revision": None,
            "migration_expected_head": expected_head,
            "migration_current": False,
        }


def check_redis(settings: Settings) -> dict[str, Any]:
    """PING both Celery broker and result backend Redis logical databases."""
    t0 = time.monotonic()
    secrets = settings.secret_values()
    urls = [
        ("broker", settings.redis_url.get_secret_value()),
        ("backend", settings.celery_result_backend.get_secret_value()),
    ]
    try:
        for role, url in urls:
            client = Redis.from_url(url, socket_connect_timeout=2.0, socket_timeout=2.0)
            try:
                if not client.ping():
                    raise RuntimeError(f"Redis {role} PING returned falsy response")
            finally:
                client.close()
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        return {
            "status": "ok",
            "latency_ms": latency_ms,
            "detail": "broker and backend reachable",
        }
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        safe = redact_text(exc.__class__.__name__, secrets=secrets)
        return {
            "status": "error",
            "latency_ms": latency_ms,
            "detail": f"redis unreachable ({safe})",
        }


def check_worker(
    settings: Settings,
    *,
    celery_instance: Any = default_celery_app,
) -> dict[str, Any]:
    """Ping live Celery workers with a bounded timeout."""
    t0 = time.monotonic()
    secrets = settings.secret_values()
    try:
        replies = celery_instance.control.inspect(
            timeout=settings.worker_health_timeout_seconds
        ).ping()
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        if replies:
            workers = sorted(str(name) for name in replies.keys())
            return {
                "status": "ok",
                "latency_ms": latency_ms,
                "detail": f"{len(workers)} worker(s) online",
                "workers": workers,
            }
        return {
            "status": "error",
            "latency_ms": latency_ms,
            "detail": "no Celery workers responded",
            "workers": [],
        }
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        safe = redact_text(exc.__class__.__name__, secrets=secrets)
        return {
            "status": "error",
            "latency_ms": latency_ms,
            "detail": f"worker inspect failed ({safe})",
            "workers": [],
        }


def get_latest_worker_ping(session: Session) -> dict[str, Any] | None:
    """Return the latest ``worker_pings`` record, or ``None`` on empty/failed read."""
    try:
        row = session.execute(
            select(WorkerPing).order_by(desc(WorkerPing.requested_at)).limit(1)
        ).scalar_one_or_none()
    except Exception:
        return None
    if row is None:
        return None
    return {
        "id": str(row.id),
        "celery_task_id": row.celery_task_id,
        "status": row.status,
        "requested_at": row.requested_at.isoformat() if row.requested_at else None,
        "completed_at": row.completed_at.isoformat() if row.completed_at else None,
        "worker_hostname": row.worker_hostname,
        "duration_ms": row.duration_ms,
        "error_message": row.error_message,
    }


def build_health_report(
    session: Session,
    settings: Settings,
    *,
    db_checker: Callable[[Session], dict[str, Any]] | None = None,
    redis_checker: Callable[[Settings], dict[str, Any]] | None = None,
    worker_checker: Callable[[Settings], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble the complete secret-safe health snapshot across all Stage 0 components."""
    secrets = settings.secret_values()
    db_health = db_checker(session) if db_checker else check_database(session, secrets=secrets)
    redis_health = redis_checker(settings) if redis_checker else check_redis(settings)
    worker_health = worker_checker(settings) if worker_checker else check_worker(settings)
    latest_ping = get_latest_worker_ping(session) if db_health["status"] == "ok" else None

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    components = {
        "api": {
            "status": "ok",
            "latency_ms": 0.0,
            "detail": f"env={settings.app_env}, python={py_ver}",
        },
        "database": db_health,
        "redis": redis_health,
        "worker": worker_health,
    }
    all_ok = all(comp["status"] == "ok" for comp in components.values())
    return {
        "status": "ok" if all_ok else "degraded",
        "checked_at": datetime.now(UTC).isoformat(),
        "components": components,
        "latest_worker_ping": latest_ping,
    }

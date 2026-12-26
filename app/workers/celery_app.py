"""Celery application configuration backed by Redis."""

from __future__ import annotations

from celery import Celery

from app.core.config import get_settings


def create_celery_app(
    *,
    broker_url: str | None = None,
    result_backend: str | None = None,
    task_always_eager: bool | None = None,
) -> Celery:
    """Build a JSON-only Celery app configured from environment settings."""
    if broker_url is None or result_backend is None or task_always_eager is None:
        settings = get_settings()
        broker_url = broker_url or settings.redis_url.get_secret_value()
        result_backend = result_backend or settings.celery_result_backend.get_secret_value()
        if task_always_eager is None:
            task_always_eager = settings.celery_task_always_eager

    app = Celery(
        "not_alone",
        broker=broker_url,
        backend=result_backend,
        include=["app.workers.tasks"],
    )
    app.conf.update(
        task_always_eager=task_always_eager,
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        result_expires=3600,
        timezone="UTC",
        enable_utc=True,
        task_track_started=True,
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        broker_connection_retry_on_startup=True,
    )
    return app


celery_app = create_celery_app()

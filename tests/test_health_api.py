"""Tests for Stage 0 health and ops FastAPI endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.api.routes import health as health_routes
from app.core.config import load_settings
from app.db.models import WorkerPing
from app.main import create_app


class _FakeDB:
    def __init__(self, rows: dict[UUID, WorkerPing] | None = None) -> None:
        self.rows: dict[UUID, WorkerPing] = rows or {}

    def add(self, obj: WorkerPing) -> None:
        if obj.requested_at is None:
            obj.requested_at = datetime.now(UTC)
        self.rows[obj.id] = obj

    def commit(self) -> None:
        return None

    def refresh(self, obj: WorkerPing) -> None:
        if obj.requested_at is None:
            obj.requested_at = datetime.now(UTC)

    def get(self, model: type[Any], key: UUID) -> WorkerPing | None:
        return self.rows.get(key)

    def execute(self, stmt: Any) -> Any:
        ordered = sorted(self.rows.values(), key=lambda r: r.requested_at, reverse=True)
        return SimpleNamespace(scalars=lambda: ordered)


def _make_settings(monkeypatch: pytest.MonkeyPatch, *, token: str = "") -> Any:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:secret-db-pw@db.example:5432/postgres")
    monkeypatch.setenv("DIRECT_DATABASE_URL", "postgresql://u:secret-db-pw@db.example:5432/postgres")
    monkeypatch.setenv("REDIS_URL", "redis://:secret-redis-pw@127.0.0.1:6379/2")
    monkeypatch.setenv("CELERY_RESULT_BACKEND", "redis://:secret-redis-pw@127.0.0.1:6379/3")
    monkeypatch.setenv("API_ACCESS_TOKEN", token)
    return load_settings(env_file=None)


def test_health_returns_200_when_all_components_ok_and_leaks_no_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _make_settings(monkeypatch, token="super-secret-ops-token")
    app = create_app(settings=cfg)
    app.dependency_overrides[get_db] = lambda: _FakeDB()

    monkeypatch.setattr(
        health_routes,
        "build_health_report",
        lambda db, s: {
            "status": "ok",
            "checked_at": "2026-12-26T00:00:00+00:00",
            "components": {
                "api": {"status": "ok", "latency_ms": 0.0, "detail": "ok"},
                "database": {"status": "ok", "latency_ms": 1.2, "detail": "revision=0001"},
                "redis": {"status": "ok", "latency_ms": 0.4, "detail": "reachable"},
                "worker": {"status": "ok", "latency_ms": 5.0, "detail": "1 worker(s) online"},
            },
            "latest_worker_ping": None,
        },
    )

    client = TestClient(app)
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.text
    assert resp.json()["status"] == "ok"
    assert "secret-db-pw" not in body
    assert "secret-redis-pw" not in body
    assert "super-secret-ops-token" not in body


def test_health_returns_503_when_dependency_degraded(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_settings(monkeypatch)
    app = create_app(settings=cfg)
    app.dependency_overrides[get_db] = lambda: _FakeDB()

    monkeypatch.setattr(
        health_routes,
        "build_health_report",
        lambda db, s: {
            "status": "degraded",
            "checked_at": "2026-12-26T00:00:00+00:00",
            "components": {
                "api": {"status": "ok", "latency_ms": 0.0, "detail": "ok"},
                "database": {"status": "ok", "latency_ms": 1.0, "detail": "ok"},
                "redis": {"status": "error", "latency_ms": 2000.0, "detail": "redis unreachable"},
                "worker": {"status": "error", "latency_ms": 2000.0, "detail": "no workers"},
            },
            "latest_worker_ping": None,
        },
    )

    resp = TestClient(app).get("/api/v1/health")
    assert resp.status_code == 503
    assert resp.json()["status"] == "degraded"
    assert resp.json()["components"]["redis"]["status"] == "error"


def test_ops_endpoints_enforce_optional_token_and_validate_uuid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_db = _FakeDB()
    cfg = _make_settings(monkeypatch, token="ops-token-123")
    app = create_app(settings=cfg)
    app.dependency_overrides[get_db] = lambda: fake_db

    monkeypatch.setattr(
        health_routes.ping_worker,
        "delay",
        lambda ping_id: SimpleNamespace(id="celery-task-xyz"),
    )

    client = TestClient(app)

    # Missing/wrong token -> 401
    assert client.post("/api/v1/ops/ping-worker").status_code == 401
    assert (
        client.post("/api/v1/ops/ping-worker", headers={"X-API-Token": "wrong"}).status_code == 401
    )

    # Valid X-API-Token -> 202
    res = client.post("/api/v1/ops/ping-worker", headers={"X-API-Token": "ops-token-123"})
    assert res.status_code == 202
    payload = res.json()
    assert payload["status"] == "queued"
    assert payload["celery_task_id"] == "celery-task-xyz"

    # Bearer header also works
    get_res = client.get(
        f"/api/v1/ops/ping-worker/{payload['id']}",
        headers={"Authorization": "Bearer ops-token-123"},
    )
    assert get_res.status_code == 200
    assert get_res.json()["id"] == payload["id"]

    # Unknown UUID -> 404, malformed UUID -> 422
    assert (
        client.get(
            f"/api/v1/ops/ping-worker/{uuid4()}",
            headers={"X-API-Token": "ops-token-123"},
        ).status_code
        == 404
    )
    assert (
        client.get(
            "/api/v1/ops/ping-worker/not-a-uuid",
            headers={"X-API-Token": "ops-token-123"},
        ).status_code
        == 422
    )

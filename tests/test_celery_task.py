"""Unit and isolated live Redis/Celery tests for Stage 0 workers."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import REPO_ROOT
from app.db.models import WorkerPing
from app.workers.celery_app import create_celery_app
from app.workers.tasks import execute_ping_job


class _FakeSession:
    """Minimal session stub for offline unit testing of ``execute_ping_job``."""

    def __init__(self, store: dict[UUID, WorkerPing]) -> None:
        self._store = store
        self.commits = 0

    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def get(self, model: type[Any], key: UUID) -> WorkerPing | None:
        return self._store.get(key)

    def commit(self) -> None:
        self.commits += 1


def test_execute_ping_job_success_updates_row() -> None:
    ping = WorkerPing(id=uuid4(), status="queued")
    store = {ping.id: ping}

    result = execute_ping_job(
        str(ping.id),
        session_factory=lambda: _FakeSession(store),  # type: ignore[arg-type,return-value]
        task_id="task-abc",
        hostname="win-worker-1",
    )

    assert result["status"] == "succeeded"
    assert ping.status == "succeeded"
    assert ping.celery_task_id == "task-abc"
    assert ping.worker_hostname == "win-worker-1"
    assert ping.completed_at is not None
    assert ping.duration_ms is not None and ping.duration_ms >= 0
    assert ping.error_message is None


def test_execute_ping_job_failure_redacts_secrets() -> None:
    ping = WorkerPing(id=uuid4(), status="queued")
    store = {ping.id: ping}

    def _boom() -> None:
        raise RuntimeError(
            "Connect failed to postgresql://u:supersecret@db.example:5432/pg with tok-999"
        )

    with pytest.raises(RuntimeError, match="Connect failed"):
        execute_ping_job(
            str(ping.id),
            session_factory=lambda: _FakeSession(store),  # type: ignore[arg-type,return-value]
            task_id="task-fail",
            hostname="win-worker-1",
            secrets=("tok-999",),
            work_fn=_boom,
        )

    assert ping.status == "failed"
    assert ping.completed_at is not None
    assert ping.error_message is not None
    assert "supersecret" not in ping.error_message
    assert "tok-999" not in ping.error_message
    assert "***@db.example:5432/pg" in ping.error_message


def _start_test_worker(
    broker_url: str,
    backend_url: str,
    *,
    db_url: str | None = None,
    worker_name: str = "test_worker@%h",
) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env["REDIS_URL"] = broker_url
    env["CELERY_RESULT_BACKEND"] = backend_url
    env["CELERY_TASK_ALWAYS_EAGER"] = "false"
    env["PYTHONPATH"] = str(REPO_ROOT)
    if db_url is not None:
        env["DATABASE_URL"] = db_url
        env["DIRECT_DATABASE_URL"] = db_url

    pool = "solo" if sys.platform == "win32" else "prefork"
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "celery",
            "-A",
            "app.workers.celery_app:celery_app",
            "worker",
            f"--pool={pool}",
            "--concurrency=1",
            "--without-gossip",
            "--without-mingle",
            "--loglevel=info",
            "-n",
            worker_name,
        ],
        env=env,
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _wait_for_worker(app: Any, proc: subprocess.Popen[str], timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            raise RuntimeError(f"Test Celery worker exited early ({proc.returncode}):\n{out}")
        if app.control.inspect(timeout=1.0).ping():
            return
        time.sleep(0.4)
    raise TimeoutError("Test Celery worker did not answer ping in time.")


def _stop_worker(proc: subprocess.Popen[str]) -> None:
    proc.terminate()
    try:
        proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate(timeout=5)


@pytest.mark.integration
def test_celery_redis_echo_roundtrip_isolated(safe_test_redis_urls: tuple[str, str]) -> None:
    broker_url, backend_url = safe_test_redis_urls
    app = create_celery_app(
        broker_url=broker_url,
        result_backend=backend_url,
        task_always_eager=False,
    )
    proc = _start_test_worker(broker_url, backend_url, worker_name="echo_test@%h")
    try:
        _wait_for_worker(app, proc)
        res = app.send_task("not_alone.echo_check", args=("hello-stage0",))
        payload = res.get(timeout=15)
        assert payload["echo"] == "hello-stage0"
        assert payload["task_id"] == res.id
        assert payload["hostname"]
        res.forget()
    finally:
        _stop_worker(proc)


@pytest.mark.integration
@pytest.mark.destructive_db
def test_ping_worker_persists_to_test_postgres(
    safe_test_database_url: str,
    safe_test_redis_urls: tuple[str, str],
) -> None:
    from alembic.config import Config

    from alembic import command

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", safe_test_database_url.replace("%", "%%"))
    command.upgrade(cfg, "head")

    broker_url, backend_url = safe_test_redis_urls
    app = create_celery_app(
        broker_url=broker_url,
        result_backend=backend_url,
        task_always_eager=False,
    )
    engine = create_engine(safe_test_database_url, future=True)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    ping_id = uuid4()

    with Session(engine) as session:
        session.add(WorkerPing(id=ping_id, status="queued"))
        session.commit()

    proc = _start_test_worker(
        broker_url,
        backend_url,
        db_url=safe_test_database_url,
        worker_name="pg_test@%h",
    )
    try:
        _wait_for_worker(app, proc)
        res = app.send_task("not_alone.ping_worker", args=(str(ping_id),))
        task_out = res.get(timeout=15)
        assert task_out["status"] == "succeeded"

        with session_factory() as session:
            row = session.get(WorkerPing, ping_id)
            assert row is not None
            assert row.status == "succeeded"
            assert row.celery_task_id == res.id
            assert row.worker_hostname
            assert row.completed_at is not None
            assert row.duration_ms is not None and row.duration_ms >= 0
        res.forget()
    finally:
        _stop_worker(proc)
        engine.dispose()

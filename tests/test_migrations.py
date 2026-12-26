"""Migration tests: metadata/RLS static checks + CI-only PostgreSQL round-trip."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import REPO_ROOT
from app.db.models import WorkerPing


def _alembic_config(url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    # Escape "%" for ConfigParser interpolation in Alembic.
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def test_initial_migration_enables_rls_and_only_creates_stage0_table() -> None:
    migration_file = REPO_ROOT / "alembic" / "versions" / "0001_stage0_foundation.py"
    source = Path(migration_file).read_text(encoding="utf-8")
    assert '"worker_pings"' in source
    assert "ALTER TABLE worker_pings ENABLE ROW LEVEL SECURITY;" in source
    assert "competitors" not in source
    assert "snapshots" not in source


@pytest.mark.destructive_db
def test_migrations_upgrade_downgrade_upgrade_and_constraints(
    safe_test_database_url: str,
) -> None:
    cfg = _alembic_config(safe_test_database_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    engine = create_engine(safe_test_database_url, future=True)
    try:
        inspector = inspect(engine)
        assert "worker_pings" in inspector.get_table_names()

        cols = {c["name"] for c in inspector.get_columns("worker_pings")}
        assert cols == {
            "id",
            "celery_task_id",
            "status",
            "requested_at",
            "completed_at",
            "worker_hostname",
            "duration_ms",
            "error_message",
        }

        with engine.connect() as conn:
            rls_enabled = conn.execute(
                text(
                    "SELECT rowsecurity FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename = 'worker_pings'"
                )
            ).scalar_one()
            assert rls_enabled is True

        # Reject invalid status
        with Session(engine) as session:
            session.add(WorkerPing(id=uuid4(), status="bogus"))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # Reject negative duration_ms
        with Session(engine) as session:
            session.add(WorkerPing(id=uuid4(), status="succeeded", duration_ms=-1))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # Verify clean downgrade and re-upgrade
        command.downgrade(cfg, "base")
        assert "worker_pings" not in inspect(engine).get_table_names()
        command.upgrade(cfg, "head")
        assert "worker_pings" in inspect(engine).get_table_names()
    finally:
        engine.dispose()

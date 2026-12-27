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
from app.db.models import BlockedDomain, Competitor, DiscoveryRun, WorkerPing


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


def test_migration_0002_enables_rls_on_alembic_version() -> None:
    migration_file = REPO_ROOT / "alembic" / "versions" / "0002_rls_alembic_version.py"
    source = Path(migration_file).read_text(encoding="utf-8")
    assert 'revision: str = "0002_rls_alembic_version"' in source
    assert 'down_revision: str | Sequence[str] | None = "0001_stage0_foundation"' in source
    assert "ALTER TABLE alembic_version ENABLE ROW LEVEL SECURITY;" in source
    assert "ALTER TABLE alembic_version DISABLE ROW LEVEL SECURITY;" in source


def test_migration_0003_revokes_public_api_grants() -> None:
    migration_file = REPO_ROOT / "alembic" / "versions" / "0003_revoke_public_api_grants.py"
    source = Path(migration_file).read_text(encoding="utf-8")
    assert 'revision: str = "0003_revoke_public_api_grants"' in source
    assert 'down_revision: str | Sequence[str] | None = "0002_rls_alembic_version"' in source
    assert "ARRAY['anon', 'authenticated']" in source
    assert "SELECT 1 FROM pg_roles WHERE rolname = role_name" in source
    assert "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM %I" in source
    assert "ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public" in source
    assert "REVOKE ALL PRIVILEGES ON TABLES FROM %I" in source
    assert "current_user" in source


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
            rls_rows = dict(
                conn.execute(
                    text(
                        "SELECT tablename, rowsecurity FROM pg_tables "
                        "WHERE schemaname = 'public' "
                        "AND tablename IN ("
                        "'worker_pings', 'alembic_version', "
                        "'discovery_runs', 'competitors', 'blocked_domains'"
                        ")"
                    )
                ).fetchall()
            )
            assert rls_rows == {
                "worker_pings": True,
                "alembic_version": True,
                "discovery_runs": True,
                "competitors": True,
                "blocked_domains": True,
            }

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

        # Verify 0002 downgrade toggles RLS off on alembic_version only
        command.downgrade(cfg, "0001_stage0_foundation")
        with engine.connect() as conn:
            rls_after_0002_down = dict(
                conn.execute(
                    text(
                        "SELECT tablename, rowsecurity FROM pg_tables "
                        "WHERE schemaname = 'public' "
                        "AND tablename IN ('worker_pings', 'alembic_version')"
                    )
                ).fetchall()
            )
            assert rls_after_0002_down == {"worker_pings": True, "alembic_version": False}

        # Verify clean downgrade to base and re-upgrade to head
        command.downgrade(cfg, "base")
        assert "worker_pings" not in inspect(engine).get_table_names()
        command.upgrade(cfg, "head")
        assert "worker_pings" in inspect(engine).get_table_names()
        with engine.connect() as conn:
            rls_final = dict(
                conn.execute(
                    text(
                        "SELECT tablename, rowsecurity FROM pg_tables "
                        "WHERE schemaname = 'public' "
                        "AND tablename IN ('worker_pings', 'alembic_version')"
                    )
                ).fetchall()
            )
            assert rls_final == {"worker_pings": True, "alembic_version": True}
    finally:
        engine.dispose()


@pytest.mark.destructive_db
def test_migration_0003_revokes_grants_and_defaults_for_api_roles(
    safe_test_database_url: str,
) -> None:
    cfg = _alembic_config(safe_test_database_url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0002_rls_alembic_version")

    engine = create_engine(safe_test_database_url, future=True)
    roles = ("anon", "authenticated")
    privs = (
        "SELECT",
        "INSERT",
        "UPDATE",
        "DELETE",
        "TRUNCATE",
        "REFERENCES",
        "TRIGGER",
        "MAINTAIN",
    )
    try:
        with engine.begin() as conn:
            for role in roles:
                conn.execute(
                    text(
                        f"DO $$ BEGIN "
                        f"IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN "
                        f"CREATE ROLE {role} NOLOGIN; "
                        f"END IF; END $$;"
                    )
                )
            conn.execute(
                text("GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO anon, authenticated;")
            )
            conn.execute(
                text(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE CURRENT_USER IN SCHEMA public "
                    "GRANT ALL PRIVILEGES ON TABLES TO anon, authenticated;"
                )
            )
            before_count = conn.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.role_table_grants "
                    "WHERE table_schema = 'public' "
                    "AND grantee IN ('anon', 'authenticated') "
                    "AND table_name IN ('worker_pings', 'alembic_version')"
                )
            ).scalar_one()
            assert before_count > 0

        command.upgrade(cfg, "head")

        with engine.begin() as conn:
            after_rows = conn.execute(
                text(
                    "SELECT table_name, grantee, privilege_type "
                    "FROM information_schema.role_table_grants "
                    "WHERE table_schema = 'public' "
                    "AND grantee IN ('anon', 'authenticated')"
                )
            ).fetchall()
            assert after_rows == []

            for tbl in (
                "public.worker_pings",
                "public.alembic_version",
                "public.discovery_runs",
                "public.competitors",
                "public.blocked_domains",
            ):
                for role in roles:
                    for priv in privs:
                        allowed = conn.execute(
                            text("SELECT has_table_privilege(:role, :tbl, :priv)"),
                            {"role": role, "tbl": tbl, "priv": priv},
                        ).scalar_one()
                        assert allowed is False, f"{role} unexpectedly has {priv} on {tbl}"

            # Verify default privileges for new tables created by the migration role.
            conn.execute(
                text("CREATE TABLE public._ci_default_priv_check (id integer PRIMARY KEY);")
            )
            new_table_grants = conn.execute(
                text(
                    "SELECT grantee, privilege_type "
                    "FROM information_schema.role_table_grants "
                    "WHERE table_schema = 'public' "
                    "AND table_name = '_ci_default_priv_check' "
                    "AND grantee IN ('anon', 'authenticated')"
                )
            ).fetchall()
            assert new_table_grants == []

            for role in roles:
                for priv in privs:
                    allowed = conn.execute(
                        text("SELECT has_table_privilege(:role, :tbl, :priv)"),
                        {"role": role, "tbl": "public._ci_default_priv_check", "priv": priv},
                    ).scalar_one()
                    assert allowed is False, f"{role} inherited {priv} on new table"
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS public._ci_default_priv_check;"))
            for role in roles:
                exists = conn.execute(
                    text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :role)"),
                    {"role": role},
                ).scalar_one()
                if exists:
                    conn.execute(
                        text(
                            f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {role};"
                        )
                    )
                    conn.execute(
                        text(
                            "ALTER DEFAULT PRIVILEGES FOR ROLE CURRENT_USER IN SCHEMA public "
                            f"REVOKE ALL PRIVILEGES ON TABLES FROM {role};"
                        )
                    )
                    conn.execute(text(f"DROP ROLE {role};"))
        engine.dispose()


def test_migration_0004_enables_rls_and_unique_domains() -> None:
    migration_file = REPO_ROOT / "alembic" / "versions" / "0004_stage1_discovery.py"
    source = Path(migration_file).read_text(encoding="utf-8")
    assert 'revision: str = "0004_stage1_discovery"' in source
    assert 'down_revision: str | Sequence[str] | None = "0003_revoke_public_api_grants"' in source
    assert "ALTER TABLE discovery_runs ENABLE ROW LEVEL SECURITY;" in source
    assert "ALTER TABLE competitors ENABLE ROW LEVEL SECURITY;" in source
    assert "ALTER TABLE blocked_domains ENABLE ROW LEVEL SECURITY;" in source
    assert 'sa.UniqueConstraint("domain", name=op.f("uq_competitors_domain"))' in source
    assert 'sa.UniqueConstraint("domain", name=op.f("uq_blocked_domains_domain"))' in source
    assert "ON CONFLICT (domain) DO NOTHING" in source
    assert "ARRAY['anon', 'authenticated']" in source


@pytest.mark.destructive_db
def test_stage1_constraints_seed_and_selection_durability(
    safe_test_database_url: str,
) -> None:
    cfg = _alembic_config(safe_test_database_url)
    command.upgrade(cfg, "head")

    engine = create_engine(safe_test_database_url, future=True)
    selected_id = uuid4()
    try:
        with Session(engine) as session:
            seeded_count = session.execute(
                text("SELECT COUNT(*) FROM blocked_domains")
            ).scalar_one()
            assert seeded_count >= 40

            # Duplicate domain in blocked_domains rejected
            session.add(BlockedDomain(id=uuid4(), domain="g2.com", category="review"))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Uppercase / URL domain rejected by CHECK constraint
            session.add(BlockedDomain(id=uuid4(), domain="Example.com", category="other"))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Invalid blocklist category rejected
            session.add(BlockedDomain(id=uuid4(), domain="badcat.example", category="ads"))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Invalid discovery_runs region rejected
            session.add(
                DiscoveryRun(
                    id=uuid4(),
                    provider="fake",
                    category="CRM",
                    region="mars",
                    query="CRM",
                    status="succeeded",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Valid competitor selected and duplicate domain rejected
            session.add(
                Competitor(
                    id=selected_id,
                    domain="acme.co.in",
                    display_name="Acme India",
                    discovered_region="india",
                    category="GST billing software",
                    source_url="https://acme.co.in/",
                    is_selected=True,
                )
            )
            session.commit()

            session.add(
                Competitor(
                    id=uuid4(),
                    domain="acme.co.in",
                    display_name="Duplicate Acme",
                    discovered_region="global",
                    category="CRM",
                    source_url="https://www.acme.co.in/",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Uppercase competitor domain rejected
            session.add(
                Competitor(
                    id=uuid4(),
                    domain="UPPER.com",
                    display_name="Upper",
                    discovered_region="global",
                    category="CRM",
                    source_url="https://upper.com/",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()

    # Reopen brand-new engine to prove selection persists across restart.
    engine2 = create_engine(safe_test_database_url, future=True)
    try:
        with Session(engine2) as session:
            persisted = session.get(Competitor, selected_id)
            assert persisted is not None
            assert persisted.domain == "acme.co.in"
            assert persisted.is_selected is True
            session.delete(persisted)
            session.commit()
    finally:
        engine2.dispose()

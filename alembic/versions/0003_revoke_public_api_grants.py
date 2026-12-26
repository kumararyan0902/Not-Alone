"""Revoke public schema table privileges and defaults from anon/authenticated.

Revision ID: 0003_revoke_public_api_grants
Revises: 0002_rls_alembic_version
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003_revoke_public_api_grants"
down_revision: str | Sequence[str] | None = "0002_rls_alembic_version"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # RLS does not block TRUNCATE, REFERENCES, TRIGGER, or PG 17 MAINTAIN.
    # Revoke table grants and default grants created by current_user from Supabase
    # API roles. Skip safely when those roles do not exist (plain CI PostgreSQL).
    op.execute(
        """
        DO $$
        DECLARE
            role_name text;
        BEGIN
            FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
                    EXECUTE format(
                        'REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM %I',
                        role_name
                    );
                    EXECUTE format(
                        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
                        'REVOKE ALL PRIVILEGES ON TABLES FROM %I',
                        current_user,
                        role_name
                    );
                END IF;
            END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    # Security-hardening migration: intentionally do not restore privileges to
    # anon or authenticated on downgrade.
    pass

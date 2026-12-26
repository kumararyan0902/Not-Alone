"""Enable Row-Level Security on alembic_version.

Revision ID: 0002_rls_alembic_version
Revises: 0001_stage0_foundation
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002_rls_alembic_version"
down_revision: str | Sequence[str] | None = "0001_stage0_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Ensure Alembic's own version table is locked down via RLS on fresh/CI DBs too.
    # The backend DB owner role bypasses RLS (FORCE ROW LEVEL SECURITY is not set).
    op.execute("ALTER TABLE alembic_version ENABLE ROW LEVEL SECURITY;")


def downgrade() -> None:
    op.execute("ALTER TABLE alembic_version DISABLE ROW LEVEL SECURITY;")

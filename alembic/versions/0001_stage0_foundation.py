"""Stage 0 foundation: worker_pings table with RLS enabled.

Revision ID: 0001_stage0_foundation
Revises:
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001_stage0_foundation"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "worker_pings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("celery_task_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_hostname", sa.String(length=255), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'succeeded', 'failed')",
            name=op.f("ck_worker_pings_status"),
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name=op.f("ck_worker_pings_duration_ms_non_negative"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_worker_pings")),
    )
    op.create_index(
        "uq_worker_pings_celery_task_id",
        "worker_pings",
        ["celery_task_id"],
        unique=True,
        postgresql_where=sa.text("celery_task_id IS NOT NULL"),
    )
    op.create_index(
        "ix_worker_pings_requested_at",
        "worker_pings",
        [sa.text("requested_at DESC")],
        unique=False,
    )
    # Lock down Supabase PostgREST exposure; the backend DB owner role bypasses RLS.
    op.execute("ALTER TABLE worker_pings ENABLE ROW LEVEL SECURITY;")


def downgrade() -> None:
    op.drop_index("ix_worker_pings_requested_at", table_name="worker_pings")
    op.drop_index("uq_worker_pings_celery_task_id", table_name="worker_pings")
    op.drop_table("worker_pings")

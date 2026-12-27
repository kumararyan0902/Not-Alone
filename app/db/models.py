"""ORM models for Stage 0 (worker pings) and Stage 1 (discovery)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

WORKER_PING_STATUSES: tuple[str, ...] = ("queued", "succeeded", "failed")
DISCOVERY_REGIONS: tuple[str, ...] = ("india", "global")
COMPETITOR_REGIONS: tuple[str, ...] = ("india", "global", "both")
DISCOVERY_RUN_STATUSES: tuple[str, ...] = ("succeeded", "failed")
BLOCKLIST_CATEGORIES: tuple[str, ...] = ("review", "listicle", "social", "video", "other")

_DOMAIN_FORMAT_CHECK = (
    "domain = lower(domain) "
    "AND length(btrim(domain)) > 0 "
    "AND btrim(domain) = domain "
    "AND position(' ' IN domain) = 0 "
    "AND position('://' IN domain) = 0 "
    "AND position('.' IN domain) > 0"
)


class WorkerPing(Base):
    """Durable record of a Stage 0 Celery-through-Redis smoke job."""

    __tablename__ = "worker_pings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'succeeded', 'failed')",
            name="status",
        ),
        CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name="duration_ms_non_negative",
        ),
        Index(
            "uq_worker_pings_celery_task_id",
            "celery_task_id",
            unique=True,
            postgresql_where=text("celery_task_id IS NOT NULL"),
        ),
        Index(
            "ix_worker_pings_requested_at",
            text("requested_at DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    celery_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    worker_hostname: Mapped[str | None] = mapped_column(String(255), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class DiscoveryRun(Base):
    """Audit record of a Stage 1 category search, including merged URLs and blocked hits."""

    __tablename__ = "discovery_runs"
    __table_args__ = (
        CheckConstraint(
            "length(btrim(category)) > 0",
            name="category_non_empty",
        ),
        CheckConstraint(
            "region IN ('india', 'global')",
            name="region",
        ),
        CheckConstraint(
            "status IN ('succeeded', 'failed')",
            name="status",
        ),
        CheckConstraint(
            "raw_result_count >= 0 AND blocked_count >= 0 "
            "AND duplicate_count >= 0 AND candidate_count >= 0",
            name="counts_non_negative",
        ),
        Index(
            "ix_discovery_runs_created_at",
            text("created_at DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str] = mapped_column(String(120), nullable=False)
    region: Mapped[str] = mapped_column(String(16), nullable=False)
    query: Mapped[str] = mapped_column(String(300), nullable=False)
    append_saas: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    raw_result_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    blocked_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    duplicate_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    result_entries: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
        default=list,
    )
    blocked_hits: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
        default=list,
    )
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class Competitor(Base):
    """Deduplicated candidate or selected competitor keyed by registrable domain."""

    __tablename__ = "competitors"
    __table_args__ = (
        UniqueConstraint("domain"),
        CheckConstraint(_DOMAIN_FORMAT_CHECK, name="domain_normalized"),
        CheckConstraint(
            "discovered_region IN ('india', 'global', 'both')",
            name="discovered_region",
        ),
        CheckConstraint(
            "relevance_score IS NULL OR relevance_score >= 0",
            name="relevance_score_non_negative",
        ),
        Index(
            "ix_competitors_selected_updated",
            "is_selected",
            text("updated_at DESC"),
        ),
        Index(
            "ix_competitors_last_discovered_run_id",
            "last_discovered_run_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    domain: Mapped[str] = mapped_column(String(253), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    discovered_region: Mapped[str] = mapped_column(String(16), nullable=False)
    category: Mapped[str] = mapped_column(String(120), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    source_title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source_snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    relevance_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_selected: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    selected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_multi_product_domain: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"), default=False
    )
    multi_product_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    observed_urls: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
        default=list,
    )
    first_discovered_run_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("discovery_runs.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_discovered_run_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("discovery_runs.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class BlockedDomain(Base):
    """Editable local blocklist for review, listicle, social, video, and other sites."""

    __tablename__ = "blocked_domains"
    __table_args__ = (
        UniqueConstraint("domain"),
        CheckConstraint(_DOMAIN_FORMAT_CHECK, name="domain_normalized"),
        CheckConstraint(
            "category IN ('review', 'listicle', 'social', 'video', 'other')",
            name="category",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    domain: Mapped[str] = mapped_column(String(253), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

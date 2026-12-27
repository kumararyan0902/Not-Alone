"""Stage 1 discovery: discovery_runs, competitors, blocked_domains with RLS.

Revision ID: 0004_stage1_discovery
Revises: 0003_revoke_public_api_grants
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004_stage1_discovery"
down_revision: str | Sequence[str] | None = "0003_revoke_public_api_grants"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DOMAIN_FORMAT_CHECK = (
    "domain = lower(domain) "
    "AND length(btrim(domain)) > 0 "
    "AND btrim(domain) = domain "
    "AND position(' ' IN domain) = 0 "
    "AND position('://' IN domain) = 0 "
    "AND position('.' IN domain) > 0"
)

# Frozen starter blocklist so this migration remains self-contained and reproducible.
_SEED_BLOCKLIST: tuple[tuple[str, str, str], ...] = (
    # Review / directory sites
    ("g2.com", "review", "Software review directory"),
    ("capterra.com", "review", "Software review directory"),
    ("capterra.in", "review", "Software review directory (India)"),
    ("trustradius.com", "review", "Software review directory"),
    ("softwareadvice.com", "review", "Software review directory"),
    ("getapp.com", "review", "Software review directory"),
    ("softwaresuggest.com", "review", "India software review directory"),
    ("techjockey.com", "review", "India software marketplace"),
    ("saasworthy.com", "review", "Software review directory"),
    ("goodfirms.co", "review", "B2B review directory"),
    ("clutch.co", "review", "B2B review directory"),
    ("crozdesk.com", "review", "Software review directory"),
    ("peerspot.com", "review", "Enterprise software reviews"),
    ("gartner.com", "review", "Analyst and review directory"),
    ("sourceforge.net", "review", "Software directory and reviews"),
    ("slashdot.org", "review", "Software directory and news"),
    ("selecthub.com", "review", "Software comparison directory"),
    ("spotsaas.com", "review", "SaaS comparison directory"),
    ("trustpilot.com", "review", "General review site"),
    ("softwareworld.co", "review", "Software review directory"),
    ("alternativeto.net", "review", "Software alternatives directory"),
    ("producthunt.com", "review", "Product launch directory"),
    # Listicle / tech media sites
    ("forbes.com", "listicle", "Editorial listicles and media"),
    ("techradar.com", "listicle", "Tech reviews and listicles"),
    ("pcmag.com", "listicle", "Tech reviews and listicles"),
    ("zdnet.com", "listicle", "Tech news and listicles"),
    ("cnet.com", "listicle", "Tech reviews and listicles"),
    ("techcrunch.com", "listicle", "Tech news"),
    ("yourstory.com", "listicle", "India startup media"),
    ("inc42.com", "listicle", "India startup media"),
    ("indiatimes.com", "listicle", "News and listicles (incl. Economic Times)"),
    ("nerdwallet.com", "listicle", "Comparison listicles"),
    ("businessnewsdaily.com", "listicle", "Business comparison listicles"),
    ("usnews.com", "listicle", "Editorial rankings and listicles"),
    ("entrepreneur.com", "listicle", "Business media and listicles"),
    # Social / community / blogging platforms
    ("reddit.com", "social", "Community forum"),
    ("quora.com", "social", "Q&A community"),
    ("linkedin.com", "social", "Social network"),
    ("x.com", "social", "Social network"),
    ("twitter.com", "social", "Social network"),
    ("facebook.com", "social", "Social network"),
    ("instagram.com", "social", "Social network"),
    ("medium.com", "social", "Open blogging platform"),
    ("substack.com", "social", "Newsletter platform"),
    # Video platforms
    ("youtube.com", "video", "Video platform"),
    ("youtu.be", "video", "Video shortlink"),
    ("tiktok.com", "video", "Short-form video platform"),
    # Other reference sites
    ("wikipedia.org", "other", "General encyclopedia"),
)


def upgrade() -> None:
    op.create_table(
        "discovery_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("category", sa.String(length=120), nullable=False),
        sa.Column("region", sa.String(length=16), nullable=False),
        sa.Column("query", sa.String(length=300), nullable=False),
        sa.Column(
            "append_saas",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("raw_result_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("blocked_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("duplicate_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("candidate_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "result_entries",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "blocked_hits",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(btrim(category)) > 0",
            name=op.f("ck_discovery_runs_category_non_empty"),
        ),
        sa.CheckConstraint(
            "region IN ('india', 'global')",
            name=op.f("ck_discovery_runs_region"),
        ),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed')",
            name=op.f("ck_discovery_runs_status"),
        ),
        sa.CheckConstraint(
            "raw_result_count >= 0 AND blocked_count >= 0 "
            "AND duplicate_count >= 0 AND candidate_count >= 0",
            name=op.f("ck_discovery_runs_counts_non_negative"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_runs")),
    )
    op.create_index(
        "ix_discovery_runs_created_at",
        "discovery_runs",
        [sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "competitors",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("discovered_region", sa.String(length=16), nullable=False),
        sa.Column("category", sa.String(length=120), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("source_title", sa.String(length=500), nullable=True),
        sa.Column("source_snippet", sa.Text(), nullable=True),
        sa.Column("relevance_score", sa.Float(), nullable=True),
        sa.Column(
            "is_selected",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("selected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "is_multi_product_domain",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("multi_product_reason", sa.String(length=300), nullable=True),
        sa.Column(
            "observed_urls",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("first_discovered_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("last_discovered_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _DOMAIN_FORMAT_CHECK,
            name=op.f("ck_competitors_domain_normalized"),
        ),
        sa.CheckConstraint(
            "discovered_region IN ('india', 'global', 'both')",
            name=op.f("ck_competitors_discovered_region"),
        ),
        sa.CheckConstraint(
            "relevance_score IS NULL OR relevance_score >= 0",
            name=op.f("ck_competitors_relevance_score_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["first_discovered_run_id"],
            ["discovery_runs.id"],
            name=op.f("fk_competitors_first_discovered_run_id_discovery_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["last_discovered_run_id"],
            ["discovery_runs.id"],
            name=op.f("fk_competitors_last_discovered_run_id_discovery_runs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_competitors")),
        sa.UniqueConstraint("domain", name=op.f("uq_competitors_domain")),
    )
    op.create_index(
        "ix_competitors_selected_updated",
        "competitors",
        ["is_selected", sa.text("updated_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_competitors_last_discovered_run_id",
        "competitors",
        ["last_discovered_run_id"],
        unique=False,
    )

    op.create_table(
        "blocked_domains",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _DOMAIN_FORMAT_CHECK,
            name=op.f("ck_blocked_domains_domain_normalized"),
        ),
        sa.CheckConstraint(
            "category IN ('review', 'listicle', 'social', 'video', 'other')",
            name=op.f("ck_blocked_domains_category"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blocked_domains")),
        sa.UniqueConstraint("domain", name=op.f("uq_blocked_domains_domain")),
    )

    # Seed starter blocklist idempotently.
    bind = op.get_bind()
    insert_stmt = sa.text(
        "INSERT INTO blocked_domains (id, domain, category, reason) "
        "VALUES (:id, :domain, :category, :reason) "
        "ON CONFLICT (domain) DO NOTHING"
    )
    bind.execute(
        insert_stmt,
        [
            {"id": uuid4(), "domain": domain, "category": category, "reason": reason}
            for domain, category, reason in _SEED_BLOCKLIST
        ],
    )

    # Enable Row-Level Security on every new table (no permissive public policies).
    op.execute("ALTER TABLE discovery_runs ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE competitors ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE blocked_domains ENABLE ROW LEVEL SECURITY;")

    # Defense in depth alongside 0003_revoke_public_api_grants.
    op.execute(
        """
        DO $$
        DECLARE
            role_name text;
        BEGIN
            FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
                    EXECUTE format(
                        'REVOKE ALL PRIVILEGES ON TABLE public.discovery_runs, '
                        'public.competitors, public.blocked_domains FROM %I',
                        role_name
                    );
                END IF;
            END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    op.drop_index("ix_competitors_last_discovered_run_id", table_name="competitors")
    op.drop_index("ix_competitors_selected_updated", table_name="competitors")
    op.drop_table("competitors")
    op.drop_index("ix_discovery_runs_created_at", table_name="discovery_runs")
    op.drop_table("discovery_runs")
    op.drop_table("blocked_domains")
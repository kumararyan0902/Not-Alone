"""Alembic migration environment using DIRECT_DATABASE_URL (session pooler port 5432)."""

from __future__ import annotations

import sys
from logging.config import fileConfig
from urllib.parse import urlsplit

from sqlalchemy import engine_from_config, pool

from alembic import context
from app.core.config import db_connect_args, get_settings, normalize_db_url
from app.db import models as _models  # noqa: F401  (register ORM metadata)
from app.db.base import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _resolve_migration_url() -> str:
    """Use an explicit Alembic config URL override (CI tests) or DIRECT_DATABASE_URL."""
    override = (config.get_main_option("sqlalchemy.url") or "").strip()
    raw_url = override if override else get_settings().direct_database_url.get_secret_value()
    return normalize_db_url(raw_url)


def _block_supabase_downgrade(url: str) -> None:
    """Prevent accidental ``alembic downgrade`` execution against Supabase."""
    host = (urlsplit(url).hostname or "").lower()
    is_downgrade = any(arg.lower() == "downgrade" for arg in sys.argv[1:])
    if is_downgrade and "supabase" in host:
        raise RuntimeError(
            "Refusing to run 'alembic downgrade' against a Supabase database."
        )


def run_migrations_offline() -> None:
    url = _resolve_migration_url()
    _block_supabase_downgrade(url)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = _resolve_migration_url()
    _block_supabase_downgrade(url)
    section = config.get_section(config.config_ini_section, {})
    # Escape "%" for ConfigParser interpolation in Alembic internals.
    section["sqlalchemy.url"] = url
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=db_connect_args(url),
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

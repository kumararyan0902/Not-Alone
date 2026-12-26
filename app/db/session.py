"""Synchronous SQLAlchemy engine and session lifecycle helpers."""

from __future__ import annotations

from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import db_connect_args, get_settings, normalize_db_url


def build_engine(database_url: str) -> Engine:
    """Create a sync SQLAlchemy engine with ``pool_pre_ping`` and Supabase SSL defaults."""
    norm_url = normalize_db_url(database_url)
    return create_engine(
        norm_url,
        pool_pre_ping=True,
        connect_args=db_connect_args(norm_url),
        future=True,
    )


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Return the cached process-wide runtime SQLAlchemy engine."""
    settings = get_settings()
    return build_engine(settings.database_url.get_secret_value())


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """Return the cached ``sessionmaker`` bound to the runtime engine."""
    return sessionmaker(
        bind=get_engine(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def get_db() -> Generator[Session]:
    """Yield a transactional SQLAlchemy session and close it reliably."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()

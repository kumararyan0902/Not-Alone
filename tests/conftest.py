"""Shared pytest fixtures with strict database and Redis isolation guards."""

from __future__ import annotations

import os

import pytest
from dotenv import dotenv_values

from app.core.config import (
    DEFAULT_ENV_PATH,
    assert_safe_test_database_url,
    assert_safe_test_redis_urls,
)


def _env_value(key: str) -> str:
    if key in os.environ:
        return os.environ[key].strip()
    if DEFAULT_ENV_PATH.is_file():
        return str(dotenv_values(DEFAULT_ENV_PATH, encoding="utf-8-sig").get(key) or "").strip()
    return ""


def _destructive_tests_enabled() -> bool:
    return _env_value("ALLOW_DESTRUCTIVE_DB_TESTS").lower() in {"1", "true", "yes"}


@pytest.fixture(scope="session")
def safe_test_database_url() -> str:
    """Return a verified non-Supabase, non-dev ``TEST_DATABASE_URL`` or skip locally."""
    if not _destructive_tests_enabled():
        pytest.skip(
            "Destructive DB tests run only in GitHub CI (set ALLOW_DESTRUCTIVE_DB_TESTS=true)."
        )
    return assert_safe_test_database_url(
        _env_value("TEST_DATABASE_URL") or None,
        database_url=_env_value("DATABASE_URL"),
        direct_database_url=_env_value("DIRECT_DATABASE_URL"),
    )


@pytest.fixture(scope="session")
def safe_test_redis_urls() -> tuple[str, str]:
    """Return verified test Redis broker/backend URLs isolated from dev DBs."""
    test_broker = _env_value("TEST_REDIS_URL") or "redis://127.0.0.1:6379/2"
    test_backend = _env_value("TEST_CELERY_RESULT_BACKEND") or "redis://127.0.0.1:6379/3"
    dev_broker = _env_value("REDIS_URL") or "redis://127.0.0.1:6379/0"
    dev_backend = _env_value("CELERY_RESULT_BACKEND") or "redis://127.0.0.1:6379/1"
    assert_safe_test_redis_urls(
        test_broker_url=test_broker,
        test_backend_url=test_backend,
        dev_broker_url=dev_broker,
        dev_backend_url=dev_backend,
    )
    return (test_broker, test_backend)

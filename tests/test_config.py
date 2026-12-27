"""Unit tests for Stage 0 configuration, secret redaction, and isolation guards."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import (
    assert_safe_test_database_url,
    assert_safe_test_redis_urls,
    db_connect_args,
    load_settings,
    normalize_db_url,
    redact_text,
    redact_url,
)
from app.core.logging import RedactingFilter


def _base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "APP_ENV",
        "LOG_LEVEL",
        "DATABASE_URL",
        "DIRECT_DATABASE_URL",
        "TEST_DATABASE_URL",
        "ALLOW_DESTRUCTIVE_DB_TESTS",
        "REDIS_URL",
        "CELERY_RESULT_BACKEND",
        "TEST_REDIS_URL",
        "TEST_CELERY_RESULT_BACKEND",
        "API_ACCESS_TOKEN",
        "CORS_ALLOWED_ORIGINS",
        "WORKER_HEALTH_TIMEOUT_SECONDS",
        "TAVILY_API_KEY",
        "TAVILY_TIMEOUT_SECONDS",
        "TAVILY_MAX_RESULTS",
    ):
        monkeypatch.delenv(key, raising=False)


def test_env_precedence_and_blank_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _base_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "DATABASE_URL=postgresql://u:filepass@db.example:5432/appdb",
                "DIRECT_DATABASE_URL=postgresql://u:filepass@db.example:5432/appdb",
                "API_ACCESS_TOKEN=from-file-token",
                "LOG_LEVEL=DEBUG",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setenv("API_ACCESS_TOKEN", "")

    cfg = load_settings(env_file=env_file)
    assert cfg.log_level == "WARNING"
    assert cfg.api_access_token is None
    assert cfg.database_url.get_secret_value().startswith("postgresql+psycopg://")


def test_secrets_redacted_in_repr_and_safe_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    secret_pw = "super-secret-pw-98765"
    secret_tok = "tok-xyz-secret-value"
    monkeypatch.setenv("DATABASE_URL", f"postgresql://user:{secret_pw}@db.example:5432/postgres")
    monkeypatch.setenv(
        "DIRECT_DATABASE_URL", f"postgresql://user:{secret_pw}@db.example:5432/postgres"
    )
    monkeypatch.setenv("API_ACCESS_TOKEN", secret_tok)

    cfg = load_settings(env_file=None)
    assert secret_pw not in repr(cfg)
    assert secret_tok not in repr(cfg)
    safe = cfg.to_safe_dict()
    assert secret_pw not in str(safe)
    assert secret_tok not in str(safe)
    assert safe["api_access_token"] == "[REDACTED]"
    assert "***@db.example:5432/postgres" in safe["database_url"]


def test_production_requires_api_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.example:5432/postgres")
    monkeypatch.setenv("DIRECT_DATABASE_URL", "postgresql://u:p@db.example:5432/postgres")
    with pytest.raises(ValidationError, match="API_ACCESS_TOKEN is required"):
        load_settings(env_file=None)


def test_wildcard_cors_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.example:5432/postgres")
    monkeypatch.setenv("DIRECT_DATABASE_URL", "postgresql://u:p@db.example:5432/postgres")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "http://localhost:5173,*")
    with pytest.raises(ValidationError, match="wildcard"):
        load_settings(env_file=None)


def test_invalid_urls_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", "sqlite:///tmp/nope.db")
    monkeypatch.setenv("DIRECT_DATABASE_URL", "postgresql://u:p@db.example:5432/postgres")
    with pytest.raises(ValidationError, match="Unsupported database scheme"):
        load_settings(env_file=None)

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.example:5432/postgres")
    monkeypatch.setenv("REDIS_URL", "http://127.0.0.1:6379/0")
    with pytest.raises(ValidationError, match="Unsupported Redis scheme"):
        load_settings(env_file=None)


def test_normalize_db_url_and_supabase_sslmode() -> None:
    norm = normalize_db_url("postgres://u:p@aws-0-ap-south-1.pooler.supabase.com:5432/postgres")
    assert norm.startswith("postgresql+psycopg://")
    assert db_connect_args(norm) == {"sslmode": "require"}
    assert db_connect_args(norm + "?sslmode=verify-full") == {}
    assert db_connect_args("postgresql+psycopg://u:p@127.0.0.1:5432/test_db") == {}


def test_assert_safe_test_database_url_guards() -> None:
    dev = "postgresql://u:p@db.example:5432/dev_db"
    direct = "postgresql+psycopg://u:p@db.example:5432/direct_db"

    with pytest.raises(RuntimeError, match="not set"):
        assert_safe_test_database_url(None, database_url=dev, direct_database_url=direct)

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        assert_safe_test_database_url(
            "postgresql+psycopg://other:x@DB.EXAMPLE/dev_db",
            database_url=dev,
            direct_database_url=direct,
        )

    with pytest.raises(RuntimeError, match="DIRECT_DATABASE_URL"):
        assert_safe_test_database_url(
            "postgres://u:p@db.example:5432/direct_db",
            database_url=dev,
            direct_database_url=direct,
        )

    with pytest.raises(RuntimeError, match="Supabase"):
        assert_safe_test_database_url(
            "postgresql://u:p@aws-0-region.pooler.supabase.com:5432/postgres",
            database_url=dev,
            direct_database_url=direct,
        )

    ok = assert_safe_test_database_url(
        "postgresql://postgres:postgres@127.0.0.1:5432/not_alone_test",
        database_url=dev,
        direct_database_url=direct,
    )
    assert ok == "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/not_alone_test"


def test_assert_safe_test_redis_urls_guards() -> None:
    with pytest.raises(RuntimeError, match="overlaps"):
        assert_safe_test_redis_urls(
            test_broker_url="redis://127.0.0.1:6379/0",
            test_backend_url="redis://127.0.0.1:6379/3",
            dev_broker_url="redis://127.0.0.1:6379/0",
            dev_backend_url="redis://127.0.0.1:6379/1",
        )
    assert_safe_test_redis_urls(
        test_broker_url="redis://127.0.0.1:6379/2",
        test_backend_url="redis://127.0.0.1:6379/3",
        dev_broker_url="redis://127.0.0.1:6379/0",
        dev_backend_url="redis://127.0.0.1:6379/1",
    )


def test_redacting_filter_and_helpers() -> None:
    flt = RedactingFilter(secrets=("my-secret-token",))
    record = logging.LogRecord(
        name="not_alone.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Connecting to %s with token %s",
        args=("postgresql://alice:pw123@db.example:5432/pg", "my-secret-token"),
        exc_info=None,
    )
    assert flt.filter(record) is True
    msg = record.getMessage()
    assert "pw123" not in msg
    assert "my-secret-token" not in msg
    assert "***@db.example:5432/pg" in msg
    assert "[REDACTED]" in msg
    assert redact_url("redis://default:s3cr3t@127.0.0.1:6379/0") == "redis://***@127.0.0.1:6379/0"
    assert redact_text("err http://u:p@host:8080") == "err http://***@host:8080"


def test_tavily_key_redacted_and_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    tavily_secret = "tvly-test-key-secret-value"
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.example:5432/postgres")
    monkeypatch.setenv("DIRECT_DATABASE_URL", "postgresql://u:p@db.example:5432/postgres")
    monkeypatch.setenv("TAVILY_API_KEY", f"  {tavily_secret}  ")
    monkeypatch.setenv("TAVILY_TIMEOUT_SECONDS", "10.5")
    monkeypatch.setenv("TAVILY_MAX_RESULTS", "20")

    cfg = load_settings(env_file=None)
    assert cfg.tavily_api_key is not None
    assert tavily_secret not in repr(cfg)
    assert tavily_secret in cfg.secret_values()
    safe = cfg.to_safe_dict()
    assert safe["tavily_api_key"] == "[REDACTED]"
    assert tavily_secret not in str(safe)

    monkeypatch.setenv("TAVILY_API_KEY", "   ")
    assert load_settings(env_file=None).tavily_api_key is None

    monkeypatch.setenv("TAVILY_MAX_RESULTS", "25")
    with pytest.raises(ValidationError, match="TAVILY_MAX_RESULTS"):
        load_settings(env_file=None)

    monkeypatch.setenv("TAVILY_MAX_RESULTS", "20")
    monkeypatch.setenv("TAVILY_TIMEOUT_SECONDS", "0")
    with pytest.raises(ValidationError, match="Timeout settings"):
        load_settings(env_file=None)

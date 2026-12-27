"""Application settings, secret redaction, and test-isolation safety guards."""

from __future__ import annotations

import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit, urlunsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_ENV_PATH = REPO_ROOT / ".env"

_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/\s@]+)@")
_ALLOWED_DB_SCHEMES = frozenset({"postgres", "postgresql", "postgresql+psycopg"})
_ALLOWED_REDIS_SCHEMES = frozenset({"redis", "rediss"})


def redact_text(text: str, *, secrets: tuple[str, ...] = ()) -> str:
    """Scrub embedded URL credentials and known secret literals from free text."""
    scrubbed = _URL_USERINFO_RE.sub(r"\1***@", text)
    for secret in secrets:
        if secret:
            scrubbed = scrubbed.replace(secret, "[REDACTED]")
    return scrubbed


def redact_url(raw_url: str) -> str:
    """Return a URL string with any embedded username/password masked."""
    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        return "<invalid-url>"
    if not parsed.scheme or not parsed.hostname:
        return "<invalid-url>"
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    hostport = f"{host}:{port}" if port is not None else host
    netloc = (
        f"***@{hostport}"
        if (parsed.username or parsed.password or "@" in parsed.netloc)
        else hostport
    )
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))


def normalize_db_url(raw_url: str) -> str:
    """Ensure PostgreSQL URLs explicitly select the sync ``psycopg`` v3 driver."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("Database URL must not be empty.")
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid database URL: {redact_url(cleaned)}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_DB_SCHEMES:
        raise ValueError(
            f"Unsupported database scheme {scheme!r}; expected postgresql or postgresql+psycopg."
        )
    if not parsed.hostname:
        raise ValueError(f"Database URL is missing hostname: {redact_url(cleaned)}")

    target_scheme = "postgresql+psycopg"
    return urlunsplit((target_scheme, parsed.netloc, parsed.path, parsed.query, ""))


def db_connect_args(raw_url: str) -> dict[str, Any]:
    """Enforce SSL for Supabase hosts if ``sslmode`` is not already in the DSN query."""
    parsed = urlsplit(raw_url.strip())
    host = (parsed.hostname or "").lower()
    qs = parse_qs(parsed.query)
    if (host.endswith(".supabase.com") or host.endswith(".supabase.co")) and "sslmode" not in qs:
        return {"sslmode": "require"}
    return {}


def _db_identity(raw_url: str) -> tuple[str, int, str]:
    """Return normalized ``(host, port, database_name)`` for collision checks."""
    parsed = urlsplit(normalize_db_url(raw_url))
    host = (parsed.hostname or "").lower()
    port = parsed.port if parsed.port is not None else 5432
    db_name = parsed.path.strip("/") or "postgres"
    return (host, port, db_name)


def _redis_identity(raw_url: str) -> tuple[str, int, int]:
    """Return normalized ``(host, port, logical_db)`` for Redis collision checks."""
    parsed = urlsplit(raw_url.strip())
    host = (parsed.hostname or "").lower()
    port = parsed.port if parsed.port is not None else 6379
    raw_db = parsed.path.strip("/")
    db_num = int(raw_db) if raw_db else 0
    return (host, port, db_num)


def assert_safe_test_database_url(
    test_url: str | None,
    *,
    database_url: str,
    direct_database_url: str,
) -> str:
    """Abort if ``TEST_DATABASE_URL`` is unset, hits Supabase, or matches dev DB URLs."""
    if not test_url or not test_url.strip():
        raise RuntimeError(
            "TEST_DATABASE_URL is not set. Refusing to run destructive database tests."
        )
    norm_test = normalize_db_url(test_url)
    test_host, test_port, test_db = _db_identity(norm_test)

    if "supabase" in test_host:
        raise RuntimeError(
            f"Refusing to run destructive database tests against Supabase host {test_host!r}."
        )

    for label, other in (
        ("DATABASE_URL", database_url),
        ("DIRECT_DATABASE_URL", direct_database_url),
    ):
        if other and other.strip():
            other_id = _db_identity(other)
            if (test_host, test_port, test_db) == other_id:
                raise RuntimeError(
                    f"TEST_DATABASE_URL points to the same database as {label} "
                    f"({test_host}:{test_port}/{test_db}). Aborting."
                )

    return norm_test


def assert_safe_test_redis_urls(
    *,
    test_broker_url: str,
    test_backend_url: str,
    dev_broker_url: str,
    dev_backend_url: str,
) -> None:
    """Abort if test Redis broker/backend logical DBs overlap with development DBs."""
    test_broker_id = _redis_identity(test_broker_url)
    test_backend_id = _redis_identity(test_backend_url)
    dev_ids = {
        "REDIS_URL": _redis_identity(dev_broker_url),
        "CELERY_RESULT_BACKEND": _redis_identity(dev_backend_url),
    }

    for test_label, test_id in (
        ("TEST_REDIS_URL", test_broker_id),
        ("TEST_CELERY_RESULT_BACKEND", test_backend_id),
    ):
        for dev_label, dev_id in dev_ids.items():
            if test_id == dev_id:
                raise RuntimeError(
                    f"{test_label} overlaps with {dev_label} "
                    f"({test_id[0]}:{test_id[1]}/{test_id[2]}). Use separate Redis DBs."
                )


def _validate_redis_url(raw_url: str) -> str:
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("Redis URL must not be empty.")
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid Redis URL: {redact_url(cleaned)}") from exc
    if parsed.scheme.lower() not in _ALLOWED_REDIS_SCHEMES:
        raise ValueError(f"Unsupported Redis scheme: {parsed.scheme!r}")
    if not parsed.hostname:
        raise ValueError(f"Redis URL is missing hostname: {redact_url(cleaned)}")
    raw_db = parsed.path.strip("/")
    if raw_db and not raw_db.isdigit():
        raise ValueError(f"Redis logical DB must be a non-negative integer: {raw_db!r}")
    return cleaned


class Settings(BaseSettings):
    """Typed, secret-safe runtime settings loaded from ``os.environ`` and ``.env``."""

    model_config = SettingsConfigDict(
        env_file=DEFAULT_ENV_PATH,
        env_file_encoding="utf-8-sig",
        extra="ignore",
        populate_by_name=True,
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    database_url: SecretStr = Field(
        description="Runtime PostgreSQL DSN (session pooler port 5432)."
    )
    direct_database_url: SecretStr = Field(description="Alembic migration PostgreSQL DSN.")
    test_database_url: SecretStr | None = None
    allow_destructive_db_tests: bool = False

    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    celery_result_backend: SecretStr = SecretStr("redis://127.0.0.1:6379/1")
    celery_task_always_eager: bool = False

    test_redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/2")
    test_celery_result_backend: SecretStr = SecretStr("redis://127.0.0.1:6379/3")

    worker_health_timeout_seconds: float = 2.0
    api_access_token: SecretStr | None = None
    cors_allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    tavily_api_key: SecretStr | None = None
    tavily_timeout_seconds: float = 15.0
    tavily_max_results: int = 20

    @field_validator("database_url", "direct_database_url")
    @classmethod
    def _validate_required_db_url(cls, value: SecretStr) -> SecretStr:
        return SecretStr(normalize_db_url(value.get_secret_value()))

    @field_validator("test_database_url")
    @classmethod
    def _validate_optional_test_db_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        return SecretStr(normalize_db_url(raw))

    @field_validator(
        "redis_url",
        "celery_result_backend",
        "test_redis_url",
        "test_celery_result_backend",
    )
    @classmethod
    def _validate_redis_fields(cls, value: SecretStr) -> SecretStr:
        return SecretStr(_validate_redis_url(value.get_secret_value()))

    @field_validator("api_access_token", "tavily_api_key")
    @classmethod
    def _normalize_optional_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        return SecretStr(raw) if raw else None

    @field_validator("worker_health_timeout_seconds", "tavily_timeout_seconds")
    @classmethod
    def _validate_timeout(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Timeout settings must be finite numbers > 0.")
        return value

    @field_validator("tavily_max_results")
    @classmethod
    def _validate_tavily_max_results(cls, value: int) -> int:
        if value < 1 or value > 20:
            raise ValueError("TAVILY_MAX_RESULTS must be between 1 and 20.")
        return value

    @field_validator("cors_allowed_origins")
    @classmethod
    def _validate_cors_origins(cls, value: str) -> str:
        origins = [item.strip() for item in value.split(",") if item.strip()]
        if "*" in origins:
            raise ValueError("CORS_ALLOWED_ORIGINS must not contain wildcard '*'.")
        return ",".join(origins)

    @model_validator(mode="after")
    def _check_production_token(self) -> Settings:
        if self.app_env == "production" and not self.api_access_token:
            raise ValueError("API_ACCESS_TOKEN is required when APP_ENV=production.")
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        return [item for item in self.cors_allowed_origins.split(",") if item]

    def secret_values(self) -> tuple[str, ...]:
        """Return non-empty secret strings for log redaction."""
        candidates = [
            self.database_url.get_secret_value(),
            self.direct_database_url.get_secret_value(),
            self.redis_url.get_secret_value(),
            self.celery_result_backend.get_secret_value(),
            self.test_redis_url.get_secret_value(),
            self.test_celery_result_backend.get_secret_value(),
        ]
        if self.test_database_url:
            candidates.append(self.test_database_url.get_secret_value())
        if self.api_access_token:
            candidates.append(self.api_access_token.get_secret_value())
        if self.tavily_api_key:
            candidates.append(self.tavily_api_key.get_secret_value())
        return tuple(c for c in candidates if c)

    def to_safe_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable summary with all credentials redacted."""
        return {
            "app_env": self.app_env,
            "log_level": self.log_level,
            "database_url": redact_url(self.database_url.get_secret_value()),
            "direct_database_url": redact_url(self.direct_database_url.get_secret_value()),
            "test_database_url": (
                redact_url(self.test_database_url.get_secret_value())
                if self.test_database_url
                else None
            ),
            "allow_destructive_db_tests": self.allow_destructive_db_tests,
            "redis_url": redact_url(self.redis_url.get_secret_value()),
            "celery_result_backend": redact_url(self.celery_result_backend.get_secret_value()),
            "celery_task_always_eager": self.celery_task_always_eager,
            "worker_health_timeout_seconds": self.worker_health_timeout_seconds,
            "api_access_token": "[REDACTED]" if self.api_access_token else None,
            "cors_allowed_origins": self.cors_origins_list,
            "tavily_api_key": "[REDACTED]" if self.tavily_api_key else None,
            "tavily_timeout_seconds": self.tavily_timeout_seconds,
            "tavily_max_results": self.tavily_max_results,
        }


def load_settings(env_file: str | Path | None = DEFAULT_ENV_PATH) -> Settings:
    """Load fresh validated settings without mutating global ``os.environ``."""
    return Settings(_env_file=env_file)  # type: ignore[call-arg]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached process-wide settings instance."""
    return load_settings()

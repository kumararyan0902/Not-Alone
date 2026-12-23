"""Application configuration loaded from environment variables and optional ``.env``."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import Any

from dotenv import dotenv_values

from fetcher.proxy_manager import build_proxy_dict, load_proxy_pool, redact_proxy_url

REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_ENV_PATH = REPO_ROOT / ".env"
DEFAULT_DB_PATH = REPO_ROOT / "data" / "not_alone.db"
DEFAULT_LOG_PATH = REPO_ROOT / "logs" / "pipeline.log"
DEFAULT_TARGET_COUNTRY = "US"

_COUNTRY_CODE_RE = re.compile(r"^[A-Za-z]{2}$")
_URL_CREDS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]+)@")


def _redact_text(text: str) -> str:
    """Scrub embedded ``scheme://user:pass@`` substrings from error messages."""
    return _URL_CREDS_RE.sub(r"\1***@", text)


def _resolve_path(raw_path: str | Path | None, default_path: Path) -> str:
    """Resolve ``raw_path`` relative to ``REPO_ROOT``, preserving SQLite URI forms."""
    if raw_path is None:
        return str(default_path)
    cleaned = str(raw_path).strip()
    if not cleaned:
        return str(default_path)
    if cleaned == ":memory:" or cleaned.startswith("file:"):
        return cleaned
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        candidate = REPO_ROOT / candidate
    return str(candidate)


def _normalize_country(raw_country: str | None) -> str:
    """Validate and uppercase a 2-letter ISO country code (blank defaults to US)."""
    if raw_country is None:
        return DEFAULT_TARGET_COUNTRY
    cleaned = str(raw_country).strip()
    if not cleaned:
        return DEFAULT_TARGET_COUNTRY
    if not _COUNTRY_CODE_RE.match(cleaned):
        raise ValueError(
            f"Invalid TARGET_COUNTRY (expected 2-letter ISO code): {raw_country!r}"
        )
    return cleaned.upper()


@dataclass(frozen=True)
class Settings:
    """Typed, secret-safe container for Not-Alone runtime settings.

    Attributes:
        proxy_url: Base proxy server URL (e.g., ``http://host:port``).
        proxy_user: Optional username for proxy authentication.
        proxy_pass: Optional password for proxy authentication.
        db_path: Resolved filesystem path (or SQLite URI) for the database.
        target_country: Validated 2-letter uppercase ISO country code.
        proxy_pool: Optional comma- or newline-separated proxy pool string.
        log_path: Resolved pipeline log path, or ``""`` when file logging is disabled.
    """

    proxy_url: str = field(default="", repr=False)
    proxy_user: str = field(default="", repr=False)
    proxy_pass: str = field(default="", repr=False)
    db_path: str = str(DEFAULT_DB_PATH)
    target_country: str = DEFAULT_TARGET_COUNTRY
    proxy_pool: str = field(default="", repr=False)
    log_path: str = str(DEFAULT_LOG_PATH)

    def to_safe_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable config summary with all secrets redacted."""
        pool_count = 0
        if self.proxy_pool.strip():
            try:
                pool_count = len(load_proxy_pool(self.proxy_pool))
            except ValueError:
                pool_count = 0

        return {
            "proxy_url": redact_proxy_url(self.proxy_url) if self.proxy_url else "",
            "proxy_user": "[REDACTED]" if self.proxy_user else "",
            "proxy_pass": "[REDACTED]" if self.proxy_pass else "",
            "proxy_pool_count": pool_count,
            "db_path": self.db_path,
            "target_country": self.target_country,
            "log_path": self.log_path,
        }


def load_settings(env_path: str | Path | None = DEFAULT_ENV_PATH) -> Settings:
    """Load validated settings from ``os.environ`` and an optional ``.env`` file.

    Precedence is strictly ``os.environ`` > ``.env`` > built-in defaults without
    mutating global ``os.environ``. Explicitly setting an environment variable to
    ``""`` overrides any non-empty value in ``.env``.

    Args:
        env_path: Path to an optional ``.env`` file (relative paths resolve from
            ``REPO_ROOT``). Pass ``None`` to skip reading any ``.env`` file.

    Returns:
        A validated, frozen :class:`Settings` instance.

    Raises:
        ValueError: When ``TARGET_COUNTRY``, proxy credentials, ``PROXY_URL``, or
            ``PROXY_POOL`` are invalid.
    """
    file_values: dict[str, str | None] = {}
    if env_path is not None:
        env_candidate = Path(env_path).expanduser()
        if not env_candidate.is_absolute():
            env_candidate = REPO_ROOT / env_candidate
        if env_candidate.is_file():
            file_values = dict(dotenv_values(env_candidate, encoding="utf-8-sig"))

    def _pick(key: str) -> str:
        if key in os.environ:
            env_val = os.environ[key]
            return "" if env_val is None else env_val.strip()
        file_val = file_values.get(key)
        return "" if file_val is None else str(file_val).strip()

    proxy_url = _pick("PROXY_URL")
    proxy_user = _pick("PROXY_USER")
    proxy_pass = _pick("PROXY_PASS")
    proxy_pool = _pick("PROXY_POOL")
    norm_country = _normalize_country(_pick("TARGET_COUNTRY"))

    if proxy_pass and not proxy_user:
        raise ValueError("PROXY_PASS requires PROXY_USER")

    if proxy_url:
        try:
            build_proxy_dict(
                proxy_url,
                proxy_user,
                proxy_pass,
                target_country=norm_country,
            )
        except ValueError as exc:
            raise ValueError(f"Invalid PROXY_URL: {_redact_text(str(exc))}") from None

    if proxy_pool:
        try:
            load_proxy_pool(proxy_pool)
        except ValueError as exc:
            raise ValueError(f"Invalid PROXY_POOL: {_redact_text(str(exc))}") from None

    db_path = _resolve_path(_pick("DB_PATH"), DEFAULT_DB_PATH)

    raw_log_path = _pick("LOG_PATH")
    if raw_log_path == "":
        log_path = str(DEFAULT_LOG_PATH)
    elif raw_log_path.lower() == "none":
        log_path = ""
    else:
        log_path = _resolve_path(raw_log_path, DEFAULT_LOG_PATH)

    return Settings(
        proxy_url=proxy_url,
        proxy_user=proxy_user,
        proxy_pass=proxy_pass,
        db_path=db_path,
        target_country=norm_country,
        proxy_pool=proxy_pool,
        log_path=log_path,
    )

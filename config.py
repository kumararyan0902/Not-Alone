"""Application configuration loaded from environment variables."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """Typed container for Not-Alone runtime settings.

    Attributes:
        proxy_url: Base proxy server URL (e.g., ``http://host:port``).
        proxy_user: Optional username for proxy authentication.
        proxy_pass: Optional password for proxy authentication.
        db_path: Filesystem path to the SQLite database file.
        target_country: ISO country code used for geo-aware tracking.
    """

    proxy_url: str
    proxy_user: str
    proxy_pass: str
    db_path: str
    target_country: str


def load_settings(env_path: str = ".env") -> Settings:
    """Load configuration values from environment variables and an optional ``.env`` file.

    Args:
        env_path: Path to the ``.env`` file to load before reading variables.

    Returns:
        A populated :class:`Settings` instance with validated values.
    """
    # TODO: Load variables from ``env_path`` using python-dotenv (load_dotenv).
    # TODO: Read PROXY_URL, PROXY_USER, PROXY_PASS, DB_PATH, and TARGET_COUNTRY via os.getenv.
    # TODO: Provide sensible defaults (e.g., DB_PATH="data/not_alone.db") or validate required keys.
    raise NotImplementedError("TODO: Implement load_settings")

"""Shared FastAPI dependencies (database session, ops token auth, search provider)."""

from __future__ import annotations

import hmac

from fastapi import Depends, HTTPException, Request, status

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.services.discovery.providers import (
    SearchProvider,
    TavilySearchProvider,
)

__all__ = ["get_db", "get_app_settings", "require_ops_token", "get_search_provider"]


def get_app_settings(request: Request) -> Settings:
    """Return app-scoped settings if injected on ``app.state``, else cached defaults."""
    state_settings = getattr(request.app.state, "settings", None)
    if isinstance(state_settings, Settings):
        return state_settings
    return get_settings()


def require_ops_token(
    request: Request,
    settings: Settings = Depends(get_app_settings),  # noqa: B008
) -> None:
    """Enforce ``API_ACCESS_TOKEN`` on protected routes whenever configured."""
    expected = settings.api_access_token
    if expected is None:
        return

    provided = (request.headers.get("X-API-Token") or "").strip()
    if not provided:
        auth_header = (request.headers.get("Authorization") or "").strip()
        if auth_header.lower().startswith("bearer "):
            provided = auth_header[7:].strip()

    if not provided or not hmac.compare_digest(provided, expected.get_secret_value()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid API access token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_search_provider(
    settings: Settings = Depends(get_app_settings),  # noqa: B008
) -> SearchProvider:
    """Build the configured Stage 1 search provider (overridden with a fake in tests)."""
    if settings.tavily_api_key is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="TAVILY_API_KEY is not configured. Add it to your local .env file.",
        )
    return TavilySearchProvider(
        api_key=settings.tavily_api_key.get_secret_value(),
        timeout_seconds=settings.tavily_timeout_seconds,
    )

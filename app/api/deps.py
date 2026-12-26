"""Shared FastAPI dependencies (database session, optional ops token auth)."""

from __future__ import annotations

import hmac

from fastapi import Depends, HTTPException, Request, status

from app.core.config import Settings, get_settings
from app.db.session import get_db

__all__ = ["get_db", "get_app_settings", "require_ops_token"]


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
    """Enforce ``API_ACCESS_TOKEN`` on ``/api/v1/ops/*`` whenever configured."""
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

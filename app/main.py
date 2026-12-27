"""FastAPI composition root for Not-Alone."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.discovery import router as discovery_router
from app.api.routes.health import router as health_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct the FastAPI application with CORS, logging, and Stage 0–1 routes."""
    cfg = settings if settings is not None else get_settings()
    configure_logging(cfg.log_level, secrets=cfg.secret_values())

    application = FastAPI(
        title="Not-Alone API",
        version="0.2.0",
        description="B2B SaaS Competitive Intelligence Platform — Stages 0–1",
    )
    application.state.settings = cfg

    if cfg.cors_origins_list:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.cors_origins_list,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-API-Token"],
        )

    application.include_router(health_router)
    application.include_router(discovery_router)
    return application


app = create_app()

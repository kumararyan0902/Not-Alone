"""Logging configuration with secret and URL-credential redaction."""

from __future__ import annotations

import logging
import sys

from app.core.config import redact_text

_HANDLER_MARKER = "_not_alone_stage0_handler"


class RedactingFilter(logging.Filter):
    """Scrub embedded URL credentials and explicit secret literals from log messages."""

    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._secrets = tuple(s for s in secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        scrubbed = redact_text(rendered, secrets=self._secrets)
        if scrubbed != rendered:
            record.msg = scrubbed
            record.args = ()
        return True


def configure_logging(
    level: str = "INFO",
    *,
    secrets: tuple[str, ...] = (),
) -> logging.Logger:
    """Configure idempotent stderr logging for the ``not_alone`` logger hierarchy."""
    logger = logging.getLogger("not_alone")
    for handler in list(logger.handlers):
        if getattr(handler, _HANDLER_MARKER, False):
            logger.removeHandler(handler)
            handler.close()

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    )
    handler.addFilter(RedactingFilter(secrets=secrets))
    setattr(handler, _HANDLER_MARKER, True)

    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.addHandler(handler)
    logger.propagate = False
    return logger

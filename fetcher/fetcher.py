"""Polite HTTP fetching utilities for retrieving product and review pages."""

from __future__ import annotations


def is_allowed_by_robots(url: str, user_agent: str) -> bool:
    """Check whether fetching ``url`` is permitted by the site's ``robots.txt``.

    Args:
        url: Target URL to evaluate.
        user_agent: User-Agent string identifying this crawler.

    Returns:
        ``True`` if scraping ``url`` is allowed, otherwise ``False``.
    """
    # TODO: Parse and cache the site's robots.txt using urllib.robotparser.
    # TODO: Return whether ``user_agent`` may fetch ``url``.
    raise NotImplementedError("TODO: Implement is_allowed_by_robots")


def fetch_page(
    url: str,
    proxy: dict[str, str] | None = None,
    timeout: float = 10.0,
    rate_limit_seconds: float = 1.0,
) -> str:
    """Fetch the raw HTML content of a web page while respecting rate limits.

    Args:
        url: Target URL to download.
        proxy: Optional requests-compatible proxy mapping (``http`` / ``https``).
        timeout: Maximum request timeout in seconds.
        rate_limit_seconds: Minimum delay between consecutive requests to the same host.

    Returns:
        Raw HTML text returned by the server.
    """
    # TODO: Enforce politeness delay (rate_limit_seconds) and check robots.txt.
    # TODO: Configure realistic headers (User-Agent) and optional proxy mapping.
    # TODO: Perform the HTTP GET request with retries/backoff for transient failures.
    # TODO: Log status codes, response time, and errors, then return response.text.
    raise NotImplementedError("TODO: Implement fetch_page")

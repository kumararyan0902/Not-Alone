"""Geo-aware proxy configuration and selection helpers."""

from __future__ import annotations


def build_proxy_dict(
    proxy_url: str,
    proxy_user: str = "",
    proxy_pass: str = "",
    target_country: str = "",
) -> dict[str, str] | None:
    """Build a ``requests``-compatible proxy mapping for the requested country.

    Args:
        proxy_url: Base proxy URL (e.g., ``http://host:port``).
        proxy_user: Optional username for proxy authentication.
        proxy_pass: Optional password for proxy authentication.
        target_country: Optional ISO country code for geo-targeted proxy routing.

    Returns:
        A dict with ``http`` and ``https`` keys, or ``None`` if no proxy is configured.
    """
    # TODO: Return None when proxy_url is empty (direct connection for local/practice runs).
    # TODO: Safely attach credentials and optional country targeting without logging secrets.
    # TODO: Return {"http": ..., "https": ...}.
    raise NotImplementedError("TODO: Implement build_proxy_dict")


def get_next_proxy(proxies: list[dict[str, str]], country: str) -> dict[str, str] | None:
    """Select the next proxy configuration to use for a given country.

    Args:
        proxies: Pool of candidate proxy mappings.
        country: ISO country code requested for the job.

    Returns:
        A selected proxy mapping, or ``None`` when the pool is empty.
    """
    # TODO: Implement round-robin or health-aware rotation across available proxies.
    # TODO: Filter or annotate proxies based on ``country``.
    raise NotImplementedError("TODO: Implement get_next_proxy")

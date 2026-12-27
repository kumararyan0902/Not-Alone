"""Search provider interface and Tavily basic-depth implementation."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.core.config import redact_text
from app.services.discovery.domains import Region

logger = logging.getLogger("not_alone")

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
_MAX_RETRY_AFTER_SECONDS = 5.0
_RETRYABLE_STATUSES = frozenset({429, 434, 500, 502, 503, 504})


class SearchProviderError(RuntimeError):
    """Raised when a search provider call fails."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


class SearchProviderConfigError(SearchProviderError):
    """Raised when provider credentials or configuration are missing."""


@dataclass(frozen=True)
class SearchRequest:
    """Normalized request passed to any search provider (no ``exclude_domains``)."""

    query: str
    region: Region
    max_results: int = 20


@dataclass(frozen=True)
class SearchHit:
    """Single raw search hit returned by a provider."""

    url: str
    title: str
    snippet: str
    score: float | None
    rank: int


@dataclass(frozen=True)
class SearchResponse:
    """Normalized provider response."""

    provider: str
    query: str
    region: Region
    hits: list[SearchHit]
    raw_result_count: int


class SearchProvider(Protocol):
    """Minimal interface so tests and future providers swap cleanly."""

    name: str

    def search(self, request: SearchRequest) -> SearchResponse: ...


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    raw = header_value.strip()
    try:
        seconds = float(raw)
    except ValueError:
        return None
    if seconds < 0:
        return None
    return min(seconds, _MAX_RETRY_AFTER_SECONDS)


def _status_error_message(status_code: int) -> str:
    if status_code == 400:
        return "Tavily rejected the search request (HTTP 400)."
    if status_code == 401:
        return "Tavily rejected the API key (HTTP 401). Check TAVILY_API_KEY in .env."
    if status_code == 429:
        return "Tavily rate limit reached (HTTP 429). Wait and try again."
    if status_code == 432:
        return "Tavily monthly plan credit limit exceeded (HTTP 432)."
    if status_code == 433:
        return "Tavily pay-as-you-go limit exceeded (HTTP 433)."
    if status_code == 434:
        return "Tavily flex-tier capacity exceeded (HTTP 434)."
    return f"Tavily request failed (HTTP {status_code})."


class TavilySearchProvider:
    """Tavily Search API client using ``search_depth='basic'`` and local-only filtering."""

    name = "tavily"

    def __init__(
        self,
        api_key: str,
        *,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise SearchProviderConfigError(
                "TAVILY_API_KEY is not configured. Add it to your local .env file."
            )
        self._api_key = cleaned_key
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._transport = transport
        self._sleep_fn = sleep_fn

    def _scrub(self, text: str) -> str:
        return redact_text(text, secrets=(self._api_key,))

    def _build_payload(self, request: SearchRequest) -> dict[str, Any]:
        # Intentionally omit exclude_domains (we filter locally for full visibility)
        # and max_age_hours (avoids free-tier HTTP 434 flex-tier refusals).
        payload: dict[str, Any] = {
            "query": request.query,
            "topic": "general",
            "search_depth": "basic",
            "max_results": max(1, min(request.max_results, 20)),
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
        }
        if request.region == "india":
            payload["country"] = "india"
        return payload

    def search(self, request: SearchRequest) -> SearchResponse:
        payload = self._build_payload(request)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        last_error: SearchProviderError | None = None
        with httpx.Client(timeout=self._timeout_seconds, transport=self._transport) as client:
            for attempt in range(self._max_retries + 1):
                try:
                    response = client.post(
                        TAVILY_SEARCH_URL,
                        headers=headers,
                        json=payload,
                    )
                except httpx.TimeoutException as exc:
                    # Catch TimeoutException before TransportError (lesson L8a).
                    safe_cls = self._scrub(exc.__class__.__name__)
                    last_error = SearchProviderError(
                        f"Tavily search timed out ({safe_cls}).",
                        retryable=True,
                    )
                    logger.warning(
                        "Tavily search timeout on attempt %d/%d (%s)",
                        attempt + 1,
                        self._max_retries + 1,
                        safe_cls,
                    )
                except httpx.TransportError as exc:
                    safe_cls = self._scrub(exc.__class__.__name__)
                    last_error = SearchProviderError(
                        f"Tavily network error ({safe_cls}).",
                        retryable=True,
                    )
                    logger.warning(
                        "Tavily transport error on attempt %d/%d (%s)",
                        attempt + 1,
                        self._max_retries + 1,
                        safe_cls,
                    )
                else:
                    if response.status_code == 200:
                        return self._parse_response(request, response)

                    status_code = response.status_code
                    retryable = status_code in _RETRYABLE_STATUSES
                    message = self._scrub(_status_error_message(status_code))
                    last_error = SearchProviderError(
                        message,
                        retryable=retryable,
                        status_code=status_code,
                    )
                    logger.warning(
                        "Tavily HTTP %d on attempt %d/%d (retryable=%s)",
                        status_code,
                        attempt + 1,
                        self._max_retries + 1,
                        retryable,
                    )
                    if not retryable:
                        raise last_error

                    if attempt < self._max_retries:
                        delay = _parse_retry_after(response.headers.get("Retry-After"))
                        if delay is None:
                            delay = min(0.5 * (2**attempt), _MAX_RETRY_AFTER_SECONDS)
                        self._sleep_fn(delay)
                        continue
                    raise last_error

                if attempt < self._max_retries:
                    delay = min(0.5 * (2**attempt), _MAX_RETRY_AFTER_SECONDS)
                    self._sleep_fn(delay)

        assert last_error is not None
        raise last_error

    def _parse_response(self, request: SearchRequest, response: httpx.Response) -> SearchResponse:
        try:
            body = response.json()
        except ValueError as exc:
            raise SearchProviderError(
                self._scrub(f"Tavily returned invalid JSON ({exc.__class__.__name__}).")
            ) from None

        if not isinstance(body, dict):
            raise SearchProviderError("Tavily returned an unexpected response shape.")

        raw_results = body.get("results")
        if raw_results is None:
            raw_results = []
        if not isinstance(raw_results, list):
            raise SearchProviderError("Tavily response field 'results' was not a list.")

        hits: list[SearchHit] = []
        for idx, item in enumerate(raw_results, start=1):
            if not isinstance(item, dict):
                continue
            raw_url = str(item.get("url") or "").strip()
            if not raw_url:
                continue
            title = str(item.get("title") or "").strip()[:500]
            snippet = str(item.get("content") or "").strip()[:500]
            raw_score = item.get("score")
            score: float | None = None
            if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
                score = max(0.0, float(raw_score))
            hits.append(
                SearchHit(
                    url=raw_url,
                    title=title,
                    snippet=snippet,
                    score=score,
                    rank=idx,
                )
            )

        return SearchResponse(
            provider=self.name,
            query=request.query,
            region=request.region,
            hits=hits,
            raw_result_count=len(raw_results),
        )

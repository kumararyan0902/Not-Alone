"""Reusable offline fakes for Stage 1 (Discovery) tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from app.services.discovery.providers import (
    SearchHit,
    SearchProviderError,
    SearchRequest,
    SearchResponse,
)


@dataclass
class FakeSearchProvider:
    """In-memory SearchProvider fake that records requests and never touches the network."""

    name: str = "fake"
    hits: list[SearchHit] = field(default_factory=list)
    error: SearchProviderError | None = None
    responder: Callable[[SearchRequest], SearchResponse] | None = None
    requests: list[SearchRequest] = field(default_factory=list)

    def search(self, request: SearchRequest) -> SearchResponse:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if self.responder is not None:
            return self.responder(request)
        trimmed = self.hits[: request.max_results]
        return SearchResponse(
            provider=self.name,
            query=request.query,
            region=request.region,
            hits=trimmed,
            raw_result_count=len(trimmed),
        )

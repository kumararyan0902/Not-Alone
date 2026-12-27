"""API tests for Stage 1 (Discovery) routes using fake DB and fake provider."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_db, get_search_provider
from app.core.config import load_settings
from app.db.models import BlockedDomain, Competitor, DiscoveryRun
from app.main import create_app
from app.services.discovery.providers import SearchHit, SearchProviderError
from tests.fakes import FakeSearchProvider


class _FakeScalarIterator:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def __iter__(self) -> Any:
        return iter(self._items)

    def first(self) -> Any:
        return self._items[0] if self._items else None


class _FakeScalarResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def scalars(self) -> _FakeScalarIterator:
        return _FakeScalarIterator(self._items)


class _FakeDiscoveryDB:
    """Minimal in-memory stand-in for SQLAlchemy Session covering Stage 1 routes."""

    def __init__(self) -> None:
        self.runs: dict[UUID, DiscoveryRun] = {}
        self.competitors: dict[UUID, Competitor] = {}
        self.blocklist: dict[UUID, BlockedDomain] = {
            uuid4(): BlockedDomain(
                id=uuid4(),
                domain="g2.com",
                category="review",
                reason="Review directory",
                created_at=datetime.now(UTC),
            )
        }
        # Align dictionary keys with row ids.
        self.blocklist = {row.id: row for row in self.blocklist.values()}

    def add(self, obj: Any) -> None:
        now = datetime.now(UTC)
        if getattr(obj, "created_at", None) is None:
            obj.created_at = now
        if isinstance(obj, DiscoveryRun):
            self.runs[obj.id] = obj
        elif isinstance(obj, Competitor):
            if obj.updated_at is None:
                obj.updated_at = now
            self.competitors[obj.id] = obj
        elif isinstance(obj, BlockedDomain):
            self.blocklist[obj.id] = obj

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        return None

    def refresh(self, obj: Any) -> None:
        return None

    def rollback(self) -> None:
        return None

    def delete(self, obj: Any) -> None:
        if isinstance(obj, BlockedDomain):
            self.blocklist.pop(obj.id, None)

    def get(self, model: type[Any], key: UUID) -> Any:
        if model is DiscoveryRun:
            return self.runs.get(key)
        if model is Competitor:
            return self.competitors.get(key)
        if model is BlockedDomain:
            return self.blocklist.get(key)
        return None

    def execute(self, stmt: Any) -> _FakeScalarResult:
        stmt_text = str(stmt)
        if "FROM blocked_domains" in stmt_text:
            items = list(self.blocklist.values())
            if "WHERE blocked_domains.domain =" in stmt_text:
                compiled = stmt.compile()
                target = next(iter(compiled.params.values()))
                items = [row for row in items if row.domain == target]
            else:
                items.sort(key=lambda r: (r.category, r.domain))
            return _FakeScalarResult(items)

        if "FROM discovery_runs" in stmt_text:
            items = sorted(self.runs.values(), key=lambda r: r.created_at, reverse=True)
            return _FakeScalarResult(items)

        if "FROM competitors" in stmt_text:
            compiled = stmt.compile()
            items = list(self.competitors.values())
            if "competitors.domain IN" in stmt_text:
                targets: set[str] = set()
                for val in compiled.params.values():
                    if isinstance(val, (list, tuple, set)):
                        targets.update(val)
                items = [r for r in items if r.domain in targets]
            if "is_selected IS true" in stmt_text:
                items = [r for r in items if r.is_selected is True]
            if "discovered_region =" in stmt_text:
                for val in compiled.params.values():
                    if val in {"india", "global", "both"}:
                        items = [r for r in items if r.discovered_region == val]
            items.sort(key=lambda r: (r.is_selected, r.updated_at), reverse=True)
            return _FakeScalarResult(items)

        return _FakeScalarResult([])


def _make_settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    token: str = "",
    tavily_key: str = "",
) -> Any:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:pw@db.example:5432/postgres")
    monkeypatch.setenv("DIRECT_DATABASE_URL", "postgresql://u:pw@db.example:5432/postgres")
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/2")
    monkeypatch.setenv("CELERY_RESULT_BACKEND", "redis://127.0.0.1:6379/3")
    monkeypatch.setenv("API_ACCESS_TOKEN", token)
    monkeypatch.setenv("TAVILY_API_KEY", tavily_key)
    return load_settings(env_file=None)


def test_discovery_search_selection_and_region_upgrade(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_db = _FakeDiscoveryDB()
    fake_provider = FakeSearchProvider(
        hits=[
            SearchHit("https://www.g2.com/categories/crm", "G2 CRM", "review", 0.99, 1),
            SearchHit("https://www.zoho.co.in/crm/", "Zoho CRM", "CRM app", 0.95, 2),
            SearchHit("https://books.zoho.co.in/", "Zoho Books", "Books app", 0.92, 3),
            SearchHit("https://acme.co.in/", "Acme", "Single product", 0.85, 4),
        ]
    )
    cfg = _make_settings(monkeypatch, token="tok-stage1", tavily_key="tvly-secret-hidden")
    app = create_app(settings=cfg)
    app.dependency_overrides[get_db] = lambda: fake_db
    app.dependency_overrides[get_search_provider] = lambda: fake_provider
    client = TestClient(app)

    # Protected by API_ACCESS_TOKEN when configured.
    assert client.get("/api/v1/discovery/blocklist").status_code == 401
    headers = {"X-API-Token": "tok-stage1"}

    res = client.post(
        "/api/v1/discovery/search",
        json={"category": "CRM software", "region": "india", "append_saas": False},
        headers=headers,
    )
    assert res.status_code == 200
    assert "tvly-secret-hidden" not in res.text
    data = res.json()
    assert data["run"]["query"] == "CRM software India"
    assert data["run"]["blocked_count"] == 1
    assert data["run"]["duplicate_count"] == 1
    assert data["blocked_hits"][0]["matched_rule"] == "g2.com"
    assert data["blocked_hits"][0]["category"] == "review"

    candidates = data["candidates"]
    assert [c["domain"] for c in candidates] == ["zoho.co.in", "acme.co.in"]
    assert candidates[0]["is_multi_product_domain"] is True
    assert candidates[0]["merged_urls"] == [
        "https://www.zoho.co.in/crm/",
        "https://books.zoho.co.in/",
    ]
    assert candidates[1]["is_multi_product_domain"] is False

    # Select zoho.co.in, then re-discover in global region -> selection MUST survive!
    zoho_id = candidates[0]["id"]
    patch_res = client.patch(
        f"/api/v1/discovery/competitors/{zoho_id}",
        json={"is_selected": True},
        headers=headers,
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["is_selected"] is True

    res2 = client.post(
        "/api/v1/discovery/search",
        json={"category": "CRM software", "region": "global", "append_saas": True},
        headers=headers,
    )
    assert res2.status_code == 200
    zoho_after = next(c for c in res2.json()["candidates"] if c["domain"] == "zoho.co.in")
    assert zoho_after["is_selected"] is True
    assert zoho_after["discovered_region"] == "both"

    sel_list = client.get(
        "/api/v1/discovery/competitors?selected_only=true",
        headers=headers,
    )
    assert sel_list.status_code == 200
    assert [c["domain"] for c in sel_list.json()] == ["zoho.co.in"]

    # Reload run 1 history without spending another search credit.
    run1_res = client.get(f"/api/v1/discovery/runs/{data['run']['id']}", headers=headers)
    assert run1_res.status_code == 200
    assert len(run1_res.json()["blocked_hits"]) == 1


def test_blocklist_crud_and_error_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_db = _FakeDiscoveryDB()
    cfg = _make_settings(monkeypatch, token="")
    app = create_app(settings=cfg)
    app.dependency_overrides[get_db] = lambda: fake_db
    client = TestClient(app)

    # Bad domain -> 422
    bad = client.post(
        "/api/v1/discovery/blocklist",
        json={"domain": "javascript:alert(1)", "category": "other"},
    )
    assert bad.status_code == 422

    # Valid URL normalized to registrable domain -> 201
    created = client.post(
        "/api/v1/discovery/blocklist",
        json={"domain": "https://www.capterra.co.in/software", "category": "review"},
    )
    assert created.status_code == 201
    assert created.json()["domain"] == "capterra.co.in"

    # Duplicate -> 409
    dup = client.post(
        "/api/v1/discovery/blocklist",
        json={"domain": "capterra.co.in", "category": "review"},
    )
    assert dup.status_code == 409

    # Delete -> 204, missing -> 404, malformed -> 422
    entry_id = created.json()["id"]
    assert client.delete(f"/api/v1/discovery/blocklist/{entry_id}").status_code == 204
    assert client.delete(f"/api/v1/discovery/blocklist/{uuid4()}").status_code == 404
    assert client.delete("/api/v1/discovery/blocklist/not-a-uuid").status_code == 422


def test_missing_tavily_key_and_provider_error_return_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_db = _FakeDiscoveryDB()
    cfg_no_key = _make_settings(monkeypatch, tavily_key="")
    app = create_app(settings=cfg_no_key)
    app.dependency_overrides[get_db] = lambda: fake_db
    client = TestClient(app)

    no_key_res = client.post(
        "/api/v1/discovery/search",
        json={"category": "CRM", "region": "global"},
    )
    assert no_key_res.status_code == 503
    assert "TAVILY_API_KEY" in no_key_res.json()["detail"]

    # Provider error records failed run and scrubs secret.
    secret = "tvly-secret-boom-999"
    cfg_with_key = _make_settings(monkeypatch, tavily_key=secret)
    app2 = create_app(settings=cfg_with_key)
    app2.dependency_overrides[get_db] = lambda: fake_db
    app2.dependency_overrides[get_search_provider] = lambda: FakeSearchProvider(
        error=SearchProviderError(f"boom {secret}", status_code=429, retryable=True)
    )
    client2 = TestClient(app2)

    err_res = client2.post(
        "/api/v1/discovery/search",
        json={"category": "CRM", "region": "global"},
    )
    assert err_res.status_code == 503
    assert secret not in err_res.text
    runs = client2.get("/api/v1/discovery/runs").json()
    assert runs[0]["status"] == "failed"
    assert secret not in (runs[0]["error_message"] or "")

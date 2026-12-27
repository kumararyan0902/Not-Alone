"""Offline tests for Tavily provider contract, local filtering, and eval script."""

from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.services.discovery.providers import (
    SearchHit,
    SearchProviderError,
    SearchRequest,
    SearchResponse,
    TavilySearchProvider,
)
from app.services.discovery.service import (
    BlockedRule,
    default_blocklist_map,
    process_search_response,
)
from scripts.eval_discovery import (
    CSV_COLUMNS,
    format_score_report,
    score_eval_csv,
)
from scripts.eval_discovery import main as eval_main


def test_tavily_request_contract_omits_exclude_domains_and_sets_country_for_india() -> None:
    captured: list[tuple[dict[str, str], dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((dict(request.headers), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://www.example.co.in/",
                        "title": "Example India",
                        "content": "Billing SaaS",
                        "score": 0.91,
                    }
                ]
            },
        )

    provider = TavilySearchProvider(
        api_key="tvly-super-secret-test-key",
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )

    india_res = provider.search(SearchRequest(query="GST billing India", region="india"))
    global_res = provider.search(SearchRequest(query="B2B CRM", region="global"))

    assert len(captured) == 2
    india_headers, india_payload = captured[0]
    assert india_headers["authorization"] == "Bearer tvly-super-secret-test-key"
    assert india_payload["search_depth"] == "basic"
    assert india_payload["topic"] == "general"
    assert india_payload["max_results"] == 20
    assert india_payload["country"] == "india"
    assert india_payload["include_answer"] is False
    assert india_payload["include_raw_content"] is False
    assert india_payload["include_images"] is False
    assert "exclude_domains" not in india_payload
    assert "max_age_hours" not in india_payload

    _, global_payload = captured[1]
    assert "country" not in global_payload
    assert "exclude_domains" not in global_payload

    assert india_res.raw_result_count == 1
    assert india_res.hits[0].url == "https://www.example.co.in/"
    assert global_res.region == "global"


@pytest.mark.parametrize("status_code", [400, 401, 432, 433])
def test_tavily_non_retryable_errors_stop_immediately_without_key_leak(
    status_code: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_key = "tvly-do-not-leak-me-123"
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, text=f"bad request echoing {secret_key}")

    provider = TavilySearchProvider(
        api_key=secret_key,
        max_retries=2,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )

    with caplog.at_level(logging.WARNING, logger="not_alone"):
        with pytest.raises(SearchProviderError) as exc_info:
            provider.search(SearchRequest(query="CRM", region="global"))

    assert calls == 1
    assert exc_info.value.retryable is False
    assert exc_info.value.status_code == status_code
    assert secret_key not in str(exc_info.value)
    assert secret_key not in caplog.text


def test_tavily_retries_429_and_timeout_and_catches_timeout_first() -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1.5"})
        if attempts == 2:
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(
            200,
            json={"results": [{"url": "https://acme.com/", "title": "Acme", "score": 0.8}]},
        )

    provider = TavilySearchProvider(
        api_key="tvly-retry-secret",
        max_retries=2,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda secs: sleeps.append(secs),
    )

    res = provider.search(SearchRequest(query="Billing", region="global"))
    assert attempts == 3
    assert sleeps[0] == 1.5
    assert res.hits[0].url == "https://acme.com/"


def test_process_search_response_records_blocked_rules_and_merged_urls() -> None:
    rules = default_blocklist_map()
    rules["custom-list.in"] = BlockedRule("custom-list.in", "listicle", "Custom noisy blog")

    response = SearchResponse(
        provider="fake",
        query="GST billing India",
        region="india",
        raw_result_count=8,
        hits=[
            SearchHit("https://old.reddit.com/r/gst", "Reddit thread", "noise", 0.99, 1),
            SearchHit("https://www.g2.com/categories/gst", "G2 GST", "review", 0.98, 2),
            SearchHit("https://blog.custom-list.in/top-10", "Top 10", "listicle", 0.97, 3),
            SearchHit("https://www.zoho.co.in/books/", "Zoho Books", "Books app", 0.90, 4),
            SearchHit("https://crm.zoho.co.in/", "Zoho CRM", "CRM app", 0.88, 5),
            SearchHit("https://www.acme.in/", "Acme", "Main site", 0.80, 6),
            SearchHit("https://blog.acme.in/gst-guide", "Acme Blog", "Blog post", 0.85, 7),
            SearchHit("javascript:alert(1)", "Bad", "Bad scheme", 0.70, 8),
        ],
    )

    processed = process_search_response(response, rules, top_n=10)
    assert processed.raw_result_count == 8
    assert processed.invalid_url_count == 1
    assert processed.blocked_count == 3
    assert processed.duplicate_count == 2

    # Every blocked hit preserves matching rule and category.
    blocked_by_rule = {h.matched_rule: h for h in processed.blocked_hits}
    assert blocked_by_rule["reddit.com"].category == "social"
    assert blocked_by_rule["reddit.com"].domain == "reddit.com"
    assert blocked_by_rule["g2.com"].category == "review"
    assert blocked_by_rule["custom-list.in"].category == "listicle"

    # Exactly 2 unique candidate domains, zero duplicates.
    assert [c.domain for c in processed.candidates] == ["zoho.co.in", "acme.in"]

    zoho, acme = processed.candidates
    assert zoho.merged_urls == ["https://www.zoho.co.in/books/", "https://crm.zoho.co.in/"]
    assert zoho.duplicate_count == 1
    assert zoho.is_multi_product_domain is True

    # blog.acme.in must NOT trigger a multi-product collision!
    assert acme.merged_urls == ["https://www.acme.in/", "https://blog.acme.in/gst-guide"]
    assert acme.is_multi_product_domain is False


def test_eval_script_fake_both_modes_writes_10_slots_and_empty_slots_as_n(
    tmp_path: Path,
) -> None:
    rc = eval_main(
        [
            "--provider",
            "fake",
            "--query-mode",
            "both",
            "--output-dir",
            str(tmp_path),
        ]
    )
    assert rc == 0

    csv_files = list(tmp_path.glob("stage1_eval_both_*.csv"))
    md_files = list(tmp_path.glob("stage1_eval_both_*.md"))
    assert len(csv_files) == 1
    assert len(md_files) == 1

    with csv_files[0].open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))

    # 20 queries * 10 slots * 2 modes = 400 rows
    assert len(rows) == 400
    empty_rows = [r for r in rows if r["is_empty_slot"] == "true"]
    assert len(empty_rows) > 0
    assert all(r["relevant_y_n"] == "N" for r in empty_rows)

    md_text = md_files[0].read_text(encoding="utf-8")
    assert "Mode Comparison Summary" in md_text
    assert "Blocked locally" in md_text
    assert "Merged URLs" in md_text
    assert "g2.com" in md_text


def test_eval_scorer_handles_partial_csv_and_counts_empty_slots_as_not_relevant(
    tmp_path: Path,
) -> None:
    csv_path = tmp_path / "partial.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        # Q1 (india): 8 filled (7 Y, 1 N) + 2 empty (N) -> FULLY MARKED, score 7/10
        for rank in range(1, 11):
            is_empty = rank > 8
            writer.writerow(
                {
                    "query_mode": "without-saas",
                    "query_id": "1",
                    "region": "india",
                    "category": "GST billing software",
                    "query_sent": "GST billing software India",
                    "rank": str(rank),
                    "domain": "" if is_empty else f"v{rank}.co.in",
                    "is_empty_slot": "true" if is_empty else "false",
                    "relevant_y_n": "N" if is_empty else ("Y" if rank <= 7 else "N"),
                }
            )
        # Q2 (india): 1 blank row -> PENDING (must NOT count in denominator)
        for rank in range(1, 11):
            writer.writerow(
                {
                    "query_mode": "without-saas",
                    "query_id": "2",
                    "region": "india",
                    "category": "HRMS software",
                    "query_sent": "HRMS software India",
                    "rank": str(rank),
                    "domain": f"hr{rank}.in",
                    "is_empty_slot": "false",
                    "relevant_y_n": "" if rank == 10 else "Y",
                }
            )
        # Q11 (global): all 10 marked (8 Y, 2 N) -> FULLY MARKED, score 8/10
        for rank in range(1, 11):
            writer.writerow(
                {
                    "query_mode": "without-saas",
                    "query_id": "11",
                    "region": "global",
                    "category": "Helpdesk software",
                    "query_sent": "Helpdesk software",
                    "rank": str(rank),
                    "domain": f"hd{rank}.com",
                    "is_empty_slot": "false",
                    "relevant_y_n": "Y" if rank <= 8 else "N",
                }
            )

    summary = score_eval_csv(csv_path)
    info = summary["without-saas"]
    assert info["total_queries"] == 3
    assert info["completed_queries"] == 2
    assert info["remaining_queries"] == 1
    assert info["pending_query_ids"] == [2]
    assert info["total_relevant"] == 15
    assert info["total_slots"] == 20
    assert info["total_percent"] == 75.0
    assert info["passed"] is None  # provisional because 1 query is still left

    report = format_score_report(summary)
    assert "Fully marked queries: 2 / 3 (1 left)" in report
    assert "Q01 [india ] GST billing software: 7/10 (empty slots: 2)" in report
    assert "Q11 [global] Helpdesk software: 8/10 (empty slots: 0)" in report
    assert "PROVISIONAL (1 query/queries left)" in report

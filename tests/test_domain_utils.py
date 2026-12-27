"""Offline tests for registrable-domain normalization, collision detection, and query building."""

from __future__ import annotations

import socket

import pytest

from app.services.discovery.domains import (
    build_search_query,
    evaluate_multi_product,
    extract_product_key,
    normalize_domain,
    normalize_url_for_display,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://www.zoho.co.in/crm/pricing?ref=abc#top", "zoho.co.in"),
        ("http://CRM.Zoho.co.in:443/features", "zoho.co.in"),
        ("zoho.co.in.", "zoho.co.in"),
        ("app.freshworks.in/sales", "freshworks.in"),
        ("https://sub.domain.company.co.uk/path", "company.co.uk"),
        ("https://docs.example.com.au/", "example.com.au"),
        ("https://www.linear.app/", "linear.app"),
        ("example.io:8080/dashboard", "example.io"),
        ("www.g2.com/categories/crm", "g2.com"),
        ("old.reddit.com/r/saas", "reddit.com"),
        ("https://bücher.de/", "xn--bcher-kva.de"),
    ],
)
def test_normalize_domain_handles_co_in_subdomains_ports_and_idna(
    raw: str, expected: str
) -> None:
    assert normalize_domain(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "mailto:sales@example.com",
        "javascript:alert(1)",
        "ftp://example.com/file",
        "http://127.0.0.1:8000/",
        "https://[::1]/",
        "http://localhost/app",
        "not a domain",
        "com",
        "co.in",
    ],
)
def test_normalize_domain_rejects_invalid_inputs(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_domain(raw)


def test_tldextract_runs_strictly_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("Network call attempted during offline domain normalization")

    monkeypatch.setattr(socket, "create_connection", _no_network)
    monkeypatch.setattr(socket, "getaddrinfo", _no_network)
    assert normalize_domain("https://billing.acme.co.in/pricing") == "acme.co.in"


def test_normalize_url_for_display_strips_fragment_and_rejects_bad_schemes() -> None:
    assert (
        normalize_url_for_display("HTTPS://WWW.Acme.co.in:443/crm?plan=pro#hero")
        == "https://www.acme.co.in/crm?plan=pro"
    )
    assert normalize_url_for_display("javascript:alert(1)") is None
    assert normalize_url_for_display("http://127.0.0.1/admin") is None


def test_multi_product_auto_collision_detection() -> None:
    # Distinct product subdomains -> flagged
    flagged, reason = evaluate_multi_product(
        ["https://crm.acme.co.in/", "https://books.acme.co.in/overview"]
    )
    assert flagged is True
    assert reason is not None
    assert "crm.acme.co.in" in reason
    assert "books.acme.co.in" in reason

    # Distinct container product paths -> flagged
    flagged_path, path_reason = evaluate_multi_product(
        [
            "https://www.suite.com/software/jira",
            "https://www.suite.com/software/confluence",
        ]
    )
    assert flagged_path is True
    assert path_reason is not None
    assert "/software/jira" in path_reason
    assert "/software/confluence" in path_reason

    # Distinct direct product paths -> flagged
    flagged_direct, _ = evaluate_multi_product(
        ["https://www.vendor.com/crm/", "https://www.vendor.com/books/"]
    )
    assert flagged_direct is True

    # Same product via subdomain and path -> NOT flagged as two products
    same_prod, _ = evaluate_multi_product(
        ["https://crm.vendor.in/", "https://www.vendor.in/crm/"]
    )
    assert same_prod is False

    # Non-product subdomains (www, app, blog, docs, help, support, etc.) -> NOT flagged
    non_product, none_reason = evaluate_multi_product(
        [
            "https://www.single.com/",
            "https://app.single.com/",
            "https://blog.single.com/top-tips",
            "https://docs.single.com/payroll",
            "https://help.single.com/getting-started",
            "https://support.single.com/tickets",
            "https://kb.single.com/billing",
            "https://status.single.com/",
            "https://community.single.com/forum",
            "https://www.single.com/pricing",
            "https://www.single.com/about",
        ]
    )
    assert non_product is False
    assert none_reason is None

    # No known-suite seed list: a single URL on zoho.com is NOT flagged
    single_suite, single_reason = evaluate_multi_product(["https://www.zoho.com/crm/"])
    assert single_suite is False
    assert single_reason is None


def test_extract_product_key_skips_locale_prefix() -> None:
    assert extract_product_key("https://www.example.com/in/crm/") == ("crm", "/crm")
    assert extract_product_key("https://docs.example.com/crm") is None


def test_build_search_query_with_and_without_saas() -> None:
    assert build_search_query("GST billing software", "india", append_saas=True) == (
        "GST billing software India SaaS"
    )
    assert build_search_query("GST billing software", "india", append_saas=False) == (
        "GST billing software India"
    )
    assert build_search_query("B2B CRM software", "global", append_saas=True) == (
        "B2B CRM software SaaS"
    )
    assert build_search_query("B2B CRM software", "global", append_saas=False) == (
        "B2B CRM software"
    )
    # Does not duplicate words already present in category.
    assert build_search_query("Payment gateway for SaaS", "india", append_saas=True) == (
        "Payment gateway for SaaS India"
    )
    assert build_search_query("Payment gateway for SaaS", "india", append_saas=False) == (
        "Payment gateway for SaaS India"
    )
    with pytest.raises(ValueError, match="empty"):
        build_search_query("   ", "global")

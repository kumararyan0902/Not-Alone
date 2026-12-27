"""Offline registrable-domain normalization, query building, and auto collision detection."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from typing import Literal
from urllib.parse import urlsplit

import tldextract

Region = Literal["india", "global"]

# Strict offline Public Suffix List extractor (no HTTP fetches, no $HOME cache writes).
_EXTRACTOR = tldextract.TLDExtract(
    suffix_list_urls=(),
    fallback_to_snapshot=True,
    cache_dir=None,
)

_EXPLICIT_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):(?!\d+(?:/|$))")
_WORD_INDIA_RE = re.compile(r"\bindia\b", re.IGNORECASE)
_WORD_SAAS_RE = re.compile(r"\bsaas\b", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")

# Subdomains that wrap the main site/app without identifying a distinct product.
_TRANSPARENT_SUBDOMAINS: frozenset[str] = frozenset({"www", "m", "mobile", "app"})

# Subdomains whose pages are editorial/docs/support rather than distinct products.
# Any URL under these subdomains returns no product key (so blog/docs never trigger collisions).
_NON_PRODUCT_SUBDOMAINS: frozenset[str] = frozenset(
    {
        "blog",
        "blogs",
        "docs",
        "doc",
        "help",
        "support",
        "kb",
        "status",
        "community",
        "forum",
        "forums",
        "news",
        "press",
        "about",
        "careers",
        "jobs",
        "legal",
        "trust",
        "security",
        "academy",
        "learn",
        "developers",
        "developer",
        "events",
        "webinars",
        "partners",
        "resources",
        "info",
        "login",
        "signin",
        "signup",
        "auth",
        "account",
        "accounts",
        "my",
        "portal",
        "cdn",
        "static",
        "media",
        "assets",
    }
)

# Top-level path segments that are generic marketing/navigation/locale pages, not products.
_NON_PRODUCT_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "",
        "home",
        "index",
        "index.html",
        "pricing",
        "features",
        "about",
        "about-us",
        "company",
        "contact",
        "contact-us",
        "login",
        "signin",
        "signup",
        "register",
        "blog",
        "blogs",
        "docs",
        "doc",
        "help",
        "support",
        "kb",
        "faq",
        "faqs",
        "privacy",
        "privacy-policy",
        "terms",
        "terms-of-service",
        "legal",
        "security",
        "trust",
        "customers",
        "case-studies",
        "resources",
        "careers",
        "jobs",
        "press",
        "news",
        "newsroom",
        "demo",
        "book-demo",
        "request-demo",
        "free-trial",
        "download",
        "downloads",
        "integrations",
        "templates",
        "marketplace",
        "partners",
        "events",
        "webinars",
        "academy",
        "learn",
        "developers",
        "api",
        "overview",
        "en",
        "in",
        "us",
        "uk",
        "en-us",
        "en-in",
        "en-gb",
        "fr",
        "de",
        "es",
        "hi",
    }
)

# Container path prefixes where the *next* segment names the product (e.g. /software/jira).
_PRODUCT_CONTAINER_SEGMENTS: frozenset[str] = frozenset(
    {
        "product",
        "products",
        "software",
        "solutions",
        "solution",
        "platform",
        "apps",
        "tools",
        "suite",
        "modules",
    }
)


def _extract_host(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Domain or URL must not be empty.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("Domain or URL must not contain whitespace.")

    scheme_match = _EXPLICIT_SCHEME_RE.match(cleaned)
    if scheme_match:
        scheme = scheme_match.group(1).lower()
        if scheme not in {"http", "https"}:
            raise ValueError(f"Unsupported URL scheme: {scheme!r}.")
        to_parse = cleaned
    else:
        to_parse = f"https://{cleaned}"

    try:
        parsed = urlsplit(to_parse)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid URL or domain: {raw!r}.") from exc

    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}.")

    raw_host = (parsed.hostname or "").strip().rstrip(".")
    if not raw_host:
        raise ValueError("URL is missing a hostname.")

    # Convert internationalized domain names safely to lowercase ASCII punycode.
    try:
        host = raw_host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError(f"Invalid domain encoding: {raw!r}.") from exc

    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("Localhost is not a valid competitor domain.")

    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise ValueError("IP addresses are not valid competitor domains.")


def normalize_domain(raw: str) -> str:
    """Normalize a URL or bare domain to its lowercase registrable domain (handles ``.co.in``)."""
    host = _extract_host(raw)
    extracted = _EXTRACTOR(host)
    registrable = (extracted.top_domain_under_public_suffix or "").strip().lower()
    if not registrable or "." not in registrable:
        raise ValueError(f"Could not determine registrable domain for {raw!r}.")
    return registrable


def normalize_url_for_display(raw_url: str) -> str | None:
    """Validate an http(s) URL and return a clean string without fragment."""
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    # Confirm hostname maps to a valid registrable domain (drops IPs/localhost).
    try:
        normalize_domain(cleaned)
    except ValueError:
        return None
    path = parsed.path or "/"
    query = f"?{parsed.query}" if parsed.query else ""
    host = parsed.hostname.lower()
    port = f":{parsed.port}" if parsed.port and parsed.port not in {80, 443} else ""
    return f"{parsed.scheme.lower()}://{host}{port}{path}{query}"


def extract_product_key(url: str) -> tuple[str, str] | None:
    """Return ``(normalized_slug, display_label)`` for a product page/subdomain, else ``None``.

    Ignores transparent subdomains (``www``, ``m``, ``mobile``, ``app``) and non-product
    subdomains (``blog``, ``docs``, ``help``, ``support``, etc.).
    """
    cleaned = url.strip()
    if not cleaned:
        return None
    try:
        to_parse = cleaned if _EXPLICIT_SCHEME_RE.match(cleaned) else f"https://{cleaned}"
        parsed = urlsplit(to_parse)
        host = _extract_host(to_parse)
    except ValueError:
        return None

    extracted = _EXTRACTOR(host)
    if not extracted.top_domain_under_public_suffix:
        return None

    raw_labels = [lbl.lower() for lbl in extracted.subdomain.split(".") if lbl]
    if any(lbl in _NON_PRODUCT_SUBDOMAINS for lbl in raw_labels):
        return None

    product_labels = [lbl for lbl in raw_labels if lbl not in _TRANSPARENT_SUBDOMAINS]
    if product_labels:
        # Use the leftmost remaining label or joined product subdomain.
        slug = ".".join(product_labels)
        label = f"{slug}.{extracted.top_domain_under_public_suffix}"
        return (slug, label)

    segments = [seg.strip().lower() for seg in parsed.path.split("/") if seg.strip()]
    # Skip a leading locale segment like /en/ or /in/ or /en-us/.
    while segments and segments[0] in {"en", "in", "us", "uk", "en-us", "en-in", "en-gb"}:
        segments.pop(0)

    if not segments:
        return None

    first = segments[0]
    if first in _PRODUCT_CONTAINER_SEGMENTS:
        if len(segments) >= 2 and segments[1] not in _NON_PRODUCT_PATH_SEGMENTS:
            slug = segments[1]
            return (slug, f"/{first}/{slug}")
        return None

    if first in _NON_PRODUCT_PATH_SEGMENTS:
        return None

    return (first, f"/{first}")


def evaluate_multi_product(urls: Sequence[str]) -> tuple[bool, str | None]:
    """Flag domains automatically when 2+ distinct product subdomains/paths collide."""
    keys: dict[str, str] = {}
    for url in urls:
        extracted = extract_product_key(url)
        if extracted is None:
            continue
        slug, label = extracted
        if slug not in keys:
            keys[slug] = label

    if len(keys) >= 2:
        labels = [keys[k] for k in sorted(keys)][:4]
        reason = f"Multiple product subdomains/paths seen: {', '.join(labels)}"
        return (True, reason[:300])
    return (False, None)


def build_search_query(
    category: str,
    region: Region,
    *,
    append_saas: bool = True,
) -> str:
    """Build the search query text from a user category and target region."""
    cleaned = _WHITESPACE_RE.sub(" ", category).strip()
    if not cleaned:
        raise ValueError("Product category must not be empty.")
    if len(cleaned) > 120:
        raise ValueError("Product category must be 120 characters or fewer.")

    parts = [cleaned]
    if region == "india" and not _WORD_INDIA_RE.search(cleaned):
        parts.append("India")
    if append_saas and not _WORD_SAAS_RE.search(cleaned):
        parts.append("SaaS")
    return " ".join(parts)

"""Parse book listings from a books.toscrape.com category page."""

from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from fetcher.fetch_page import TIMEOUT_SECONDS, describe_status, fetch

DEFAULT_URL = "https://books.toscrape.com/catalogue/category/books/travel_2/index.html"
VALID_RATINGS = {"One", "Two", "Three", "Four", "Five"}


def _extract_title(link: Any) -> str | None:
    """Return the link's stripped title attribute, or None when missing or blank."""
    if link is None:
        return None
    title = link.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    return None


def _extract_url(link: Any, base_url: str) -> str | None:
    """Resolve the link's href against base_url, or return None if missing."""
    if link is None:
        return None
    href = link.get("href")
    if not isinstance(href, str) or not href.strip():
        return None
    return urljoin(base_url, href)


def _extract_price(card: Any) -> str | None:
    """Return raw text from p.price_color, or None when missing or blank."""
    price_tag = card.select_one("p.price_color")
    if price_tag is None:
        return None
    price_text = price_tag.get_text()
    return price_text if price_text.strip() else None


def _extract_rating(card: Any) -> str | None:
    """Return the valid rating word (One-Five) from p.star-rating, or None."""
    rating_tag = card.select_one("p.star-rating")
    if rating_tag is None:
        return None
    classes = rating_tag.get("class") or []
    matches = [cls for cls in classes if cls != "star-rating" and cls in VALID_RATINGS]
    return matches[0] if len(matches) == 1 else None


def _extract_availability(card: Any) -> str | None:
    """Return collapsed text from p.availability, or None when missing or blank."""
    availability_tag = card.select_one("p.availability")
    if availability_tag is None:
        return None
    cleaned = re.sub(r"\s+", " ", availability_tag.get_text()).strip()
    return cleaned or None


def parse_books(html: str, base_url: str) -> list[dict[str, str | None]]:
    """Extract raw book dictionaries from each article.product_pod in page order."""
    soup = BeautifulSoup(html, "html.parser")
    books: list[dict[str, str | None]] = []

    for card in soup.select("article.product_pod"):
        link = card.select_one("h3 a")
        books.append(
            {
                "title": _extract_title(link),
                "price": _extract_price(card),
                "rating": _extract_rating(card),
                "url": _extract_url(link, base_url),
                "availability": _extract_availability(card),
            }
        )

    return books


def _origin_key(url: str) -> tuple[str, str, int] | None:
    """Return normalized ``(scheme, hostname, effective_port)`` for an HTTP(S) URL."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"} or not parts.hostname:
        return None
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    return (scheme, parts.hostname.lower(), effective_port)


def extract_next_page_url(html: str, base_url: str) -> str | None:
    """Return the normalized same-origin ``next`` pagination URL, or ``None``.

    Looks for ``li.next a`` (used by books.toscrape.com) and falls back to
    ``a[rel~="next"]``. Cross-origin, non-HTTP(S), malformed, or whitespace-containing
    links are rejected by returning ``None``. Fragments are stripped.
    """
    base_origin = _origin_key(base_url)
    if base_origin is None:
        return None

    soup = BeautifulSoup(html, "html.parser")
    next_link = soup.select_one("li.next a") or soup.select_one('a[rel~="next"]')
    if next_link is None:
        return None
    href = next_link.get("href")
    if not isinstance(href, str) or not href.strip():
        return None

    resolved = urljoin(base_url, href.strip())
    if re.search(r"\s", resolved):
        return None
    candidate_origin = _origin_key(resolved)
    if candidate_origin is None or candidate_origin != base_origin:
        return None

    parts = urlsplit(resolved)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


def main(argv: list[str] | None = None) -> int:
    """Fetch a category page, print parsed books as JSON, and return an exit code."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Fetch a category page and output parsed book listings as JSON."
    )
    parser.add_argument(
        "url",
        nargs="?",
        default=DEFAULT_URL,
        help=f"Category page URL to fetch (default: {DEFAULT_URL})",
    )
    args = parser.parse_args(argv)

    # Catch Timeout before ConnectionError because ConnectTimeout inherits from both.
    try:
        response = fetch(args.url)
    except requests.Timeout as exc:
        print(
            f"Request timed out after {TIMEOUT_SECONDS} seconds: {exc}",
            file=sys.stderr,
        )
        return 2
    except requests.ConnectionError as exc:
        print(f"Connection error while fetching {args.url}: {exc}", file=sys.stderr)
        return 2
    except requests.RequestException as exc:
        print(f"Request failed for {args.url}: {exc}", file=sys.stderr)
        return 2

    if response.status_code != 200:
        label = describe_status(response.status_code)
        print(
            f"Unexpected HTTP status for {response.url}: {response.status_code} {label}",
            file=sys.stderr,
        )
        return 1

    books = parse_books(response.text, response.url)
    print(f"Books found: {len(books)}", file=sys.stderr)

    if not books:
        print(f"No books found at {response.url}", file=sys.stderr)
        return 3

    print(json.dumps(books, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

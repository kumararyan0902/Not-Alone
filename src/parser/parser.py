"""HTML parsers for extracting structured product, price, and review records."""

from __future__ import annotations

from typing import Any


def parse_product_list(html: str, base_url: str = "") -> list[dict[str, Any]]:
    """Parse a listing page into raw product dictionaries.

    Args:
        html: Raw HTML string of a category or search results page.
        base_url: Base URL used to resolve relative product links.

    Returns:
        List of raw product dicts containing fields like title, price, rating, and URL.
    """
    # TODO: Parse ``html`` using BeautifulSoup with the "lxml" parser.
    # TODO: Extract product cards (e.g., from books.toscrape.com) into raw dictionaries.
    # TODO: Resolve relative product URLs against ``base_url``.
    raise NotImplementedError("TODO: Implement parse_product_list")


def parse_product_detail(html: str, url: str = "") -> dict[str, Any]:
    """Parse a single product detail page into a raw dictionary.

    Args:
        html: Raw HTML string of the product page.
        url: Source URL of the product page.

    Returns:
        Dictionary of raw product attributes (title, price, availability, description, etc.).
    """
    # TODO: Extract detailed product metadata using BeautifulSoup/lxml selectors.
    # TODO: Handle missing optional elements gracefully without crashing.
    raise NotImplementedError("TODO: Implement parse_product_detail")


def parse_reviews(html: str) -> list[dict[str, Any]]:
    """Extract raw customer review entries from a product page's HTML.

    Args:
        html: Raw HTML string containing customer reviews.

    Returns:
        List of raw review dicts (e.g., reviewer, rating, text, date).
    """
    # TODO: Locate review elements in the DOM and extract text, rating, and metadata.
    # TODO: Return an empty list if the page has no reviews.
    raise NotImplementedError("TODO: Implement parse_reviews")

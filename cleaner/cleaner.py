"""Data cleaning and normalization functions for parsed product and review records."""

from __future__ import annotations

from typing import Any


def clean_price(raw_price: str) -> tuple[float | None, str | None]:
    """Parse a raw price string into a numeric amount and ISO currency code.

    Args:
        raw_price: Raw scraped price string (e.g., ``"£51.77"`` or ``"$19.99"``).

    Returns:
        A ``(amount, currency)`` tuple, with ``None`` values if parsing fails.
    """
    # TODO: Strip whitespace and stray encoding artifacts (e.g., non-breaking spaces).
    # TODO: Detect currency symbols/codes (GBP, USD, EUR, etc.) and convert amount to float.
    raise NotImplementedError("TODO: Implement clean_price")


def clean_product_record(raw_product: dict[str, Any], country: str) -> dict[str, Any]:
    """Normalize and validate a single raw product dictionary.

    Args:
        raw_product: Uncleaned product dictionary returned by the parser.
        country: ISO country code associated with the scrape.

    Returns:
        A cleaned product dictionary ready for database storage.
    """
    # TODO: Trim/normalize text fields (title, availability, description).
    # TODO: Normalize price via clean_price and convert text ratings (e.g., "Three") to int.
    # TODO: Attach normalized country code and handle missing/invalid values.
    raise NotImplementedError("TODO: Implement clean_product_record")


def clean_review_record(raw_review: dict[str, Any]) -> dict[str, Any]:
    """Normalize and validate a single raw review dictionary.

    Args:
        raw_review: Uncleaned review dictionary returned by the parser.

    Returns:
        A cleaned review dictionary ready for storage and sentiment analysis.
    """
    # TODO: Clean whitespace/HTML remnants from review text.
    # TODO: Normalize rating scale and parse review dates into ISO-8601 format.
    raise NotImplementedError("TODO: Implement clean_review_record")

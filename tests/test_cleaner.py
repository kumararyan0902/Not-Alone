"""Unit test stubs for src.cleaner.cleaner."""

from __future__ import annotations


def test_clean_price_parses_currency_and_amount() -> None:
    """Verify that raw price strings convert to numeric amount and currency code."""
    # TODO: Test currency symbols such as "£51.77", "$19.99", and invalid inputs.
    pass


def test_clean_product_record_normalizes_fields() -> None:
    """Verify that raw product dicts are trimmed, typed, and tagged with country."""
    # TODO: Pass a raw product dict with messy whitespace/ratings and assert cleaned output.
    pass


def test_clean_review_record_normalizes_text_and_date() -> None:
    """Verify that raw review dicts have cleaned text and normalized dates."""
    # TODO: Pass a raw review dict and assert expected cleaned fields.
    pass

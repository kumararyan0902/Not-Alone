"""Unit test stubs for parser.parser."""

from __future__ import annotations

import pytest


@pytest.mark.skip(reason="stub not implemented (planned parser.parser module)")
def test_parse_product_list_extracts_items() -> None:
    """Verify that listing HTML is parsed into expected product records."""
    # TODO: Load a sample listing HTML fixture and assert parsed product fields.
    pass


@pytest.mark.skip(reason="stub not implemented (planned parser.parser module)")
def test_parse_product_detail_extracts_fields() -> None:
    """Verify that product detail HTML yields title, price, and metadata."""
    # TODO: Load a sample product detail HTML fixture and assert extracted fields.
    pass


@pytest.mark.skip(reason="stub not implemented (planned parser.parser module)")
def test_parse_reviews_handles_empty_html() -> None:
    """Verify that pages without reviews return an empty list."""
    # TODO: Call parse_reviews with HTML containing no reviews and assert result == [].
    pass

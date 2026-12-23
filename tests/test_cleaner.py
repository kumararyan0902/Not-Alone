"""Offline unit tests for cleaner.cleaner."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from cleaner.cleaner import (
    clean_price,
    clean_product_record,
    clean_products,
    clean_rating,
    clean_review_record,
    deduplicate_products,
    main,
)


@pytest.mark.parametrize(
    ("raw_price", "expected"),
    [
        ("£51.77", (51.77, "GBP")),
        ("  £ 45.17\n", (45.17, "GBP")),
        ("Â£51.77", (51.77, "GBP")),
        ("â‚¬19.99", (19.99, "EUR")),
        ("â‚¹1,499", (1499.0, "INR")),
        ("$1,234.56", (1234.56, "USD")),
        ("US$19.99", (19.99, "USD")),
        ("CA$25", (25.0, "CAD")),
        ("AU$30.50", (30.5, "AUD")),
        ("1.234,56 EUR", (1234.56, "EUR")),
        ("51,77 GBP", (51.77, "GBP")),
        ("1,299", (1299.0, None)),
        ("51.77", (51.77, None)),
        ("₹1,499", (1499.0, "INR")),
        ("Rs. 500", (500.0, "INR")),
        ("Price: £9.99", (9.99, "GBP")),
        ("0", (0.0, None)),
        ("£0.00", (0.0, "GBP")),
        (51.77, (51.77, None)),
        (51, (51.0, None)),
        ("\ufeffÂ\xa0£12.50", (12.5, "GBP")),
        ("Â £12.50", (12.5, "GBP")),
        ("¥2,500", (2500.0, "JPY")),
        ("Â¥2,500", (2500.0, "JPY")),
    ],
)
def test_clean_price_valid_inputs(
    raw_price: Any,
    expected: tuple[float | None, str | None],
) -> None:
    assert clean_price(raw_price) == expected


@pytest.mark.parametrize(
    "raw_price",
    [
        "500 hours",
        None,
        "",
        "   ",
        "free",
        "N/A",
        "-£5.00",
        "-5.00",
        "£10 - £20",
        "£10 / $12",
        "1.2.3",
        "51.77xyz",
        "10 20",
        "12,3456",
        "£",
        "USD N/A",
        "call for price 123",
        "10GBP20",
        True,
        False,
        float("nan"),
        float("inf"),
        float("-inf"),
        -10.0,
        [],
        {},
    ],
)
def test_clean_price_invalid_inputs_return_none_tuple(raw_price: Any) -> None:
    assert clean_price(raw_price) == (None, None)


@pytest.mark.parametrize(
    ("raw_rating", "expected"),
    [
        ("One", 1),
        ("Two", 2),
        ("Three", 3),
        ("Four", 4),
        ("Five", 5),
        ("  two ", 2),
        ("1", 1),
        ("2", 2),
        ("3", 3),
        ("4", 4),
        ("5", 5),
        (1, 1),
        (2, 2),
        (3, 3),
        (4, 4),
        (5, 5),
        (3.0, 3),
    ],
)
def test_clean_rating_valid_inputs(raw_rating: Any, expected: int) -> None:
    assert clean_rating(raw_rating) == expected


@pytest.mark.parametrize(
    "raw_rating",
    ["Six", "Zero", 0, 6, 3.5, float("nan"), float("inf"), True, False, None, "", {}],
)
def test_clean_rating_invalid_inputs_return_none(raw_rating: Any) -> None:
    assert clean_rating(raw_rating) is None


def test_clean_product_record_normalizes_phase2_record() -> None:
    raw = {
        "title": "  Full Moon over Noah’s\xa0Ark \n",
        "price": "  £45.17\n",
        "rating": "Two",
        "url": "  HTTPS://Books.ToScrape.COM/Catalogue/Noah_1/index.html?Ref=Top#reviews ",
        "category": "  Travel  ",
        "availability": "  In stock \t (19 available) ",
    }

    cleaned = clean_product_record(raw, "gb")

    assert cleaned == {
        "title": "Full Moon over Noah’s Ark",
        "price": 45.17,
        "currency": "GBP",
        "rating": 2,
        "url": "https://books.toscrape.com/Catalogue/Noah_1/index.html?Ref=Top",
        "category": "Travel",
        "availability": "In stock (19 available)",
        "country": "GB",
    }


def test_clean_product_record_currency_fallback_and_precedence() -> None:
    fallback = clean_product_record({"price": "51.77", "currency": "gbp"}, "uk")
    assert fallback["price"] == 51.77
    assert fallback["currency"] == "GBP"
    assert fallback["country"] == "UK"

    precedence = clean_product_record({"price": "£51.77", "currency": "USD"}, "GB")
    assert precedence["price"] == 51.77
    assert precedence["currency"] == "GBP"

    missing_price = clean_product_record({"price": "free", "currency": "USD"}, "US")
    assert missing_price["price"] is None
    assert missing_price["currency"] is None


@pytest.mark.parametrize(
    "bad_url",
    ["javascript:alert(1)", "not-a-url", "https://example.com bad"],
)
def test_clean_product_record_rejects_invalid_urls(bad_url: str) -> None:
    cleaned = clean_product_record({"url": bad_url}, "GB")
    assert cleaned["url"] is None


@pytest.mark.parametrize("country", ["", "   ", None])
def test_clean_product_record_blank_or_none_country(country: Any) -> None:
    cleaned = clean_product_record({"title": "Sample"}, country)
    assert cleaned["country"] is None


def test_clean_product_record_whitespace_fields_become_none() -> None:
    cleaned = clean_product_record(
        {
            "title": "   ",
            "price": "   ",
            "rating": "   ",
            "url": "   ",
            "category": "\t\n",
            "availability": " ",
        },
        "GB",
    )
    assert cleaned == {
        "title": None,
        "price": None,
        "currency": None,
        "rating": None,
        "url": None,
        "category": None,
        "availability": None,
        "country": "GB",
    }


@pytest.mark.parametrize("bad_input", [None, "oops", 123, []])
def test_clean_product_record_handles_non_mapping_inputs(bad_input: Any) -> None:
    cleaned = clean_product_record(bad_input, "gb")
    assert cleaned == {
        "title": None,
        "price": None,
        "currency": None,
        "rating": None,
        "url": None,
        "category": None,
        "availability": None,
        "country": "GB",
    }


def test_clean_review_record_dates_ratings_and_broken_inputs() -> None:
    date_only = clean_review_record(
        {
            "reviewer": "  Ada\xa0Lovelace ",
            "rating": "Five",
            "text": "  Great\nbook!  ",
            "reviewed_at": "2026-12-23",
        }
    )
    assert date_only == {
        "reviewer": "Ada Lovelace",
        "rating": 5,
        "text": "Great book!",
        "reviewed_at": "2026-12-23",
    }

    utc_ts = clean_review_record({"reviewed_at": "2026-12-23T15:54:56Z"})
    assert utc_ts["reviewed_at"] == "2026-12-23T15:54:56+00:00"

    offset_ts = clean_review_record({"reviewed_at": "2026-12-23T15:54:56+05:30"})
    assert offset_ts["reviewed_at"] == "2026-12-23T15:54:56+05:30"

    invalid = clean_review_record(
        {
            "reviewer": "   ",
            "rating": "Six",
            "text": "\t ",
            "reviewed_at": "yesterday",
        }
    )
    assert invalid == {
        "reviewer": None,
        "rating": None,
        "text": None,
        "reviewed_at": None,
    }

    assert clean_review_record("not-a-dict") == {
        "reviewer": None,
        "rating": None,
        "text": None,
        "reviewed_at": None,
    }


def test_deduplicate_products_rules_and_order() -> None:
    first = {"url": "https://example.com/a", "title": "First Title", "country": "GB"}
    dup_same_country = {
        "url": "https://example.com/a",
        "title": "Second Title",
        "country": "GB",
    }
    same_url_other_country = {
        "url": "https://example.com/a",
        "title": "First Title US",
        "country": "US",
    }
    title_first = {"url": None, "title": "Dune", "country": "GB"}
    title_dup = {"url": None, "title": "dune", "country": "GB"}
    empty_one = {"url": None, "title": None, "country": "GB"}
    empty_two = {"url": None, "title": None, "country": "GB"}

    items = [
        first,
        dup_same_country,
        same_url_other_country,
        title_first,
        title_dup,
        empty_one,
        empty_two,
    ]

    deduped = deduplicate_products(items)
    assert deduped == [first, same_url_other_country, title_first]

    kept_empties = deduplicate_products(items, drop_unidentifiable=False)
    assert kept_empties == [
        first,
        same_url_other_country,
        title_first,
        empty_one,
        empty_two,
    ]


def test_clean_products_fragment_dedupe_and_keep_duplicates() -> None:
    raw = [
        {
            "title": "First",
            "price": "£10.00",
            "rating": "One",
            "url": "https://EXAMPLE.com/book#top",
        },
        {
            "title": "Second",
            "price": "£12.00",
            "rating": "Two",
            "url": "https://example.com/book#reviews",
        },
        {"title": "   ", "price": "free", "rating": "Six", "url": "bad"},
    ]

    deduped = clean_products(raw, "GB")
    assert len(deduped) == 1
    assert deduped[0]["title"] == "First"
    assert deduped[0]["url"] == "https://example.com/book"

    kept_dups = clean_products(raw, "GB", deduplicate=False)
    assert len(kept_dups) == 2
    assert [r["title"] for r in kept_dups] == ["First", "Second"]

    kept_all = clean_products(raw, "GB", deduplicate=False, drop_unidentifiable=False)
    assert len(kept_all) == 3


def test_main_reads_input_file_and_prints_cleaned_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    input_file = tmp_path / "raw_books.json"
    payload = [
        {
            "title": "Valid Book",
            "price": "  Â£51.77\n",
            "rating": "Two",
            "url": "https://BOOKS.TOSCRAPE.COM/book_1/index.html#frag",
        },
        {
            "title": "Duplicate Book",
            "price": "£99.00",
            "rating": "Five",
            "url": "https://books.toscrape.com/book_1/index.html",
        },
        {"title": "   ", "price": "free", "rating": "Six", "url": "not-a-url"},
    ]
    input_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    exit_code = main(["--input", str(input_file)])
    captured = capsys.readouterr()

    assert exit_code == 0
    cleaned = json.loads(captured.out)
    assert len(cleaned) == 1
    assert cleaned[0]["title"] == "Valid Book"
    assert cleaned[0]["price"] == 51.77
    assert cleaned[0]["currency"] == "GBP"
    assert cleaned[0]["rating"] == 2
    assert cleaned[0]["url"] == "https://books.toscrape.com/book_1/index.html"
    assert cleaned[0]["country"] == "GB"
    assert "Input records: 3 | Cleaned records: 1 | Dropped: 2" in captured.err


def test_main_reads_stdin_and_supports_keep_duplicates(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    payload = [
        {"title": "A", "price": "£5.00", "rating": "Three", "url": "https://example.com/1"},
        {"title": "B", "price": "£6.00", "rating": "Four", "url": "https://example.com/1"},
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))

    exit_code = main(["--country", "us", "--keep-duplicates"])
    captured = capsys.readouterr()

    assert exit_code == 0
    cleaned = json.loads(captured.out)
    assert len(cleaned) == 2
    assert all(item["country"] == "US" for item in cleaned)
    assert "Input records: 2 | Cleaned records: 2 | Dropped: 0" in captured.err


def test_main_accepts_empty_list(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))

    exit_code = main([])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert json.loads(captured.out) == []
    assert "Input records: 0 | Cleaned records: 0 | Dropped: 0" in captured.err


def test_main_returns_1_on_missing_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "does_not_exist.json"

    exit_code = main(["--input", str(missing)])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert captured.err.strip() != ""
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("raw_text", ["{not valid json", '{"key": "value"}'])
def test_main_returns_1_on_invalid_or_non_list_json(
    raw_text: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(raw_text))

    exit_code = main([])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert captured.err.strip() != ""
    assert "Traceback" not in captured.err

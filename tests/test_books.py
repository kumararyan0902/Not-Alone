"""Tests for parser.books."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import requests

from fetcher.fetch_page import fetch
from parser.books import DEFAULT_URL, extract_next_page_url, main, parse_books

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> str:
    """Read a hand-written HTML fixture from tests/fixtures/."""
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def make_response(url: str, status_code: int, html: str) -> requests.Response:
    """Create a real requests.Response object for offline CLI tests."""
    response = requests.Response()
    response.status_code = status_code
    response.url = url
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    response._content = html.encode("utf-8")
    response.encoding = "utf-8"
    return response


def test_extract_next_page_url_same_origin_rules() -> None:
    base = "https://books.toscrape.com/catalogue/category/books/fiction_10/index.html"
    assert (
        extract_next_page_url(
            '<ul class="pager"><li class="next"><a href="page-2.html#top">next</a></li></ul>',
            base,
        )
        == "https://books.toscrape.com/catalogue/category/books/fiction_10/page-2.html"
    )
    assert (
        extract_next_page_url(
            '<a rel="next" href="https://BOOKS.TOSCRAPE.COM:443/catalogue/page-2.html">Next</a>',
            base,
        )
        == "https://books.toscrape.com:443/catalogue/page-2.html"
    )
    assert extract_next_page_url("<p>No pagination</p>", base) is None
    assert extract_next_page_url('<li class="next"><a href="   ">next</a></li>', base) is None
    # Reject cross-origin host, protocol-relative cross-origin, scheme downgrade, and JS URL.
    assert extract_next_page_url('<li class="next"><a href="https://evil.example/page-2.html">next</a></li>', base) is None
    assert extract_next_page_url('<li class="next"><a href="//evil.example/page-2.html">next</a></li>', base) is None
    assert extract_next_page_url('<li class="next"><a href="http://books.toscrape.com/page-2.html">next</a></li>', base) is None
    assert extract_next_page_url('<li class="next"><a href="javascript:void(0)">next</a></li>', base) is None


def test_parse_books_two_complete_books_in_order() -> None:
    html = load_fixture("books_complete.html")
    books = parse_books(html, DEFAULT_URL)

    assert books == [
        {
            "title": "It's Only the Himalayas",
            "price": "£45.17",
            "rating": "Two",
            "url": "https://books.toscrape.com/catalogue/its-only-the-himalayas_981/index.html",
            "availability": None,
        },
        {
            "title": "Full Moon over Noah’s Ark",
            "price": "£49.43",
            "rating": "Four",
            "url": "https://books.toscrape.com/catalogue/full-moon-over-noahs-ark_811/index.html",
            "availability": None,
        },
    ]


def test_parse_books_resolves_relative_urls() -> None:
    html = load_fixture("books_relative_urls.html")
    base_url = "https://example.com/catalogue/category/index.html"

    books = parse_books(html, base_url)

    assert [book["url"] for book in books] == [
        "https://example.com/catalogue/other-book_101/index.html",
        "https://example.com/catalogue/category/sibling-book_202/index.html",
    ]


def test_parse_books_missing_price_sets_only_price_to_none() -> None:
    html = load_fixture("books_missing_price.html")
    base_url = "https://example.com/books/index.html"

    books = parse_books(html, base_url)

    assert books == [
        {
            "title": "Book Without Price",
            "price": None,
            "rating": "One",
            "url": "https://example.com/books/no-price_1/index.html",
            "availability": None,
        }
    ]


def test_parse_books_missing_and_unknown_rating_give_none() -> None:
    html = load_fixture("books_rating_cases.html")
    base_url = "https://example.com/books/index.html"

    books = parse_books(html, base_url)

    assert books[0]["rating"] is None
    assert books[1]["rating"] is None


def test_parse_books_duplicate_valid_ratings_give_none() -> None:
    html = """
    <article class="product_pod">
      <p class="star-rating Two Four"></p>
      <h3><a href="book_1/index.html" title="Dual Rating Book">Dual...</a></h3>
      <p class="price_color">£10.00</p>
    </article>
    """
    books = parse_books(html, "https://example.com/books/index.html")

    assert books[0]["rating"] is None


def test_parse_books_whitespace_title_and_price_give_none() -> None:
    html = """
    <article class="product_pod">
      <p class="star-rating Three"></p>
      <h3><a href="book_2/index.html" title="   ">Fallback text</a></h3>
      <p class="price_color">   </p>
    </article>
    """
    books = parse_books(html, "https://example.com/books/index.html")

    assert books == [
        {
            "title": None,
            "price": None,
            "rating": "Three",
            "url": "https://example.com/books/book_2/index.html",
            "availability": None,
        }
    ]


def test_parse_books_missing_title_attribute_and_missing_link() -> None:
    html = load_fixture("books_link_cases.html")
    base_url = "https://example.com/books/index.html"

    books = parse_books(html, base_url)

    assert books == [
        {
            "title": None,
            "price": "£18.25",
            "rating": "Two",
            "url": "https://example.com/books/missing-title_1/index.html",
            "availability": None,
        },
        {
            "title": None,
            "price": "£22.99",
            "rating": "Five",
            "url": None,
            "availability": None,
        },
    ]


def test_parse_books_empty_unrelated_and_broken_html() -> None:
    assert parse_books("", DEFAULT_URL) == []
    assert parse_books(load_fixture("books_unrelated.html"), DEFAULT_URL) == []

    broken_books = parse_books(load_fixture("books_broken.html"), DEFAULT_URL)
    assert isinstance(broken_books, list)
    assert len(broken_books) >= 1
    assert broken_books[0]["title"] == "Broken Markup Book"


def test_main_returns_0_and_prints_valid_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    html = load_fixture("books_complete.html")
    monkeypatch.setattr(
        "parser.books.fetch",
        lambda url: make_response(url, 200, html),
    )

    exit_code = main([DEFAULT_URL])
    captured = capsys.readouterr()

    assert exit_code == 0
    parsed = json.loads(captured.out)
    assert len(parsed) == 2
    assert parsed[0]["price"] == "£45.17"
    assert "2" in captured.err


def test_main_returns_1_on_404(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "parser.books.fetch",
        lambda url: make_response(url, 404, "<h1>Not Found</h1>"),
    )

    exit_code = main([DEFAULT_URL])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert captured.out == ""
    assert "404 Not Found" in captured.err


@pytest.mark.parametrize(
    "error",
    [
        requests.Timeout("read timed out"),
        requests.ConnectionError("connection failed"),
    ],
)
def test_main_returns_2_on_request_errors(
    error: requests.RequestException,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def raise_error(url: str) -> requests.Response:
        raise error

    monkeypatch.setattr("parser.books.fetch", raise_error)

    exit_code = main([DEFAULT_URL])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert captured.out == ""
    assert captured.err.strip() != ""
    assert "Traceback" not in captured.err


def test_main_returns_3_on_200_with_no_books(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    html = load_fixture("books_unrelated.html")
    monkeypatch.setattr(
        "parser.books.fetch",
        lambda url: make_response(url, 200, html),
    )

    exit_code = main([DEFAULT_URL])
    captured = capsys.readouterr()

    assert exit_code == 3
    assert captured.out == ""
    assert "0" in captured.err


def test_main_returns_2_on_invalid_url(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def raise_invalid_url(url: str) -> requests.Response:
        raise requests.exceptions.MissingSchema("Invalid URL")

    monkeypatch.setattr("parser.books.fetch", raise_invalid_url)

    exit_code = main(["not-a-url"])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert captured.out == ""
    assert "Traceback" not in captured.err


def test_parse_books_extracts_availability() -> None:
    html = """
    <article class="product_pod">
      <p class="star-rating Four"></p>
      <h3><a href="a/index.html" title="Book A">Book A</a></h3>
      <p class="price_color">£12.00</p>
      <p class="instock availability">
        <i class="icon-ok"></i>
        In stock
      </p>
    </article>
    <article class="product_pod">
      <p class="star-rating Three"></p>
      <h3><a href="b/index.html" title="Book B">Book B</a></h3>
      <p class="price_color">£15.00</p>
      <p class="outofstock availability">Out
        of   stock</p>
    </article>
    <article class="product_pod">
      <p class="star-rating Two"></p>
      <h3><a href="c/index.html" title="Book C">Book C</a></h3>
      <p class="price_color">£9.00</p>
      <p class="instock availability">   </p>
    </article>
    """
    books = parse_books(html, "https://books.toscrape.com/catalogue/index.html")
    assert [book["availability"] for book in books] == [
        "In stock",
        "Out of stock",
        None,
    ]


@pytest.mark.live
def test_live_default_url_parses_11_books() -> None:
    response = fetch(DEFAULT_URL)
    books = parse_books(response.text, response.url)

    assert response.status_code == 200
    assert len(books) == 11
    for book in books:
        assert set(book.keys()) == {"title", "price", "rating", "url", "availability"}
        assert all(value is not None for value in book.values())
        assert book["price"].startswith("£")

"""Data cleaning, normalization, and deduplication for scraped records."""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
from datetime import date, datetime
import json
import math
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import urlsplit, urlunsplit

RATING_MAP: dict[str, int] = {
    "One": 1,
    "Two": 2,
    "Three": 3,
    "Four": 4,
    "Five": 5,
}

_MOJIBAKE_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("\ufeff", ""),
    ("Â\xa0", " "),
    ("\xa0", " "),
    ("Â£", "£"),
    ("Â¥", "¥"),
    ("â‚¬", "€"),
    ("â‚¹", "₹"),
)
_STRAY_A_PATTERN = re.compile(r"Â(?=\s*[£¥€₹$\d])")
_WHITESPACE_PATTERN = re.compile(r"\s+")

_NON_PRICE_TOKENS = {
    "free",
    "n/a",
    "na",
    "none",
    "null",
    "-",
    "--",
    "tbd",
    "unknown",
    "out of stock",
    "call for price",
}

_CURRENCY_MAP: dict[str, str] = {
    "us$": "USD",
    "ca$": "CAD",
    "au$": "AUD",
    "usd": "USD",
    "cad": "CAD",
    "aud": "AUD",
    "gbp": "GBP",
    "eur": "EUR",
    "inr": "INR",
    "jpy": "JPY",
    "rs.": "INR",
    "rs": "INR",
    "£": "GBP",
    "€": "EUR",
    "₹": "INR",
    "¥": "JPY",
    "$": "USD",
}

# Longest-first matching avoids double-counting "US$" as both "US$" and "$",
# and alphabetic boundaries prevent "rs" from matching inside words like "hours".
_CURRENCY_PATTERN = re.compile(
    r"(?<![A-Za-z])(?:US\$|CA\$|AU\$|USD|CAD|AUD|GBP|EUR|INR|JPY|RS\.|RS)(?![A-Za-z])|[£€₹¥$]",
    re.IGNORECASE,
)

_PRICE_LABEL_PATTERN = re.compile(r"^price\s*:\s*", re.IGNORECASE)
_NUMERIC_CHARS_PATTERN = re.compile(r"^[0-9.,]+$")
_THOUSANDS_ONLY_COMMA_PATTERN = re.compile(r"^\d{1,3}(,\d{3})+$")
_DECIMAL_ONLY_COMMA_PATTERN = re.compile(r"^\d+,\d{1,2}$")
_FINAL_NUMBER_PATTERN = re.compile(r"^\d+(\.\d+)?$")
_ISO_CURRENCY_PATTERN = re.compile(r"^[A-Za-z]{3}$")
_RATING_DIGIT_PATTERN = re.compile(r"^[1-5]$")
_DATE_ONLY_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _normalize_mojibake(text: str) -> str:
    """Fix common UTF-8/Latin-1 decoding artifacts and BOM characters."""
    for bad, good in _MOJIBAKE_REPLACEMENTS:
        text = text.replace(bad, good)
    return _STRAY_A_PATTERN.sub("", text)


def _clean_text(value: Any) -> str | None:
    """Clean mojibake artifacts and collapse whitespace; return None if empty."""
    if not isinstance(value, str):
        return None
    cleaned = _WHITESPACE_PATTERN.sub(" ", _normalize_mojibake(value)).strip()
    return cleaned if cleaned else None


def _clean_url(value: Any) -> str | None:
    """Normalize an HTTP(S) URL by lowercasing scheme/host and dropping fragments."""
    url = _clean_text(value)
    if url is None or _WHITESPACE_PATTERN.search(url):
        return None
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"} or not parts.netloc:
        return None
    return urlunsplit((scheme, parts.netloc.lower(), parts.path, parts.query, ""))


def _clean_iso_date(value: Any) -> str | None:
    """Parse an ISO-8601 date or timestamp string, preserving date-only format."""
    text = _clean_text(value)
    if text is None:
        return None
    try:
        if _DATE_ONLY_PATTERN.match(text):
            return date.fromisoformat(text).isoformat()
        return datetime.fromisoformat(text).isoformat()
    except ValueError:
        return None


def clean_rating(raw_rating: Any) -> int | None:
    """Normalize a rating word (``One``-``Five``) or integer ``1``-``5``."""
    if raw_rating is None or isinstance(raw_rating, bool):
        return None
    if isinstance(raw_rating, int):
        return raw_rating if 1 <= raw_rating <= 5 else None
    if isinstance(raw_rating, float):
        if math.isfinite(raw_rating) and raw_rating.is_integer():
            value = int(raw_rating)
            return value if 1 <= value <= 5 else None
        return None
    if isinstance(raw_rating, str):
        text = raw_rating.strip()
        mapped = RATING_MAP.get(text.title())
        if mapped is not None:
            return mapped
        if _RATING_DIGIT_PATTERN.match(text):
            return int(text)
    return None


def clean_price(raw_price: Any) -> tuple[float | None, str | None]:
    """Parse a raw price into ``(amount, currency)`` or ``(None, None)`` on failure.

    Rules:
        - Ambiguous bare ``$`` defaults to ``"USD"``.
        - Non-numeric labels such as ``"free"`` and ``"N/A"`` return ``(None, None)``.
        - Conflicting currencies (e.g., ``"£10 / $12"``) return ``(None, None)``.
        - Any failed numeric parse returns ``(None, None)`` rather than keeping a
          dangling currency code.
    """
    if raw_price is None or isinstance(raw_price, bool):
        return (None, None)
    if isinstance(raw_price, (int, float)):
        if math.isfinite(raw_price) and raw_price >= 0:
            return (round(float(raw_price), 2), None)
        return (None, None)
    if not isinstance(raw_price, str):
        return (None, None)

    text = _WHITESPACE_PATTERN.sub(" ", _normalize_mojibake(raw_price)).strip()
    if not text or text.lower() in _NON_PRICE_TOKENS:
        return (None, None)

    text = _PRICE_LABEL_PATTERN.sub("", text).strip()
    if not text or text.lower() in _NON_PRICE_TOKENS:
        return (None, None)

    currencies: set[str] = set()

    def _consume_currency(match: re.Match[str]) -> str:
        currencies.add(_CURRENCY_MAP[match.group(0).lower()])
        return " "

    remainder = _CURRENCY_PATTERN.sub(_consume_currency, text).strip()
    if len(currencies) > 1:
        return (None, None)
    currency = next(iter(currencies), None)

    # Reject empty strings, signs, ranges, slashes, internal spaces, and stray text.
    if not remainder or not _NUMERIC_CHARS_PATTERN.match(remainder):
        return (None, None)

    num = remainder
    has_comma = "," in num
    has_dot = "." in num

    if has_comma and has_dot:
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    elif has_comma:
        if _THOUSANDS_ONLY_COMMA_PATTERN.match(num):
            num = num.replace(",", "")
        elif _DECIMAL_ONLY_COMMA_PATTERN.match(num):
            num = num.replace(",", ".")
        else:
            return (None, None)

    if not _FINAL_NUMBER_PATTERN.match(num):
        return (None, None)

    value = float(num)
    if not math.isfinite(value) or value < 0:
        return (None, None)

    return (round(value, 2), currency)


def clean_product_record(raw_product: Any, country: str) -> dict[str, Any]:
    """Normalize and validate a single raw product dictionary.

    Args:
        raw_product: Uncleaned product mapping returned by the parser. Non-mappings
            are treated as empty dicts so batch cleaning never crashes.
        country: Country code associated with the scrape (uppercased, not remapped).

    Returns:
        A cleaned 8-key product dictionary ready for storage.
    """
    record: Mapping[str, Any] = raw_product if isinstance(raw_product, Mapping) else {}
    cleaned_country = _clean_text(country)
    norm_country = cleaned_country.upper() if cleaned_country else None

    price, currency = clean_price(record.get("price"))
    if price is not None and currency is None:
        raw_cur = _clean_text(record.get("currency"))
        if raw_cur is not None and _ISO_CURRENCY_PATTERN.match(raw_cur):
            currency = raw_cur.upper()
    elif price is None:
        currency = None

    return {
        "title": _clean_text(record.get("title")),
        "price": price,
        "currency": currency,
        "rating": clean_rating(record.get("rating")),
        "url": _clean_url(record.get("url")),
        "category": _clean_text(record.get("category")),
        "availability": _clean_text(record.get("availability")),
        "country": norm_country,
    }


def clean_review_record(raw_review: Any) -> dict[str, Any]:
    """Normalize and validate a single raw review dictionary.

    Note: ``books.toscrape.com`` does not provide text reviews, so this helper
    is currently exercised with synthetic review records in unit tests.
    """
    record: Mapping[str, Any] = raw_review if isinstance(raw_review, Mapping) else {}
    return {
        "reviewer": _clean_text(record.get("reviewer")),
        "rating": clean_rating(record.get("rating")),
        "text": _clean_text(record.get("text")),
        "reviewed_at": _clean_iso_date(record.get("reviewed_at")),
    }


def _is_identifiable(record: Mapping[str, Any]) -> bool:
    """Return True when a record has a non-empty URL or title."""
    url = record.get("url")
    title = record.get("title")
    return (isinstance(url, str) and bool(url)) or (
        isinstance(title, str) and bool(title)
    )


def deduplicate_products(
    products: Iterable[Mapping[str, Any]],
    *,
    drop_unidentifiable: bool = True,
) -> list[dict[str, Any]]:
    """Deduplicate cleaned product records preserving first occurrence order.

    Key priority:
        1. ``("url", url, country)`` when ``url`` is a non-empty string.
        2. ``("title", title.casefold(), country)`` when ``title`` is a non-empty string.
        3. Unidentifiable records (missing both) are dropped when
           ``drop_unidentifiable=True`` or kept un-deduplicated when ``False``.
    """
    seen: set[tuple[str, str, Any]] = set()
    result: list[dict[str, Any]] = []

    for item in products:
        if not isinstance(item, Mapping):
            continue
        record = dict(item)
        url = record.get("url")
        title = record.get("title")
        country = record.get("country")

        if isinstance(url, str) and url:
            key = ("url", url, country)
        elif isinstance(title, str) and title:
            key = ("title", title.casefold(), country)
        else:
            if not drop_unidentifiable:
                result.append(record)
            continue

        if key in seen:
            continue
        seen.add(key)
        result.append(record)

    return result


def clean_products(
    raw_products: Iterable[Any],
    country: str,
    *,
    deduplicate: bool = True,
    drop_unidentifiable: bool = True,
) -> list[dict[str, Any]]:
    """Clean a sequence of raw product records and optionally deduplicate them."""
    cleaned = [clean_product_record(item, country) for item in raw_products]
    if deduplicate:
        return deduplicate_products(cleaned, drop_unidentifiable=drop_unidentifiable)
    if drop_unidentifiable:
        return [record for record in cleaned if _is_identifiable(record)]
    return cleaned


def main(argv: list[str] | None = None) -> int:
    """Clean a JSON list of raw products from ``--input`` or ``stdin``."""
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Clean, normalize, and deduplicate a JSON list of product records."
    )
    parser.add_argument(
        "--input",
        "-i",
        help="Path to a UTF-8 JSON file containing a list of raw product records (default: stdin).",
    )
    parser.add_argument(
        "--country",
        "-c",
        default="GB",
        help=(
            "Country code attached to cleaned records (default: GB; "
            "books.toscrape.com lists GBP/£ prices; override for other regions)."
        ),
    )
    parser.add_argument(
        "--keep-duplicates",
        action="store_true",
        help="Keep duplicate records instead of deduplicating (default: deduplicate).",
    )
    args = parser.parse_args(argv)

    try:
        if args.input is not None:
            raw_text = Path(args.input).read_text(encoding="utf-8-sig")
        else:
            raw_text = sys.stdin.read()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Failed to read input: {exc}", file=sys.stderr)
        return 1

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        print(f"Invalid JSON input: {exc}", file=sys.stderr)
        return 1

    if not isinstance(payload, list):
        print("Input JSON must be a top-level list of records.", file=sys.stderr)
        return 1

    cleaned = clean_products(
        payload,
        args.country,
        deduplicate=not args.keep_duplicates,
    )
    print(json.dumps(cleaned, ensure_ascii=False, indent=2))
    print(
        f"Input records: {len(payload)} | Cleaned records: {len(cleaned)} | "
        f"Dropped: {len(payload) - len(cleaned)}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

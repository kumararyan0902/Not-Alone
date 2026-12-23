"""Fetch a single web page with requests and print the HTTP exchange."""

from __future__ import annotations

import argparse
import codecs
from collections.abc import Mapping
import re
import sys

import requests

DEFAULT_URL = "https://books.toscrape.com/"
TIMEOUT_SECONDS = 10
USER_AGENT = "NotAlone/0.1 (student portfolio project)"

STATUS_LABELS = {
    200: "OK",
    403: "Forbidden",
    404: "Not Found",
    429: "Too Many Requests",
    503: "Service Unavailable",
}

# Matches a charset parameter with a non-empty value, such as "; charset=ISO-8859-1".
_CHARSET_PATTERN = re.compile(r";\s*charset\s*=\s*[^\s;]+", re.IGNORECASE)
_META_CHARSET_PATTERN = re.compile(
    r"""<meta\s+[^>]*charset\s*=\s*["']?([^\s"';>/]+)""",
    re.IGNORECASE,
)
_META_HTTP_EQUIV_PATTERN = re.compile(
    r"""<meta\s+[^>]*http-equiv\s*=\s*["']?content-type["']?[^>]*content\s*=\s*["'][^"']*charset\s*=\s*([^\s"';>/]+)""",
    re.IGNORECASE,
)
_SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie"}


def _redact_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of headers with sensitive header values masked."""
    return {
        name: "[REDACTED]" if name.lower() in _SENSITIVE_HEADERS else value
        for name, value in headers.items()
    }


def _detect_meta_charset(response: requests.Response) -> str | None:
    """Return a valid charset declared in the first 4 KiB of HTML, or None."""
    raw_bytes = getattr(response, "content", None)
    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
        return None
    head = raw_bytes[:4096].decode("ascii", errors="ignore")
    match = _META_CHARSET_PATTERN.search(head) or _META_HTTP_EQUIV_PATTERN.search(head)
    if not match:
        return None
    candidate = match.group(1)
    try:
        codecs.lookup(candidate)
    except LookupError:
        return None
    return candidate


def describe_status(code: int) -> str:
    """Return a short human-readable label for common HTTP status codes."""
    return STATUS_LABELS.get(code, "Unexpected status")


def fetch(url: str) -> requests.Response:
    """Send a GET request to ``url`` and return the response with safe encoding."""
    headers = {"User-Agent": USER_AGENT}
    response = requests.get(url, headers=headers, timeout=TIMEOUT_SECONDS)

    # requests falls back to ISO-8859-1 for text/* responses with no declared charset.
    # Honour HTML <meta charset> when present, otherwise default to UTF-8 to avoid "Â£".
    content_type = response.headers.get("Content-Type", "")
    if not _CHARSET_PATTERN.search(content_type):
        response.encoding = _detect_meta_charset(response) or "utf-8"

    return response


def main(argv: list[str] | None = None) -> int:
    """Fetch a URL from the command line, print HTTP details, and return an exit code."""
    # Ensure symbols like "£" print cleanly on consoles with a legacy encoding.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Fetch one web page and display the HTTP request and response."
    )
    parser.add_argument(
        "url",
        nargs="?",
        default=DEFAULT_URL,
        help=f"URL to fetch (default: {DEFAULT_URL})",
    )
    args = parser.parse_args(argv)

    # Show what User-Agent requests would send if we did not supply our own.
    print(f"Requests default User-Agent: {requests.utils.default_user_agent()}")

    # Catch Timeout before ConnectionError because ConnectTimeout inherits from both.
    try:
        response = fetch(args.url)
    except requests.Timeout as exc:
        print(f"Request timed out after {TIMEOUT_SECONDS} seconds: {exc}")
        return 2
    except requests.ConnectionError as exc:
        print(f"Connection error while fetching {args.url}: {exc}")
        return 2
    except requests.RequestException as exc:
        print(f"Request failed for {args.url}: {exc}")
        return 2

    print("\n--- Sent Request ---")
    print(f"Method: {response.request.method}")
    print(f"URL: {response.request.url}")
    print("Headers:")
    for name, value in _redact_headers(response.request.headers).items():
        print(f"  {name}: {value}")

    status_label = describe_status(response.status_code)
    body = response.text

    print("\n--- Received Response ---")
    print(f"Final URL: {response.url}")
    print(f"Status: {response.status_code} {status_label}")
    print("Headers:")
    for name, value in _redact_headers(response.headers).items():
        print(f"  {name}: {value}")
    print(f"Encoding used: {response.encoding}")
    print(f"Body length: {len(body)} characters ({len(response.content)} bytes)")

    print("\n--- Response Body ---")
    print(body)

    return 0 if response.status_code == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())

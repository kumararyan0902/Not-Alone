"""Fetch a single web page with requests and print the HTTP exchange."""

from __future__ import annotations

import argparse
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


def describe_status(code: int) -> str:
    """Return a short human-readable label for common HTTP status codes."""
    return STATUS_LABELS.get(code, "Unexpected status")


def fetch(url: str) -> requests.Response:
    """Send a GET request to ``url`` and return the response with safe encoding."""
    headers = {"User-Agent": USER_AGENT}
    response = requests.get(url, headers=headers, timeout=TIMEOUT_SECONDS)

    # requests falls back to ISO-8859-1 for text/* responses with no declared charset.
    # Defaulting to UTF-8 prevents garbled characters such as "Â£" instead of "£".
    content_type = response.headers.get("Content-Type", "")
    if not _CHARSET_PATTERN.search(content_type):
        response.encoding = "utf-8"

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
    for name, value in response.request.headers.items():
        print(f"  {name}: {value}")

    status_label = describe_status(response.status_code)
    body = response.text

    print("\n--- Received Response ---")
    print(f"Final URL: {response.url}")
    print(f"Status: {response.status_code} {status_label}")
    print("Headers:")
    for name, value in response.headers.items():
        print(f"  {name}: {value}")
    print(f"Encoding used: {response.encoding}")
    print(f"Body length: {len(body)} characters ({len(response.content)} bytes)")

    print("\n--- Response Body ---")
    print(body)

    return 0 if response.status_code == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())

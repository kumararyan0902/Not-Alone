"""Tests for fetcher.fetch_page."""

from __future__ import annotations

import pytest
import requests

from fetcher.fetch_page import (
    DEFAULT_URL,
    TIMEOUT_SECONDS,
    USER_AGENT,
    describe_status,
    fetch,
    main,
)


def make_response(
    url: str = DEFAULT_URL,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    content: bytes = b"",
    request_headers: dict[str, str] | None = None,
) -> requests.Response:
    """Build a real requests.Response with a prepared request and header-derived encoding."""
    response = requests.Response()
    response.status_code = status_code
    response.url = url
    response.headers.update(headers or {})
    response._content = content
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    response.request = requests.Request(
        "GET",
        url,
        headers=request_headers or {"User-Agent": USER_AGENT},
    ).prepare()
    return response


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (200, "OK"),
        (403, "Forbidden"),
        (404, "Not Found"),
        (429, "Too Many Requests"),
        (503, "Service Unavailable"),
        (418, "Unexpected status"),
    ],
)
def test_describe_status(code: int, expected: str) -> None:
    assert describe_status(code) == expected


def test_fetch_passes_url_user_agent_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_get(url: str, *, headers: dict[str, str], timeout: int) -> requests.Response:
        captured["url"] = url
        captured["headers"] = headers
        captured["timeout"] = timeout
        return make_response(url=url, headers={"Content-Type": "text/html"}, content=b"ok")

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    target_url = "https://example.com/books"
    fetch(target_url)

    assert captured["url"] == target_url
    assert captured["headers"] == {"User-Agent": USER_AGENT}
    assert captured["timeout"] == TIMEOUT_SECONDS


def test_fetch_defaults_to_utf8_when_charset_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_get(url: str, **_: object) -> requests.Response:
        return make_response(
            url=url,
            headers={"Content-Type": "text/html"},
            content="£51.77".encode("utf-8"),
        )

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    response = fetch(DEFAULT_URL)

    assert response.encoding == "utf-8"
    assert response.text == "£51.77"


def test_fetch_preserves_declared_iso_8859_1_charset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_get(url: str, **_: object) -> requests.Response:
        return make_response(
            url=url,
            headers={"Content-Type": "text/html; charset=ISO-8859-1"},
            content="£51.77".encode("iso-8859-1"),
        )

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    response = fetch(DEFAULT_URL)

    assert response.encoding == "ISO-8859-1"
    assert response.text == "£51.77"


def test_fetch_uses_meta_charset_when_header_omits_charset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = '<meta charset="iso-8859-1"><p>£51.77</p>'

    def fake_get(url: str, **_: object) -> requests.Response:
        return make_response(
            url=url,
            headers={"Content-Type": "text/html"},
            content=html.encode("iso-8859-1"),
        )

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    response = fetch(DEFAULT_URL)

    assert response.encoding == "iso-8859-1"
    assert response.text == html


def test_fetch_uses_meta_http_equiv_charset_when_header_omits_charset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = (
        '<meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1">'
        "<p>£19.99</p>"
    )

    def fake_get(url: str, **_: object) -> requests.Response:
        return make_response(
            url=url,
            headers={"Content-Type": "text/html"},
            content=html.encode("iso-8859-1"),
        )

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    response = fetch(DEFAULT_URL)

    assert response.encoding == "iso-8859-1"
    assert response.text == html


def test_fetch_falls_back_to_utf8_on_invalid_meta_charset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = '<meta charset="not-a-real-codec"><p>£51.77</p>'

    def fake_get(url: str, **_: object) -> requests.Response:
        return make_response(
            url=url,
            headers={"Content-Type": "text/html"},
            content=html.encode("utf-8"),
        )

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    response = fetch(DEFAULT_URL)

    assert response.encoding == "utf-8"
    assert response.text == html


def test_fetch_http_header_charset_overrides_meta_charset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = '<meta charset="utf-8"><p>£51.77</p>'

    def fake_get(url: str, **_: object) -> requests.Response:
        return make_response(
            url=url,
            headers={"Content-Type": "text/html; charset=ISO-8859-1"},
            content=html.encode("iso-8859-1"),
        )

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    response = fetch(DEFAULT_URL)

    assert response.encoding == "ISO-8859-1"
    assert response.text == html


def test_main_redacts_sensitive_headers(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    response = make_response(
        url=DEFAULT_URL,
        status_code=200,
        headers={
            "Content-Type": "text/html; charset=utf-8",
            "Set-Cookie": "session=super-secret-cookie",
            "Authorization": "Bearer resp-secret-token",
        },
        content=b"<p>ok</p>",
        request_headers={
            "User-Agent": USER_AGENT,
            "AuThOrIzAtIoN": "Bearer req-secret-token",
            "Proxy-Authorization": "Basic proxy-secret",
            "CoOkIe": "sid=req-secret-cookie",
        },
    )

    monkeypatch.setattr("fetcher.fetch_page.requests.get", lambda *args, **kwargs: response)

    exit_code = main([DEFAULT_URL])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "AuThOrIzAtIoN: [REDACTED]" in output
    assert "Proxy-Authorization: [REDACTED]" in output
    assert "CoOkIe: [REDACTED]" in output
    assert "Set-Cookie: [REDACTED]" in output
    assert "Authorization: [REDACTED]" in output
    assert "req-secret-token" not in output
    assert "resp-secret-token" not in output
    assert "proxy-secret" not in output
    assert "req-secret-cookie" not in output
    assert "super-secret-cookie" not in output
    assert f"User-Agent: {USER_AGENT}" in output
    assert "Content-Type: text/html; charset=utf-8" in output
    # Ensure underlying response and request headers are not mutated.
    assert response.request.headers["AuThOrIzAtIoN"] == "Bearer req-secret-token"
    assert response.headers["Set-Cookie"] == "session=super-secret-cookie"


def test_main_returns_0_and_prints_http_details_on_200(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_get(url: str, *, headers: dict[str, str], timeout: int) -> requests.Response:
        return make_response(
            url=url,
            status_code=200,
            headers={
                "Content-Type": "text/html",
                "X-Test-Header": "phase-1-ok",
            },
            content="<p>Hello £51.77</p>".encode("utf-8"),
            request_headers=headers,
        )

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    exit_code = main([DEFAULT_URL])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "200 OK" in output
    assert "X-Test-Header: phase-1-ok" in output
    assert USER_AGENT in output
    assert requests.utils.default_user_agent() in output
    assert "<p>Hello £51.77</p>" in output


@pytest.mark.parametrize(
    ("status_code", "label"),
    [
        (403, "Forbidden"),
        (404, "Not Found"),
        (429, "Too Many Requests"),
        (503, "Service Unavailable"),
    ],
)
def test_main_returns_1_on_non_200_statuses(
    status_code: int,
    label: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_get(url: str, *, headers: dict[str, str], timeout: int) -> requests.Response:
        return make_response(
            url=url,
            status_code=status_code,
            headers={"Content-Type": "text/plain"},
            content=label.encode("utf-8"),
            request_headers=headers,
        )

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    exit_code = main([DEFAULT_URL])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert f"{status_code} {label}" in output


def test_main_returns_2_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_get(url: str, **_: object) -> requests.Response:
        raise requests.Timeout("read timed out")

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    exit_code = main([DEFAULT_URL])
    output = capsys.readouterr().out

    assert exit_code == 2
    assert "timed out" in output.lower()
    assert "Traceback" not in output


def test_main_returns_2_on_connect_timeout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_get(url: str, **_: object) -> requests.Response:
        raise requests.ConnectTimeout("connect timed out")

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    exit_code = main([DEFAULT_URL])
    output = capsys.readouterr().out

    assert exit_code == 2
    assert "timed out" in output.lower()
    assert "Traceback" not in output


def test_main_returns_2_on_connection_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_get(url: str, **_: object) -> requests.Response:
        raise requests.ConnectionError("dns lookup failed")

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    exit_code = main([DEFAULT_URL])
    output = capsys.readouterr().out

    assert exit_code == 2
    assert "connection" in output.lower()
    assert "Traceback" not in output


def test_main_returns_2_on_invalid_url_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_get(url: str, **_: object) -> requests.Response:
        raise requests.exceptions.MissingSchema("Invalid URL")

    monkeypatch.setattr("fetcher.fetch_page.requests.get", fake_get)

    exit_code = main(["not-a-url"])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert "Traceback" not in captured.out
    assert "Traceback" not in captured.err


@pytest.mark.live
def test_live_default_url_fetches_utf8_html() -> None:
    response = fetch(DEFAULT_URL)

    assert response.status_code == 200
    assert "All products" in response.text
    assert "£" in response.text
    assert "Â£" not in response.text

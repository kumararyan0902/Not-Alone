"""Offline unit tests for fetcher.fetcher."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
import logging
from pathlib import Path
from typing import Any

import pytest
import requests

import fetcher.fetcher as fetcher_module
from fetcher.fetch_page import USER_AGENT
from fetcher.fetcher import (
    DEFAULT_URL,
    FetchHTTPError,
    FetchNetworkError,
    RobotsDisallowedError,
    _ROBOTS_CACHE,
    _parse_retry_after,
    _redact_headers,
    clear_robots_cache,
    configure_logging,
    fetch_page,
    is_allowed_by_robots,
    main,
    reset_rate_limiter,
)


def make_response(
    url: str = DEFAULT_URL,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    content: bytes = b"",
) -> requests.Response:
    """Build a real ``requests.Response`` with header-derived encoding."""
    response = requests.Response()
    response.status_code = status_code
    response.url = url
    response.headers.update(headers or {})
    response._content = content
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    response.request = requests.Request("GET", url).prepare()
    return response


class FakeSession:
    """Minimal offline replacement for ``requests.Session``."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        proxies: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> requests.Response:
        call = {
            "url": url,
            "headers": dict(headers) if headers is not None else None,
            "proxies": proxies,
            "timeout": timeout,
        }
        self.calls.append(call)
        result = self._handler(url, headers=headers, proxies=proxies, timeout=timeout)
        if isinstance(result, BaseException):
            raise result
        return result

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> FakeSession:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class FakeClock:
    """Deterministic monotonic clock paired with a recording sleep function."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture(autouse=True)
def reset_fetcher_state() -> Iterator[None]:
    """Reset module caches, rate limiter, and logger handlers around every test."""
    clear_robots_cache()
    reset_rate_limiter()
    original_level = fetcher_module.logger.level
    original_propagate = fetcher_module.logger.propagate

    pipeline_logger = logging.getLogger("pipeline")
    original_pipeline_level = pipeline_logger.level
    original_pipeline_propagate = pipeline_logger.propagate

    def _cleanup_handlers() -> None:
        closed_ids: set[int] = set()
        for target in (fetcher_module.logger, pipeline_logger):
            for handler in list(target.handlers):
                if getattr(handler, "_not_alone_handler", False):
                    target.removeHandler(handler)
                    if id(handler) not in closed_ids:
                        handler.close()
                        closed_ids.add(id(handler))
        fetcher_module.logger.setLevel(original_level)
        fetcher_module.logger.propagate = original_propagate
        pipeline_logger.setLevel(original_pipeline_level)
        pipeline_logger.propagate = original_pipeline_propagate

    _cleanup_handlers()
    try:
        yield
    finally:
        clear_robots_cache()
        reset_rate_limiter()
        _cleanup_handlers()


# ---------------------------------------------------------------------------
# 1. is_allowed_by_robots
# ---------------------------------------------------------------------------


def test_robots_200_blocks_disallowed_and_allows_permitted() -> None:
    robots_txt = b"User-agent: *\nDisallow: /private/\nAllow: /public/\n"
    session = FakeSession(lambda url, **_: make_response(url=url, content=robots_txt))

    assert is_allowed_by_robots("https://example.com/private/item", session=session) is False
    assert is_allowed_by_robots("https://example.com/public/item", session=session) is True
    assert len(session.calls) == 1
    assert session.calls[0]["url"] == "https://example.com/robots.txt"


def test_robots_respects_specific_user_agent_over_wildcard() -> None:
    robots_txt = (
        b"User-agent: *\n"
        b"Disallow: /\n"
        b"\n"
        b"User-agent: FriendlyBot\n"
        b"Allow: /books/\n"
        b"Disallow: /admin/\n"
    )
    session = FakeSession(lambda url, **_: make_response(url=url, content=robots_txt))

    assert is_allowed_by_robots(
        "https://example.com/books/1",
        user_agent="FriendlyBot/1.0",
        session=session,
    ) is True
    assert is_allowed_by_robots(
        "https://example.com/admin/panel",
        user_agent="FriendlyBot/1.0",
        session=session,
    ) is False
    assert is_allowed_by_robots(
        "https://example.com/books/1",
        user_agent="OtherBot/1.0",
        session=session,
    ) is False


@pytest.mark.parametrize("status_code", [404, 410])
def test_robots_404_and_410_allow_and_cache(status_code: int) -> None:
    session = FakeSession(
        lambda url, **_: make_response(url=url, status_code=status_code, content=b"missing")
    )

    assert is_allowed_by_robots("https://example.com/page-1", session=session) is True
    assert is_allowed_by_robots("https://example.com/page-2", session=session) is True
    assert len(session.calls) == 1


@pytest.mark.parametrize("status_code", [401, 403])
def test_robots_401_and_403_deny_and_cache(status_code: int) -> None:
    session = FakeSession(
        lambda url, **_: make_response(url=url, status_code=status_code, content=b"denied")
    )

    assert is_allowed_by_robots("https://example.com/page-1", session=session) is False
    assert is_allowed_by_robots("https://example.com/page-2", session=session) is False
    assert len(session.calls) == 1


def test_robots_503_and_connection_error_fail_closed_without_caching() -> None:
    outcomes: list[Any] = [
        make_response(url="https://example.com/robots.txt", status_code=503),
        requests.ConnectionError("network dropped"),
        make_response(url="https://example.com/robots.txt", status_code=200, content=b""),
    ]
    session = FakeSession(lambda url, **_: outcomes.pop(0))

    assert is_allowed_by_robots("https://example.com/page", session=session) is False
    assert is_allowed_by_robots("https://example.com/page", session=session) is False
    assert is_allowed_by_robots("https://example.com/page", session=session) is True
    assert len(session.calls) == 3


def test_robots_cache_expires_after_ttl() -> None:
    clock = FakeClock(start=10.0)
    responses = [
        make_response(
            url="https://example.com/robots.txt",
            content=b"User-agent: *\nDisallow: /item\n",
        ),
        make_response(
            url="https://example.com/robots.txt",
            content=b"User-agent: *\nAllow: /item\n",
        ),
    ]
    session = FakeSession(lambda url, **_: responses.pop(0))

    assert is_allowed_by_robots(
        "https://example.com/item",
        session=session,
        cache_ttl_seconds=60.0,
        clock_fn=clock,
    ) is False
    clock.now += 59.0
    assert is_allowed_by_robots(
        "https://example.com/item",
        session=session,
        cache_ttl_seconds=60.0,
        clock_fn=clock,
    ) is False
    assert len(session.calls) == 1

    clock.now += 2.0
    assert is_allowed_by_robots(
        "https://example.com/item",
        session=session,
        cache_ttl_seconds=60.0,
        clock_fn=clock,
    ) is True
    assert len(session.calls) == 2


def test_robots_cache_separates_proxies_without_storing_plaintext_password() -> None:
    proxy_a = {"https": "http://alice:supersecretA@proxy-a.local:8080"}
    proxy_b = {"https": "http://bob:supersecretB@proxy-b.local:8080"}

    def handler(url: str, *, proxies: dict[str, str] | None, **_: object) -> requests.Response:
        if proxies == proxy_a:
            return make_response(url=url, content=b"User-agent: *\nDisallow: /\n")
        return make_response(url=url, content=b"User-agent: *\nAllow: /\n")

    session = FakeSession(handler)

    assert is_allowed_by_robots("https://example.com/x", session=session, proxy=proxy_a) is False
    assert is_allowed_by_robots("https://example.com/x", session=session, proxy=proxy_b) is True
    assert len(session.calls) == 2

    serialized_keys = repr(list(_ROBOTS_CACHE.keys()))
    assert "supersecretA" not in serialized_keys
    assert "supersecretB" not in serialized_keys
    assert "alice" not in serialized_keys
    assert "bob" not in serialized_keys


@pytest.mark.parametrize("bad_url", ["ftp://example.com/file", "not-a-url", "", "https://:8080/"])
def test_robots_invalid_url_returns_false_without_network(bad_url: str) -> None:
    session = FakeSession(lambda url, **_: make_response(url=url))

    assert is_allowed_by_robots(bad_url, session=session) is False
    assert session.calls == []


# ---------------------------------------------------------------------------
# 2. fetch_page happy path, encoding, sessions, proxy, User-Agent parity
# ---------------------------------------------------------------------------


def test_fetch_page_encoding_header_wins_over_meta_and_utf8_default() -> None:
    clock = FakeClock()

    # 1) HTTP Content-Type charset wins over <meta charset>.
    html_header_wins = '<meta charset="utf-8"><p>£51.77</p>'
    s1 = FakeSession(
        lambda url, **_: make_response(
            url=url,
            headers={"Content-Type": "text/html; charset=ISO-8859-1"},
            content=html_header_wins.encode("iso-8859-1"),
        )
    )
    assert fetch_page(
        "https://example.com/1",
        respect_robots=False,
        session=s1,
        rate_limit_seconds=0.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
    ) == html_header_wins

    # 2) <meta charset="iso-8859-1"> fallback when HTTP omits charset.
    html_meta = '<meta charset="iso-8859-1"><p>£19.99</p>'
    s2 = FakeSession(
        lambda url, **_: make_response(
            url=url,
            headers={"Content-Type": "text/html"},
            content=html_meta.encode("iso-8859-1"),
        )
    )
    assert fetch_page(
        "https://example.com/2",
        respect_robots=False,
        session=s2,
        rate_limit_seconds=0.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
    ) == html_meta

    # 3) Missing header charset and no meta defaults to UTF-8 (no "Â£" mojibake).
    html_utf8 = "<p>£51.77</p>"
    s3 = FakeSession(
        lambda url, **_: make_response(
            url=url,
            headers={"Content-Type": "text/html"},
            content=html_utf8.encode("utf-8"),
        )
    )
    result = fetch_page(
        "https://example.com/3",
        respect_robots=False,
        session=s3,
        rate_limit_seconds=0.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
    )
    assert result == html_utf8
    assert "Â£" not in result

    # 4) Invalid meta charset falls back to UTF-8.
    html_bad_meta = '<meta charset="no-such-charset"><p>£9.99</p>'
    s4 = FakeSession(
        lambda url, **_: make_response(
            url=url,
            headers={"Content-Type": "text/html"},
            content=html_bad_meta.encode("utf-8"),
        )
    )
    assert fetch_page(
        "https://example.com/4",
        respect_robots=False,
        session=s4,
        rate_limit_seconds=0.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
    ) == html_bad_meta


def test_fetch_page_reuses_caller_session_and_closes_own_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller_session = FakeSession(lambda url, **_: make_response(url=url, content=b"<p>ok</p>"))
    html = fetch_page(
        "https://example.com/a",
        respect_robots=False,
        session=caller_session,
        rate_limit_seconds=0.0,
    )
    assert html == "<p>ok</p>"
    assert caller_session.closed is False

    created: list[FakeSession] = []

    def fake_session_factory() -> FakeSession:
        sess = FakeSession(lambda url, **_: make_response(url=url, content=b"<p>owned</p>"))
        created.append(sess)
        return sess

    monkeypatch.setattr("fetcher.fetcher.requests.Session", fake_session_factory)
    html_owned = fetch_page(
        "https://example.com/b",
        respect_robots=False,
        rate_limit_seconds=0.0,
    )
    assert html_owned == "<p>owned</p>"
    assert len(created) == 1
    assert created[0].closed is True


def test_fetch_page_passes_proxy_and_matches_user_agent_for_robots() -> None:
    proxy = {"https": "http://proxy.local:8080"}
    robots_txt = (
        b"User-agent: *\n"
        b"Disallow: /\n"
        b"\n"
        b"User-agent: CustomScraper\n"
        b"Allow: /ok\n"
    )

    def handler(url: str, **_: object) -> requests.Response:
        if url.endswith("/robots.txt"):
            return make_response(url=url, content=robots_txt)
        return make_response(url=url, content=b"<p>allowed</p>")

    session = FakeSession(handler)
    html = fetch_page(
        "https://example.com/ok",
        proxy=proxy,
        headers={"user-agent": "CustomScraper/2.0", "Accept": "text/html"},
        session=session,
        rate_limit_seconds=0.0,
    )

    assert html == "<p>allowed</p>"
    assert len(session.calls) == 2
    assert session.calls[0]["url"] == "https://example.com/robots.txt"
    assert session.calls[0]["headers"]["User-Agent"] == "CustomScraper/2.0"
    assert session.calls[0]["proxies"] == proxy
    assert session.calls[1]["url"] == "https://example.com/ok"
    assert session.calls[1]["headers"]["user-agent"] == "CustomScraper/2.0"
    assert session.calls[1]["proxies"] is proxy


# ---------------------------------------------------------------------------
# 3. robots.txt gating
# ---------------------------------------------------------------------------


def test_fetch_page_respect_robots_blocks_without_fetching_target() -> None:
    session = FakeSession(
        lambda url, **_: make_response(url=url, content=b"User-agent: *\nDisallow: /secret\n")
    )

    with pytest.raises(RobotsDisallowedError) as exc_info:
        fetch_page("https://example.com/secret", session=session, respect_robots=True)

    assert exc_info.value.attempts == 0
    assert [call["url"] for call in session.calls] == ["https://example.com/robots.txt"]


def test_fetch_page_ignore_robots_skips_robots_check() -> None:
    session = FakeSession(lambda url, **_: make_response(url=url, content=b"<p>direct</p>"))

    html = fetch_page(
        "https://example.com/secret",
        session=session,
        respect_robots=False,
        rate_limit_seconds=0.0,
    )
    assert html == "<p>direct</p>"
    assert [call["url"] for call in session.calls] == ["https://example.com/secret"]


# ---------------------------------------------------------------------------
# 4. Status retry policy (429/5xx vs 403/401/404) & Retry-After
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status_code", [401, 403, 404])
def test_fetch_page_non_retryable_statuses_fail_fast(status_code: int) -> None:
    clock = FakeClock()
    session = FakeSession(
        lambda url, **_: make_response(url=url, status_code=status_code, content=b"no")
    )

    with pytest.raises(FetchHTTPError) as exc_info:
        fetch_page(
            "https://example.com/item",
            session=session,
            respect_robots=False,
            max_retries=3,
            clock_fn=clock,
            sleep_fn=clock.sleep,
        )

    assert exc_info.value.status_code == status_code
    assert exc_info.value.attempts == 1
    assert len(session.calls) == 1
    assert clock.sleeps == []


@pytest.mark.parametrize("status_code", [429, 500, 502, 503, 504])
def test_fetch_page_retryable_statuses_retry_and_succeed(status_code: int) -> None:
    clock = FakeClock()
    outcomes = [
        make_response(url="https://example.com/item", status_code=status_code),
        make_response(url="https://example.com/item", status_code=200, content=b"<p>recovered</p>"),
    ]
    session = FakeSession(lambda url, **_: outcomes.pop(0))

    html = fetch_page(
        "https://example.com/item",
        session=session,
        respect_robots=False,
        max_retries=2,
        backoff_factor=1.0,
        jitter_seconds=0.25,
        rate_limit_seconds=0.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
        random_fn=lambda lo, hi: 0.2,
    )

    assert html == "<p>recovered</p>"
    assert len(session.calls) == 2
    assert clock.sleeps == [pytest.approx(1.2)]


@pytest.mark.parametrize("status_code", [429, 503])
def test_fetch_page_exhausted_retryable_status_raises_with_attempts(status_code: int) -> None:
    clock = FakeClock()
    session = FakeSession(
        lambda url, **_: make_response(url=url, status_code=status_code, content=b"busy")
    )

    with pytest.raises(FetchHTTPError) as exc_info:
        fetch_page(
            "https://example.com/item",
            session=session,
            respect_robots=False,
            max_retries=2,
            backoff_factor=0.5,
            jitter_seconds=0.0,
            rate_limit_seconds=0.0,
            clock_fn=clock,
            sleep_fn=clock.sleep,
        )

    assert exc_info.value.status_code == status_code
    assert exc_info.value.attempts == 3
    assert len(session.calls) == 3
    assert clock.sleeps == [pytest.approx(0.5), pytest.approx(1.0)]


def test_fetch_page_429_honors_retry_after_delta_seconds() -> None:
    clock = FakeClock()
    outcomes = [
        make_response(
            url="https://example.com/item",
            status_code=429,
            headers={"Retry-After": "5"},
        ),
        make_response(url="https://example.com/item", status_code=200, content=b"ok"),
    ]
    session = FakeSession(lambda url, **_: outcomes.pop(0))

    html = fetch_page(
        "https://example.com/item",
        session=session,
        respect_robots=False,
        max_retries=2,
        backoff_factor=1.0,
        max_backoff_seconds=30.0,
        jitter_seconds=0.5,
        rate_limit_seconds=0.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
        random_fn=lambda lo, hi: 0.3,
    )

    assert html == "ok"
    assert clock.sleeps == [pytest.approx(5.3)]


def test_retry_after_http_date_and_extreme_clamp() -> None:
    fixed_now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    future_hdr = format_datetime(fixed_now + timedelta(seconds=12), usegmt=True)
    past_hdr = format_datetime(fixed_now - timedelta(seconds=10), usegmt=True)

    assert _parse_retry_after(future_hdr, now_utc=fixed_now) == pytest.approx(12.0)
    assert _parse_retry_after(past_hdr, now_utc=fixed_now) == 0.0
    assert _parse_retry_after("soon", now_utc=fixed_now) is None
    assert _parse_retry_after("-3", now_utc=fixed_now) is None
    assert _parse_retry_after("NaN", now_utc=fixed_now) is None
    assert _parse_retry_after("inf", now_utc=fixed_now) is None

    # End-to-end HTTP-date header with 503.
    live_future_hdr = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=8), usegmt=True)
    clock = FakeClock()
    outcomes_date = [
        make_response(
            url="https://example.com/date",
            status_code=503,
            headers={"Retry-After": live_future_hdr},
        ),
        make_response(url="https://example.com/date", status_code=200, content=b"date-ok"),
    ]
    s_date = FakeSession(lambda url, **_: outcomes_date.pop(0))
    assert fetch_page(
        "https://example.com/date",
        session=s_date,
        respect_robots=False,
        max_retries=2,
        max_backoff_seconds=60.0,
        jitter_seconds=0.0,
        rate_limit_seconds=0.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
    ) == "date-ok"
    assert len(clock.sleeps) == 1
    assert 5.0 <= clock.sleeps[0] <= 9.0

    # Extreme Retry-After clamped to max_backoff_seconds.
    reset_rate_limiter()
    clock_clamp = FakeClock()
    outcomes_clamp = [
        make_response(
            url="https://example.com/clamp",
            status_code=503,
            headers={"Retry-After": "9999"},
        ),
        make_response(url="https://example.com/clamp", status_code=200, content=b"clamped"),
    ]
    s_clamp = FakeSession(lambda url, **_: outcomes_clamp.pop(0))
    assert fetch_page(
        "https://example.com/clamp",
        session=s_clamp,
        respect_robots=False,
        max_retries=1,
        max_backoff_seconds=15.0,
        jitter_seconds=0.5,
        rate_limit_seconds=0.0,
        clock_fn=clock_clamp,
        sleep_fn=clock_clamp.sleep,
        random_fn=lambda lo, hi: 0.4,
    ) == "clamped"
    assert clock_clamp.sleeps == [pytest.approx(15.0)]


def test_fetch_page_malformed_retry_after_falls_back_to_backoff() -> None:
    clock = FakeClock()
    outcomes = [
        make_response(
            url="https://example.com/item",
            status_code=429,
            headers={"Retry-After": "soon"},
        ),
        make_response(url="https://example.com/item", status_code=200, content=b"ok"),
    ]
    session = FakeSession(lambda url, **_: outcomes.pop(0))

    assert fetch_page(
        "https://example.com/item",
        session=session,
        respect_robots=False,
        max_retries=2,
        backoff_factor=1.5,
        jitter_seconds=0.5,
        rate_limit_seconds=0.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
        random_fn=lambda lo, hi: 0.25,
    ) == "ok"
    assert clock.sleeps == [pytest.approx(1.75)]


# ---------------------------------------------------------------------------
# 5. Network recovery checkpoint (simulated mid-run disconnect)
# ---------------------------------------------------------------------------


def test_fetch_page_recovers_from_mid_run_disconnect_with_backoff(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger=fetcher_module.logger.name)
    clock = FakeClock()
    outcomes: list[Any] = [
        requests.ConnectionError("wifi disconnected"),
        requests.exceptions.ConnectTimeout("connect timed out"),
        make_response(url="https://example.com/live", status_code=200, content=b"<p>back</p>"),
    ]
    session = FakeSession(lambda url, **_: outcomes.pop(0))

    html = fetch_page(
        "https://example.com/live",
        session=session,
        respect_robots=False,
        max_retries=3,
        backoff_factor=1.0,
        jitter_seconds=0.5,
        rate_limit_seconds=1.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
        random_fn=lambda lo, hi: 0.25,
    )

    assert html == "<p>back</p>"
    assert len(session.calls) == 3
    # Attempt 1 -> 1.0*2^0 + 0.25 = 1.25; Attempt 2 -> 1.0*2^1 + 0.25 = 2.25
    assert clock.sleeps == [pytest.approx(1.25), pytest.approx(2.25)]
    messages = [record.getMessage() for record in caplog.records]
    assert any("ConnectionError" in msg for msg in messages)
    assert any("ConnectTimeout" in msg for msg in messages)


@pytest.mark.parametrize(
    "exc",
    [
        requests.ConnectionError("still down"),
        requests.Timeout("read timed out"),
    ],
)
def test_fetch_page_exhausted_network_error_raises_with_attempts(exc: BaseException) -> None:
    clock = FakeClock()
    session = FakeSession(lambda url, **_: exc)

    with pytest.raises(FetchNetworkError) as exc_info:
        fetch_page(
            "https://example.com/down",
            session=session,
            respect_robots=False,
            max_retries=2,
            backoff_factor=0.5,
            jitter_seconds=0.0,
            rate_limit_seconds=0.0,
            clock_fn=clock,
            sleep_fn=clock.sleep,
        )

    assert exc_info.value.attempts == 3
    assert len(session.calls) == 3
    assert clock.sleeps == [pytest.approx(0.5), pytest.approx(1.0)]


@pytest.mark.parametrize(
    "exc",
    [
        requests.exceptions.MissingSchema("no scheme"),
        requests.exceptions.InvalidURL("bad url"),
    ],
)
def test_fetch_page_non_retryable_request_exception_fails_immediately(
    exc: BaseException,
) -> None:
    clock = FakeClock()
    session = FakeSession(lambda url, **_: exc)

    with pytest.raises(FetchNetworkError) as exc_info:
        fetch_page(
            "https://example.com/bad",
            session=session,
            respect_robots=False,
            max_retries=3,
            clock_fn=clock,
            sleep_fn=clock.sleep,
        )

    assert exc_info.value.attempts == 1
    assert len(session.calls) == 1
    assert clock.sleeps == []


# ---------------------------------------------------------------------------
# 6. Per-host rate limiting + jitter
# ---------------------------------------------------------------------------


def test_per_host_rate_limit_applies_only_to_same_origin() -> None:
    clock = FakeClock(start=50.0)
    session = FakeSession(lambda url, **_: make_response(url=url, content=b"ok"))

    fetch_page(
        "https://host-a.example/1",
        session=session,
        respect_robots=False,
        rate_limit_seconds=2.0,
        jitter_seconds=0.5,
        clock_fn=clock,
        sleep_fn=clock.sleep,
        random_fn=lambda lo, hi: 0.4,
    )
    assert clock.sleeps == []

    # Advance 0.9s on host-a -> needs (2.0 + 0.4) - 0.9 = 1.5s sleep.
    clock.now += 0.9
    fetch_page(
        "https://host-a.example/2",
        session=session,
        respect_robots=False,
        rate_limit_seconds=2.0,
        jitter_seconds=0.5,
        clock_fn=clock,
        sleep_fn=clock.sleep,
        random_fn=lambda lo, hi: 0.4,
    )
    assert clock.sleeps == [pytest.approx(1.5)]

    # First request to a different origin does NOT wait for host-a.
    fetch_page(
        "https://host-b.example/1",
        session=session,
        respect_robots=False,
        rate_limit_seconds=2.0,
        jitter_seconds=0.5,
        clock_fn=clock,
        sleep_fn=clock.sleep,
        random_fn=lambda lo, hi: 0.4,
    )
    assert len(clock.sleeps) == 1


# ---------------------------------------------------------------------------
# 7. Secret-safe logging & parameter validation
# ---------------------------------------------------------------------------


def test_proxy_credentials_are_never_logged_at_any_level(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=fetcher_module.logger.name)
    proxy = {"https": "http://alice:supersecret@proxy.local:8080"}
    outcomes: list[Any] = [
        requests.exceptions.ProxyError(
            "Cannot connect to proxy http://alice:supersecret@proxy.local:8080"
        ),
        make_response(url="https://example.com/ok", status_code=200, content=b"ok"),
    ]
    clock = FakeClock()
    session = FakeSession(lambda url, **_: outcomes.pop(0))

    html = fetch_page(
        "https://example.com/ok",
        proxy=proxy,
        headers={"Authorization": "Bearer top-secret-token", "Cookie": "sid=secret-cookie"},
        session=session,
        respect_robots=False,
        max_retries=1,
        rate_limit_seconds=0.0,
        backoff_factor=0.1,
        jitter_seconds=0.0,
        clock_fn=clock,
        sleep_fn=clock.sleep,
    )

    assert html == "ok"
    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert "alice" not in log_text
    assert "supersecret" not in log_text
    assert "top-secret-token" not in log_text
    assert "secret-cookie" not in log_text
    assert "http://***@proxy.local:8080" in log_text
    assert "[REDACTED]" in log_text


def test_redact_headers_masks_sensitive_keys_without_mutating_input() -> None:
    raw = {
        "User-Agent": USER_AGENT,
        "AuThOrIzAtIoN": "Bearer token-123",
        "Proxy-Authorization": "Basic abc",
        "Cookie": "sid=1",
        "set-cookie": "sid=2",
        "Accept": "text/html",
    }
    redacted = _redact_headers(raw)

    assert redacted["User-Agent"] == USER_AGENT
    assert redacted["Accept"] == "text/html"
    assert redacted["AuThOrIzAtIoN"] == "[REDACTED]"
    assert redacted["Proxy-Authorization"] == "[REDACTED]"
    assert redacted["Cookie"] == "[REDACTED]"
    assert redacted["set-cookie"] == "[REDACTED]"
    assert raw["AuThOrIzAtIoN"] == "Bearer token-123"
    assert raw["set-cookie"] == "sid=2"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout": 0},
        {"max_retries": -1},
        {"rate_limit_seconds": -1},
        {"jitter_seconds": -1},
        {"timeout": True},
        {"backoff_factor": float("nan")},
        {"max_backoff_seconds": -1},
        {"max_retries": True},
    ],
)
def test_fetch_page_invalid_params_raise_value_error(kwargs: dict[str, Any]) -> None:
    session = FakeSession(lambda url, **_: make_response(url=url))

    with pytest.raises(ValueError):
        fetch_page("https://example.com/", session=session, **kwargs)

    assert session.calls == []


def test_configure_logging_writes_utf8_and_is_idempotent(tmp_path: Path) -> None:
    log_path = tmp_path / "fetcher.log"
    log = configure_logging(log_file=log_path, level=logging.INFO)
    log = configure_logging(log_file=log_path, level=logging.INFO)
    pipeline_log = logging.getLogger("pipeline")
    log.info("Price check: £51.77")
    pipeline_log.error("Pipeline error check")

    for handler in list(log.handlers):
        handler.flush()

    tagged_handlers = [h for h in log.handlers if getattr(h, "_not_alone_handler", False)]
    pipeline_tagged = [h for h in pipeline_log.handlers if getattr(h, "_not_alone_handler", False)]
    assert len(tagged_handlers) == 2  # exactly 1 stderr + 1 file handler
    assert pipeline_tagged == tagged_handlers
    assert pipeline_log.propagate is False

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert "£51.77" in lines[0]
    assert "| ERROR | pipeline | Pipeline error check" in lines[1]


# ---------------------------------------------------------------------------
# 8. CLI main()
# ---------------------------------------------------------------------------


def test_cli_stdout_html_and_logs_to_stderr_and_file(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "cli.log"
    monkeypatch.setattr(
        "fetcher.fetcher.fetch_page",
        lambda url, **_: "<p>£51.77</p>",
    )

    exit_code = main(["https://example.com/", "--log-file", str(log_path)])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == "<p>£51.77</p>"
    assert log_path.exists()
    assert "Traceback" not in captured.err


def test_cli_output_writes_file_and_prints_json_summary(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    out_path = tmp_path / "page.html"
    monkeypatch.setattr(
        "fetcher.fetcher.fetch_page",
        lambda url, **_: "<h1>£19.99</h1>",
    )

    exit_code = main(
        ["https://example.com/", "--output", str(out_path), "--log-file", "none"]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert out_path.read_text(encoding="utf-8") == "<h1>£19.99</h1>"
    summary = json.loads(captured.out)
    assert summary["url"] == "https://example.com/"
    assert summary["output"] == str(out_path)
    assert summary["chars"] == len("<h1>£19.99</h1>")


@pytest.mark.parametrize(("allowed", "expected_exit"), [(True, 0), (False, 3)])
def test_cli_check_robots_only(
    allowed: bool,
    expected_exit: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("fetcher.fetcher.is_allowed_by_robots", lambda *a, **kw: allowed)

    exit_code = main(["https://example.com/", "--check-robots-only", "--log-file", "none"])
    captured = capsys.readouterr()

    assert exit_code == expected_exit
    assert json.loads(captured.out) == {"url": "https://example.com/", "allowed": allowed}


@pytest.mark.parametrize(
    ("error", "expected_exit"),
    [
        (
            FetchHTTPError(
                "HTTP 403 Forbidden",
                url="https://example.com/",
                status_code=403,
                label="Forbidden",
                attempts=1,
            ),
            1,
        ),
        (
            FetchNetworkError("connection failed", url="https://example.com/", attempts=3),
            2,
        ),
        (
            RobotsDisallowedError("blocked", url="https://example.com/", attempts=0),
            3,
        ),
    ],
)
def test_cli_error_exit_codes_without_tracebacks(
    error: BaseException,
    expected_exit: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def raise_error(*_: object, **__: object) -> str:
        raise error

    monkeypatch.setattr("fetcher.fetcher.fetch_page", raise_error)

    exit_code = main(["https://example.com/", "--log-file", "none"])
    captured = capsys.readouterr()

    assert exit_code == expected_exit
    assert captured.out == ""
    assert "Traceback" not in captured.err


def test_cli_invalid_url_and_invalid_timeout_and_log_file_none(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # Invalid URL -> exit 2, error logged to stderr, no traceback.
    exit_bad_url = main(["not-a-url", "--log-file", "none"])
    cap_url = capsys.readouterr()
    assert exit_bad_url == 2
    assert "Invalid HTTP(S) URL" in cap_url.err
    assert "Traceback" not in cap_url.err

    # Invalid --timeout 0 -> exit 4, no traceback.
    exit_bad_timeout = main(["https://example.com/", "--timeout", "0", "--log-file", "none"])
    cap_timeout = capsys.readouterr()
    assert exit_bad_timeout == 4
    assert "timeout" in cap_timeout.err
    assert "Traceback" not in cap_timeout.err

    # Verify --log-file none did not create a file named "none" in cwd or tmp_path.
    assert not (Path.cwd() / "none").exists()
    assert not (tmp_path / "none").exists()

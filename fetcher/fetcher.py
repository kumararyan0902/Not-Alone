"""Polite HTTP fetching utilities with robots.txt caching, retries, and logging."""

from __future__ import annotations

import argparse
import codecs
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import logging
import math
from pathlib import Path
import random
import re
import sys
import threading
import time
from urllib.parse import urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import requests

from fetcher.fetch_page import TIMEOUT_SECONDS, USER_AGENT, describe_status

DEFAULT_URL = "https://books.toscrape.com/"
DEFAULT_LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "fetcher.log"
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
ROBOTS_ALLOW_STATUS_CODES: frozenset[int] = frozenset({404, 410})
ROBOTS_DENY_STATUS_CODES: frozenset[int] = frozenset({401, 403})

_NON_RETRYABLE_REQUEST_EXCEPTIONS = (
    requests.exceptions.MissingSchema,
    requests.exceptions.InvalidURL,
    requests.exceptions.InvalidSchema,
    requests.exceptions.InvalidHeader,
)
_SENSITIVE_HEADERS: frozenset[str] = frozenset(
    {"authorization", "proxy-authorization", "cookie", "set-cookie"}
)
_CHARSET_PATTERN = re.compile(r";\s*charset\s*=\s*[^\s;]+", re.IGNORECASE)
_META_CHARSET_PATTERN = re.compile(
    r"""<meta\s+[^>]*charset\s*=\s*["']?([^\s"';>/]+)""",
    re.IGNORECASE,
)
_META_HTTP_EQUIV_PATTERN = re.compile(
    r"""<meta\s+[^>]*http-equiv\s*=\s*["']?content-type["']?[^>]*content\s*=\s*["'][^"']*charset\s*=\s*([^\s"';>/]+)""",
    re.IGNORECASE,
)
_WHITESPACE_PATTERN = re.compile(r"\s+")
_URL_USERINFO_PATTERN = re.compile(r"([a-z][a-z0-9+.-]*://)([^/\s@]+)@", re.IGNORECASE)
_HANDLER_ATTR = "_not_alone_handler"

logger = logging.getLogger(__name__)

_STATE_LOCK = threading.Lock()
_ROBOTS_CACHE: dict[tuple[str, str], tuple[float, RobotFileParser | None]] = {}
_LAST_REQUEST_BY_ORIGIN: dict[str, float] = {}


class FetchError(RuntimeError):
    """Base error raised when fetching a page fails."""

    def __init__(self, message: str, *, url: str, attempts: int = 0) -> None:
        super().__init__(message)
        self.url = url
        self.attempts = attempts


class RobotsDisallowedError(FetchError):
    """Raised when ``robots.txt`` disallows a URL or cannot be checked safely."""


class FetchHTTPError(FetchError):
    """Raised on non-2xx HTTP responses after honoring retry policy."""

    def __init__(
        self,
        message: str,
        *,
        url: str,
        status_code: int,
        label: str,
        attempts: int = 0,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, url=url, attempts=attempts)
        self.status_code = status_code
        self.label = label
        self.retry_after = retry_after


class FetchNetworkError(FetchError):
    """Raised on invalid URLs or exhausted network/timeout failures."""


def clear_robots_cache() -> None:
    """Clear all cached ``robots.txt`` entries."""
    with _STATE_LOCK:
        _ROBOTS_CACHE.clear()


def reset_rate_limiter() -> None:
    """Clear recorded per-origin request timestamps."""
    with _STATE_LOCK:
        _LAST_REQUEST_BY_ORIGIN.clear()


def _validate_http_url(url: str) -> tuple[str, str]:
    """Validate an HTTP(S) URL and return ``(origin, cleaned_url)``."""
    if not isinstance(url, str):
        raise ValueError(f"Invalid HTTP(S) URL: {url!r}")
    safe_url = _redact_url(url)
    cleaned_url = url.strip()
    if not cleaned_url or _WHITESPACE_PATTERN.search(cleaned_url):
        raise ValueError(f"Invalid HTTP(S) URL: {safe_url!r}")
    try:
        parsed = urlsplit(cleaned_url)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid HTTP(S) URL: {safe_url!r}") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Invalid HTTP(S) URL: {safe_url!r}")
    origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return origin, cleaned_url


def _redact_url(url: str) -> str:
    """Strip any embedded username/password from a URL for safe logging."""
    if not isinstance(url, str):
        return "<invalid-url>"
    cleaned = url.strip()
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        return "<invalid-url>"
    if parsed.username is None and parsed.password is None:
        return cleaned
    hostname = parsed.hostname or ""
    host_part = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"***@{host_part}:{port}" if port is not None else f"***@{host_part}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _redact_text(text: str) -> str:
    """Mask embedded URL userinfo (``user:pass@``) inside free-form error text."""
    return _URL_USERINFO_PATTERN.sub(r"\1***@", text)


def _proxy_cache_key(proxy: Mapping[str, str] | None) -> str:
    """Return a SHA-256 cache key for a proxy mapping without storing credentials."""
    if not proxy:
        return "direct"
    canonical = json.dumps(
        {str(key): str(value) for key, value in sorted(proxy.items())},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _redact_proxy(proxy: Mapping[str, str] | None) -> str:
    """Return a secret-safe string representation of a proxy mapping."""
    if not proxy:
        return "none"
    redacted = {str(key): _redact_url(str(value)) for key, value in sorted(proxy.items())}
    return json.dumps(redacted, sort_keys=True)


def _redact_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of headers with sensitive header values masked."""
    return {
        name: "[REDACTED]" if name.lower() in _SENSITIVE_HEADERS else value
        for name, value in headers.items()
    }


def _detect_meta_charset(raw_bytes: bytes | bytearray | None) -> str | None:
    """Return a valid charset declared in the first 4 KiB of HTML, or ``None``."""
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


def _apply_encoding(response: requests.Response) -> None:
    """Keep HTTP Content-Type charset when present, else use HTML meta charset or UTF-8."""
    content_type = response.headers.get("Content-Type", "")
    if _CHARSET_PATTERN.search(content_type):
        return
    response.encoding = _detect_meta_charset(getattr(response, "content", None)) or "utf-8"


def _parse_retry_after(
    header_value: str | None,
    *,
    now_utc: datetime | None = None,
) -> float | None:
    """Parse an HTTP ``Retry-After`` header (delta-seconds or HTTP-date) into seconds."""
    if not header_value or not isinstance(header_value, str):
        return None
    value = header_value.strip()
    if not value:
        return None
    try:
        delta = float(value)
    except ValueError:
        pass
    else:
        return delta if math.isfinite(delta) and delta >= 0.0 else None

    try:
        target_dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if target_dt.tzinfo is None:
        target_dt = target_dt.replace(tzinfo=timezone.utc)
    current_utc = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if current_utc.tzinfo is None:
        current_utc = current_utc.replace(tzinfo=timezone.utc)
    delta_seconds = (target_dt - current_utc).total_seconds()
    if not math.isfinite(delta_seconds):
        return None
    return max(0.0, delta_seconds)


def _wait_for_rate_limit(
    origin: str,
    rate_limit_seconds: float,
    jitter_seconds: float,
    *,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
    random_fn: Callable[[float, float], float],
) -> float:
    """Sleep outside the module lock to enforce per-origin spacing with random jitter."""
    with _STATE_LOCK:
        last_ts = _LAST_REQUEST_BY_ORIGIN.get(origin)
    jitter = max(0.0, random_fn(0.0, jitter_seconds)) if jitter_seconds > 0 else 0.0
    target_gap = max(0.0, rate_limit_seconds) + jitter
    if last_ts is None:
        wait = 0.0
    else:
        elapsed = clock_fn() - last_ts
        wait = max(0.0, target_gap - elapsed)
    if wait > 0:
        logger.debug("Rate-limiting %s for %.3fs", _redact_url(origin), wait)
        sleep_fn(wait)
    return wait


def _record_request_time(origin: str, clock_fn: Callable[[], float]) -> None:
    """Record the latest request timestamp for ``origin``."""
    with _STATE_LOCK:
        _LAST_REQUEST_BY_ORIGIN[origin] = clock_fn()


def _compute_retry_delay(
    attempt_index: int,
    backoff_factor: float,
    max_backoff_seconds: float,
    jitter_seconds: float,
    retry_after: float | None,
    *,
    random_fn: Callable[[float, float], float],
) -> float:
    """Compute retry delay using ``Retry-After`` or exponential backoff with jitter."""
    jitter = max(0.0, random_fn(0.0, jitter_seconds)) if jitter_seconds > 0 else 0.0
    if retry_after is not None:
        return min(max_backoff_seconds, max(0.0, retry_after) + jitter)
    if backoff_factor == 0.0:
        exp_delay = 0.0
    else:
        try:
            exp_delay = backoff_factor * (2**attempt_index)
        except OverflowError:
            exp_delay = max_backoff_seconds
    return min(max_backoff_seconds, exp_delay + jitter)


def _resolve_headers(
    user_agent: str,
    extra_headers: Mapping[str, str] | None,
) -> tuple[dict[str, str], str]:
    """Copy caller headers and return ``(headers, effective_user_agent)``."""
    resolved = dict(extra_headers) if extra_headers else {}
    effective_ua: str | None = None
    for key, value in resolved.items():
        if key.lower() == "user-agent":
            effective_ua = value
            break
    if effective_ua is None:
        resolved["User-Agent"] = user_agent
        effective_ua = user_agent
    return resolved, effective_ua


def _validate_float_param(value: object, *, name: str, allow_zero: bool) -> float:
    """Validate that a numeric parameter is finite, non-boolean, and within range."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if allow_zero and numeric < 0.0:
        raise ValueError(f"{name} must be >= 0, got {value!r}")
    if not allow_zero and numeric <= 0.0:
        raise ValueError(f"{name} must be > 0, got {value!r}")
    return numeric


def _validate_int_param(value: object, *, name: str) -> int:
    """Validate that a count parameter is a non-negative non-boolean integer."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a non-negative integer, got {value!r}")
    if value < 0:
        raise ValueError(f"{name} must be >= 0, got {value!r}")
    return value


def _validate_fetch_params(
    *,
    timeout: object,
    rate_limit_seconds: object,
    max_retries: object,
    backoff_factor: object,
    max_backoff_seconds: object,
    jitter_seconds: object,
) -> tuple[float, float, int, float, float, float]:
    """Validate all numeric parameters before making any network request."""
    return (
        _validate_float_param(timeout, name="timeout", allow_zero=False),
        _validate_float_param(rate_limit_seconds, name="rate_limit_seconds", allow_zero=True),
        _validate_int_param(max_retries, name="max_retries"),
        _validate_float_param(backoff_factor, name="backoff_factor", allow_zero=True),
        _validate_float_param(max_backoff_seconds, name="max_backoff_seconds", allow_zero=True),
        _validate_float_param(jitter_seconds, name="jitter_seconds", allow_zero=True),
    )


def configure_logging(
    log_file: str | Path | None = DEFAULT_LOG_PATH,
    level: int = logging.INFO,
) -> logging.Logger:
    """Configure stderr and optional UTF-8 file logging for fetcher and pipeline."""
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")

    file_handler: logging.FileHandler | None = None
    if log_file is not None:
        log_path = Path(log_file).expanduser()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        setattr(file_handler, _HANDLER_ATTR, True)

    target_loggers = (logger, logging.getLogger("pipeline"))
    closed_ids: set[int] = set()
    for target in target_loggers:
        for existing in list(target.handlers):
            if getattr(existing, _HANDLER_ATTR, False):
                target.removeHandler(existing)
                if id(existing) not in closed_ids:
                    existing.close()
                    closed_ids.add(id(existing))

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)
    setattr(stderr_handler, _HANDLER_ATTR, True)

    for target in target_loggers:
        target.setLevel(level)
        target.propagate = False
        target.addHandler(stderr_handler)
        if file_handler is not None:
            target.addHandler(file_handler)
    return logger


def is_allowed_by_robots(
    url: str,
    user_agent: str = USER_AGENT,
    *,
    session: requests.Session | None = None,
    proxy: Mapping[str, str] | None = None,
    timeout: float = TIMEOUT_SECONDS,
    cache_ttl_seconds: float = 3600.0,
    clock_fn: Callable[[], float] = time.monotonic,
) -> bool:
    """Check whether fetching ``url`` is permitted by the site's ``robots.txt``.

    Args:
        url: Target HTTP(S) URL to evaluate.
        user_agent: User-Agent string identifying this crawler.
        session: Optional caller-managed ``requests.Session`` to reuse.
        proxy: Optional requests-compatible proxy mapping.
        timeout: Maximum request timeout in seconds.
        cache_ttl_seconds: How long parsed/allow/deny ``robots.txt`` entries stay cached.
        clock_fn: Monotonic clock function for cache expiration checks.

    Returns:
        ``True`` if fetching ``url`` is permitted, otherwise ``False``.
    """
    try:
        origin, cleaned_url = _validate_http_url(url)
    except ValueError:
        logger.warning("Invalid URL for robots.txt check: %s", _redact_url(url))
        return False

    cache_key = (origin, _proxy_cache_key(proxy))
    now = clock_fn()
    with _STATE_LOCK:
        cached = _ROBOTS_CACHE.get(cache_key)
        if cached is not None:
            cached_at, cached_parser = cached
            if (now - cached_at) < cache_ttl_seconds:
                if cached_parser is None:
                    logger.debug(
                        "robots.txt cache hit (missing/allow) for %s via proxy=%s",
                        _redact_url(origin),
                        _redact_proxy(proxy),
                    )
                    return True
                allowed = bool(cached_parser.can_fetch(user_agent, cleaned_url))
                logger.debug(
                    "robots.txt cache hit (allowed=%s) for %s via proxy=%s",
                    allowed,
                    _redact_url(cleaned_url),
                    _redact_proxy(proxy),
                )
                return allowed

    robots_url = f"{origin}/robots.txt"
    safe_robots_url = _redact_url(robots_url)
    safe_proxy = _redact_proxy(proxy)
    proxies_arg = dict(proxy) if proxy else None
    request_headers = {"User-Agent": user_agent}

    logger.debug(
        "Fetching robots.txt from %s via proxy=%s (headers=%s)",
        safe_robots_url,
        safe_proxy,
        _redact_headers(request_headers),
    )

    try:
        if session is not None:
            response = session.get(
                robots_url,
                headers=request_headers,
                proxies=proxies_arg,
                timeout=timeout,
            )
        else:
            with requests.Session() as tmp_session:
                response = tmp_session.get(
                    robots_url,
                    headers=request_headers,
                    proxies=proxies_arg,
                    timeout=timeout,
                )
    except _NON_RETRYABLE_REQUEST_EXCEPTIONS as exc:
        logger.warning(
            "Invalid robots.txt request for %s (proxy=%s): %s; failing closed without caching",
            safe_robots_url,
            safe_proxy,
            _redact_text(str(exc)),
        )
        return False
    except requests.Timeout as exc:
        logger.warning(
            "Timed out fetching robots.txt from %s (proxy=%s): %s; failing closed without caching",
            safe_robots_url,
            safe_proxy,
            _redact_text(str(exc)),
        )
        return False
    except requests.ConnectionError as exc:
        logger.warning(
            "Connection error fetching robots.txt from %s (proxy=%s): %s; "
            "failing closed without caching",
            safe_robots_url,
            safe_proxy,
            _redact_text(str(exc)),
        )
        return False
    except requests.RequestException as exc:
        logger.warning(
            "Request failed fetching robots.txt from %s (proxy=%s): %s; "
            "failing closed without caching",
            safe_robots_url,
            safe_proxy,
            _redact_text(str(exc)),
        )
        return False

    status = response.status_code
    if status == 200:
        _apply_encoding(response)
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(response.text.splitlines())
        with _STATE_LOCK:
            _ROBOTS_CACHE[cache_key] = (now, parser)
        allowed = bool(parser.can_fetch(user_agent, cleaned_url))
        logger.debug(
            "Parsed robots.txt from %s (allowed=%s) via proxy=%s",
            safe_robots_url,
            allowed,
            safe_proxy,
        )
        return allowed

    if status in ROBOTS_ALLOW_STATUS_CODES:
        with _STATE_LOCK:
            _ROBOTS_CACHE[cache_key] = (now, None)
        logger.debug(
            "robots.txt returned %s %s for %s; caching allow",
            status,
            describe_status(status),
            safe_robots_url,
        )
        return True

    if status in ROBOTS_DENY_STATUS_CODES:
        deny_parser = RobotFileParser()
        deny_parser.set_url(robots_url)
        deny_parser.parse(["User-agent: *", "Disallow: /"])
        with _STATE_LOCK:
            _ROBOTS_CACHE[cache_key] = (now, deny_parser)
        logger.warning(
            "robots.txt returned %s %s for %s (proxy=%s); caching deny-all",
            status,
            describe_status(status),
            safe_robots_url,
            safe_proxy,
        )
        return False

    logger.warning(
        "robots.txt returned %s %s for %s (proxy=%s); failing closed without caching",
        status,
        describe_status(status),
        safe_robots_url,
        safe_proxy,
    )
    return False


def fetch_page(
    url: str,
    proxy: dict[str, str] | None = None,
    timeout: float = TIMEOUT_SECONDS,
    rate_limit_seconds: float = 1.0,
    *,
    user_agent: str = USER_AGENT,
    headers: Mapping[str, str] | None = None,
    max_retries: int = 3,
    backoff_factor: float = 1.0,
    max_backoff_seconds: float = 60.0,
    jitter_seconds: float = 0.5,
    respect_robots: bool = True,
    session: requests.Session | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    random_fn: Callable[[float, float], float] = random.uniform,
) -> str:
    """Fetch HTML for ``url`` with robots.txt checks, rate limiting, retries, and backoff.

    Args:
        url: Target HTTP(S) URL to download.
        proxy: Optional requests-compatible proxy mapping (``http`` / ``https``).
        timeout: Maximum request timeout in seconds (must be ``> 0``).
        rate_limit_seconds: Minimum delay between consecutive requests to the same origin.
        user_agent: Default User-Agent used when ``headers`` omits ``User-Agent``.
        headers: Optional extra HTTP request headers.
        max_retries: Maximum retry attempts after the initial request (must be ``>= 0``).
        backoff_factor: Base exponential backoff delay in seconds.
        max_backoff_seconds: Maximum sleep clamp for backoff or ``Retry-After`` delays.
        jitter_seconds: Upper bound for random additive jitter in seconds.
        respect_robots: When ``True``, check ``robots.txt`` before requesting ``url``.
        session: Optional caller-managed ``requests.Session`` (not closed by this function).
        sleep_fn: Sleep callable (injectable for offline tests).
        clock_fn: Monotonic clock callable (injectable for offline tests).
        random_fn: Random float callable ``(low, high) -> float`` (injectable for tests).

    Returns:
        Decoded HTML text returned by the server.

    Raises:
        ValueError: On invalid numeric parameters.
        RobotsDisallowedError: When ``respect_robots=True`` and access is disallowed/uncertain.
        FetchHTTPError: On non-2xx HTTP responses after honoring retry policy.
        FetchNetworkError: On invalid URL or exhausted timeout/connection errors.
    """
    (
        valid_timeout,
        valid_rate_limit,
        valid_max_retries,
        valid_backoff,
        valid_max_backoff,
        valid_jitter,
    ) = _validate_fetch_params(
        timeout=timeout,
        rate_limit_seconds=rate_limit_seconds,
        max_retries=max_retries,
        backoff_factor=backoff_factor,
        max_backoff_seconds=max_backoff_seconds,
        jitter_seconds=jitter_seconds,
    )

    try:
        origin, cleaned_url = _validate_http_url(url)
    except ValueError as exc:
        safe_invalid = _redact_url(url)
        logger.error("Invalid HTTP(S) URL: %s", safe_invalid)
        raise FetchNetworkError(str(exc), url=url, attempts=0) from exc

    safe_url = _redact_url(cleaned_url)
    safe_proxy = _redact_proxy(proxy)
    req_headers, effective_ua = _resolve_headers(user_agent, headers)
    safe_headers = _redact_headers(req_headers)

    def _run(active_session: requests.Session) -> str:
        if respect_robots and not is_allowed_by_robots(
            cleaned_url,
            effective_ua,
            session=active_session,
            proxy=proxy,
            timeout=valid_timeout,
            clock_fn=clock_fn,
        ):
            logger.warning(
                "Blocked or unreachable robots.txt for %s (proxy=%s)",
                safe_url,
                safe_proxy,
            )
            raise RobotsDisallowedError(
                f"Blocked or unreachable robots.txt for {safe_url}",
                url=cleaned_url,
                attempts=0,
            )

        total_attempts = valid_max_retries + 1
        for attempt_num in range(1, total_attempts + 1):
            _wait_for_rate_limit(
                origin,
                valid_rate_limit,
                valid_jitter,
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
                random_fn=random_fn,
            )

            logger.info(
                "Attempt %d/%d: GET %s (proxy=%s)",
                attempt_num,
                total_attempts,
                safe_url,
                safe_proxy,
            )
            logger.debug("Request headers for %s: %s", safe_url, safe_headers)

            start_ts = clock_fn()
            try:
                try:
                    response = active_session.get(
                        cleaned_url,
                        headers=req_headers,
                        proxies=proxy,
                        timeout=valid_timeout,
                    )
                finally:
                    _record_request_time(origin, clock_fn)
            except _NON_RETRYABLE_REQUEST_EXCEPTIONS as exc:
                elapsed_ms = max(0.0, (clock_fn() - start_ts) * 1000.0)
                safe_err = _redact_text(str(exc))
                logger.error(
                    "Invalid request for %s after %.1f ms on attempt %d/%d: %s",
                    safe_url,
                    elapsed_ms,
                    attempt_num,
                    total_attempts,
                    safe_err,
                )
                raise FetchNetworkError(
                    f"Invalid request for {safe_url}: {safe_err}",
                    url=cleaned_url,
                    attempts=attempt_num,
                ) from exc
            except requests.Timeout as exc:
                elapsed_ms = max(0.0, (clock_fn() - start_ts) * 1000.0)
                safe_err = _redact_text(str(exc))
                if attempt_num == total_attempts:
                    logger.error(
                        "Exhausted retries after %s for %s (%d/%d attempts, %.1f ms): %s",
                        type(exc).__name__,
                        safe_url,
                        attempt_num,
                        total_attempts,
                        elapsed_ms,
                        safe_err,
                    )
                    raise FetchNetworkError(
                        f"Timed out fetching {safe_url} after {attempt_num} attempt(s): {safe_err}",
                        url=cleaned_url,
                        attempts=attempt_num,
                    ) from exc
                delay = _compute_retry_delay(
                    attempt_num - 1,
                    valid_backoff,
                    valid_max_backoff,
                    valid_jitter,
                    None,
                    random_fn=random_fn,
                )
                logger.warning(
                    "%s fetching %s on attempt %d/%d (%.1f ms); retrying in %.2fs (attempt %d/%d)",
                    type(exc).__name__,
                    safe_url,
                    attempt_num,
                    total_attempts,
                    elapsed_ms,
                    delay,
                    attempt_num + 1,
                    total_attempts,
                )
                sleep_fn(delay)
                continue
            except requests.ConnectionError as exc:
                elapsed_ms = max(0.0, (clock_fn() - start_ts) * 1000.0)
                safe_err = _redact_text(str(exc))
                if attempt_num == total_attempts:
                    logger.error(
                        "Exhausted retries after %s for %s (%d/%d attempts, %.1f ms): %s",
                        type(exc).__name__,
                        safe_url,
                        attempt_num,
                        total_attempts,
                        elapsed_ms,
                        safe_err,
                    )
                    raise FetchNetworkError(
                        f"Connection error fetching {safe_url} after {attempt_num} attempt(s): "
                        f"{safe_err}",
                        url=cleaned_url,
                        attempts=attempt_num,
                    ) from exc
                delay = _compute_retry_delay(
                    attempt_num - 1,
                    valid_backoff,
                    valid_max_backoff,
                    valid_jitter,
                    None,
                    random_fn=random_fn,
                )
                logger.warning(
                    "%s fetching %s on attempt %d/%d (%.1f ms); retrying in %.2fs (attempt %d/%d)",
                    type(exc).__name__,
                    safe_url,
                    attempt_num,
                    total_attempts,
                    elapsed_ms,
                    delay,
                    attempt_num + 1,
                    total_attempts,
                )
                sleep_fn(delay)
                continue
            except requests.RequestException as exc:
                elapsed_ms = max(0.0, (clock_fn() - start_ts) * 1000.0)
                safe_err = _redact_text(str(exc))
                logger.error(
                    "Request failed for %s after %.1f ms on attempt %d/%d: %s",
                    safe_url,
                    elapsed_ms,
                    attempt_num,
                    total_attempts,
                    safe_err,
                )
                raise FetchNetworkError(
                    f"Request failed for {safe_url}: {safe_err}",
                    url=cleaned_url,
                    attempts=attempt_num,
                ) from exc

            elapsed_ms = max(0.0, (clock_fn() - start_ts) * 1000.0)
            status = response.status_code

            if 200 <= status < 300:
                _apply_encoding(response)
                body = response.text
                logger.info(
                    "HTTP %d %s for %s (%d chars, %.1f ms, attempt %d/%d)",
                    status,
                    describe_status(status),
                    safe_url,
                    len(body),
                    elapsed_ms,
                    attempt_num,
                    total_attempts,
                )
                return body

            label = describe_status(status)
            if status in RETRYABLE_STATUS_CODES:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                reason = "rate limited" if status == 429 else "server error"
                retry_after_note = (
                    f"Retry-After={retry_after:.2f}s"
                    if retry_after is not None
                    else "no valid Retry-After"
                )
                if attempt_num == total_attempts:
                    logger.error(
                        "Exhausted retries on HTTP %d %s (%s, %s) for %s (%d/%d attempts, %.1f ms)",
                        status,
                        label,
                        reason,
                        retry_after_note,
                        safe_url,
                        attempt_num,
                        total_attempts,
                        elapsed_ms,
                    )
                    raise FetchHTTPError(
                        f"HTTP {status} {label} ({reason}) for {safe_url} "
                        f"after {attempt_num} attempt(s)",
                        url=cleaned_url,
                        status_code=status,
                        label=label,
                        attempts=attempt_num,
                        retry_after=retry_after,
                    )
                delay = _compute_retry_delay(
                    attempt_num - 1,
                    valid_backoff,
                    valid_max_backoff,
                    valid_jitter,
                    retry_after,
                    random_fn=random_fn,
                )
                logger.warning(
                    "HTTP %d %s (%s, %s) for %s on attempt %d/%d (%.1f ms); "
                    "retrying in %.2fs (attempt %d/%d)",
                    status,
                    label,
                    reason,
                    retry_after_note,
                    safe_url,
                    attempt_num,
                    total_attempts,
                    elapsed_ms,
                    delay,
                    attempt_num + 1,
                    total_attempts,
                )
                sleep_fn(delay)
                continue

            detail = (
                "access refused; not retrying"
                if status == 403
                else "non-retryable status; not retrying"
            )
            logger.warning(
                "HTTP %d %s (%s) for %s on attempt %d/%d (%.1f ms)",
                status,
                label,
                detail,
                safe_url,
                attempt_num,
                total_attempts,
                elapsed_ms,
            )
            raise FetchHTTPError(
                f"HTTP {status} {label} ({detail}) for {safe_url}",
                url=cleaned_url,
                status_code=status,
                label=label,
                attempts=attempt_num,
            )

        raise AssertionError("Retry loop exited unexpectedly")

    if session is not None:
        return _run(session)
    with requests.Session() as active_session:
        return _run(active_session)


def main(argv: list[str] | None = None) -> int:
    """Run the polite fetcher CLI and return a process exit code."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Fetch a web page politely with robots.txt checks, rate limiting, and retries."
    )
    parser.add_argument(
        "url",
        nargs="?",
        default=DEFAULT_URL,
        help=f"URL to fetch (default: {DEFAULT_URL})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=TIMEOUT_SECONDS,
        help=f"Request timeout in seconds (default: {TIMEOUT_SECONDS})",
    )
    parser.add_argument(
        "--rate-limit",
        type=float,
        default=1.0,
        help="Minimum delay between requests to the same origin in seconds (default: 1.0)",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=3,
        help="Maximum retry attempts after the initial request (default: 3)",
    )
    parser.add_argument(
        "--backoff-factor",
        type=float,
        default=1.0,
        help="Base exponential backoff delay in seconds (default: 1.0)",
    )
    parser.add_argument(
        "--max-backoff",
        type=float,
        default=60.0,
        help="Maximum backoff or Retry-After delay clamp in seconds (default: 60.0)",
    )
    parser.add_argument(
        "--jitter",
        type=float,
        default=0.5,
        help="Maximum random additive jitter in seconds (default: 0.5)",
    )
    parser.add_argument(
        "--ignore-robots",
        action="store_true",
        help="Skip robots.txt check before fetching the target URL.",
    )
    parser.add_argument(
        "--check-robots-only",
        action="store_true",
        help="Only check robots.txt and print a JSON result without fetching the page.",
    )
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Write fetched HTML (UTF-8) to this file and print a JSON summary to stdout.",
    )
    parser.add_argument(
        "--log-file",
        default=str(DEFAULT_LOG_PATH),
        help=(
            f"Log file path (default: {DEFAULT_LOG_PATH}); "
            "pass empty string or 'none' to disable file logging."
        ),
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="Logging verbosity for stderr and log file (default: INFO).",
    )
    args = parser.parse_args(argv)

    log_file_arg: str | None = args.log_file
    if log_file_arg is not None and log_file_arg.strip().lower() in {"", "none"}:
        log_file_arg = None

    try:
        configure_logging(log_file=log_file_arg, level=getattr(logging, args.log_level))
    except OSError as exc:
        print(f"Failed to configure logging: {exc}", file=sys.stderr)
        return 4

    try:
        _validate_fetch_params(
            timeout=args.timeout,
            rate_limit_seconds=args.rate_limit,
            max_retries=args.max_retries,
            backoff_factor=args.backoff_factor,
            max_backoff_seconds=args.max_backoff,
            jitter_seconds=args.jitter,
        )
    except ValueError as exc:
        logger.error("Invalid CLI parameter: %s", exc)
        return 4

    if args.check_robots_only:
        allowed = is_allowed_by_robots(args.url, USER_AGENT, timeout=args.timeout)
        print(json.dumps({"url": _redact_url(args.url), "allowed": allowed}))
        return 0 if allowed else 3

    try:
        html = fetch_page(
            args.url,
            timeout=args.timeout,
            rate_limit_seconds=args.rate_limit,
            max_retries=args.max_retries,
            backoff_factor=args.backoff_factor,
            max_backoff_seconds=args.max_backoff,
            jitter_seconds=args.jitter,
            respect_robots=not args.ignore_robots,
        )
    except FetchHTTPError:
        return 1
    except FetchNetworkError:
        return 2
    except RobotsDisallowedError:
        return 3
    except ValueError as exc:
        logger.error("Invalid CLI parameter: %s", exc)
        return 4

    if args.output:
        output_path = Path(args.output)
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(html, encoding="utf-8")
        except OSError as exc:
            logger.error("Failed to write output file %s: %s", output_path, exc)
            return 4
        print(
            json.dumps(
                {
                    "url": _redact_url(args.url),
                    "output": str(output_path),
                    "bytes": len(html.encode("utf-8")),
                    "chars": len(html),
                }
            )
        )
    else:
        sys.stdout.write(html)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

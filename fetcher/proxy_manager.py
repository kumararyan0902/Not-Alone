"""Geo-aware proxy building, rotation, redaction, and IP-echo helpers."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import importlib.util
import json
import math
import os
import re
import sys
import threading
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

SUPPORTED_PROXY_SCHEMES: frozenset[str] = frozenset({"http", "https", "socks5", "socks5h"})
SOCKS_SCHEMES: frozenset[str] = frozenset({"socks5", "socks5h"})
DEFAULT_ECHO_URL = "https://httpbin.org/ip"

_COUNTRY_CODE_RE = re.compile(r"^[A-Za-z]{2}$")
_COUNTRY_PREFIX_RE = re.compile(r"^([A-Za-z]{2})=(.*)$")
_URL_CREDS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]+)@")
_WHITESPACE_RE = re.compile(r"\s")


@dataclass(frozen=True)
class ProxyEntry:
    """Normalized proxy pool entry."""

    url: str
    country: str | None = None
    user: str = ""
    password: str = ""
    label: str = ""


_ROTATION_LOCK = threading.Lock()
_ROTATION_INDEX: dict[tuple[str, tuple[str, ...]], int] = {}


def reset_rotation_state() -> None:
    """Clear round-robin proxy rotation indices."""
    with _ROTATION_LOCK:
        _ROTATION_INDEX.clear()


def _normalize_country(country: str | None) -> str | None:
    """Validate and uppercase a 2-letter ISO country code, or return ``None``."""
    if country is None:
        return None
    if not isinstance(country, str):
        raise ValueError(f"Invalid 2-letter ISO country code: {country!r}")
    cleaned = country.strip()
    if not cleaned:
        return None
    if not _COUNTRY_CODE_RE.match(cleaned):
        raise ValueError(f"Invalid 2-letter ISO country code: {country!r}")
    return cleaned.upper()


def _substitute_country(text: str, norm_country: str | None) -> str:
    """Replace ``{country}`` (lower) and ``{COUNTRY}`` (upper) placeholders."""
    if "{country}" not in text and "{COUNTRY}" not in text:
        return text
    if norm_country is None:
        raise ValueError(
            "Proxy template uses {country}/{COUNTRY} placeholder but target_country is empty"
        )
    return text.replace("{country}", norm_country.lower()).replace("{COUNTRY}", norm_country)


def _redact_text(text: str) -> str:
    """Scrub embedded ``scheme://user:pass@`` substrings from error messages."""
    return _URL_CREDS_RE.sub(r"\1***@", text)


def redact_proxy_url(url: str) -> str:
    """Return ``url`` with any embedded userinfo replaced by ``***@``."""
    if not isinstance(url, str):
        return "<invalid-proxy-url>"
    cleaned = url.strip()
    if not cleaned:
        return cleaned
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        scrubbed = _URL_CREDS_RE.sub(r"\1***@", cleaned)
        return scrubbed if scrubbed != cleaned else "<invalid-proxy-url>"
    if parsed.username is None and parsed.password is None and "@" not in parsed.netloc:
        return cleaned
    hostname = parsed.hostname or ""
    if not hostname:
        scrubbed = _URL_CREDS_RE.sub(r"\1***@", cleaned)
        return scrubbed if scrubbed != cleaned else "<invalid-proxy-url>"
    host_part = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"***@{host_part}:{port}" if port is not None else f"***@{host_part}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def redact_proxy_dict(proxy: Mapping[str, str] | None) -> dict[str, str] | None:
    """Return a copy of ``proxy`` with credentials masked, without mutating input."""
    if not proxy:
        return None
    return {key: redact_proxy_url(value) for key, value in proxy.items()}


def check_socks_dependency(proxy: Mapping[str, str] | None) -> None:
    """Ensure PySocks is installed when a proxy mapping uses a SOCKS scheme.

    ``socks5h://`` delegates DNS resolution to the proxy server (preventing local DNS
    leaks), whereas ``socks5://`` resolves hostnames locally before tunneling.
    """
    if not proxy:
        return
    for url in proxy.values():
        if isinstance(url, str) and urlsplit(url.strip()).scheme.lower() in SOCKS_SCHEMES:
            if importlib.util.find_spec("socks") is None:
                raise RuntimeError(
                    'SOCKS proxy requires optional dependency: pip install "requests[socks]"'
                )


def _resolve_embedded_userinfo(raw_netloc: str, norm_country: str | None) -> str:
    """Substitute country placeholders in embedded userinfo without double-encoding."""
    raw_userinfo, sep, _ = raw_netloc.rpartition("@")
    if not sep or not raw_userinfo:
        return ""
    raw_user, colon, raw_pass = raw_userinfo.partition(":")
    dec_user = unquote(raw_user)
    dec_pass = unquote(raw_pass) if colon else ""
    user_has_ph = "{country}" in dec_user or "{COUNTRY}" in dec_user
    pass_has_ph = "{country}" in dec_pass or "{COUNTRY}" in dec_pass
    if not user_has_ph and not pass_has_ph:
        return raw_userinfo
    enc_user = quote(_substitute_country(dec_user, norm_country), safe="") if user_has_ph else raw_user
    if not colon:
        return enc_user
    enc_pass = quote(_substitute_country(dec_pass, norm_country), safe="") if pass_has_ph else raw_pass
    return f"{enc_user}:{enc_pass}"


def build_proxy_dict(
    proxy_url: str | None,
    proxy_user: str = "",
    proxy_pass: str = "",
    target_country: str = "",
) -> dict[str, str] | None:
    """Build a ``requests``-compatible proxy mapping for the requested country.

    Both ``http`` and ``https`` keys are always populated so HTTP->HTTPS redirects stay
    routed through the proxy. Credentials are percent-encoded inside the URL.
    """
    if proxy_url is None:
        return None
    if not isinstance(proxy_url, str):
        raise ValueError(f"proxy_url must be a string or None, got {type(proxy_url).__name__}")
    raw_url = proxy_url.strip()
    if not raw_url:
        return None
    if _WHITESPACE_RE.search(raw_url):
        raise ValueError("proxy_url must not contain whitespace")

    norm_country = _normalize_country(target_country)
    if not isinstance(proxy_user, str) or not isinstance(proxy_pass, str):
        raise ValueError("proxy_user and proxy_pass must be strings")
    if proxy_pass and not proxy_user:
        raise ValueError("proxy_pass requires proxy_user")

    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid proxy URL: {redact_proxy_url(raw_url)!r}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in SUPPORTED_PROXY_SCHEMES:
        raise ValueError(f"Unsupported proxy scheme: {scheme!r}")
    if not parsed.hostname:
        raise ValueError("proxy_url must include a hostname")

    host_part = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    hostport = f"{host_part}:{port}" if port is not None else host_part

    if proxy_user:
        enc_user = quote(_substitute_country(proxy_user, norm_country), safe="")
        userinfo = f"{enc_user}:{quote(proxy_pass, safe='')}" if proxy_pass else enc_user
    elif parsed.username is not None:
        userinfo = _resolve_embedded_userinfo(parsed.netloc, norm_country)
    else:
        userinfo = ""

    path = _substitute_country(parsed.path, norm_country)
    query = _substitute_country(parsed.query, norm_country)
    netloc = f"{userinfo}@{hostport}" if userinfo else hostport
    final_url = urlunsplit((scheme, netloc, path, query, ""))
    return {"http": final_url, "https": final_url}


def _validate_entry_url(url: object) -> str:
    """Validate that a pool entry URL is non-empty and uses a supported scheme."""
    if not isinstance(url, str):
        raise ValueError("Proxy entry URL must be a string")
    cleaned = url.strip()
    if not cleaned or _WHITESPACE_RE.search(cleaned):
        raise ValueError("Proxy entry URL must be non-empty and contain no whitespace")
    try:
        scheme = urlsplit(cleaned).scheme.lower()
    except ValueError as exc:
        raise ValueError(f"Invalid proxy entry URL: {redact_proxy_url(cleaned)!r}") from exc
    if scheme not in SUPPORTED_PROXY_SCHEMES:
        raise ValueError(f"Invalid or unsupported proxy entry URL: {redact_proxy_url(cleaned)!r}")
    return cleaned


def _build_entry(
    url: object,
    country: str | None = None,
    user: object = "",
    password: object = "",
    label: object = "",
) -> ProxyEntry:
    """Construct a validated ``ProxyEntry``."""
    if not isinstance(user, str) or not isinstance(password, str) or not isinstance(label, str):
        raise ValueError("Proxy entry user, password, and label must be strings")
    return ProxyEntry(
        url=_validate_entry_url(url),
        country=_normalize_country(country),
        user=user,
        password=password,
        label=label,
    )


def parse_proxy_entry(raw_entry: str | Mapping[str, Any] | ProxyEntry) -> ProxyEntry:
    """Parse a string (``[CC=]url``), mapping, or ``ProxyEntry`` into a ``ProxyEntry``."""
    if isinstance(raw_entry, ProxyEntry):
        return _build_entry(
            raw_entry.url, raw_entry.country, raw_entry.user, raw_entry.password, raw_entry.label
        )
    if isinstance(raw_entry, Mapping):
        if "url" in raw_entry:
            return _build_entry(
                raw_entry["url"],
                raw_entry.get("country"),
                raw_entry.get("user", ""),
                raw_entry.get("password", ""),
                raw_entry.get("label", ""),
            )
        if "https" in raw_entry or "http" in raw_entry:
            return _build_entry(raw_entry.get("https") or raw_entry.get("http"), raw_entry.get("country"))
        raise ValueError("Proxy mapping must contain 'url', 'http', or 'https'")
    if isinstance(raw_entry, str):
        cleaned = raw_entry.strip()
        if not cleaned:
            raise ValueError("Proxy entry must not be empty")
        match = _COUNTRY_PREFIX_RE.match(cleaned)
        if match:
            return _build_entry(match.group(2), match.group(1))
        return _build_entry(cleaned)
    raise ValueError(f"Unsupported proxy entry type: {type(raw_entry).__name__}")


def load_proxy_pool(raw_pool: str) -> list[ProxyEntry]:
    """Parse a comma- or newline-delimited proxy pool string (ignoring blank/# lines)."""
    if not isinstance(raw_pool, str):
        raise ValueError(f"raw_pool must be a string, got {type(raw_pool).__name__}")
    entries: list[ProxyEntry] = []
    for line in raw_pool.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for item in stripped.split(","):
            token = item.strip()
            if token:
                entries.append(parse_proxy_entry(token))
    return entries


def _select_candidates(
    proxies: Sequence[ProxyEntry | Mapping[str, Any] | str] | None,
    country: str = "",
    *,
    allow_global_fallback: bool = True,
) -> tuple[str | None, list[ProxyEntry]]:
    """Return ``(normalized_country, eligible_entries)`` for a proxy pool."""
    norm_country = _normalize_country(country)
    if not proxies:
        return (norm_country, [])
    entries = [parse_proxy_entry(item) for item in proxies]
    if norm_country is None:
        candidates = entries
    else:
        candidates = [entry for entry in entries if entry.country == norm_country]
        if not candidates and allow_global_fallback:
            candidates = [entry for entry in entries if entry.country is None]
    return (norm_country, candidates)


def count_eligible_proxies(
    proxies: Sequence[ProxyEntry | Mapping[str, Any] | str] | None,
    country: str = "",
    *,
    allow_global_fallback: bool = True,
) -> int:
    """Count proxies eligible for ``country`` without advancing rotation state."""
    _, candidates = _select_candidates(
        proxies,
        country,
        allow_global_fallback=allow_global_fallback,
    )
    return len(candidates)


def get_next_proxy(
    proxies: Sequence[ProxyEntry | Mapping[str, Any] | str] | None,
    country: str = "",
    *,
    allow_global_fallback: bool = True,
) -> dict[str, str] | None:
    """Select the next proxy via thread-safe round-robin for the requested country."""
    norm_country, candidates = _select_candidates(
        proxies,
        country,
        allow_global_fallback=allow_global_fallback,
    )
    if not candidates:
        return None

    digests = tuple(
        hashlib.sha256(f"{e.country}|{e.url}|{e.user}".encode("utf-8")).hexdigest()
        for e in candidates
    )
    key = (norm_country or "*", digests)
    with _ROTATION_LOCK:
        idx = _ROTATION_INDEX.get(key, 0)
        selected = candidates[idx % len(candidates)]
        _ROTATION_INDEX[key] = (idx + 1) % len(candidates)

    return build_proxy_dict(selected.url, selected.user, selected.password, target_country=norm_country or "")


def verify_proxy_ip(
    proxy: dict[str, str] | None = None,
    *,
    echo_url: str = DEFAULT_ECHO_URL,
    timeout: float = 10.0,
    respect_robots: bool = True,
    fetcher_fn: Callable[..., str] | None = None,
) -> dict[str, Any]:
    """Query an IP-echo endpoint and return ``{"echo_url", "proxy", "ip"}`` (redacted)."""
    check_socks_dependency(proxy)
    if fetcher_fn is None:
        from fetcher.fetcher import fetch_page

        body = fetch_page(
            echo_url, proxy=proxy, timeout=timeout, max_retries=1,
            rate_limit_seconds=0.0, respect_robots=respect_robots,
        )
    else:
        body = fetcher_fn(echo_url, proxy=proxy, timeout=timeout, respect_robots=respect_robots)

    if not isinstance(body, str):
        raise ValueError("IP-echo response body must be JSON text")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ValueError("IP-echo response is not valid JSON") from exc
    if not isinstance(payload, Mapping):
        raise ValueError("IP-echo response JSON must be an object")

    for field in ("origin", "ip"):
        raw = payload.get(field)
        if isinstance(raw, str) and raw.strip():
            return {"echo_url": echo_url, "proxy": redact_proxy_dict(proxy), "ip": raw.strip()}
    raise ValueError("IP-echo response missing 'origin' or 'ip' field")


def _build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="python -m fetcher.proxy_manager",
        description="Build, rotate, redact, and verify geo-targeted proxy configurations.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("build", "Print a redacted proxy mapping."), ("check-ip", "Verify egress IP.")):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--proxy-url", default=None, help="Base proxy URL (env: PROXY_URL).")
        sp.add_argument("--proxy-user", default=None, help="Proxy username (env: PROXY_USER).")
        sp.add_argument("--proxy-pass", default=None, help="Proxy password (env: PROXY_PASS).")
        sp.add_argument("--country", default=None, help="2-letter ISO code (env: TARGET_COUNTRY).")
        if name == "check-ip":
            sp.add_argument("--echo-url", default=DEFAULT_ECHO_URL, help="IP-echo URL.")
            sp.add_argument("--timeout", type=float, default=10.0, help="Request timeout (> 0).")
            sp.add_argument("--ignore-robots", action="store_true", help="Skip robots.txt check.")
    rot = sub.add_parser("rotate", help="Rotate through a proxy pool.")
    rot.add_argument("--pool", default=None, help="Comma/newline proxy pool (env: PROXY_POOL).")
    rot.add_argument("--country", default=None, help="2-letter ISO code (env: TARGET_COUNTRY).")
    rot.add_argument("--count", type=int, default=1, help="Number of proxies to select (>= 1).")
    rot.add_argument("--strict-country", action="store_true", help="Disallow untagged fallback.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the ``fetcher.proxy_manager`` CLI and return an exit code."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    def _env_opt(value: str | None, env_key: str) -> str:
        return value if value is not None else os.getenv(env_key, "")

    try:
        if args.command == "build":
            country = _env_opt(args.country, "TARGET_COUNTRY")
            norm_country = _normalize_country(country)
            proxy = build_proxy_dict(
                _env_opt(args.proxy_url, "PROXY_URL"),
                _env_opt(args.proxy_user, "PROXY_USER"),
                _env_opt(args.proxy_pass, "PROXY_PASS"),
                target_country=country,
            )
            sys.stdout.write(json.dumps({"proxy": redact_proxy_dict(proxy), "country": norm_country}, indent=2) + "\n")
            sys.stderr.write(("Proxy configured" if proxy else "Direct connection (no PROXY_URL set)") + "\n")
            return 0

        if args.command == "rotate":
            if args.count < 1:
                raise ValueError("--count must be >= 1")
            country = _env_opt(args.country, "TARGET_COUNTRY")
            _normalize_country(country)
            entries = load_proxy_pool(_env_opt(args.pool, "PROXY_POOL"))
            selected = []
            for _ in range(args.count):
                chosen = get_next_proxy(entries, country, allow_global_fallback=not args.strict_country)
                if chosen is None:
                    sys.stderr.write("Error: No matching proxy available in pool\n")
                    return 3
                selected.append(redact_proxy_dict(chosen))
            sys.stdout.write(json.dumps(selected, indent=2) + "\n")
            sys.stderr.write(f"Selected {len(selected)} proxy entry(ies)\n")
            return 0

        from fetcher.fetcher import FetchError

        try:
            if not math.isfinite(args.timeout) or args.timeout <= 0:
                raise ValueError("--timeout must be a finite number > 0")
            proxy = build_proxy_dict(
                _env_opt(args.proxy_url, "PROXY_URL"),
                _env_opt(args.proxy_user, "PROXY_USER"),
                _env_opt(args.proxy_pass, "PROXY_PASS"),
                target_country=_env_opt(args.country, "TARGET_COUNTRY"),
            )
            result = verify_proxy_ip(
                proxy, echo_url=args.echo_url, timeout=args.timeout, respect_robots=not args.ignore_robots
            )
        except FetchError as exc:
            sys.stderr.write(f"Error: {_redact_text(str(exc))}\n")
            return 1
        except (ValueError, RuntimeError):
            raise
        except Exception as exc:
            sys.stderr.write(f"Error: {_redact_text(str(exc))}\n")
            return 1
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
        return 0
    except ValueError as exc:
        sys.stderr.write(f"Error: {_redact_text(str(exc))}\n")
        return 2
    except RuntimeError as exc:
        sys.stderr.write(f"Error: {_redact_text(str(exc))}\n")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())

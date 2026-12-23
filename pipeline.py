"""End-to-end pipeline orchestration and CLI for Not-Alone."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests

from cleaner.cleaner import clean_products
from config import DEFAULT_ENV_PATH, Settings, load_settings
from db.database import (
    finish_scrape_run,
    get_connection,
    init_db,
    save_product_snapshot,
    start_scrape_run,
)
from fetcher.fetch_page import TIMEOUT_SECONDS
from fetcher.fetcher import FetchNetworkError, configure_logging, fetch_page
from fetcher.proxy_manager import (
    build_proxy_dict,
    check_socks_dependency,
    count_eligible_proxies,
    get_next_proxy,
    load_proxy_pool,
    redact_proxy_dict,
)
from parser.books import (
    DEFAULT_URL as DEFAULT_BOOK_URL,
    extract_next_page_url,
    parse_books,
)

DEFAULT_TARGETS: tuple[str, ...] = (DEFAULT_BOOK_URL,)
DEFAULT_MAX_PROXY_ATTEMPTS = 3

_COUNTRY_CODE_RE = re.compile(r"^[A-Za-z]{2}$")
_URL_CREDS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]+)@")
_WHITESPACE_RE = re.compile(r"\s")

logger = logging.getLogger("pipeline")


def _redact_text(text: str) -> str:
    """Scrub embedded ``scheme://user:pass@`` substrings from text."""
    return _URL_CREDS_RE.sub(r"\1***@", text)


def _proxy_key(proxy: Mapping[str, str] | None) -> tuple[tuple[str, str], ...]:
    """Return a hashable comparison key for a proxy mapping."""
    if not proxy:
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in proxy.items()))


def _normalize_country(value: Any, *, field_name: str = "country") -> str | None:
    """Validate and uppercase an optional 2-letter ISO country code."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Invalid {field_name} (expected 2-letter ISO code): {value!r}")
    cleaned = value.strip()
    if not cleaned:
        return None
    if not _COUNTRY_CODE_RE.match(cleaned):
        raise ValueError(f"Invalid {field_name} (expected 2-letter ISO code): {value!r}")
    return cleaned.upper()


def _normalize_http_url(value: Any) -> str:
    """Validate an HTTP(S) URL, lowercase scheme/host, and drop any fragment."""
    if not isinstance(value, str):
        raise ValueError(f"Target URL must be a string, got {type(value).__name__}")
    cleaned = value.strip()
    safe_url = _redact_text(cleaned)
    if not cleaned or _WHITESPACE_RE.search(cleaned):
        raise ValueError(f"Invalid target URL: {safe_url!r}")
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid target URL: {safe_url!r}") from exc
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Invalid target URL (expected http/https): {safe_url!r}")
    return urlunsplit((scheme, parsed.netloc.lower(), parsed.path, parsed.query, ""))


def _validate_non_negative_float(value: object, *, name: str) -> float:
    """Validate that ``value`` is a finite, non-boolean float ``>= 0``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number >= 0, got {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{name} must be a finite number >= 0, got {value!r}")
    return numeric


def _validate_positive_float(value: object, *, name: str) -> float:
    """Validate that ``value`` is a finite, non-boolean float ``> 0``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number > 0, got {value!r}")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{name} must be a finite number > 0, got {value!r}")
    return numeric


def _validate_non_negative_int(value: object, *, name: str) -> int:
    """Validate that ``value`` is a non-boolean integer ``>= 0``."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0, got {value!r}")
    return value


def _validate_positive_int(value: object, *, name: str) -> int:
    """Validate that ``value`` is a non-boolean integer ``>= 1``."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _origin_key(url: str) -> tuple[str, str, int] | None:
    """Return normalized ``(scheme, hostname, effective_port)`` for an HTTP(S) URL."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        return None
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    return (scheme, parsed.hostname.lower(), effective_port)


def _validate_iso_timestamp(value: str | None) -> str:
    """Validate an ISO-8601 timestamp or return current UTC time with ``Z`` suffix."""
    if value is None:
        return (
            datetime.now(timezone.utc)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid ISO-8601 timestamp: {value!r}")
    stripped = value.strip()
    try:
        datetime.fromisoformat(stripped)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp: {value!r}") from exc
    return stripped


def _load_targets_file(path: str | Path) -> list[str | dict[str, Any]]:
    """Read a UTF-8 (BOM-safe) JSON file containing a non-empty list of targets."""
    raw_text = Path(path).expanduser().read_text(encoding="utf-8-sig")
    payload = json.loads(raw_text)
    if not isinstance(payload, list) or not payload:
        raise ValueError("Targets file must contain a non-empty JSON list.")
    return payload


def plan_jobs(
    targets: Iterable[str | Mapping[str, Any]],
    country: str = "",
) -> list[dict[str, Any]]:
    """Expand targets into normalized, deduplicated scrape job dictionaries.

    Jobs are deduplicated by ``(url, country)`` preserving first-seen order.

    Args:
        targets: Non-empty iterable of URL strings or mappings containing ``url``
            plus optional ``country`` and ``category``. Bare strings/bytes are rejected.
        country: Default 2-letter ISO country code when an item omits ``country``.

    Returns:
        Ordered list of ``{"url", "country", "category"}`` dictionaries.
    """
    if isinstance(targets, (str, bytes)):
        raise ValueError("targets must be an iterable of URLs or mappings, not a bare string")
    raw_targets = list(targets)
    if not raw_targets:
        raise ValueError("targets must contain at least one URL or target mapping")

    default_country = _normalize_country(country, field_name="country")
    seen: set[tuple[str, str]] = set()
    jobs: list[dict[str, Any]] = []

    for entry in raw_targets:
        if isinstance(entry, str):
            raw_url: Any = entry
            job_country = default_country
            category: str | None = None
        elif isinstance(entry, Mapping):
            raw_url = entry.get("url")
            raw_entry_country = entry.get("country")
            if raw_entry_country is not None and str(raw_entry_country).strip():
                job_country = _normalize_country(
                    raw_entry_country,
                    field_name="target.country",
                )
            else:
                job_country = default_country

            raw_cat = entry.get("category")
            if raw_cat is None:
                category = None
            elif isinstance(raw_cat, str):
                category = raw_cat.strip() or None
            else:
                raise ValueError(
                    f"Target category must be a string or None, got {type(raw_cat).__name__}"
                )
        else:
            raise ValueError(f"Unsupported target entry type: {type(entry).__name__}")

        norm_url = _normalize_http_url(raw_url)
        if job_country is None:
            raise ValueError("Target job requires a 2-letter country code")

        key = (norm_url, job_country)
        if key in seen:
            continue
        seen.add(key)
        jobs.append({"url": norm_url, "country": job_country, "category": category})

    return jobs


def run_pipeline(
    targets: Iterable[str | Mapping[str, Any]],
    country: str = "",
    *,
    settings: Settings | None = None,
    env_path: str | Path | None = DEFAULT_ENV_PATH,
    db_path: str | Path | None = None,
    proxy_pool: str | None = None,
    strict_country: bool = False,
    respect_robots: bool = True,
    rate_limit_seconds: float = 1.0,
    timeout: float = TIMEOUT_SECONDS,
    max_retries: int = 3,
    backoff_factor: float = 1.0,
    jitter_seconds: float = 0.5,
    max_pages: int = 5,
    max_proxy_attempts: int = DEFAULT_MAX_PROXY_ATTEMPTS,
    captured_at: str | None = None,
    notes: str | None = None,
    dry_run: bool = False,
    session: requests.Session | None = None,
    fetch_fn: Callable[..., str] | None = None,
    parse_fn: Callable[[str, str], list[dict[str, Any]]] | None = None,
    clean_fn: Callable[..., list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Run ``proxy_manager -> fetcher -> parser.books -> cleaner -> db.database``.

    Note: ``fetcher.fetcher.fetch_page`` returns decoded HTML ``str`` rather than the
    post-redirect final URL, so ``job["url"]`` is passed as ``base_url`` to ``parse_books``.
    Each job runs sequentially inside a SQLite savepoint so a failing job rolls back
    cleanly without losing previously committed jobs.

    Returns:
        A secret-safe, JSON-serializable summary dictionary.
    """
    cfg = settings if settings is not None else load_settings(env_path)
    effective_country = (
        cfg.target_country
        if isinstance(country, str) and not country.strip()
        else country
    )
    jobs = plan_jobs(targets, effective_country)
    ts = _validate_iso_timestamp(captured_at)

    valid_timeout = _validate_positive_float(timeout, name="timeout")
    valid_rate_limit = _validate_non_negative_float(
        rate_limit_seconds, name="rate_limit_seconds"
    )
    valid_max_retries = _validate_non_negative_int(max_retries, name="max_retries")
    valid_backoff = _validate_non_negative_float(backoff_factor, name="backoff_factor")
    valid_jitter = _validate_non_negative_float(jitter_seconds, name="jitter_seconds")
    valid_max_pages = _validate_positive_int(max_pages, name="max_pages")
    valid_max_proxy_attempts = _validate_positive_int(
        max_proxy_attempts, name="max_proxy_attempts"
    )

    raw_pool = cfg.proxy_pool if proxy_pool is None else proxy_pool
    if raw_pool.strip():
        try:
            pool_entries = load_proxy_pool(raw_pool)
        except ValueError as exc:
            raise ValueError(f"Invalid proxy pool: {_redact_text(str(exc))}") from None
    else:
        pool_entries = []

    proxy_configured = bool(raw_pool.strip() or cfg.proxy_url.strip())
    resolved_db_path = str(db_path) if db_path is not None else cfg.db_path
    unique_countries = {job["country"] for job in jobs}
    run_country = next(iter(unique_countries)) if len(unique_countries) == 1 else None

    def _select_proxy(job_country: str) -> dict[str, str] | None:
        if pool_entries:
            selected = get_next_proxy(
                pool_entries,
                job_country,
                allow_global_fallback=not strict_country,
            )
            if selected is None:
                raise RuntimeError(f"No proxy available for country {job_country}")
            return selected
        if cfg.proxy_url.strip():
            selected = build_proxy_dict(
                cfg.proxy_url,
                cfg.proxy_user,
                cfg.proxy_pass,
                target_country=job_country,
            )
            if selected is None:
                raise RuntimeError(
                    f"Proxy URL is configured but no proxy was selected for country {job_country}"
                )
            return selected
        if proxy_configured:
            raise RuntimeError(
                f"Proxy pool is configured but no proxy is available for country {job_country}"
            )
        return None

    job_results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    if dry_run:
        for job in jobs:
            safe_proxy: dict[str, str] | None = None
            job_error: str | None = None
            try:
                safe_proxy = redact_proxy_dict(_select_proxy(job["country"]))
            except (RuntimeError, ValueError) as exc:
                job_error = _redact_text(str(exc)) or exc.__class__.__name__
                errors.append(
                    {"url": job["url"], "country": job["country"], "error": job_error}
                )
            job_results.append(
                {
                    "url": job["url"],
                    "country": job["country"],
                    "category": job["category"],
                    "status": "dry_run",
                    "route": (
                        None
                        if job_error is not None
                        else ("proxy" if safe_proxy is not None else "direct")
                    ),
                    "proxy": safe_proxy,
                    "proxy_attempts": 0,
                    "pages_fetched": 0,
                    "raw_records": 0,
                    "cleaned_records": 0,
                    "dropped_records": 0,
                    "saved_snapshots": 0,
                    "error": job_error,
                }
            )
        return {
            "status": "dry_run",
            "run_id": None,
            "db_path": resolved_db_path,
            "planned_jobs": len(jobs),
            "succeeded_jobs": 0,
            "failed_jobs": 0,
            "raw_records": 0,
            "cleaned_records": 0,
            "dropped_records": 0,
            "saved_snapshots": 0,
            "captured_at": ts,
            "target_country": run_country,
            "jobs": job_results,
            "errors": errors,
        }

    parser_impl = parse_fn if parse_fn is not None else parse_books
    cleaner_impl = clean_fn if clean_fn is not None else clean_products

    succeeded_jobs = 0
    failed_jobs = 0
    raw_total = 0
    cleaned_total = 0
    dropped_total = 0
    saved_total = 0

    conn = get_connection(resolved_db_path)
    run_id: int | None = None
    run_finished = False
    try:
        init_db(conn)
        run_id = start_scrape_run(
            conn,
            target_country=run_country,
            status="running",
            notes=notes,
            started_at=ts,
            commit=True,
        )

        owns_session = session is None and fetch_fn is None
        active_session = requests.Session() if owns_session else session
        try:
            for job in jobs:
                job_result: dict[str, Any] = {
                    "url": job["url"],
                    "country": job["country"],
                    "category": job["category"],
                    "status": "pending",
                    "route": None,
                    "proxy": None,
                    "proxy_attempts": 0,
                    "pages_fetched": 0,
                    "raw_records": 0,
                    "cleaned_records": 0,
                    "dropped_records": 0,
                    "saved_snapshots": 0,
                    "error": None,
                }
                savepoint_active = False
                try:
                    proxy = _select_proxy(job["country"])
                    route = "proxy" if proxy is not None else "direct"
                    job_result["route"] = route
                    job_result["proxy"] = redact_proxy_dict(proxy)

                    eligible_count = (
                        count_eligible_proxies(
                            pool_entries,
                            job["country"],
                            allow_global_fallback=not strict_country,
                        )
                        if pool_entries
                        else 1
                    )
                    proxy_attempt_limit = (
                        min(eligible_count, valid_max_proxy_attempts)
                        if pool_entries
                        else 1
                    )

                    current_url = job["url"]
                    base_origin = _origin_key(job["url"])
                    visited_urls: set[str] = set()
                    raw_records: list[Any] = []
                    pages_fetched = 0

                    while current_url and pages_fetched < valid_max_pages:
                        if current_url in visited_urls:
                            break
                        visited_urls.add(current_url)

                        active_proxy = proxy
                        tried_proxy_keys: set[tuple[tuple[str, str], ...]] = set()
                        html: str | None = None
                        for proxy_attempt in range(1, proxy_attempt_limit + 1):
                            tried_proxy_keys.add(_proxy_key(active_proxy))
                            job_result["proxy"] = redact_proxy_dict(active_proxy)
                            job_result["proxy_attempts"] += 1
                            try:
                                if fetch_fn is None:
                                    check_socks_dependency(active_proxy)
                                    html = fetch_page(
                                        current_url,
                                        proxy=active_proxy,
                                        timeout=valid_timeout,
                                        rate_limit_seconds=valid_rate_limit,
                                        max_retries=valid_max_retries,
                                        backoff_factor=valid_backoff,
                                        jitter_seconds=valid_jitter,
                                        respect_robots=respect_robots,
                                        session=active_session,
                                    )
                                else:
                                    html = fetch_fn(
                                        current_url,
                                        proxy=active_proxy,
                                        timeout=valid_timeout,
                                        rate_limit_seconds=valid_rate_limit,
                                        max_retries=valid_max_retries,
                                        backoff_factor=valid_backoff,
                                        jitter_seconds=valid_jitter,
                                        respect_robots=respect_robots,
                                        session=active_session,
                                    )
                                proxy = active_proxy
                                break
                            except FetchNetworkError as exc:
                                if not pool_entries or proxy_attempt >= proxy_attempt_limit:
                                    raise
                                next_proxy: dict[str, str] | None = None
                                for _ in range(eligible_count):
                                    candidate = get_next_proxy(
                                        pool_entries,
                                        job["country"],
                                        allow_global_fallback=not strict_country,
                                    )
                                    if candidate is None:
                                        break
                                    if _proxy_key(candidate) not in tried_proxy_keys:
                                        next_proxy = candidate
                                        break
                                if next_proxy is None:
                                    raise
                                logger.warning(
                                    "Network error for %s via %s (%s); switching to next eligible proxy %s (%d/%d)",
                                    _redact_text(current_url),
                                    redact_proxy_dict(active_proxy),
                                    _redact_text(str(exc)),
                                    redact_proxy_dict(next_proxy),
                                    proxy_attempt + 1,
                                    proxy_attempt_limit,
                                )
                                active_proxy = next_proxy

                        assert html is not None
                        pages_fetched += 1
                        job_result["pages_fetched"] = pages_fetched
                        # fetch_page returns decoded HTML str without the post-redirect URL,
                        # so pass current_url as base_url to parse_books.
                        raw_records.extend(parser_impl(html, current_url))

                        if pages_fetched >= valid_max_pages:
                            break
                        next_url = extract_next_page_url(html, current_url)
                        if next_url is None or next_url in visited_urls:
                            break
                        if _origin_key(next_url) != base_origin:
                            logger.warning(
                                "Stopping pagination for %s: cross-origin link ignored (%s)",
                                _redact_text(job["url"]),
                                _redact_text(next_url),
                            )
                            break
                        current_url = next_url

                    if not raw_records:
                        raise RuntimeError(
                            f"Parsed 0 records from {_redact_text(job['url'])}"
                        )

                    job_category = job["category"]
                    if job_category:
                        enriched_records = [
                            {**rec, "category": job_category}
                            if isinstance(rec, Mapping)
                            and not (
                                isinstance(rec.get("category"), str)
                                and rec["category"].strip()
                            )
                            else rec
                            for rec in raw_records
                        ]
                    else:
                        enriched_records = list(raw_records)

                    cleaned = cleaner_impl(
                        enriched_records,
                        job["country"],
                        deduplicate=True,
                        drop_unidentifiable=True,
                    )

                    conn.execute("SAVEPOINT pipeline_job")
                    savepoint_active = True
                    saved_count = 0
                    skipped_no_url = 0
                    for record in cleaned:
                        raw_source_url = (
                            record.get("source_url") if isinstance(record, Mapping) else None
                        )
                        raw_url = (
                            raw_source_url
                            if isinstance(raw_source_url, str) and raw_source_url.strip()
                            else (record.get("url") if isinstance(record, Mapping) else None)
                        )
                        if not (isinstance(raw_url, str) and raw_url.strip()):
                            skipped_no_url += 1
                            continue
                        save_product_snapshot(
                            conn,
                            record,
                            run_id=run_id,
                            captured_at=ts,
                            route=route,
                            commit=False,
                        )
                        saved_count += 1

                    raw_count = len(raw_records)
                    cleaned_count = len(cleaned)
                    dropped_count = (raw_count - cleaned_count) + skipped_no_url
                    if saved_count == 0:
                        job_result.update(
                            {
                                "raw_records": raw_count,
                                "cleaned_records": cleaned_count,
                                "dropped_records": dropped_count,
                                "saved_snapshots": 0,
                            }
                        )
                        raise RuntimeError(
                            f"Saved 0 snapshots from {_redact_text(job['url'])} "
                            f"(parsed={raw_count}, cleaned={cleaned_count}, dropped={dropped_count})"
                        )

                    conn.execute("RELEASE SAVEPOINT pipeline_job")
                    savepoint_active = False
                    conn.commit()

                    job_result.update(
                        {
                            "status": "completed",
                            "raw_records": raw_count,
                            "cleaned_records": cleaned_count,
                            "dropped_records": dropped_count,
                            "saved_snapshots": saved_count,
                        }
                    )
                    succeeded_jobs += 1
                    raw_total += raw_count
                    cleaned_total += cleaned_count
                    dropped_total += dropped_count
                    saved_total += saved_count
                except Exception as exc:
                    if savepoint_active:
                        try:
                            conn.execute("ROLLBACK TO SAVEPOINT pipeline_job")
                            conn.execute("RELEASE SAVEPOINT pipeline_job")
                        except sqlite3.Error:
                            conn.rollback()
                    safe_msg = _redact_text(str(exc)) or exc.__class__.__name__
                    job_result["status"] = "failed"
                    job_result["error"] = safe_msg
                    errors.append(
                        {
                            "url": job["url"],
                            "country": job["country"],
                            "error": safe_msg,
                        }
                    )
                    failed_jobs += 1
                    logger.error(
                        "Job failed for %s (%s): %s",
                        job["url"],
                        job["country"],
                        safe_msg,
                    )
                except BaseException:
                    if savepoint_active:
                        try:
                            conn.execute("ROLLBACK TO SAVEPOINT pipeline_job")
                            conn.execute("RELEASE SAVEPOINT pipeline_job")
                        except sqlite3.Error:
                            conn.rollback()
                    raise

                job_results.append(job_result)
        finally:
            if owns_session and active_session is not None:
                active_session.close()

        if failed_jobs == 0:
            summary_status = "completed"
            run_status = "completed"
        elif succeeded_jobs > 0:
            summary_status = "partial"
            run_status = "partial"
        else:
            summary_status = "failed"
            run_status = "failed"

        stats_note = (
            f"succeeded={succeeded_jobs}, failed={failed_jobs}, saved={saved_total}"
        )
        final_notes = (
            f"{notes.strip()} | {stats_note}"
            if isinstance(notes, str) and notes.strip()
            else stats_note
        )
        finish_scrape_run(conn, run_id, status=run_status, notes=final_notes, commit=True)
        run_finished = True
    except BaseException as exc:
        if run_id is not None and not run_finished:
            safe_exc = _redact_text(str(exc))
            reason = (
                f"{exc.__class__.__name__}: {safe_exc}"
                if safe_exc
                else exc.__class__.__name__
            )
            interrupted_note = (
                f"interrupted ({reason}) | "
                f"succeeded={succeeded_jobs}, failed={failed_jobs}, saved={saved_total}"
            )
            final_notes = (
                f"{notes.strip()} | {interrupted_note}"
                if isinstance(notes, str) and notes.strip()
                else interrupted_note
            )
            logger.error("Run %s interrupted: %s", run_id, reason)
            try:
                if conn.in_transaction:
                    conn.rollback()
                finish_scrape_run(
                    conn,
                    run_id,
                    status="failed",
                    notes=final_notes,
                    commit=True,
                )
            except sqlite3.Error:
                logger.exception("Failed to mark interrupted run %s as failed", run_id)
        raise
    finally:
        conn.close()

    return {
        "status": summary_status,
        "run_id": run_id,
        "db_path": resolved_db_path,
        "planned_jobs": len(jobs),
        "succeeded_jobs": succeeded_jobs,
        "failed_jobs": failed_jobs,
        "raw_records": raw_total,
        "cleaned_records": cleaned_total,
        "dropped_records": dropped_total,
        "saved_snapshots": saved_total,
        "captured_at": ts,
        "target_country": run_country,
        "jobs": job_results,
        "errors": errors,
    }


def _build_parser() -> argparse.ArgumentParser:
    """Construct the ``pipeline`` CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="python -m pipeline",
        description="Run the Not-Alone scrape, parse, clean, and SQLite ingest pipeline.",
    )
    parser.add_argument(
        "--url",
        action="append",
        default=None,
        help=f"Target URL (repeatable; defaults to {DEFAULT_BOOK_URL}).",
    )
    parser.add_argument(
        "--targets-file",
        default=None,
        help="Optional JSON file containing a list of URL strings or target objects.",
    )
    parser.add_argument(
        "--country",
        "-c",
        default=None,
        help="Default 2-letter ISO country code (defaults to TARGET_COUNTRY setting).",
    )
    parser.add_argument(
        "--category",
        default=None,
        help="Optional default category attached to --url targets (or default URL).",
    )
    parser.add_argument(
        "--env-file",
        default=str(DEFAULT_ENV_PATH),
        help="Path to optional .env file (default: repo-root .env).",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="SQLite database path override (defaults to DB_PATH setting).",
    )
    parser.add_argument(
        "--proxy-pool",
        default=None,
        help="Proxy pool string override (defaults to PROXY_POOL setting).",
    )
    parser.add_argument(
        "--strict-country",
        action="store_true",
        help="Fail a job when no proxy in the pool matches its country.",
    )
    parser.add_argument(
        "--ignore-robots",
        action="store_true",
        help="Skip robots.txt check before fetching.",
    )
    parser.add_argument(
        "--rate-limit",
        type=float,
        default=1.0,
        help="Minimum per-origin spacing in seconds (default: 1.0).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=TIMEOUT_SECONDS,
        help=f"Per-request timeout in seconds (default: {TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=3,
        help="Maximum retry attempts after attempt 1 (default: 3).",
    )
    parser.add_argument(
        "--backoff-factor",
        type=float,
        default=1.0,
        help="Base exponential backoff delay in seconds (default: 1.0).",
    )
    parser.add_argument(
        "--jitter",
        type=float,
        default=0.5,
        help="Maximum random additive jitter in seconds (default: 0.5).",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=5,
        help="Maximum pagination pages to follow per job (default: 5).",
    )
    parser.add_argument(
        "--captured-at",
        default=None,
        help="Explicit ISO-8601 capture timestamp (default: current UTC time).",
    )
    parser.add_argument(
        "--notes",
        default=None,
        help="Optional notes recorded on the scrape_runs row.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Plan jobs and preview redacted proxies without network or DB writes.",
    )
    parser.add_argument(
        "--log-file",
        default=None,
        help="Log file path override; pass empty string or 'none' to disable file logging.",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="Logging verbosity for stderr and log file (default: INFO).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the ``pipeline`` CLI and return a process exit code."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    try:
        settings = load_settings(args.env_file)
    except ValueError as exc:
        sys.stderr.write(f"Error: {_redact_text(str(exc))}\n")
        return 2

    if args.log_file is None:
        resolved_log_file: str | None = settings.log_path or None
    elif args.log_file.strip().lower() in {"", "none"}:
        resolved_log_file = None
    else:
        resolved_log_file = args.log_file

    try:
        configure_logging(
            log_file=resolved_log_file,
            level=getattr(logging, args.log_level),
        )
    except OSError as exc:
        sys.stderr.write(f"Error: Failed to configure logging: {_redact_text(str(exc))}\n")
        return 3

    targets: list[str | Mapping[str, Any]] = []
    if args.targets_file is not None:
        try:
            targets.extend(_load_targets_file(args.targets_file))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            sys.stderr.write(f"Error: Invalid targets file: {_redact_text(str(exc))}\n")
            return 2

    url_inputs = args.url if args.url is not None else ([] if args.targets_file else list(DEFAULT_TARGETS))
    for url in url_inputs:
        if args.category is not None:
            targets.append({"url": url, "category": args.category})
        else:
            targets.append(url)

    try:
        summary = run_pipeline(
            targets,
            country=args.country if args.country is not None else settings.target_country,
            settings=settings,
            db_path=args.db_path,
            proxy_pool=args.proxy_pool,
            strict_country=args.strict_country,
            respect_robots=not args.ignore_robots,
            rate_limit_seconds=args.rate_limit,
            timeout=args.timeout,
            max_retries=args.max_retries,
            backoff_factor=args.backoff_factor,
            jitter_seconds=args.jitter,
            max_pages=args.max_pages,
            captured_at=args.captured_at,
            notes=args.notes,
            dry_run=args.dry_run,
        )
    except KeyboardInterrupt:
        sys.stderr.write("Error: Pipeline interrupted\n")
        return 130
    except ValueError as exc:
        sys.stderr.write(f"Error: {_redact_text(str(exc))}\n")
        return 2
    except (OSError, sqlite3.Error) as exc:
        sys.stderr.write(f"Error: {_redact_text(str(exc))}\n")
        return 3

    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    sys.stderr.write(
        f"Pipeline {summary['status']}: jobs={summary['planned_jobs']} "
        f"succeeded={summary['succeeded_jobs']} failed={summary['failed_jobs']} "
        f"saved={summary['saved_snapshots']}\n"
    )
    return 0 if summary["status"] in {"completed", "dry_run"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

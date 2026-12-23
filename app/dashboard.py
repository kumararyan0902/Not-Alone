"""Streamlit dashboard for visualizing Not-Alone price history and comparisons."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
import contextlib
from datetime import date
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
from urllib.parse import urlsplit

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import pandas as pd
import streamlit as st

from analysis.sentiment import (
    analyze_sentiment,
    generate_change_summary,
    summarize_sentiments,
)
from config import Settings, load_settings
from db.database import get_connection, get_price_changes, get_price_history
from parser.books import DEFAULT_URL as DEFAULT_BOOK_URL
from pipeline import run_pipeline

CUSTOM_TARGET_LABEL = "Custom HTTP(S) URL"
PRESET_TARGETS: dict[str, tuple[str, str]] = {
    "Travel category (11 books)": (DEFAULT_BOOK_URL, "Travel"),
    "Books homepage (page 1, 20 books)": ("https://books.toscrape.com/", ""),
    CUSTOM_TARGET_LABEL: ("", ""),
}

HISTORY_COLUMNS: list[str] = [
    "snapshot_id",
    "product_id",
    "run_id",
    "source_url",
    "title",
    "category",
    "availability",
    "country",
    "route",
    "price",
    "currency",
    "rating",
    "captured_at",
]
CHANGES_COLUMNS: list[str] = [
    "source_url",
    "title",
    "country",
    "previous_price",
    "previous_currency",
    "previous_captured_at",
    "latest_price",
    "latest_currency",
    "latest_captured_at",
    "delta",
    "pct_change",
]
RUNS_COLUMNS: list[str] = [
    "id",
    "started_at",
    "finished_at",
    "target_country",
    "status",
    "notes",
]
LATEST_COLUMNS: list[str] = [
    "title",
    "country",
    "route",
    "country_label",
    "price",
    "currency",
    "rating",
    "category",
    "captured_at",
    "source_url",
]
REVIEWS_COLUMNS: list[str] = [
    "id",
    "product_id",
    "source_url",
    "title",
    "reviewer",
    "rating",
    "text",
    "reviewed_at",
    "sentiment_label",
    "sentiment_score",
]

_REQUIRED_TABLES = frozenset({"products", "price_snapshots", "scrape_runs"})
_URL_CREDS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]+)@")
_UNCATEGORIZED_LABEL = "Uncategorized"
_WHITESPACE_RE = re.compile(r"\s")


def _redact_text(text: str) -> str:
    """Scrub embedded ``scheme://user:pass@`` substrings from error messages."""
    return _URL_CREDS_RE.sub(r"\1***@", text)


def _empty_dashboard_data(
    *,
    exists: bool,
    has_schema: bool,
    error: str | None = None,
) -> dict[str, Any]:
    """Return a canonical empty dashboard payload with typed column headers."""
    return {
        "exists": exists,
        "has_schema": has_schema,
        "history_df": pd.DataFrame(columns=HISTORY_COLUMNS),
        "changes_df": pd.DataFrame(columns=CHANGES_COLUMNS),
        "runs_df": pd.DataFrame(columns=RUNS_COLUMNS),
        "reviews_df": pd.DataFrame(columns=REVIEWS_COLUMNS),
        "error": error,
    }


def _parse_utc_timestamps(series: pd.Series) -> pd.Series:
    """Parse mixed ISO-8601 timestamp strings into UTC-aware datetimes."""
    return pd.to_datetime(series, utc=True, format="mixed", errors="coerce")


def _normalize_category_series(series: pd.Series) -> pd.Series:
    """Map missing or blank categories consistently to ``'Uncategorized'``."""

    def _clean(value: Any) -> str:
        if value is None or pd.isna(value):
            return _UNCATEGORIZED_LABEL
        text = str(value).strip()
        return text if text else _UNCATEGORIZED_LABEL

    return series.map(_clean)


def _normalize_country_value(value: Any) -> str:
    """Normalize a country code value to stripped uppercase, or ``''`` if absent."""
    if value is None or pd.isna(value):
        return ""
    return str(value).strip().upper()


def _normalize_route_value(value: Any) -> str:
    """Normalize a snapshot route value to stripped lowercase, or ``''`` if absent."""
    if value is None or pd.isna(value):
        return ""
    return str(value).strip().lower()


def format_country_label(country: Any, route: Any) -> str:
    """Describe whether a row's country is proxy-routed or only a requested label."""
    norm_country = _normalize_country_value(country)
    norm_route = _normalize_route_value(route)
    if norm_route == "direct":
        return f"{norm_country} (requested label)" if norm_country else "requested label (direct)"
    if norm_route == "proxy":
        return f"{norm_country} (proxy)" if norm_country else "proxy"
    return f"{norm_country} (route unknown)" if norm_country else ""


def get_db_file_signature(db_path: str | Path) -> tuple[bool, int, int]:
    """Return ``(exists, mtime_ns, size_bytes)`` for cache invalidation.

    Never creates files or directories and returns ``(False, 0, 0)`` for blank
    paths, missing files, or unreadable paths.
    """
    raw = "" if db_path is None else str(db_path).strip()
    if not raw:
        return (False, 0, 0)
    try:
        path = Path(raw).expanduser()
        if not path.is_file():
            return (False, 0, 0)
        stat = path.stat()
        return (True, int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        return (False, 0, 0)


def load_dashboard_data(db_path: str | Path) -> dict[str, Any]:
    """Load price history, price changes, and recent scrape runs read-only.

    Checks ``Path.is_file()`` before calling :func:`db.database.get_connection`
    so opening the dashboard on a fresh clone never creates directories or an
    empty SQLite file.
    """
    raw = "" if db_path is None else str(db_path).strip()
    if not raw:
        return _empty_dashboard_data(exists=False, has_schema=False)

    resolved_path = Path(raw).expanduser()
    try:
        if not resolved_path.is_file():
            return _empty_dashboard_data(exists=False, has_schema=False)
    except OSError as exc:
        safe_msg = _redact_text(str(exc)) or exc.__class__.__name__
        return _empty_dashboard_data(exists=False, has_schema=False, error=safe_msg)

    try:
        with contextlib.closing(get_connection(resolved_path)) as conn:
            table_rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
            tables = {str(row["name"]) for row in table_rows}
            if not _REQUIRED_TABLES.issubset(tables):
                return _empty_dashboard_data(exists=True, has_schema=False)

            snapshot_cols = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(price_snapshots)").fetchall()
            }
            if "route" in snapshot_cols:
                history_rows = get_price_history(conn)
            else:
                history_rows = conn.execute(
                    """
                    SELECT
                        ps.id AS snapshot_id,
                        ps.product_id,
                        ps.run_id,
                        p.source_url,
                        p.title,
                        p.category,
                        p.availability,
                        ps.country,
                        NULL AS route,
                        ps.price,
                        ps.currency,
                        ps.rating,
                        ps.captured_at
                    FROM price_snapshots ps
                    JOIN products p ON p.id = ps.product_id
                    ORDER BY ps.captured_at ASC, ps.id ASC
                    """
                ).fetchall()
            changes_rows = get_price_changes(conn)
            runs_rows = conn.execute(
                """
                SELECT id, started_at, finished_at, target_country, status, notes
                FROM scrape_runs
                ORDER BY id DESC
                LIMIT 20
                """
            ).fetchall()
            reviews_rows = (
                conn.execute(
                    """
                    SELECT
                        r.id,
                        r.product_id,
                        p.source_url,
                        p.title,
                        r.reviewer,
                        r.rating,
                        r.text,
                        r.reviewed_at,
                        r.sentiment_label,
                        r.sentiment_score
                    FROM reviews r
                    JOIN products p ON p.id = r.product_id
                    ORDER BY r.id DESC
                    LIMIT 200
                    """
                ).fetchall()
                if "reviews" in tables
                else []
            )
    except (sqlite3.Error, OSError) as exc:
        safe_msg = _redact_text(str(exc)) or exc.__class__.__name__
        return _empty_dashboard_data(exists=True, has_schema=False, error=safe_msg)

    history_df = (
        pd.DataFrame([dict(row) for row in history_rows], columns=HISTORY_COLUMNS)
        if history_rows
        else pd.DataFrame(columns=HISTORY_COLUMNS)
    )
    changes_df = (
        pd.DataFrame([dict(row) for row in changes_rows], columns=CHANGES_COLUMNS)
        if changes_rows
        else pd.DataFrame(columns=CHANGES_COLUMNS)
    )
    runs_df = (
        pd.DataFrame([dict(row) for row in runs_rows], columns=RUNS_COLUMNS)
        if runs_rows
        else pd.DataFrame(columns=RUNS_COLUMNS)
    )
    reviews_df = (
        pd.DataFrame([dict(row) for row in reviews_rows], columns=REVIEWS_COLUMNS)
        if reviews_rows
        else pd.DataFrame(columns=REVIEWS_COLUMNS)
    )
    return {
        "exists": True,
        "has_schema": True,
        "history_df": history_df,
        "changes_df": changes_df,
        "runs_df": runs_df,
        "reviews_df": reviews_df,
        "error": None,
    }


def filter_history_df(
    history_df: pd.DataFrame,
    *,
    countries: Sequence[str] | None = None,
    categories: Sequence[str] | None = None,
    search_query: str = "",
    date_range: tuple[date, date] | None = None,
) -> pd.DataFrame:
    """Filter snapshot history without mutating the caller's DataFrame."""
    df = history_df.copy()
    if df.empty:
        return df

    if countries:
        selected_countries = {
            c.strip().upper()
            for c in countries
            if isinstance(c, str) and c.strip()
        }
        if selected_countries:
            country_series = df["country"].map(_normalize_country_value)
            df = df[country_series.isin(selected_countries)]

    if categories and not df.empty:
        selected_categories = {str(c).strip() for c in categories if str(c).strip()}
        if selected_categories:
            category_series = _normalize_category_series(df["category"])
            df = df[category_series.isin(selected_categories)]

    cleaned_query = search_query.strip()
    if cleaned_query and not df.empty:
        title_match = (
            df["title"]
            .fillna("")
            .astype(str)
            .str.contains(cleaned_query, case=False, na=False, regex=False)
        )
        url_match = (
            df["source_url"]
            .fillna("")
            .astype(str)
            .str.contains(cleaned_query, case=False, na=False, regex=False)
        )
        df = df[title_match | url_match]

    if date_range is not None and not df.empty:
        start_date, end_date = date_range
        if start_date > end_date:
            start_date, end_date = end_date, start_date
        parsed_ts = _parse_utc_timestamps(df["captured_at"])
        obs_dates = parsed_ts.dt.date
        mask = parsed_ts.notna() & (obs_dates >= start_date) & (obs_dates <= end_date)
        df = df[mask]

    return df.reset_index(drop=True)


def filter_changes_df(
    changes_df: pd.DataFrame,
    *,
    allowed_urls: Collection[str] | None = None,
    countries: Sequence[str] | None = None,
    changed_only: bool = False,
) -> pd.DataFrame:
    """Filter price-change rows without mutating the caller's DataFrame."""
    df = changes_df.copy()
    if df.empty:
        return df

    if allowed_urls is not None:
        url_set = set(allowed_urls)
        df = df[df["source_url"].isin(url_set)]

    if countries and not df.empty:
        selected_countries = {
            c.strip().upper()
            for c in countries
            if isinstance(c, str) and c.strip()
        }
        if selected_countries:
            country_series = df["country"].map(_normalize_country_value)
            df = df[country_series.isin(selected_countries)]

    if changed_only and not df.empty:
        delta_numeric = pd.to_numeric(df["delta"], errors="coerce")
        df = df[delta_numeric.notna() & (delta_numeric != 0)]

    return df.reset_index(drop=True)


def compute_kpis(
    history_df: pd.DataFrame,
    changes_df: pd.DataFrame,
) -> dict[str, int]:
    """Compute summary KPI counts from filtered history and change tables."""
    if history_df.empty:
        products_count = 0
        snapshots_count = 0
        countries_count = 0
    else:
        products_count = int(history_df["source_url"].dropna().nunique())
        snapshots_count = int(len(history_df))
        country_values = history_df["country"].map(_normalize_country_value)
        countries_count = int(country_values[country_values != ""].nunique())

    if changes_df.empty:
        price_changes_count = 0
    else:
        delta_numeric = pd.to_numeric(changes_df["delta"], errors="coerce")
        price_changes_count = int((delta_numeric.notna() & (delta_numeric != 0)).sum())

    return {
        "products": products_count,
        "snapshots": snapshots_count,
        "countries": countries_count,
        "price_changes": price_changes_count,
    }


def build_latest_comparison_df(history_df: pd.DataFrame) -> pd.DataFrame:
    """Keep the strictly latest observation per ``(source_url, country)``."""
    if history_df.empty:
        return pd.DataFrame(columns=LATEST_COLUMNS)

    df = history_df.copy()
    if "route" not in df.columns:
        df["route"] = None
    df["_parsed_ts"] = _parse_utc_timestamps(df["captured_at"])
    df["_raw_ts"] = df["captured_at"].fillna("").astype(str)
    df["_sid"] = pd.to_numeric(df["snapshot_id"], errors="coerce").fillna(-1)

    latest = (
        df.sort_values(
            by=["_parsed_ts", "_raw_ts", "_sid"],
            ascending=True,
            na_position="first",
            kind="mergesort",
        )
        .drop_duplicates(subset=["source_url", "country"], keep="last")
    )
    latest["country_label"] = [
        format_country_label(country, route)
        for country, route in zip(latest["country"], latest["route"])
    ]
    return (
        latest[LATEST_COLUMNS]
        .sort_values(
            by=["title", "country"],
            ascending=True,
            na_position="last",
            kind="mergesort",
        )
        .reset_index(drop=True)
    )


def build_country_pivot_df(latest_df: pd.DataFrame) -> pd.DataFrame:
    """Pivot latest prices across countries, keeping currencies separated."""
    if latest_df.empty:
        return pd.DataFrame()

    working = latest_df.copy()
    working["_norm_country"] = working["country"].map(_normalize_country_value)
    working = working[working["price"].notna() & (working["_norm_country"] != "")]
    if working["_norm_country"].nunique() < 2:
        return pd.DataFrame()

    working["_title_key"] = working["title"].fillna("(Untitled)").astype(str)
    working["_url_key"] = working["source_url"].fillna("").astype(str)
    working["_currency_key"] = (
        working["currency"]
        .where(
            working["currency"].notna()
            & (working["currency"].astype(str).str.strip() != ""),
            "UNKNOWN",
        )
        .map(lambda val: str(val).strip().upper())
    )

    pivot = working.pivot_table(
        index=["_title_key", "_url_key", "_currency_key"],
        columns="_norm_country",
        values="price",
        aggfunc="last",
    )
    pivot.columns.name = None
    pivot = pivot.reset_index().rename(
        columns={
            "_title_key": "title",
            "_url_key": "source_url",
            "_currency_key": "currency",
        }
    )
    return (
        pivot.sort_values(
            by=["title", "source_url", "currency"],
            ascending=True,
            na_position="last",
            kind="mergesort",
        )
        .reset_index(drop=True)
    )


def build_history_chart_df(
    history_df: pd.DataFrame,
    selected_url: str,
) -> tuple[pd.DataFrame, list[str]]:
    """Build a chronological time-series DataFrame and distinct currency list."""
    if history_df.empty or not selected_url:
        return (pd.DataFrame(), [])

    subset = history_df[
        (history_df["source_url"] == selected_url) & history_df["price"].notna()
    ].copy()
    if subset.empty:
        return (pd.DataFrame(), [])

    currencies = sorted(
        {
            str(cur).strip().upper()
            for cur in subset["currency"].dropna()
            if str(cur).strip()
        }
    )

    subset["timestamp"] = _parse_utc_timestamps(subset["captured_at"])
    subset = subset[subset["timestamp"].notna()].copy()
    if subset.empty:
        return (pd.DataFrame(), currencies)

    subset["_sid"] = pd.to_numeric(subset["snapshot_id"], errors="coerce").fillna(-1)
    subset["country"] = subset["country"].map(
        lambda val: _normalize_country_value(val) or "UNKNOWN"
    )
    subset = subset.sort_values(
        by=["timestamp", "_sid"],
        ascending=True,
        na_position="first",
        kind="mergesort",
    )

    chart_df = subset.pivot_table(
        index="timestamp",
        columns="country",
        values="price",
        aggfunc="last",
    )
    chart_df.columns.name = None
    return (chart_df.sort_index(), currencies)


def resolve_scrape_target(
    preset_label: str,
    custom_url: str = "",
    category_input: str = "",
) -> tuple[str, str | None]:
    """Validate and resolve a preset or custom HTTP(S) target and category."""
    if preset_label not in PRESET_TARGETS:
        raise ValueError(f"Unknown target preset: {preset_label!r}")

    preset_url, preset_category = PRESET_TARGETS[preset_label]
    if preset_label == CUSTOM_TARGET_LABEL:
        raw_url = custom_url.strip()
        safe_url = _redact_text(raw_url)
        if not raw_url or _WHITESPACE_RE.search(raw_url):
            raise ValueError(
                "Custom URL must be a non-empty http:// or https:// URL without spaces."
            )
        try:
            parsed = urlsplit(raw_url)
            _ = parsed.port
        except ValueError as exc:
            raise ValueError(f"Invalid custom URL: {safe_url!r}") from exc
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
            raise ValueError(
                f"Custom URL must use http:// or https:// with a valid host: {safe_url!r}"
            )
        target_url = raw_url
    else:
        target_url = preset_url

    cleaned_category = category_input.strip()
    resolved_category: str | None = (
        cleaned_category if cleaned_category else (preset_category or None)
    )
    return (target_url, resolved_category)


def execute_scrape_job(
    *,
    preset_label: str,
    custom_url: str,
    country: str,
    category_input: str,
    db_path: str,
    settings: Settings,
    respect_robots: bool = True,
    dry_run: bool = False,
    pipeline_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute one pipeline scrape job and return a redacted summary dict."""
    try:
        url, category = resolve_scrape_target(
            preset_label,
            custom_url=custom_url,
            category_input=category_input,
        )
        target: dict[str, Any] = {
            "url": url,
            "country": country.strip().upper(),
        }
        if category is not None:
            target["category"] = category

        runner = pipeline_fn if pipeline_fn is not None else run_pipeline
        return runner(
            [target],
            settings=settings,
            db_path=db_path,
            respect_robots=respect_robots,
            dry_run=dry_run,
        )
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        safe_error = _redact_text(str(exc)) or exc.__class__.__name__
        return {
            "status": "error",
            "error": safe_error,
            "saved_snapshots": 0,
            "failed_jobs": 1,
            "jobs": [],
            "errors": [{"error": safe_error}],
        }


def _url_tail(url: str) -> str:
    """Return a short readable identifier derived from a URL path."""
    parts = [segment for segment in urlsplit(url).path.split("/") if segment]
    if not parts:
        return urlsplit(url).netloc or url
    if parts[-1].lower() == "index.html" and len(parts) >= 2:
        return parts[-2]
    return parts[-1]


def _build_product_selector_options(history_df: pd.DataFrame) -> dict[str, str]:
    """Map deduplicated human-readable product labels to exact ``source_url`` values."""
    url_titles: dict[str, str] = {}
    for _, row in history_df[["source_url", "title"]].iterrows():
        raw_url = row["source_url"]
        if raw_url is None or pd.isna(raw_url):
            continue
        url = str(raw_url)
        raw_title = row["title"]
        title = (
            str(raw_title).strip()
            if raw_title is not None and not pd.isna(raw_title) and str(raw_title).strip()
            else url
        )
        if url not in url_titles or url_titles[url] == url:
            url_titles[url] = title

    title_counts: dict[str, int] = {}
    for title in url_titles.values():
        title_counts[title] = title_counts.get(title, 0) + 1

    options: dict[str, str] = {}
    for url, title in sorted(url_titles.items(), key=lambda item: (item[1].casefold(), item[0])):
        if title_counts[title] == 1:
            label = title
        else:
            candidate = f"{title} ({_url_tail(url)})"
            label = candidate if candidate not in options else f"{title} ({url})"
        options[label] = url
    return options


def _redact_summary_for_display(summary: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow display copy with common error strings redacted."""
    safe = dict(summary)
    if isinstance(safe.get("error"), str):
        safe["error"] = _redact_text(safe["error"])
    if isinstance(safe.get("errors"), list):
        safe["errors"] = [
            {
                key: (_redact_text(val) if key == "error" and isinstance(val, str) else val)
                for key, val in item.items()
            }
            if isinstance(item, dict)
            else item
            for item in safe["errors"]
        ]
    if isinstance(safe.get("jobs"), list):
        safe["jobs"] = [
            {
                key: (_redact_text(val) if key == "error" and isinstance(val, str) else val)
                for key, val in item.items()
            }
            if isinstance(item, dict)
            else item
            for item in safe["jobs"]
        ]
    return safe


def _normalize_date_input(picked: Any) -> tuple[date, date] | None:
    """Handle single-date or tuple return shapes from ``st.date_input``."""
    if isinstance(picked, (tuple, list)):
        if len(picked) == 2 and isinstance(picked[0], date) and isinstance(picked[1], date):
            return (picked[0], picked[1])
        if len(picked) == 1 and isinstance(picked[0], date):
            return (picked[0], picked[0])
        return None
    if isinstance(picked, date):
        return (picked, picked)
    return None


@st.cache_data(show_spinner=False)
def _cached_load_dashboard_data(
    db_path: str,
    exists: bool,
    mtime_ns: int,
    size: int,
) -> dict[str, Any]:
    """Cache DB reads keyed on file stat so external CLI writes auto-invalidate."""
    _ = (exists, mtime_ns, size)
    return load_dashboard_data(db_path)


def _render_scrape_feedback(summary: dict[str, Any], *, dry_run: bool) -> None:
    """Display concise redacted status feedback for a finished scrape job."""
    status = str(summary.get("status", "unknown"))
    saved = int(summary.get("saved_snapshots", 0))
    failed = int(summary.get("failed_jobs", 0))
    if status == "dry_run" or (dry_run and status != "error"):
        planned = int(summary.get("planned_jobs", 0))
        st.info(f"Dry run complete: {planned} job(s) planned; no data saved.")
    elif status == "completed":
        st.success(f"Scrape completed: saved {saved} snapshot(s).")
    elif status == "partial":
        st.warning(f"Scrape partially completed: saved {saved} snapshot(s), {failed} failed.")
    else:
        error_text = ""
        if isinstance(summary.get("error"), str) and summary["error"]:
            error_text = _redact_text(summary["error"])
        elif isinstance(summary.get("errors"), list) and summary["errors"]:
            first = summary["errors"][0]
            if isinstance(first, dict) and isinstance(first.get("error"), str):
                error_text = _redact_text(first["error"])
        suffix = f" Details: {error_text}" if error_text else ""
        st.error(f"Scrape failed ({status}).{suffix}")


def main() -> None:
    """Render the Not-Alone Streamlit dashboard."""
    st.set_page_config(
        page_title="Not-Alone | Price Tracker",
        page_icon="📊",
        layout="wide",
    )

    try:
        settings = load_settings()
    except ValueError as exc:
        st.title("Not-Alone — Geo-Aware Price Tracker")
        st.error(
            f"Invalid configuration detected: {_redact_text(str(exc))}. "
            "Fix your environment variables or .env file and reload the page."
        )
        return

    st.title("Not-Alone — Geo-Aware Price Tracker")
    st.caption(
        "Ethical competitor price tracking and historical analysis against permitted sites "
        "(such as books.toscrape.com)."
    )

    with st.sidebar:
        st.header("Database")
        db_path_input = st.text_input("DB Path", value=settings.db_path)
        db_status_slot = st.empty()

        st.divider()
        st.header("Run Scrape")
        with st.form("scrape_form"):
            preset_label = st.selectbox(
                "Target preset",
                options=list(PRESET_TARGETS.keys()),
                index=0,
            )
            custom_url = st.text_input(
                "Custom URL",
                value="",
                placeholder="https://books.toscrape.com/catalogue/page-2.html",
                help=(
                    "Used only when 'Custom HTTP(S) URL' is selected. "
                    "Only scrape sites that permit automated access."
                ),
            )
            country_input = st.text_input(
                "Country code",
                value="GB",
                help=(
                    "books.toscrape.com lists GBP prices; override with any 2-letter "
                    "ISO country code when testing multi-country workflows. "
                    "Without a proxy (route='direct'), country is only a requested label."
                ),
            )
            category_input = st.text_input(
                "Category label",
                value="",
                help="Optional override; Travel preset defaults to 'Travel'.",
            )
            respect_robots = st.checkbox("Respect robots.txt", value=True)
            dry_run = st.checkbox("Dry run (preview without saving)", value=False)
            submitted = st.form_submit_button("Run scrape", width="stretch")

        if submitted:
            with st.spinner("Running pipeline..."):
                summary = execute_scrape_job(
                    preset_label=preset_label,
                    custom_url=custom_url,
                    country=country_input,
                    category_input=category_input,
                    db_path=db_path_input,
                    settings=settings,
                    respect_robots=respect_robots,
                    dry_run=dry_run,
                )
            safe_summary = _redact_summary_for_display(summary)
            st.session_state["last_scrape_summary"] = safe_summary
            if not dry_run and safe_summary.get("status") in {"completed", "partial"}:
                st.cache_data.clear()
            _render_scrape_feedback(safe_summary, dry_run=dry_run)

    exists, mtime_ns, size = get_db_file_signature(db_path_input)
    data = _cached_load_dashboard_data(db_path_input, exists, mtime_ns, size)
    history_df: pd.DataFrame = data["history_df"]
    changes_df: pd.DataFrame = data["changes_df"]
    runs_df: pd.DataFrame = data["runs_df"]
    reviews_df: pd.DataFrame = data["reviews_df"]

    if data["error"]:
        db_status_slot.caption("Database status: read error")
    elif not data["exists"]:
        db_status_slot.caption("Database status: file not found (read-only check)")
    elif not data["has_schema"]:
        db_status_slot.caption("Database status: file found, schema not initialized")
    else:
        db_status_slot.caption(
            f"Database status: ready ({len(history_df)} snapshot(s))"
        )

    selected_countries: list[str] = []
    selected_categories: list[str] = []
    search_query = ""
    selected_date_range: tuple[date, date] | None = None
    changed_only = False

    with st.sidebar:
        if not history_df.empty:
            st.divider()
            st.header("Filters")
            available_countries = sorted(
                {
                    code
                    for code in history_df["country"].map(_normalize_country_value)
                    if code
                }
            )
            selected_countries = st.multiselect(
                "Countries",
                options=available_countries,
                default=available_countries,
            )

            available_categories = sorted(
                set(_normalize_category_series(history_df["category"]).tolist())
            )
            selected_categories = st.multiselect(
                "Categories",
                options=available_categories,
                default=available_categories,
            )

            search_query = st.text_input(
                "Search title or URL",
                value="",
                placeholder="e.g. Himalayas",
            )

            parsed_all_ts = _parse_utc_timestamps(history_df["captured_at"]).dropna()
            if not parsed_all_ts.empty:
                min_date = parsed_all_ts.dt.date.min()
                max_date = parsed_all_ts.dt.date.max()
                picked_dates = st.date_input(
                    "Date range",
                    value=(min_date, max_date),
                    min_value=min_date,
                    max_value=max_date,
                )
                selected_date_range = _normalize_date_input(picked_dates)

            changed_only = st.checkbox("Changed prices only", value=False)

        st.divider()
        with st.expander("Configuration (redacted)", expanded=False):
            st.json(settings.to_safe_dict())

    last_summary = st.session_state.get("last_scrape_summary")

    if data["error"]:
        st.error(
            f"Could not read database at `{db_path_input}`: {data['error']}. "
            "Verify the file path points to a readable SQLite database."
        )
        if last_summary is not None:
            with st.expander("Last scrape result", expanded=True):
                st.json(last_summary)
    elif not data["exists"] or not data["has_schema"] or history_df.empty:
        if not data["exists"]:
            reason = f"No database file exists yet at `{db_path_input}`."
        elif not data["has_schema"]:
            reason = f"Database `{db_path_input}` does not have the Not-Alone schema yet."
        else:
            reason = "The database schema is ready, but no price snapshots have been saved yet."
        st.info(
            f"{reason}\n\n"
            "Click **Run scrape** in the sidebar to populate snapshots, or run:\n"
            "`python -m pipeline --country GB --category Travel`"
        )
        if last_summary is not None:
            with st.expander("Last scrape result", expanded=True):
                st.json(last_summary)
    else:
        filtered_history = filter_history_df(
            history_df,
            countries=selected_countries,
            categories=selected_categories,
            search_query=search_query,
            date_range=selected_date_range,
        )
        allowed_urls = set(filtered_history["source_url"].dropna().tolist())
        filtered_changes = filter_changes_df(
            changes_df,
            allowed_urls=allowed_urls,
            countries=selected_countries,
            changed_only=changed_only,
        )

        kpis = compute_kpis(filtered_history, filtered_changes)
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Tracked Products", kpis["products"])
        col2.metric("Price Snapshots", kpis["snapshots"])
        col3.metric("Countries", kpis["countries"])
        col4.metric("Price Changes", kpis["price_changes"])

        overview_tab, history_tab, runs_tab, insights_tab = st.tabs(
            ["Overview & Comparison", "Price History", "Scrape Runs", "Insights & Reviews"]
        )

        has_direct_rows = (
            "route" in filtered_history.columns
            and filtered_history["route"].map(_normalize_route_value).eq("direct").any()
        )

        with overview_tab:
            st.subheader("Latest Product Prices")
            if has_direct_rows:
                st.info(
                    "Direct runs (`route='direct'`): `country` is only a requested label, "
                    "not verified geo-routed proxy egress."
                )
            latest_df = build_latest_comparison_df(filtered_history)
            if latest_df.empty:
                st.info("No product snapshots match the current filters.")
            else:
                st.dataframe(latest_df, width="stretch", hide_index=True)

            st.subheader("Cross-Country Comparison")
            pivot_df = build_country_pivot_df(latest_df)
            if pivot_df.empty:
                st.caption(
                    "Scrape a second country code to unlock the cross-country pivot table."
                )
            else:
                st.dataframe(pivot_df, width="stretch", hide_index=True)

            st.subheader("Price Changes (Latest vs Previous)")
            if filtered_changes.empty:
                st.caption(
                    "No two-snapshot price pairs match the current filters yet. "
                    "Run a second scrape to track deltas."
                )
            else:
                st.dataframe(filtered_changes, width="stretch", hide_index=True)

        with history_tab:
            st.subheader("Product Price Trend")
            product_options = _build_product_selector_options(filtered_history)
            if not product_options:
                st.info("No products match the current filters.")
            else:
                selected_label = st.selectbox(
                    "Select product",
                    options=list(product_options.keys()),
                    index=0,
                )
                selected_url = product_options[selected_label]
                chart_df, currencies = build_history_chart_df(
                    filtered_history,
                    selected_url,
                )
                if len(currencies) > 1:
                    st.warning(
                        f"Mixed currencies detected ({', '.join(currencies)}); "
                        "values are plotted on the same axis without FX conversion."
                    )
                if len(chart_df) >= 2:
                    st.line_chart(chart_df, width="stretch")
                elif len(chart_df) == 1:
                    st.info(
                        "Only 1 price snapshot exists for this product so far. "
                        "Run the scrape again to see a trend line."
                    )
                else:
                    st.info("No numeric price snapshots match the current filters.")

            st.subheader("Filtered Snapshots")
            if filtered_history.empty:
                st.caption("No snapshots match the current filters.")
            else:
                if has_direct_rows:
                    st.caption(
                        "For rows with `route='direct'`, `country` is only a requested label."
                    )
                st.dataframe(filtered_history, width="stretch", hide_index=True)
                csv_bytes = filtered_history.to_csv(index=False).encode("utf-8")
                st.download_button(
                    label="Download filtered CSV",
                    data=csv_bytes,
                    file_name="not_alone_filtered_snapshots.csv",
                    mime="text/csv",
                    width="content",
                )

        with runs_tab:
            st.subheader("Recent Scrape Runs")
            if runs_df.empty:
                st.caption("No scrape runs recorded yet.")
            else:
                st.dataframe(runs_df, width="stretch", hide_index=True)

            if last_summary is not None:
                with st.expander("Last scrape result", expanded=True):
                    st.json(last_summary)

        with insights_tab:
            st.subheader("What Changed Summary")
            window_map: dict[str, int | None] = {
                "Last 7 days": 7,
                "Last 30 days": 30,
                "All time": None,
            }
            window_label = st.selectbox(
                "Summary window",
                options=list(window_map.keys()),
                index=0,
            )
            change_records = [
                {k: (None if pd.isna(v) else v) for k, v in row.items()}
                for row in filtered_changes.to_dict(orient="records")
            ]
            review_records = [
                {k: (None if pd.isna(v) else v) for k, v in row.items()}
                for row in reviews_df.to_dict(orient="records")
            ]
            sentiment_summary = (
                summarize_sentiments(review_records) if review_records else None
            )
            summary_payload = generate_change_summary(
                change_records,
                sentiment_summary=sentiment_summary,
                window_days=window_map[window_label],
            )
            st.markdown(summary_payload["summary_text"])

            st.subheader("Review Sentiment")
            if sentiment_summary is not None:
                rcol1, rcol2, rcol3, rcol4 = st.columns(4)
                rcol1.metric("Reviews", sentiment_summary["total"])
                rcol2.metric("Positive", sentiment_summary["positive"])
                rcol3.metric("Neutral", sentiment_summary["neutral"])
                rcol4.metric("Negative", sentiment_summary["negative"])

                counts_df = pd.DataFrame(
                    {
                        "count": [
                            sentiment_summary["positive"],
                            sentiment_summary["neutral"],
                            sentiment_summary["negative"],
                        ]
                    },
                    index=["positive", "neutral", "negative"],
                )
                st.bar_chart(counts_df, width="stretch")
                st.dataframe(reviews_df, width="stretch", hide_index=True)
            else:
                st.info(
                    "No customer text reviews are stored yet. books.toscrape.com does not "
                    "include customer text reviews; synthetic or future reviews stored in "
                    "the `reviews` table appear here automatically."
                )

            st.subheader("Try the Sentiment Analyzer")
            sample_text = st.text_area(
                "Enter review text to score locally",
                value="",
                placeholder="e.g. Good cover art, but the pages are torn and binding broke.",
            )
            if sample_text.strip():
                scored_live = analyze_sentiment(sample_text)
                scol1, scol2, scol3 = st.columns(3)
                scol1.metric("Label", scored_live["label"])
                scol2.metric("Score", f"{scored_live['score']:+.4f}")
                scol3.metric("Confidence", f"{scored_live['confidence']:.4f}")
                pos_hits = ", ".join(scored_live["positive_hits"]) or "none"
                neg_hits = ", ".join(scored_live["negative_hits"]) or "none"
                st.caption(
                    f"Model: `{scored_live['model']}` | "
                    f"Positive hits: {pos_hits} | Negative hits: {neg_hits}"
                )

    st.divider()
    st.caption(
        "Sentiment uses local rule-based lexicon-v1 (offline, zero API keys); change "
        "summaries use deterministic templates with an optional llm_fn hook. "
        "books.toscrape.com has no text reviews, so review sentiment demos use synthetic fixtures."
    )


if __name__ == "__main__":
    main()

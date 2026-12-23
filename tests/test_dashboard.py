"""Offline unit and AppTest checks for app.dashboard (Phase 8)."""

from __future__ import annotations

import contextlib
from datetime import date
from pathlib import Path
import sqlite3
import subprocess
import sys

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from analysis.sentiment import score_reviews
from app import dashboard
from config import Settings
from db.database import get_connection, init_db, save_products_batch, save_reviews
from parser.books import DEFAULT_URL as DEFAULT_BOOK_URL

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_PATH = REPO_ROOT / "app" / "dashboard.py"


def _seed_sample_db(db_path: Path) -> Path:
    """Create a populated SQLite database with 2 runs, 2 books, and 2 countries."""
    with contextlib.closing(get_connection(db_path)) as conn:
        init_db(conn)
        save_products_batch(
            conn,
            [
                {
                    "url": "https://books.toscrape.com/catalogue/book-a_1/index.html",
                    "title": "Book (Vol. 1) [Sale]",
                    "category": "Travel",
                    "availability": "In stock",
                    "country": "GB",
                    "price": 20.00,
                    "currency": "GBP",
                    "rating": 4,
                },
                {
                    "url": "https://books.toscrape.com/catalogue/book-b_2/index.html",
                    "title": "Second Guide",
                    "category": None,
                    "availability": "In stock",
                    "country": "GB",
                    "price": 15.00,
                    "currency": "GBP",
                    "rating": 3,
                },
                {
                    "url": "https://books.toscrape.com/catalogue/book-a_1/index.html",
                    "title": "Book (Vol. 1) [Sale]",
                    "category": "Travel",
                    "availability": "In stock",
                    "country": "US",
                    "price": 25.00,
                    "currency": "USD",
                    "rating": 4,
                },
            ],
            target_country="GB",
            notes="run 1",
            captured_at="2026-01-10T10:00:00Z",
        )
        save_products_batch(
            conn,
            [
                {
                    "url": "https://books.toscrape.com/catalogue/book-a_1/index.html",
                    "title": "Book (Vol. 1) [Sale]",
                    "category": "Travel",
                    "availability": "In stock",
                    "country": "GB",
                    "price": 18.00,
                    "currency": "GBP",
                    "rating": 5,
                },
                {
                    "url": "https://books.toscrape.com/catalogue/book-b_2/index.html",
                    "title": "Second Guide",
                    "category": None,
                    "availability": "In stock",
                    "country": "GB",
                    "price": 15.00,
                    "currency": "GBP",
                    "rating": 3,
                },
            ],
            target_country="GB",
            notes="run 2",
            captured_at="2026-01-12T12:34:56.789012Z",
        )
    return db_path


def _sample_history_df() -> pd.DataFrame:
    """Build an in-memory canonical history DataFrame covering edge cases."""
    return pd.DataFrame(
        [
            {
                "snapshot_id": 1,
                "product_id": 1,
                "run_id": 1,
                "source_url": "https://books.toscrape.com/catalogue/a/index.html",
                "title": "Book (Vol. 1) [Sale]",
                "category": "Travel",
                "availability": "In stock",
                "country": "GB",
                "route": "direct",
                "price": 20.0,
                "currency": "GBP",
                "rating": 4,
                "captured_at": "2026-01-10T10:00:00Z",
            },
            {
                "snapshot_id": 2,
                "product_id": 1,
                "run_id": 2,
                "source_url": "https://books.toscrape.com/catalogue/a/index.html",
                "title": "Book (Vol. 1) [Sale]",
                "category": "Travel",
                "availability": "In stock",
                "country": "GB",
                "route": "proxy",
                "price": 18.0,
                "currency": "GBP",
                "rating": 5,
                "captured_at": "2026-01-12T12:00:00.123456Z",
            },
            {
                "snapshot_id": 3,
                "product_id": 1,
                "run_id": 1,
                "source_url": "https://books.toscrape.com/catalogue/a/index.html",
                "title": "Book (Vol. 1) [Sale]",
                "category": "Travel",
                "availability": "In stock",
                "country": "US",
                "route": "direct",
                "price": 24.0,
                "currency": "USD",
                "rating": 4,
                "captured_at": "2026-01-11T09:30:00Z",
            },
            {
                "snapshot_id": 4,
                "product_id": 2,
                "run_id": 2,
                "source_url": "https://books.toscrape.com/catalogue/b/index.html",
                "title": "Unpriced Item",
                "category": None,
                "availability": "Out of stock",
                "country": "GB",
                "route": None,
                "price": None,
                "currency": None,
                "rating": 2,
                "captured_at": "2026-01-13T08:15:00.500000Z",
            },
        ],
        columns=dashboard.HISTORY_COLUMNS,
    )


def test_load_dashboard_data_missing_db_does_not_create_file_or_dir(
    tmp_path: Path,
) -> None:
    missing_dir = tmp_path / "nonexistent"
    missing_db = missing_dir / "not_alone.db"

    result = dashboard.load_dashboard_data(missing_db)

    assert result["exists"] is False
    assert result["has_schema"] is False
    assert result["error"] is None
    assert list(result["history_df"].columns) == dashboard.HISTORY_COLUMNS
    assert list(result["changes_df"].columns) == dashboard.CHANGES_COLUMNS
    assert list(result["runs_df"].columns) == dashboard.RUNS_COLUMNS
    assert not missing_db.exists()
    assert not missing_dir.exists()


def test_load_dashboard_data_blank_path_returns_empty() -> None:
    result = dashboard.load_dashboard_data("   ")
    assert result["exists"] is False
    assert result["has_schema"] is False
    assert result["error"] is None


def test_load_dashboard_data_empty_sqlite_file_handles_missing_schema(
    tmp_path: Path,
) -> None:
    empty_db = tmp_path / "empty.db"
    with contextlib.closing(sqlite3.connect(empty_db)) as conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        conn.commit()

    result = dashboard.load_dashboard_data(empty_db)

    assert result["exists"] is True
    assert result["has_schema"] is False
    assert result["error"] is None
    assert result["history_df"].empty
    assert result["changes_df"].empty
    assert result["runs_df"].empty


def test_load_dashboard_data_reads_seeded_db_with_canonical_columns(
    tmp_path: Path,
) -> None:
    db_path = _seed_sample_db(tmp_path / "seeded.db")

    result = dashboard.load_dashboard_data(db_path)

    assert result["exists"] is True
    assert result["has_schema"] is True
    assert result["error"] is None
    assert list(result["history_df"].columns) == dashboard.HISTORY_COLUMNS
    assert list(result["changes_df"].columns) == dashboard.CHANGES_COLUMNS
    assert list(result["runs_df"].columns) == dashboard.RUNS_COLUMNS
    assert len(result["history_df"]) == 5
    assert len(result["changes_df"]) == 2
    assert len(result["runs_df"]) == 2
    assert list(result["runs_df"]["id"]) == [2, 1]


def test_load_dashboard_data_redacts_corrupt_or_unreadable_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "bad.db"
    db_file.write_bytes(b"placeholder")

    def _boom(_path: Path) -> sqlite3.Connection:
        raise sqlite3.DatabaseError("failed via http://alice:secret@proxy:8080")

    monkeypatch.setattr(dashboard, "get_connection", _boom)
    result = dashboard.load_dashboard_data(db_file)

    assert result["exists"] is True
    assert result["has_schema"] is False
    assert result["error"] is not None
    assert "alice:secret" not in result["error"]
    assert "http://***@proxy:8080" in result["error"]


def test_get_db_file_signature_changes_on_modification(tmp_path: Path) -> None:
    db_path = tmp_path / "sig.db"
    assert dashboard.get_db_file_signature("") == (False, 0, 0)
    assert dashboard.get_db_file_signature(db_path) == (False, 0, 0)

    db_path.write_bytes(b"abc")
    sig1 = dashboard.get_db_file_signature(db_path)
    assert sig1[0] is True
    assert sig1[2] == 3

    db_path.write_bytes(b"abcdefg")
    sig2 = dashboard.get_db_file_signature(db_path)
    assert sig2[0] is True
    assert sig2 != sig1
    assert sig2[2] == 7


def test_filter_history_df_filters_and_preserves_input() -> None:
    history = _sample_history_df()
    original_snapshot = history.copy(deep=True)

    us_only = dashboard.filter_history_df(history, countries=["us"])
    assert len(us_only) == 1
    assert us_only.iloc[0]["country"] == "US"

    uncat = dashboard.filter_history_df(history, categories=["Uncategorized"])
    assert len(uncat) == 1
    assert uncat.iloc[0]["title"] == "Unpriced Item"

    regex_search = dashboard.filter_history_df(
        history,
        search_query="Book (Vol. 1) [Sale]",
    )
    assert len(regex_search) == 3

    date_filtered = dashboard.filter_history_df(
        history,
        date_range=(date(2026, 1, 11), date(2026, 1, 12)),
    )
    assert list(date_filtered["snapshot_id"]) == [2, 3]

    pd.testing.assert_frame_equal(history, original_snapshot)


def test_filter_changes_df_and_compute_kpis() -> None:
    changes = pd.DataFrame(
        [
            {
                "source_url": "https://books.toscrape.com/catalogue/a/index.html",
                "title": "Book A",
                "country": "GB",
                "previous_price": 20.0,
                "previous_currency": "GBP",
                "previous_captured_at": "2026-01-10T10:00:00Z",
                "latest_price": 18.0,
                "latest_currency": "GBP",
                "latest_captured_at": "2026-01-12T10:00:00Z",
                "delta": -2.0,
                "pct_change": -10.0,
            },
            {
                "source_url": "https://books.toscrape.com/catalogue/b/index.html",
                "title": "Book B",
                "country": "GB",
                "previous_price": 15.0,
                "previous_currency": "GBP",
                "previous_captured_at": "2026-01-10T10:00:00Z",
                "latest_price": 15.0,
                "latest_currency": "GBP",
                "latest_captured_at": "2026-01-12T10:00:00Z",
                "delta": 0.0,
                "pct_change": 0.0,
            },
            {
                "source_url": "https://books.toscrape.com/catalogue/c/index.html",
                "title": "Book C",
                "country": "US",
                "previous_price": 10.0,
                "previous_currency": "GBP",
                "previous_captured_at": "2026-01-10T10:00:00Z",
                "latest_price": 12.0,
                "latest_currency": "USD",
                "latest_captured_at": "2026-01-12T10:00:00Z",
                "delta": None,
                "pct_change": None,
            },
        ],
        columns=dashboard.CHANGES_COLUMNS,
    )
    original_changes = changes.copy(deep=True)

    assert dashboard.filter_changes_df(changes, allowed_urls=set()).empty
    changed_gb = dashboard.filter_changes_df(
        changes,
        countries=["gb"],
        changed_only=True,
    )
    assert list(changed_gb["title"]) == ["Book A"]

    pd.testing.assert_frame_equal(changes, original_changes)

    kpis = dashboard.compute_kpis(_sample_history_df(), changes)
    assert kpis == {
        "products": 2,
        "snapshots": 4,
        "countries": 2,
        "price_changes": 1,
    }


def test_build_latest_and_country_pivot_dfs() -> None:
    history = _sample_history_df()
    latest = dashboard.build_latest_comparison_df(history)

    assert list(latest.columns) == dashboard.LATEST_COLUMNS
    assert len(latest) == 3
    gb_a = latest[
        (latest["source_url"] == "https://books.toscrape.com/catalogue/a/index.html")
        & (latest["country"] == "GB")
    ].iloc[0]
    assert gb_a["price"] == 18.0
    assert gb_a["rating"] == 5
    assert gb_a["route"] == "proxy"
    assert gb_a["country_label"] == "GB (proxy)"

    us_a = latest[
        (latest["source_url"] == "https://books.toscrape.com/catalogue/a/index.html")
        & (latest["country"] == "US")
    ].iloc[0]
    assert us_a["route"] == "direct"
    assert us_a["country_label"] == "US (requested label)"

    gb_b = latest[
        (latest["source_url"] == "https://books.toscrape.com/catalogue/b/index.html")
    ].iloc[0]
    assert gb_b["country_label"] == "GB (route unknown)"

    single_country_latest = latest[latest["country"] == "GB"]
    assert dashboard.build_country_pivot_df(single_country_latest).empty

    pivot = dashboard.build_country_pivot_df(latest)
    assert not pivot.empty
    assert list(pivot.columns) == ["title", "source_url", "currency", "GB", "US"]
    assert len(pivot) == 2
    gbp_row = pivot[pivot["currency"] == "GBP"].iloc[0]
    usd_row = pivot[pivot["currency"] == "USD"].iloc[0]
    assert gbp_row["GB"] == 18.0
    assert pd.isna(gbp_row["US"])
    assert usd_row["US"] == 24.0
    assert pd.isna(usd_row["GB"])


def test_build_history_chart_df_mixed_currencies_and_missing_values() -> None:
    history = _sample_history_df()
    chart_df, currencies = dashboard.build_history_chart_df(
        history,
        "https://books.toscrape.com/catalogue/a/index.html",
    )

    assert currencies == ["GBP", "USD"]
    assert list(chart_df.columns) == ["GB", "US"]
    assert len(chart_df) == 3
    assert chart_df.index.is_monotonic_increasing
    assert chart_df.iloc[0]["GB"] == 20.0
    assert chart_df.iloc[1]["US"] == 24.0
    assert chart_df.iloc[2]["GB"] == 18.0

    unpriced_df, unpriced_currencies = dashboard.build_history_chart_df(
        history,
        "https://books.toscrape.com/catalogue/b/index.html",
    )
    assert unpriced_df.empty
    assert unpriced_currencies == []

    missing_df, missing_currencies = dashboard.build_history_chart_df(
        history,
        "https://books.toscrape.com/does-not-exist",
    )
    assert missing_df.empty
    assert missing_currencies == []


def test_resolve_scrape_target_presets_and_validation() -> None:
    url, category = dashboard.resolve_scrape_target("Travel category (11 books)")
    assert url == DEFAULT_BOOK_URL
    assert category == "Travel"

    home_url, home_cat = dashboard.resolve_scrape_target(
        "Books homepage (page 1, 20 books)",
        category_input="All",
    )
    assert home_url == "https://books.toscrape.com/"
    assert home_cat == "All"

    custom_url, custom_cat = dashboard.resolve_scrape_target(
        "Custom HTTP(S) URL",
        custom_url="  https://books.toscrape.com/catalogue/page-2.html  ",
    )
    assert custom_url == "https://books.toscrape.com/catalogue/page-2.html"
    assert custom_cat is None

    for bad_url in ("", "ftp://bad.example/file", "not-a-url", "https://a.com bad"):
        with pytest.raises(ValueError):
            dashboard.resolve_scrape_target("Custom HTTP(S) URL", custom_url=bad_url)

    with pytest.raises(ValueError):
        dashboard.resolve_scrape_target("Unknown Preset")


def test_execute_scrape_job_delegates_and_redacts_errors() -> None:
    captured: dict[str, object] = {}

    def _fake_pipeline(targets, **kwargs):
        captured["targets"] = targets
        captured["kwargs"] = kwargs
        return {
            "status": "dry_run",
            "planned_jobs": 1,
            "saved_snapshots": 0,
            "failed_jobs": 0,
            "jobs": [],
            "errors": [],
        }

    cfg = Settings(db_path="unused.db", target_country="GB", log_path="")
    summary = dashboard.execute_scrape_job(
        preset_label="Travel category (11 books)",
        custom_url="",
        country="us",
        category_input="",
        db_path="temp.db",
        settings=cfg,
        respect_robots=False,
        dry_run=True,
        pipeline_fn=_fake_pipeline,
    )

    assert summary["status"] == "dry_run"
    assert captured["targets"] == [
        {"url": DEFAULT_BOOK_URL, "country": "US", "category": "Travel"}
    ]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["settings"] is cfg
    assert kwargs["db_path"] == "temp.db"
    assert kwargs["respect_robots"] is False
    assert kwargs["dry_run"] is True

    def _failing_pipeline(_targets, **_kwargs):
        raise RuntimeError("Proxy failed at http://alice:secret@proxy:8080/path")

    err_summary = dashboard.execute_scrape_job(
        preset_label="Books homepage (page 1, 20 books)",
        custom_url="",
        country="GB",
        category_input="",
        db_path="temp.db",
        settings=cfg,
        pipeline_fn=_failing_pipeline,
    )

    assert err_summary["status"] == "error"
    assert err_summary["saved_snapshots"] == 0
    assert err_summary["failed_jobs"] == 1
    assert "alice:secret" not in err_summary["error"]
    assert "http://***@proxy:8080/path" in err_summary["error"]
    assert "alice:secret" not in err_summary["errors"][0]["error"]

    def _sqlite_failing_pipeline(_targets, **_kwargs):
        raise sqlite3.OperationalError(
            "database is locked via http://alice:secret@proxy:8080/path"
        )

    db_err_summary = dashboard.execute_scrape_job(
        preset_label="Books homepage (page 1, 20 books)",
        custom_url="",
        country="GB",
        category_input="",
        db_path="temp.db",
        settings=cfg,
        pipeline_fn=_sqlite_failing_pipeline,
    )
    assert db_err_summary["status"] == "error"
    assert db_err_summary["saved_snapshots"] == 0
    assert db_err_summary["failed_jobs"] == 1
    assert "database is locked" in db_err_summary["error"]
    assert "alice:secret" not in db_err_summary["error"]
    assert "http://***@proxy:8080/path" in db_err_summary["error"]


def test_import_dashboard_has_no_db_or_log_side_effects(tmp_path: Path) -> None:
    target_db = tmp_path / "should_not_exist.db"
    target_log = tmp_path / "should_not_exist.log"
    env = {
        "PATH": "",
        "SYSTEMROOT": str(Path("C:/Windows")),
        "DB_PATH": str(target_db),
        "LOG_PATH": str(target_log),
    }
    proc = subprocess.run(
        [sys.executable, "-c", "import app.dashboard"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not target_db.exists()
    assert not target_log.exists()


def test_apptest_empty_state_does_not_create_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_db = tmp_path / "missing.db"
    monkeypatch.setenv("DB_PATH", str(missing_db))
    monkeypatch.setenv("LOG_PATH", "none")

    at = AppTest.from_file(str(DASHBOARD_PATH))
    at.run(timeout=20)

    assert not at.exception
    assert not missing_db.exists()
    assert len(at.info) >= 1
    assert "No database file exists yet" in at.info[0].value
    assert not at.metric


def test_apptest_populated_state_renders_kpis_tabs_and_tables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seeded_db = _seed_sample_db(tmp_path / "seeded.db")
    monkeypatch.setenv("DB_PATH", str(seeded_db))
    monkeypatch.setenv("LOG_PATH", "none")

    at = AppTest.from_file(str(DASHBOARD_PATH))
    at.run(timeout=20)

    assert not at.exception
    metric_values = {m.label: m.value for m in at.metric}
    assert metric_values == {
        "Tracked Products": "2",
        "Price Snapshots": "5",
        "Countries": "2",
        "Price Changes": "1",
    }
    assert len(at.dataframe) >= 3
    assert any("Mixed currencies" in w.value for w in at.warning)


def test_load_dashboard_data_reviews_absent_and_present(tmp_path: Path) -> None:
    no_reviews_db = _seed_sample_db(tmp_path / "no_reviews.db")
    with contextlib.closing(sqlite3.connect(no_reviews_db)) as conn:
        conn.execute("DROP TABLE reviews")
        conn.commit()

    absent = dashboard.load_dashboard_data(no_reviews_db)
    assert absent["exists"] is True
    assert absent["has_schema"] is True
    assert absent["error"] is None
    assert absent["reviews_df"].empty
    assert list(absent["reviews_df"].columns) == dashboard.REVIEWS_COLUMNS

    with_reviews_db = _seed_sample_db(tmp_path / "with_reviews.db")
    with contextlib.closing(get_connection(with_reviews_db)) as conn:
        product_id = int(
            conn.execute(
                "SELECT id FROM products WHERE source_url = ?",
                ("https://books.toscrape.com/catalogue/book-a_1/index.html",),
            ).fetchone()["id"]
        )
        scored = score_reviews(
            [
                {
                    "reviewer": "Synthetic Reviewer",
                    "rating": 5,
                    "text": "Great book, crisp print and fast shipping!",
                    "reviewed_at": "2026-01-12T15:00:00Z",
                }
            ]
        )
        save_reviews(conn, product_id, scored)

    present = dashboard.load_dashboard_data(with_reviews_db)
    assert list(present["reviews_df"].columns) == dashboard.REVIEWS_COLUMNS
    assert len(present["reviews_df"]) == 1
    assert present["reviews_df"].iloc[0]["sentiment_label"] == "positive"
    assert present["reviews_df"].iloc[0]["title"] == "Book (Vol. 1) [Sale]"


def test_dashboard_direct_country_label_and_legacy_db_without_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert dashboard.format_country_label("gb", "direct") == "GB (requested label)"
    assert dashboard.format_country_label("us", "proxy") == "US (proxy)"
    assert dashboard.format_country_label("de", None) == "DE (route unknown)"

    legacy_db = tmp_path / "legacy.db"
    with contextlib.closing(sqlite3.connect(legacy_db)) as conn:
        conn.executescript(
            """
            CREATE TABLE scrape_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                target_country TEXT,
                status TEXT NOT NULL,
                notes TEXT
            );
            CREATE TABLE products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_url TEXT NOT NULL UNIQUE,
                title TEXT,
                category TEXT,
                availability TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE price_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL,
                run_id INTEGER,
                country TEXT,
                price REAL,
                currency TEXT,
                rating INTEGER,
                captured_at TEXT NOT NULL
            );
            INSERT INTO products (source_url, title, category, created_at)
                VALUES ('https://books.toscrape.com/catalogue/old_1/index.html', 'Legacy Book', 'Travel', '2026-01-01T00:00:00Z');
            INSERT INTO price_snapshots (product_id, country, price, currency, rating, captured_at)
                VALUES (1, 'GB', 12.5, 'GBP', 4, '2026-01-01T00:00:00Z');
            """
        )
    loaded = dashboard.load_dashboard_data(legacy_db)
    assert loaded["has_schema"] is True
    assert list(loaded["history_df"].columns) == dashboard.HISTORY_COLUMNS
    assert loaded["history_df"].iloc[0]["route"] is None

    direct_db = tmp_path / "direct.db"
    with contextlib.closing(get_connection(direct_db)) as conn:
        init_db(conn)
        save_products_batch(
            conn,
            [
                {
                    "url": "https://books.toscrape.com/catalogue/direct_1/index.html",
                    "title": "Direct Book",
                    "category": "Travel",
                    "country": "US",
                    "route": "direct",
                    "price": 15.0,
                    "currency": "GBP",
                    "rating": 4,
                }
            ],
            target_country="US",
            captured_at="2026-01-10T10:00:00Z",
        )
    monkeypatch.setenv("DB_PATH", str(direct_db))
    monkeypatch.setenv("LOG_PATH", "none")

    at = AppTest.from_file(str(DASHBOARD_PATH))
    at.run(timeout=20)
    assert not at.exception
    assert not at.warning
    assert any("requested label" in info.value for info in at.info)


def test_apptest_insights_tab_renders_four_tabs_without_warnings_or_stale_caption(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clean_db = tmp_path / "single_currency_reviews.db"
    with contextlib.closing(get_connection(clean_db)) as conn:
        init_db(conn)
        save_products_batch(
            conn,
            [
                {
                    "url": "https://books.toscrape.com/catalogue/solo_1/index.html",
                    "title": "Solo Book",
                    "category": "Travel",
                    "availability": "In stock",
                    "country": "GB",
                    "price": 22.00,
                    "currency": "GBP",
                    "rating": 4,
                }
            ],
            target_country="GB",
            captured_at="2026-01-10T10:00:00Z",
        )
        save_products_batch(
            conn,
            [
                {
                    "url": "https://books.toscrape.com/catalogue/solo_1/index.html",
                    "title": "Solo Book",
                    "category": "Travel",
                    "availability": "In stock",
                    "country": "GB",
                    "price": 19.00,
                    "currency": "GBP",
                    "rating": 5,
                }
            ],
            target_country="GB",
            captured_at="2026-01-12T10:00:00Z",
        )
        product_id = int(conn.execute("SELECT id FROM products").fetchone()["id"])
        save_reviews(
            conn,
            product_id,
            score_reviews(
                [
                    {
                        "reviewer": "Demo User",
                        "rating": 5,
                        "text": "Amazing read and great value.",
                        "reviewed_at": "2026-01-12T11:00:00Z",
                    }
                ]
            ),
        )

    monkeypatch.setenv("DB_PATH", str(clean_db))
    monkeypatch.setenv("LOG_PATH", "none")

    at = AppTest.from_file(str(DASHBOARD_PATH))
    at.run(timeout=20)

    assert not at.exception
    assert not at.warning
    assert [tab.label for tab in at.tabs] == [
        "Overview & Comparison",
        "Price History",
        "Scrape Runs",
        "Insights & Reviews",
    ]
    all_captions = " ".join(c.value for c in at.caption)
    assert "planned for Phase 9" not in all_captions
    assert "lexicon-v1" in all_captions
    metric_values = {m.label: m.value for m in at.metric}
    assert metric_values["Reviews"] == "1"
    assert metric_values["Positive"] == "1"

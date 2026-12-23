"""Offline unit and integration tests for db.database and db/schema.sql."""

from __future__ import annotations

import io
import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from cleaner.cleaner import clean_products
from db.database import (
    finish_scrape_run,
    get_connection,
    get_price_changes,
    get_price_history,
    init_db,
    main,
    save_product_snapshot,
    save_products_batch,
    save_reviews,
    start_scrape_run,
)

BOOK_URL_1 = "https://books.toscrape.com/catalogue/its-only-the-himalayas_981/index.html"
BOOK_URL_2 = "https://books.toscrape.com/catalogue/full-moon-over-noahs-ark_811/index.html"


def _sample_cleaned_product(
    *,
    title: str = "It's Only the Himalayas",
    price: float | None = 51.77,
    currency: str | None = "GBP",
    rating: int | None = 2,
    url: str = BOOK_URL_1,
    category: str | None = "Travel",
    availability: str | None = "In stock",
    country: str | None = "GB",
) -> dict[str, Any]:
    return {
        "title": title,
        "price": price,
        "currency": currency,
        "rating": rating,
        "url": url,
        "category": category,
        "availability": availability,
        "country": country,
    }


@pytest.fixture()
def conn() -> sqlite3.Connection:
    connection = get_connection(":memory:")
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# 1. get_connection & init_db
# ---------------------------------------------------------------------------


def test_get_connection_creates_parent_dir_and_sets_pragmas(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "dir" / "history.db"
    assert not db_file.parent.exists()

    connection = get_connection(db_file)
    try:
        assert db_file.parent.is_dir()
        assert connection.row_factory is sqlite3.Row
        fk_enabled = connection.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert fk_enabled == 1
        journal_mode = connection.execute("PRAGMA journal_mode;").fetchone()[0]
        assert journal_mode.lower() != "wal"
    finally:
        connection.close()


def test_get_connection_memory_creates_no_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    connection = get_connection(":memory:")
    try:
        assert list(tmp_path.iterdir()) == []
        assert connection.row_factory is sqlite3.Row
        assert connection.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
    finally:
        connection.close()


def test_migrate_v0_rebuilds_scrape_runs_preserving_run_ids_and_fk_integrity(
    tmp_path: Path,
) -> None:
    legacy_db = tmp_path / "legacy_v0.db"
    conn = get_connection(legacy_db)
    try:
        conn.executescript(
            """
            CREATE TABLE scrape_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                target_country TEXT,
                status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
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
                price REAL CHECK (price IS NULL OR price >= 0),
                currency TEXT,
                rating INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
                captured_at TEXT NOT NULL,
                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
                FOREIGN KEY (run_id) REFERENCES scrape_runs(id) ON DELETE SET NULL
            );
            INSERT INTO scrape_runs (started_at, finished_at, target_country, status)
                VALUES ('2026-01-01T00:00:00Z', '2026-01-01T00:01:00Z', 'GB', 'completed');
            INSERT INTO scrape_runs (started_at, finished_at, target_country, status)
                VALUES ('2026-01-02T00:00:00Z', '2026-01-02T00:01:00Z', 'GB', 'failed');
            INSERT INTO scrape_runs (started_at, finished_at, target_country, status)
                VALUES ('2026-01-03T00:00:00Z', '2026-01-03T00:01:00Z', 'GB', 'completed');
            DELETE FROM scrape_runs WHERE id = 3;
            INSERT INTO products (source_url, title, created_at)
                VALUES ('https://books.toscrape.com/catalogue/a/index.html', 'Book A', '2026-01-01T00:00:00Z');
            INSERT INTO price_snapshots (product_id, run_id, country, price, currency, captured_at)
                VALUES (1, 1, 'GB', 10.0, 'GBP', '2026-01-01T00:00:00Z');
            INSERT INTO price_snapshots (product_id, run_id, country, price, currency, captured_at)
                VALUES (1, 2, 'GB', 12.0, 'GBP', '2026-01-02T00:00:00Z');
            """
        )
        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 0

        init_db(conn)
        # Re-running init_db must remain idempotent.
        init_db(conn)

        assert conn.execute("PRAGMA user_version;").fetchone()[0] == 2
        assert conn.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []

        snaps = conn.execute(
            "SELECT id, run_id, route FROM price_snapshots ORDER BY id ASC"
        ).fetchall()
        assert [(r["id"], r["run_id"], r["route"]) for r in snaps] == [
            (1, 1, None),
            (2, 2, None),
        ]

        # Sequence preserved (deleted run 3 means next ID is 4) and 'partial' is accepted.
        partial_id = start_scrape_run(
            conn,
            target_country="GB",
            status="partial",
            started_at="2026-01-04T00:00:00Z",
        )
        assert partial_id == 4
        finish_scrape_run(conn, partial_id, status="partial")

        with pytest.raises(sqlite3.IntegrityError):
            start_scrape_run(conn, target_country="GB", status="bogus")

        # ON DELETE SET NULL foreign key action still works after table rebuild.
        conn.execute("DELETE FROM scrape_runs WHERE id = 1")
        conn.commit()
        assert (
            conn.execute("SELECT run_id FROM price_snapshots WHERE id = 1").fetchone()["run_id"]
            is None
        )
    finally:
        conn.close()


def test_init_db_is_idempotent_and_ignores_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    connection = get_connection(":memory:")
    try:
        init_db(connection)
        init_db(connection)
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert tables == {"scrape_runs", "products", "price_snapshots", "reviews"}
        assert connection.execute("PRAGMA foreign_keys;").fetchone()[0] == 1
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# 2. Schema constraints & foreign key actions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "rating"),
    [
        (-1.0, 3),
        (10.0, 0),
        (10.0, 6),
    ],
)
def test_price_snapshot_check_constraints(
    conn: sqlite3.Connection,
    price: float,
    rating: int,
) -> None:
    conn.execute(
        "INSERT INTO products (source_url, created_at) VALUES (?, ?)",
        (BOOK_URL_1, "2026-12-24T00:00:00Z"),
    )
    product_id = conn.execute("SELECT id FROM products").fetchone()["id"]
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO price_snapshots (product_id, price, rating, captured_at)
            VALUES (?, ?, ?, ?)
            """,
            (product_id, price, rating, "2026-12-24T00:00:00Z"),
        )


def test_delete_product_cascades_to_snapshots_and_reviews(
    conn: sqlite3.Connection,
) -> None:
    save_product_snapshot(
        conn,
        _sample_cleaned_product(),
        captured_at="2026-12-24T00:00:00Z",
    )
    product_id = conn.execute("SELECT id FROM products").fetchone()["id"]
    inserted = save_reviews(
        conn,
        product_id,
        [{"reviewer": "Alice", "rating": 5, "text": "Great!", "reviewed_at": "2026-12-20"}],
    )
    assert inserted == 1

    conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
    conn.commit()

    assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 0


def test_delete_scrape_run_sets_snapshot_run_id_null(
    conn: sqlite3.Connection,
) -> None:
    run_id = start_scrape_run(conn, target_country="GB", started_at="2026-12-24T00:00:00Z")
    snapshot_id = save_product_snapshot(
        conn,
        _sample_cleaned_product(),
        run_id=run_id,
        captured_at="2026-12-24T00:00:00Z",
    )

    conn.execute("DELETE FROM scrape_runs WHERE id = ?", (run_id,))
    conn.commit()

    row = conn.execute(
        "SELECT run_id FROM price_snapshots WHERE id = ?",
        (snapshot_id,),
    ).fetchone()
    assert row["run_id"] is None


def test_save_reviews_unknown_product_raises_integrity_error(
    conn: sqlite3.Connection,
) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        save_reviews(
            conn,
            9999,
            [{"reviewer": "Ghost", "rating": 4, "text": "No product", "reviewed_at": None}],
        )


def test_finish_scrape_run_unknown_id_raises(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="Unknown scrape run id"):
        finish_scrape_run(conn, 9999, status="completed")


# ---------------------------------------------------------------------------
# 3. save_product_snapshot
# ---------------------------------------------------------------------------


def test_save_product_snapshot_accepts_phase3_url_and_schema_source_url(
    conn: sqlite3.Connection,
) -> None:
    snap1 = save_product_snapshot(
        conn,
        _sample_cleaned_product(price=51.77),
        captured_at="2026-12-24T00:00:00Z",
    )
    snap2 = save_product_snapshot(
        conn,
        {
            "source_url": BOOK_URL_1,
            "title": "It's Only the Himalayas (2nd Ed)",
            "category": None,
            "availability": "In stock (5 available)",
            "price": 49.77,
            "currency": "gbp",
            "rating": 3,
            "country": "gb",
        },
        captured_at="2026-12-24T01:00:00Z",
    )

    assert snap1 != snap2
    products = conn.execute("SELECT * FROM products").fetchall()
    snapshots = conn.execute(
        "SELECT * FROM price_snapshots ORDER BY id ASC"
    ).fetchall()
    assert len(products) == 1
    assert len(snapshots) == 2

    product = products[0]
    assert product["source_url"] == BOOK_URL_1
    assert product["created_at"] == "2026-12-24T00:00:00Z"
    assert product["title"] == "It's Only the Himalayas (2nd Ed)"
    assert product["category"] == "Travel"  # NULL did not clobber existing value
    assert product["availability"] == "In stock (5 available)"

    assert snapshots[0]["price"] == 51.77
    assert snapshots[1]["price"] == 49.77
    assert snapshots[1]["currency"] == "GBP"
    assert snapshots[1]["country"] == "GB"


def test_save_product_snapshot_blank_source_url_falls_back_to_url(
    conn: sqlite3.Connection,
) -> None:
    s1 = save_product_snapshot(
        conn,
        {**_sample_cleaned_product(url=BOOK_URL_1), "source_url": ""},
        captured_at="2026-12-24T00:00:00Z",
    )
    s2 = save_product_snapshot(
        conn,
        {**_sample_cleaned_product(url=BOOK_URL_2), "source_url": "   "},
        captured_at="2026-12-24T00:01:00Z",
    )
    urls = {row["snapshot_id"]: row["source_url"] for row in get_price_history(conn)}
    assert urls == {s1: BOOK_URL_1, s2: BOOK_URL_2}


def test_save_product_snapshot_route_validation_and_migration(
    tmp_path: Path,
    conn: sqlite3.Connection,
) -> None:
    s_direct = save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1),
        route="DIRECT",
        captured_at="2026-12-24T00:00:00Z",
    )
    s_proxy = save_product_snapshot(
        conn,
        {**_sample_cleaned_product(url=BOOK_URL_2), "route": "proxy"},
        captured_at="2026-12-24T00:01:00Z",
    )
    s_none = save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1),
        captured_at="2026-12-24T00:02:00Z",
    )
    routes = {
        row["snapshot_id"]: row["route"]
        for row in get_price_history(conn)
    }
    assert routes == {s_direct: "direct", s_proxy: "proxy", s_none: None}

    with pytest.raises(ValueError, match="Invalid route"):
        save_product_snapshot(conn, _sample_cleaned_product(), route="tor")

    with pytest.raises(sqlite3.IntegrityError):
        product_id = conn.execute("SELECT id FROM products LIMIT 1").fetchone()["id"]
        conn.execute(
            "INSERT INTO price_snapshots (product_id, route, captured_at) VALUES (?, ?, ?)",
            (product_id, "vpn", "2026-12-24T00:03:00Z"),
        )

    # Older DB without route column gains the column via init_db.
    legacy_db = tmp_path / "legacy_no_route.db"
    legacy_conn = get_connection(legacy_db)
    try:
        legacy_conn.executescript(
            """
            CREATE TABLE scrape_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                target_country TEXT,
                status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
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
                price REAL CHECK (price IS NULL OR price >= 0),
                currency TEXT,
                rating INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
                captured_at TEXT NOT NULL,
                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
                FOREIGN KEY (run_id) REFERENCES scrape_runs(id) ON DELETE SET NULL
            );
            INSERT INTO products (source_url, title, created_at) VALUES ('https://example.com/1', 'Old', '2026-01-01T00:00:00Z');
            INSERT INTO price_snapshots (product_id, country, price, currency, captured_at) VALUES (1, 'GB', 10.0, 'GBP', '2026-01-01T00:00:00Z');
            """
        )
        init_db(legacy_conn)
        history = get_price_history(legacy_conn)
        assert len(history) == 1
        assert history[0]["route"] is None
    finally:
        legacy_conn.close()


def test_save_product_snapshot_none_price_forces_currency_none(
    conn: sqlite3.Connection,
) -> None:
    snapshot_id = save_product_snapshot(
        conn,
        _sample_cleaned_product(price=None, currency="GBP"),
        captured_at="2026-12-24T00:00:00Z",
    )
    row = conn.execute(
        "SELECT price, currency FROM price_snapshots WHERE id = ?",
        (snapshot_id,),
    ).fetchone()
    assert row["price"] is None
    assert row["currency"] is None


@pytest.mark.parametrize(
    ("bad_product", "bad_ts"),
    [
        (_sample_cleaned_product(url=""), "2026-12-24T00:00:00Z"),
        (_sample_cleaned_product(url="   "), "2026-12-24T00:00:00Z"),
        (_sample_cleaned_product(price=-0.01), "2026-12-24T00:00:00Z"),
        (_sample_cleaned_product(price=float("nan")), "2026-12-24T00:00:00Z"),
        (_sample_cleaned_product(price=True), "2026-12-24T00:00:00Z"),  # type: ignore[arg-type]
        (_sample_cleaned_product(rating=0), "2026-12-24T00:00:00Z"),
        (_sample_cleaned_product(rating=6), "2026-12-24T00:00:00Z"),
        (_sample_cleaned_product(rating=True), "2026-12-24T00:00:00Z"),  # type: ignore[arg-type]
        (_sample_cleaned_product(), "not-a-timestamp"),
    ],
)
def test_save_product_snapshot_rejects_invalid_inputs(
    conn: sqlite3.Connection,
    bad_product: dict[str, Any],
    bad_ts: str,
) -> None:
    with pytest.raises(ValueError):
        save_product_snapshot(conn, bad_product, captured_at=bad_ts)


# ---------------------------------------------------------------------------
# 4. save_products_batch & scrape_runs
# ---------------------------------------------------------------------------


def test_save_products_batch_infers_country_and_respects_explicit_fallback(
    conn: sqlite3.Connection,
) -> None:
    summary1 = save_products_batch(
        conn,
        [
            _sample_cleaned_product(url=BOOK_URL_1, country="gb"),
            _sample_cleaned_product(url=BOOK_URL_2, country="GB"),
        ],
        captured_at="2026-12-24T00:00:00Z",
    )
    assert summary1["target_country"] == "GB"
    assert summary1["saved_snapshots"] == 2
    assert summary1["skipped_invalid"] == 0

    run1 = conn.execute(
        "SELECT * FROM scrape_runs WHERE id = ?",
        (summary1["run_id"],),
    ).fetchone()
    assert run1["status"] == "completed"
    assert run1["target_country"] == "GB"
    assert run1["finished_at"] is not None

    summary2 = save_products_batch(
        conn,
        [
            _sample_cleaned_product(url=BOOK_URL_1, country=None),
            _sample_cleaned_product(url=BOOK_URL_2, country="us"),
        ],
        target_country="ca",
        captured_at="2026-12-24T01:00:00Z",
    )
    assert summary2["target_country"] == "CA"
    snaps = conn.execute(
        "SELECT p.source_url, ps.country FROM price_snapshots ps "
        "JOIN products p ON p.id = ps.product_id "
        "WHERE ps.run_id = ? ORDER BY p.source_url ASC",
        (summary2["run_id"],),
    ).fetchall()
    # Explicit per-record country ("US") is preserved; missing country gets "CA".
    countries = {row["source_url"]: row["country"] for row in snaps}
    assert countries[BOOK_URL_1] == "CA"
    assert countries[BOOK_URL_2] == "US"


def test_save_products_batch_rolls_back_and_marks_failed_on_invalid_item(
    conn: sqlite3.Connection,
) -> None:
    with pytest.raises(ValueError, match="non-empty"):
        save_products_batch(
            conn,
            [
                _sample_cleaned_product(url=BOOK_URL_1, price=51.77),
                _sample_cleaned_product(url="", price=45.17),
            ],
            captured_at="2026-12-24T00:00:00Z",
        )

    assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 0

    run = conn.execute("SELECT * FROM scrape_runs").fetchone()
    assert run["status"] == "failed"
    assert run["finished_at"] is not None
    assert "non-empty" in run["notes"]


def test_save_products_batch_skip_invalid(conn: sqlite3.Connection) -> None:
    summary = save_products_batch(
        conn,
        [
            _sample_cleaned_product(url=BOOK_URL_1, price=51.77),
            "not-a-dict",
            _sample_cleaned_product(url="", price=10.0),
            _sample_cleaned_product(url=BOOK_URL_2, price=45.17),
        ],
        target_country="GB",
        captured_at="2026-12-24T00:00:00Z",
        skip_invalid=True,
    )
    assert summary["input_records"] == 4
    assert summary["saved_snapshots"] == 2
    assert summary["skipped_invalid"] == 2
    assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 2


# ---------------------------------------------------------------------------
# 5. save_reviews deduplication
# ---------------------------------------------------------------------------


def test_save_reviews_deduplicates_including_null_fields(
    conn: sqlite3.Connection,
) -> None:
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1),
        captured_at="2026-12-24T00:00:00Z",
    )
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_2),
        captured_at="2026-12-24T00:00:00Z",
    )
    ids = {
        row["source_url"]: row["id"]
        for row in conn.execute("SELECT id, source_url FROM products").fetchall()
    }
    nullable_review = {
        "reviewer": None,
        "rating": 5,
        "text": "Solid read.",
        "reviewed_at": None,
    }
    assert save_reviews(conn, ids[BOOK_URL_1], [nullable_review]) == 1
    assert save_reviews(conn, ids[BOOK_URL_1], [nullable_review]) == 0
    # Different text and different product_id both insert cleanly.
    assert (
        save_reviews(
            conn,
            ids[BOOK_URL_1],
            [{**nullable_review, "text": "Second distinct review."}],
        )
        == 1
    )
    assert save_reviews(conn, ids[BOOK_URL_2], [nullable_review]) == 1
    assert conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 3


# ---------------------------------------------------------------------------
# 6. get_price_history & get_price_changes
# ---------------------------------------------------------------------------


def test_get_price_history_ordering_and_tie_break(conn: sqlite3.Connection) -> None:
    ts_same = "2026-12-24T01:00:00Z"
    s1 = save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1, price=50.0, country="GB"),
        captured_at=ts_same,
    )
    s2 = save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1, price=49.0, country="GB"),
        captured_at=ts_same,
    )
    s0 = save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1, price=52.0, country="GB"),
        captured_at="2026-12-24T00:00:00Z",
    )

    history = get_price_history(conn, product_url=BOOK_URL_1, country="gb")
    assert [row["snapshot_id"] for row in history] == [s0, s1, s2]
    assert [row["price"] for row in history] == [52.0, 50.0, 49.0]


def test_get_price_changes_skips_null_tracks_countries_and_currencies(
    conn: sqlite3.Connection,
) -> None:
    # Book 1 GB: 55.00 -> 51.77 -> 49.77 -> None (compares 51.77 and 49.77)
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1, price=55.00, currency="GBP", country="GB"),
        captured_at="2026-12-24T00:00:00Z",
    )
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1, price=51.77, currency="GBP", country="GB"),
        captured_at="2026-12-24T01:00:00Z",
    )
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1, price=49.77, currency="GBP", country="GB"),
        captured_at="2026-12-24T02:00:00Z",
    )
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1, price=None, currency="GBP", country="GB"),
        captured_at="2026-12-24T03:00:00Z",
    )

    # Book 1 US: unchanged 45.17 -> 45.17
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1, price=45.17, currency="USD", country="US"),
        captured_at="2026-12-24T01:00:00Z",
    )
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_1, price=45.17, currency="USD", country="US"),
        captured_at="2026-12-24T02:00:00Z",
    )

    # Book 2 GB: previous_price=0 -> pct_change is None
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_2, title="Free Promo", price=0.0, currency="GBP", country="GB"),
        captured_at="2026-12-24T01:00:00Z",
    )
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_2, title="Free Promo", price=5.0, currency="GBP", country="GB"),
        captured_at="2026-12-24T02:00:00Z",
    )

    # Book 2 US: mismatched currencies (GBP -> USD) -> delta=None, pct_change=None
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_2, title="Free Promo", price=10.0, currency="GBP", country="US"),
        captured_at="2026-12-24T01:00:00Z",
    )
    save_product_snapshot(
        conn,
        _sample_cleaned_product(url=BOOK_URL_2, title="Free Promo", price=12.0, currency="USD", country="US"),
        captured_at="2026-12-24T02:00:00Z",
    )

    all_changes = get_price_changes(conn)
    assert len(all_changes) == 4
    by_key = {(row["source_url"], row["country"]): row for row in all_changes}

    b1_gb = by_key[(BOOK_URL_1, "GB")]
    assert b1_gb["previous_price"] == 51.77
    assert b1_gb["latest_price"] == 49.77
    assert b1_gb["delta"] == -2.0
    assert b1_gb["pct_change"] == -3.86

    b1_us = by_key[(BOOK_URL_1, "US")]
    assert b1_us["delta"] == 0.0
    assert b1_us["pct_change"] == 0.0

    b2_gb = by_key[(BOOK_URL_2, "GB")]
    assert b2_gb["delta"] == 5.0
    assert b2_gb["pct_change"] is None

    b2_us = by_key[(BOOK_URL_2, "US")]
    assert b2_us["previous_currency"] == "GBP"
    assert b2_us["latest_currency"] == "USD"
    assert b2_us["delta"] is None
    assert b2_us["pct_change"] is None

    changed = get_price_changes(conn, changed_only=True)
    assert [(row["source_url"], row["country"]) for row in changed] == [
        (BOOK_URL_2, "GB"),
        (BOOK_URL_1, "GB"),
    ]


# ---------------------------------------------------------------------------
# 7. CLI main()
# ---------------------------------------------------------------------------


def test_cli_init_two_ingests_changes_and_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "test.db"
    run1_file = tmp_path / "run1.json"

    run1_records = [
        _sample_cleaned_product(url=BOOK_URL_1, price=51.77),
        _sample_cleaned_product(url=BOOK_URL_2, title="Full Moon", price=45.17),
    ]
    run2_records = [
        _sample_cleaned_product(url=BOOK_URL_1, price=49.77),
        _sample_cleaned_product(url=BOOK_URL_2, title="Full Moon", price=45.17),
    ]
    # Write UTF-8 with BOM to verify utf-8-sig handling (Windows PowerShell 5.1).
    run1_file.write_text(json.dumps(run1_records), encoding="utf-8-sig")

    assert main(["init", "--db-path", str(db_file)]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["status"] == "initialized"
    assert "Initialized DB:" in err

    assert (
        main(
            [
                "ingest",
                "--db-path",
                str(db_file),
                "--input",
                str(run1_file),
                "--captured-at",
                "2026-12-24T00:00:00Z",
            ]
        )
        == 0
    )
    out, err = capsys.readouterr()
    assert json.loads(out)["saved_snapshots"] == 2
    assert "Run ID: 1" in err

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(run2_records)))
    assert (
        main(
            [
                "ingest",
                "--db-path",
                str(db_file),
                "--captured-at",
                "2026-12-24T01:00:00Z",
            ]
        )
        == 0
    )
    out, err = capsys.readouterr()
    assert json.loads(out)["saved_snapshots"] == 2
    assert "Run ID: 2" in err

    assert main(["changes", "--db-path", str(db_file)]) == 0
    out, err = capsys.readouterr()
    changes_all = json.loads(out)
    assert len(changes_all) == 2
    assert "Price change pairs: 2" in err

    assert main(["changes", "--db-path", str(db_file), "--changed-only"]) == 0
    out, err = capsys.readouterr()
    changes_only = json.loads(out)
    assert len(changes_only) == 1
    assert changes_only[0]["delta"] == -2.0
    assert changes_only[0]["pct_change"] == -3.86
    assert "Price change pairs: 1" in err

    assert main(["history", "--db-path", str(db_file), "--url", BOOK_URL_1]) == 0
    out, err = capsys.readouterr()
    history = json.loads(out)
    assert len(history) == 2
    assert [row["price"] for row in history] == [51.77, 49.77]
    assert "Snapshots found: 2" in err


def test_cli_skip_invalid_vs_default_rollback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "skip.db"
    mixed_file = tmp_path / "mixed.json"
    mixed_file.write_text(
        json.dumps(
            [
                _sample_cleaned_product(url=BOOK_URL_1, price=50.0),
                _sample_cleaned_product(url="", price=20.0),
            ]
        ),
        encoding="utf-8",
    )

    assert main(["ingest", "--db-path", str(db_file), "--input", str(mixed_file)]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "Traceback" not in err

    connection = get_connection(db_file)
    try:
        assert connection.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 0
    finally:
        connection.close()

    assert (
        main(
            [
                "ingest",
                "--db-path",
                str(db_file),
                "--input",
                str(mixed_file),
                "--skip-invalid",
            ]
        )
        == 0
    )
    out, _ = capsys.readouterr()
    summary = json.loads(out)
    assert summary["saved_snapshots"] == 1
    assert summary["skipped_invalid"] == 1


def test_cli_error_cases_exit_1_with_empty_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "errors.db"
    missing_db = tmp_path / "does_not_exist.db"
    bad_json = tmp_path / "bad.json"
    not_list = tmp_path / "dict.json"
    valid_list = tmp_path / "ok.json"

    bad_json.write_text("{broken", encoding="utf-8")
    not_list.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    valid_list.write_text(json.dumps([_sample_cleaned_product()]), encoding="utf-8")

    # Missing DB on read commands must NOT create the file.
    for cmd in ("changes", "history"):
        assert main([cmd, "--db-path", str(missing_db)]) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert "Traceback" not in err
        assert not missing_db.exists()

    # Missing input file, invalid JSON, non-list JSON, invalid --captured-at
    cases = [
        ["ingest", "--db-path", str(db_file), "--input", str(tmp_path / "nope.json")],
        ["ingest", "--db-path", str(db_file), "--input", str(bad_json)],
        ["ingest", "--db-path", str(db_file), "--input", str(not_list)],
        [
            "ingest",
            "--db-path",
            str(db_file),
            "--input",
            str(valid_list),
            "--captured-at",
            "bad-ts",
        ],
    ]
    for argv in cases:
        assert main(argv) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert "Traceback" not in err

    # Non-list via stdin
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    assert main(["ingest", "--db-path", str(db_file)]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "Traceback" not in err


# ---------------------------------------------------------------------------
# 8. End-to-end integration with cleaner.clean_products
# ---------------------------------------------------------------------------


def test_cleaner_to_database_integration(conn: sqlite3.Connection) -> None:
    raw_run1 = [
        {
            "title": "  It's Only the Himalayas  ",
            "price": "Â£51.77",
            "rating": "Two",
            "url": f"{BOOK_URL_1}#frag",
            "category": "Travel",
            "availability": "In stock",
        }
    ]
    raw_run2 = [
        {
            "title": "It's Only the Himalayas",
            "price": "£49.77",
            "rating": "Two",
            "url": BOOK_URL_1,
            "category": "Travel",
            "availability": "In stock",
        }
    ]

    cleaned_1 = clean_products(raw_run1, "GB")
    cleaned_2 = clean_products(raw_run2, "GB")

    save_products_batch(conn, cleaned_1, captured_at="2026-12-24T00:00:00Z")
    save_products_batch(conn, cleaned_2, captured_at="2026-12-24T01:00:00Z")

    changes = get_price_changes(conn, changed_only=True)
    assert len(changes) == 1
    assert changes[0]["source_url"] == BOOK_URL_1
    assert changes[0]["previous_price"] == 51.77
    assert changes[0]["latest_price"] == 49.77
    assert changes[0]["delta"] == -2.0
    assert changes[0]["pct_change"] == -3.86

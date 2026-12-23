"""SQLite database access layer and CLI for Not-Alone (Phase 4)."""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "not_alone.db"
SCHEMA_VERSION = 2


def _utc_now_iso() -> str:
    """Return the current UTC timestamp as an ISO-8601 string with microseconds."""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _validate_iso_timestamp(value: str | None) -> str:
    """Validate an ISO-8601 timestamp string or default to current UTC time."""
    if value is None:
        return _utc_now_iso()
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid ISO-8601 timestamp: {value!r}")
    stripped = value.strip()
    try:
        datetime.fromisoformat(stripped)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp: {value!r}") from exc
    return stripped


def _clean_optional_str(value: Any) -> str | None:
    """Strip a non-empty string or return ``None``."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _normalize_code(value: Any) -> str | None:
    """Strip and uppercase an optional country or currency code."""
    cleaned = _clean_optional_str(value)
    return cleaned.upper() if cleaned is not None else None


VALID_ROUTES: frozenset[str] = frozenset({"direct", "proxy"})


def _validate_route(value: Any) -> str | None:
    """Validate an optional snapshot route ('direct' or 'proxy')."""
    cleaned = _clean_optional_str(value)
    if cleaned is None:
        return None
    normalized = cleaned.lower()
    if normalized not in VALID_ROUTES:
        raise ValueError(
            f"Invalid route {value!r}; expected 'direct', 'proxy', or None"
        )
    return normalized


def _validate_price(value: Any) -> float | None:
    """Validate an optional non-negative finite price rounded to 2 decimals."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Invalid price value: {value!r}")
    price = float(value)
    if not math.isfinite(price) or price < 0:
        raise ValueError(f"Price must be a finite non-negative number: {value!r}")
    return round(price, 2)


def _validate_rating(value: Any) -> int | None:
    """Validate an optional integer rating in the inclusive range 1..5."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid rating value: {value!r}")
    if isinstance(value, int):
        if 1 <= value <= 5:
            return value
        raise ValueError(f"Rating must be between 1 and 5: {value!r}")
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            rating = int(value)
            if 1 <= rating <= 5:
                return rating
        raise ValueError(f"Rating must be an integer between 1 and 5: {value!r}")
    raise ValueError(f"Invalid rating value: {value!r}")


def _validate_sentiment_score(value: Any) -> float | None:
    """Convert a numeric sentiment score to float, rejecting bool and non-finite values."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid sentiment_score value: {value!r}")
    if isinstance(value, (int, float)):
        score = float(value)
        if not math.isfinite(score):
            raise ValueError(f"sentiment_score must be finite: {value!r}")
        return score
    return None


def _review_dedupe_key(
    reviewer: str | None,
    rating: int | None,
    text: str | None,
    reviewed_at: str | None,
) -> str:
    """Build a deterministic SHA-256 hex digest for review deduplication."""
    encoded = json.dumps(
        [reviewer, rating, text, reviewed_at],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open and return a configured SQLite connection.

    Keeps SQLite's default rollback journal mode (single-file DB without
    ``-wal``/``-shm`` sidecars), sets ``row_factory`` to :class:`sqlite3.Row`,
    and enables ``PRAGMA foreign_keys = ON`` for the connection.
    """
    db_str = str(db_path)
    is_uri = db_str.startswith("file:")
    if db_str != ":memory:" and not is_uri:
        expanded = Path(db_path).expanduser()
        expanded.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(expanded))
    else:
        conn = sqlite3.connect(db_str, uri=is_uri)

    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _rebuild_scrape_runs_for_partial(conn: sqlite3.Connection) -> None:
    """Rebuild ``scrape_runs`` so its CHECK constraint allows ``'partial'``.

    SQLite cannot alter a CHECK constraint in place, and ``DROP TABLE`` with
    ``foreign_keys = ON`` would trigger ``ON DELETE SET NULL`` on
    ``price_snapshots.run_id``. Disable foreign keys outside the transaction,
    rebuild inside an explicit transaction, re-enable foreign keys, and verify
    integrity with ``PRAGMA foreign_key_check``.
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'scrape_runs'"
    ).fetchone()
    if row is None or row["sql"] is None:
        return
    if "'partial'" in str(row["sql"]).lower():
        return

    if conn.in_transaction:
        conn.commit()

    old_seq: int | None = None
    seq_table = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
    ).fetchone()
    if seq_table is not None:
        seq_row = conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'scrape_runs'"
        ).fetchone()
        if seq_row is not None and seq_row["seq"] is not None:
            old_seq = int(seq_row["seq"])

    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            conn.execute(
                """
                CREATE TABLE scrape_runs_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    target_country TEXT,
                    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'partial', 'failed')),
                    notes TEXT
                )
                """
            )
            conn.execute(
                """
                INSERT INTO scrape_runs_new (
                    id, started_at, finished_at, target_country, status, notes
                )
                SELECT id, started_at, finished_at, target_country, status, notes
                FROM scrape_runs
                """
            )
            conn.execute("DROP TABLE scrape_runs;")
            conn.execute("ALTER TABLE scrape_runs_new RENAME TO scrape_runs;")
            if old_seq is not None:
                cur_seq_row = conn.execute(
                    "SELECT seq FROM sqlite_sequence WHERE name = 'scrape_runs'"
                ).fetchone()
                cur_seq = (
                    int(cur_seq_row["seq"])
                    if cur_seq_row is not None and cur_seq_row["seq"] is not None
                    else 0
                )
                if old_seq > cur_seq:
                    if cur_seq_row is not None:
                        conn.execute(
                            "UPDATE sqlite_sequence SET seq = ? WHERE name = 'scrape_runs'",
                            (old_seq,),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO sqlite_sequence (name, seq) VALUES ('scrape_runs', ?)",
                            (old_seq,),
                        )
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")

    fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
    if fk_violations:
        raise sqlite3.IntegrityError(
            f"Foreign key check failed after migrating scrape_runs: {fk_violations!r}"
        )


def migrate_db(conn: sqlite3.Connection) -> int:
    """Apply pending schema migrations tracked via ``PRAGMA user_version``."""
    current_version = int(conn.execute("PRAGMA user_version;").fetchone()[0])

    if current_version < 1:
        snapshot_cols = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(price_snapshots)").fetchall()
        }
        if snapshot_cols and "route" not in snapshot_cols:
            conn.execute(
                "ALTER TABLE price_snapshots "
                "ADD COLUMN route TEXT CHECK (route IS NULL OR route IN ('direct', 'proxy'))"
            )
        conn.execute("PRAGMA user_version = 1;")
        conn.commit()
        current_version = 1

    if current_version < 2:
        _rebuild_scrape_runs_for_partial(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
        conn.commit()
        current_version = SCHEMA_VERSION

    conn.execute("PRAGMA foreign_keys = ON;")
    return current_version


def init_db(
    conn: sqlite3.Connection,
    schema_path: str | Path = DEFAULT_SCHEMA_PATH,
) -> None:
    """Initialize database tables, indexes, and versioned migrations idempotently.

    Note: ``sqlite3.Connection.executescript()`` commits any open transaction
    before executing the SQL script. ``PRAGMA foreign_keys = ON`` is ensured
    after the script and migrations finish.
    """
    sql = Path(schema_path).read_text(encoding="utf-8")
    conn.executescript(sql)
    migrate_db(conn)
    conn.execute("PRAGMA foreign_keys = ON;")


def start_scrape_run(
    conn: sqlite3.Connection,
    target_country: str | None = None,
    *,
    status: str = "running",
    notes: str | None = None,
    started_at: str | None = None,
    commit: bool = True,
) -> int:
    """Insert a new row into ``scrape_runs`` and return its ID."""
    ts = _validate_iso_timestamp(started_at)
    norm_country = _normalize_code(target_country)
    clean_notes = _clean_optional_str(notes)
    cursor = conn.execute(
        """
        INSERT INTO scrape_runs (started_at, target_country, status, notes)
        VALUES (?, ?, ?, ?)
        """,
        (ts, norm_country, status, clean_notes),
    )
    if commit:
        conn.commit()
    if cursor.lastrowid is None:
        raise sqlite3.OperationalError("Failed to retrieve scrape_runs row ID.")
    return int(cursor.lastrowid)


def finish_scrape_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    status: str = "completed",
    notes: str | None = None,
    finished_at: str | None = None,
    commit: bool = True,
) -> None:
    """Mark an existing ``scrape_runs`` row with completion status and timestamp."""
    ts = _validate_iso_timestamp(finished_at)
    clean_notes = _clean_optional_str(notes)
    cursor = conn.execute(
        """
        UPDATE scrape_runs
        SET finished_at = ?,
            status = ?,
            notes = COALESCE(?, notes)
        WHERE id = ?
        """,
        (ts, status, clean_notes, run_id),
    )
    if cursor.rowcount == 0:
        raise ValueError(f"Unknown scrape run id: {run_id}")
    if commit:
        conn.commit()


def save_product_snapshot(
    conn: sqlite3.Connection,
    product: Mapping[str, Any],
    *,
    run_id: int | None = None,
    captured_at: str | None = None,
    route: str | None = None,
    commit: bool = True,
) -> int:
    """Upsert product metadata and append a new timestamped ``price_snapshots`` row.

    Accepts either the Phase 3 key ``"url"`` or the schema key ``"source_url"``.
    Existing ``products.created_at`` is preserved, and non-null metadata fields
    are never overwritten with ``NULL``.
    """
    if not isinstance(product, Mapping):
        raise ValueError("product record must be a mapping")

    raw_url = (
        product.get("source_url")
        if product.get("source_url") is not None
        else product.get("url")
    )
    source_url = _clean_optional_str(raw_url)
    if source_url is None:
        raise ValueError("product record requires a non-empty 'url' or 'source_url'")

    title = _clean_optional_str(product.get("title"))
    category = _clean_optional_str(product.get("category"))
    availability = _clean_optional_str(product.get("availability"))

    country = _normalize_code(product.get("country"))
    resolved_route = _validate_route(route if route is not None else product.get("route"))
    price = _validate_price(product.get("price"))
    currency = _normalize_code(product.get("currency")) if price is not None else None
    rating = _validate_rating(product.get("rating"))
    ts = _validate_iso_timestamp(captured_at)

    conn.execute(
        """
        INSERT INTO products (source_url, title, category, availability, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(source_url) DO UPDATE SET
            title = COALESCE(excluded.title, products.title),
            category = COALESCE(excluded.category, products.category),
            availability = COALESCE(excluded.availability, products.availability)
        """,
        (source_url, title, category, availability, ts),
    )
    product_row = conn.execute(
        "SELECT id FROM products WHERE source_url = ?",
        (source_url,),
    ).fetchone()
    if product_row is None:
        raise sqlite3.OperationalError(f"Failed to locate product for {source_url!r}")
    product_id = int(product_row["id"])

    snapshot_cursor = conn.execute(
        """
        INSERT INTO price_snapshots (
            product_id, run_id, country, route, price, currency, rating, captured_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (product_id, run_id, country, resolved_route, price, currency, rating, ts),
    )
    if commit:
        conn.commit()
    if snapshot_cursor.lastrowid is None:
        raise sqlite3.OperationalError("Failed to retrieve price_snapshots row ID.")
    return int(snapshot_cursor.lastrowid)


def save_products_batch(
    conn: sqlite3.Connection,
    products: Iterable[Any],
    *,
    target_country: str | None = None,
    notes: str | None = None,
    captured_at: str | None = None,
    skip_invalid: bool = False,
) -> dict[str, Any]:
    """Ingest a batch of product records atomically inside a tracked scrape run."""
    ts = _validate_iso_timestamp(captured_at)
    items = list(products)

    explicit_country = _normalize_code(target_country)
    if explicit_country is not None:
        run_country: str | None = explicit_country
    else:
        item_countries = {
            code
            for item in items
            if isinstance(item, Mapping)
            and (code := _normalize_code(item.get("country"))) is not None
        }
        run_country = next(iter(item_countries)) if len(item_countries) == 1 else None

    run_id = start_scrape_run(
        conn,
        target_country=run_country,
        status="running",
        notes=notes,
        started_at=ts,
        commit=True,
    )

    saved_count = 0
    skipped_invalid = 0
    savepoint_active = False

    try:
        conn.execute("SAVEPOINT batch_ingest")
        savepoint_active = True

        for item in items:
            if not isinstance(item, Mapping):
                if skip_invalid:
                    skipped_invalid += 1
                    continue
                raise ValueError("product record must be a mapping")

            if (
                explicit_country is not None
                and _normalize_code(item.get("country")) is None
            ):
                item_to_save: Mapping[str, Any] = {**item, "country": explicit_country}
            else:
                item_to_save = item

            try:
                save_product_snapshot(
                    conn,
                    item_to_save,
                    run_id=run_id,
                    captured_at=ts,
                    commit=False,
                )
            except ValueError:
                if skip_invalid:
                    skipped_invalid += 1
                    continue
                raise
            saved_count += 1

        conn.execute("RELEASE SAVEPOINT batch_ingest")
        savepoint_active = False

        clean_notes = _clean_optional_str(notes)
        batch_note = (
            clean_notes
            if clean_notes is not None
            else f"saved={saved_count}, skipped_invalid={skipped_invalid}"
        )
        finish_scrape_run(
            conn,
            run_id,
            status="completed",
            notes=batch_note,
            finished_at=_utc_now_iso(),
            commit=False,
        )
        conn.commit()
    except Exception as exc:
        if savepoint_active:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT batch_ingest")
                conn.execute("RELEASE SAVEPOINT batch_ingest")
            except sqlite3.Error:
                conn.rollback()
        finish_scrape_run(
            conn,
            run_id,
            status="failed",
            notes=str(exc) or exc.__class__.__name__,
            finished_at=_utc_now_iso(),
            commit=True,
        )
        raise

    return {
        "run_id": run_id,
        "target_country": run_country,
        "input_records": len(items),
        "saved_snapshots": saved_count,
        "skipped_invalid": skipped_invalid,
        "captured_at": ts,
    }


def save_reviews(
    conn: sqlite3.Connection,
    product_id: int,
    reviews: Iterable[Mapping[str, Any]],
    *,
    commit: bool = True,
) -> int:
    """Deduplicate and insert review rows linked to ``product_id``.

    Uses a deterministic SHA-256 ``dedupe_key`` so duplicate reviews are ignored
    even when nullable columns are ``NULL``. Foreign key enforcement still raises
    :class:`sqlite3.IntegrityError` when ``product_id`` does not exist.
    """
    inserted = 0
    for review in reviews:
        if not isinstance(review, Mapping):
            raise ValueError("review record must be a mapping")
        reviewer = _clean_optional_str(review.get("reviewer"))
        rating = _validate_rating(review.get("rating"))
        text = _clean_optional_str(review.get("text"))
        reviewed_at = _clean_optional_str(review.get("reviewed_at"))
        sentiment_label = _clean_optional_str(review.get("sentiment_label"))
        sentiment_score = _validate_sentiment_score(review.get("sentiment_score"))
        dedupe_key = _review_dedupe_key(reviewer, rating, text, reviewed_at)

        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO reviews (
                product_id, reviewer, rating, text, reviewed_at,
                sentiment_label, sentiment_score, dedupe_key
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                product_id,
                reviewer,
                rating,
                text,
                reviewed_at,
                sentiment_label,
                sentiment_score,
                dedupe_key,
            ),
        )
        if cursor.rowcount == 1:
            inserted += 1

    if commit:
        conn.commit()
    return inserted


def get_price_history(
    conn: sqlite3.Connection,
    *,
    product_url: str | None = None,
    country: str | None = None,
) -> list[sqlite3.Row]:
    """Return historical price snapshots ordered by ``captured_at ASC, id ASC``."""
    clauses: list[str] = []
    params: list[Any] = []

    clean_url = _clean_optional_str(product_url)
    if clean_url is not None:
        clauses.append("p.source_url = ?")
        params.append(clean_url)

    norm_country = _normalize_code(country)
    if norm_country is not None:
        clauses.append("ps.country = ?")
        params.append(norm_country)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = f"""
        SELECT
            ps.id AS snapshot_id,
            ps.product_id,
            ps.run_id,
            p.source_url,
            p.title,
            p.category,
            p.availability,
            ps.country,
            ps.route,
            ps.price,
            ps.currency,
            ps.rating,
            ps.captured_at
        FROM price_snapshots ps
        JOIN products p ON p.id = ps.product_id
        {where_sql}
        ORDER BY ps.captured_at ASC, ps.id ASC
    """
    return list(conn.execute(query, params).fetchall())


def get_price_changes(
    conn: sqlite3.Connection,
    *,
    country: str | None = None,
    changed_only: bool = False,
) -> list[dict[str, Any]]:
    """Compare the two latest non-null price snapshots per ``(product, country)``."""
    norm_country = _normalize_code(country)
    params: list[Any] = []
    country_filter = ""
    if norm_country is not None:
        country_filter = "AND ps.country = ?"
        params.append(norm_country)

    query = f"""
        WITH ranked AS (
            SELECT
                ps.product_id,
                ps.country,
                ps.price,
                ps.currency,
                ps.captured_at,
                ROW_NUMBER() OVER (
                    PARTITION BY ps.product_id, COALESCE(ps.country, '')
                    ORDER BY ps.captured_at DESC, ps.id DESC
                ) AS rn
            FROM price_snapshots ps
            WHERE ps.price IS NOT NULL
            {country_filter}
        )
        SELECT
            p.source_url,
            p.title,
            latest.country,
            prev.price AS previous_price,
            prev.currency AS previous_currency,
            prev.captured_at AS previous_captured_at,
            latest.price AS latest_price,
            latest.currency AS latest_currency,
            latest.captured_at AS latest_captured_at
        FROM ranked latest
        JOIN ranked prev
            ON prev.product_id = latest.product_id
           AND COALESCE(prev.country, '') = COALESCE(latest.country, '')
           AND latest.rn = 1
           AND prev.rn = 2
        JOIN products p ON p.id = latest.product_id
        ORDER BY p.source_url ASC, COALESCE(latest.country, '') ASC
    """
    rows = conn.execute(query, params).fetchall()
    results: list[dict[str, Any]] = []

    for row in rows:
        prev_price = float(row["previous_price"])
        latest_price = float(row["latest_price"])
        prev_currency = row["previous_currency"]
        latest_currency = row["latest_currency"]

        if prev_currency == latest_currency:
            delta: float | None = round(latest_price - prev_price, 2)
            pct_change: float | None = (
                round((delta / prev_price) * 100.0, 2) if prev_price > 0 else None
            )
        else:
            delta = None
            pct_change = None

        if changed_only and not (delta is not None and delta != 0.0):
            continue

        results.append(
            {
                "source_url": row["source_url"],
                "title": row["title"],
                "country": row["country"],
                "previous_price": prev_price,
                "previous_currency": prev_currency,
                "previous_captured_at": row["previous_captured_at"],
                "latest_price": latest_price,
                "latest_currency": latest_currency,
                "latest_captured_at": row["latest_captured_at"],
                "delta": delta,
                "pct_change": pct_change,
            }
        )

    return results


def _db_file_missing(db_path: str) -> bool:
    """Return True when ``db_path`` names a local filesystem DB that does not exist."""
    if db_path == ":memory:" or db_path.startswith("file:"):
        return False
    return not Path(db_path).expanduser().is_file()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for initializing, ingesting, and querying SQLite history."""
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    default_db_path = os.getenv("DB_PATH") or str(DEFAULT_DB_PATH)

    parser = argparse.ArgumentParser(
        description="Manage Not-Alone SQLite schema, ingestion runs, and price history."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser(
        "init",
        help="Create database tables and indexes idempotently.",
    )
    init_parser.add_argument(
        "--db-path",
        default=default_db_path,
        help="SQLite database path (default: DB_PATH env var or data/not_alone.db).",
    )

    ingest_parser = subparsers.add_parser(
        "ingest",
        help="Ingest a JSON list of cleaned product records as a new scrape run.",
    )
    ingest_parser.add_argument(
        "--db-path",
        default=default_db_path,
        help="SQLite database path (default: DB_PATH env var or data/not_alone.db).",
    )
    ingest_parser.add_argument(
        "--input",
        "-i",
        help="Path to a UTF-8 JSON file containing cleaned product records (default: stdin).",
    )
    ingest_parser.add_argument(
        "--country",
        "-c",
        help="Target country code for the run (used as fallback when a record lacks country).",
    )
    ingest_parser.add_argument(
        "--captured-at",
        help="Explicit ISO-8601 capture timestamp for the batch (default: current UTC time).",
    )
    ingest_parser.add_argument(
        "--notes",
        help="Optional notes recorded on the scrape_runs row.",
    )
    ingest_parser.add_argument(
        "--skip-invalid",
        action="store_true",
        help="Skip invalid records instead of rolling back the entire batch.",
    )

    changes_parser = subparsers.add_parser(
        "changes",
        help="Compare the two latest non-null prices per product and country.",
    )
    changes_parser.add_argument(
        "--db-path",
        default=default_db_path,
        help="SQLite database path (default: DB_PATH env var or data/not_alone.db).",
    )
    changes_parser.add_argument(
        "--country",
        "-c",
        help="Filter snapshots to a specific country code.",
    )
    changes_parser.add_argument(
        "--changed-only",
        action="store_true",
        help="Include only pairs whose price changed in the same currency.",
    )

    history_parser = subparsers.add_parser(
        "history",
        help="Print chronological price snapshots as JSON.",
    )
    history_parser.add_argument(
        "--db-path",
        default=default_db_path,
        help="SQLite database path (default: DB_PATH env var or data/not_alone.db).",
    )
    history_parser.add_argument(
        "--url",
        help="Filter snapshots to a specific product URL.",
    )
    history_parser.add_argument(
        "--country",
        "-c",
        help="Filter snapshots to a specific country code.",
    )

    args = parser.parse_args(argv)
    conn: sqlite3.Connection | None = None

    try:
        if args.command == "init":
            conn = get_connection(args.db_path)
            init_db(conn)
            print(f"Initialized DB: {args.db_path}", file=sys.stderr)
            print(
                json.dumps(
                    {"db_path": str(args.db_path), "status": "initialized"},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if args.command == "ingest":
            if args.input is not None:
                raw_text = Path(args.input).read_text(encoding="utf-8-sig")
            else:
                raw_text = sys.stdin.read()
            payload = json.loads(raw_text)
            if not isinstance(payload, list):
                raise ValueError("Input JSON must be a top-level list of records.")

            conn = get_connection(args.db_path)
            init_db(conn)
            summary = save_products_batch(
                conn,
                payload,
                target_country=args.country,
                notes=args.notes,
                captured_at=args.captured_at,
                skip_invalid=args.skip_invalid,
            )
            print(
                f"Run ID: {summary['run_id']} | "
                f"Input records: {summary['input_records']} | "
                f"Saved snapshots: {summary['saved_snapshots']} | "
                f"Skipped invalid: {summary['skipped_invalid']}",
                file=sys.stderr,
            )
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0

        if args.command == "changes":
            if _db_file_missing(args.db_path):
                print(f"Database file not found: {args.db_path}", file=sys.stderr)
                return 1
            conn = get_connection(args.db_path)
            changes = get_price_changes(
                conn,
                country=args.country,
                changed_only=args.changed_only,
            )
            print(f"Price change pairs: {len(changes)}", file=sys.stderr)
            print(json.dumps(changes, ensure_ascii=False, indent=2))
            return 0

        if args.command == "history":
            if _db_file_missing(args.db_path):
                print(f"Database file not found: {args.db_path}", file=sys.stderr)
                return 1
            conn = get_connection(args.db_path)
            rows = get_price_history(
                conn,
                product_url=args.url,
                country=args.country,
            )
            records = [dict(row) for row in rows]
            print(f"Snapshots found: {len(records)}", file=sys.stderr)
            print(json.dumps(records, ensure_ascii=False, indent=2))
            return 0

        print(f"Unsupported command: {args.command}", file=sys.stderr)
        return 1
    except (OSError, json.JSONDecodeError, ValueError, sqlite3.Error) as exc:
        print(f"Database command failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    raise SystemExit(main())

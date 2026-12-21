"""SQLite database access layer for Not-Alone."""

from __future__ import annotations

import sqlite3
from typing import Any


def get_connection(db_path: str) -> sqlite3.Connection:
    """Open and return a configured SQLite connection.

    Args:
        db_path: Path to the SQLite database file (created if it does not exist).

    Returns:
        An active :class:`sqlite3.Connection` instance.
    """
    # TODO: Ensure the parent directory exists before connecting.
    # TODO: Connect with sqlite3.connect(db_path), enable foreign keys, and set row_factory.
    raise NotImplementedError("TODO: Implement get_connection")


def init_db(conn: sqlite3.Connection, schema_path: str = "src/db/schema.sql") -> None:
    """Initialize database tables by executing the SQL schema file.

    Args:
        conn: Active SQLite connection.
        schema_path: Filesystem path to ``schema.sql``.
    """
    # TODO: Read SQL statements from ``schema_path`` and run conn.executescript(...).
    # TODO: Commit the transaction.
    raise NotImplementedError("TODO: Implement init_db")


def save_product_snapshot(conn: sqlite3.Connection, product: dict[str, Any]) -> int:
    """Insert or update a product record and append a timestamped price snapshot.

    Args:
        conn: Active SQLite connection.
        product: Cleaned product dictionary.

    Returns:
        Database row ID for the stored price snapshot.
    """
    # TODO: Upsert product metadata into the products table.
    # TODO: Insert a new row into the price_snapshots table and return its lastrowid.
    raise NotImplementedError("TODO: Implement save_product_snapshot")


def save_reviews(conn: sqlite3.Connection, product_id: int, reviews: list[dict[str, Any]]) -> int:
    """Store cleaned review records linked to a product.

    Args:
        conn: Active SQLite connection.
        product_id: Foreign key referencing the parent product row.
        reviews: List of cleaned review dictionaries.

    Returns:
        Number of newly inserted review rows.
    """
    # TODO: Deduplicate and insert review rows into the reviews table.
    # TODO: Commit changes and return the count of inserted rows.
    raise NotImplementedError("TODO: Implement save_reviews")

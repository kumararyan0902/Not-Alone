-- Not-Alone SQLite schema (Phase 4)
-- Idempotent DDL covering scrape batch tracking, product identity,
-- append-only price history, and deduplicated customer reviews.
--
-- Connections must enable `PRAGMA foreign_keys = ON;` so foreign keys and
-- ON DELETE actions are enforced by SQLite.

-- 1. scrape_runs: tracks each ingestion / scrape batch (PK: id).
CREATE TABLE IF NOT EXISTS scrape_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    target_country TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'partial', 'failed')),
    notes TEXT
);

-- 2. products: stable product identity upserted on UNIQUE source_url (PK: id).
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_url TEXT NOT NULL UNIQUE,
    title TEXT,
    category TEXT,
    availability TEXT,
    created_at TEXT NOT NULL
);

-- 3. price_snapshots: append-only historical observations (never overwritten).
-- Each scrape inserts a new timestamped row linked to products (CASCADE on
-- product delete) and scrape_runs (SET NULL if a run record is deleted).
CREATE TABLE IF NOT EXISTS price_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    run_id INTEGER,
    country TEXT,
    route TEXT CHECK (route IS NULL OR route IN ('direct', 'proxy')),
    price REAL CHECK (price IS NULL OR price >= 0),
    currency TEXT,
    rating INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
    captured_at TEXT NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
    FOREIGN KEY (run_id) REFERENCES scrape_runs(id) ON DELETE SET NULL
);

-- 4. reviews: deduplicated customer reviews (ready for synthetic/future review sources).
-- Adds dedupe_key alongside the 8 documented review columns: it stores a
-- deterministic SHA-256 hex digest of normalized (reviewer, rating, text, reviewed_at)
-- so UNIQUE (product_id, dedupe_key) deduplicates reliably even when nullable
-- fields are NULL (SQLite treats NULL != NULL inside UNIQUE constraints).
-- Deleting a product cascades to its reviews.
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    reviewer TEXT,
    rating INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
    text TEXT,
    reviewed_at TEXT,
    sentiment_label TEXT,
    sentiment_score REAL,
    dedupe_key TEXT NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
    UNIQUE (product_id, dedupe_key)
);

-- Indexes for category filtering, price history, country comparison, run tracking, and reviews.
CREATE INDEX IF NOT EXISTS idx_products_category
    ON products (category);
CREATE INDEX IF NOT EXISTS idx_price_snapshots_product_time
    ON price_snapshots (product_id, captured_at);
CREATE INDEX IF NOT EXISTS idx_price_snapshots_country_time
    ON price_snapshots (country, captured_at);
CREATE INDEX IF NOT EXISTS idx_price_snapshots_run_id
    ON price_snapshots (run_id);
CREATE INDEX IF NOT EXISTS idx_reviews_product_id
    ON reviews (product_id);

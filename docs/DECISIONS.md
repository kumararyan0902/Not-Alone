# Architecture & Engineering Decisions

Plain-language record of major choices made for Not-Alone (Stage 0 Foundation), why each option was chosen, and which alternatives were rejected.

## 1. Modular Monolith
- **Choice:** One repository with strict package boundaries (`app/core`, `app/db`, `app/workers`, `app/services`, `app/api`, `app/main`) and a separate `web/` status frontend.
- **Why:** Single-user V1 needs fast iteration and simple operations. Shared ORM models and settings let the API and Celery worker stay consistent while preserving clear seams if a module later needs to scale independently.
- **Rejected:** Microservices (high deployment and debugging overhead with no scaling need yet).

## 2. Clean Rebuild Branch + Archival Tag
- **Choice:** Preserve the legacy price-tracker on annotated git tag `legacy-price-tracker` and start the B2B SaaS competitive intelligence rebuild on branch `rebuild`.
- **Why:** Keeps 100% of old code and history recoverable without carrying broken legacy imports (`books.toscrape.com` parsers, Streamlit UI, SQLite scripts) into the new CI pipeline.
- **Rejected:** Modifying the price tracker in place or deleting history.

## 3. PostgreSQL 17 (Supabase) + Sync SQLAlchemy 2.x with `psycopg` 3
- **Choice:** Use Supabase PostgreSQL 17 via the **Session pooler (port `5432`)** for both the runtime app and Alembic, using synchronous SQLAlchemy 2.x with `psycopg` (v3).
- **Why:** Celery workers are synchronous; one sync engine/session stack avoids juggling two DB layers or event loops. Port `5432` (session pooler) supports prepared statements and Alembic DDL reliably, unlike transaction pooler port `6543`. Keeping `DATABASE_URL` and `DIRECT_DATABASE_URL` separate preserves flexibility if the app later switches runtime traffic to a transaction pooler.
- **Rejected:** SQLite (lacks concurrent worker writes and production parity), `asyncpg` (extra complexity with sync Celery workers), Supabase transaction pooler port `6543` for Alembic.

## 4. Row-Level Security (RLS) on Every Table
- **Choice:** Every Alembic migration enables PostgreSQL RLS (`ALTER TABLE ... ENABLE ROW LEVEL SECURITY;`) with no permissive public policies.
- **Why:** Supabase exposes `public` schema tables through PostgREST. Enabling RLS blocks unintended anon/authenticated API access while the backend database owner role bypasses RLS.
- **Rejected:** Leaving `public` tables open without RLS.

## 5. Safe Test Isolation (Destructive Tests Only in CI)
- **Choice:** Never run table drops, resets, or `alembic downgrade` against Supabase. Destructive migration tests require both `ALLOW_DESTRUCTIVE_DB_TESTS=true` and a `TEST_DATABASE_URL` that differs from `DATABASE_URL`/`DIRECT_DATABASE_URL` and is not a Supabase host. They run only in GitHub Actions against a temporary `postgres:17` container. `alembic/env.py` also blocks `downgrade` on Supabase hosts.
- **Why:** Eliminates accidental data loss on the single shared Supabase project.
- **Rejected:** Running destructive migration round-trips locally against Supabase.

## 6. Celery + Redis on Windows (WSL Ubuntu Redis + `--pool=solo`)
- **Choice:** Keep development on Windows using native Windows Python/Node/Git, run Redis in WSL 2 Ubuntu (reachable at `127.0.0.1:6379`), and run the local Celery worker with `--pool=solo`. Use Linux `prefork` workers in GitHub Actions CI. Separate Redis logical DBs isolate dev (`/0`, `/1`) from test runs (`/2`, `/3`).
- **Why:** Celery does not officially support POSIX `fork()` pools on Windows, and Redis has no official native Windows release. Running Redis in WSL avoids Docker Desktop overhead while still proving real broker/worker execution locally and native Linux `prefork` behavior in CI.
- **Rejected:** `CELERY_TASK_ALWAYS_EAGER=true` (hides broker/serialization bugs), moving the whole workspace to WSL prematurely, installing Docker Desktop right now.

## 7. JSON-Only Celery Serialization & Secret Redaction
- **Choice:** Restrict Celery to JSON payloads (`task_serializer="json"`, `accept_content=["json"]`), use `SecretStr` in `pydantic-settings`, and scrub URL credentials/tokens in logs, task failure records, and health responses.
- **Why:** JSON avoids unsafe pickle deserialization. Redaction prevents passwords or tokens from leaking into logs, browser responses, or database error columns.
- **Rejected:** Default/pickle serialization, plain `str` config fields printed in tracebacks.

## 8. Open `/api/v1/health`, Optionally Protected `/api/v1/ops/*`, No Token in `VITE_*`
- **Choice:** `GET /api/v1/health` stays open and exposes only component status, latency, and migration head status (never DSNs or tokens). `/api/v1/ops/*` enforces `API_ACCESS_TOKEN` whenever configured (and startup fails closed in `APP_ENV=production` if blank). The minimal React dashboard accepts an optional ops token in React memory only.
- **Why:** Liveness probes need an unauthenticated status check, while mutating/operational endpoints require protection when deployed. Any `VITE_*` variable is compiled directly into browser JavaScript and is therefore public.
- **Rejected:** Putting `API_ACCESS_TOKEN` in `VITE_*` variables or `localStorage`, returning raw exception messages or DSNs from `/api/v1/health`.

## 9. Minimal Stage 0 Schema (`worker_pings` only)
- **Choice:** Create only one operational table (`worker_pings`) in Stage 0 rather than pre-creating competitor/source/snapshot tables.
- **Why:** Each stage adds and migrates the schema it actually uses and tests. `worker_pings` validates PostgreSQL types (`UUID`, `TIMESTAMPTZ`, `CHECK` constraints, partial unique index), RLS, Alembic migrations, and real end-to-end API → Redis → Celery → DB execution.
- **Rejected:** Speculative upfront tables before Stage 1–3 requirements and adapters are built.

## 10. Public Repository Hygiene
- **Choice:** Ignore `.env`, `.env.*` (except `.env.example`), local DBs, logs, `node_modules/`, `web/dist/`, and specific scratch/snapshot folders (`data/snapshots/`, `data/raw/`, `data/exports/`, `data/scratch/`, `scratch/`). Do **not** ignore `*.html` globally so synthetic HTML test fixtures can be tracked safely later.
- **Why:** The GitHub repository is public; ignoring only specific snapshot folders prevents scraped commercial pages from leaking without blocking legitimate synthetic fixtures.
- **Rejected:** Broad `*.html` ignore rule, committing personal notes or planning docs without approval.

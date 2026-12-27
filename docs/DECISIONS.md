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

---

## Older History & Lessons to Reuse (22–26 Dec 2026)

These entries cover why the earlier price tracker was dropped and only the scraping lessons worth reusing in Not-Alone. Entries 1–10 above remain untouched. All 14 past chats were reviewed (see progress table below).

### L1. Why We Changed Direction (Dropped Price Tracker)
- **What we did:** Archived the old price tracker (Phases 0–9, `books.toscrape.com`, SQLite, Streamlit) on `main` with tag `legacy-price-tracker` (`e1d9718`), deleted those 39 files on `rebuild` (`ca22d07`), and started the B2B SaaS platform.
- **Why:** Restart as a B2B SaaS platform without carrying over old demo code. *(Discussed at the time.)*
- **Other option:** Edit in place or delete history. *(Added later by AI.)*
- **What broke:** Nothing.
- **Lesson:** Tag old code before clearing a branch.
- **Details:** 22–26 Dec 2026 | Chat: `1b09c6af` | Active | Verified by AI (chat `1b09c6af`, `git tag`, `git diff`) | Files: `main`, `legacy-price-tracker`, `rebuild`.

### L2. Lesson to Reuse — Respect `robots.txt`
- **What we did:** Legacy `fetcher/fetcher.py` checked `robots.txt` (a file listing where bots may visit), cached results, and stopped safely when unclear.
- **Why:** Only scrape sites that allow it and respect `robots.txt`. *(Discussed at the time.)*
- **Other option:** Unknown.
- **What broke:** Nothing.
- **Lesson:** Allow on `404`/`410`, deny on `401`/`403`, and stop if the check fails.
- **Details:** 24 Dec 2026 | Chat: `85f507cd` | Lesson only (planned Stages 2–3) | Verified by AI (chat `85f507cd`, `git show legacy-price-tracker:fetcher/fetcher.py`) | Files: legacy `fetcher/fetcher.py`.

### L3. Lesson to Reuse — Rate Limiting Per Site
- **What we did:** Legacy `fetcher/fetcher.py` kept a thread-safe clock per website origin (e.g. `https://example.com`) so requests waited between calls.
- **Why:** Respect rate limits and avoid overloading a site. *(Discussed at the time.)*
- **Other option:** Unknown.
- **What broke:** Nothing (for the retry-sleep timer bug, see L11).
- **Lesson:** Space requests per site origin and guard that clock with a lock.
- **Details:** 24 Dec 2026 | Chat: `85f507cd` | Lesson only (planned Stages 2–3) | Verified by AI (chat `85f507cd`, `git show legacy-price-tracker:fetcher/fetcher.py`) | Files: legacy `fetcher/fetcher.py`.

### L4. Lesson to Reuse — Smart Retries Only
- **What we did:** Legacy `fetcher/fetcher.py` retried only temporary errors (`429` "slow down", `500`/`502`/`503`/`504`) and stopped on bad URLs or `403`.
- **Why:** `429`/server hiccups may pass on retry, while `403` means access is refused. *(Discussed at the time.)*
- **Other option:** Unknown.
- **What broke:** Nothing.
- **Lesson:** Retry only temporary errors, never bad URLs or `403` blocks.
- **Details:** 24 Dec 2026 | Chat: `85f507cd` | Lesson only (planned Stages 2–3) | Verified by AI (chat `85f507cd`, `git show legacy-price-tracker:fetcher/fetcher.py`) | Files: legacy `fetcher/fetcher.py`.

### L5. Carried Forward — Secrets Out of Logs and `.env`
- **What we did:** Kept `python-dotenv`, `data/.gitkeep`, and `logs/.gitkeep`, and rebuilt URL masking and `SecretStr` in `app/core/`.
- **Why:** Passwords inside URLs (`user:pass@host`) leak into error logs. *(Discussed at the time.)*
- **Other option:** Log raw URLs or hardcode config. *(Added later by AI.)*
- **What broke:** Nothing.
- **Lesson:** Keep secrets in `.env` and scrub URL passwords before logging.
- **Details:** 22–26 Dec 2026 | Chats: `0de82e62`, `85f507cd`, `1b09c6af` | Active | Verified by AI (read code; 0 leaks in 174 git blobs, leftovers, and 14 chats) | Files: `app/core/config.py`, `app/core/logging.py`.

### L6. Flat Package Layout (No `src/` Split)
- **What we did:** Removed the `src/` wrapper (`c9b24d2`) so packages sit at repo root, a pattern kept in `rebuild` (`app/`, `alembic/`, `tests/`).
- **Why:** Chat 1 created `src/fetcher/` while Chat 2 used top-level `fetcher/`, splitting files across two places. *(Discussed at the time.)*
- **Other option:** Move everything inside `src/`. *(Unknown.)*
- **What broke:** Two `fetcher/` folders existed briefly until cleanup merged them.
- **Lesson:** Pick one folder layout on day one and keep all imports matching it.
- **Details:** 22–23 Dec 2026 | Chats: `e64e572e`, `0de82e62` | Active (layout idea) | Verified by AI (chats + `c9b24d2` + `git ls-files`) | Files: legacy `src/`, current `app/`.

### L7a. Read Windows Config Files With `utf-8-sig`
- **What we did:** Opened text and `.env` files with `encoding="utf-8-sig"` instead of plain `utf-8` (still used in `app/core/config.py`).
- **Why:** Windows PowerShell 5.1 adds an invisible marker (BOM) at the start of UTF-8 files that can break the first key name. *(Discussed at the time.)*
- **Other option:** Plain `utf-8`. *(Unknown.)*
- **What broke:** Nothing.
- **Lesson:** Use `utf-8-sig` when reading config files edited on Windows.
- **Details:** 24 Dec 2026 | Chat: `51fbf0aa` | Active | Verified by AI (chat `51fbf0aa`, `app/core/config.py`) | Files: `app/core/config.py`.

### L7b. Anchor File Paths to `__file__`
- **What we did:** Built repo paths from `Path(__file__).resolve()` instead of relative to the terminal's current folder (used as `REPO_ROOT` in `app/core/config.py`).
- **Why:** Running a command from another folder breaks plain relative paths. *(Discussed at the time.)*
- **Other option:** Rely on the terminal's working directory. *(Unknown.)*
- **What broke:** Nothing.
- **Lesson:** Anchor project file paths to `__file__` so scripts work from any folder.
- **Details:** 24 Dec 2026 | Chat: `e3fcea60` | Active | Verified by AI (chat `e3fcea60`, `app/core/config.py`) | Files: `app/core/config.py`.

### L8a. Catch `Timeout` Before `ConnectionError`
- **What we did:** In legacy `fetcher/fetch_page.py`, caught `requests.Timeout` before `requests.ConnectionError`.
- **Why:** `ConnectTimeout` counts as both errors, so putting `ConnectionError` first hides timeouts. *(Discussed at the time.)*
- **Other option:** Catch only generic `RequestException`. *(Unknown.)*
- **What broke:** Nothing.
- **Lesson:** Order specific timeout errors before broader connection errors in future HTTP clients.
- **Details:** 23 Dec 2026 | Chat: `0de82e62` | Lesson only (planned Stages 2–3) | Verified by AI (chat `0de82e62`, legacy code) | Files: legacy `fetcher/fetch_page.py`.

### L8b. Mask Sensitive HTTP Headers Before Printing
- **What we did:** Added `_redact_headers()` in legacy `fetcher/fetch_page.py` to replace `Authorization`, `Proxy-Authorization`, `Cookie`, and `Set-Cookie` values with `[REDACTED]` without changing the real response.
- **Why:** Raw printed headers can leak tokens or session cookies into logs. *(Discussed at the time.)*
- **Other option:** Print raw request and response headers. *(Unknown.)*
- **What broke:** Nothing.
- **Lesson:** Mask auth and cookie headers before logging HTTP requests or responses.
- **Details:** 24 Dec 2026 | Chat: `51fbf0aa` | Lesson only (planned Stages 2–3) | Verified by AI (chat `51fbf0aa`, legacy code) | Files: legacy `fetcher/fetch_page.py`.

### L9. Skip Stub Tests Instead of Fake Green
- **What we did:** Marked empty placeholder tests with `@pytest.mark.skip` and mocked invalid-URL tests so offline tests never hit the internet.
- **Why:** Empty `pass` tests looked green without testing anything; real invalid-URL calls risk network side effects. *(Discussed at the time.)*
- **Other option:** Leave empty tests passing. *(Unknown.)*
- **What broke:** Phase 0–2 test runs counted 6 empty stubs as passed.
- **Lesson:** Never let an unfinished test report `PASSED`; skip it visibly until written.
- **Details:** 24 Dec 2026 | Chat: `51fbf0aa` | Active rule | Verified by AI (chats `e64e572e`, `0de82e62`, `51fbf0aa`) | Files: legacy `tests/test_parser.py`.

### L10. Keep History Rows Instead of Overwriting
- **What we did:** Designed the old `price_snapshots` table as append-only (every check added a new timestamped row instead of replacing old prices).
- **Why:** Overwriting erases past values, making change tracking impossible. *(Discussed at the time.)*
- **Other option:** Update one price column per product. *(Added later by AI.)*
- **What broke:** Nothing.
- **Lesson:** Store time-based observations as new rows so later history and analytics work.
- **Details:** 24 Dec 2026 | Chat: `e3fcea60` | Lesson only (planned Stage 5) | Verified by AI (chat `e3fcea60`) | Files: legacy `db/schema.sql`.

### L11. Record Rate-Limit Time Right After the Request
- **What we did:** Moved `_record_request_time()` into an inner `try/finally` wrapping only the HTTP call in legacy `fetcher/fetcher.py`.
- **Why:** Stop rate-limit timers from counting retry sleep time. *(Added later by AI during test fix.)*
- **Other option:** Record time in an outer `try/finally` around the whole loop. *(Discussed at the time.)*
- **What broke:** Outer `finally` ran *after* retry sleep on `continue`, causing an extra wait after every retry.
- **Lesson:** Record request timestamps right when a call ends, never after backoff sleeps.
- **Details:** 24 Dec 2026 | Chat: `85f507cd` | Lesson only (planned Stages 2–3) | Verified by AI (chat `85f507cd`, `302dfeb`) | Files: legacy `fetcher/fetcher.py`.

### L12. Don't Cache Failed `robots.txt` Checks
- **What we did:** Legacy `fetcher/fetcher.py` cached `200`, `404`/`410`, and `401`/`403` `robots.txt` replies, but did **not** cache `5xx` or network errors (still refusing to scrape).
- **Why:** Caching a brief outage would keep a site blocked until cache expiry. *(Discussed at the time.)*
- **Other option:** Cache all `robots.txt` outcomes equally. *(Unknown.)*
- **What broke:** Nothing.
- **Lesson:** Fail closed on `robots.txt` outages, but skip caching them so the next run recovers.
- **Details:** 24 Dec 2026 | Chat: `85f507cd` | Lesson only (planned Stages 2–3) | Verified by AI (chat `85f507cd`, `302dfeb`) | Files: legacy `fetcher/fetcher.py`.

### L13. No Import-Time Side Effects
- **What we did:** Kept modules safe to import without creating log/DB files, reading `.env`, or calling the network (explicit setup functions run instead).
- **Why:** Tests and CLI tools import modules just to inspect helpers or run unit tests. *(Discussed at the time.)*
- **Other option:** Configure logging or open files at module import time. *(Unknown.)*
- **What broke:** Nothing.
- **Lesson:** Put file creation, logging setup, and network calls inside functions, not top-level code.
- **Details:** 24 Dec 2026 | Chats: `85f507cd`, `79ad1a26` | Active habit | Verified by AI (chats + `302dfeb`, `859bdc4`) | Files: legacy `fetcher/fetcher.py`, `pipeline.py`; note `app/main.py` calls `create_app()` at import for Uvicorn.

### L14. Env Vars Override `.env` (Replaced Dataclass Config)
- **What we did:** Carried forward the rule that process environment variables override `.env` (even when set blank), while replacing legacy `config.py` (`dataclass`) with `app/core/config.py` (`pydantic-settings` + `SecretStr`).
- **Why:** Lets CI and shell commands override local files safely without editing `.env`. *(Discussed at the time.)*
- **Other option:** Mutate `os.environ` via `load_dotenv()`. *(Discussed at the time — rejected.)*
- **What broke:** Nothing.
- **Lesson:** Keep `os.environ` above `.env`, never mutate global env, and fail closed on missing production secrets.
- **Details:** 24–26 Dec 2026 | Chat: `79ad1a26` | Active rule (legacy `config.py` Replaced by `app/core/config.py`) | Verified by AI (`tests/test_config.py`, `859bdc4`) | Files: `app/core/config.py`.

### L15. Use a Fixed Logger Name, Not `__name__`
- **What we did:** Switched legacy `pipeline.py` to `logging.getLogger("pipeline")` (`0bd0c78`). Stage 0 uses `logging.getLogger("not_alone")` in `app/core/logging.py`.
- **Why:** Running a script with `python -m` sets `__name__` to `"__main__"`, so logs can miss the configured handler. *(Discussed at the time.)*
- **Other option:** Use `logging.getLogger(__name__)` everywhere. *(Unknown.)*
- **What broke:** Pipeline errors failed to reach the log file under `python -m pipeline`.
- **Lesson:** Use a fixed package logger name (like `"not_alone"`) so all modules share handlers.
- **Details:** 24–26 Dec 2026 | Chat: `020798b1` | Active | Verified by AI (`0bd0c78`, `app/core/logging.py`) | Files: `app/core/logging.py`.

### L16. Fail Jobs That Return Zero Records
- **What we did:** Made collection jobs fail (instead of succeeding quietly) when they parsed or saved zero records (`7d1e04a`).
- **Why:** A silent "success" with zero rows hides broken page layouts or blocked pages. *(Discussed at the time.)*
- **Other option:** Report zero-record jobs as completed. *(Unknown.)*
- **What broke:** Nothing.
- **Lesson:** Treat empty scrape results as failures unless a source is expected to be empty.
- **Details:** 24 Dec 2026 | Chat: `020798b1` | Lesson only (planned Stage 3) | Verified by AI (`020798b1`, `7d1e04a`) | Files: legacy `pipeline.py`.

### L17. Tests Must Tolerate Existing Local Files
- **What we did:** Fixed `test_import_has_no_side_effects` (`e1d9718`) so it checks files stay untouched instead of assuming `data/not_alone.db` and `logs/pipeline.log` don't exist.
- **Why:** After a real local run, those files legitimately exist on disk. *(Discussed at the time.)*
- **Other option:** Delete local DB/log files before running tests. *(Unknown.)*
- **What broke:** Running `pytest` failed (`1 failed, 351 passed`) right after the first live run created `data/not_alone.db` and `logs/pipeline.log`.
- **Lesson:** Test side effects with temporary paths, never assume a dev machine has no local data.
- **Details:** 24 Dec 2026 | Chat: `020798b1` | Active habit | Verified by AI (`020798b1`, `e1d9718`) | Files: legacy `tests/test_pipeline.py`.

### L18. Always Call `.\.venv\Scripts\python.exe` on Windows
- **What we did:** Ran all project commands and tests with `.\.venv\Scripts\python.exe` instead of bare `python`.
- **Why:** System Python on this Windows PC (`C:\Python314\python.exe`) does not have project packages installed. *(Discussed at the time.)*
- **Other option:** Rely on bare `python` without activating `.venv`. *(Unknown.)*
- **What broke:** Bare `python -m pytest` failed with `No module named pytest`.
- **Lesson:** Point explicitly to `.\.venv\Scripts\python.exe` in Windows commands and runbooks.
- **Details:** 24 Dec 2026 | Chat: `020798b1` | Active | Verified by AI (`020798b1`, `README.md`) | Files: `README.md`.

### L19. Mark Interrupted Runs as Failed
- **What we did:** Caught run interruptions (including `KeyboardInterrupt`, i.e., pressing Ctrl-C) and marked the run row `failed` before exiting (`2840ce6`).
- **Why:** Otherwise interrupted runs stay stuck in `"running"` forever in the database. *(Discussed at the time.)*
- **Other option:** Let crashes leave stale `"running"` rows. *(Unknown.)*
- **What broke:** Nothing.
- **Lesson:** Update job rows to `"failed"` on unexpected exits or Ctrl-C (reuse for Stage 3 Celery jobs).
- **Details:** 24 Dec 2026 | Chat: `020798b1` | Lesson only (planned Stage 3) | Verified by AI (`020798b1`, `2840ce6`) | Files: legacy `pipeline.py`.

### L20. WSL-Clone & Local PostgreSQL 17 Plan (Replaced)
- **What we did:** Originally planned moving the repo into WSL Ubuntu and installing local PostgreSQL 17.
- **Why:** Native Linux filesystems run faster and match CI `prefork`. *(Discussed at the time.)*
- **Other option:** Stay on Windows using WSL only for Redis + Supabase PG 17 (later chosen). *(Discussed at the time.)*
- **What broke:** Nothing (prerequisites were missing before setup changed).
- **Lesson:** Record setup changes so old plans don't confuse future chats.
- **Details:** 26 Dec 2026 | Chat: `1b09c6af` | **Replaced** by `## 6. Celery + Redis on Windows` above | Verified by AI (chat `1b09c6af`) | Files: `README.md`.

### L21. Fresh Stage 0 Baseline (No Old Dec 25 Schema)
- **What we did:** Designed a fresh Stage 0 layout (`app/`, `alembic/`, `web/`) instead of reusing an older missing "December 25 schema".
- **Why:** That schema was not in the repo, and the blueprint wrongly mentioned Amazon/Flipkart parsers (only `books.toscrape.com` existed). *(Discussed at the time.)*
- **Other option:** Guess or reconstruct the missing schema. *(Discussed at the time — rejected.)*
- **What broke:** Nothing.
- **Lesson:** Never guess missing specs; verify the repo and start from a clean baseline.
- **Details:** 26 Dec 2026 | Chat: `1b09c6af` | Active | Verified by AI (chat `1b09c6af`, `git ls-tree main`) | Files: `app/`, `alembic/`, `web/`.

### L22. Check Repo Visibility Before Committing Notes
- **What we did:** Checked GitHub's API and paused before committing `soFarIn_Not-Alone.md` once the repo proved **public**; added it to `.git/info/exclude` instead.
- **Why:** Anything committed to a public repo is visible to everyone forever. *(Discussed at the time.)*
- **Other option:** Commit `soFarIn_Not-Alone.md` inside `legacy-price-tracker`. *(Discussed at the time — rejected.)*
- **What broke:** Nothing.
- **Lesson:** Confirm whether a repo is public before committing local notes, logs, or docs.
- **Details:** 26 Dec 2026 | Chat: `1b09c6af` | Active | Verified by AI (GitHub API + `.git/info/exclude`) | Files: `.git/info/exclude`.

### L23. Stage 0 Browser Check Confirmed
- **What we did:** Opened `http://localhost:5173` locally, checked the four health cards (API, Database, Redis, Celery Worker), and clicked **Run Celery Test Job** end to end.
- **Why:** Confirm the dashboard, FastAPI, Supabase, Redis, and Windows `--pool=solo` worker work together in a real browser. *(Discussed at the time.)*
- **Other option:** Rely only on automated tests and CI. *(Added later by AI — rejected.)*
- **What broke:** Nothing.
- **Lesson:** Run a quick manual browser click-through after building the UI; automated builds miss wiring issues.
- **Details:** 26 Dec 2026 | Chat: `1b09c6af` | Active | Confirmed by me (26 Dec 2026) | Files: `web/src/App.tsx`, `app/api/routes/health.py`.

---

## Step 3 History Review Progress

All 14 past Not-Alone chats are readable in full via `transcript_full.jsonl` (0 corrupt lines, 0 clipped fields). All 14 chats are now complete!

| # | Batch | Date (IST) | Chat ID | Title | Size | Status |
| - | --- | --- | --- | --- | --- | --- |
| 1 | 1 | 22 Dec, 00:02 | `e64e572e` | Not-Alone Python Project Scaffold | 60.9 KB | Done (Python 3.14 `.venv`, `.gitkeep`, ethics rule, `src/` origin → L6) |
| 2 | 1 | 23 Dec, 21:23 | `0de82e62` | Not-Alone Project Phase 1 Implementation | 210.9 KB | Done (includes Cleanup `c9b24d2` + Phase 2 `75893bc` → L6, L8a; rest dropped) |
| 3 | 1 | 24 Dec, 00:27 | `a350b1ed` | Create Project Handoff Document | 576.8 KB | Done (wrote stale local `soFarIn_Not-Alone.md` twice; no code changes) |
| 4 | 1 | 24 Dec, 00:43 | `51fbf0aa` | Phase 3: Clean Records And Deduplicate CLI | 170.6 KB | Done (text cleaning skipped; `utf-8-sig`, header masking, skip stubs → L7a, L8b, L9) |
| 5 | 1 | 24 Dec, 01:01 | `e3fcea60` | Database Persistence Implementation Phase 4 | 160.0 KB | Done (SQLite dropped; `__file__` paths & append-only history → L7b, L10) |
| 6 | 2 | 24 Dec, 01:13 | `85f507cd` | Phase 5 Robust Fetcher Implementation | 205.8 KB | Done (`302dfeb`; retry-sleep bug, uncached robots outages, no import side effects → L11–L13) |
| 7 | 2 | 24 Dec, 01:37 | `032273c5` | Implement Proxy Manager And Tests | 207.3 KB | Done (`7b81830`; proxy pool skipped as asked; no entry) |
| 8 | 2 | 24 Dec, 01:47 | `79ad1a26` | Phase 7 Implementation and Verification | 286.2 KB | Done (`859bdc4`; env precedence kept, `config.py` replaced → L13–L14) |
| 9 | 2 | 24 Dec, 02:13 | `8c949309` | Phase 8: Streamlit Dashboard and Data Helpers | 224.2 KB | Done (`5e411f1`; Streamlit dropped/replaced by React `web/`; no entry) |
| 10 | 2 | 24 Dec, 02:32 | `531bf431` | Phase 9: Sentiment Analysis & Insights Tab | 286.4 KB | Done (`2abdad6`; lexicon sentiment dropped, LLMs planned; no entry) |
| 11 | 3 | 24 Dec, 02:54 | `4d0e22ff` | AI Handoff Document Generation | 498.8 KB | Done (refreshed stale local `soFarIn_Not-Alone.md`; no code changes, no entry) |
| 12 | 4 (alone) | 24 Dec, 03:19 | `020798b1` | Not-Alone Project Bug Fixes And Features | 618.4 KB | Done (11 commits `0bd0c78`–`e1d9718`; created local `data/not_alone.db` & `logs/pipeline.log` → L15–L19; rest skipped/dropped) |
| 13 | 5 | 26 Dec, 13:53 | `fbafd554` | Not-Alone Technical Handover Document | 529.6 KB | Done (pre-rebuild audit snapshot in brain artifacts; `origin/main` now `e1d9718`; no entry) |
| 14 | 6 (alone) | 26 Dec, 15:31 | `1b09c6af` | Not-Alone SaaS Platform Rebuild | 710.1 KB | Done (tag `legacy-price-tracker` + Stage 0 `ca22d07`–`45f39c3`; CI green → L20–L22) |

*Note: Do not forget the reminder after Stage 1 — decide whether to switch GitHub's default branch from `main` to `rebuild`.*

---

## Stage 1 (Discovery) Decisions (27 Dec 2026)

### S1-1. Tavily Basic Search Behind a Small Interface (`httpx`)
- **What we did:** Added `SearchProvider` protocol and `TavilySearchProvider` (`search_depth="basic"`, `max_results=20`, `topic="general"`, `country="india"` for India, `Authorization: Bearer`) using `httpx==0.29.0` (moved to `requirements.txt`).
- **Why:** Easy to swap providers and run CI offline with a fake; Tavily Help Center permits long-term storage/caching of metadata and snippets (revisit `support@tavily.com` before multi-customer sharing). *(Discussed at the time.)*
- **Other option:** `tavily-python` SDK or hardcoded route calls. *(Added later by AI — rejected.)*
- **What broke:** Nothing.
- **Lesson:** Use a small interface and keep `TAVILY_API_KEY` optional in `Settings.secret_values()`.
- **Details:** 27 Dec 2026 | Active | Verified by AI (`MockTransport` contract tests, `ruff`, `pytest`; live call Not verified yet) | Files: `app/services/discovery/providers.py`, `app/core/config.py`.

### S1-2. Local-Only Blocklist Filtering (No `exclude_domains` Sent to Tavily)
- **What we did:** Stopped sending `exclude_domains` to Tavily; filter locally against the DB-backed `blocked_domains` table (seeded with 48 domains in `0004_stage1_discovery`). Store every blocked hit (matching rule + category) and every merged URL per domain on `discovery_runs`.
- **Why:** Shows everything blocked and why, so false positives are easy to spot and fix without editing files or dirtying git. *(Discussed at the time.)*
- **Other option:** Sending `exclude_domains` to Tavily or a `.txt` blocklist file. *(Rejected.)*
- **What broke:** Nothing.
- **Lesson:** Keep filtering observable before optimizing away noisy hits.
- **Details:** 27 Dec 2026 | Active | Verified by AI (`test_discovery_service.py`, `test_discovery_api.py`; live DB migration Not verified yet) | Files: `app/services/discovery/service.py`, `alembic/versions/0004_stage1_discovery.py`.

### S1-3. Offline `tldextract` + Auto-Only Multi-Product Collision Flag
- **What we did:** Used `tldextract==5.4.0` strictly offline (`suffix_list_urls=()`, `cache_dir=None`) to normalize to registrable domain (`.co.in` safe) and removed any known-suite seed list. Multi-product flag triggers only when 2+ distinct product subdomains/paths collide, ignoring non-product subdomains (`www`, `app`, `blog`, `docs`, `help`, `support`, etc.).
- **Why:** Enforces unique domains in PostgreSQL without brittle string splitting or hardcoded company lists. *(Discussed at the time.)*
- **Other option:** `host.split(".")[-2:]` (breaks `.co.in`) or a known-suite list. *(Rejected.)*
- **What broke:** Initial IDNA test used `.example` (not a real PSL TLD); switched test to `.de`.
- **Lesson:** Use the bundled PSL offline and test real TLDs.
- **Details:** 27 Dec 2026 | Active | Verified by AI (`test_domain_utils.py`, socket blocked) | Files: `app/services/discovery/domains.py`.

### S1-4. Discovery Eval Script, Scoring `/10` & Partial CSV Support
- **What we did:** Built `scripts/eval_discovery.py` with 20 drafted queries (10 India, 10 Global), `--query-mode with-saas|without-saas|both` (~40 credits), read-only DB blocklist loading for `--live`, git-ignored `data/exports/` outputs, and `--score` supporting partly filled CSVs.
- **Why:** Empty slots count as not relevant (`X/10` per query, `>= 70%` across 200 total slots), letting us test whether appending `"SaaS"` attracts listicles. *(Discussed at the time.)*
- **Other option:** Dividing by returned count only or writing eval rows to Supabase. *(Rejected.)*
- **What broke:** Nothing.
- **Lesson:** Measure recall honestly and keep experiments out of live data tables.
- **Details:** 27 Dec 2026 | Active | Verified by AI (`--dry-run`, `--provider fake`, partial `--score` tests; live Tavily eval Not verified yet) | Files: `scripts/eval_discovery.py`.

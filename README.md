# Not-Alone

**Not-Alone** is a geo-aware competitor price and review tracker designed as a hands-on learning project. It walks through every stage of a real data engineering and scraping pipeline—fetching region-specific product pages, parsing raw HTML, cleaning and normalizing records, storing historical snapshots in SQLite, analyzing review sentiment, and visualizing trends in an interactive Streamlit dashboard.

## Pipeline Flow

```text
user request -> job planner -> proxy -> fetcher -> parser -> cleaner -> database -> analysis -> dashboard
```

## Project Structure

```text
.
├── analysis/
│   ├── __init__.py
│   └── sentiment.py
├── app/
│   ├── __init__.py
│   └── dashboard.py
├── cleaner/
│   ├── __init__.py
│   └── cleaner.py
├── data/
│   └── .gitkeep
├── db/
│   ├── __init__.py
│   ├── database.py
│   └── schema.sql
├── fetcher/
│   ├── __init__.py
│   ├── fetch_page.py
│   ├── fetcher.py
│   └── proxy_manager.py
├── logs/
│   └── .gitkeep
├── parser/
│   ├── __init__.py
│   ├── books.py
│   └── parser.py
├── tests/
│   ├── fixtures/
│   │   └── reviews_sample.json
│   ├── test_books.py
│   ├── test_cleaner.py
│   ├── test_config.py
│   ├── test_dashboard.py
│   ├── test_database.py
│   ├── test_fetch_page.py
│   ├── test_fetcher.py
│   ├── test_parser.py
│   ├── test_pipeline.py
│   ├── test_proxy_manager.py
│   └── test_sentiment.py
├── .env.example
├── .gitignore
├── config.py
├── pipeline.py
├── pytest.ini
├── README.md
└── requirements.txt
```

## Setup Instructions

1. **Create and activate a virtual environment**

   On Windows (PowerShell):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

   On macOS / Linux:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. **Install dependencies**

   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables**

   Copy `.env.example` to `.env` and fill in your local values (never commit `.env`):

   ```powershell
   Copy-Item .env.example .env
   ```

4. **Run tests**

   ```bash
   # Offline unit tests (default via pytest.ini: addopts = -m "not live")
   python -m pytest -v

   # Live network tests against books.toscrape.com
   python -m pytest -m live -v
   ```

5. **Run the dashboard**

   ```powershell
   .\.venv\Scripts\streamlit.exe run app/dashboard.py
   # Or equivalently:
   .\.venv\Scripts\python.exe -m streamlit run app/dashboard.py
   ```

### Module Layout Notes

The flat top-level package layout intentionally keeps active vertical-slice modules alongside planned stubs until later phases replace or integrate them:

- Active slices: `config.py` (uses pinned `python-dotenv` via `dotenv_values`), `pipeline.py` (orchestrates Phases 2–6), `app/dashboard.py` (Phase 8 Streamlit UI using pinned `pandas==3.1.2` and `streamlit==1.68.0`, extended in Phase 9 with the `Insights & Reviews` tab), `analysis/sentiment.py` (Phase 9 stdlib-only `lexicon-v1` sentiment analyzer and change summary CLI; lazy `db.database` import only inside `summarize`), `fetcher/fetch_page.py`, `fetcher/fetcher.py`, `fetcher/proxy_manager.py` (stdlib only; lazy optional reuse of `fetcher.fetcher.fetch_page` inside `verify_proxy_ip()` / `check-ip`), `parser/books.py` (uses BeautifulSoup with `"html.parser"`), `cleaner/cleaner.py` (stdlib only), and `db/database.py` (stdlib only, SQLite rollback journal).
- Planned stubs: `parser/parser.py` (specifies `"lxml"` for future full-site parsing). Only `lxml` remains unpinned in `requirements.txt` until `parser/parser.py` is implemented.

## Roadmap

- [x] **Phase 0:** Setup & scaffolding (`62d602b`, `c9b24d2`)
- [x] **Phase 1:** Single-page HTTP fetcher (`fetcher/fetch_page.py`, `f90c621`)
- [x] **Phase 2:** Category listing parser (`parser/books.py`, `75893bc`)
- [x] **Phase 3:** Cleaning, normalization & deduplication (`cleaner/cleaner.py`)
- [x] **Phase 4:** SQLite history storage (`db/schema.sql`, `db/database.py`)
- [x] **Phase 5:** Robust/polite fetching (`fetcher/fetcher.py`)
- [x] **Phase 6:** Proxies & geo-targeting (`fetcher/proxy_manager.py`)
- [x] **Phase 7:** Config & pipeline orchestration (`config.py`, `pipeline.py`)
- [x] **Phase 8:** Streamlit dashboard (`app/dashboard.py`)
- [x] **Phase 9:** Review sentiment & AI summary (`analysis/sentiment.py`)
- [ ] **Phase 10:** Resume polish & deployment

## Phase 1

Fetch a single web page with `requests` and inspect the HTTP request and response using `fetcher/fetch_page.py`.

### Setup

Activate the virtual environment and install dependencies:

```powershell
# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

```bash
# macOS / Linux
source .venv/bin/activate
pip install -r requirements.txt
```

### Run

```bash
# Fetch the default URL (https://books.toscrape.com/)
python -m fetcher.fetch_page

# Save the full output to a local file (ignored by Git)
python -m fetcher.fetch_page > phase1_output.txt

# Fetch a missing page (expects exit code 1)
python -m fetcher.fetch_page https://books.toscrape.com/does-not-exist

# Pass an invalid URL (expects exit code 2)
python -m fetcher.fetch_page not-a-url
```

### Test

```bash
# Run offline unit tests
python -m pytest -m "not live" -v

# Run live network test
python -m pytest -m live -v
```

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Status `200 OK` received. |
| `1` | Another HTTP status code was received (all request and response details are still printed). |
| `2` | Request failed before receiving a response (timeout, connection error, or invalid URL / other `RequestException`). |

## Phase 2

Parse book listings from a `books.toscrape.com` category page into a list of dictionaries and print them as JSON using `parser/books.py`.

### Run

```bash
# Parse the default Travel category page
python -m parser.books

# Parse a missing page (expects exit code 1)
python -m parser.books https://books.toscrape.com/does-not-exist

# Pass an invalid URL (expects exit code 2)
python -m parser.books not-a-url
```

### Test

```bash
# Run offline unit tests
python -m pytest -m "not live" -v

# Run live network tests
python -m pytest -m live -v
```

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Status `200 OK` received and at least one book parsed (JSON printed to stdout, book count to stderr). |
| `1` | Non-200 HTTP status received (error printed to stderr). |
| `2` | Request failed before receiving a response (timeout, connection error, or invalid URL / other `RequestException`, error printed to stderr). |
| `3` | Status `200 OK` received, but no books were found on the page (error and count printed to stderr). |

## Phase 3

Clean, normalize, and deduplicate scraped product (and synthetic review) records using `cleaner/cleaner.py` (Python standard library only).

### Record Schemas

- **Product record (8 keys):** `title`, `price`, `currency`, `rating`, `url`, `category`, `availability`, `country`
- **Review record (4 keys):** `reviewer`, `rating`, `text`, `reviewed_at` (exercised with synthetic review inputs because `books.toscrape.com` does not include text reviews)

### Cleaning & Deduplication Rules

- **Text & mojibake:** Strips BOM (`\ufeff`), fixes common Latin-1/UTF-8 artifacts (`Â\xa0`, `\xa0`, `Â£`, `Â¥`, `â‚¬`, `â‚¹`, stray `Â` before currency/digits), collapses whitespace, and converts empty results to `None`.
- **Prices & currency:** Parses symbols/codes longest-first (`US$`, `CA$`, `AU$`, `USD`, `CAD`, `AUD`, `GBP`, `EUR`, `INR`, `JPY`, `RS.`, `RS`, `£`, `€`, `₹`, `¥`, `$`) with word boundaries for alphabetic codes. Bare `$` defaults to `USD`. Non-price labels (such as `"free"` and `"N/A"`), conflicting currencies, negative numbers, ranges, and any failed numeric parse return `(None, None)` (never a dangling currency code).
- **Ratings:** Maps `"One"`–`"Five"` (case-insensitive) or `"1"`–`"5"` / integer `1`–`5` (and integer floats like `3.0`); rejects booleans and invalid values with `None`.
- **URLs & dates:** Allows only `http`/`https` URLs with a host, lowercases scheme/host, preserves path/query case, and drops `#fragment`. Review dates preserve `YYYY-MM-DD` date-only strings and normalize timestamps via `datetime.fromisoformat`.
- **Deduplication:** Order-preserving, **first-occurrence wins**, keyed by `(url, country)` first, falling back to `(title.casefold(), country)` when `url` is `None`. Records missing both `url` and `title` are dropped by default (`drop_unidentifiable=True`).

### Run

```powershell
# PowerShell-safe UTF-8 file workflow (recommended on Windows PowerShell 5.1+)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
.\.venv\Scripts\python.exe -m parser.books | Set-Content -Encoding utf8 raw_books.json
.\.venv\Scripts\python.exe -m cleaner.cleaner --input raw_books.json --country GB
Remove-Item raw_books.json
```

```bash
# Pipe workflow (macOS / Linux / UTF-8 shells)
python -m parser.books | python -m cleaner.cleaner --country GB

# Keep duplicate records instead of deduplicating
python -m cleaner.cleaner --input raw_books.json --keep-duplicates
```

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Input JSON list cleaned successfully (JSON array printed to stdout; input, cleaned, and dropped counts printed to stderr). |
| `1` | Input file could not be read, JSON was invalid, or the top-level JSON value was not a list (error printed to stderr, nothing to stdout). |

## Phase 4

Persist cleaned product snapshots, run metadata, and future customer reviews in SQLite using `db/schema.sql` and `db/database.py` (Python standard library only).

### Schema Overview

`db/schema.sql` defines 4 normalized, idempotent tables with foreign keys (`PRAGMA foreign_keys = ON` enabled on every connection) and indexes for category, history, country, run, and review lookups:

| Table | Purpose | Key Design Details |
| --- | --- | --- |
| `scrape_runs` | Tracks each ingestion batch (`started_at`, `finished_at`, `target_country`, `status`, `notes`). | `status` constrained to `'running'`, `'completed'`, or `'failed'`. |
| `products` | Stable product identity (`source_url`, `title`, `category`, `availability`, `created_at`). | Upserted on `UNIQUE source_url`; preserves `created_at` and never overwrites non-null metadata with `NULL`. |
| `price_snapshots` | Append-only historical observations (`product_id`, `run_id`, `country`, `price`, `currency`, `rating`, `captured_at`). | Never overwritten so price/rating history is preserved across runs. `ON DELETE CASCADE` from `products`; `ON DELETE SET NULL` from `scrape_runs`. |
| `reviews` | Deduplicated customer reviews (`product_id`, `reviewer`, `rating`, `text`, `reviewed_at`, `sentiment_label`, `sentiment_score`, `dedupe_key`). | Adds `dedupe_key` (SHA-256 hex digest of normalized `(reviewer, rating, text, reviewed_at)`) so `UNIQUE (product_id, dedupe_key)` deduplicates reliably even when nullable fields are `NULL`. |

### Phase 3 → Phase 4 Key Mapping

- `url` → `source_url` (schema key `source_url` is also accepted directly).
- All remaining Phase 3 keys (`title`, `price`, `currency`, `rating`, `category`, `availability`, `country`) map 1:1.

### Storage Notes

- **Default DB path:** `data/not_alone.db` (gitignored via `data/*.db`), overridable with `--db-path` or the `DB_PATH` process environment variable. Automatic `.env` loading remains in planned Phase 7 (`config.py`).
- **Journal mode:** Keeps SQLite's default single-file rollback journal mode (no `-wal`/`-shm` sidecar files).

### End-to-End Phase 2 → 3 → 4 Run (PowerShell)

```powershell
# PowerShell-safe UTF-8 workflow (Windows PowerShell 5.1+)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
.\.venv\Scripts\python.exe -m db.database init

# Scrape -> Clean -> Ingest (run again later to accumulate price history)
.\.venv\Scripts\python.exe -m parser.books | Set-Content -Encoding utf8 raw_books.json
.\.venv\Scripts\python.exe -m cleaner.cleaner --input raw_books.json --country GB | Set-Content -Encoding utf8 cleaned_books.json
.\.venv\Scripts\python.exe -m db.database ingest --input cleaned_books.json --country GB
Remove-Item raw_books.json, cleaned_books.json

# Query price changes and per-product history
.\.venv\Scripts\python.exe -m db.database changes --changed-only
.\.venv\Scripts\python.exe -m db.database history --url "https://books.toscrape.com/catalogue/its-only-the-himalayas_981/index.html"
```

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Subcommand (`init`, `ingest`, `changes`, `history`) succeeded (JSON printed to stdout; concise summary to stderr). |
| `1` | Input/JSON/validation error, SQLite error, or missing database file on `changes`/`history` (error printed to stderr, nothing to stdout). |

## Phase 5

Fetch pages politely with `robots.txt` checking and caching, per-host rate limiting with random jitter, exponential backoff retries (`Retry-After` aware), secret-safe logging, and a CLI using `fetcher/fetcher.py`.

### Error & Retry Policy (`429` vs `403`)

| Status / Error | Meaning | Policy |
| --- | --- | --- |
| `2xx` | Request succeeded. | Honors HTTP `Content-Type` charset, falls back to HTML `<meta charset>`, otherwise UTF-8. |
| `429 Too Many Requests` | Rate limit reached (temporary throttling). | **Retry** with exponential backoff + jitter, honoring numeric or HTTP-date `Retry-After` (clamped to `max_backoff_seconds`). |
| `500`, `502`, `503`, `504` | Transient server error. | **Retry** with exponential backoff + jitter (and `Retry-After` if provided). |
| `Timeout`, `ConnectionError` | Transient network or disconnect failure (`Timeout` checked before `ConnectionError`). | **Retry** with exponential backoff + jitter until `max_retries` is exhausted. |
| `403 Forbidden` | Server explicitly refused access (policy/permission denial, not rate limiting). | **Fail fast** on attempt 1 (zero retries) and raise `FetchHTTPError`. |
| `401`, `404`, other non-retryable `4xx` | Auth required, missing resource, or client error. | **Fail fast** on attempt 1 (zero retries). |
| `MissingSchema`, `InvalidURL`, `InvalidSchema`, `InvalidHeader` | Malformed request before reaching the server. | **Fail fast** on attempt 1 with `FetchNetworkError`. |

### `robots.txt` Check & Caching

- Cached per `(origin, sha256(proxy))` under a thread lock with a 1-hour TTL (`cache_ttl_seconds=3600.0`). Plaintext proxy credentials are never stored as cache keys.
- `200 OK`: parsed with `urllib.robotparser.RobotFileParser` using the exact same `User-Agent` sent on the page request; cached.
- `404` / `410`: no `robots.txt` published → allowed and cached.
- `401` / `403`: access denied → deny-all rule cached.
- `429` / `5xx` / timeout / connection error: **fail closed** (`False`) **without caching**, so the next call recovers automatically once connectivity or server health returns.

### Rate Limiting, Backoff & Jitter

- **Per-host rate limit:** tracks the last request timestamp per origin and waits outside the lock for:
  `max(0, rate_limit_seconds + random(0, jitter_seconds) - elapsed)`
- **Retry backoff:** when `Retry-After` is present and valid (non-negative seconds or HTTP-date), sleeps `min(max_backoff_seconds, retry_after + jitter)`; otherwise sleeps `min(max_backoff_seconds, backoff_factor * (2 ** attempt_index) + jitter)`.

### Secret-Safe Logging

- Default log file is `logs/fetcher.log` (gitignored via `logs/*.log`); logs are written to both `stderr` and the optional UTF-8 log file, never `stdout`.
- Importing `fetcher.fetcher` has no import-time side effects; handlers are attached only via `configure_logging()` (called by `main()`).
- Proxy URLs strip embedded credentials (`http://***@host:port`), URL userinfo inside exception messages is scrubbed, and sensitive headers (`Authorization`, `Proxy-Authorization`, `Cookie`, `Set-Cookie`) are masked to `[REDACTED]`.

### Run (PowerShell)

```powershell
# Check robots.txt only (JSON on stdout; exit 0 if allowed, 3 if disallowed)
.\.venv\Scripts\python.exe -m fetcher.fetcher --check-robots-only

# Fetch default page politely to a UTF-8 file (JSON summary on stdout, logs on stderr + logs/fetcher.log)
.\.venv\Scripts\python.exe -m fetcher.fetcher --output "$env:TEMP\page.html"

# Disable file logging while keeping stderr logs
.\.venv\Scripts\python.exe -m fetcher.fetcher --log-file none --output "$env:TEMP\page.html"

# Manual disconnect checkpoint: disconnect Wi-Fi right after starting, then reconnect within ~5-10s
.\.venv\Scripts\python.exe -m fetcher.fetcher --max-retries 4 --backoff-factor 1.5 --log-level DEBUG --output "$env:TEMP\reconnect_test.html"
```

### CLI Options

| Option | Default | Purpose |
| --- | --- | --- |
| `url` | `https://books.toscrape.com/` | Target HTTP(S) URL. |
| `--timeout` | `10` | Per-request timeout in seconds (`> 0`). |
| `--rate-limit` | `1.0` | Minimum per-origin spacing in seconds (`>= 0`). |
| `--max-retries` | `3` | Retry attempts after attempt 1 (`>= 0`). |
| `--backoff-factor` | `1.0` | Base exponential backoff delay in seconds (`>= 0`). |
| `--max-backoff` | `60.0` | Upper clamp for backoff and `Retry-After` delays (`>= 0`). |
| `--jitter` | `0.5` | Upper bound for random additive jitter in seconds (`>= 0`). |
| `--ignore-robots` | off | Skip `robots.txt` check before fetching. |
| `--check-robots-only` | off | Check `robots.txt` only and print JSON `{"url", "allowed"}`. |
| `--output`, `-o` | none | Write UTF-8 HTML to a file and print a JSON summary to `stdout`. |
| `--log-file` | `logs/fetcher.log` | Log file path; pass `""` or `none` to disable file logging. |
| `--log-level` | `INFO` | One of `DEBUG`, `INFO`, `WARNING`, `ERROR`. |

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Page fetched cleanly, or `--check-robots-only` reported `allowed: true`. |
| `1` | Non-2xx HTTP error (`FetchHTTPError`, including fast-fail `403` and exhausted `429`/`5xx`). |
| `2` | Invalid URL or exhausted network/timeout error (`FetchNetworkError`). |
| `3` | Blocked or unreachable `robots.txt` (`RobotsDisallowedError`), or `--check-robots-only` reported `allowed: false`. |
| `4` | Invalid CLI parameter (`ValueError`) or file/log I/O error (`OSError`). |

## Phase 6

Build credential-safe `requests` proxy mappings, apply provider-neutral geo-targeting templates, rotate country-tagged proxy pools with thread-safe round-robin selection, detect optional SOCKS support, and verify egress IPs using `fetcher/proxy_manager.py` (Python standard library only, with lazy reuse of `fetcher.fetcher.fetch_page` only inside `verify_proxy_ip()` / `check-ip`).

### Proxy Design & Security Notes

- **Both `"http"` and `"https"` keys are always populated:** Ensures HTTP → HTTPS redirects stay routed through the same proxy instead of leaking direct traffic.
- **Credentials live percent-encoded inside the proxy URL (never `auth=`):** Explicit `proxy_user` and `proxy_pass` are encoded with `urllib.parse.quote(..., safe="")` after template substitution. Pre-encoded credentials embedded directly inside `proxy_url` are preserved verbatim when `proxy_user` is blank so passwords like `p%40ss` are not double-encoded.
- **`socks5h://` vs `socks5://`:** `socks5h://` delegates DNS resolution to the proxy server (avoiding local DNS leaks), whereas `socks5://` resolves hostnames locally before tunneling. Both require the optional dependency `pip install "requests[socks]"`, detected lazily via `check_socks_dependency()` without modifying `requirements.txt`.
- **Provider-neutral geo-targeting:** Supports `{country}` (lowercase) and `{COUNTRY}` (uppercase) placeholders in `proxy_user`, embedded URL credentials, path, and query, plus `CC=url` country-tagged pools. Standard proxy URLs without placeholders are left unchanged (no vendor-specific suffixes invented). Asking for a country absent from a pool falls back only to untagged global entries when `allow_global_fallback=True`, and **never** silently returns a proxy tagged for a different country.
- **Secret-safe redaction & rotation keys:** `redact_proxy_url()` / `redact_proxy_dict()` mask credentials as `***@host[:port]`, internal `_ROTATION_INDEX` keys hash pool entries with SHA-256 so plaintext credentials are never stored in memory keys, and the CLI never exposes an unmasked secret-printing flag.
- **Environment fallbacks:** CLI flags fall back to process environment variables (`PROXY_URL`, `PROXY_USER`, `PROXY_PASS`, `TARGET_COUNTRY`, `PROXY_POOL`) only when the corresponding flag is omitted. Automatic `.env` file loading arrives in Phase 7 (`config.py`).

### Run (PowerShell)

```powershell
# Build and print a redacted proxy mapping (exit 0)
.\.venv\Scripts\python.exe -m fetcher.proxy_manager build --proxy-url http://proxy.example:8080 --proxy-user "user-{country}" --proxy-pass "p@ss:1" --country US

# Rotate 3 times across US-tagged entries (order: us1, us2, us1)
.\.venv\Scripts\python.exe -m fetcher.proxy_manager rotate --pool "US=http://us1.example:8080,US=http://us2.example:8080,GB=http://gb1.example:8080" --country US --count 3

# Fail cleanly when a country has no matching proxy and fallback is disabled (exit 3)
.\.venv\Scripts\python.exe -m fetcher.proxy_manager rotate --pool "US=http://us1.example:8080,GB=http://gb1.example:8080" --country JP --strict-country

# Verify direct egress IP via the default IP-echo service (https://httpbin.org/ip)
.\.venv\Scripts\python.exe -m fetcher.proxy_manager check-ip
```

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Subcommand (`build`, `rotate`, `check-ip`) succeeded (redacted JSON printed to `stdout`). |
| `1` | `check-ip` fetch/HTTP/robots/unexpected error (redacted error printed to `stderr`, empty `stdout`). |
| `2` | Invalid proxy URL, country code, count, timeout, placeholder, or CLI argument (`ValueError` / parser error). |
| `3` | Missing optional `requests[socks]` dependency (`RuntimeError`) or no matching proxy in pool for `rotate`. |

### Proxy Testing Ethics

Test proxy configurations only against targets that permit automated access, dedicated IP-echo services such as `https://httpbin.org/ip`, or your own local test server.

## Phase 7

Load `.env` settings safely with `config.py` and run the entire scraping, parsing, cleaning, and SQLite ingestion pipeline in one command with `pipeline.py`.

### Configuration & Precedence (`config.py`)

- **Precedence:** CLI flags > process environment variables (`os.environ`) > `.env` file > built-in defaults.
- **No global mutation:** `load_settings()` reads `.env` via `python-dotenv`'s `dotenv_values(..., encoding="utf-8-sig")` instead of mutating `os.environ`, so an explicit empty env var (e.g., `PROXY_URL=""`) cleanly overrides a non-empty `.env` entry.
- **Path resolution:** Relative `DB_PATH` and `LOG_PATH` values resolve against the repository root (`REPO_ROOT`), never the caller's current working directory. `:memory:` and `file:` SQLite URIs are preserved verbatim, and `LOG_PATH=none` disables file logging.
- **Secret safety:** The frozen `Settings` dataclass masks `proxy_url`, `proxy_user`, `proxy_pass`, and `proxy_pool` in `repr()`, and `to_safe_dict()` redacts embedded URL credentials and secrets.

### Orchestration (`pipeline.py`)

- **Stage chain:** `fetcher.proxy_manager -> fetcher.fetcher -> parser.books -> cleaner.cleaner -> db.database`.
- **Job planning & deduplication:** `plan_jobs()` validates URLs and 2-letter ISO country codes, normalizes URLs (lowercase scheme/host, drop `#fragment`), and deduplicates by `(url, country)` in first-seen order.
- **Error isolation & savepoints:** Jobs execute sequentially, each wrapping SQLite writes in `SAVEPOINT pipeline_job` so a failing job rolls back cleanly without losing previously committed jobs. Error messages scrub embedded URL credentials.
- **Redirect / `base_url` note:** `fetcher.fetcher.fetch_page()` returns decoded HTML text (`str`) without the post-redirect final URL, so `pipeline.py` passes `job["url"]` as `base_url` to `parser.books.parse_books()`.
- **Dashboard & screenshot notes:** Phase 8's Streamlit dashboard (`app/dashboard.py`) can import `load_settings()` and `run_pipeline()` directly. Always redact any real public IP address before pasting `check-ip` outputs into docs or screenshots.

### Run (PowerShell)

```powershell
# Offline dry-run preview (zero network calls, creates no DB file)
.\.venv\Scripts\python.exe -m pipeline --dry-run --country GB --db-path "$env:TEMP\p7_dry.db" --log-file none

# Single-command end-to-end live run against books.toscrape.com (Travel category)
.\.venv\Scripts\python.exe -m pipeline --country GB --category Travel

# Run from a UTF-8 JSON targets file (strings or {"url", "country", "category"} objects)
.\.venv\Scripts\python.exe -m pipeline --targets-file targets.json --country GB --dry-run

# Inspect accumulated price history after two runs
.\.venv\Scripts\python.exe -m db.database changes
```

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Pipeline completed (`"completed"`) or dry-run succeeded (`"dry_run"`); JSON summary written to `stdout`. |
| `1` | One or more jobs failed (`"partial"` or `"failed"`); JSON summary still written to `stdout` for inspection. |
| `2` | Invalid CLI flag, config value, or missing/invalid `--targets-file` JSON (`stdout` empty, redacted error on `stderr`). |
| `3` | Logging/file `OSError` or `sqlite3.Error` outside per-job handling (`stdout` empty, redacted error on `stderr`). |

## Phase 8

Visualize stored SQLite price snapshots, cross-country comparisons, price changes, and scrape run logs—and trigger pipeline runs directly—using the Streamlit dashboard in `app/dashboard.py` (backed by pinned `pandas==3.1.2` and `streamlit==1.68.0`).

### Launch (PowerShell)

```powershell
# Recommended on Windows PowerShell
.\.venv\Scripts\streamlit.exe run app/dashboard.py

# Equivalent module invocation
.\.venv\Scripts\python.exe -m streamlit run app/dashboard.py
```

### Features

- **Read-only DB loading & safe empty state:** Checks `Path.is_file()` before opening SQLite, so launching on a fresh clone never creates `data/` or an empty `.db` file. Displays friendly onboarding instructions when the DB is missing, uninitialized, or empty, plus a redacted error banner if a DB or `.env` cannot be read.
- **Curated targets & scrape form:** Sidebar `Run Scrape` form exposes curated verified presets (`Travel category (11 books)` and `Books homepage (page 1, 20 books)`) plus an optional validated `Custom HTTP(S) URL`, country code (default `GB`), optional category label, `Respect robots.txt`, and `Dry run` preview.
- **Filters & KPIs:** Multiselect country and category filters (mapping missing values to `"Uncategorized"`), literal case-insensitive title/URL search (regex metacharacters safe), inclusive date-range filtering, and a `Changed prices only` toggle drive 4 KPI cards (`Tracked Products`, `Price Snapshots`, `Countries`, `Price Changes`).
- **Comparison & history tabs:**
  - *Overview & Comparison:* latest snapshot per `(product, country)`, currency-separated cross-country pivot table (unlocked when ≥2 countries exist), and latest-vs-previous price changes.
  - *Price History:* deduplicated product selector, trend line chart with mixed-currency warning, filtered snapshots table, and UTF-8 CSV download.
  - *Scrape Runs:* last 20 `scrape_runs` rows plus the latest redacted scrape summary expander.
  - *Insights & Reviews (added in Phase 9):* selectable-window weekly change summary (`Last 7 days`, `Last 30 days`, `All time`), DB review sentiment KPIs/chart/table (gracefully handles missing `reviews` table), and an interactive local `lexicon-v1` text scorer.
- **Redacted config panel:** Displays `settings.to_safe_dict()` in the sidebar and scrubs embedded `scheme://user:pass@` credentials from all error surfaces.

### Caching Strategy

- Database reads go through `@st.cache_data` keyed on `(db_path, exists, mtime_ns, size)` via `get_db_file_signature()`, so external CLI runs automatically invalidate stale views as soon as the SQLite file changes on disk.
- Successful live scrapes (`"completed"` or `"partial"` when `dry_run=False`) also call `st.cache_data.clear()` immediately so the updated snapshots render on the same run.

### Deployment & Portfolio Hygiene

- Local SQLite (`data/not_alone.db`) works cleanly for local development and demos. For hosted deployments such as Streamlit Community Cloud, Phase 10 can ship a small seeded demo database or connect a hosted Postgres instance.
- If publishing a public instance, restrict scraping controls to curated permitted targets (or read-only demo mode) rather than exposing arbitrary open URL scraping.

## Phase 9

Analyze customer review sentiment locally, generate currency-safe weekly change summaries, evaluate predictions against a synthetic labeled fixture, and surface insights inside the dashboard using `analysis/sentiment.py` (Python standard library only, with a lazy `db.database` import solely inside the CLI `summarize` subcommand).

### Model Choice (`lexicon-v1`)

`lexicon-v1` is intentionally implemented as a zero-dependency, deterministic, offline rule-based baseline rather than pulling in `transformers`, `torch`, `nltk`, `vaderSentiment`, or hosted LLM SDKs. That keeps `requirements.txt` lean, avoids Python `3.14` C-extension build issues and multi-hundred-MB model downloads, requires zero API keys, and gives explainable token-level hits before any future optional pretrained model or LLM API is wired in via `llm_fn`.

### Scoring Rules

- **Preprocessing:** Returns neutral `0.0` safely on non-strings and blank text; normalizes curly apostrophes (`’`, `‘`) and non-breaking spaces (`\xa0`), collapses whitespace, and lowercases tokens with `[a-z]+(?:'[a-z]+)?(?:-[a-z]+)?`.
- **Lexicons:** Curated general e-commerce and book review dictionaries (`POSITIVE_LEXICON` with 65 terms, `NEGATIVE_LEXICON` with 68 terms; float weights in `(0, 3]`).
- **Context modifiers:**
  - *Negation:* Checks up to 3 preceding tokens (stopping at a contrast word) for `NEGATIONS` and applies `-0.75` (so `"not bad"` becomes mildly positive and `"not worth"` flips negative).
  - *Intensifiers / diminishers:* Checks up to 2 preceding tokens (stopping at a contrast word) for `INTENSIFIERS` (`1.2`–`1.45`) or `DIMINISHERS` (`0.55`–`0.75`).
  - *Contrast clauses:* When a token in `CONTRAST_TOKENS` (`but`, `however`, `although`, `though`, `yet`, `except`, `unfortunately`) is followed by additional tokens, weights tokens before the last contrast token by `0.85` and tokens after it by `1.25`.
  - *Exclamation boost:* Multiplies scored contributions by `1.0 + min(exclam_count, 3) * 0.05`.
- **Normalization & thresholds:** Applies a VADER-style bounded squash `raw_sum / sqrt(raw_sum^2 + 2.5)` rounded to 4 decimals (`score` strictly in `(-1, 1)`), with `confidence = min(1.0, abs(score))` (`0.0` when zero tokens match). Labels map at `>= +0.05` (`"positive"`), `<= -0.05` (`"negative"`), and strictly between (`"neutral"`).

### Synthetic Fixture Evaluation

Because `books.toscrape.com` does not include customer text reviews, Phase 9 ships an explicitly synthetic 18-item fixture at `tests/fixtures/reviews_sample.json` (6 `positive`, 6 `negative`, 6 `neutral`). Running `python -m analysis.sentiment evaluate --input tests/fixtures/reviews_sample.json` produced:

| Class | Precision | Recall | F1 | Support |
| --- | --- | --- | --- | --- |
| `positive` | `0.8571` | `1.0000` | `0.9231` | 6 |
| `neutral` | `1.0000` | `0.8333` | `0.9091` | 6 |
| `negative` | `1.0000` | `1.0000` | `1.0000` | 6 |

- **Overall accuracy:** `94.4%` (`17/18`, `0.9444`)
- **Misclassified (1):** `"Good illustrations, but the font is a bit small — overall an average trade-off."` (expected `neutral`, predicted `positive`, score `0.6013`) because `"good"` is positively weighted while `"small"`, `"average"`, and `"trade-off"` are not in `NEGATIVE_LEXICON`.
- **Limitations:** A small 18-item synthetic fixture is strictly a regression and sanity check, **not** a measure of real-world accuracy. Lexicon baselines miss sarcasm, domain-specific phrasing, and subtle balanced trade-offs.

### Change Summary Engine (`generate_change_summary`)

- Filters `price_changes` to the requested lookback window (`window_days=7` by default, or `None` for all history), separates mismatched-currency pairs so values across currencies are never subtracted, computes per-currency stats (`currency_breakdown`), and highlights up to 3 `top_drops` and 3 `top_increases`.
- Includes review sentiment totals when `sentiment_summary` has `total > 0`.
- Defaults to deterministic Markdown output (`mode="template"`). An optional `llm_fn(prompt) -> str` hook enables custom LLM summarization (`mode="llm"`), falling back cleanly to the template (`mode="template-fallback"`) with URL credentials scrubbed from any `warning` text if the hook raises or returns blank output.

### Dashboard Tab

`app/dashboard.py` adds a 4th `"Insights & Reviews"` tab exposing the summary window selector, DB review sentiment KPIs/bar chart/table (or an explanatory notice when no reviews are stored yet), and an interactive local text-scoring box.

### Run (PowerShell)

```powershell
# Score a single text snippet
.\.venv\Scripts\python.exe -m analysis.sentiment score-text "Good cover art, but the binding broke"

# Score a JSON list of reviews from a file (or stdin)
.\.venv\Scripts\python.exe -m analysis.sentiment score-reviews --input tests/fixtures/reviews_sample.json

# Evaluate lexicon-v1 against the synthetic labeled fixture
.\.venv\Scripts\python.exe -m analysis.sentiment evaluate --input tests/fixtures/reviews_sample.json

# Summarize price changes and stored reviews from an existing SQLite DB
.\.venv\Scripts\python.exe -m analysis.sentiment summarize --all-time --format text
```

### Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Subcommand (`score-text`, `score-reviews`, `evaluate`, `summarize`) succeeded. |
| `1` | Missing DB or schema, invalid `--days`, unreadable input, invalid/non-list JSON, or SQLite/validation error (error written to `stderr`, empty `stdout`). |

## Ethics

Not-Alone is built strictly for educational and ethical data collection. This project **only scrapes websites that permit automated access**, **respects `robots.txt` directives and rate limits**, avoids overloading target servers, and **uses practice sites such as [books.toscrape.com](https://books.toscrape.com/)** for development and testing. Do not use this project to bypass access controls, collect private personal data, or violate any website's terms of service.

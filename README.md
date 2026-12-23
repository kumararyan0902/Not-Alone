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
│   ├── test_books.py
│   ├── test_cleaner.py
│   ├── test_fetch_page.py
│   └── test_parser.py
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

5. **Run the dashboard (once implemented)**

   ```bash
   streamlit run app/dashboard.py
   ```

### Module Layout Notes

The flat top-level package layout intentionally keeps active vertical-slice modules alongside planned stubs until later phases replace or integrate them:

- Active slices: `fetcher/fetch_page.py`, `parser/books.py` (uses BeautifulSoup with `"html.parser"`), and `cleaner/cleaner.py` (stdlib only).
- Planned stubs: `fetcher/fetcher.py`, `fetcher/proxy_manager.py`, and `parser/parser.py` (specifies `"lxml"` for future full-site parsing).

## Roadmap

- [x] **Phase 0:** Setup & scaffolding (`62d602b`, `c9b24d2`)
- [x] **Phase 1:** Single-page HTTP fetcher (`fetcher/fetch_page.py`, `f90c621`)
- [x] **Phase 2:** Category listing parser (`parser/books.py`, `75893bc`)
- [x] **Phase 3:** Cleaning, normalization & deduplication (`cleaner/cleaner.py`)
- [ ] **Phase 4:** SQLite history storage (`db/schema.sql`, `db/database.py`)
- [ ] **Phase 5:** Robust/polite fetching (`fetcher/fetcher.py`)
- [ ] **Phase 6:** Proxies & geo-targeting (`fetcher/proxy_manager.py`)
- [ ] **Phase 7:** Config & pipeline orchestration (`config.py`, `pipeline.py`)
- [ ] **Phase 8:** Streamlit dashboard (`app/dashboard.py`)
- [ ] **Phase 9:** Review sentiment & AI summary (`analysis/sentiment.py`)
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

## Ethics

Not-Alone is built strictly for educational and ethical data collection. This project **only scrapes websites that permit automated access**, **respects `robots.txt` directives and rate limits**, avoids overloading target servers, and **uses practice sites such as [books.toscrape.com](https://books.toscrape.com/)** for development and testing. Do not use this project to bypass access controls, collect private personal data, or violate any website's terms of service.

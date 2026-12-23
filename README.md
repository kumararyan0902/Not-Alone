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

4. **Run tests (once implemented)**

   ```bash
   pytest
   ```

5. **Run the dashboard (once implemented)**

   ```bash
   streamlit run app/dashboard.py
   ```

## Roadmap

- [x] **Phase 0:** Project scaffolding, virtual environment, `.gitignore`, and documentation
- [ ] **Phase 1:** Configuration loading (`config.py`) and logging setup
- [ ] **Phase 2:** Geo-aware proxy management (`fetcher/proxy_manager.py`)
- [ ] **Phase 3:** Polite HTTP fetching with retries, headers, and rate limiting (`fetcher/fetcher.py`)
- [ ] **Phase 4:** HTML parsing for product details, prices, and reviews (`parser/parser.py`)
- [ ] **Phase 5:** Data cleaning and normalization (`cleaner/cleaner.py`)
- [ ] **Phase 6:** SQLite schema design and persistence layer (`db/schema.sql`, `db/database.py`)
- [ ] **Phase 7:** Unit tests for parser and cleaner (`tests/test_parser.py`, `tests/test_cleaner.py`)
- [ ] **Phase 8:** Review sentiment analysis (`analysis/sentiment.py`)
- [ ] **Phase 9:** End-to-end pipeline orchestration (`pipeline.py`)
- [ ] **Phase 10:** Interactive Streamlit dashboard (`app/dashboard.py`)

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

## Ethics

Not-Alone is built strictly for educational and ethical data collection. This project **only scrapes websites that permit automated access**, **respects `robots.txt` directives and rate limits**, avoids overloading target servers, and **uses practice sites such as [books.toscrape.com](https://books.toscrape.com/)** for development and testing. Do not use this project to bypass access controls, collect private personal data, or violate any website's terms of service.

# Not-Alone

**Not-Alone** is a geo-aware competitor price and review tracker designed as a hands-on learning project. It walks through every stage of a real data engineering and scraping pipeline—fetching region-specific product pages, parsing raw HTML, cleaning and normalizing records, storing historical snapshots in SQLite, analyzing review sentiment, and visualizing trends in an interactive Streamlit dashboard.

## Pipeline Flow

```text
user request -> job planner -> proxy -> fetcher -> parser -> cleaner -> database -> analysis -> dashboard
```

## Project Structure

```text
.
├── app/
│   └── dashboard.py
├── data/
│   └── .gitkeep
├── logs/
│   └── .gitkeep
├── src/
│   ├── __init__.py
│   ├── analysis/
│   │   ├── __init__.py
│   │   └── sentiment.py
│   ├── cleaner/
│   │   ├── __init__.py
│   │   └── cleaner.py
│   ├── db/
│   │   ├── __init__.py
│   │   ├── database.py
│   │   └── schema.sql
│   ├── fetcher/
│   │   ├── __init__.py
│   │   ├── fetcher.py
│   │   └── proxy_manager.py
│   ├── parser/
│   │   ├── __init__.py
│   │   └── parser.py
│   └── pipeline.py
├── tests/
│   ├── test_cleaner.py
│   └── test_parser.py
├── .env.example
├── .gitignore
├── config.py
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
- [ ] **Phase 2:** Geo-aware proxy management (`src/fetcher/proxy_manager.py`)
- [ ] **Phase 3:** Polite HTTP fetching with retries, headers, and rate limiting (`src/fetcher/fetcher.py`)
- [ ] **Phase 4:** HTML parsing for product details, prices, and reviews (`src/parser/parser.py`)
- [ ] **Phase 5:** Data cleaning and normalization (`src/cleaner/cleaner.py`)
- [ ] **Phase 6:** SQLite schema design and persistence layer (`src/db/schema.sql`, `src/db/database.py`)
- [ ] **Phase 7:** Unit tests for parser and cleaner (`tests/test_parser.py`, `tests/test_cleaner.py`)
- [ ] **Phase 8:** Review sentiment analysis (`src/analysis/sentiment.py`)
- [ ] **Phase 9:** End-to-end pipeline orchestration (`src/pipeline.py`)
- [ ] **Phase 10:** Interactive Streamlit dashboard (`app/dashboard.py`)

## Ethics

Not-Alone is built strictly for educational and ethical data collection. This project **only scrapes websites that permit automated access**, **respects `robots.txt` directives and rate limits**, avoids overloading target servers, and **uses practice sites such as [books.toscrape.com](https://books.toscrape.com/)** for development and testing. Do not use this project to bypass access controls, collect private personal data, or violate any website's terms of service.

# Not-Alone

Automated Competitive Intelligence Platform for B2B SaaS (India + global, single user, modular monolith).

> Legacy price-tracker code is preserved on git tag `legacy-price-tracker`. The active rebuild lives on branch `rebuild`.

## Current Milestone: Stage 0 (Foundation) + Stage 1 (Discovery)

Stage 0 provides:
- FastAPI service with open `GET /api/v1/health` (API, PostgreSQL + Alembic head, Redis, Celery worker) and optionally token-protected `/api/v1/ops/ping-worker*` endpoints.
- Synchronous SQLAlchemy 2.x (`psycopg` 3) + Alembic migrations with Row-Level Security (RLS) enabled on every table (`0001`–`0003`).
- Celery background worker backed by Redis (WSL Ubuntu on local Windows dev; Linux `prefork` in CI).
- Minimal React + TypeScript + Vite interface (`web/`).
- GitHub Actions CI with temporary PostgreSQL 17 and Redis 7 service containers (no Tavily key required; tests use a fake provider).

Stage 1 adds:
- `SearchProvider` interface + `TavilySearchProvider` (`basic` depth, `max_results=20`, no `exclude_domains` sent to Tavily, `country="india"` for India mode).
- Offline registrable-domain normalization (`tldextract`, handles `.co.in`), deduplication, automatic multi-product subdomain/path collision flagging (ignoring `www`, `app`, `blog`, `docs`, `help`, `support`, etc.).
- DB-backed editable blocklist (`blocked_domains`, seeded with 48 starter domains in `0004_stage1_discovery`), local-only filtering showing every blocked hit with its matching rule and category, and merged URLs per domain.
- `/api/v1/discovery/*` endpoints (protected by `API_ACCESS_TOKEN` whenever configured) and a plain **Discovery** default tab in `web/` beside **System Status**.
- `scripts/eval_discovery.py`: 20-query India/Global evaluation script (`--dry-run`, `--live`, `--query-mode with-saas|without-saas|both`, read-only DB blocklist default, partial-CSV `--score`).

See [docs/DECISIONS.md](docs/DECISIONS.md) for key architectural decisions and tradeoffs.

## Prerequisites (Windows Dev Setup)

- **Windows:** Python `3.14.x`, Node `22.x` + npm, Git
- **WSL 2 Ubuntu:** Redis server running and reachable from Windows at `127.0.0.1:6379` (`redis-cli ping` → `PONG`)
- **Database:** Supabase PostgreSQL 17 project (**Session pooler**, port `5432`, **not** transaction pooler port `6543`)

## Fresh Clone Setup (PowerShell)

```powershell
git clone -b rebuild https://github.com/kumararyan0902/Not-Alone.git
cd Not-Alone

# 1. Create virtual environment and install pinned Stage 0 dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check

# 2. Configure environment (never commit .env)
Copy-Item .env.example .env
# Edit .env and set DATABASE_URL and DIRECT_DATABASE_URL to your Supabase Session pooler URI (port 5432)
# with ?sslmode=require. Percent-encode special characters in the password (e.g. @ -> %40).
# For Stage 1 live searches, add TAVILY_API_KEY=tvly-... ONLY in local .env (never commit it).
# Keep TEST_DATABASE_URL blank and ALLOW_DESTRUCTIVE_DB_TESTS=false locally.

# 3. Verify Redis in WSL is reachable from Windows
wsl -d Ubuntu -- redis-cli ping

# 4. Run additive migration against Supabase (NEVER run alembic downgrade against Supabase)
.\.venv\Scripts\alembic.exe upgrade head

# 5. Install frontend dependencies
Push-Location web
npm install
Pop-Location
```

## Running Locally (3 terminals)

1. **Celery worker (Windows requires `--pool=solo`):**
   ```powershell
   .\.venv\Scripts\python.exe -m celery -A app.workers.celery_app:celery_app worker --pool=solo --loglevel=info
   ```
2. **FastAPI server:**
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
   ```
3. **Minimal React status dashboard:**
   ```powershell
   cd web
   npm run dev
   ```
   Open `http://localhost:5173`. Vite proxies `/api` to `http://127.0.0.1:8000`.

## Security Notes

- Keep all secrets in `.env` (git-ignored). Never commit `.env`, passwords, tokens, or raw scraped data.
- **Never** put `API_ACCESS_TOKEN` in any `VITE_*` variable — Vite embeds `VITE_*` values into client-side JavaScript. Enter it in the in-memory password field on the status page only when `API_ACCESS_TOKEN` is configured.
- Every Alembic-managed table enables PostgreSQL Row-Level Security (`ALTER TABLE ... ENABLE ROW LEVEL SECURITY;`) to prevent unintended PostgREST exposure on Supabase.
- Destructive database tests (including `alembic downgrade`) are blocked on Supabase and run only in GitHub Actions against an ephemeral PostgreSQL 17 container.

## Verification Commands

```powershell
# Lint
.\.venv\Scripts\ruff.exe check .

# Local offline tests (fake provider + MockTransport; touches no Supabase or Redis)
.\.venv\Scripts\python.exe -m pytest -m "not integration and not destructive_db" -v

# Full local tests (also runs isolated live Redis/Celery echo on DBs /2 and /3; destructive DB tests skipped)
.\.venv\Scripts\python.exe -m pytest -v

# Stage 1 evaluation script (outputs saved to git-ignored data/exports/)
.\.venv\Scripts\python.exe -m scripts.eval_discovery --dry-run --query-mode both
.\.venv\Scripts\python.exe -m scripts.eval_discovery --live --query-mode both
.\.venv\Scripts\python.exe -m scripts.eval_discovery --score data\exports\<your_file>.csv

# Frontend typecheck and production build
Push-Location web
npm run build
Pop-Location
```

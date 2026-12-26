# AGENTS.md — Rules for Future AI Chats (Not-Alone)

Follow these rules in every session working in this repository.

## Project Context
- **Active branch:** `rebuild` (B2B SaaS competitive intelligence platform, Stages 0–7).
- **Archived legacy work:** `main` and annotated tag `legacy-price-tracker` hold the dropped price tracker. Do not port legacy code or describe old features as active.
- **Public repo:** `kumararyan0902/Not-Alone` is **public** on GitHub. Assume anything committed is visible to everyone.
- **No live site:** No external host deploys this repo right now (update this line if that ever changes).
- **Local setup:** Windows (Python, Node, Git), WSL 2 Ubuntu **only** for Redis (`127.0.0.1:6379`), Celery with `--pool=solo`, no Docker. One Supabase PostgreSQL 17 project serves dev and manual checks.
- **Post-Stage 1 reminder:** After Stage 1 finishes, remind the user to decide whether to switch GitHub's default branch from `main` to `rebuild`.

## Documentation Files & Git Visibility
| File | Tracking | Purpose |
| --- | --- | --- |
| `docs/DECISIONS.md` | **In git** (ask + show diff before committing) | Decisions, fixes, carried-forward lessons, and Step 3 chat-review progress table. |
| `AGENTS.md` | **In git** (after user review) | These working rules for future chats. |
| `docs/LEARN_MY_PROJECT.md` | **Local only** (`.git/info/exclude`) | Plain-English guide to how Not-Alone works **now**, plus **Planned** section and word list. |
| `private/SECURITY_NOTES.md` | **Git-ignored** (`private/` in `.gitignore`) | Unfixed security findings and secret-scan status. Never commit or print publicly. |

- **Keep docs up to date automatically:** After every major change or fix, and at the end of every Stage, update the relevant files without waiting to be asked, then tell the user in **one line** what you added.
- Never overwrite or duplicate existing notes without asking.
- If a decision changes, keep the old entry in `docs/DECISIONS.md`, mark it `Replaced`, and link the new entry.
- To resume reading old chat history (Step 3), check the progress table at the bottom of `docs/DECISIONS.md`.

## Entry Format & Writing Style
- Decision entries stay **under 120 words**:
  - `What we did / Why / Other option / What broke / Lesson / Details (date, chat, status, files)`
- Label reasons and options: `"Discussed at the time"`, `"Added later by AI"`, or `"Unknown"`.
- Label checks: `"Verified by AI"` (say how), `"Confirmed by me"` (with date), or `"Not verified"`.
- Use everyday English, one idea per lesson, explain why each thing was needed, and explain technical words on first use (with a small example when helpful). No quizzes unless asked.

## Security & Shared-Database Rules
- **Never print, log, or commit** keys, passwords, tokens, database URLs with credentials, or personal data (including commit author emails).
- **Never** put `API_ACCESS_TOKEN` or any secret in `VITE_*` variables or browser `localStorage`.
- Enable PostgreSQL Row-Level Security (`ENABLE ROW LEVEL SECURITY`) on **every** new Alembic-managed table (no permissive public policies).
- When adding Stage 1+ API or LLM secrets, add them to `Settings.secret_values()` and avoid logging raw query strings containing keys.
- If a secret ever leaks, **tell the user immediately** to revoke/rotate it first (deleting it alone is not enough) and give exact steps.
- **Shared Supabase DB:** Do **not** run tests or migrations without asking the user first. Warn if a test could alter or delete real data. Never run `alembic downgrade` or set `ALLOW_DESTRUCTIVE_DB_TESTS=true` locally against Supabase.
- Assume nothing: check files/git before stating facts; if you cannot verify something, write `"Not verified"`.

## Git & Deploy Permissions
- **Commit, push, and deploy are separate actions.** Ask before **each** one.
- Before asking, state in plain words: what will change, what becomes public, and whether any live site will redeploy. Show the diff first.
- `"OK"` to writing or reviewing files is **NOT** permission to commit or push.
- **Never** run `git add .` — stage only explicit approved file paths.

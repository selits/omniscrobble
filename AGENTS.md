# Agent Guidelines & Project Instructions

This is the canonical instruction file for all autonomous and pair-programming agents and contributors working on `omniscrobble` (formerly `plex-trakt-webhook`). It defines the project's architectural rules, security boundaries, and development workflows. Follow it together with the user's current instructions.

---

## 1. Privacy & Security Rules (CRITICAL)

- **Git Author Identity:**
  - Every commit must use the GitHub privacy email:
    `selits <selits@users.noreply.github.com>`
  - Never commit using a personal email address.
- **Scrubbing Personal Infrastructure:**
  - Never commit real mediaserver/server hostnames, personal domain names, assigned high-range ports, or user credentials.
  - Always use generic documentation placeholders: `<your-server-ip-or-domain>`, `<PORT>`, `your_trakt_client_id_here`.
  - Personal setup guides and credentials belong in the user's local Obsidian vault, **not** in this repository.
- **Sensitive Files & State Isolation:**
  - Never track `.env`, `*.env`, `trakt_tokens.json`, or anything in the `data/` directory (`data/settings.json`, `data/stats.json`, `data/events.json`, `data/events.db`, `data/playback_sessions.json`, `data/anime_cache.json`, `data/tokens/*.json`, `data/queue.db`, `data/incognito.db`, `data/.incognito.db.initialized`, `data/notification_incidents.db`, `data/cowatch_shows.json`, `data/cowatch_settings.json`, `data/match_overrides.json`).
  - Always verify `.gitignore` before adding new files.
- **Dashboard & Screenshot Privacy Shielding:**
  - Non-admin dashboard views must shield private information: mask Plex usernames (`mask_username`), partner accounts (`@●●●●●●●●`), server ports, hostnames, and webhook secret tokens.
  - Emitted service log lines must pass through `log_mgr.sanitize_line()` to ensure query parameters (`?token=...`) and Bearer tokens are redacted.

---

## 2. Git Branching & Workflow (CRITICAL)

- **Explicit User Permission Required for Commits & Pushes:**
  - NEVER execute `git commit` or `git push` autonomously.
  - Always present the proposed commit message, diff summary, and changed files to the user, and wait for their explicit confirmation before committing or pushing.
- **No Direct Commits to Main/Master:**
  - Never commit or push directly to `main` (or `master`).
  - Always work in a dedicated branch (e.g., `feature/...`, `docs/...`, `fix/...`).
- **Workflow & Quality Gate:**
  - Create a new branch branched from up-to-date `main`.
  - Develop changes and verify all unit tests pass (`.venv/bin/pytest`).
  - Before committing or pushing changes, run `./scripts/check_ci_quality.sh` — the single local/CI quality gate invoked by `.github/workflows/ci.yml` (`scripts/check_quality.py`, full-repo `ruff format --check`, `mypy`, `scripts/build_dashboard_bundle.py --check`, `npm run lint:js`, and `./scripts/lint_markdown.sh`). Rerun it after final edits.
  - When changing API request/response schemas, regenerate the contract baseline with `.venv/bin/python scripts/update_openapi_baseline.py` (never patch `docs/baselines/cq0-2026-11-30/openapi.json` inline inside tests).
  - Install the split git hooks with:

    ```bash
    cp scripts/pre-commit-hook.sh .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
    cp scripts/pre-push-hook.sh .git/hooks/pre-push && chmod +x .git/hooks/pre-push
    ```

  - Only merge into `main` after verification is complete.
- **Dashboard Bundle & Static Demo Synchronization (`app/static/dashboard.js`, `docs/assets/dashboard.js`, `docs/index.html`):**
  - Whenever modifying `app/static/dashboard_modules/*.js`, run `.venv/bin/python scripts/build_dashboard_bundle.py` (automatically writes and verifies both `app/static/dashboard.js` and the GitHub Pages mirror `docs/assets/dashboard.js`).
  - Whenever modifying `app/templates/dashboard.html`, `app/templates/dashboard/{cards,modals}/*.html`, `app/static/dashboard_modules/*.js`, or `app/services/demo_manager.py`, always run `.venv/bin/python scripts/generate_static_demo.py` so the live GitHub Pages preview remains in sync.
- **Documentation & Architecture Synchronization (MANDATORY BEFORE COMMITS):**
  - Before proposing any commit or pushing, ALWAYS verify and update project documentation:
    - Audit `docs/API.md` for any new, modified, or removed REST or webhook endpoints and update high-level endpoint count metrics in `README.md` and `docs/ARCHITECTURE.md`.
    - Audit `docs/ARCHITECTURE.md` to ensure architectural descriptions, service modules, database pragmas, and the directory tree manifest accurately reflect all codebase changes.
    - Audit `CONFIGURATION.md` and `.env.example` to ensure new environment variables are documented both in their topical setup section and in the Section 7 reference table.
    - Run `./scripts/lint_markdown.sh` to guarantee all markdown documents comply with repository standards.
- **Brand & Social Asset Generation:**
  - When modifying logos, taglines, or platform badges, update `scripts/generate_logo_assets.py` and run `.venv/bin/python scripts/generate_logo_assets.py` to regenerate `banner.*`, `social-preview.*`, and `favicon.*`.
- **Version Bumping & Release Protocol:**
  - Adhere strictly to Semantic Versioning (`MAJOR.MINOR.PATCH`).
  - When releasing, bump `APP_VERSION` in `app/main.py`.
  - Update version assertion in `tests/test_dashboard_demo.py:test_dashboard_footer_and_repo_link`.
  - Annotated git tags (`vX.Y.Z`) are cut on `main` only after full test verification.
- **Pull Request Automation (`gh` CLI):**
  - When the user explicitly requests to commit, push, and create a PR, execute the full pipeline autonomously without intermediate stops.
  - In non-interactive subshell environments, dynamically source `GH_TOKEN` from the git credential helper:

    ```bash
    GH_TOKEN=$(printf "protocol=https\nhost=github.com\n" | git credential fill 2>/dev/null | grep '^password=' | cut -d= -f2) gh pr create ...
    ```

---

## 3. Python Environment & Testing

- **Virtual Environment:**
  - The project uses a local virtual environment located at `.venv/`.
  - Python version: 3.12+.
- **Dependencies:**
  - Managed in `requirements.txt`.
- **Test Protocol:**
  - Always run unit tests with:

    ```bash
    .venv/bin/pytest
    ```

  - All tests under `tests/` must pass with 0 failures before completing any code changes or committing. Record browser skips and their reasons explicitly.
  - When adding new features or endpoints, add corresponding unit tests using `pytest` and `httpx.ASGITransport` / `starlette.testclient`.
- **Secret Detection & Leak Prevention Protocol:**
  - Before proposing any commit or pushing, always verify that zero secrets, personal infrastructure hostnames, or tokens are leaked using `gitleaks`:

    ```bash
    docker run --rm -v $(pwd):/path zricethezav/gitleaks:latest detect --source="/path" --verbose
    ```

    or locally via `gitleaks detect`.
  - The GitHub Actions CI workflow (`.github/workflows/ci.yml`) runs `gitleaks-action` on every push and PR to block accidental secret leaks.

---

## 4. Architecture & Code Conventions

- **Asynchronous Network I/O:**
  - FastAPI async route handlers must **never** make blocking network requests.
  - All external requests to Trakt, Plex, or third-party APIs must use `httpx.AsyncClient`.
  - Share the `httpx.AsyncClient` instance across requests with proper FastAPI lifespan startup and shutdown cleanup.
- **Trakt API Resilience:**
  - **Proactive Token Refresh:** Check `created_at` and `expires_in`; refresh tokens within 24 hours of expiration.
  - **401 Retry:** If a request receives a 401 Unauthorized, refresh the OAuth token and retry the request once.
  - **429 Rate Limiting:** Handle Trakt rate limits with exponential backoff and honor the `Retry-After` header.
  - **TV Show Disambiguation:** Extract remake/release years from title strings (e.g., `Show Name (2024)` → title: `Show Name`, year: `2024`) to ensure Trakt maps to the correct show ID.
- **Offline Queue Integration (`queue_manager.py`):**
  - All external synchronization calls to Trakt (`sync_history`, `sync_ratings`, `sync_collection`, `sync_watchlist`) must handle transient errors via `is_temporary_error()` and call `queue_mgr.enqueue(...)`.
  - Any new event type must have a corresponding execution branch in `queue_manager.py:process_queue()`.
- **Watch Together & Multi-User Engine (`household_manager.py`, `user_manager.py`):**
  - Multi-user tokens must be stored in isolated files (`data/tokens/{username}_tokens.json`).
  - `.env` `CO_WATCH_SHOWS` entries must automatically merge with dynamic dashboard entries in `data/cowatch_shows.json` on startup without overwriting.
  - Always return structured eligibility tuples `(eligible: bool, reason: str)` from `check_cowatch_eligibility()` for transparent activity logs.
- **Episode Metadata Scoping:**
  - Never fall back from `show_year` to episode `media.year` when `media_type == "episode"` (air years frequently differ from show premiere years and break catalog matching).
  - Never leak episode-scoped `ids` into `shows[].ids`; respect `ids_scope` (`"auto"`, `"show"`, `"episode"`) across parsers, anime resolution, session polling, and tracker clients.
- **`ROOT_PATH` Subpath Safety:**
  - Route browser requests through `apiFetch` / `appUrl()` rather than raw root-relative paths.
  - Prefix template URLs with `{{ROOT_PATH}}` and verify zero unexpanded placeholders remain in rendered HTML or `sw.js`.
  - Scope auth cookies to `ROOT_PATH or "/"` so subpath deployments stay isolated behind reverse proxies.
- **Media Server Ingestion Defaults (`settings_manager.py`):**
  - All media server webhook listeners (`Plex`, `Jellyfin`, `Emby`) MUST be **disabled by default** on clean installations.
  - Upgrades must detect and preserve existing active servers without activating unused ones.
  - Disabled server listeners must fast-bypass incoming webhook processing immediately.
- **Failure Alert Throttling (`notifier.py`):**
  - When upstream tracker API requests fail (5xx or rate limits) and `NOTIFY_ON_FAILURE` is active, alerts must pass through an in-memory deduplication cooldown (minimum 30 minutes per title) to avoid flooding notification channels.
- **UI Flex Layout & Mobile Safety:**
  - Multi-button action rows (such as card headers, modal footers, and table action cells) must use `display: flex; flex-wrap: wrap; gap: 6px;` rather than `nowrap` or fixed widths to prevent buttons from overflowing or crowding adjacent cells on mobile displays.
- **Holistic Application Design & Feature Integration:**
  - When designing new features or extending architecture, always evaluate the application holistically rather than creating isolated or duplicate components.
  - Integrate new services directly into existing frameworks (e.g., adding trackers into the unified tracker architecture and Multi-Tracker Hub, not creating separate cards or duplicate listings).
  - Continuously audit and update card headers, subtitles, modals, and telemetry descriptions across the codebase so they accurately reflect the true scope (e.g., avoid legacy single-tracker names like "Simkl Integration" when multiple cloud trackers are supported).
- **Settings Hub UI Parity (`.env` Fallback Pattern):**
  - Whenever adding user-facing runtime configuration (schedules, thresholds, alert policies, sync toggles, list sources, or integration options), expose it in the **Settings Hub UI** (`app/services/settings_domains.py`, `app/services/settings_defaults.py`, `app/services/settings_manager.py`, `app/services/settings_migration.py`, `app/templates/dashboard/settings_*.html`, `app/static/dashboard_modules/settings.js`) with `.env` fallback and live runtime reads—plus a manual **Run Now** trigger when the feature is a scheduled job.
  - Only keep process-bootstrap and infrastructure settings `.env`-only (e.g., `SERVER_HOST`, `SERVER_PORT`, `ROOT_PATH`, `LOG_LEVEL`, `DEBUG`, `WEBHOOK_SECRET`, `CONFIG_ENCRYPTION_KEY`, file paths).
- **Admin Authorization & Security Gates:**
  - State-mutating endpoints (`POST`, `DELETE`) and sensitive telemetry endpoints (`/api/logs`, `/api/backup`, `/api/restore`) must check `is_admin_request(request)`.
  - Webhook endpoints must support `Config.WEBHOOK_SECRET` via query parameter `?token=` or header `x-webhook-secret`.
  - Limit media scrobbling to `Config.PLEX_ALLOWED_USERS` when configured.
- **UI & Mobile Responsiveness Conventions:**
  - All dashboard templates (`app/templates/dashboard.html`, `app/templates/dashboard/{cards,modals}/*.html`, `app/templates/auth.html`) and modular frontend scripts (`app/static/dashboard_modules/*.js`) must remain fully responsive on mobile screens (`@media (max-width: 640px)`).
  - Use fluid layouts, touch scrolling (`-webkit-overflow-scrolling: touch`), and touch-friendly button targets.
- **Uvicorn File-Watching Safety:**
  - Do not enable `reload=True` in production or default environments. Saving tokens to disk must not cause Uvicorn to reboot and drop active requests.

---

## 5. Deployment & Operations

- **Auto-Start on Reboot:**
  - Canonical systemd user service defined in `omniscrobble.service` (with `plex-trakt.service` kept as a deprecated compatibility alias).
  - Shell startup wrapper in `start.sh` (must maintain executable permissions `+x`).
  - Uses `%h/omniscrobble` (or `%h/plex-trakt-webhook`) for portable user-home expansion.
- **Automated Upgrades:**
  - Upgrade wrapper in `upgrade.sh` pulls latest `main`, updates dependencies, enables lingering, migrates any legacy `plex-trakt.service` unit, and reloads `omniscrobble.service`.
- **Docker & Containerization:**
  - Multi-stage / hardened `Dockerfile` running as non-root user `appuser`.
  - Persistent data mounted at `./data:/app/data`.
  - Includes a built-in Docker `HEALTHCHECK` targeting `/health`.
- **Continuous Integration & Automated Secret Scanning:**
  - GitHub Actions workflow defined in `.github/workflows/ci.yml`.
  - Runs automated Gitleaks secret scanning on all commits, branches, and PRs.
  - Runs linting and `pytest` on push and pull requests.

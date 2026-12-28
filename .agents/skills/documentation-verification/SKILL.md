---
name: documentation-verification
description: >-
  Audits and synchronizes all project documentation, architecture blueprints,
  REST API specifications, OpenAPI baselines, configuration manuals, and static
  demos before proposing any git commits or closing feature tasks. Use this
  skill whenever code changes are made, before committing, or when asked to
  verify documentation.
---

# Documentation Verification & Synchronization Skill

This skill ensures that project documentation, contracts, and static demos never drift out of sync with code changes, architecture refactorings, or configuration updates.

## When to Run

Execute this verification procedure:
1. **Before Proposing Any Commit**: Whenever code, endpoints, database pragmas, models, services, UI modules, or configuration variables are modified.
2. **Before Bumping Versions or Creating Releases**: To ensure release notes, badges, metrics, and documentation tables match the release.
3. **When Auditing Repository Health**: When the user requests a documentation review or status check.

---

## Verification & Synchronization Checklist

### 1. REST API Specification (`docs/API.md`) & OpenAPI Baseline
- [ ] Inspect any new, modified, or deleted route handlers in `app/routes/*.py` (and bindings in `app/runtime.py` / `app/application.py`).
- [ ] Ensure all new routes are documented in the appropriate functional section of `docs/API.md`.
- [ ] Verify HTTP method, authentication tier (Public, Webhook Secret, Admin), request body schema, and response format.
- [ ] Count total documented endpoints and update high-level metrics in `README.md` and `docs/ARCHITECTURE.md`.
- [ ] If request/response schemas changed, regenerate `docs/baselines/cq0-2026-11-30/openapi.json` via:

  ```bash
  .venv/bin/python scripts/update_openapi_baseline.py
  ```

### 2. Architecture Blueprint & Directory Manifest (`docs/ARCHITECTURE.md`)
- [ ] **Component Layers**: Check that new service engines, parsers, or API clients are described in their appropriate functional layer (Sections 1–7):
  - Ingestion & Routing (`app/routes/*.py`, `app/application.py`, `app/runtime.py`)
  - Normalization & Parsing (`app/plex_parser.py`, `app/jellyfin_parser.py`, `app/emby_parser.py`, `app/media_identity.py`)
  - Business Logic & Dispatch (`app/services/multi_tracker.py`, `app/services/household_manager.py`, `app/services/manual_scrobble.py`, `app/services/incognito_manager.py`, etc.)
  - Client Layer (`app/clients/*`)
  - Persistence & Offline Queue (`app/services/atomic_writer.py`, `queue_manager.py` with SQLite WAL mode, `settings_manager.py`, `user_manager.py`, `incognito_store.py`)
  - Background Workers (`cloud_sync_manager.py`, `reverse_sync_manager.py`, `arr_bridge.py`, `notifier.py`)
  - Observability & UI (`dashboard_renderer.py`, `app/templates/dashboard.html`, `app/templates/dashboard/{cards,modals}/*.html`, `app/static/dashboard_modules/*.js`, `log_manager.py`, `metrics.py`)
- [ ] **Directory Manifest**: Ensure every newly added or removed file in `app/` is reflected in the codebase directory tree manifest.

### 3. Configuration Reference (`CONFIGURATION.md` & `.env.example`)
- [ ] Inspect `app/config.py` for any new or modified environment variables or default value changes.
- [ ] Confirm every new non-bootstrap env var (schedules, thresholds, alert policies, sync toggles, list sources, integration options) has Settings Hub UI parity with `.env` fallback and `settings_migration.py` reload support (marked **Yes** in `CONFIGURATION.md`), or a clear reason to remain `.env`-only.
- [ ] Ensure every new variable is added to `.env.example` with clear comments.
- [ ] Ensure new variables are explained in their topical guide section in `CONFIGURATION.md`.
- [ ] **Exhaustive Reference Table**: Ensure new variables are added to **Section 7: Complete Environment Variable Reference** in `CONFIGURATION.md` with:
  - Exact variable name
  - Default value
  - Data type
  - Runtime Editable status (Yes / No)
  - Clear description

### 4. Feature Guides (`docs/FEATURES.md`) & `README.md`
- [ ] If a major feature or integration is introduced or modified (e.g., Household/Watch Together, Incognito Mode, Two-Way Reconciliation, Content Bridge, Multi-Tracker Hub, Offline Queue, Notifications), ensure `docs/FEATURES.md` and `README.md` reflect the full current scope.
- [ ] Audit headers and badges to ensure legacy single-tracker or single-server terminology is modernized (holistic architecture rule).

### 5. Dashboard Bundle & Static Demo Synchronization
- [ ] If any file in `app/static/dashboard_modules/*.js` was modified:
  - Run `.venv/bin/python scripts/build_dashboard_bundle.py` (writes both `app/static/dashboard.js` and `docs/assets/dashboard.js`).
- [ ] If `app/templates/dashboard.html`, `app/templates/dashboard/{cards,modals}/*.html`, `app/static/dashboard_modules/*.js`, or `app/services/demo_manager.py` was modified:
  - Run `.venv/bin/python scripts/generate_static_demo.py`
  - Verify `docs/index.html` is regenerated and healthy so GitHub Pages stays in sync.

### 6. Unified Quality Gate & Markdown Linting
- [ ] Run the unified CI quality script before proposing a commit:

  ```bash
  ./scripts/check_ci_quality.sh
  ```

  If markdown formatting issues exist, run:

  ```bash
  ./scripts/lint_markdown.sh --fix
  ```

- [ ] Ensure exit code `0` with 0 new lint errors before proceeding to commit.

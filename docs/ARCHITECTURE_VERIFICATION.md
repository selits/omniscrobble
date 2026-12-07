# Architecture Verification & Program Closeout — CQ7

Verification date: **2026-12-07** · Branch: `chore/architecture-verification` · App version: `3.5.0`

This report completes **CQ-036**, **CQ-038**, and **CQ-039** from the Code Quality & Incognito program roadmap by comparing the current repository against the original **CQ0 baseline** ([`docs/CODE_QUALITY_BASELINE.md`](CODE_QUALITY_BASELINE.md), commit `24cdf68`), recording architectural and risk decisions, documenting remaining debt and rollback notes, and confirming release/live-testing boundaries.

> [!IMPORTANT]
> **Live Server Smoke Validation (`CQ-037` / Gate D) Remains Deferred**: Per maintainer instruction, live smoke validation against real Plex, Trakt, Simkl, Sonarr, and Radarr accounts is **not** claimed by this report. Automated unit, contract, integration, Playwright browser, Docker container `/health`, and static verification gates have all passed. Community Beta integrations remain accurately labeled as mock-verified.

---

## 1. Baseline vs. Final Comparison (CQ0 → CQ7)

| Metric | CQ0 Baseline (`24cdf68`, 2026-11-30) | CQ7 Final (2026-12-07) | Delta / Notes |
| --- | ---: | ---: | --- |
| Application Python files (`app/**/*.py`) | 62 | 117 | Modularized into typed routes, cards, adapters, policy & Incognito |
| Physical Python lines (`app/**/*.py`) | 29,028 | 41,796 | Includes full Incognito subsystem + typed domain boundaries |
| `app/main.py` lines | 6,293 | 86 | **-98.6%** (thin ASGI entrypoint + compatibility exports) |
| `app/services/dashboard_renderer.py` lines | 1,311 | 231 | **-82.4%** (typed facade over `dashboard_cards/` + 13 card templates) |
| `app/templates/dashboard/modals.html` lines | 1,096 | 16 | **-98.5%** (manifest over 15 feature modal templates) |
| `app/services/notifier.py` lines | 1,197 | 291 | **-75.7%** (split into preferences, delivery & facade) |
| `app/services/cross_tracker_sync.py` lines | 1,175 | 554 | **-52.9%** (split into `tracker_reconciliation.py`) |
| `app/services/settings_manager.py` lines | 991 | 704 | **-29.0%** (split into defaults, Pydantic domains & migration) |
| `app/services/reverse_sync_manager.py` lines | 968 | 808 | **-16.5%** (split into `server_reconciliation.py`) |
| Ruff `E`/`F`/`I` legacy diagnostics | 5,908 | 447 | **-92.4%** (5,461 diagnostics resolved; 0 new allowed by ratchet) |
| Strict `mypy` checked source files | 0 | 60 | Zero errors across all 60 typed core/route/card/tool files |
| Dashboard JS modules / lint gate | 18 global scripts, no linter | 20 ES modules, ESLint 9 (`0` errors) | Pure-Python graph-validating bundler; zero raw `fetch()` outside `api.js` |
| Dashboard CSS (`dashboard.css` / `dashboard-theme.css`) | 1,014 / 269 lines | 971 / 247 lines | 7 duplicate dark-theme blocks collapsed; 0 dead `.u-*` utilities |
| Automated tests (local Python 3.14.10) | 435 passed, 1 failed, 32 skipped | 1,490 passed, 0 failed, 42 skipped | **+1,055 passing tests** (41 WebKit host-dep skips + 1 Firefox mobile skip) |
| Overall statement coverage | 76.34% | 85.53% | **+9.19 pts** (exceeds 76% floor and 80% roadmap target) |
| `result_normalizer.py` statement coverage | 91.95% | 96.08% | **+4.13 pts** (exceeds 90% floor) |
| OpenAPI surface (`app.openapi()`) | 163 ops / 140 paths | 178 ops / 154 paths / 46 schemas | Additive Incognito & media-binding endpoints; zero breaking changes; 100% in `docs/API.md` |
| Supported Python runtime / CI matrix | 3.10–3.14 (10 jobs/PR, Playwright on 3.12) | 3.12–3.14 (3 jobs/PR, Playwright on 3.13) | Dropped EOL 3.10 & legacy 3.11; aligned with `python:3.13-slim` Docker & server |
| Secret leaks (`gitleaks`) | 0 leaks | 0 leaks | Clean across full git history |

---

## 2. Integrated Verification Matrix (CQ-036)

| Verification Area | Status | Evidence |
| --- | --- | --- |
| Media server ingestion (Plex, Jellyfin, Emby, direct API, thresholds) | Passed | `tests/test_ingestion.py`, `tests/test_media_events.py`, `tests/test_webhook_media.py` |
| Tracker contracts, capabilities, manual/history/rating sync | Passed | `tests/test_tracker_adapters.py`, `tests/test_tracker_adapter_units.py`, `tests/test_cloud_trackers.py`, `tests/test_manual_workflows.py` |
| Reconciliation (two-way server & cross-tracker), loop prevention & retries | Passed | `tests/test_reconciliation_stages.py`, `tests/test_reverse_sync.py`, `tests/test_delivery_outcomes.py`, `tests/test_operations.py` |
| Household accounts, Co-Watch & routing rules | Passed | `tests/test_cowatch_household.py`, `tests/test_dashboard_auth_manager.py`, `tests/test_accounts.py` |
| Incognito mode (global/personal pause, session skip, restart, Plex finished-card parity, backfill/export/replay isolation) | Passed | `tests/test_incognito_api.py`, `tests/test_incognito_manager.py`, `tests/test_viewing_eligibility.py` |
| Authentication, CSRF, cookie policies & SSR/card HTML escaping | Passed | `tests/test_dashboard_view.py`, `tests/test_dashboard_templates_and_cards.py`, `tests/test_settings_security.py` |
| Backups, snapshot rotation, schema compatibility & persistence rollback | Passed | `tests/test_recovery_routes.py`, `tests/test_settings_domains.py`, `tests/test_construction_failures.py` |
| Dashboard browser UI, responsive viewports & axe-core accessibility | Passed | `tests/test_dashboard_playwright.py` (Chromium & Firefox locally; Chromium/Firefox/WebKit on GitHub CI Python 3.13) |
| Static GitHub Pages demo (`docs/index.html`, `docs/assets/*`) | Passed | `scripts/generate_static_demo.py`, `tests/test_dashboard_demo.py` |
| Docker container (`Dockerfile` `python:3.13-slim`, non-root `appuser`, `/health`) | Passed | `docker build` with `--require-hashes` + in-container `curl -fsS http://localhost:8080/health` returned HTTP 200 `{"status":"healthy"}` |
| Shell scripts & systemd deployment assets | Passed | `bash -n start.sh upgrade.sh scripts/test_local.sh scripts/lint_markdown.sh`; executable bits verified on `start.sh` and `upgrade.sh`; `plex-trakt.service` and `docker-compose.yml` reviewed |
| Live provider smoke tests (`CQ-037`: Plex, Trakt, Simkl, Sonarr, Radarr) | Deferred | Explicitly deferred by maintainer; Gate D release sign-off remains open until live smoke validation completes |

---

## 3. Architectural & Risk Decisions

1. **Python 3.12+ Runtime Floor & CI/Docker Alignment**:
   - Raised minimum supported Python from `3.10+` to **`3.12+`** (Python 3.10 reached EOL in October 2026).
   - Trimmed `.github/workflows/ci.yml` to `["3.12", "3.13", "3.14"]` with full Playwright/ESLint/Markdown/coverage on **`3.13`** (matching the `python:3.13-slim` Docker image and production server runtime) and filtered `push:` to `branches: [ main ]` so PRs run 3 CI jobs instead of 10.
   - Updated `CompatibilityManager.PYTHON_MINIMUM` (`(3, 12)`) so `/api/health/recovery` reports the accurate floor.
2. **Jinja2 Autoescaping Decision Gate (CQ-033)**:
   - Evaluated Jinja2 migration and **retained** stdlib component/card templates (`app/templates/dashboard/modals/*.html`, `app/templates/dashboard/cards/*.html`) paired with centralized escaping (`app/services/dashboard_cards/html_utils.py`) and XSS regression tests (`tests/test_dashboard_templates_and_cards.py`).
   - Rationale: avoids adding Jinja2/MarkupSafe production dependencies and lockfile churn while delivering equivalent escaping guarantees and zero-overhead static demo parity.
3. **Frontend Tooling Decision Gate (CQ-035)**:
   - Added dev-only **ESLint 9** (`eslint.config.mjs`, `npm run lint:js`) enforcing `no-undef`, `no-unused-vars`, and `no-restricted-globals: fetch` outside `api.js`.
   - Kept **vanilla ES modules + pure-Python stdlib bundler** (`scripts/build_dashboard_bundle.py`) and deferred TypeScript, Vite, React, Vue, and Tailwind so normal and Docker deployments never require Node.js.
4. **Compatibility & Privacy Preservation**:
   - Preserved existing persistence formats, `.env` keys, `DashboardRenderer` facade, and legacy compatibility imports (`app/main.py`).
   - Media server webhook listeners remain disabled by default on clean installations.

---

## 4. Remaining Debt & Follow-Up Candidates

- **Residual `app/runtime.py` size (4,923 lines)**: HTTP routing, view gathering, media events, manual workflows, recovery diagnostics, and lifecycle ownership have been extracted into typed modules, while runtime wiring and legacy glue remain in `app/runtime.py`. Further extraction is optional and low-risk post-release.
- **Residual Ruff legacy baseline (447 diagnostics)**: Down 92.4% from 5,908; remaining items are confined to older untouched files and blocked from growing by `scripts/check_quality.py`.
- **Whole-app `mypy` coverage**: Strict `mypy` covers 60 high-value core/route/card/tool files; legacy API clients and `app/runtime.py` remain outside strict mode.
- **Inline `onclick=` HTML handlers**: Exported dashboard functions remain bridged onto `window` for inline HTML handlers and Playwright test hooks (`allEvents` / `currentDebugWebhooks` property shims).
- **Local WebKit host dependencies**: On local Linux hosts without WebKit system libraries, 41 WebKit Playwright tests skip with an explicit reason; GitHub Actions CI (`ubuntu-latest`, Python 3.13) exercises Chromium, Firefox, and WebKit on every PR.

---

## 5. Deferred Tasks & Rollback Notes

### Deferred Tasks

- **CQ-037 / Gate D live smoke tests**: Execute against dedicated/approved Plex, Trakt, Simkl, Sonarr, and Radarr accounts when ready, verifying active playback, Incognito pause/skip/resume, Co-Watch, reconciliation, and Arr watchlist sync before cutting a release tag.

### Rollback Notes

- All phases landed as discrete, self-contained PRs on `main` (`#85` Incognito I1–I4, `#86` Incognito I5/I6 & docs, `#87` CQ-030 API helper, `#88` CQ-031 ES modules & pure-Python bundler, `#89` CQ-032–035 UI primitives/templates/CSS/ESLint, plus Phase 7 verification).
- Any frontend phase can be reverted independently via `git revert` without database migrations because `data/settings.json`, `data/events.json`, `data/queue.db`, and `data/incognito.db` schemas remained backwards-compatible throughout Phases 6–7.
- Backups created via `/api/backup` or local snapshots (`data/backups/`) support non-destructive preview (`/api/restore/preview`) prior to restoring state.

---

## 6. Release Version & Tag Protocol Check (`AGENTS.md`)

Confirmed against current `AGENTS.md`:

- No version bump or git tag is cut by this verification PR (`APP_VERSION` remains `3.5.0`).
- When ready to cut the next release (after `CQ-037` live smoke validation):
  1. Bump `APP_VERSION` in `app/main.py` following Semantic Versioning (`MAJOR.MINOR.PATCH`).
  2. Update the version assertion in `tests/test_dashboard_demo.py:test_dashboard_footer_and_repo_link` and regenerate `docs/index.html`.
  3. Run `./scripts/test_local.sh` and merge the release PR into `main`.
  4. Cut an annotated git tag (`git tag -a vX.Y.Z -m "Release vX.Y.Z"`) on `main` only after full verification and explicit maintainer approval.

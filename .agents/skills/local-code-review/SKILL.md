---
name: local-code-review
description: >-
  Runs the project-specific pre-PR local code review checklist for Omniscrobble,
  covering privacy scrubbing, ROOT_PATH subpath compliance, Incognito and
  eligibility invariants, episode metadata scoping, contract/asset sync, and
  CI quality gate parity. Use before committing, opening a PR, or when asked
  for a local code review.
---

# Local Code Review Skill

Execute this 6-point checklist against `git diff main...HEAD` (or staged/working changes) before recommending a commit or PR.

## Checklist

### 1. Privacy & Placeholder Scrub
- [ ] Zero real mediaserver/server hostnames, personal domain names, assigned high-range ports, usernames, tokens, or local reverse-proxy paths appear in code, docs, fixtures, or tests.
- [ ] Only generic placeholders are used (`<your-server-ip-or-domain>`, `<PORT>`, `your_trakt_client_id_here`, `example.test`).
- [ ] No sensitive/runtime files are staged or untracked (`.env`, `*.env`, `trakt_tokens.json`, `data/*`, `data/notification_incidents.db`, `data/incognito.db`).
- [ ] New log emissions pass through `log_mgr.sanitize_line()` and never leak `?token=`, Bearer tokens, or private Incognito titles/IDs.

### 2. `ROOT_PATH` Subpath Compliance
- [ ] Browser JS calls go through `apiFetch` / `appUrl()` — no raw root-relative `fetch('/api/...')` or unprefixed `EventSource` paths.
- [ ] HTML templates and `sw.js` prefix paths with `{{ROOT_PATH}}` / `{root_path}` and emit zero unexpanded `{{ROOT_PATH}}` placeholders.
- [ ] Auth/session cookies use `ROOT_PATH or "/"` for `path`.

### 3. Incognito & Eligibility Invariants
- [ ] Incognito store failures fail closed (do not silently scrobble private viewing).
- [ ] Sticky eligibility decisions and one-time override boundaries remain intact across webhooks, manual scrobbles, recovery, and backups.
- [ ] Private titles, media IDs, and partner metadata never leak into public endpoints or unmasked non-admin dashboard views.

### 4. Episode Metadata Scoping
- [ ] Parsers, polling, anime resolver, and tracker clients never fall back from `show_year` to episode `media.year` when `media_type == "episode"`.
- [ ] Episode-scoped `ids` never leak into `shows[].ids`; `ids_scope` (`"auto"`, `"show"`, `"episode"`) is respected on both Trakt and Simkl payloads.

### 5. Contract & Asset Sync
- [ ] If `app/static/dashboard_modules/*.js` changed: `app/static/dashboard.js` and `docs/assets/dashboard.js` are rebuilt and byte-identical via `scripts/build_dashboard_bundle.py`.
- [ ] If templates, dashboard JS, or `demo_manager.py` changed: `docs/index.html` is regenerated via `scripts/generate_static_demo.py`.
- [ ] If API endpoints or schemas changed: `docs/API.md` and `docs/baselines/cq0-2026-11-30/openapi.json` (`scripts/update_openapi_baseline.py`) are updated.
- [ ] Review `docs/ARCHITECTURE.md`, `CONFIGURATION.md`, and `.env.example` if modules or env vars changed.
- [ ] Evaluate new `app/config.py` environment variables for Settings Hub UI parity (with `.env` fallback, `settings_migration.py` reload support, and live runtime reads) rather than leaving user-facing runtime settings `.env`-only.

### 6. Quality Gate Parity & Test Status
- [ ] Run `./scripts/check_ci_quality.sh` and confirm exit code `0`.
- [ ] Confirm targeted and/or full `.venv/bin/pytest` results (explicitly listing any host browser skips and why).
- [ ] Confirm `gitleaks` reports 0 leaks.
- [ ] Report findings grouped by severity (`Critical`, `High`, `Medium`, `Low`, `Nits`) with clickable `file://` links.

### 7. Adversarial Edge-Case & Failure-Mode Probes
When reviewing code written in the same session, **delegate an independent read-only diff review to a fresh `research` subagent** so confirmation bias doesn't mask defects, and explicitly probe these failure modes:
- [ ] **Fail-Closed Auth & Disclosure**: Verify mutating webhook handlers fail closed when `WEBHOOK_SECRET` is unset (unless `ALLOW_OPEN_ADMIN=true`) and never return internal list names, item IDs, or private metadata in webhook responses.
- [ ] **Viewing Policy & Incognito**: Verify every completion-triggered side effect checks `result.get("status") != "skipped"` and rechecks `eligibility.live_viewing(parsed).eligible` before external lookups or mutations.
- [ ] **Multi-User & Identity Matching**: Verify linked-account flows resolve `user_mgr.get_client(parsed.username)` rather than defaulting to the primary account; prefer `parsed.show_ids` for episode-level show matching; and require verified normalized title + year matches on search fallbacks.
- [ ] **Upstream Outage Reporting**: Verify user-triggered sync/import actions pass `raise_on_error=True` (or equivalent) so upstream 5xx/network failures report `error`/`partial` instead of silently returning `ok` with stale caches or empty lists.
- [ ] **Timezone Determinism**: When demo code or templates change, run `TZ=Pacific/Auckland .venv/bin/python scripts/generate_static_demo.py --check` to catch naive `datetime.fromtimestamp()` calls.
- [ ] **Degraded UI State**: When a form references a previously saved integration option that may later be disabled, verify the form preserves the current value and omits unchanged restricted fields on save.
- [ ] **Endpoint Count Parity**: When routes are added or removed, verify totals match across `docs/API.md`, `README.md`, and `docs/ARCHITECTURE.md`.

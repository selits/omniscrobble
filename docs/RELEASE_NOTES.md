# Release Notes

## v4.8.0 (2026-12-31)

### Added

- **Sonarr & Radarr Acquisition Defaults in Settings Hub:** Exposed Default Root Folder and Default Quality Profile selectors for Sonarr and Radarr under **Settings → Automation & Arrs** (pre-populated before async fetch so early saves cannot wipe saved values, with `Auto` clearing support) and wired `ArrBridgeManager` watchlist sync (including `items_summary.search_triggered`), status, and the Add modal's **Search immediately** checkbox to read live Settings Hub defaults with `.env` fallback.
- **Content Bridge Per-Source Folder & Profile Overrides:** Added root folder and quality profile override pickers to the Content Bridge List Sources row, merging profile labels when Radarr and Sonarr share numeric IDs.
- **Add Modal Tags, Minimum Availability & Deep Links:** Extended `/api/arr/config` with `tags` and `search_on_add`, extended `POST /api/arr/add` with `tags`, Radarr `minimum_availability` (`released`, `inCinemas`, `announced`), and sanitized `item_url` (`Open in Radarr/Sonarr ↗` links).
- **Interactive Release Picker (`GET /api/arr/releases`, `POST /api/arr/releases/grab`):** Added admin-gated release browsing and CSRF-protected grabbing directly inside the Add modal (and for already-added items via admin-scoped `library_id` in `/api/arr/lookup`), with sort (`best`, `seeders`, `size_asc`, `size_desc`, `cf_score`), Max GB, Min seeders, Hide rejected, and Sonarr Season filters, stale-request race guarding, and full static demo parity.

### Fixed

- **Hardened *Arr Integration & Docs Parity:** Restricted internal `library_id` in `/api/arr/lookup` to admins, stripped userinfo/query/fragment and URL-encoded slugs in `item_url`, sanitized exception logging (`type(e).__name__` / `exc.__class__.__name__`), validated `season_number >= 0`, and updated documented endpoint counts to **228** operations across **192** paths.

## v4.7.0 (2026-12-31)

### Added

- **Actionable Up Next, Upcoming Drop Alerts, 1-Click Fix Match & Prometheus Labels (#178):** Added low-cardinality Prometheus counters (`omniscrobble_tracker_dispatches_total`, `omniscrobble_webhook_ingestions_total`), 1-click Fix Match prefill from the Webhook Inspector, All/Co-Watch/Solo filtering with inline mark-watched and admin-scoped hide/restore (`POST /api/up-next/hide`, `/unhide`) on the Up Next card, and opt-in `NOTIFY_ON_UPCOMING_DROPS` alerts with manual `POST /api/up-next/check-alerts`.
- **SQLite `events.db` EventStore (#179):** Added versioned WAL-mode SQLite storage (`app/services/event_store.py`, `EVENTS_SCHEMA_VERSION=1`, `0o600`) with idempotent migration from `data/events.json`, indexed queries, and backup/restore parity.
- **Trakt-Optional Primary Mode, Post-Watch *Arr Hygiene & Letterboxd CSV Import (#180):** Added `PRIMARY_TRACKER` (`auto | trakt | simkl | anilist | mal | tmdb | letterboxd`), opt-in Radarr/Sonarr post-watch unmonitoring and tagging (`POST_WATCH_UNMONITOR_RADARR`, `POST_WATCH_UNMONITOR_SONARR_ENDED`, `POST_WATCH_RADARR_TAG`, `POST_WATCH_SONARR_TAG`), and RFC-4180 Letterboxd CSV import with preview, deduplication, UTF-8 BOM/lowercase header handling, and real `EligibilityPolicy` Incognito enforcement (`POST /api/letterboxd/import-preview`, `/import`).
- **First-Run Setup Wizard, Monthly/Annual Wrapped, Encrypted Backup UI & Beta Self-Test (#181):** Added `GET /api/onboarding/status` and dismissible `#card-first-run-wizard` for clean admin installs, auth-gated `GET /api/analytics/wrapped` (with `unscrobble` cancellation, streak/peak stats, and accessible `#wrapped-modal`), custom-window/per-member `POST /api/notifications/digest` (`days`, `profile`), header-based `X-Backup-Passphrase` support for `POST /api/backup/snapshots` and backup card downloads, and non-destructive `POST /api/diagnostics/self-test` across Jellyfin, Emby, AniList, MAL, TMDb, and Letterboxd with full bundle redaction.

### Changed

- **Core Modularization (#179):** Extracted `cowatch_dispatch.py` and `watch_list_actions.py` from `app/runtime.py`, split `playback_manager.py` into `playback_manual.py` and `playback_plex.py`, and split `settings.js` into `settings_notifications.js`, `settings_reconcile.js`, `settings_rules.js`, and `settings_trackers.js` (25 dashboard modules).

## v4.6.0 (2026-12-30)

### Added

- **Watch List Lifecycle Automation (#175):** Added global defaults (`WATCH_LISTS_AUTO_REMOVE_ON_FINISH`, `WATCH_LISTS_AUTO_REMOVE_ON_ARR_DELETE`) in **Settings Hub → Automation & Arrs** with `.env` fallback, plus per-list `inherit` / `on` / `off` overrides and `auto_add_from_arr` (`none` / `sonarr` / `radarr` / `both`). Completed movies and truly ended, fully watched TV shows/anime are automatically removed from eligible lists (scoped to the viewing user with `editor` permission checks, `show_ids` precedence, verified Trakt search fallbacks, and Incognito / viewing policy guards).
- **Sonarr & Radarr Webhook Sync & Availability Updates (#175):** Extended `/sonarr` and `/radarr` webhooks to handle `SeriesAdd`, `SeriesDelete`, `MovieAdded`, and `MovieDelete` (fail-closed when `WEBHOOK_SECRET` is unset, returning minimal `updated_count` summaries) and automatically sync `in_library` / `available` availability across all Watch Lists on add and download events without downgrading `available`.
- **One-Click Import from `*Arr` (#175):** Added admin-gated `POST /api/watch-lists/{list_id}/import-arr` and dashboard UI with optional tag filtering, skip-watched filtering, cross-type `tv`/`anime` ID deduplication, batched persistence, and explicit `ok` / `partial` / `error` outage reporting.
- **Automated Static Demo Freshness & Parity Checks (#175):** Added a deterministic UTC clock and `--check` mode to `scripts/generate_static_demo.py` (wired into `./scripts/check_ci_quality.sh`), updated demo mocks for recent Settings Hub and API features, and added `tests/test_static_demo_parity.py`.

### Fixed

- **Multi-Tracker Hub Card Layout (#175):** Switched `.hub-tracker-item` cards to a 2-row vertical flex layout so tracker names and descriptions no longer truncate or wrap behind status badges.
- **UTC Demo Timestamps & Degraded Automation UI (#175):** Made `DemoManager` timestamps UTC-aware for timezone determinism and preserved disabled `auto_action` selections when editing unrelated Watch List automation rules.

## v4.5.1 (2026-12-28)

### Added

- **Settings Hub UI Parity for Queue Safety Check & Keep-Safe Sync (#173):** Exposed `queue_stalled_pending_minutes`, `queue_safety_check_time`, and `queue_safety_check_timezone` in **Settings Hub → Notifications**, and all `keep_safe` options (`enabled`, `label`, `source_type`, `list_slug`, `list_username`, `mdblist_url`, `sync_time`, `sync_timezone`) plus a **Run Sync Now** button in **Settings Hub → General** with full `.env` fallback, reload migration, and live runtime updates (no restart required).
- **Manual Keep-Safe Sync Endpoint (#173):** Added admin-gated `POST /api/keep-safe/sync` (with `?demo=true` preview).
- **Strict Timezone Validation (#173):** Validated non-empty IANA timezone overrides with `ZoneInfo` (returning `422` on typos instead of silently falling back to `UTC`).

## v4.5.0 (2026-12-28)

### Added

- **Pre-Deletion Queue Safety Checks & Configurable `LOG_LEVEL` (#170):** Added `LOG_LEVEL` (loaded before `logging.basicConfig()`), `QUEUE_STALLED_PENDING_MINUTES`, `QUEUE_SAFETY_CHECK_TIME`, and `QUEUE_SAFETY_CHECK_TIMEZONE`. Extended admin-gated `GET /api/health/details` (`queue` block) with `pending_count`, `failed_count`, `stale_pending_count`, `oldest_pending_age_minutes`, and Incognito-filtered, masked, and sanitized `failed_items`. Extended queue-stalled alerting for stale pending items and a once-per-day IANA-timezone safety check that bypasses the regular alert cooldown.
- **Playback Origin Reconciliation (`source_type`) (#170):** Added `classify_event_source_type()` (`stream` vs `manual_reconcile` vs `null`) using `PlaybackManager` session presence plus server/event/action context, whitelisted `source_type` in `project_dashboard_activity()`, added `?source_type=` filtering to `GET /api/events`, and added `Stream` / `Reconciled` badges and origin filter chips in the dashboard.
- **Keep-Safe Plex Label Sync (#170):** Added `PlexApiClient.get_shows()` and `update_show_labels()` (preserving existing labels and handling final-label removal) plus `KeepSafeSyncManager` reusing `list_sources.py` (`trakt_list`, `trakt_watchlist`, `simkl_watchlist`, `mdblist_url`) with outage/empty-list abort guards, sanitized error logging, and daily IANA-timezone scheduling.
- **Secondary Tracker Retry Queue Coverage (#170):** Added offline retry queue event types and replay branches for AniList (`update_progress`, `update_rating`), MyAnimeList (`update_progress`, `update_rating`), and TMDb (`sync_rating`, `sync_watchlist`), with `saved_viewing()` Incognito re-checks for queued progress retries and upfront payload validation.

### Fixed

- **Timed Manual Playback Lifecycle & Item Confirmation (#169):** Added timed manual playback tracking, explicit confirmation workflows for uncertain history writes, and stricter episode ID scoping across Trakt and TMDb manual completion flows.

### Changed

- **Tooling & Dependency Maintenance (#165, #166, #171):** Bumped `mypy` to `2.5.0` (resolving 3 new `[no-any-return]` checks), `ruff` to `0.17.8` (regenerating `scripts/ruff_baseline.json` with 0 diagnostics), `playwright` to `>=1.66.1,<2.0.0`, and `actions/upload-pages-artifact` to `5.0.1`.

## v4.4.3 (2026-12-23)

### Fixed

- **Duplicate Completion & Co-Watch Suppression (#163):** Unified viewing slot and alias resolution across `PlaybackManager` and `SessionPollingWorker` (bridging Plex owner account alias `"1"` vs. Plex.tv numeric ID, case-normalized server/player UUIDs, and compatible MediaBrowser `PlaySessionId`s) so one viewing never splits into two active sessions or triggers duplicate primary Trakt, partner Trakt, Simkl history, or Discord completion notifications.
- **Polling Claim & Next-Episode Isolation (#163):** Updated `SessionPollingWorker._scrobbled_keys` to mark keys only after a non-deferred/non-error dispatch (or confirmed claim) and keyed `_completion_claims` per `(slot_key, item)` in memory (preserving v2 `playback_sessions.json` compatibility) so starting the next episode does not evict the prior episode's claim before late terminal events arrive.
- **Reverse-Sync Polling Source Normalization (#163):** Normalized `poll_plex`, `poll_jellyfin`, and `poll_emby` endpoints to canonical server names for multi-server mirroring.
- **Session Polling Test Determinism (#163):** Pinned `playback_mgr._clock` in hybrid webhook/polling progress assertions to eliminate wall-clock rounding flakes.

### Added

- **Completion Suppression Diagnostics (#163):** Added read-only, Incognito-excluded `completion_suppressions` telemetry (counts by `event_origin` and `suppression_reason` plus bounded recent opaque viewing references) to the support diagnostics bundle and documented it in `docs/API.md`.

## v4.4.2 (2026-12-22)

### Added

- **Co-Watch Badges in Up Next & Upcoming:** Added privacy-scoped `Co-Watch` pills to matching shows in both **Up Next** and **Upcoming** (visible to admins and configured Co-Watch partners, never exposing partner usernames).

### Changed

- **Up Next & Upcoming Card Polish:** Improved flex spacing around inline badges, standardized row separators to `•`, and updated the card subtitle to reflect live availability sources.

## v4.4.1 (2026-12-22)

### Changed

- **Availability-Aware Up Next (#161):** Upgraded `UpNextManager` to display the oldest *available* unwatched episode via tiered sources — Plex On Deck (`/library/onDeck`) and Jellyfin/Emby Next Up (`/Shows/NextUp`), then Sonarr `hasFile` minus watched history (handling season rollovers and omitting caught-up shows), falling back to Incognito-filtered activity history. Non-admin member views stay strictly isolated to their own activity.
- **Automated GitHub Releases (#160):** Added a `publish-release` job to `.github/workflows/release.yml` to automatically publish GitHub Releases from `docs/RELEASE_NOTES.md` on version tags after tests and multi-arch container builds pass.

### Fixed

- **Upcoming Calendar Filtering & Radarr Dates (#161):** Filtered unmonitored, already-downloaded (`has_file: true`), and Incognito-excluded items (fail-closed) out of `Upcoming`, and updated `RadarrClient.get_calendar()` to prefer the earliest release date falling inside the requested `[start, end]` window.

## v4.4.0 (2026-12-22)

### Added

- **Persistent Catalog Match Memory & Overrides (#151):** Persistent match override storage (`data/match_overrides.json`), resolution integration before fallback search, and dashboard management UI.
- **Dashboard Runtime Settings Parity (#153):** Exposed runtime configuration controls in Settings Hub with `.env` fallback and source badges so existing `.env` setups remain fully backwards compatible.
- **Tautulli Webhook Ingestion Support (#154):** Added `app/tautulli_parser.py`, `/webhook/tautulli` and `/tautulli` endpoints, `TAUTULLI_ENABLED=false` default, Settings Hub listener/template, and full downstream parity (Incognito, activity, decision trace).
- **Trakt-Independent Simkl Reconciliation & Anime Cross-Sync (#155):** Added `server_to_simkl` library reconciliation and direct `trakt_to_anilist`, `simkl_to_anilist`, `trakt_to_mal`, and `simkl_to_mal` cross-tracker sync modes with serial pacing and Simkl-only execution.
- **Up Next & Upcoming Releases Dashboard Card (#156):** Added `GET /api/up-next`, 5-minute cached Sonarr/Radarr calendar fetching, and the responsive Up Next / Calendar dashboard card with `mask_private` short-circuiting and Demo Mode parity.
- **Custom Trakt Lists, Simkl Watchlist & MDBList Content Bridge (#157):** Added SSRF-safe multi-source Content Bridge list ingestion (`trakt_watchlist`, `trakt_list`, `simkl_watchlist` including movies/shows/anime, and HTTPS-only `mdblist_url` with DNS offload and 2 MiB size cap), per-source `*Arr` routing/tags, and admin-gated `/api/arr/sources` CRUD + UI.

### Changed

- **CI & Test Performance (#152, #158):** Added `pytest-xdist` parallel unit execution (`-n auto` in CI and release workflows), Playwright browser caching with 3-tier WebKit dependency fallback, and split `build`/`deploy` jobs in `.github/workflows/deploy-pages.yml` to prevent GitHub Pages artifact indexing races.

## v4.3.2 (2026-12-22)

### Changed

- **100% Strict `mypy` Coverage Across `app/` (`123 → 124` Source Units):** Typed all remaining functions, methods, and closures in `app/runtime.py`, resolved `ProductionRuntime.ParsedMedia` class-attribute annotation shadowing, added `app/runtime.py` to `[tool.mypy] files`, and deleted the final `[[tool.mypy.overrides]]` (`follow_imports = "silent"`) block from `pyproject.toml`. Zero blanket `# type: ignore` or `# noqa` comments added.
- **OpenAPI Contract Baseline Updated:** Regenerated `docs/baselines/cq0-2026-11-30/openapi.json` to match newly annotated route handler return types in `app/runtime.py`.

### Fixed

- **FastAPI `Request` Parameter Annotation:** Updated `search_media_endpoint` in `app/runtime.py` from `request: Request = None` to required `request: Request` (preventing FastAPI/Pydantic from rejecting `Request | None` as a response/query field type).
- **Runtime Type Narrowing:** Fixed `AniListClient` vs `MyAnimeListClient` rating type narrowing (`isinstance(client, AniListClient)`), `COOKIE_SAMESITE` literal narrowing, and `None`-safe `int()` guards on watch-list TMDb ID lookups.

## v4.3.1 (2026-12-21)

### Changed

- **Ruff Zero-Baseline Paydown:** Cleared all 388 legacy Ruff diagnostics to `0` (`scripts/ruff_baseline.json` reset to 0 entries), added `per-file-ignores` for embedded HTML/JS/SVG template generators (`scripts/generate_static_demo.py`, `scripts/generate_logo_assets.py`), and simplified `scripts/check_ci_quality.sh` to enforce `ruff format --check app/ tests/ scripts/ auth.py` across all 222 Python files.
- **Strict `mypy` Expansion (`65 → 123` Source Units):** Added all remaining `app/clients/`, `app/routes/`, `app/services/`, media parsers (`plex_parser.py`, `jellyfin_parser.py`, `emby_parser.py`), `app/metrics.py`, and `app/main.py` to `[tool.mypy] files` with zero blanket `# type: ignore` comments. Removed legacy non-`app.` fallback imports; `app/runtime.py` is now the sole remaining `follow_imports = "silent"` override.
- **OpenAPI Contract Baseline Updated:** Regenerated `docs/baselines/cq0-2026-11-30/openapi.json` to match newly annotated route handler return types in `app/routes/acquisition.py`, `app/routes/integrations.py`, and `app/routes/reconciliation.py`.

### Fixed

- **Playwright Firefox SSE Checkbox Flake:** Hardened `test_sse_live_activity_refresh_in_browser` and `test_sse_fallback_to_polling_on_stream_error_in_browser` in `tests/test_dashboard_playwright.py` to wait for `networkidle`, visibility, enabled state, and scroll into view before toggling `#auto-refresh-toggle`.
- **`TraktClient.search_movie()` Missing Return:** Added the missing `return []` fallback when a search request fails or returns a non-200 status (previously fell through and returned `None`).

## v4.3.0 (2026-12-21)

### Added

- **Incognito Mode V2 — SQLite Schema v2 (`exclusion_rules` & `pause_schedules`) (#143):** Idempotent v1→v2 migration, atomic CRUD with monotonic timestamps and validated canonical IDs (`imdb`, `tmdb`, `tvdb`, `anilist`, `mal`), IANA timezone validation, and additive backup/restore unioning compatible with v1 archives.
- **Incognito Mode V2 — Custom Pause Durations & Recurring Schedules (#144):** Arbitrary timed pauses (`5`–`1440` minutes) alongside presets and indefinite pause, DST-safe and overnight timezone-aware recurring quiet windows, and read-only status metadata (`active_source`, `active_schedule_name`, `active_rule_count`).
- **Incognito Mode V2 — Full Policy & Retroactive Enforcement (#145):** Wired permanent exclusion rules and recurring schedules into `EligibilityPolicy`, live admission, sticky session decisions, heartbeats/playback cards, queue replay, server/cross-tracker reconciliation, cumulative anime progress, Co-Watch precedence, Letterboxd CSV export, manual override boundaries, activity disclosure, and log-window redaction.
- **Incognito Mode V2 — REST API & Pre-Watch Media Search (#146):** Added 17 authenticated global/personal endpoints for permanent exclusions, recurring schedules, and unified canonical media lookup (`GET /api/incognito/media-search`), enforcing CSRF, verified media-binding gates, strict IDOR isolation (`404`), generic audit trails, and updated OpenAPI baseline.
- **Incognito Mode V2 — Tabbed Dashboard Modal & Demo Parity (#147):** Upgraded the Incognito modal into accessible `Pause`, `Exclusions`, and `Schedules` tabs with custom duration input, pre-watch search, movie/series/episode rules, day-of-week pills, overnight window preview, browser-detected IANA timezone default, 320px mobile responsiveness, and synthetic in-memory demo mode parity.

### Fixed

- **Playback Session Test Reliability (#142):** Relaxed flaky `asyncio.wait_for` timeouts in `tests/test_playback_sessions.py` to prevent transient CI failures under coverage instrumentation.

## v4.2.0 (2026-12-21)

### Added

- **Real-Time SSE Dashboard Push (#123):** Scoped `EventBus` streaming live updates to the dashboard with automatic 30s polling fallback.
- **Opt-In Session Polling Fallback (#124):** Poll active Plex, Jellyfin, and Emby sessions to catch missed or dropped webhooks.
- **Direct Server-to-Server Reconciliation (#136):** Compare and synchronize watched history and ratings directly between configured media servers.
- **1-Click Fix Match & Re-send Modal (#139):** Admin-only activity row action to correct metadata, choose failed/skipped trackers, adjust watched timestamps, and re-send in place without duplicating events.
- **`ROOT_PATH` Subpath Support & Confirmed Trakt Delivery Logging (#137):** Subpath-safe URLs, manifest, service worker, and cookie scoping plus explicit confirmed Trakt delivery logging.
- **DevEx, CI Quality Gate & Agent Skills (#140):** Unified `scripts/check_ci_quality.sh` wired into CI, split fast `pre-commit` / full `pre-push` hooks, automatic `docs/assets/dashboard.js` mirroring, `scripts/update_openapi_baseline.py`, read-only `scripts/smoke_check.py`, modernized `AGENTS.md`, and `.agents/skills/` (`documentation-verification`, `local-code-review`, `release-cut`).

### Changed

- **Unified Tracker State & Opt-In Letterboxd Diary (#135):** Consolidated tracker state handling and made Letterboxd local diary opt-in.
- **Reduced Log Noise (#133):** Quieted noisy cross-tracker and offline queue log messages.
- **Dependency Updates (#132):** Consolidated Dependabot updates and bumped Ruff baseline to `0.17.7`.

### Fixed

- **Collection Policy, Simkl ID Scoping & Incident-Aware Failure Alerts (#125):** Enforced live collection policy, scoped Simkl IDs properly, and added incident-aware failure notifications.
- **Plex Pause Progress Recovery (#134):** Recovered missing Plex pause progress before Trakt delivery.
- **Incognito Visibility Fix (#137):** Ensured Incognito viewing visibility boundaries are preserved correctly.
- **Episode Air-Year Leakage (#138):** Stopped falling back from `show_year` to episode `media.year` across Simkl, Jellyfin/Emby parsers, session polling, and anime resolution.

## v4.1.0 (2026-12-16)

### Added

- **Watch Together for Movies (#93):** Persisted `CO_WATCH_MOVIES` toggle (`data/cowatch_settings.json` with backup/restore support), shared Watch List movie auto-Co-Watch (`WatchListManager.find_shared_movie_list()`), and live per-session Now Playing movie Co-Watch / Solo-Only override (`POST /api/cowatch/session-override`).
- **Diagnostics & Operations (#96, #107, #119):**
  - 1-click redacted diagnostic support bundle export (`/api/diagnostics/bundle`).
  - Visual "Why Didn't This Scrobble?" decision pipeline trace on Activity rows.
  - Webhook Listen Mode in server settings and a per-item Queue Inspector in Operations, with privacy-safe views and admin retry and discard controls.
  - Proactive operational health alerts (token health and stuck/failing queue alerts with cooldowns), opt-in scheduled local backups (`BACKUP_SCHEDULE_*`), and a dismissible first-run setup checklist.
- **Runtime Collection Sync Toggle (#117):** Admin runtime toggle for `SYNC_COLLECTION` persisted in dashboard settings with immediate effect across ingestion paths.
- **Canonical Systemd User Unit (#121):** Added `omniscrobble.service` (`%h/omniscrobble`) with `plex-trakt.service` preserved as a deprecated compatibility alias and automated symlink migration in `upgrade.sh`.

### Changed & Removed

- **Tracker & Stub Pruning (#94):** Retired `/api/relay/status` stub and experimental Kitsu, Serializd, and MDBList integrations to focus on the 6 supported cloud trackers.
- **OmniWrapped Retirement (#117):** Removed OmniWrapped feature, routes, assets, and documentation.
- **Unified Co-Watch & Household Routing (#121):** Unified legacy `CO_WATCH_*` settings and Household rules under `HouseholdManager.evaluate_routing()` and a single Watch Together & Household UI while preserving `.env`, REST API, privacy, and backup/restore compatibility.
- **Backend & Auth Modularization (#118):** Extracted backup, household, and analytics handlers into `app/routes/backups.py`, `app/routes/household.py`, and `app/routes/analytics.py`, and consolidated standalone `/auth*` templates in `app/services/auth_templates.py`.
- **CI Parallelization & Browser Reliability (#95, #121):** Parallelized quality, Python 3.12–3.14 unit, and Chromium/Firefox/WebKit browser CI jobs with session-scoped browser reuse and a 15-minute browser job timeout.

### Fixed

- Enforced effective movie and episode scrobble thresholds across Plex, Jellyfin, Emby, standalone ingestion, tracker dispatch, household routing, and queued live-completion retries.
- Preserved reported playback progress instead of treating a server scrobble signal as 100% completion. When a stop event omits its offset, Omniscrobble can recover progress from a confidently matched active playback session.
- Kept active playback sessions available when an early watched signal is deferred, and withheld Trakt/Simkl stop calls that could mark a watch at their native 80% threshold before a higher Omniscrobble threshold.
- Added threshold status to active playback cards and actual progress/threshold outcomes to decision traces. Explicit manual watched-history actions remain supported.
- Separated measured playback progress from dashboard and heartbeat
  estimates, and applied the current threshold to manual queue flushes and
  rounded primary Trakt stop requests.
- Reused the matched session's last measured position for tracker starts
  when a resume omits its position. An explicit zero still starts at zero.
- Retained measured position and runtime changes from deferred watched
  signals so a later stop with missing playback data uses the updated progress.
- Kept skipped playback hidden across restarts, suppressed duplicate starts
  after completion, and retained runtime updates from repeated transitions.
- Allowed a later completion after a definite Trakt-only rejection. When a
  watch also goes to another destination, only the rejected Trakt write
  remains available for queue recovery.
- Kept in-flight completion reservations through overlapping stops, and
  reevaluated paused playback when new runtime evidence arrives.
- Hid private webhook attempts from Listen Mode and enabled confirmed
  queue recovery for Trakt completion writes after reauthorization.
- Kept completion reservations until background delivery settles, hid
  retained Listen Mode entries after a session is skipped, and treated
  explicit unmatched Trakt history writes as rejected.
- Retained the completed playback slot until stop to suppress overlapping
  completion and playback events. Simkl receives scrobble calls from player
  events without synthetic heartbeat starts.
- Preserved missing positions and known offsets when parsing Jellyfin and
  Emby webhooks, so a matching session can supply only the missing evidence.
- Selected one watched-history operation per live Trakt or Simkl
  destination, and prevented older paired Trakt queue entries from
  replaying after the companion succeeded or may have written history.
- Saved Simkl resume progress after below-threshold stops and raised the
  provider-side completion minimum on new starts. Activity entries with
  missing episode coordinates now display the reported title.
- **Canonical Notification URL Resolution (#98):** Validated `EXTERNAL_URL` configuration with safe manual instructions when unconfigured rather than emitting broken localhost links.
- **Security, Privacy, Queue & Backup Hardening (#110–#116):** Strengthened account isolation and dashboard privacy masking, enforced Incognito policy on queue admission and retries, guarded reconciliation against incomplete or stale snapshots, validated backup archives and restore safeguards, enforced 1 MiB webhook payload and capture limits, and refined tracker auth diagnostics.
- Prevented duplicate GitHub Pages deployment artifacts on workflow reruns (#120).

### Known Limitations & Verification Notes

- Automated unit, integration, and Playwright browser tests validate playback replay, threshold enforcement, delivery recovery, backup/restore, and account isolation. Live server smoke validation against dedicated Plex, Trakt, Simkl, and Discord accounts remains deferred by the maintainer and has not been claimed as live-verified for this release.
- For investigation details and threshold validation steps, see [PLAYBACK_SESSION_INVESTIGATION.md](./PLAYBACK_SESSION_INVESTIGATION.md) and [SCROBBLE_THRESHOLD_VALIDATION.md](./SCROBBLE_THRESHOLD_VALIDATION.md).

# Release Notes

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

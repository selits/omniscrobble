# Omniscrobble REST API Specification

This document provides the complete API reference for **Omniscrobble**, including HTTP methods, paths, authorization requirements, payload structures, and sample responses.

The application registers **230 method/path operations across 194 unique paths**. This count includes compatibility aliases and asset endpoints, and excludes FastAPI's automatic documentation/schema routes. Query parameters do not count as separate paths.

<p align="center">
  <a href="../README.md"><b>Overview</b></a> •
  <a href="../CONFIGURATION.md"><b>Configuration Guide</b></a> •
  <a href="../DEPLOYMENT.md"><b>Deployment Guide</b></a> •
  <a href="API.md"><b>API Reference</b></a> •
  <a href="https://selits.github.io/omniscrobble/"><b>Live Demo</b></a>
</p>

---

## 📑 Table of Contents

1. [Authentication & Security](#1-authentication--security)
2. [Web UI & Telemetry Endpoints](#2-web-ui--telemetry-endpoints)
3. [Media Server Webhook Ingestion](#3-media-server-webhook-ingestion)
4. [Admin Session & Authorization](#4-admin-session--authorization)
5. [Activity Feed, Playback & System Logs](#5-activity-feed-playback--system-logs)
6. [Manual Scrobbling, Standalone Players & Trakt Watchlist](#6-manual-scrobbling-standalone-players--trakt-watchlist)
7. [Offline Queue & Disaster Recovery](#7-offline-queue--disaster-recovery)
8. [Watch Together & Household Multi-Tenancy](#8-watch-together--household-multi-tenancy)
9. [Two-Way Media Server Reconciliation & Background Cloud Sync](#9-two-way-media-server-reconciliation--background-cloud-sync)
10. [Content Bridge (*Arr Automation)](#10-content-bridge-arr-automation)
11. [Multi-Tracker Hub (6 Trackers)](#11-multi-tracker-hub-6-trackers)
12. [Cross-Tracker Reconciliation](#12-cross-tracker-reconciliation)
13. [Runtime Settings Hub](#13-runtime-settings-hub)
14. [Synthetic Webhook Testing](#14-synthetic-webhook-testing)
15. [Diagnostics & Webhook Debugger](#15-diagnostics--webhook-debugger)
16. [Personal Analytics](#16-personal-analytics)
17. [Shared and Personal Watch Lists](#17-shared-and-personal-watch-lists)

---

## 1. Authentication & Security

Omniscrobble utilizes a multi-level access control model based on `WEBHOOK_SECRET`:

| Level | Description | How It Is Provided |
| --- | --- | --- |
| **Public** | Open read-only telemetry, PWA assets, and status feeds. | No credentials required. |
| **Webhook Secret** | Secures incoming media server webhooks from unauthorized external callers. | Query parameter `?token=<SECRET>` or HTTP Header `x-webhook-secret: <SECRET>`. |
| **Admin Authorization** | Required for state-mutating endpoints, configuration changes, backups, and live logs. | Cookie `admin_token=<SECRET>` (obtained via `/api/admin/unlock`), local admin session, or header `x-webhook-secret: <SECRET>`. Cookie-authenticated mutations require matching `X-CSRF-Token` and `csrf_token` cookie. Query tokens are reserved for webhook ingestion. |
| **Household Account** | Profile-scoped activity, analytics, and personal tracker connections. | Admin-created local account at `/login`; sessions are held in memory, expire after 12 hours, and use an HttpOnly session cookie plus CSRF cookie. |

> [!NOTE]
> When `WEBHOOK_SECRET` is not set in `.env`, administrative endpoints fail closed by default and deny access unless `ALLOW_OPEN_ADMIN=true` is explicitly enabled for local-only development. Sessions utilize configurable `COOKIE_SAMESITE` policies (default: `lax`).

Local household accounts are enabled only when `WEBHOOK_SECRET` is configured. Create and manage accounts through the dashboard Accounts modal or the admin account API. Members use My account to connect their own Trakt, Simkl, AniList, and MyAnimeList profiles and can sign out from the header. Account password hashes and bounded audit records are stored under `data/`; active sessions are revoked when an account is disabled or its password changes. Members can view only activity and analytics associated with their local username and can manage tracker credentials for that profile. Global settings, household rules, reconciliation, queue operations, logs, backup/restore, and webhook replay remain admin-only.

---

## 2. Web UI & Telemetry Endpoints

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/account/login`** | `POST` | Public (rate limited) | **Household Sign In**: Verifies a local account, revokes any prior local session, clears any legacy `admin_token` cookie, and sets an HttpOnly session cookie and CSRF cookie. Requires `WEBHOOK_SECRET` to be configured. |
| **`/api/account/logout`** | `POST` | Household Account or Admin (CSRF) | **Sign Out**: Revokes the current local session and clears `dashboard_session`, `admin_token`, and `csrf_token` cookies. |
| **`/api/account/me`** | `GET` | Household Account or Admin | **Current Identity**: Returns username, role, and authentication source; never returns password data. |
| **`/api/account/media-bindings`** | `GET` | Local Account | Lists the current account's Plex, Jellyfin, and Emby bindings. Each entry in `bindings` contains the server type and `verified_at` as Unix seconds. |
| **`/api/account/media-bindings`** | `POST` | Local Account + CSRF | Accepts `server` (`jellyfin` or `emby`), `username`, and `password`. Signs in to the configured server, verifies the identity, and closes the temporary session before saving the binding. Returns `status: bound` and the binding on success, or HTTP 502 if session cleanup fails. Passwords and session tokens are discarded. Each dashboard account can attempt up to 10 upstream sign-ins in a rolling minute across both servers. Further attempts receive HTTP 429 with `Retry-After`. |
| **`/api/account/media-bindings/{server}`** | `DELETE` | Local Account + CSRF | Removes the current account's binding for `plex`, `jellyfin`, or `emby`. Returns `status: unbound` if removed or `status: not_bound` if absent. |
| **`/api/account/media-bindings/plex/pin`** | `POST` | Local Account + CSRF | Starts a Plex PIN flow and returns `authorization_url` for the member to open. |
| **`/api/account/media-bindings/plex/complete`** | `POST` | Local Account + CSRF | Polls the current account's Plex authorization. Returns `status: pending` while a valid PIN waits for authorization, or `status: bound` and the binding once Plex verifies access to the configured server. An expired PIN returns HTTP 410 and requires a new authorization. An upstream polling failure returns HTTP 502. |
| **`/api/admin/accounts`** | `GET` | Admin | **List Household Accounts**: Returns usernames, roles, enabled state, and creation time without password hashes. |
| **`/api/admin/accounts`** | `POST` | Admin | **Create Household Account**: Creates an admin or member account with a password of at least 8 characters. |
| **`/api/admin/accounts/{username}`** | `PATCH` | Admin | **Update Household Account**: Changes role, enabled state, password, or `new_username` (allowing recovery of any legacy `default` account); revokes existing sessions. Renamed usernames are retired and cannot be reassigned. If another enabled account holds a media-server binding on the disabled account, re-enabling returns HTTP 400 and leaves the account unchanged. |
| **`/api/admin/accounts/{username}`** | `DELETE` | Admin | **Delete Household Account**: Removes an account, revokes existing sessions, retires the username, and closes any active personal Incognito pause while preserving prior private decisions. |
| **`/api/admin/tokens/legacy`** | `GET` | Admin | **Inventory Legacy Token Files**: Returns the classified token files in `data/tokens/` and the latest startup inventory. Ambiguous files require explicit reassignment. |
| **`/api/admin/tokens/legacy/reassign`** | `POST` | Admin | **Reassign Legacy Token File**: Explicitly reassigns an ambiguous or legacy token file (`filename`, `target_user`, optional `overwrite`) to a valid named profile. When the inventory reports a `tracker_suffix_collision`, set `tracker` to `trakt` to select the Trakt interpretation or use the tracker shown in the inventory. |
| **`/api/automation/rules`** | `GET` | Admin | **List Event Rules**: Returns ordered rules, the default allow behavior, and precedence policy. |
| **`/api/automation/rules`** | `PUT` | Admin | **Replace Event Rules**: Validates and atomically saves the ordered rule set. Match-all rules and invalid actions or conditions are rejected. |
| **`/api/automation/rules/evaluate`** | `POST` | Admin | **Evaluate Sample Event**: Evaluates the saved rules without dispatching or persisting the sample. Returns the winning rule and conflicts. |
| **`/api/automation/rules/preview`** | `POST` | Admin | **Preview Rule Changes**: Compares current and proposed decisions for one sample event. Does not save rules or dispatch the event. |
| **`/api/automation/review`** | `GET` | Admin | **List Held Events**: Returns pending events eligible for disclosure that matched a review rule, with the rule explanation and no raw webhook payload. |
| **`/api/automation/review/{event_id}`** | `POST` | Admin | Accepts `{"decision":"approve"}` or `{"decision":"reject"}`. Approval rechecks current media filters with the saved evidence before claiming and replaying the event once. Approval bypasses the automation hold. Returns `HTTP 404 Not Found` when Incognito withholds the record, or `HTTP 409 Conflict` when other current rules deny approval or need missing facts. |
| **`/`** | `GET` | Public | **Main Web Dashboard**: Renders the responsive dashboard with public masking or the authenticated viewer's scope. Use the dashboard unlock flow to establish the 30-day HttpOnly admin cookie and CSRF cookie. Both cookies use `Secure` for HTTPS, including HTTPS forwarded by a configured trusted proxy. Cookie-authenticated mutations require CSRF validation. `?demo=true` uses synthetic demo data and does not establish admin login. Responses disable caching. |
| **`/login`** | `GET` | Public | **Household Sign-In Page**: Serves the local account form; authenticated callers receive a 303 redirect to `/`. |
| **`/demo`** | `GET` | Public | **Air-Gapped Demo**: Renders the dashboard in isolated demo mode with mock data. |
| **`/health`** | `GET` | Public | **Healthcheck**: Returns HTTP 200 and `{"status":"healthy"}` for container and uptime probes. |
| **`/api/health/details`** | `GET` | Admin | **Health Details**: Returns tracker authentication and token health, allowlists, thresholds, statistics, queue health summary (`pending`, `pending_count`, `failed_count`, `stale_pending_count`, `oldest_pending_age_minutes`, and privacy-filtered/sanitized `failed_items`), notifications, and uptime. |
| **`/api/health/tokens`** | `GET` | Admin | **Proactive Token Health**: Evaluates expiration windows, renewal lifespans, normalized `auth_state` (`unlinked`, `authenticated`, `refreshable`, `expired`, `reauth_required`), and push alert triggers across Trakt, Simkl, MyAnimeList, and partner accounts. |
| **`/api/health/recovery`** | `GET` | Admin | **Setup, Recovery, and Compatibility Checks**: Returns a read-only, secret-free snapshot of configuration validation, app/Python versions, local data schema versions, tracker authentication/capabilities, listener configuration, webhook authentication, offline queue, notification channels, and worker state. Reports legacy or unsupported local formats and integration versions/reachability only from explicit connection tests. Includes a 24-hour count of webhook authentication rejections by endpoint (bounded to the latest 100 attempts); no request payload, token, or client IP is retained. The webhook check's `next_action` is `webhook_setup` when `WEBHOOK_SECRET` is unset and `webhook` when configured. Worker state comes from this app's live task registry; queue, token-monitor, and heartbeat tasks are required. Configuration-source inspection uses the app's own settings encryption context. Loading the report does not contact external services. |
| **`/api/health/recovery/test`** | `POST` | Admin | **Explicit Integration Reachability Test**: Accepts `{"integration":"plex"}` with one of Plex, Jellyfin, Emby, Sonarr, Radarr, Overseerr, `trackers`, or `notification:<channel>` (`discord`, `telegram`, `ntfy`, `pushover`, `gotify`, `matrix`). Uses saved credentials, sends a test notification for notification channels, and returns only a redacted connected/failed result. The request makes an external connection or sends a test message only when explicitly invoked. |
| **`/api/diagnostics/bundle`** | `GET` | Admin | **Redacted Diagnostic Support Bundle**: Downloads a read-only, secret-free JSON support bundle (`Content-Disposition: attachment; filename="omniscrobble-diagnostics-<timestamp>.json"`, `Cache-Control: no-store`) containing app/Python/OS runtime metadata, validated deployment Git SHA with provenance (`git_sha_source`: `environment`, `git_checkout`, or `unknown`), local database/file schema versions (`queue.db`, `incognito.db`, `notification_incidents_db`, `watch_lists.json`, `settings.json`, `automation_rules.json`, `dashboard_accounts.json`), feature/enablement flags including `sync_collection_info` and `collection_policy_summary`, recovery check snapshot, sanitized `manual_playback` lifecycle counts and opaque correlation events (schema v3, excluding Incognito viewings, titles, IDs, and usernames), redacted failure-alert incident summary (`notification_incidents` with no media titles or usernames), aggregate delivery outcomes by tracker and primary/household scope from visible retained activity, recent Simkl playback/history `item_confirmed` verification records, up to 50 recent redacted outcome records with opaque correlation IDs, exact operation, category, HTTP status, normalized retryability, and operation-aware retry disposition, webhook auth rejection counts, local tracker token health summary (anonymous partner counts only), offline queue status/event-type counts with redacted recent errors (zero queue payloads/titles), and the last 200 sanitized and Incognito-filtered application log lines. Strictly strips tokens, secrets, URLs, hostnames, IP addresses, emails, usernames, configured library names, and path patterns. Supports `?demo=true` to download a synthetic demo bundle without admin access. |
| **`/api/incognito/status`** | `GET` | Admin | **Global Incognito Status**: Returns whether the global viewing pause or an active recurring schedule is in force, its start/expiry timestamps as UTC ISO-8601 values, `active_source` (`"manual"`, `"schedule"`, or `null`), `active_schedule_name`, and `active_rule_count`. `viewing_held` also reports incomplete protection coverage or an unattributed personal pause/schedule that conservatively holds unbound viewing. Does not return private media, owner IDs, or personal pause timestamps. |
| **`/api/incognito/enable`** | `POST` | Admin | **Enable Global Incognito Pause**: Accepts `{"duration_minutes":60}` with any integer between `5` and `1440` minutes (including presets `30`, `60`, `120`, `240`, `480`); `null` means indefinite. Local admin session mutations require CSRF validation. The action is recorded in the dashboard account audit trail without media details. |
| **`/api/incognito/disable`** | `POST` | Admin | **Resume Global Tracking**: Ends the current global pause. Private session decisions, active schedules, and permanent exclusion rules remain protected after resume. Local admin session mutations require CSRF validation; the action is audited without media details. |
| **`/api/incognito/sessions`** | `GET` | Admin | **List Skippable Playback**: Returns active Jellyfin/Emby playback with confirmed session identity and Plex playback with a possible current player/item match. Each entry contains an opaque `session_id`, title, player label, and match confidence. |
| **`/api/incognito/skip-session`** | `POST` | Admin | **Skip Active Playback**: Accepts `{"session_id":"<opaque selection ID>"}`. Returns `{"status":"private"}` after persisting protection and removing the selected playback from Now Playing. Plex matches use only the current player/item pair; a later replay on that player can remain private because Plex webhooks have no session ID. Returns HTTP 409 if playback changed or is no longer eligible. Cookie authentication requires CSRF. Previously sent tracker requests may still complete. |
| **`/api/incognito/exclusions`** | `GET` | Admin | **List Global Permanent Exclusion Rules**: Returns global `movie`, `series`, and `episode` exclusion rules matched by canonical IDs (`imdb`, `tmdb`, `tvdb`, `anilist`, `mal`). Supports `?include_inactive=true`. |
| **`/api/incognito/exclusions`** | `POST` | Admin + CSRF | **Create Global Exclusion Rule**: Accepts `media_kind` (`"movie"`, `"series"`, or `"episode"`), `canonical_ids`, optional `label` (max 160 chars), and `season`/`episode` (required for `"episode"`, disallowed otherwise). Audited generically without titles, labels, or provider IDs. |
| **`/api/incognito/exclusions/{rule_id}`** | `PATCH` | Admin + CSRF | **Toggle Global Exclusion Rule**: Accepts `{"active": true}` or `{"active": false}`. Deactivating preserves prior sticky session decisions so history is never backfilled. Returns HTTP 404 for unknown or non-global IDs. |
| **`/api/incognito/exclusions/{rule_id}`** | `DELETE` | Admin + CSRF | **Delete Global Exclusion Rule**: Removes the rule record while preserving historical sticky session decisions. Returns HTTP 404 for unknown or non-global IDs. |
| **`/api/incognito/schedules`** | `GET` | Admin | **List Global Recurring Pause Schedules**: Returns all timezone-aware global recurring quiet windows (`days_mask` 1..127, `start_minute`/`end_minute` 0..1439, IANA `timezone`, `active`). |
| **`/api/incognito/schedules`** | `POST` | Admin + CSRF | **Create Global Recurring Schedule**: Accepts `name` (max 64 chars), `days_mask`, `start_minute`, `end_minute` (supports overnight windows when `end_minute < start_minute`), IANA `timezone`, and optional `active` (`true`). Audited generically without schedule names. |
| **`/api/incognito/schedules/{schedule_id}`** | `PATCH` | Admin + CSRF | **Update Global Recurring Schedule**: Partially updates or toggles a global schedule. Rejects empty payloads and equal start/end minutes with HTTP 422. Returns HTTP 404 for unknown or non-global IDs. |
| **`/api/incognito/schedules/{schedule_id}`** | `DELETE` | Admin + CSRF | **Delete Global Recurring Schedule**: Deletes a global schedule record. Returns HTTP 404 for unknown or non-global IDs. |
| **`/api/incognito/personal/status`** | `GET` | Local Account | Returns the signed-in account's personal pause state, global pause state, protection coverage, `active_source` (`"manual"`, `"schedule"`, or `null`), `active_schedule_name`, `active_rule_count`, and whether a verified media identity is required. If the protection database is unavailable, `active` and `global_active` are null and `viewing_held` is true. |
| **`/api/incognito/personal/enable`** | `POST` | Local Account + CSRF | Starts a timed (`5`–`1440` min) or indefinite pause for the signed-in account. Requires at least one verified media-server binding. |
| **`/api/incognito/personal/disable`** | `POST` | Local Account + CSRF | Resumes only the signed-in account's personal pause; global pauses, active schedules, exclusion rules, and private session decisions remain in effect. |
| **`/api/incognito/personal/sessions`** | `GET` | Local Account | Lists confirmed active Jellyfin/Emby sessions and possible current Plex player/item matches owned by the signed-in account. |
| **`/api/incognito/personal/skip-session`** | `POST` | Local Account + CSRF | Marks one current active playback owned by the signed-in account private. A possible Plex player/item match can also make a later replay on that player remain private. |
| **`/api/incognito/personal/exclusions`** | `GET` | Local Account | Lists only the signed-in account's own permanent exclusion rules. Supports `?include_inactive=true`. |
| **`/api/incognito/personal/exclusions`** | `POST` | Local Account + CSRF | Creates a personal permanent exclusion rule for the signed-in account. Requires at least one verified media-server binding (HTTP 409 otherwise). |
| **`/api/incognito/personal/exclusions/{rule_id}`** | `PATCH` | Local Account + CSRF | Toggles the signed-in account's own rule. Re-enabling requires a verified media-server binding; disabling remains allowed after unlinking. Returns HTTP 404 for rules owned by other accounts or global scope. |
| **`/api/incognito/personal/exclusions/{rule_id}`** | `DELETE` | Local Account + CSRF | Deletes the signed-in account's own rule while preserving historical sticky session decisions. Allowed even after unlinking the last media binding. Returns HTTP 404 for rules owned by other accounts or global scope. |
| **`/api/incognito/personal/schedules`** | `GET` | Local Account | Lists only the signed-in account's own recurring pause schedules. |
| **`/api/incognito/personal/schedules`** | `POST` | Local Account + CSRF | Creates a personal recurring pause schedule. Requires at least one verified media-server binding (HTTP 409 otherwise). |
| **`/api/incognito/personal/schedules/{schedule_id}`** | `PATCH` | Local Account + CSRF | Updates or toggles the signed-in account's own schedule. Re-enabling requires a verified media-server binding; disabling remains allowed after unlinking. Returns HTTP 404 for schedules owned by other accounts or global scope. |
| **`/api/incognito/personal/schedules/{schedule_id}`** | `DELETE` | Local Account + CSRF | Deletes the signed-in account's own schedule. Allowed even after unlinking the last media binding. Returns HTTP 404 for schedules owned by other accounts or global scope. |
| **`/api/incognito/media-search`** | `GET` | Admin or Local Account | **Pre-Watch Canonical Media Lookup**: Searches movies, TV series, and anime via `?query=<text>&type=<kind>` (`all`, `movie`, `show`, `series`, or `anime`) and returns normalized `canonical_ids` (`imdb`, `tmdb`, `tvdb`, `anilist`, `mal`), `media_kind`, `title`, `year`, and `source`. Never persists search history or logs queries. Unauthenticated requests (including `?demo=true`) return HTTP 401. |
| **`/metrics`** | `GET` | Public | **Prometheus Metrics**: Exposes thread-safe telemetry in Prometheus text exposition format, including legacy `plex_trakt_*` counters and low-cardinality, allowlisted `omniscrobble_tracker_dispatches_total{tracker,media_type,outcome}` and `omniscrobble_webhook_ingestions_total{server,outcome}` counters (no titles, usernames, rating keys, or hostnames). |
| **`/manifest.json`** | `GET` | Public | **PWA Web App Manifest**: Metadata for mobile and desktop PWA installation. |
| **`/sw.js`** | `GET` | Public | **PWA Service Worker**: Version-locked background asset cache. |
| **`/static/dashboard.css`** | `GET` | Public | **Dashboard Stylesheet**: Serves the dashboard's external responsive theme and layout styles. |
| **`/static/dashboard-theme.css`** | `GET` | Public | **Dashboard Theme Tokens**: Serves theme palettes, accent colors, and display density rules. |
| **`/static/dashboard.js`** | `GET` | Public | **Dashboard Script**: Serves the dashboard's external workspace, integration, and interaction code. |
| **`/static/icons/icon-192.svg`** | `GET` | Public | **PWA Icon**: Serves the 192px application icon. |
| **`/static/icons/icon-512.svg`** | `GET` | Public | **PWA Icon**: Serves the 512px application icon. |

The live support bundle's `plex_playback_poll` field reports the latest
periodic or targeted refresh state and aggregate outcomes, including refresh
kind and elapsed milliseconds. It records the last attempted read, successful
read, and accepted measurement separately. A failure is
represented by its HTTP status or a fixed reason code. The worker also
reports the consecutive failure count and the retry delay scheduled by that
cycle. A bundle download only reads the captured snapshot. The field reports
`not_sampled` before the worker has checked and `withheld` for a protected
sample.

The live support bundle's `completion_suppressions` field reports bounded,
sanitized duplicate-completion suppression counts grouped by `event_origin`
and `suppression_reason` (for example, `same_viewing_completion_already_claimed`),
along with up to 20 recent entries containing only opaque viewing references
and timestamps. Incognito-protected viewings are excluded from both counts
and recent entries.

The live bundle's `simkl_delivery` field contains up to 24 recent HTTP
outcomes for primary-account Simkl playback and watched-history requests.
It keeps scrobble and history operations separate and includes only the
operation, state, fixed reason code, HTTP status and observation time.
Incognito filters apply to both request and response times. An `http_2xx`
entry records the HTTP response and cannot establish that an item appears
in the provider's history.

Administrators control the global pause for all viewing accounts. Signed-in
local accounts can pause and skip viewing for their verified media-server
bindings. Members can resume their own pause after unlinking their last
identity. Delivered tracker history remains on the tracker, and sessions
already marked private stay protected after tracking resumes.

The Incognito status response includes `protection_coverage` (`complete`,
`incomplete`, or `unavailable`) and `viewing_held`, which covers a global
pause or insufficient coverage. The `active` field is `null` when the
database is unavailable. Resume returns `status: "held"` when a coverage
hold remains. The admin recovery report includes the same coverage flags
without session details. Incognito controls and backup or restore operations
that require an unavailable protection database return HTTP 503.

Pause, resume, automatic timed-pause expiry, and session skip refresh an
existing app-managed Letterboxd CSV. If the refresh fails after a privacy
change, the endpoint returns HTTP 503 with a message confirming that the
Incognito change took effect. Skip selections are tied to one playback
occurrence, even if the media server reuses the same session and item IDs for
a later viewing. After a restore applies Incognito protection, it removes the
existing app-managed CSV before restoring queue data and regenerates it after
a successful restore (including across retries or restarts).

On a previously initialized data volume, a missing or empty protection
database remains unavailable across restarts. The local initialization
marker distinguishes this recovery condition from a fresh installation.

---

## 3. Media Server Webhook Ingestion

Plex, Jellyfin, Emby, and the standalone bridge return HTTP 200 with
`{"status":"ignored","reason":"Observation excluded by policy."}` when current
media rules exclude a viewing. The app omits its details from the webhook
inspector, activity, and playback. The inspector captures media server payloads
only after the parser and observation checks admit them.

An authenticated Jellyfin or Emby start can establish when playback began
when it carries a timezone-qualified server timestamp. Jellyfin uses
`UtcTimestamp` or `Timestamp` on `PlaybackStart`. Emby uses `Date` on
`playback.start` and can report its session ID in `PlaybackInfo.PlaySessionId`.
An authenticated stop with confirmed session and item identity can close
that session even when Incognito excludes the webhook from activity and
tracker delivery.

An untimestamped native playback start can resume tracking for a new session
or player/item match after the applicable pause ends. This fallback applies
to live ingestion. A completion or replay alone cannot establish a new start.

Live Plex play, pause, resume, and stop events can update local playback when
the offset or duration is missing. The default and automation routes withhold
real-time requests while the position is unavailable. When polling measures
a still-current play or resume, the service can send its deferred start to
the original eligible destinations and update the originating activity event.
Before each send it checks that the measured position and runtime still match,
that the offset is fresh, and that current automation permits the destination
using the latest verified Plex metadata. An explicit approval from the
automation review retains its existing rule override.
An explicit zero with a valid duration follows each tracker's usual playback
rules.

If an eligible pause still lacks a measured position, the webhook can wait up
to five seconds for a Plex lookup. A matched paused session with a measured
offset and duration can supply the position for realtime pause delivery.
Completion on pause still uses the webhook's evidence.

When an offsetless Plex webhook or matched API observation supplies a
different runtime, the previous position is cleared from the viewing.
Completion can resume from a new measurement with a matching position and
runtime, including an eligible terminal lookup.
An exact Plex match that fails the current media rules clears the cached
position and runtime. Subsequent webhooks recheck the viewing's verified
filter evidence even when they supply their own progress. After restart, a
restored viewing must supply the evidence required by current media rules.
A known policy denial also applies to late stop events while the close
record is active. When an eligible poll supplies the first runtime, a fresh
offset from the same viewing can release a deferred start once playback is
playing.

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/webhook`** | `POST` | Webhook Secret | **Plex Ingestion**: Ingests Plex multipart/form-data or JSON payloads (`media.play`, `media.pause`, `media.resume`, `media.stop`, `media.scrobble`, `media.rate`, `library.new`). When a completion event omits position, matching measured offsets can qualify for at most 120 seconds after receipt. An eligible stop or scrobble can check Plex directly within five seconds. If still unresolved, the response can return `deferred` with reason `playback_progress_pending` while one background check runs within the 30-second resolution window. Late pause, resume, or incomplete stop for a recently closed Plex viewing can return `playback_already_closed`. An identified playback event can return `playback_event_superseded` if a later-received event updated the same player first. These cases return `ignored`. An explicit new play establishes a new viewing. Estimated progress and invalid offsets cannot qualify. |
| **`/webhook`** | `GET` | Public | **Plex Setup Information**: Returns endpoint information without processing a webhook. |
| **`/webhook/jellyfin`**, **`/jellyfin`** | `POST` | Webhook Secret | **Jellyfin Ingestion**: Ingests JSON notifications from the Jellyfin Webhook plugin; the shorter path is a compatibility alias. |
| **`/webhook/jellyfin`**, **`/jellyfin`** | `GET` | Public | **Jellyfin Setup Information**: Returns endpoint information without processing a webhook. |
| **`/webhook/emby`**, **`/emby`** | `POST` | Webhook Secret | **Emby Ingestion**: Ingests native Emby server webhooks; the shorter path is a compatibility alias. |
| **`/webhook/emby`**, **`/emby`** | `GET` | Public | **Emby Setup Information**: Returns endpoint information without processing a webhook. |
| **`/webhook/tautulli`**, **`/tautulli`** | `POST` | Webhook Secret | **Tautulli Ingestion**: Ingests Tautulli Webhook Notification Agent JSON payloads (no Plex Pass required); the shorter path is a compatibility alias. Disabled by default on clean installs and upgrades. |
| **`/webhook/tautulli`**, **`/tautulli`** | `GET` | Public | **Tautulli Setup Information**: Returns endpoint information without processing a webhook. |
| **`/sonarr`** | `POST` | Webhook Secret | **Sonarr Webhook Ingestion**: Handles `Download`/`Upgrade` for Trakt collection sync, plus `SeriesDelete` (auto-remove) and `SeriesAdd` (auto-add) for opted-in local Watch Lists. |
| **`/radarr`** | `POST` | Webhook Secret | **Radarr Webhook Ingestion**: Handles `Download`/`Upgrade` for Trakt collection sync, plus `MovieDelete` (auto-remove) and `MovieAdded` (auto-add) for opted-in local Watch Lists. |
| **`/sonarr`**, **`/radarr`** | `GET` | Public | **Download Webhook Setup Information**: Returns setup instructions without processing downloads. |

Webhook ingestion, simulator, and replay POST endpoints enforce a 1 MiB limit
when reading JSON or multipart bodies. Larger bodies receive
`413 Payload Too Large`, including chunked requests without a declared content
length. Disabled media server listeners return their ignored response without
reading the body. Each serialized webhook inspector entry is capped at 64 KiB,
including headers, payload, and decision trace. When the payload has to be
omitted, the entry includes `payload_truncated: true` and a truncation marker
in place of the payload. The dashboard offers simulation for retained payloads.

---

## 4. Admin Session & Authorization

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/admin/unlock`** | `POST` | Rate-Limited | **Admin Unlock**: Validates `token` against `WEBHOOK_SECRET`. On success, issues secure HTTP-only `admin_token` and double-submit `csrf_token` cookies with configured `SameSite` policy. Protected by sliding-window brute-force rate limiting (5 failed attempts per 60s &rarr; HTTP 429 with `Retry-After`). Sanitizes security audit logs. |
| **`/api/admin/lock`** | `POST` | Public | **Admin Lock**: Deletes both `admin_token` and `csrf_token` session cookies, returning the UI to privacy-shielded mode. |
| **`/auth`** | `GET` | Public | **Trakt Authorization**: Starts Trakt OAuth device flow (supports `?user=username` for partner accounts). |
| **`/api/auth/start`** | `POST` | Public | **Trakt OAuth Start**: Initiates device flow code generation for primary or partner user. |
| **`/api/auth/poll`** | `POST` | Public | **Trakt OAuth Poll**: Polls device authorization status for token exchange. |
| **`/auth/simkl`** | `GET` | Admin | **Simkl Authorization**: Dedicated portal for Simkl OAuth device PIN activation. |
| **`/auth/anilist`** | `GET` | Admin | **AniList Authorization**: Web portal for AniList token entry. |
| **`/auth/mal`** | `GET` | Admin | **MyAnimeList Authorization**: Web portal for MyAnimeList token entry. |

---

## 5. Activity Feed, Playback & System Logs

Activity and the application log viewer omit historical records marked as
viewing bypasses by the media filter. Analytics exports and weekly digests
use the same activity projection.

The `recently_finished` playback response describes the last ended viewing.
The dashboard uses its reported position instead of deriving a percentage
from the fact that playback ended. For native Plex, `progress_available` also
applies to this response. A stop can use a valid same-item measurement from
the playback cache within the terminal freshness window.

An active native Plex stream with available progress exposes
`progress_estimated` when the displayed percentage differs from the measured
position and `progress_stale` when the measurement is more than 120 seconds
old or has no known timestamp. Stale snapshots omit remaining time.

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/events`** | `GET` | Public / Member / Admin | **Recent Activity Feed**: Returns recent scrobbles, ratings, aggregate `delivery_status` (`success`, `queued`, `failed`, `partial`, or `skipped`), Co-Watch sync statuses (`scheduled`, `success`, `queued`, `partial`, `failed`, or `skipped`), an `is_anime` boolean when known, and per-tracker `tracker_delivery` states (`success`, `queued`, `failed`, or `skipped`). Admin and signed-in member event records include a structured, privacy-safe `decision_trace` gate array (`auth`, `server_enabled`, `loop_prevention`, `user_allowed`, `media_filter`, `incognito`, `automation_rule`, `threshold`, `delivery`) showing why an event synced, skipped, held, or failed; Incognito-blocked viewings drop silently and are never stored in traces (non-viewing media-filter bypasses record a `media_filter` skip gate, and member responses show the member's own events and include recognized gate outcomes and personal tracker states). Admin event records also include a stable `operation_id` and `tracker_delivery_details`, with a redacted reason, outcome category, update timestamp, attempt count, and up to 10 outcome history entries per destination. Queue retries, including Co-Watch partner retries, remain linked to their originating events. Household retry outcomes are aggregated separately from the owner's tracker delivery. An interrupted household Trakt or Simkl history request retains the original partner destination and Activity link after a restart. Uncertain live, routed, manual and household history writes, including expired history leases, appear as failed deliveries with an explicit retry action; confirmed rate limits remain queued. Admin Plex activity can include a `progress` step with measurement source, accepted and previous evidence, cache age, and an opaque `viewing_ref` when a viewing is identified. Public responses omit operation IDs, media payloads, raw results, decision traces, and delivery details. Asynchronous sync results update the originating event and its `delivery` trace gate. Supports optional pagination (`?limit=10&offset=0`) and origin filtering (`?source_type=stream` or `?source_type=manual_reconcile`), and returns `{ events: [...], total: N }` with `source_type` (`"stream"`, `"manual_reconcile"`, or `null` for non-playback/legacy entries). |
| **`/api/events/clear`** | `POST` | Admin | **Clear Activity Feed**: Purges the recent events history from disk (`data/events.json`). |
| **`/api/up-next`** | `GET` | Public / Member / Admin | **Up Next & Upcoming Releases**: Computes oldest available unwatched episodes via tiered sources (Plex On Deck / Jellyfin & Emby Next Up → Sonarr `hasFile` minus watched history → Incognito-filtered activity fallback), alongside upcoming monitored, not-yet-downloaded, Incognito-filtered Sonarr/Radarr calendar drops (`?days=7&force=false`, preferring in-window Radarr release dates), Watch List availability tags, and `hidden_shows` / `hidden_count`. Public unauthenticated callers receive `masked: true` with aggregate counts only; members are scoped to their own history; supports `?demo=true`. |
| **`/api/up-next/hide`** | `POST` | Admin | **Hide Show from Up Next**: Dismisses a show title from the Up Next card and persists it in settings (`up_next_hidden_shows`). Request JSON: `{"show_title": "Show Name"}`. Supports `?demo=true`. |
| **`/api/up-next/unhide`** | `POST` | Admin | **Restore Hidden Up Next Show**: Removes a show title from `up_next_hidden_shows`. Request JSON: `{"show_title": "Show Name"}`. Supports `?demo=true`. |
| **`/api/up-next/check-alerts`** | `POST` | Admin | **Run Upcoming Drop Alert Check**: Manually scans 1-day Sonarr upcoming drops for season premieres (`E01`) and Co-Watch episodes when `notify_on_upcoming_drops` is enabled, deduplicating notified drops in `up_next_notified_drops`. Supports `?demo=true`. |
| **`/api/events/{event_id}/retry`** | `POST` | Admin + CSRF for cookie auth | **Retry Failed Delivery**: Requeues one eligible failed transient queue operation associated with the activity event. Both single-item retry routes reject privacy-held items with `409` and reject demo requests. Request JSON: `{"queue_item_id": 42, "confirm_duplicate_history": false}`. Authorization, configuration, and permanent client errors must be corrected before retrying. Trakt and Simkl history writes, including native Simkl completion stops, require `confirm_duplicate_history: true` because an upstream timeout can leave the original outcome uncertain. Returns the event and queue item IDs. |
| **`/api/playback`** | `GET` | Public | **Active Playback**: Returns active streams, calculated progress (`progress_state`, `progress_source`, `measurement_age_seconds`), and recently finished media visible under the current Incognito policy. Native Plex sessions report `progress_available: false` when an offset or duration is unavailable. In that case the legacy numeric `progress` field is a placeholder and remaining time is omitted. A valid measured zero has `progress_available: true`. Plex polling can report `buffering` or `ending` while a stream is buffering or temporarily absent. Manual dashboard sessions expose `is_manual`, `manual_mode` (`timed` or `start_only`), `manual_status`, `manual_reason_code`, `runtime_ms`, `runtime_source`, `elapsed_ms`, `remaining_ms`, `due_at_utc`, `threshold_percent`, and `cowatch_intended`; admin responses also include `generation`, `selected_trackers`, `start_outcomes`, `destination_outcomes`, `cowatch_partner`, and `activity_event_id`. Playback snapshots are rechecked on each read, including after a later pause, session skip, or protection-store failure. Treat the active stream key as opaque. |
| **`/api/stream`** | `GET` | Public / Member / Admin | **Real-Time Dashboard SSE Stream (`text/event-stream`)**: Pushes scoped change notifications (`connected`, `playback`, `activity`, `incognito`, `queue`, `reconciliation`, `webhook_listen`) plus periodic `: keepalive` comments and `X-Accel-Buffering: no`. Public callers receive only non-private `playback` and `activity` triggers without media titles, usernames, or operational details; member callers receive their own scoped `playback`/`activity`/`incognito` triggers; admin callers receive all operational channels (`queue`, `reconciliation`, `webhook_listen`). Incognito disclosure rules filter notifications before emission so protected viewings produce no stream frames. `?demo=true` returns a single finite `connected` frame with `demo: true` and closes. Returns HTTP `503` with `Retry-After` if concurrent subscriber capacity is reached. |
| **`/api/stats/reset`** | `POST` | Admin | **Reset Stats**: Resets lifetime counters (movies, episodes, scrobbles, ratings) in `data/stats.json`. |
| **`/api/logs`** | `GET` | Admin | **Application Log Viewer**: Reads this app's redacted buffer with UTC timestamps and structured timestamp, level, logger, message, and rendered line fields. `auto` and `journalctl` requests return `app_buffer`; process-wide journals may contain another app's private records and are available through operator tools outside the dashboard. The dashboard filters by severity, displays local times with UTC tooltips, and offers optional 10-, 30-, or 60-second refresh. Sanitized rotating archives stay in this app's `data/logs/` with a bounded file count. App-scoped HTTP success and redirect records are available at DEBUG. HTTP 4xx responses are warnings, and 5xx responses are errors. Outbound request records contain the method and status. Supports `?level=ALL \| ERROR \| WARNING \| INFO` and `?limit=500`. |

---

## 6. Manual Scrobbling, Standalone Players & Trakt Watchlist

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/search`** | `GET` | Admin | **Global Trakt Search**: Search movies and shows (`?query=...&type=movie \| show`). Trakt search requests `extended=full` so catalog runtimes are returned when available. |
| **`/api/scrobble/manual`** | `POST` | Admin | **Manual Playback / History & Fix Match**: Start movie/episode playback with `action=start`, or mark it watched with the default `action=watched`, on selected trackers. Supports `manual_mode` (`timed` or `start_only`; omitted defaults to `start_only` for API compatibility), `duration_ms` / `duration_minutes` (strictly separated units), `runtime_source`, `manual_session_key`, and `manual_generation`. Timed starts require verified runtime (from request, catalog detail, or TMDb) and return `status: "runtime_required"` with no session or tracker start when missing, invalid, or mismatched. Explicit watched requests matching an active manual session converge on the same generation to avoid duplicate writes. Also supports optional `show_year`, `show_ids` (for episode show-level canonical matching on Trakt and Simkl), `watched_at` (ISO-8601 or `YYYY-MM-DD HH:MM:SS`, normalized to UTC), `source_event_id` (updates the originating activity row's delivery status in place instead of appending a duplicate row, returning `source_event_id` and `source_event_updated`), and `remember_mapping: bool` (persists the verified show/movie override in `data/match_overrides.json` for future webhooks, polling, anime resolution, and reconciliation runs, returning `match_override_saved` and `match_override_id`; never saved when blocked by Incognito). A request that may match an Incognito exclusion returns `skipped` without modifying the source event. An explicit one-time override applies to one watched action on one tracker that accepts a direct history write for the media, with Co-Watch disabled. Letterboxd CSV exports are ineligible. Send `incognito_override_confirmed: true` after confirming the dashboard prompt. The server rechecks active pauses and audits the requesting dashboard administrator before dispatch. The audit omits media titles and IDs. Retries use the original Incognito policy. The optional partner pass uses the partner's Trakt profile when Trakt is selected or the selection is omitted. Accepted watched submissions return the activity event ID. Eligible writes can retry automatically after a definite rate-limit rejection. Uncertain history writes require explicit confirmation. Unconfirmed 2xx responses are marked `uncertain` (`manual_only`) rather than `delivered`. Trakt retries preserve the original media identification and watch timestamp. |
| **`/api/scrobble/manual/pause`** | `POST` | Admin + CSRF | **Pause Timed Manual Playback**: Accepts `{"session_key", "generation", "clear_provider": true}`. Freezes accumulated active time and sends provider pause when eligible. Returns `404` when absent or `409` on generation conflict; supports `?demo=true`. |
| **`/api/scrobble/manual/resume`** | `POST` | Admin + CSRF | **Resume Timed Manual Playback**: Accepts `{"session_key", "generation", "clear_provider": true}`. Re-evaluates Incognito (`live_viewing` and `saved_viewing`) and native overlap before resuming and recalculating `due_at_utc`. Returns `404` / `409` on missing/stale generation; supports `?demo=true`. |
| **`/api/scrobble/manual/cancel`** | `POST` | Admin + CSRF | **Cancel Manual Playback**: Accepts `{"session_key", "generation", "clear_provider": true}`. Stops Trakt only below 80% progress (pauses at `>= 80%` to avoid accidental auto-watch) and calls Simkl with `min_progress=100`. Dismisses restart-interrupted `uncertain` sessions without sending provider calls or history writes. Returns `completion_in_flight` without promising undo once live history delivery has started; supports `?demo=true`. |
| **`/api/scrobble/manual/finish`** | `POST` | Admin + CSRF | **Finish Manual Playback Now**: Accepts `{"session_key", "generation", "watched_at", "trackers", "cowatch", "confirm_stale": false}`. Converges atomically on the active generation; requires `confirm_stale: true` for `confirmation_required`, `legacy_stuck`, or restart-interrupted `uncertain` sessions (duplicate-history warning). Returns `404` / `409` on missing/stale generation; supports `?demo=true`. |
| **`/api/scrobble`** | `GET` | Public | **Standalone Player Bridge Info**: Service descriptor, supported standalone players (Infuse, Kodi, VLC, Stremio), payload schema, and usage examples. |
| **`/api/scrobble`** | `POST` | Webhook Secret | **Standalone Player Scrobble**: Ingests direct playback and scrobble payloads (`play`, `pause`, `stop`, `scrobble`) from standalone media players (Infuse, Kodi, VLC, Stremio) with full multi-tracker dispatch and loop suppression. Secures via Webhook Secret (`?token=` or header `x-webhook-secret`). |
| **`/api/watchlist`** | `POST` | Admin | **Trakt Watchlist**: Add a movie or show to your personal Trakt watchlist. |
| **`/api/history/remove`** | `POST` | Admin | **Unscrobble Media**: Removes a watched history entry from the selected trackers. The optional partner pass removes it from the partner's Trakt profile when Trakt is selected or the selection is omitted. |
| **`/api/match-overrides`** | `GET` | Admin | **List Catalog Match Overrides**: Returns persisted show/movie mapping overrides (`overrides`, `total`). Supports `?demo=true` with synthetic demo data. |
| **`/api/match-overrides`** | `POST` | Admin | **Create or Update Match Override**: Upserts a canonical catalog override keyed by `(media_type, server_type, show_rating_key \| normalized_title, match_year)`. Enforces admin auth and double-submit CSRF on cookie sessions. |
| **`/api/match-overrides/{override_id}`** | `DELETE` | Admin | **Delete Match Override**: Deletes a saved catalog match override by ID (returns `404` when absent). |

When an anime progress update could count a protected earlier episode, the
manual response reports that destination under `result.skipped`. Other
eligible destinations can still receive independent episode history.

---

## 7. Offline Queue & Disaster Recovery

Backup downloads and new local snapshots omit identifiable historical
viewing bypasses from activity history and log archives. The log viewer and
new backups also omit records from known Incognito pause and private playback
intervals. Incomplete protection coverage withholds logs from app disclosures.
Restore removes identifiable historical bypasses when loading uploaded archives
and retains remaining local log records for recovery.

Automatic history and playback retries stay pending when saved evidence
cannot satisfy current viewing rules. A hold consumes no retry. A pause,
retry request, or duplicate-history confirmation cannot clear a hold on
its own.

An unsent Simkl completion saved before a live Trakt call is available to
the queue worker once its five-minute hold for live dispatch expires.

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/queue/items`** | `GET` | Admin | **Inspect Queue** returns `items` and `has_more`. Use `status=all\|pending\|processing\|failed\|confirm_required\|repair_required`, `limit=50` (maximum 100), and `offset=0`. Rows include a masked profile, operation, retry count, safe error category, creation time, `watched_at` when retained, `can_repair`/`can_retry` flags, and the next worker check when available. Privacy-held viewing rows return a generic label and action availability. |
| **`/api/queue/items/{item_id}/retry`** | `POST` | Admin + CSRF for cookie auth | **Retry One Queue Item** requeues an eligible failed item. History operations require JSON `{"confirm_duplicate_history": true}`. Live Trakt and Simkl completion rows rejected with HTTP 401 or 403 can be retried after reauthorization. Rows marked `repair_required` return `409` and must be repaired via `/repair` or Fix Match. Privacy holds, ineligible failures and missing confirmation return `409`. |
| **`/api/queue/items/{item_id}/repair`** | `POST` | Admin + CSRF for cookie auth | **Repair One Queue Item** applies a verified canonical media identity (`media_type`, `title`, `year`, `show_title`, `show_year`, `season`, `episode`, `ids`, `show_ids`, optional `confirm_unchanged`) to a failed completion row, preserves original `watched_at`, converts definitively rejected `scrobble_stop` entries to `sync_history`, and requeues the item. Unchanged identities return `409` unless `confirm_unchanged` is `true`. |
| **`/api/queue/items/{item_id}`** | `DELETE` | Admin + CSRF for cookie auth | **Discard One Queue Item** removes a pending or failed item. A row claimed for delivery returns `409`. |
| **`/api/queue/retry`** | `POST` | Admin | **Flush Queue**: Immediately drains pending offline items against Trakt and Simkl. If current eligibility blocks an item before its first POST, it stays pending without consuming a retry. Uncertain history writes require item-level duplicate-history confirmation. Definite rate-limit responses remain eligible for policy-checked automatic retry. |
| **`/api/queue/clear`** | `POST` | Admin | **Purge Queue**: Clears all pending and failed offline items from the SQLite database. |
| **`/api/queue/prune`** | `POST` | Admin | **Prune Queue Retention**: Prunes completed and expired offline queue records older than configured retention period (default 90 days). Accepts optional JSON body `{"days": <int>}`. |
| **`/api/backup`** | `GET` | Admin | **Download Backup**: Exports configured primary Trakt, Simkl, AniList, and MyAnimeList token files and named profile token files, settings, SQLite queue and Incognito snapshots, private watch lists, household rules and accounts, and sanitized logs with a versioned manifest. Supports AES-256-GCM encryption via the `X-Backup-Passphrase` request header or `CONFIG_ENCRYPTION_KEY`. A URL passphrase receives HTTP 400. |
| **`/api/backup/snapshots`** | `GET` | Admin | **List Local Backup Snapshots**: Lists retained local snapshots with filename, size, creation time, configured retention count, and the `schedule` summary (`enabled`, `interval_hours`, `last_run_at`, `last_status`, `last_created`, `last_error`, `next_run_at`). |
| **`/api/backup/snapshots`** | `POST` | Admin | **Create Local Backup Snapshot**: Writes a permission-restricted snapshot under `data/backups/` and removes older snapshots beyond `BACKUP_RETENTION_COUNT` (bounded to 1–50). |
| **`/api/restore/preview`** | `POST` | Admin | **Preview Backup Restore**: Validates a multipart archive upload, optional passphrase, supported manifest entries, restore targets, JSON documents, and both SQLite snapshots. Warns about incomplete Incognito coverage and legacy token files that require reassignment. Leaves live files untouched. |
| **`/api/restore`** | `POST` | Admin | **Restore Backup**: Runs the same validation as preview. Merges Incognito protection, atomically replaces ordinary files with owner-only permissions, and reloads affected state before installing the queue. Restoring accounts revokes existing dashboard sessions. Returns `409` if reconciliation is active, a queue delivery is active when restoring the queue or destination configuration, or the upload differs from a backup whose partial restore holds queue delivery. |

Both restore endpoints enforce a 300 MiB archive upload limit and allow up to
64 KiB of multipart overhead. An oversized upload returns `413` even without
a declared content length. Archives may contain up to 500 entries and 256 MiB
of expanded data. Version 1 and legacy archives containing supported files
are accepted. Raw SQLite journals and sidecars are rejected. Files protected
at rest require the matching `CONFIG_ENCRYPTION_KEY` on the restoring app.

Each file replacement is atomic. If a later write fails, restore returns
`503`; earlier replacements may already be active, and Incognito protection
is kept. If the archive includes destination configuration, a partial restore
holds queue delivery across restarts and blocks new exports. Fix the
reported error and upload the same backup again to finish the restore and
resume queue delivery. If a service could not reload, restart the app as
directed by the error response.

---

## 8. Watch Together & Household Multi-Tenancy

| Endpoint | Method | Auth | Description |
| --- | :--- | :--- | --- |
| **`/api/cowatch`** | `GET` | Public | **Co-Watch Status**: Public and member responses return an enablement flag and the shared show count. Administrators also receive the linked profile, configured profiles, shows, and devices. |
| **`/api/cowatch/trackers`** | `GET` | Admin | **Partner Cloud Trackers**: Returns connection and username status matrix for partner's secondary trackers (Trakt, Simkl, AniList, MAL). Supports `?demo=true`. |
| **`/api/cowatch/shows`** | `POST` | Admin | **Add Shared Show**: Adds a TV show title to `data/cowatch_shows.json`. |
| **`/api/cowatch/shows`** | `DELETE` | Admin | **Remove Shared Show**: Removes a show title from `data/cowatch_shows.json`. |
| **`/api/cowatch/devices`** | `POST` | Admin | **Add Allowed Device**: Adds a client device identifier to the Co-Watch whitelist. |
| **`/api/cowatch/devices`** | `DELETE` | Admin | **Remove Allowed Device**: Removes a client device identifier from the Co-Watch whitelist. |
| **`/api/cowatch/settings`** | `POST` | Admin | **Toggle Co-Watch Settings**: Dynamically toggles movie dual-sync (`co_watch_movies: true/false`) and persists it to `data/cowatch_settings.json`. |
| **`/api/cowatch/session-override`** | `POST` | Admin | **Live Movie Co-Watch Override**: Sets a per-session movie Co-Watch override (`"include"`, `"exclude"`, or `"default"`) on an active movie playback session (including timed manual movie sessions, persisted across restarts and honored at completion). Supports `?demo=true`. |
| **`/api/cowatch/sync`** | `POST` | Admin | **1-Click Partner Dual Sync**: Manually pushes a watched event to the selected partner's Trakt profile. An ineligible destination returns `result.status: skipped` with a reason. Confirmed rate limits queue automatically. Ambiguous history failures require review. The response includes the target and result. |
| **`/api/household/rules`** | `GET` | Public | **Household Routing Rules**: Public and member responses report whether each rule is enabled. Administrators also receive `effective_rules`, combining the projected default `CO_WATCH_*` partner rule (read-only) with custom household rules. |
| **`/api/household/rules`** | `POST` | Admin | **Create or Update Household Rule**: Adds or updates a household routing rule based on device, media type, and show title targeting specific user profiles. Supports `?demo=true`. |
| **`/api/household/rules/{rule_id}`** | `DELETE` | Admin | **Delete Household Rule**: Removes a household routing rule by ID. Supports `?demo=true`. |
| **`/api/household/rules/{rule_id}/toggle`** | `POST` | Admin | **Toggle Household Rule**: Toggles active/disabled status of a household routing rule. Supports `?demo=true`. |
| **`/api/sonarr/shows`** | `GET` | Admin | **Live Show Autocomplete**: Queries Sonarr for series titles, excluding already whitelisted shows. |

---

## 9. Two-Way Media Server Reconciliation & Background Cloud Sync

| Endpoint | Method | Auth | Description |
| --- | :--- | :--- | --- |
| **`/api/sync/status`** | `GET` | Public | **Reconciliation Telemetry**: Returns active media server and last sync timestamp. Live connection checks and detailed progress are admin-only. |
| **`/api/sync/settings`** | `GET` | Public | **Reconciliation Settings**: Retrieves current reconciliation server configuration, masked tokens, sync interval, and ratings sync toggles. |
| **`/api/sync/settings`** | `POST` | Admin | **Update Reconciliation Settings**: Updates media server URLs, tokens, user IDs, sync interval, and trigger startup flags with immediate background engine reload. A changed URL requires an existing token to be re-entered or explicitly cleared. |
| **`/api/sync/diff`** | `GET` | Admin | **Scan Discrepancies**: Compares Trakt watched history against media server library sections, compares Simkl directly when `mode=server_to_simkl` (no Trakt required), or compares two media servers directly when `mode=server_to_server&source_server=...&target_server=...` (Plex, Jellyfin, Emby; rejects identical or unsupported servers with `HTTP 400`). Direct server-to-server scans match strictly by canonical external GUIDs (`imdb`, `tmdb`, `tvdb`) and work without Trakt. Supports chunked streaming pagination via query parameters `?cursor=<int>` and `?limit=<int>` (default: 50) for memory-efficient client reconciliation. |
| **`/api/sync/reconcile/preview`** | `POST` | Admin | **Preview Reconciliation**: Scans discrepancies (`mode="server_to_trakt"`, `mode="server_to_simkl"`, or `mode="server_to_server"` with distinct `source_server`/`target_server` and optional `source_to_target`/`target_to_source` direction) and returns proposed actions, action counts, and warnings for rows without stable IDs. Blocked rows appear under `unresolved` with their reasons. An incomplete source snapshot returns `502` (invalid server pairs return `400`). A subsequent scan invalidates the short-lived `preview_id`. Apply checks current eligibility again. |
| **`/api/sync/reconcile`** | `POST` | Admin | **Execute Reconciliation**: Applies a selected or all-item batch for `mode="server_to_trakt"`, `mode="server_to_simkl"`, or `mode="server_to_server"`. Supplying `preview_id` applies the exact unexpired preview snapshot; requests without it retain legacy behavior. Mutex-protected (returns `HTTP 409 Conflict` if a sync is running, preview is expired, or server/mode parameters conflict with the preview). Batch results include counts for discovered, selected (`total`), reconciled, skipped, failed, and remaining items, plus elapsed seconds. Remaining includes items excluded by direction. |
| **`/api/sync/progress`** | `GET` | Public | **Sync Progress**: Returns progress counts for the running or most recent batch. Terminal progress includes skipped and remaining counts, elapsed seconds, and the completion, cancellation, or failure state. |
| **`/api/sync/test-connection`** | `POST` | Admin | **Test Media Server**: Validates connectivity and credentials for Plex, Jellyfin, or Emby. A changed base URL requires an explicitly entered token when a saved token exists. Invalid URLs and mismatched saved credentials return HTTP 400. |
| **`/api/sync/background/status`** | `GET` | Public / Admin | **Background Cloud Sync Telemetry**: Returns last run status, times, reconciliation and error counts, and per-task status. Authenticated admins also receive redacted diagnostic details, watchlist results, and up to 500 successful server-to-Trakt history imports with source server, item identity, source watch time, and recorded time. Requests without admin authentication, including legacy open-admin requests, receive only the public summary. Supports `?demo=true`. |
| **`/api/sync/background/run`** | `POST` | Admin | **Trigger Cloud Sync Now**: Manually executes a full background synchronization and Letterboxd CSV export cycle. Mutex-protected (returns `HTTP 409 Conflict` if a sync is running). Supports `?demo=true`. |

The manual cloud run and the scheduled cycle both wait for reconciliation
writes to finish. The reported `items_reconciled` counts successful actions.
Admin task details include failed writes and items skipped by current policy.
Successful server-to-Trakt imports are also retained in the bounded
`recent_history_imports` list in `data/sync_state.json`; public status excludes
item details.
Cross-tracker rating conflicts that require manual selection are counted
separately. The dedicated `/api/cross-sync/execute` endpoint still starts a
background worker and returns its initial progress.
| **`/api/sync/register-webhook`** | `POST` | Admin | **Auto-Register Media Server Webhook**: Automatically registers Omniscrobble's webhook endpoint in Plex (`plex.tv`), Jellyfin (Webhook plugin), or Emby (`/Webhooks`). Supports `?demo=true`. |

---

## 10. Content Bridge (*Arr Automation)

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/arr/status`** | `GET` | Public | **Content Bridge Status**: Public and member responses show setup flags and connection results from admin checks less than five minutes old. Without a recent check, `status_checked` is false and connection fields are null. Administrators also receive service versions, library totals, and watchlist sync results. |
| **`/api/arr/sync`** | `POST` | Admin | **Sync Watchlist Now**: Scans configured list sources (Trakt Watchlist, custom Trakt lists, Simkl Plan-to-Watch, and optional MDBList JSON URLs) and sends missing media to Overseerr/Sonarr/Radarr. |
| **`/api/arr/sources`** | `GET` | Admin | **List Content Bridge Sources**: Returns configured list sources (`trakt_watchlist`, `trakt_list`, `simkl_watchlist`, `mdblist_url`) with optional per-source `root_folder`, `quality_profile_id`, and `tags`. Supports `?demo=true`. |
| **`/api/arr/sources`** | `POST` | Admin | **Upsert Content Bridge Source**: Creates or updates a list source. Validates HTTPS-only, non-private/loopback MDBList URLs (`HTTP 422` on invalid config). |
| **`/api/arr/sources/{source_id}`** | `DELETE` | Admin | **Delete Content Bridge Source**: Removes a configured list source by ID (`HTTP 404` if not found). |
| **`/api/arr/test-connection`** | `POST` | Admin | **Test *Arr / Overseerr Connection**: Tests connectivity to Sonarr, Radarr, or Overseerr/Jellyseerr. A changed base URL requires an explicitly entered API key when a saved key exists. Invalid URLs and mismatched saved credentials return HTTP 400. |
| **`/api/arr/lookup`** | `GET` | Member / Admin | **Interactive *Arr Catalog Search**: Searches Sonarr series or Radarr movies and flags existing library items (includes internal `library_id` for administrators only). Query: `type=series\|movie&term=<query>`. |
| **`/api/arr/config`** | `GET` | Admin | **Acquisition Options**: Returns configured root folders, quality profiles, tags, and `search_on_add` default for Sonarr and Radarr, cached for five minutes. Includes the co-watch partner label for the admin UI. |
| **`/api/arr/add`** | `POST` | Admin + CSRF | **Add Media**: Adds a selected catalog result with folder, quality, monitoring, `tags`, Radarr `minimum_availability` (`announced`, `inCinemas`, `released`), and search options. Returns `item_id` and `item_url` when available. Optional `enable_cowatch` is strictly `false` by default, applies only to series, and requires a configured co-watch partner. |
| **`/api/arr/releases`** | `GET` | Admin | **Search Interactive Releases**: Queries Radarr or Sonarr indexers for releases matching an added item (`type=movie\|series&item_id=<id>&season_number=<optional>`). Returns normalized size, seeders/leechers, quality, custom format score, and rejection reasons. Supports `?demo=true`. |
| **`/api/arr/releases/grab`** | `POST` | Admin + CSRF | **Grab Specific Release**: Instructs Radarr or Sonarr to grab a chosen release by `type`, `guid`, and `indexer_id`. Supports `?demo=true`. |
| **`/api/ecosystem`** | `GET` | Public | **Ecosystem Status**: Public and member responses show projected results from admin checks less than five minutes old. Without a recent check, `status_checked` is false. Administrators refresh the snapshot and also receive service details and versions. |

`POST /api/arr/add` request example:

```json
{
  "type": "series",
  "item_data": { "title": "Example Series", "tvdbId": 123 },
  "root_folder_path": "<configured-root-folder>",
  "quality_profile_id": 1,
  "monitored": true,
  "monitor_option": "all",
  "search_now": true,
  "enable_cowatch": false,
  "tags": [],
  "minimum_availability": "released"
}
```

The browser sends the matching `csrf_token` cookie value in `X-CSRF-Token`. Upstream error details are not returned because they can contain private service URLs or credentials.

---

## 11. Multi-Tracker Hub (6 Trackers)

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/trackers/status`** | `GET` | Public | **Tracker Status and Capability Matrix**: Public and member responses show local configuration and registered capabilities without checking upstream services. Administrators also receive full tracker telemetry. |
| **`/api/trakt/status`** | `GET` | Public summary; profile details require account | **Trakt Status**: Anonymous responses contain only enabled/configured/authenticated booleans. An authenticated admin or member can retrieve details for an authorized profile (`default` is reserved for the primary profile). |
| **`/api/trakt/disconnect`** | `POST` | Admin or Member (own profile) | **Disconnect Trakt**: Purges local Trakt OAuth tokens (`?user=username` for partner; members are scoped strictly to their own named profile). |
| **`/api/simkl/status`** | `GET` | Public summary; profile details require account | **Simkl Status**: Anonymous responses contain only enabled/configured/authenticated booleans. An authenticated admin or member can retrieve details for an authorized profile (`default` is reserved for the primary profile). |
| **`/api/simkl/pin`** | `POST` | Admin or Member (own profile) | **Request Device PIN**: Generates an OAuth device PIN for headless browser activation. Supports `?user=username` to target a named profile. |
| **`/api/simkl/poll`** | `POST` | Admin or Member (own profile) | **Poll Device PIN**: Polls Simkl for user authorization confirmation. Accepts `{"user_code": "...", "user": "username"}` to persist to the selected profile. Returns connection status and the account name after successful authorization. |
| **`/api/simkl/disconnect`** | `POST` | Admin or Member (own profile) | **Disconnect Simkl**: Purges local Simkl OAuth credentials. Supports `?user=username`. |
| **`/api/anilist/status`** | `GET` | Public summary; profile details require account | **AniList Status**: Anonymous responses contain only enabled/configured/authenticated booleans. An authenticated admin or member can retrieve details for an authorized profile (`default` is reserved for the primary profile). |
| **`/api/anilist/token`** | `POST` | Admin or Member (own profile) | **Save AniList Token**: Saves user access token for GraphQL scrobbling. Accepts `{"token": "...", "user": "username"}` to persist to a named profile. |
| **`/api/anilist/disconnect`** | `POST` | Admin or Member (own profile) | **Disconnect AniList**: Deletes local AniList token. Supports `?user=username`. |
| **`/api/mal/status`** | `GET` | Public summary; profile details require account | **MyAnimeList Status**: Anonymous responses contain only enabled/configured/authenticated booleans. An authenticated admin or member can retrieve details for an authorized profile (`default` is reserved for the primary profile). |
| **`/api/mal/token`** | `POST` | Admin or Member (own profile) | **Save MAL Token**: Saves access token for MyAnimeList REST v2 API. Accepts `{"token": "...", "user": "username"}` to persist to a named profile. |
| **`/api/mal/disconnect`** | `POST` | Admin or Member (own profile) | **Disconnect MAL**: Deletes local MyAnimeList token. Supports `?user=username`. |
| **`/api/letterboxd/status`** | `GET` | Public | **Letterboxd Status**: Public and member responses show local configuration. Administrators receive live status and account and diary details. |
| **`/api/letterboxd/diary`** | `GET` | Admin | Returns local diary entries admitted by current media filters and tracker settings. `?demo=true` serves synthetic entries. |
| **`/api/letterboxd/import-preview`** | `POST` | Admin | **Preview Letterboxd CSV Import**: Parses an official Letterboxd CSV (`diary.csv`, `watched.csv`, `ratings.csv`) or Omniscrobble export (max 5 MiB / 10,000 rows), reporting `to_import`, `duplicates`, and `excluded_privacy` counts without mutating the diary. Supports `?demo=true`. |
| **`/api/letterboxd/import`** | `POST` | Admin | **Import Letterboxd CSV**: Imports eligible, non-duplicate movie entries from a Letterboxd CSV into the local film diary. Supports `?demo=true`. |
| **`/api/letterboxd/export`** | `GET` | Admin | Downloads a Letterboxd import CSV in every tracker state. The download and background snapshot use the same current media and privacy rules for each saved entry. |
| **`/api/tmdb/status`** | `GET` | Public | **TMDb Status**: Public and member responses show effective local tracker state. A user session is required for account sync. Administrators receive live status and account diagnostics. |
| **`/api/anime/resolve`** | `GET` | Admin | **Anime Resolver**: Resolves AniList GraphQL / MAL ID mapping for an anime title. |

---

## 12. Cross-Tracker Reconciliation

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/cross-sync/status`** | `GET` | Public | **Cross-Sync Status**: Reports Trakt, Simkl, TMDb, AniList, and MyAnimeList authentication state and scan progress. Provider error messages are admin-only. |
| **`/api/cross-sync/diff`** | `GET` | Admin | **Cross-Tracker Diff**: Scans Trakt–Simkl history and ratings, two-way Trakt/TMDb movie and TV ratings, and optional anime progress directions (`trakt_to_anilist`, `simkl_to_anilist`, `trakt_to_mal`, `simkl_to_mal`). Simkl → AniList/MAL works without Trakt authentication. Returns eligible rows and the associated `scan_id` when a snapshot completes. TMDb matching uses TMDb IDs. |
| **`/api/cross-sync/scan`** | `POST` | Admin | **Scan Libraries**: Refreshes the comparisons and returns eligible rows and their `scan_id`. A tracker pair with an incomplete snapshot contributes no actions and its previously cached actions are cleared. Trakt/TMDb rating scans can run with Trakt and TMDb account authentication. |
| **`/api/cross-sync/execute`** | `POST` | Admin | **Execute Cross-Sync**: Live requests require the current `scan_id` and accept optional `item_ids`, `direction`, and `conflict_policy` (`manual`, `trakt`, `simkl`, `tmdb`, or `newest`). A stale scan or changed tracker connection requires a fresh scan before applying. |
| **`/api/cross-sync/progress`** | `GET` | Public | **Cross-Sync Progress**: Returns live status and counts for cross-sync jobs. Provider error messages are admin-only. |
| **`/api/cross-sync/provenance`** | `GET` | Admin | **Sync Provenance**: Returns up to 500 recent successful watched-history imports and rating decisions. Watched imports include source, destination, item identity, source watch time, and application time. Ratings include chosen source, policy, direction, rating, and application time. Legacy open-admin requests receive only rating decisions. Demo mode returns an empty list. |

TMDb reads account-rated movies and TV shows through its paginated account endpoints. Reads are sequential, capped at the API's 500-page limit, and stop on request errors (including HTTP 429) so a partial scan is not treated as complete. TMDb documents a soft upper limit around 40 requests per second and asks clients to respect HTTP 429 responses; see its [rated movies](https://developer.themoviedb.org/reference/account-rated-movies), [rated TV](https://developer.themoviedb.org/reference/account-rated-tv), and [rate limiting](https://developer.themoviedb.org/docs/rate-limiting) documentation. Rating differences and one-sided ratings appear as explicit Trakt↔TMDb actions and are applied only after selection.

For rating conflicts, `manual` is the default. Bulk apply leaves conflicted rating pairs untouched; selecting both opposite actions is rejected. `trakt`, `simkl`, and `tmdb` choose the named source when that service participates in the conflict. `newest` compares per-item timestamps when both are available and refuses tied or missing timestamps. Non-conflicting history and rating actions are unaffected by this policy.

TMDb ratings sent to Trakt are rounded to the nearest integer (half values round upward) and clamped to 1–10. Comparison uses the same conversion, so an equivalent fractional TMDb rating does not create a repeating conflict. A successful choice invalidates both cached directions of that conflict; provenance records retain the source rating and the applied rating.

Applied cross-tracker watched-history imports and rating conflict decisions are kept in a bounded local history at `data/cross_sync_provenance.json`, included in backups and restored with other application data. The history is limited to 500 records and is exposed only through the admin-protected provenance endpoint.

---

## 13. Runtime Settings Hub

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/settings`** | `GET` | Public / Admin | **Get Runtime Settings**: Public callers receive server/tracker enablement flags only. Admin callers receive the full settings object with credentials masked, including effective `tracker_states` (`unconfigured`, `paused`, `active`), `letterboxd_local_diary`, `backup_schedule`, `backup_retention_count`, `session_polling`, `notifications` (`notify_on_queue_stalled`, `notify_on_token_expiry`, and granular `failure_alerts` policy), `rules` (including `scrobble_mode`, `allowed_users`, `allowed_libraries`), `arr.watchlist_interval_seconds`, `anime_auto_detect`, `background_cloud_sync_interval_hours`, `max_event_history`, current log archive limits, external URL override/source metadata, and `sync_collection` / `sync_collection_info` (`override`, `environment`, `effective`, `source`). |
| **`/api/settings`** | `POST` / `PUT` | Admin | **Update Runtime Settings**: Updates media server listeners, tracker pause preferences, the boolean `letterboxd_local_diary` opt-in for logging without a username, credentials, reconciliation, arr (including `watchlist_interval_seconds` clamped `0`–`86400`), notifications (including `notify_on_queue_stalled`, `notify_on_token_expiry`, and `failure_alerts` category modes, `transient_retry_alerts`, `incident_reminder_24h`, `incident_recovery_alerts`, and narrowing `tracker_overrides`), `backup_schedule` (`enabled`, `interval_hours` clamped to `1`–`168`), `backup_retention_count` (`1`–`50` or `null` to reset to `.env`), `session_polling` (`enabled`, `interval_seconds` clamped to `5`–`300`, `servers` map for `plex`/`jellyfin`/`emby`), `rules` (including `scrobble_mode`, `allowed_users`, `allowed_libraries`, passing `null` resets to `.env`), `anime_auto_detect`, `background_cloud_sync_interval_hours` (`0`–`168`), `max_event_history` (`10`–`5000`), log archive limits, the optional `external_url` dashboard override (empty clears it and falls back to `EXTERNAL_URL`; invalid values return HTTP 422), and `sync_collection` (`true`, `false`, or `null` to clear the dashboard override and fall back to `SYNC_COLLECTION`; non-boolean values return HTTP 422). Overrides apply immediately without a restart; disabling `sync_collection` stops new collection writes and leaves queued `sync_collection` items pending until re-enabled. Log settings accept `logs.max_bytes` (1–64 MiB) and `logs.backup_count` (1–50), subject to the 128 MiB combined storage cap; changes are persisted and applied immediately. Notification settings accept per-event `notification_routes` with `destinations`, `severity` (`low`, `normal`, `high`, `critical`), and optional `profiles` (configured Plex usernames; empty means all profiles). |
| **`/api/settings/rules`** | `GET` | Admin | **Get Scrobble Rules**: Retrieves current scrobble rules (granular episode & movie thresholds, min duration, episode duration toggle, ignored libraries, path regex patterns). Supports `?demo=true`. |
| **`/api/settings/rules`** | `POST` | Admin | **Update Scrobble Rules**: Updates scrobble thresholds, minimum playback duration, ignored libraries, and regex patterns with automatic clamping and validation. |
| **`/api/settings/toggle`** | `POST` | Admin | **Toggle Service**: Enables/disables media server listeners or pauses/resumes trackers. |
| **`/api/settings/save-all`** | `POST` | Admin | **Save Settings Hub**: Atomically saves all Settings Hub tabs (servers, trackers, rules, notifications, and external URL override) to `data/settings.json` without server restarts. |
| **`/api/notifications/test`** | `POST` | Admin | **Test Notification Channel**: Dispatches a test message to a specified channel (`discord`, `telegram`, `ntfy`, `pushover`, `gotify`, `matrix`). Body: `{"channel": "discord"}`. A changed ntfy, Gotify, or Matrix destination requires the caller to supply its credential if one is saved. Live success returns HTTP 200 with `status`, `success`, and `message`. Live failure returns HTTP 400 with the same fields and a safe status or connection message. |
| **`/api/notifications/preview-route`** | `POST` | Admin | **Preview Event Route / Failure Policy**: Evaluates an alert route or sends a clearly labeled sample notification through the saved destinations and severity without mutating tracker or incident state. Body: `{"event": "scrobble"}` or failure preview `{"event": "failure", "category": "collection_quota", "tracker": "trakt", "dry_run": true, "is_terminal": true}`. Supports `?demo=true` simulation. |
| **`/api/notifications/incidents`** | `GET` | Admin | **List Failure Alert Incidents**: Returns redacted active and recently resolved incident-deduplication state (`open_count`, `total_suppressed`, `last_notified_at`, `incidents`, `store_status`) from `data/notification_incidents.db` without media titles or usernames. Supports `?demo=true`. |
| **`/api/notifications/incidents/{incident_key}/reset`** | `POST` | Admin | **Reset Failure Alert Incident**: Closes and resets a tracked failure incident by key so subsequent failures are eligible to alert immediately. Supports `?demo=true` simulation. |
| **`/api/notifications/digest`** | `POST` | Admin | **Dispatch Weekly Activity Digest**: Manually triggers immediate dispatch of the weekly activity digest across all active channels. Supports `?demo=true` simulation. |
| **`/api/keep-safe/sync`** | `POST` | Admin | **Trigger Keep-Safe Plex Label Sync**: Immediately runs `KeepSafeSyncManager.run_sync()` using effective Settings Hub / `.env` configuration. Supports `?demo=true` simulation. |

Runtime settings saves also require re-entering or clearing saved credentials
when an acquisition, ntfy, Gotify, or Matrix destination changes. A rejected
save returns HTTP 400 without applying the submitted settings.

---

## 14. Synthetic Webhook Testing

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/test/webhook`** | `POST` | Admin | **Webhook Simulator**: Simulates playback events (`media.play`, `media.pause`, `media.scrobble`), tests filter rules, inspects Co-Watch eligibility reasons, and optionally dispatches live to Trakt and partner. |

---

## 15. Diagnostics & Webhook Debugger

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/debug/listen-status`** | `GET` | Admin | **Webhook Listen Mode** returns `{"cursor": ..., "attempt": ...}`. Start with no filters, then poll with `after=<cursor>` for the first new attempt. `since=<epoch>` optionally limits the search. The bounded 60-second view reports server, endpoint path, HTTP status, UTC time, and `received`, `auth_rejected`, `disabled`, `payload_too_large`, or `error`. Incognito-held viewing attempts are omitted, including retained attempts whose sessions are subsequently skipped. With an `after` cursor, a response without a visible attempt keeps that cursor. Demo mode returns an empty result. |
| **`/api/debug/webhooks`** | `GET` | Admin | **Webhook Inspector History**: Returns recently captured webhook payloads eligible for disclosure (up to 25 items), endpoint provenance, processing status, structured `decision_trace` gate steps (including `loop_prevention` echoes and parser-level `user_allowed` skips when observation guarding is off), and UTC ISO-8601 timestamps. Incognito applies before the result limit, and Incognito-blocked viewings drop silently before capture. Capture redacts sensitive fields, embedded query tokens, labeled Bearer authorization values, and the configured webhook secret; processing reasons and traces also mask bare Bearer credentials. The dashboard displays times in the browser's local zone. Plex playback traces can include a `progress` step with a stable `reason_code` and `source`, plus incoming, accepted, and previous measured percentages and the previous measurement age when known. The numeric values are decimal strings. A `viewing_ref` is present when the event can be tied to a viewing. The opaque reference correlates with Plex poll debug logs and changes for a new viewing. Supports `?limit=15` and `?demo=true`. |
| **`/api/debug/webhooks`** | `DELETE` | Admin | **Clear Debugger Buffer**: Purges the in-memory ring buffer of captured raw webhook events and bounded authentication-rejection counters. |
| **`/api/debug/replay`** | `POST` | Admin (demo dry-run is public) | **Replay & Test Payload**: Live mode normally dry-runs the submitted payload; `dispatch: true` runs the live pipeline and returns its sanitized result and trace. `?demo=true` dry-runs a built-in fixture for the selected source and rejects dispatch. |

Outside demo simulation, both replay modes return a generic `filtered` response
for excluded viewings and omit parsed media details.

---

## 16. Personal Analytics

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/analytics/summary`** | `GET` | Public | **Viewing Analytics Summary**: Returns aggregated watch metrics (cumulative high-precision watch time calculated from exact media runtimes, completed scrobbles, unique titles, completed movies/episodes, star ratings, solo vs shared co-watching ratios, and media server platform distribution). Supports `?period=all\|year\|month\|week`, `?demo=true`, and the same optional filters as `/api/analytics/export`; member accounts remain scoped to their own profile, and profile selection is admin-only. |
| **`/api/analytics/export`** | `GET` | Admin | **Export Activity or Analytics**: Downloads RFC-4180 CSV or schema-versioned JSON for activity or summary data. Optional filters include start and end date (YYYY-MM-DD), profile, media type, server, tracker, and solo/shared viewing. JSON includes schema version, generation time, timezone, timestamp semantics, filters, and records or summary. |

---

### Analytics export fields and timestamps

`/api/analytics/export` accepts `kind=activity|summary` and `format=csv|json` (defaults: activity and JSON). Date filters are inclusive and use `start_date` and `end_date` in YYYY-MM-DD format. Other filters are `profile`, `media_type`, `server`, `tracker`, and `viewing` (solo or shared).

The activity feed, analytics, weekly digest, and activity file in backup downloads omit retained viewing that current Incognito protection holds. Activity feed totals and pagination use the visible rows. Independent ratings, collection actions, and explicit history removal retain their normal visibility.

Activity records contain `operation_id`, `timestamp`, `profile`, `server`, `action`, `title`, `media_type`, `progress`, `delivery_status`, `tracker_delivery`, `viewing`, and `player`. `tracker_delivery` maps tracker names to delivery states and is serialized as JSON inside CSV cells. Missing values are empty CSV cells or the record's JSON null/empty value. Text beginning with spreadsheet formula characters is prefixed with an apostrophe in CSV downloads.

JSON envelopes contain `schema_version` (currently 1), `generated_at` (UTC ISO-8601), `timezone` (the server's current local zone label), `timestamp_semantics`, `filters`, and either `records` or `summary`. Original activity timestamp text and offsets are preserved. Naive timestamps are interpreted as server local time; date filters compare aware timestamps after conversion to server local time. The timezone label describes the server at export time, rather than replacing the offset carried by individual records. Summary fields match `/api/analytics/summary`; summary CSV flattens that object into metric/value rows.

## 17. Shared and Personal Watch Lists

Watch lists are stored locally in `data/watch_lists.json` and remain independent from the Trakt `/api/watchlist` integration. Signed-in dashboard members can create private lists and view lists shared with them. Owners can grant `editor` or `viewer` access; admins can manage every list. Cookie-authenticated mutations require the dashboard's CSRF token. Existing lists without an owner remain admin-only until shared.

| Endpoint | Method | Auth | Description |
| --- | :---: | :---: | --- |
| **`/api/watch-lists`** | `GET` | Signed-in dashboard account | Return only the caller's private and shared lists, with `can_edit`, `can_manage`, and `access_role` flags. |
| **`/api/watch-lists`** | `POST` | Signed-in dashboard account | Create a private list owned by the caller. Body: `{"name":"Weekend picks"}`. |
| **`/api/watch-lists/{list_id}`** | `PATCH` | Owner or admin | Rename a list. Body: `{"name":"New name"}`. |
| **`/api/watch-lists/{list_id}`** | `DELETE` | Owner or admin | Delete a list and its items. |
| **`/api/watch-lists/{list_id}/access`** | `PUT` | Owner or admin | Replace list access grants. Body: `{"members":{"username":"editor"}}`; roles are `editor` or `viewer`, and targets must be enabled member accounts. |
| **`/api/watch-lists/{list_id}/automation`** | `PUT` | Owner or admin | Configure per-list automation (`action`: `manual`/`request`/`acquire`, `auto_remove_on_finish`: `inherit`/`on`/`off`, `auto_remove_on_arr_delete`: `inherit`/`on`/`off`, `auto_add_from_arr`: `none`/`sonarr`/`radarr`/`both`). At least one field is required; `request` requires enabled Overseerr/Jellyseerr and `acquire` requires configured Sonarr or Radarr. Imported lists reset to safe defaults. |
| **`/api/watch-lists/{list_id}/import-arr`** | `POST` | Admin + editor/owner | Import existing Sonarr series and/or Radarr movies into one Watch List (`source`: `sonarr`/`radarr`/`both`, optional `tag` label filter, `skip_watched`: boolean default `true`). Duplicates are skipped and per-list add automation is bypassed. |
| **`/api/watch-lists/{list_id}/items`** | `POST` | Owner, editor, or admin | Add a movie, TV show, or anime. Body includes `title`, `media_type`, optional `year`, `ids`, `poster_url`, up to 20 `tags`, and optional `notes` (1,000 characters maximum). Duplicate title/type/year entries in the same list are rejected. An owner-selected automatic action runs after the item is saved; its outcome is returned and persisted on the item. |
| **`/api/watch-lists/{list_id}/items/batch`** | `POST` | Owner, editor, or admin | Batch-add up to 100 items in a single request (`{"items":[...]}` reusing the item schema). Empty lists return HTTP 400. Deduplicates items (including cross-type `tv`/`anime` ID matches), skips per-item list automation, and returns `{"added": N, "skipped_duplicates": M, "errors": [...], "automation_skipped": bool}`. |
| **`/api/watch-lists/{list_id}/items/{item_id}`** | `PATCH` | Owner, editor, or admin | Update item metadata, including `tags` and `notes`. Sending an empty tags array or empty notes string clears those fields. |
| **`/api/watch-lists/{list_id}/items/order`** | `PATCH` | Owner, editor, or admin | Reorder all items. Body: `{"item_ids":["...","..."]}`; each saved item ID must appear exactly once. |
| **`/api/watch-lists/{list_id}/items/{item_id}`** | `DELETE` | Owner, editor, or admin | Remove one item. |
| **`/api/watch-lists/{list_id}/availability`** | `POST` | Signed-in list member + CSRF | Refresh and save each item's availability from configured Sonarr/Radarr libraries and Overseerr/Jellyseerr. Matching uses provider IDs; the response includes a check time and per-service states. Request-service lookups run in bounded batches. |
| **`/api/watch-lists/{list_id}/items/{item_id}/request`** | `POST` | Admin + CSRF | Request one item with its exact TMDb ID through Overseerr/Jellyseerr. Existing or pending media is skipped; approval behavior remains controlled by the request service. |
| **`/api/watch-lists/anime-search`** | `GET` | Signed-in dashboard account | Search AniList by `title` and optional `year`; returns a suggested item or `{"match":null}`. |
| **`/api/watch-lists/import/preview`** | `POST` | Admin | Validate JSON or exported TXT before applying. Body: `{"data":<JSON object or text>,"replace":false}`. Reports list/item counts and duplicates. |
| **`/api/watch-lists/import`** | `POST` | Admin | Apply validated import. `replace:false` merges items into same-name lists and adds new lists; `replace:true` replaces all lists. Duplicate items are skipped and counted. |
| **`/api/watch-lists/export`** | `GET` | Admin | Download all lists as lossless JSON (`?format=json`) or readable TXT (`?format=txt`). The dashboard also copies the TXT representation to the clipboard. |

Import and export remain admin-only and preserve the existing formats. Imported lists never transfer local ownership or access grants. TXT format uses `## List name` headings and `[movie]`, `[tv]`, or `[anime]` item lines. JSON retains IDs, ordering, tags, notes, and metadata; TXT retains list names, titles, types, years, tags, and notes while remaining able to read earlier TXT exports.

Availability snapshots are stored per item with the last check time. The request endpoint requires an exact TMDb ID and delegates approval to the configured request service. Direct Radarr/Sonarr acquisition continues through the existing catalog selection dialog.

### Onboarding, Wrapped, Encrypted Snapshots & Beta Self-Test (Phase 4)

| Endpoint | Method | Auth | Description |
| :--- | :--- | :--- | :--- |
| **`/api/onboarding/status`** | `GET` | Admin (or `?demo=true`) | Returns first-run setup checklist status (`needs_setup`, `steps.{server_ready,tracker_ready,webhook_tested}`, `enabled_servers`, `primary_tracker`). |
| **`/api/analytics/wrapped`** | `GET` | Admin, Member (self), or `?demo=true` | Returns a privacy-shielded, Incognito-respecting Monthly (`period=month`) or Annual (`period=year`) viewing Wrapped summary with optional `year`, `month`, and admin-only `profile`. |
| **`/api/diagnostics/self-test`** | `POST` | Admin (or `?demo=true`) | Runs strictly non-destructive, read-only smoke tests across Community Beta integrations (`jellyfin`, `emby`, `anilist`, `mal`, `tmdb`, `letterboxd`, or `all`). |
| **`/api/notifications/digest`** | `POST` | Admin (or `?demo=true`) | Accepts optional `days` (`1..366`, default `7`) and admin-only `profile` query parameters for custom-window and per-member digests. |
| **`/api/backup/snapshots`** | `POST` | Admin | Accepts optional `X-Backup-Passphrase` header to encrypt the stored local snapshot with AES-256-GCM. |

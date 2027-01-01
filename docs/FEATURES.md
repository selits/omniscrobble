# Omniscrobble — Feature Guides & Deep Dives

This document provides in-depth technical guides for Omniscrobble's advanced capabilities, including multi-user co-watching, cross-tracker reconciliation, Sonarr/Radarr content bridging, offline resilience, and multi-channel notifications.

---

## Table of Contents

1. [Watch Together (Co-Watching) & Household Multi-Tenancy](#1-watch-together-co-watching--household-multi-tenancy)
2. [Two-Way Synchronization & Multi-Server Reconciliation](#2-two-way-synchronization--multi-server-reconciliation)
3. [Content Bridge & *Arr Automation](#3-content-bridge--arr-automation)
4. [Persistent Offline Queue & Disaster Recovery](#4-persistent-offline-queue--disaster-recovery)
5. [Library Filtering & Trakt Collection Sync](#5-library-filtering--trakt-collection-sync)
6. [Multi-Channel Notifications & Throttling](#6-multi-channel-notifications--throttling)
7. [Homelab Observability & Prometheus Scrape](#7-homelab-observability--prometheus-scrape)
8. [Multi-Theme Palette Engine & Accents](#8-multi-theme-palette-engine--accents)
9. [Ambient Visuals, Display Density & Card Customization](#9-ambient-visuals-display-density--card-customization)
10. [Production Security & Self-Healing Resilience](#10-production-security--self-healing-resilience)
11. [Scrobbler Fidelity & Multi-Server Real-Time Mirroring](#11-scrobbler-fidelity--multi-server-real-time-mirroring)
12. [In-Browser Webhook Inspector & Payload Debugger](#12-in-browser-webhook-inspector--payload-debugger)
13. [Personal Viewing Analytics](#13-personal-viewing-analytics)
14. [Dashboard Workspaces & Navigation](#14-dashboard-workspaces--navigation)
15. [Shared and Personal Watch Lists](#15-shared-and-personal-watch-lists)
16. [Explainable Sync History](#16-explainable-sync-history)
17. [Guided Setup and Recovery Checks](#17-guided-setup-and-recovery-checks)
18. [Backup Restore Preview](#18-backup-restore-preview)
19. [Backup, Restore, and Recovery](#19-backup-restore-and-recovery)
20. [Reconciliation Preview and Approval](#20-reconciliation-preview-and-approval)
21. [Tracker Capability Registry](#21-tracker-capability-registry)
22. [Flexible Event Automation Rules](#22-flexible-event-automation-rules)
23. [Cross-Tracker Ratings Reconciliation](#23-cross-tracker-ratings-reconciliation)
24. [Authoritative Scrobble Thresholds](#24-authoritative-scrobble-thresholds)
25. [Actionable Up Next & Upcoming Drop Alerts](#25-actionable-up-next--upcoming-drop-alerts)
26. [Trakt-Optional Primary Mode, Post-Watch *Arr Hygiene & Letterboxd CSV Import](#26-trakt-optional-primary-mode-post-watch-arr-hygiene--letterboxd-csv-import)
27. [Onboarding, Wrapped, Encrypted Backups & Beta Self-Test](#27-onboarding-wrapped-encrypted-backups--beta-self-test)

---

## 1. Watch Together (Co-Watching) & Household Multi-Tenancy

When watching movies or TV series together on a shared living room profile or across family rooms, Omniscrobble automatically dual-scrobbles watch history to **both** your Trakt profile and your partner's profile simultaneously, while keeping solo binges exclusive to your own account. For households with 3 or more members, the **Household Routing Engine** extends this into arbitrary multi-profile routing.

```mermaid
flowchart LR
    A["Media Server Webhook\n(Plex / Jellyfin / Emby)"] --> B{"Eligibility & Household Rules"}
    B -- "Solo Content / Personal Device" --> C["Primary Trakt Account"]
    B -- "Shared Show & Living Room TV" --> C
    B -- "Shared Show & Living Room TV" --> D["Partner Trakt Account\n(Dual Scrobble)"]
    B -- "Rule: Living Room Family" --> E["Kids Profile & Roommates\n(Multi-Tenant Target)"]
```

### Key Capabilities

- **Household Multi-Tenant Routing (3+ Users)**: Configure granular routing rules targeting arbitrary user profiles (`data/tokens/{username}_tokens.json`) based on playback device (e.g. `Living Room Apple TV`), media types (`movie`, `episode`), and shows (`*` or specific series).
- **Dynamic Show Whitelist**: Define shared series in `.env` or manage them on the fly directly from the dashboard without service restarts. Includes live Sonarr autocomplete.
- **Hardware Player Filtering (`CO_WATCH_PLAYERS`)**: Restrict dual-scrobbling to specific devices (such as living room Apple TVs or Nvidia Shields) so playback on bedroom phones or tablets remains solo.
- **Movie Co-Watching:** Toggle global movie dual-sync with 1 click on the dashboard (`POST /api/cowatch/settings`, persisted in `data/cowatch_settings.json` across restarts and included in backups), automatically co-watch movies listed on any shared household Watch List, or toggle **Co-Watch Movie / Solo Only** per active movie session directly on the Now Playing card (`POST /api/cowatch/session-override`). Incognito Mode always takes precedence over Co-Watch overrides.
- **Partner Token Isolation**: Partner credentials are stored securely in dedicated token files (`data/tokens/{username}_tokens.json`) with independent OAuth refresh cycles.
- **Partner Multi-Tracker Cloud Destinations**: Partners can link their own Simkl, AniList, and MAL accounts alongside Trakt for automatic household routing. Manual playback, watched, and removal actions use the partner's Trakt profile when the request includes Trakt or uses the default selection.

### Configuration

```ini
# Partner Trakt username
CO_WATCH_USER=partner_username

# Comma-separated list of TV show titles to dual-scrobble
CO_WATCH_SHOWS=The Bear, Severance, House of the Dragon, Succession

# (Optional) Comma-separated player device names to restrict dual-scrobbling to
CO_WATCH_PLAYERS=Living Room Apple TV, Shield TV Pro, LG OLED C2
```

### Authorization

1. Open `http://<your-server-ip-or-domain>:<PORT>/auth?user=partner_username` in your web browser.
2. Have your partner sign in to Trakt and enter the 8-character activation code at [trakt.tv/activate](https://trakt.tv/activate).
3. Once authorized, all shared viewing on designated players will automatically scrobble to both profiles.

> 📖 For full multi-user variable options, see [**Watch Together & Multi-User Accounts**](../CONFIGURATION.md#5-watch-together--multi-user-accounts) in `CONFIGURATION.md`.

---

## 2. Two-Way Synchronization & Multi-Server Reconciliation

Standard scrobbling is one-directional (Media Server $\to$ Trakt). Omniscrobble features a bi-directional reconciliation engine that bridges your media server libraries (**Plex**, **Jellyfin**, **Emby**) with your Trakt and Simkl cloud history—or synchronizes watched state and star ratings directly between two media servers (**Plex $\leftrightarrow$ Jellyfin / Emby**) even when Trakt is paused or unconfigured.

### Supported Platforms & Status

| Platform | Direct API Sync | Watched Status | Star Ratings | Verification Status |
| :--- | :---: | :---: | :---: | :--- |
| **Plex** | ✅ Yes | ✅ Yes | ✅ Yes | ✅ **Verified** (Maintainer daily driver) |
| **Jellyfin** | ✅ Yes | ✅ Yes | ✅ Yes | 🧪 **Community Beta** (Unit-tested to MediaBrowser spec) |
| **Emby** | ✅ Yes | ✅ Yes | ✅ Yes | 🧪 **Community Beta** (Unit-tested to MediaBrowser spec) |
| **Trakt.tv** | ✅ Yes | ✅ Yes | ✅ Yes | ✅ **Verified** (Primary cloud tracker) |
| **Simkl** | ✅ Yes | ✅ Yes | ✅ Yes | ✅ **Verified** (Dual-tracker engine) |

### Reconciliation Capabilities

The reconciliation workspace supports two-way Trakt/TMDb rating updates for movies and TV shows. TMDb-rated account lists are read through the authenticated, paginated account endpoints; only exact shared TMDb IDs are eligible, and title-only matches are skipped. Rating differences show both possible actions, while one-sided ratings can be sent to the other service. Ratings are previewed in the diff and applied only for selected rows. TMDb does not provide a watched-history list through these account-rated endpoints, so this path covers ratings only.

For a conflicting Trakt–Simkl movie rating, the **Rating conflict policy** control supports manual selection, preferring Trakt, preferring Simkl, or choosing the newest rating when both `rated_at` timestamps are available. Bulk apply under manual selection leaves conflict pairs untouched. The engine rejects applying both opposite actions for the same conflict. Missing or equal timestamps stop the newest policy and require a source preference or manual choice.

- **Direct Server-to-Server Reconciliation (`mode="server_to_server"`)**: Compare and synchronize watched state and ratings directly between **Plex**, **Jellyfin**, and **Emby** inside the Two-Way Library Reconciliation modal without requiring Trakt as an intermediary. Matches strictly by canonical external GUIDs (`imdb`, `tmdb`, `tvdb`, plus season/episode coordinates), skips ambiguous or title-only entries, suppresses echo webhooks automatically, honors `EligibilityPolicy` / Incognito exclusions, and never clears source watched flags. Supports Two-Way, `Source → Target`, and `Target → Source` direction filters.
- **Intelligent GUID Matching**: Compares Trakt cloud history against your libraries via IMDb, TMDb, and TVDb IDs, detecting discrepancies:
  - `Trakt Only`: Watched on Trakt but unwatched on the media server.
  - `Server Only`: Watched on the media server but unrecorded on Trakt.
  - `Rating Mismatch`: Star rating differences between platforms.
- **Smart Echo Loop Prevention (`LoopPreventionManager`)**: An in-memory TTL cache drops outgoing webhooks triggered by server updates during reconciliation, preventing infinite scrobble ping-pong loops.
- **Interactive Diff & Selective Sync UI**: Inspect all discrepancies on the dashboard, filter by discrepancy type, select specific titles, and trigger 1-click batch updates with real-time progress bars.
- **Memory-Efficient Chunked Discrepancy Streamer**: For massive media libraries (10,000+ items), the reconciliation scanner streams diffs in paginated chunks (`GET /api/sync/diff?cursor=...&limit=50`), maintaining sub-50MB RAM consumption and sub-second UI responsiveness.
- **Automated Background Cloud Reconciliation**: An asynchronous background worker (`CloudSyncManager`) periodically reconciles watch history, applies the configured media-server direction, and generates Letterboxd RFC-4180 CSV snapshots (`data/exports/letterboxd_diary.csv`). It records successful writes when they finish, retains a bounded admin-only audit of server-to-Trakt history imports, and prevents overlapping reconciliation requests (`HTTP 409 Conflict`). Server reconciliation logs the trigger, direction, elapsed time, and counts for discovered, selected, reconciled, skipped, failed, and remaining items when a batch ends. Automatic watched updates defer when the same item is playing, paused, or still completing a tracker write. Deferred items remain available for a later scan. Manual reconciliation stays available.
- **1-Click Webhook Auto-Registration**: Automatically registers Omniscrobble's webhook endpoint in Plex (via `plex.tv/api/v2/user/webhooks`), Jellyfin (via Webhook plugin configuration), and Emby (via `/Webhooks`) directly from the Settings Hub, eliminating manual copy-pasting.

### Two-Way Sync Configuration

```ini
# Direct Media Server API Access for Reconciliation
PLEX_URL=http://<your-server-ip-or-domain>:32400
PLEX_TOKEN=your_plex_token_here

JELLYFIN_URL=http://<your-server-ip-or-domain>:8096
JELLYFIN_API_KEY=your_jellyfin_api_key_here
JELLYFIN_USER_ID=your_jellyfin_user_id_here

EMBY_URL=http://<your-server-ip-or-domain>:8096
EMBY_API_KEY=your_emby_api_key_here
EMBY_USER_ID=your_emby_user_id_here
```

> 📖 For visual token extraction guides, see [**Media Server Credentials & Webhook Setup**](../CONFIGURATION.md#2-media-server-credentials--webhook-setup) in `CONFIGURATION.md`.

---

## 3. Content Bridge & *Arr Automation

The **Content Bridge** connects your personal Trakt Watchlist (`/sync/watchlist`) directly to **Radarr** and **Sonarr** for automated media acquisition and instant Trakt collection sync upon download.

Admins can also search Sonarr and Radarr catalogs from the dashboard or with `Cmd+K`, choose the service's root folder and quality profile, and add a result with monitoring/search options. Series can optionally be enrolled in Co-Watch during addition; that checkbox starts unchecked and the API defaults `enable_cowatch` to `false`.

```mermaid
flowchart LR
    A["Trakt Watchlist\n(Bookmarked items)"] --> B["Omniscrobble\nContent Bridge"]
    B --> C["Sonarr / Radarr\nLookup API"]
    C --> D{"Duplicate in Library?"}
    D -- "No" --> E["Add to *Arr as Monitored\n& Trigger Search"]
    D -- "Yes" --> F["Skip Gracefully"]
```

### Automation Features

- **Automated Watchlist Ingestion**: Scans your Trakt Watchlist for newly bookmarked movies and shows, checking for duplicates before queuing.
- **Intelligent Quality & Root Routing**: Queries Sonarr/Radarr lookup APIs by TMDb/TVDb ID, automatically selecting valid root folders and quality profiles.
- **Instant Indexer Search**: Adds media as monitored and immediately initiates indexer search requests when `SEARCH_ON_ADD=true`.
- **Overseerr & Jellyseerr Request Bridge**: Intelligently routes Trakt Watchlist bookmarks to Overseerr/Jellyseerr requests (honoring user quotas, quality profiles, and approval workflows) as an alternative to direct Sonarr/Radarr ingestion, falling back automatically if disabled or media already exists.
- **Download & Collection Webhooks**: Ingests Sonarr and Radarr `Download` notifications to instantly update your Trakt collection with exact media specs (resolution, audio codec, and channels).
- **Ecosystem Health Monitor**: Monitor server latency, versions, and trigger 1-click manual watchlist syncs directly from the dashboard (`GET /api/ecosystem`).

### Content Bridge Configuration

```ini
# Enable Trakt Watchlist -> *Arr Auto-Grab
AUTO_ADD_FROM_WATCHLIST=true
SEARCH_ON_ADD=true
ARR_WATCHLIST_INTERVAL=3600

# Sonarr (TV Shows)
SONARR_ENABLED=true
SONARR_URL=http://<your-server-ip-or-domain>:8989
SONARR_API_KEY=your_sonarr_api_key_here

# Radarr (Movies)
RADARR_ENABLED=true
RADARR_URL=http://<your-server-ip-or-domain>:7878
RADARR_API_KEY=your_radarr_api_key_here
```

> 📖 For Quality Profile IDs and Root Folder configuration, see [**Acquisition Stack (*Arr Automation)**](../CONFIGURATION.md#3-acquisition-stack-arr-automation) in `CONFIGURATION.md`.

---

## 4. Persistent Offline Queue & Disaster Recovery

Omniscrobble provides enterprise-grade resilience to protect your watch history during upstream tracker outages, internet interruptions, and host migrations.

```mermaid
stateDiagram-v2
    [*] --> WebhookReceived
    WebhookReceived --> DispatchToTracker
    DispatchToTracker --> Success: 200 / 201 OK
    DispatchToTracker --> SQLiteQueue: 5xx Outage / 429 Rate Limit
    DispatchToTracker --> LogDiscard: 400 Bad Request
    SQLiteQueue --> BackgroundDrainer: Exponential Backoff
    BackgroundDrainer --> DispatchToTracker: Retry Attempt
    Success --> [*]
    LogDiscard --> [*]
```

### SQLite Offline Queue (`data/queue.db`)

- **Persistent Buffering**: Transient failures are retained in an ACID-compliant SQLite database. Definite 429 rejections enter the automatic queue; uncertain history/scrobble writes are saved as failed for explicit recovery.
- **Intelligent Classification**: Differentiates between recoverable transient errors (HTTP 500/502/503/504, 429, timeouts) and permanent errors (HTTP 400/404), discarding malformed requests to prevent queue poisoning.
- **Exponential Backoff Worker**: A background worker drains pending queue items as soon as connectivity recovers, honoring upstream `Retry-After` headers.
- **Concurrent Worker Safety**: Queue items are atomically claimed with a five-minute lease so a background worker and an administrator-triggered retry do not dispatch the same item at once. Expired claims are recovered after a worker stops.
- **Queue provenance** keeps available source account and playback session facts independently of the recipient tracker profile. Backup captures committed queue rows, including writes that are still in the SQLite WAL. Restoring a queue during an active delivery returns a conflict.
- **Retry Safety**: Trakt and Simkl history writes that may have reached the tracker are held for item-level retry and explicit duplicate-history confirmation. The shared outcome decision covers standard and automation-routed Trakt and Simkl completions, household Trakt delivery, manual Trakt and Simkl submissions, and queue replay. A Simkl retry replays the original native stop or direct history write and updates only Simkl delivery. Standard and automation-routed playback saves the pending Simkl operation before contacting Trakt. The queue can send it after the five-minute hold for live dispatch expires. Trakt and Simkl sends acquire a processing lease before contacting the provider. If the process exits during delivery, the operation requires confirmation after its lease expires. A send interrupted before Activity creation can be recovered through Queue. Household Trakt and Simkl history reserve the initial send, and Trakt reserves any episode-matching fallback. Recovery uses the saved partner profile and keeps the owner and other household results separate. A disconnected partner Simkl profile holds its queued write until it reconnects. A later exception does not requeue an earlier successful live write. Definite HTTP 429 rate-limit responses remain eligible for automatic retry. Other queued operations use the existing automatic transient retry policy.

| Queued operation | Ambiguous timeout or server error | Definite HTTP 429 |
| --- | --- | --- |
| `sync_history`, `scrobble_stop`, `simkl_sync_history` | Mark failed and require explicit confirmation before retry, since the tracker may have accepted the write. | Keep eligible for automatic retry. |
| Other supported queue operations | Follow the existing automatic transient retry policy. | Keep eligible for automatic retry. |

- **Automated Retention & Pruning (`POST /api/queue/prune`)**: To prevent unbounded SQLite disk growth over years of operation, the background worker automatically prunes successfully completed and expired offline queue records older than 90 days during its daily maintenance sweep. Administrators can also trigger on-demand queue pruning via the REST API.

### 1-Click System Backup & Restore

- **Snapshot Export (`GET /api/backup`)**: Downloads settings, household routing and Co-Watch rules, primary and named profile OAuth files, and SQLite snapshots.
- **Restore (`POST /api/restore`)**: Preview the supported files that will be replaced, preserved, or merged. The restore validates the entire archive before applying it.

---

## 5. Library Filtering & Trakt Collection Sync

### Library Section Whitelisting & Blacklisting

Isolate personal, home video, or fitness recordings from being scrobbled to public tracker profiles:

```ini
# Only scrobble items from these libraries:
ALLOWED_LIBRARIES="Movies, TV Shows, Anime"

# Or exclude specific libraries:
EXCLUDED_LIBRARIES="Home Videos, Fitness, Recorded TV"
```

### Automated Trakt Collection Sync

When enabled (`SYNC_COLLECTION=true`), newly imported media (`library.new`) is submitted directly to your Trakt collection with parsed technical specifications:

- **Resolution**: 4K UHD, 1080p, 720p, SD.
- **Audio Codec**: TrueHD Atmos, DTS-HD MA, EAC3, AC3, AAC, FLAC.
- **Audio Channels**: 7.1, 5.1, 2.0.

---

## 6. Multi-Channel Notifications & Throttling

Deliver real-time notifications with rich poster artwork, star ratings, and direct links when media is scrobbled, rated, or added to your collection.

### Supported Channels

| Channel | Configuration Keys | Embed Support |
| :--- | :--- | :---: |
| **Discord** | `DISCORD_WEBHOOK_URL` | Rich Embeds with Posters & Action Row Link Buttons |
| **Telegram** | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Markdown Messages |
| **Ntfy** | `NTFY_URL`, `NTFY_AUTH_TOKEN` | Push Notifications |
| **Pushover** | `PUSHOVER_USER_KEY`, `PUSHOVER_API_TOKEN` | Priority Push Alerts |
| **Gotify** | `GOTIFY_URL`, `GOTIFY_TOKEN`, `GOTIFY_PRIORITY` | Self-Hosted Push Alerts |
| **Matrix** | `MATRIX_HOMESERVER_URL`, `MATRIX_ACCESS_TOKEN`, `MATRIX_ROOM_ID` | Formatted Room Alerts |

### Event Notification Toggles

```ini
NOTIFY_ON_SCROBBLE=true
NOTIFY_ON_RATE=true
NOTIFY_ON_COLLECTION=true
NOTIFY_ON_FAILURE=true
```

### Scheduled Weekly Activity Digest

Omniscrobble includes a built-in background scheduled digest engine (`DigestManager`) that automatically compiles 7-day watch activity metrics (total watch time, completed movies & episodes, ratings, co-watched sessions, active media servers, and playback clients) and dispatches formatted reports across all enabled notification channels.

```ini
# Weekly digest configuration
WEEKLY_DIGEST_ENABLED=true
WEEKLY_DIGEST_DAY=sunday
WEEKLY_DIGEST_HOUR=20
```

### Dashboard Runtime Configuration & Channel Testing

All notification channels, event toggles, per-event channel destinations, severity, profile subscriptions, and weekly digest settings can be configured live from the **Settings Hub ⚙️ &rarr; 🔔 Notifications** tab without editing `.env` or restarting services. Scrobbles, ratings, collection, acquisitions, playback starts, queue recovery, token expiry, weekly digests, and sync failures can each select their own configured destinations. Media events can be limited to selected configured Plex profiles; an empty selection includes all profiles. Ntfy, Pushover, and Gotify receive the selected severity as push priority; Discord, Telegram, and Matrix retain their channel-specific formatting. With no saved route preference, events continue to use every configured channel.

Set the user-accessible Omniscrobble address in **Settings Hub → General → Server Access** or with `EXTERNAL_URL`. Token expiration notifications use this validated address for re-authorization actions. If it is missing, notifications explain how to re-authorize from Settings and omit the action URL; the app never substitutes its bind address or an untrusted request host.

- **1-Click Test Buttons**: Verify delivery for Discord, Telegram, Ntfy, Pushover, Gotify, or Matrix with instant visual status feedback directly in the modal.
- **Route Preview & Failure Policy Dry-Run**: Review selected channels, effective category/tracker mode, and incident suppression status before saving preferences or sending a labeled sample.
- **Send Sample Through Route**: Send a labeled sample to the saved event destinations to verify the complete routing setup without creating a media activity record or mutating incident state.
- **⚡ Send Digest Now**: Test and immediately trigger a full activity digest across active notification channels or in demo mode.
- **Credential Privacy**: Webhook URLs, bot tokens, auth tokens, and user keys are shielded (`••••••••`) in UI inputs and API payloads. Channel test failures report an HTTP status or connection failure. Captured outgoing HTTP request logs redact the destination URL.

### Granular Failure Alerts & Persistent Incident Deduplication

In **Settings Hub → 🔔 Notifications → Failure Alerts**, failure notifications are classified by operational category (`watch_history`, `realtime_playback`, `collection_quota`, `collection_failure`, `reconciliation`, `cowatch`) so non-critical playback rejections do not flood channels while terminal watch-history failures remain actionable:

- **Per-Category Delivery Modes**: Configure each category independently as `all` (immediate attempts within the 30-minute per-operation/channel cooldown), `terminal_only` (suppresses automatic transient retries unless **Transient Retry Alerts** is enabled), `first_incident` (once per incident across restarts until recovered or reset), or `off`.
- **Narrowing Tracker Overrides**: Optional per-tracker overrides (`trakt`, `simkl`, `anilist`, `mal`, `tmdb`, `letterboxd`) can further restrict a category (e.g., silence Simkl realtime playback without suppressing Trakt watch history) without bypassing category `off` or master `NOTIFY_ON_FAILURE=false`.
- **Incident Lifecycle & System Reset**: Open failure incidents persist in SQLite (`data/notification_incidents.db`) per `(tracker, account_scope, category, reason_code)`—with watch-history/rating/manual incidents scoped per operation—and track per-channel delivery atomically. Enable optional **24h Incident Reminders** or **Recovery Notifications**, or inspect/reset open incidents from the **System → Alert Incidents** card (`GET /api/notifications/incidents`, `POST /api/notifications/incidents/{incident_key}/reset`).
- **Independent Operational Alerts**: Token expiration alerts keep an independent 24-hour per-service cooldown, and stalled-queue / backup failure alerts remain unaffected by tracker incident suppression.

> 📖 For step-by-step bot setup and webhook creation, see [**Multi-Channel Notification Setup**](../CONFIGURATION.md#6-multi-channel-notification-setup) in `CONFIGURATION.md`.

---

## 7. Homelab Observability & Prometheus Scrape

Omniscrobble exposes native Prometheus metrics at `/metrics` when `PROMETHEUS_METRICS_ENABLED=true`.

### Prometheus Scrape Job Configuration

Add the following job to your Prometheus server `prometheus.yml`:

```yaml
scrape_configs:
  - job_name: 'omniscrobble'
    metrics_path: '/metrics'
    scrape_interval: 15s
    scrape_timeout: 10s
    static_configs:
      - targets: ['<your-server-ip-or-domain>:<PORT>']
```

### Real-Time Terminal Log Viewer

- Access live service logs directly from the dashboard modal (`GET /api/logs`).
- Sanitized application logs are also archived in `data/logs/` with size-based rotation and configurable bounded retention; the default is one active 10 MiB file plus five archives. Downloadable backup snapshots include the active log and retained archives.
- Admins can change the maximum file size and archive count directly from the Live Logs viewer; changes apply immediately and persist with runtime settings.
- Dashboard logs use the owning app's ring buffer and private rotating archive on systemd and Docker. Operators can read process-wide `journalctl` records outside the dashboard. Routine HTTP success and redirect records appear at DEBUG when enabled. HTTP failures remain visible, and scoped outbound records show the method and status without the provider URL.
- **Automated Secret Redaction**: All query tokens (`?token=...`), Bearer headers, and media server API keys are scrubbed before reaching the browser.
- **Interactive Controls**: Filter by log severity (`INFO`, `WARNING`, `ERROR`), search by keyword, and auto-scroll live log streams.

> 📖 For full metric type specifications and Prometheus query examples, see [**Prometheus Metrics**](./API.md#prometheus-metrics) in `docs/API.md`.

---

## 8. Multi-Theme Palette Engine & Accents

Omniscrobble includes a client-side appearance engine featuring 8 curated dark palettes, a light palette, system appearance matching, and 9 accent colors. Text size, reduced motion, high contrast, display density, card visibility, card ordering, and pinned cards are also available in the Settings Hub. These choices are saved per browser in `localStorage`.

### Curated Dark Palettes

| Palette | Description | Base Tone |
| :--- | :--- | :--- |
| **Slate** | Oceanic Slate (Default) | Deep navy slate `#0f172a` |
| **OLED** | True Black | Pure black `#000000` for OLED displays |
| **Nord** | Arctic Frost & Polar Night | Muted arctic blue-gray `#242933` |
| **Catppuccin** | Mocha | Warm, comforting dark `#181825` |
| **Tokyo Night** | Cyberpunk Neon Dark | Modern deep indigo `#1a1b26` |
| **Dracula** | Vampire Contrast | Classic high-contrast dark `#21222c` |
| **Emerald** | Forest Obsidian | Rich dark pine `#061a14` |
| **Rosé Pine** | Natural Aesthetic | Soft vintage pine `#191724` |

### Primary Accent Highlights

Customize buttons, links, and system badges with 9 accent colors: `Sky` (default blue), `Amber`, `Trakt Red`, `Plex Gold`, `Jellyfin Purple`, `Emerald Green`, `Cyan`, `Rosé Pink`, and `Mauve`.

### Zero-FOUC (Flash of Unstyled Content)

Theme selections are persisted in browser `localStorage` and restored via an inline synchronous `<head>` script prior to DOM rendering, guaranteeing zero flicker or flash of unstyled content during navigation or reloads.

### Global Keyboard Shortcuts

Control Omniscrobble quickly with keyboard navigation:

- <kbd>T</kbd>: Cycle to the next theme palette.
- <kbd>S</kbd>: Open the Settings Hub modal.
- <kbd>L</kbd>: Open the Live Terminal Log viewer.
- <kbd>R</kbd>: Refresh live activity feed and offline queue status.
- <kbd>?</kbd>: Open the Keyboard Shortcuts reference modal.
- <kbd>Esc</kbd>: Close the active modal dialog.

---

## 9. Ambient Visuals, Display Density & Card Customization

Omniscrobble provides interface customization options designed for desktop browsers, home theater setups, and wall-mounted dashboard tablets.

### Ambient Stream Poster & Frosted Backdrop

The active playback banner card dynamically presents media artwork extracted from media server payloads:

- **Frosted Glass Ambient Backdrop**: A wide, ambient-blurred backdrop (`filter: blur(35px); opacity: 0.22`) renders behind active playback information, echoing modern streaming interfaces.
- **Leading Poster Thumbnail**: High-resolution movie and episode artwork with a smooth fallback icon (`🎬`) for untracked home videos.
- **CDN Resolution Fallback**: When media servers provide local or relative thumbnail URLs, Omniscrobble automatically resolves poster and fanart backdrops via the Metahub CDN (`https://images.metahub.space/`) using standard IMDb IDs.

### Display Density Modes

Toggle between two display density modes directly from the **Appearance** tab in the Settings Hub:

- **Comfortable** (Default): Spacious layout with generous card padding (24px) and relaxed table heights.
- **Compact**: Condensed spacing with streamlined card padding (14px) and tighter table row heights. Specifically optimized for wall-mounted tablet displays (such as iPad, Amazon Fire HD, and WallPanel kiosks) to fit all essential scrobbler telemetry without requiring vertical scrolling.
- **Zero-FOUC**: The chosen density mode is saved to `omniscrobble_density` in `localStorage` and injected during early document parsing via an inline `<head>` script, ensuring no flash of unstyled content on reload.

### Dashboard Card Customization

Customize the dashboard to display only the features you actively use:

- **Individual Card Visibility**: Turn off cards you do not need (such as *Arr Content Bridge if you don't run Sonarr/Radarr, Watch Together if viewing solo, or Two-Way Reconciliation if you only perform real-time scrobbling).
- **Instant Toggles**: Manage card visibility in the Settings Hub Appearance tab with live preview.
- **Workspace Layout**: Move cards within each workspace, pin cards to the top, and reset ordering or pins independently from visibility.
- **Accessibility**: Choose a smaller or larger interface scale, reduce animation, and increase contrast for borders, text, and focus indicators.
- **System Palette**: Follow the browser’s light or dark color preference automatically, or select the Light palette directly.
- **Independent Resets**: Reset visibility separately from card ordering and pins.
- **Pre-Render Style Injection**: Disabled cards are suppressed before first paint via an inline `<style id="fouc-card-style">` element, preventing layout shift on page load.

---

## 10. Production Security & Self-Healing Resilience

Omniscrobble implements an enterprise-grade defense-in-depth security model and proactive token health lifecycle engine designed to prevent unauthorized credential tampering, mitigate cross-site attacks, and eliminate authentication dropouts before they disrupt background scrobbling.

```mermaid
flowchart TD
    subgraph Defense ["🛡️ Security Hardening"]
        RL["Sliding-Window Rate Limiter<br/>(5 attempts / 60s &rarr; HTTP 429)"]
        CSRF["Double-Submit Cookie CSRF<br/>(X-CSRF-Token Matching)"]
        Crypto["AES-256-GCM At-Rest Encryption<br/>(PBKDF2-HMAC-SHA256, 100k iter)"]
    end

    subgraph Healing ["🔄 Self-Healing Token Lifecycle"]
        Worker["Token Health Background Worker<br/>(Periodic 6-Hour Cycle)"]
        Evaluate{"Window <= 24h Expiry?"}
        Proactive["Proactive Token Refresh<br/>(Trakt / Simkl)"]
        Alert["Push Re-Auth Alert<br/>(Discord / Telegram / Ntfy / Pushover)"]
    end

    Defense --> OmniscrobbleCore["Omniscrobble Core Engine"]
    Worker --> Evaluate
    Evaluate -- Yes --> Proactive
    Proactive -- "Failure or Manual Action Needed" --> Alert
```

### 1. At-Rest Token & Configuration Encryption

When `CONFIG_ENCRYPTION_KEY` is provided in `.env` or system environment:

- **AES-256-GCM Symmetric Encryption**: All sensitive token files (`trakt_tokens.json`, `simkl_tokens.json`, `mal_tokens.json`, `anilist_token.json`, and all partner accounts in `data/tokens/*.json`) as well as dynamic settings (`data/settings.json`) are encrypted at rest with authenticated AES-256-GCM.
- **Key Derivation (PBKDF2-HMAC-SHA256)**: Encryption keys are derived using 100,000 iterations with 16-byte cryptographically secure random salts.
- **Passphrase-Protected Backups**: The `/api/backup` export endpoint accepts a custom passphrase to encrypt zip archives into authenticated JSON envelopes (`OPBK`), preventing credential leaks in cloud backups.
- **Backward-Compatible Fallback**: If `CONFIG_ENCRYPTION_KEY` is unset, Omniscrobble seamlessly reads and writes standard unencrypted JSON files without migration headaches.

### 2. Double-Submit Cookie CSRF Protection

- **Cookie-Authenticated Mutating Gates**: When administrative access is granted via browser cookies (`admin_token`), all state-changing HTTP requests (`POST`, `DELETE`, `PUT`, `PATCH`) require a cryptographically matching `X-CSRF-Token` header.
- **Transparent `window.fetch` Interceptor**: The web dashboard automatically injects `X-CSRF-Token` from the `csrf_token` cookie into all outbound requests, ensuring zero friction for authorized users.
- **External Webhook Isolation**: Media server webhooks and automated scripts authenticating via `?token=` query parameters or `x-webhook-secret` headers bypass CSRF checks, ensuring automated scripts and local media servers continue to operate unimpeded.
- **Cookie SameSite Policies**: Configurable `COOKIE_SAMESITE` (default `lax`) enforces strict origin isolation on session cookies.

### 3. Sliding-Window Unlock Rate Limiting

- **Brute-Force Lockout**: The `/api/admin/unlock` endpoint tracks failed password attempts per client IP. After 5 consecutive failures within a rolling 60-second window, subsequent attempts are rejected with `HTTP 429 Too Many Requests` and a standard `Retry-After: 60` response header.
- **Sanitized Audit Telemetry**: All lockout events and invalid unlock attempts emit sanitized warning logs (`log_mgr.sanitize_line(client_ip)`), preventing terminal injection or log tampering.

### 4. Proactive Token Expiration & Push Health Alerts

- **Proactive Renewal Engine (`TokenHealthMonitor`)**: The background worker checks token lifetimes every six hours using `created_at + expires_in`.
- **24-Hour Renewal Window**: The worker attempts renewal for the primary Trakt and Simkl accounts and the configured Co-Watch Trakt account when their tokens are within 24 hours of expiry and expiry metadata is available.
- **Actionable Re-Authorization & Operational Health Alerts**: If an upstream service revokes access or automatic refresh fails (and `NOTIFY_ON_TOKEN_EXPIRY` is enabled), Omniscrobble sends a high-priority alert across configured notification channels with a 1-click re-authorization link. Separately, when failed or confirmation-required offline queue items accumulate (`NOTIFY_ON_QUEUE_STALLED`), the queue worker dispatches a privacy-safe daily summary containing aggregate counts only (zero media titles or usernames). Operational health alerts are throttled to once per 24 hours.
- **REST Telemetry**: Detailed token expiration statuses and remaining lifespans are queryable via `GET /api/health/tokens`.

---

## 11. Scrobbler Fidelity & Multi-Server Real-Time Mirroring

Omniscrobble delivers high-fidelity scrobbling precision and unified multi-server state synchronization across your homelab ecosystem.

```mermaid
flowchart TD
    Client["Player / Media Server\n(Plex / Jellyfin / Emby / Infuse / Kodi)"] --> Ingestion["Omniscrobble Engine"]
    Ingestion --> Fidelity["Scrobbler Fidelity\n(Watched Timestamps & Keep-Alive)"]
    Ingestion --> Mirroring{"Multi-Server Mirroring\n(MULTI_SERVER_MIRRORING)"}
    
    Fidelity --> Trackers["Multi-Tracker Hub\n(Trakt, Simkl, Letterboxd)"]
    
    Mirroring -- "Enabled" --> CrossLookup["Find Item on Target Servers\n(IMDb / TMDb / TVDb GUID Match)"]
    CrossLookup --> TargetServers["Mark Watched on Secondary Servers\n(Echo Loop Suppressed via TTL)"]
    Mirroring -- "Disabled" --> Standalone["Direct Server Playback Only"]
```

### 1. Rewatch Detection & Accurate Play Counts

When re-watching favorite movies or re-running classic TV series, naive scrobblers often fail to increment play counts or overwrite previous watch timestamps. Omniscrobble ensures full fidelity:

- **Explicit ISO-8601 `watched_at` Timestamps**: Captures exact UTC completion timestamps upon scrobble and passes them explicitly to Trakt, Simkl, and Letterboxd (`watched_at_ts`).
- **Play Count Increments**: By providing distinct completion timestamps, Trakt and Simkl accurately increment your lifetime play count rather than discarding requests as duplicates.
- **Letterboxd Diary Fidelity**: When exporting or logging to Letterboxd, rewatches are detected against prior logs (`is_rewatch = True`, `"Rewatch": "Yes"`), appending a new dated diary entry rather than modifying earlier history.
- Letterboxd downloads, background snapshots, and the diary feed apply current media rules to each entry. New entries keep source and filter facts privately. Older diary entries can still export when the available facts give no reason to exclude them.

### 2. Plex Playback Measurement and Trakt Keep-Alive

When the Plex listener and direct Plex connection are configured, the worker
checks identified webhook sessions about once a minute. It refreshes measured
playback progress after verifying the Plex server, account, player, and item.
The same measurement can support a later completion event that omits its
offset. Paused or buffering playback retains the measured position.

Omniscrobble refreshes Trakt's active playback display when a stream has
been playing for ten minutes without a heartbeat. The worker checks the
current playback snapshot and the recorded profile's eligibility before
sending. Paused, stopped, or completed playback is excluded. Simkl receives
scrobble calls for player events. Its API advances an open session on its own
and starting another session can finalize the previous one. See the
[Simkl scrobbling guide](https://api.simkl.org/guides/scrobble).

### 3. Multi-Server Real-Time Mirroring (Plex ⇄ Jellyfin / Emby)

For users running multiple media servers side-by-side (e.g. Plex for remote sharing and Jellyfin or Emby for local home theater streaming), Omniscrobble mirrors watch progress and ratings across all configured servers:

- **Cross-Server Identification (`find_item`)**: When a watch event finishes on Server A, Omniscrobble searches active target servers using provider IDs or a unique title and release year. Episodes also require matching season and episode numbers.
- **Instant Synchronization**: Marks the item as watched or applies user ratings on target servers via direct REST API client calls.
- **Smart Echo Suppression**: Target server updates are registered in `LoopPreventionManager` (`ttl=180.0s`), ensuring outbound webhooks generated by the target servers do not trigger infinite sync loops.
- **Zero Impact by Default**: Disabled on clean installs (`MULTI_SERVER_MIRRORING=false`). Toggle on via `.env` or in the **Dashboard Settings Hub &rarr; Two-Way Reconciliation** panel.

### 4. Standalone Player Direct REST Bridge (`POST /api/scrobble`)

For lightweight or portable setups running without a centralized media server (such as Infuse on Apple TV, Kodi on a Raspberry Pi, VLC, or Stremio), Omniscrobble provides a direct REST scrobbling bridge:

- **Self-Documenting Info Endpoint (`GET /api/scrobble`)**: Returns endpoint documentation, parameter definitions, and JSON payload schemas.
- **Unified Action Ingestion (`POST /api/scrobble`)**: Ingests direct playback lifecycle payloads (`action: "play" | "pause" | "stop" | "scrobble"`) with title, media type, season/episode, and metadata provider IDs (`imdb`, `tmdb`, `tvdb`).
- **Webhook Secret Protection**: Secures standalone player scrobbling via `?token=<SECRET>` query parameters or `x-webhook-secret` headers.

---

## 12. In-Browser Webhook Inspector & Payload Debugger

Omniscrobble includes an in-memory raw webhook ring buffer and debugger (`WebhookDebugger`) that captures incoming media server payloads across Plex, Jellyfin, Emby, Radarr, Sonarr, and standalone players. Administrators can also launch **Fix Match** directly from any captured webhook entry (including Tautulli payloads) with **Remember** enabled by default to save a persistent match override while preserving episode metadata scoping.

```mermaid
flowchart LR
    A["Raw Webhook Ingestion\n(/webhook, /jellyfin, /emby, /api/scrobble)"] --> B["Token Redaction & Sanitization\n(Strip secrets, Bearer tokens, cookies)"]
    B --> C["Ring Buffer Memory Cache\n(Latest 25 Events)"]
    C --> D["In-Browser Inspector Modal\n(Expandable JSON Syntax Highlighter)"]
    D --> E["1-Click Replay & Dry-Run Engine\n(POST /api/debug/replay)"]
```

### Webhook Inspector Capabilities

- **Automatic Credential Sanitization**: Redacts values under sensitive header and JSON keys. The inspector masks the configured webhook secret, embedded `token` query parameters, and labeled Bearer authorization values in captured text. Processing errors also mask Bearer credentials without an authorization label.
- **Processing Provenance & Status**: Tracks whether events were scrobbled, queued, test-verified, or ignored (due to library filters or user whitelists) with detailed rationale.
- **Interactive Syntax Highlighting**: Inspect formatted, syntax-highlighted JSON trees with copy-to-clipboard buttons directly inside the dashboard.
- **1-Click Replay Bridge**: Test webhook payloads against your current scrobbling rules in dry-run mode or dispatch them through the live multi-tracker pipeline.

---

## 13. Personal Viewing Analytics

The **Statistics Hub** computes lifetime and time-windowed viewing telemetry directly from activity events and scrobble counters, powering the dashboard analytics metrics and exports.

### Telemetry & Metrics

- **Cumulative Watch Hours**: Formatted viewing time calculations across movies (110m avg) and TV episodes (45m avg).
- **Solo vs. Co-Watch Ratio**: Visual distribution bar comparing solo screen time against shared viewing sessions with your partner.
- **Multi-Server Distribution**: Percentage badges tracking where playback originated (Plex vs. Jellyfin vs. Emby).
- **Top Series & Genre Affinity**: Live aggregation of your most-watched shows and genre breakdown.
- **Activity and Summary Exports**: Admins can download filtered activity rows or dashboard-consistent analytics as CSV or versioned JSON. Filters cover inclusive date range, profile, media type, server, tracker, and solo/shared viewing. CSV uses RFC-4180 quoting and escapes spreadsheet formula prefixes; JSON records schema version, generation time, filters, and timestamp interpretation.

---

## 14. Dashboard Workspaces & Navigation

The dashboard groups its existing cards into six workspaces to make frequent operations easier to reach. Tracker configuration shortcuts open the matching integration section in the Settings Hub, while co-watch partner linking keeps its user-specific authorization flow. Live Logs and Webhook Inspector share a tabbed diagnostics drawer.

| Workspace | Contents |
| :--- | :--- |
| **Operations** | Active playback and live activity history |
| **Watch Lists** | Shared and private movie, TV, and anime lists |
| **Trackers & Hub** | Server and account status, media server listeners, tracker connections, and reconciliation |
| **Automation** | Watch Together and Sonarr/Radarr bridges |
| **Analytics** | Viewing trends and analytics insights |
| **System** | Backups and recovery controls |

Operations is the default. The selected workspace is remembered in browser local storage. Tabs support arrow-key navigation, and on small screens the navigation stays within reach in a fixed bottom dock. The health strip summarizes account connection, active listeners, and offline queue count; detailed controls remain in their corresponding workspace cards.

The activity stream includes media-type and delivery-status chips, a user selector, and title/user search. Each event shows the recorded result for applicable trackers; asynchronous Simkl, AniList, and MAL updates are attached to the same persisted event when they finish. Anime filtering uses the event's `is_anime` metadata when available. With auto-refresh enabled, new event rows animate into view and a brief toast announces each arrival. `Ctrl+K` / `⌘K` opens a searchable action palette for workspace navigation, manual scrobbling, queue retry, logs, reconciliation, theme selection, and *Arr search. Live Logs and Webhook Inspector share a tabbed right-side drawer, leaving the dashboard available behind it.

Admin activity rows include a **Details** panel with a stable operation ID and per-destination outcome, a redacted explanation, last update time, attempt count, and bounded outcome history. Public activity responses omit these details and private operation identifiers.

---

## 15. Shared and Personal Watch Lists

The Watch Lists workspace stores local lists in `data/watch_lists.json`. The list selector displays visible personal and shared lists in case-insensitive alphabetical (A–Z) order using natural numeric sorting and full list names without modifying stored list order. Signed-in household members can create private lists; an owner can share a list with enabled member accounts as an editor or viewer. Editors can change list items and ordering; viewers can read the list. Only the owner or admin can rename, delete, or change access. Existing unowned lists stay admin-only. Lists support movies, TV shows, and anime, including manual entries when catalog matching is unavailable. Items can have up to 20 tags and a 1,000-character note; owners and editors can add or edit them. The editor searches configured Radarr/Sonarr catalogs for movie and TV metadata; AniList lookup can fill in a suggested anime title, year, and provider IDs.

Use the compact **toolbar** above the items to customize each list's view:

- **Sort & View Persistence:** Choose between **Custom Order (Drag & Drop)**, **Alphabetical (A → Z / Z → A)** (ignoring leading `The` / `A` / `An`), **Date Added (Newest)**, or **Release Year (Newest)**, and toggle between **List** and **Posters** grid views. Both preferences persist per list in browser `localStorage`.
- **Client-Side Filter Chips:** Filter instantly by media type (**All**, **Movies**, **Shows**, **Anime**) and availability (**All availability**, **Available**, **Missing**).
- **Poster Grid View:** Renders lazy-loaded `2:3` posters (`http://`/`https://` URLs only, with clean fallback tiles), top-left media-type badges, top-right availability dots (available/requested/missing), and hover/focus quick actions (always visible on mobile touch screens).
- **Drag-and-Drop Reordering:** Drag rows or poster cards to reorder when in unfiltered **Custom Order** (`PATCH /api/watch-lists/{list_id}/items/order`). Keyboard and mobile users can continue using the `↑`/`↓` reorder buttons.
- **Multi-Select Batch-Add Staging:** Inline catalog and AniList search results stay open so you can select multiple items (up to 100) into a sticky staging bar and commit them in one `POST /api/watch-lists/{list_id}/items/batch` call. Batch adds deduplicate items (including cross-type `tv`/`anime` ID matches) and intentionally skip per-item list automation to avoid mass upstream requests.

Admins can add a movie or series to Radarr or Sonarr from a list row; the existing acquisition dialog remains responsible for catalog match selection, root folder, profile, monitoring, and confirmation. Admins can also add TV and anime entries to or remove them from the Co-Watch show whitelist. These actions do not remove the item from its list.

Use **Refresh availability** to check configured Radarr/Sonarr libraries and Overseerr/Jellyseerr. Each item shows a combined state, per-service results, and the last check time; matching relies on provider IDs rather than title guesses. Admins can submit an individually selected item with a TMDb ID to the request service. Existing or pending requests are skipped, and approval remains governed by Overseerr/Jellyseerr. Direct library acquisition still uses the existing selection dialog.

List owners can set **On item added** to Manual, Request, or Acquire. Manual is the default. Request sends only an item with an exact TMDb ID and checks for an existing or pending request before submitting it. The request service controls approval. Acquire requires an exact TMDb, TVDB, or IMDb catalog match and uses the administrator-configured root folder and quality profile; it marks the item monitored and starts the configured search. An editor adding an item to an opted-in list will trigger that list's action. The action result and check time are saved on the item. Imported lists reset this setting to Manual.

Admins can export all lists as lossless JSON or readable TXT and import JSON files, TXT files, or pasted text with a validation preview and merge, replace, or cancel choices. Imports preserve the familiar formats but deliberately drop local owner and access grants, so imported data cannot grant access to an account. Merge appends unique entries to matching list names. JSON and TXT preserve tags and notes; JSON also preserves provider IDs and item ordering. Earlier TXT exports remain readable. The service writes JSON atomically and stores no downloaded artwork or credentials.

---

## 16. Explainable Sync History

Admin users can open **Details** on an activity row to inspect its stable operation ID and per-destination delivery state. Each destination records a redacted explanation, an outcome category, last update time, attempt count, and up to 10 outcome history entries. Queue retry results, asynchronous tracker and household work, and media-server mirror outcomes attach to the originating event. Mixed destination results display **Partial delivery** so a successful primary tracker does not mask a failed or pending destination. Queue events retain their activity link through retry processing. Admins can retry an individual failed transient queue operation; authorization and permanent client errors must be fixed first. History and scrobble retries require explicit confirmation because an upstream timeout can leave the original outcome uncertain. Public activity responses continue to provide only privacy-safe status information and omit operation IDs and delivery details.

---

## 17. Guided Setup and Recovery Checks

Admin users can open the **System** workspace to review a read-only snapshot of tracker authentication, enabled media server listeners, webhook secret configuration, recent captured webhook processing errors, queue counts, notification channel configuration, and required worker state. The snapshot includes the multi-tracker capability registry and explicitly notes that provider OAuth scopes are not introspected.

The checklist does not contact external services when it loads. Admins can also click **Download Diagnostic Bundle** (`GET /api/diagnostics/bundle`) to export a read-only, secret-free JSON support bundle containing app/Python/OS runtime metadata, the validated deployed Git SHA when provided by the release build, local database and file schema versions (`queue.db`, `incognito.db`, `watch_lists.json`, `settings.json`, `automation_rules.json`, `dashboard_accounts.json`), feature flags, recovery checks, aggregate visible delivery outcome counts by tracker and account scope, up to 50 recent visible outcome records with opaque correlation IDs, operation, category, HTTP status, normalized retryability, and operation-aware retry disposition, webhook auth rejection counts, local tracker token health (without usernames or URLs), offline queue counts and redacted recent errors, and the last 200 sanitized and Incognito-filtered application log lines — strictly excluding tokens, secrets, URLs, hostnames, IPs, usernames, queue payloads, and Incognito-protected viewings. Retry dispositions follow the shared delivery policy; they do not grant a queue retry by themselves.

Admins can explicitly test tracker connectivity, a media server, or an *Arr integration, or send a test notification to a configured channel. After a test, the checklist refreshes its recorded reachability and version details while keeping the test result visible. Configuration findings link to the relevant Settings Hub tab, with tracker and acquisition findings opening their specific section. Findings that require an environment change explain the variable and restart step. When `WEBHOOK_SECRET` is missing, the webhook check gives setup instructions without opening the inspector; when configured, it opens Webhook Inspector to review captured payload processing outcomes. Other recovery buttons name their destination, such as the offline queue or logs; compatibility details are shown directly without a nonfunctional action button. Worker health lists each required and optional worker by name and status, and unsupported data or queue formats are marked as errors. Results include a status and check time but omit hostnames, account identifiers, and credentials. The webhook check reports bounded authentication-rejection counts by endpoint for the last 24 hours without retaining request payloads, tokens, or client IPs.

### Webhook Listen Mode and Queue Inspector

Use **Test Incoming Webhook (Listen Mode)** under Settings Hub → Servers to
wait up to 60 seconds for the next Plex, Jellyfin, or Emby attempt. The
result distinguishes acceptance, bad credentials, disabled listeners, and
other HTTP errors. It includes only request outcome metadata. Listen Mode
and Webhook Inspector both check current Incognito protection before showing
a retained viewing, including when an administrator skips a session after
the webhook arrived.

In Operations, open **Queue Inspector** in Live Activity to filter pending,
processing, failed, and confirmation-required items. Admins can retry an
eligible failure or discard a pending or failed row. History retries require
separate confirmation because the original request may already have reached
the tracker. Live Trakt completion writes rejected with HTTP 401 or 403
can be retried individually after reconnecting the original profile. A
privacy-held row shows a generic label and can be discarded.

### Visual "Why Didn't This Scrobble?" Decision Pipeline Trace

Every admitted media event and captured webhook carries a compact, ordered `decision_trace` gate strip (`Auth` → `Server` → `Loop Guard` / `User` → `Filter` → `Incognito` → `Rule` → `Threshold` → `Delivery`) visible inside expandable **Activity** row details and **Webhook Inspector** entries (auto-expanded when any gate skipped, held, or failed). Admin Plex traces also show a **Progress** step with the incoming and accepted measurement, the previous measured position and age, and the reason for recovery or deferral. A **Viewing** reference links the same viewing across Activity, Webhook Inspector, and Plex poll debug logs. As asynchronous multi-tracker, household, or offline queue retry results settle, the `Delivery` gate updates automatically. Viewings blocked by Incognito Mode (or guarded viewing filters) drop silently before capture and never appear in traces, while non-viewing filter bypasses and unguarded parser skips surface their exact `Filter` or `User` skip gate.

---

## 18. Backup Restore Preview

System workspace backup restore first validates the selected archive and summarizes the files that would be replaced or preserved. ZIP and passphrase-protected backups are supported. Validation checks the versioned manifest when present, archive integrity, allowed paths, duplicate entries, symbolic links, JSON files, entry count, and maximum expanded size. Legacy archives without a manifest remain supported with a warning.

Preview leaves live files untouched. Restore runs the same validation, merges
Incognito records, and reloads affected settings, household rules, activity,
and tracker clients before installing the queue. Preview identifies legacy
token files that need explicit account reassignment.

Each file is replaced atomically. If a later write fails, already applied
files remain and Incognito protection is preserved. When a backup containing
destination configuration only partially restores, queue delivery stays paused
across restarts and exports are blocked. Resolve the failure and retry the same
backup to resume delivery.

## 19. Backup, Restore, and Recovery

Administrators can download backups, preview an archive before restoring it, create local snapshots on demand, or opt in to **Automated Local Backups** from **Settings Hub → General** (or `BACKUP_SCHEDULE_ENABLED=true`, `BACKUP_SCHEDULE_INTERVAL_HOURS=24`, bounded `1`–`168`). Local snapshots are stored in `data/backups/` with owner-only permissions and encrypt automatically when `CONFIG_ENCRYPTION_KEY` is configured. `BACKUP_RETENTION_COUNT` controls how many newest snapshots are kept (default 5, bounded to 1–50), and scheduled backup failures emit a sanitized daily alert when `NOTIFY_ON_FAILURE` is enabled. Backups include saved automation rules, household account password hashes, and account audit records. Active sessions are excluded and are revoked when accounts reload during restore. Restore validation checks the archive before writing and reports which data files would be replaced or preserved.

## 20. Reconciliation Preview and Approval

Library reconciliation now scans and presents proposed watched-history and rating actions before applying them, both in **Server $\leftrightarrow$ Trakt** mode and direct **Server $\leftrightarrow$ Server** (`Plex ↔ Jellyfin / Emby`) mode. The preview reports action counts and flags entries without IMDb, TMDB, or TVDB IDs for review (direct server-to-server reconciliation requires canonical external GUIDs and skips title-only or ambiguous copies). The preview lists actions blocked by media filters, Incognito protections, or disabled destinations separately. Applying from the dashboard uses the reviewed snapshot and checks current rules again before each write. [Reconciliation stages](RECONCILIATION_STAGES.md).

## 21. Tracker Capability Registry

Tracker status and recovery checks use a shared per-tracker capability list for live playback, watched history, progress, ratings, watch lists, collection, and search. These describe actions Omniscrobble implements for each tracker; provider permission scopes are not inferred. Capability metadata is copied before returning it so callers cannot mutate the registry used elsewhere in the app.

Tracker dispatch selects configured, unpaused destinations and checks live playback and rating requests against the same registry. Settings and diagnostics show the effective tracker state. Pausing a tracker preserves its historical Activity outcomes. Unsupported actions are returned with a plain-language reason and are recorded as skipped outcomes in activity details. For example, selecting Letterboxd for live playback reports that it only supports completed movie diary entries. Mobile tracking apps such as SeriesGuide and Showly stay in sync automatically through Trakt Cloud Sync.

The System recovery checklist also validates local configuration values and dependencies without contacting services. It flags invalid scrobble thresholds and digest schedules, incomplete notification and *Arr credentials, automation with no configured destination, and integrations that are configured but disabled. It shows effective non-secret values with their source (runtime settings, environment, or defaults).

The same checklist reports the app and Python versions plus schema compatibility for runtime settings, watch lists, automation rules, dashboard accounts, and the offline queue. Unknown integration versions remain unknown; only explicit connection tests record integration reachability and any returned version. Loading the checklist does not contact integrations. If a newer settings, automation, account, watch-list, or queue schema is detected, the current app refuses to overwrite that data.

## 22. Flexible Event Automation Rules

Admins can manage ordered event rules in the **Automation** workspace. Conditions can match the source server, library, media type, player/device, user, and a timezone-aware weekly time window. Existing minimum-duration, library exclusion, and file-path filters run first; the existing scrobble thresholds and tracker pause settings remain in effect after the automation decision.

Rules use the lowest numeric priority first, with saved order breaking ties. The default is **allow**. The workspace can evaluate a sample without dispatching it and preview a proposed rule set against the saved rules without writing changes. Results identify the winning rule and explain conflicting matches. Match-all rules and invalid actions/conditions are rejected.

Live **suppress** and **review** decisions hold events before tracker calls and preserve the explanation in activity details. The review queue lets an administrator approve a held event for one-time reprocessing or reject it. Review stores only normalized media fields, not the original webhook payload or file path.

**Route** rules send events to selected enabled trackers. Optional profiles receive completed watches and ratings through the existing household profile dispatcher. Global tracker pause settings still apply. Unsupported event types remain held for review with an explanation.

---

## 23. Cross-Tracker Ratings Reconciliation

The existing cross-tracker reconciliation view compares Trakt and Simkl history and ratings. It can also compare Trakt ratings with your authenticated TMDb account for movies and TV shows, even when Simkl is not connected.

TMDb reads use its paginated [rated movies](https://developer.themoviedb.org/reference/account-rated-movies) and [rated TV](https://developer.themoviedb.org/reference/account-rated-tv) endpoints. Requests are sequential, capped at 500 pages, and stop when an HTTP error occurs; a failed or rate-limited response does not become a partial successful scan. TMDb describes a soft upper request limit around 40 requests per second and asks clients to respect HTTP 429 responses ([rate limiting](https://developer.themoviedb.org/docs/rate-limiting)). Apply writes are sequential and each diff row is individually selectable.

Matching requires a shared TMDb ID. Title and year are shown for review but are not used to authorize an update. For conflicts, choose a direction manually or use the source preference policy; newest-rated applies only when both timestamps exist and differ. A one-sided rating can be copied if the row has a TMDb ID. The TMDb account endpoints used here expose ratings only.

Apply uses the scan you reviewed. Run a new scan if another scan replaced it or a tracker account was relinked. If a history write could not be confirmed, refresh the comparison before retrying so watches the provider already accepted are excluded.

Fractional TMDb ratings are rounded to the nearest Trakt integer with halves rounded upward and values clamped to 1–10. Rating comparison follows that conversion. After a successful conflict resolution, both cached directions are invalidated.

Applied cross-tracker watched-history imports and rating conflict choices are retained in a bounded local provenance history and included in application backups. Admins can review the source, destination, item, and timing for successful history imports through the cross-sync provenance API.

For existing Trakt–Simkl movie rating mismatches, choose **Manual selection**, **Prefer Trakt**, **Prefer Simkl**, or **Newest rating** before applying. Manual bulk sync leaves both sides of a conflicting rating untouched; if both opposite rows are selected manually, the request is rejected. Newest rating applies only when both records expose parseable, different `rated_at` timestamps. If timestamps are missing or tied, choose a source or select one row manually. History differences do not use the rating policy.

### Review safeguards and household controls

The header's Accounts modal lets administrators create household accounts, change roles and passwords, disable access, and delete accounts. Members use My account to connect or disconnect their own Trakt, Simkl, AniList, and MyAnimeList profiles. They can also verify and link Jellyfin or Emby by signing in to the administrator-configured server, or link Plex through Plex's PIN authorization page. Jellyfin and Emby linking limits sign-in attempts and closes the temporary session before saving a binding. Plex linking checks that the authorized account can access the configured server and asks for a new authorization if the PIN expires. The app stores only the server/user identity and verification time. Members can unlink their own identity. Local account sessions have a Sign out action. Member dashboard HTML, playback polling, activity, and analytics use the same profile scope. Administrators manage global household configuration.

The Incognito header control lets admins pause viewing sync for everyone and
lets signed-in members pause only their verified media-server identities.
Incognito V2 supports custom pause durations (`5`–`1440` minutes) alongside
presets and indefinite pause, timezone-aware recurring quiet schedules
(including overnight and DST-safe windows), and permanent canonical-ID
exclusion rules (`movie`, `series`, and single `episode`) backed by pre-watch
media search (`GET /api/incognito/media-search`). Deactivating or removing a
rule applies only to future watches and never backfills past private sessions.
Members can skip their own active Jellyfin or Emby session when its identity
is confirmed. Plex can be skipped using a possible current player/item match;
because Plex has no webhook session ID, that private decision can also hold a
later replay of the same item on that player. Skipping applies to future
writes. Requests already sent to a tracker may still complete. Retained viewing
activity and active or recently finished playback are checked against current
protection before they appear in the dashboard, analytics, weekly digests,
activity exports, the Webhook Inspector, or the automation review queue. A confirmed
eligible rewatch can appear independently. See the
[Incognito guide](INCOGNITO.md) and [Incognito contract](INCOGNITO_CONTRACT.md) for full behavior, rollout, and provider limitations.

Incognito preserves a completed Jellyfin or Emby viewing through a later
pause when it received a stop for the confirmed playback session and item, and
similarly preserves a closed Plex watch on the recently finished card until that
item is replayed on the same player during a pause.

An anime tracker can treat episode 5 as a claim that episodes 1–4 were
watched. Incognito holds the cumulative progress update when it could
include a protected episode. Ratings and independent episode history keep
their usual eligibility checks.

Dashboard logs and backup archives omit records within known protected
intervals. Plain-text timestamps can place unrelated diagnostics in the same
interval, so those diagnostics are withheld as well. Local archives remain
available to the operator.

Diagnostics shows Incognito protection coverage. If restored coverage is
incomplete or the database is unavailable, the Incognito dialog explains
why viewing writes are held. Resuming a global pause leaves that hold in
effect.

An initialized data volume keeps Incognito held across a restart if the
protection database goes missing. Keep the initialization marker with the
data volume when recovering its database.

Review approvals recheck current media rules before claiming the event. The review stays pending if a rule denies the event or needs facts the saved event lacks. New review records retain the original path and available upstream session IDs privately. Concurrent decisions can claim an event once, and a dispatch exception returns it to pending. Queue retries retain the selected Trakt account, including default-account fallback, while explicit household targets continue waiting for their own authentication.

Unsupported newer queue schemas disable queue access before SQLite journal settings or writes. Account, automation, settings, and watch-list mutations refuse newer schemas before modifying memory, and failed persistence rolls back live state. Nested Settings Hub edits persist as one outer settings update.

For Pushover, critical notification routes use high priority (1). Emergency priority (2) requires retry/expiry settings that the application does not expose, so configured Pushover priorities above 1 are capped at 1.

## 24. Authoritative Scrobble Thresholds

Automatic watched-history submissions use the shared completion policy and effective movie or episode threshold configured in Settings. Plex, Jellyfin, Emby, and standalone webhook progress remains the reported progress; a server's watched signal alone does not promote progress to 100%. Events below the threshold are deferred before household fan-out, while explicit manual watched-history actions remain available. The active playback card shows the applicable threshold and remaining percentage, and Activity/Webhook Inspector decision traces show the actual progress and threshold result. Queued live completions are rechecked against current settings before retry delivery. Trakt stop requests are withheld between its native 80% watched point and a higher Omniscrobble threshold. Simkl saves a resumable position on below-threshold stops using `min_progress=100`, or uses pause if the submitted progress rounds to 100%. Simkl starts also set `min_progress=100` because a start can finalize a previous open item. Lower-progress stops remain available to save resumable playback. A qualifying Trakt completion sends one write per destination: a native stop above 80% or explicit history at and below that boundary. Simkl uses explicit history for server watched signals and household history and a native stop for qualifying playback stops above 80%. Queue recovery keeps the selected operation and prevents replay of an older paired Trakt request after a successful or uncertain companion. Historical reconciliation remains a separate workflow and does not reject legitimate imports merely because old records lack playback progress. See the [Trakt stop contract](https://trakt.docs.apiary.io/reference/sync) and [Simkl scrobbling guide](https://api.simkl.org/guides/scrobble).

The dedicated [live validation runbook](./SCROBBLE_THRESHOLD_VALIDATION.md) covers the remaining staging smoke tests, including test-account isolation, threshold boundaries, Co-Watch, Incognito, and retry rechecks.

## 25. Actionable Up Next & Upcoming Drop Alerts

The **Up Next & Upcoming** card provides tiered episode progression (Plex On Deck / Jellyfin & Emby Next Up, Sonarr `hasFile`, and Incognito-filtered activity fallback) alongside 7-day Sonarr/Radarr upcoming drops:

- **Co-Watch / Solo Filtering**: Filter both tabs by **All**, **Co-Watch**, or **Solo** without leaving the Operations workspace.
- **Inline Actions (Admin)**: Mark the next episode watched directly via the shared manual scrobble pipeline (`POST /api/scrobble/manual`, surfacing Incognito/policy skips and partial/failed outcomes) or **Hide** a show persistently (`POST /api/up-next/hide` and `POST /api/up-next/unhide`, stored in `up_next_hidden_shows` and isolated from non-admin members).
- **Upcoming Premiere & Co-Watch Drop Alerts**: Opt-in notification toggle (`NOTIFY_ON_UPCOMING_DROPS` / **Settings Hub → Notifications → Upcoming Premiere & Co-Watch Drop Alerts**) with a manual **Run Drop Check Now** trigger (`POST /api/up-next/check-alerts`). Checks 1-day Sonarr upcoming drops for season premieres (`E01`) and Co-Watch episodes, respects Incognito exclusions and hidden shows, and deduplicates notified drops persistently in `up_next_notified_drops`.

## 26. Trakt-Optional Primary Mode, Post-Watch *Arr Hygiene & Letterboxd CSV Import

- **Primary-Tracker Agnostic Mode (`PRIMARY_TRACKER`)**: Select `auto` or any active tracker (`trakt`, `simkl`, `anilist`, `mal`, `tmdb`, `letterboxd`) in **Settings Hub → Trackers**. TMDb-only ratings and Simkl/AniList/MAL/Letterboxd-only installs run cleanly without requiring Trakt credentials.
- **Post-Watch *Arr Hygiene (Opt-In)**: Configure Radarr movie unmonitoring (`POST_WATCH_UNMONITOR_RADARR`), Sonarr ended-series unmonitoring (`POST_WATCH_UNMONITOR_SONARR_ENDED`), and optional watched tags (`POST_WATCH_RADARR_TAG`, `POST_WATCH_SONARR_TAG`) in **Settings Hub → Automation**. Runs only on eligible completed watches and catches upstream errors cleanly.
- **Letterboxd CSV Import**: Import official `diary.csv`, `watched.csv`, `ratings.csv`, or Omniscrobble RFC-4180 CSV exports (up to 5 MiB / 10,000 rows) from **Settings Hub → Trackers → Letterboxd** with a dry-run preview, duplicate skipping, and Incognito privacy filtering (`POST /api/letterboxd/import-preview` and `POST /api/letterboxd/import`).

## 27. Onboarding, Wrapped, Encrypted Backups & Beta Self-Test

- **First-Run Setup Wizard**: Clean admin installs display a dismissible 3-step onboarding card (`#card-first-run-wizard`) backed by `GET /api/onboarding/status` (enable a media server, connect a primary tracker, send a test webhook).
- **Monthly/Annual "Wrapped" & Per-Member Digests**: Click **✨ Wrapped** in Personal Analytics to view Incognito-respecting Monthly or Annual summaries (`GET /api/analytics/wrapped`), including top movies/shows, peak day/hour, and longest streak. `POST /api/notifications/digest` accepts optional `days` (`1..366`) and admin-only `profile` parameters for custom-window and per-member digests.
- **Passphrase-Encrypted Backup Archives & Snapshots**: Enter an optional AES-256-GCM passphrase on the Backup card to encrypt downloads (`GET /api/backup`) and local snapshots (`POST /api/backup/snapshots`) via the `X-Backup-Passphrase` header, never in URLs.
- **Community Beta Live Self-Test Diagnostics**: Run strictly non-destructive, read-only smoke tests across Jellyfin, Emby, AniList, MAL, TMDb, and Letterboxd from **Diagnostics → Beta Self-Test** (`POST /api/diagnostics/self-test`) with credential-redacted results.

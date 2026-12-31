# Omniscrobble Configuration & Credential Guide

This document is the comprehensive reference manual for configuring **Omniscrobble**. It explains the two-tier configuration architecture, provides step-by-step instructions for extracting API keys and tokens from all supported media servers and trackers, details homelab networking patterns, and provides an exhaustive environment variable reference.

<p align="center">
  <a href="README.md"><b>Overview</b></a> •
  <a href="CONFIGURATION.md"><b>Configuration Guide</b></a> •
  <a href="DEPLOYMENT.md"><b>Deployment Guide</b></a> •
  <a href="docs/API.md"><b>API Reference</b></a> •
  <a href="https://selits.github.io/omniscrobble/"><b>Live Demo</b></a>
</p>

---

## 📑 Table of Contents

1. [Configuration Architecture](#1-configuration-architecture)
   - [.env File vs. Runtime Dashboard Settings](#env-file-vs-runtime-dashboard-settings)
   - [Precedence & Persistence Rules](#precedence--persistence-rules)
2. [Media Server Credentials & Webhook Setup](#2-media-server-credentials--webhook-setup)
   - [Plex Media Server](#plex-media-server)
   - [Jellyfin Media Server](#jellyfin-media-server)
   - [Emby Media Server](#emby-media-server)
3. [Acquisition Stack (*Arr Automation)](#3-acquisition-stack-arr-automation)
   - [Sonarr Setup & API Key](#sonarr-setup--api-key)
   - [Radarr Setup & API Key](#radarr-setup--api-key)
   - [Trakt Watchlist Auto-Downloader](#trakt-watchlist-auto-downloader)
4. [Tracker Developer Applications & OAuth Setup](#4-tracker-developer-applications--oauth-setup)
   - [Trakt.tv (Primary Tracker)](#trakttv-primary-tracker)
   - [Simkl (Movies, Shows, Anime)](#simkl-movies-shows-anime)
   - [AniList (Anime Engine)](#anilist-anime-engine)
   - [MyAnimeList (MAL Anime Engine)](#myanimelist-mal-anime-engine)
   - [Letterboxd (Social Film Diary)](#letterboxd-social-film-diary)
   - [The Movie Database - TMDb (Lists & Ratings)](#the-movie-database---tmdb-lists--ratings)
5. [Watch Together & Multi-User Accounts](#5-watch-together--multi-user-accounts)
   - [Co-Watching Architecture](#co-watching-architecture)
   - [Configuring Partner Synchronization](#configuring-partner-synchronization)
   - [Whitelisting Shows & Hardware Players](#whitelisting-shows--hardware-players)
6. [Multi-Channel Notification Setup](#6-multi-channel-notification-setup)
   - [Discord Webhook](#discord-webhook)
   - [Telegram Bot & Chat ID](#telegram-bot--chat-id)
   - [Ntfy Push Notifications](#ntfy-push-notifications)
   - [Pushover Push Alerts](#pushover-push-alerts)
7. [Complete Environment Variable Reference](#7-complete-environment-variable-reference)
8. [Homelab Networking & Troubleshooting](#8-homelab-networking--troubleshooting)
   - [Docker Inter-Container Networking](#docker-inter-container-networking)
   - [Reverse Proxy & SSL Headers](#reverse-proxy--ssl-headers)
   - [Local Self-Signed SSL Certificates](#local-self-signed-ssl-certificates)

---

## 1. Configuration Architecture

Omniscrobble utilizes a **two-tier configuration model** designed to balance initial infrastructure bootstrapping with seamless runtime operations:

### .env File vs. Runtime Dashboard Settings

```mermaid
flowchart TD
    Env[".env File (Disk)<br/>Initial Bootstrap & Static Infrastructure"] --> AppInit["App Startup & Initialization"]
    SettingsJson["data/settings.json (Disk)<br/>Dynamic Runtime Settings"] --> AppInit
    AppInit --> LiveEngine["Omniscrobble Live Engine"]
    UI["Web Dashboard ⚙️ Settings Hub"] -->|Save without restart| SettingsJson
    SettingsJson -->|Overrides .env defaults| LiveEngine
```

1. **Static / Bootstrap Configuration (`.env`)**:
   - Variables that configure the application's runtime environment, host bindings, network ports, core secrets, and file paths.
   - Examples: `SERVER_PORT`, `SERVER_HOST`, `TRAKT_CLIENT_ID`, `TRAKT_CLIENT_SECRET`, `WEBHOOK_SECRET`, `QUEUE_DB_FILE`.
   - Modifying these variables requires a service restart (`systemctl --user restart omniscrobble` or `docker compose restart`).

2. **Dynamic Runtime Configuration (`data/settings.json`)**:
   - Variables that control feature toggles, tracker dispatches, media server connection URLs/tokens, and automation settings.
   - Examples: Media server listeners (`PLEX_ENABLED`, `JELLYFIN_ENABLED`, `EMBY_ENABLED`), Scrobble thresholds, Sonarr/Radarr credentials, Two-way sync intervals.
   - Configurable directly in your web browser via the **⚙️ Settings Hub** modal on the dashboard.
   - Changes take effect **immediately** in the active running service without restarting.

### Precedence & Persistence Rules

- **On Clean Installation**: Omniscrobble reads initial defaults from `.env`. All media server listeners remain disabled (`false`) by default for privacy and safety.
- **When Saving via Settings Hub**: Modified settings are committed to `data/settings.json`.
- **Precedence**: Valid stored values in `data/settings.json` supersede `.env` defaults on startup and backup restore. Missing or invalid fields use startup defaults. An unsupported newer settings schema blocks saves to protect the file. [Settings persistence contract](./docs/SETTINGS_DOMAINS.md).
- **External Server URL**: `SERVER_HOST`/`SERVER_PORT` are bind settings. For notification links and webhook setup, set `EXTERNAL_URL` to the address reachable by users. The Settings Hub **General → Server Access** override takes precedence at runtime; clear it with **Use .env value**. The app does not infer this address from request headers.
- **State Isolation**: `data/settings.json` is stored in the persistent `data/` volume and is never tracked by git.

### Programmatic Configuration

Normal service startup and `auth.py` explicitly load `.env` before constructing
clients and stores. Importing `app.config.Config` alone resolves process environment
values; it does not read `.env`. Python callers that need dotenv values should
call `Config.load_environment()` before constructing their own configuration and
passing it to `app.application.create_production_app`. Existing environment values
retain precedence over dotenv entries. Give independent applications separate
storage paths. Explicit legacy service singleton access initializes its default
configuration lazily; normal production construction injects dependencies directly.

Programmatic factories also accept an epoch-seconds `clock` callable for
deterministic embedding and tests; its default is system time. See the
[developer guide](DEVELOPMENT.md#application-construction-and-isolated-fixtures)
for service ownership, clock propagation, lazy `transport_factory` injection and
controllable async `sleep` dependencies.

### Security, At-Rest Encryption & Session Hardening

Omniscrobble incorporates defense-in-depth security mechanisms to safeguard OAuth tokens, administrative sessions, and sensitive server configurations:

- **At-Rest AES-256-GCM Encryption (`CONFIG_ENCRYPTION_KEY`)**: When configured, Omniscrobble transparently encrypts all token files (`trakt_tokens.json`, `simkl_tokens.json`, `mal_tokens.json`, `anilist_token.json`, and partner accounts) and runtime settings (`data/settings.json`) at rest using authenticated symmetric AES-256-GCM. Keys are derived via PBKDF2-HMAC-SHA256 (100,000 iterations) with cryptographic 16-byte random salts. When unconfigured, state files remain readable plain JSON. Passphrase protection is also supported on `/api/backup` and `/api/restore`.
- **Local Backup Retention & Automated Scheduling (`BACKUP_RETENTION_COUNT`, `BACKUP_SCHEDULE_ENABLED`, `BACKUP_SCHEDULE_INTERVAL_HOURS`)**: Admin-created and scheduled snapshots are stored in `data/backups/` with owner-only file permissions. The newest snapshot count is retained (default `5`, bounded to `1`–`50`); older snapshots are removed after a new snapshot is safely written. Automated scheduled backups are opt-in (`BACKUP_SCHEDULE_ENABLED=false` by default, interval bounded `1`–`168` hours, default `24`) and can also be toggled in **Settings Hub → General → Automated Local Backups**, automatically honoring `CONFIG_ENCRYPTION_KEY`. If a scheduled backup fails, a sanitized daily operational alert is dispatched when `NOTIFY_ON_FAILURE` is enabled.
- **Log Archive Retention (`LOG_ARCHIVE_MAX_BYTES`, `LOG_ARCHIVE_BACKUP_COUNT`)**: Sanitized application logs rotate in `data/logs/omniscrobble.log`. The default keeps one active 10 MiB log and five rotated files (about 60 MiB maximum total); total configured archive storage is capped at 128 MiB. Rotated files are replaced oldest-first. Files and the directory use owner-only permissions. Downloadable backup snapshots include the active log and retained archives. `.env` values take effect on restart and provide defaults until an admin saves a dashboard override.
- Admins can change the active log size and retained archive count from **System → Live Logs → Log archive settings**. Dashboard values persist in `data/settings.json` and apply immediately.
- **Double-Submit Cookie CSRF Protection**: State-mutating administrative and household account endpoints (`POST`, `DELETE`, `PUT`, `PATCH`) authenticated via browser cookies (`admin_token` or `dashboard_session`) require a matching `X-CSRF-Token` header. Local account sign-in clears any legacy `admin_token` cookie, and sign-out clears all session and CSRF cookies.
- **Webhook vs. Administrator Credential Separation (Upgrade Path)**: Currently `WEBHOOK_SECRET` secures both webhook ingestion (`?token=` / `x-webhook-secret`) and legacy administrator unlock (`admin_token`). Separating webhook ingestion tokens from administrator credentials is scheduled as a follow-up change; existing media-server webhooks and API clients using `x-webhook-secret` or `?token=` will keep working during the transition window when dedicated admin credentials are introduced.
- **Closed Admin Mode**: Administrative access is denied when `WEBHOOK_SECRET` is empty. `ALLOW_OPEN_ADMIN=true` restores legacy open access for isolated local setups only; never enable it on a network reachable by untrusted clients.
- **Backup export passphrases** use the `X-Backup-Passphrase` request header. Backup exports reject URL passphrases. Container and uptime probes continue to use `/health`. Administrators can read detailed diagnostics at `/api/health/details`.
- **Trusted Forwarding Headers (`FORWARDED_ALLOW_IPS`)**: Only the listed proxy IPs/CIDRs may set forwarded client and HTTPS headers. The default trusts loopback only. Add the actual reverse proxy address (or Docker gateway address) when using a proxy; do not use `*` on an internet-reachable instance.
- **Subpath Reverse Proxy (`ROOT_PATH`)**: When hosting Omniscrobble under a URL subpath (for example `https://<your-server-ip-or-domain>/subpath/`), set `ROOT_PATH=/subpath` and configure your reverse proxy to strip `/subpath` before forwarding to Omniscrobble. Leading/trailing slashes are normalized automatically, and cookies, assets, API calls, SSE (`/api/stream`), PWA manifest, and service worker paths are scoped to that prefix without requiring Nginx `sub_filter` rewrites.
- **Cookie SameSite Enforcement (`COOKIE_SAMESITE`)**: Configurable policy (default: `lax`) applied to session and CSRF cookies, blocking cross-origin browser credential leakage.
- **Sliding-Window Unlock Rate Limiting**: The `/api/admin/unlock` endpoint limits failed login attempts to a maximum of 5 attempts within a rolling 60-second window. Exceeding this threshold triggers an immediate `HTTP 429 Too Many Requests` response with a `Retry-After` header and sanitized security event logging.

Treat older backup snapshots as recovery material. They reflect the export
rules in effect when they were created and age out under the configured backup
retention count. Generate a fresh export to apply current disclosure rules.
Identify and manage copies outside the application, including downloaded
archives and separately retained system journals, under your own retention
policy.

---

## 2. Media Server Credentials & Webhook Setup

### Plex Media Server

#### Finding Your Plex Server URL

Your Plex URL is the network address where Omniscrobble can send HTTP API requests to your Plex Media Server:

- **Local Network**: `http://<your-server-ip>:32400` *(e.g., `http://192.168.1.50:32400`)*.
- **Localhost (Same Machine)**: `http://127.0.0.1:32400`.
- **Docker (Omniscrobble in container, Plex on host)**: Use the Docker host gateway:
  - Linux/Docker: `http://172.17.0.1:32400` or `http://host.docker.internal:32400` (with `extra_hosts`).
  - Docker Container-to-Container (same Docker network): `http://plex:32400`.
- **Reverse Proxy / Custom Domain**: `https://plex.<your-domain>.com`.

> [!TIP]
> Verify your Plex URL by opening `http://<your-server-ip>:32400/identity` in a browser. It should return XML containing your `machineIdentifier`.

#### Finding Your `X-Plex-Token`

The `X-Plex-Token` is your personal Plex authentication token required for two-way library reconciliation and ratings synchronization.

With the Plex listener enabled, the same Plex server URL and token allow the
playback worker to refresh progress for identified webhook sessions. The worker
checks active sessions about once a minute and verifies the Plex server identity
before applying measurements. This also supports sessions restored from the
local playback snapshot after an Omniscrobble restart.

##### Method A: "View XML" in Plex Web (Recommended — 15 Seconds)

1. Open [Plex Web](https://app.plex.tv/desktop) in your browser.
2. Navigate to **any** movie or episode in your library.
3. Click the three dots menu (**`...`**) on the media poster or details page.
4. Select **Get Info** (or *View Info*).
5. In the lower-left corner of the modal, click **View XML**.
6. A new browser tab opens displaying raw XML. Look at your browser's **address bar** (the URL):

   ```text
   https://...plex.direct:32400/library/metadata/12345?X-Plex-Token=<your-plex-token>
   ```

7. Copy the alphanumeric string after `X-Plex-Token=`. This is your personal Plex token.

##### Method B: Browser Developer Tools

1. Open [Plex Web](https://app.plex.tv/desktop) while signed into your Plex account.
2. Press `F12` (or right-click &rarr; *Inspect* &rarr; switch to the **Application** or **Storage** tab).
3. Under **Local Storage**, select `https://app.plex.tv`.
4. Locate the key named **`myPlexAccessToken`**.
5. Copy the associated value.

#### Adding the Webhook to Plex Media Server

> ℹ️ **Requirement:** Requires Plex Pass.

1. Open Plex Web &rarr; Click **Settings** (wrench icon top-right).
2. Under your account settings in the left sidebar, click **Webhooks**.
3. Click **Add Webhook**.
4. Enter your Omniscrobble webhook URL:

   ```text
   http://<your-omniscrobble-ip>:8080/webhook
   ```

   *(If you configured a `WEBHOOK_SECRET`, append `?token=<your-webhook-secret>`)*.
5. Click **Save Changes**.

#### Session Polling Fallback (`SESSION_POLLING_ENABLED`, `SESSION_POLLING_INTERVAL`)

> ℹ️ **License:** Free — Works without a Plex Pass subscription, and can also back up Jellyfin/Emby webhooks.

When webhooks are unavailable (such as Plex servers without Plex Pass) or occasionally dropped, you can opt into periodic session polling in **Settings Hub &rarr; Media Servers &rarr; Session Polling Fallback** or via environment variables:

- **`SESSION_POLLING_ENABLED`** (default `false`): Disabled on clean installations. When enabled, Omniscrobble polls active `/status/sessions` (Plex) and `/Sessions` (Jellyfin/Emby) using your configured server API credentials.
- **`SESSION_POLLING_INTERVAL`** (default `20`, bounded `5`–`300` seconds): How frequently active sessions are polled.
- Incoming webhooks and polled transitions share the same `PlaybackManager` session identity, `PLEX_ALLOWED_USERS`, library/path filters, Incognito privacy checks, and Co-Watch routing, so hybrid setups never double-scrobble.

---

### Jellyfin Media Server

#### Finding Your Jellyfin Server URL

- **Local Network**: `http://<your-server-ip>:8096` *(e.g., `http://192.168.1.50:8096`)*.
- **Secure Reverse Proxy**: `https://jellyfin.<your-domain>.com`.

#### Generating a Jellyfin API Key

1. Log into your Jellyfin web interface with an **Administrator** account.
2. Click the hamburger menu (top left) &rarr; **Administration Dashboard**.
3. In the left navigation sidebar under **Advanced**, click **API Keys**.
4. Click the **`+`** (Add) button.
5. Enter `Omniscrobble` as the App Name and click **OK**.
6. Copy the generated 32-character API key string.

#### Finding Your Jellyfin User ID

1. In the Jellyfin **Administration Dashboard**, click **Users** under the *Server* section.
2. Click on the user profile you want Omniscrobble to sync with Trakt.
3. Look at the browser's address bar (URL):

   ```text
   http://<your-server-ip>:8096/web/#/useredit.html?userId=<your-32-character-user-id>
   ```

4. Copy the 32-character string following `userId=`. This is your Jellyfin `user_id`.

#### Adding the Webhook to Jellyfin

> ℹ️ **License:** Free & Open Source — No premium pass required.

1. In the Jellyfin Dashboard &rarr; **Plugins** &rarr; **Catalog**.
2. Find and install the official **Webhook** plugin, then restart Jellyfin if prompted.
3. In the Dashboard under **Plugins**, click **Webhook**.
4. Click **Add Generic Destination**:
   - **Webhook Name**: `Omniscrobble`
   - **Webhook URL**: `http://<your-omniscrobble-ip>:8080/webhook/jellyfin?token=<WEBHOOK_SECRET>`
   - **Notification Type**: Check `PlaybackStart`, `PlaybackPause`, `PlaybackUnpause`, `PlaybackStop`, `UserDataSaved` (for ratings).
   - **Item Type**: Check `Movies` and `Episodes`.
   - **Send All Properties (JSON)**: Checked.
5. Click **Save**.

---

### Emby Media Server

#### Finding Your Emby Server URL

- **Local Network**: `http://<your-server-ip>:8096` *(e.g., `http://192.168.1.50:8096`)*.
- **Reverse Proxy**: `https://emby.<your-domain>.com`.

#### Generating an Emby API Key

1. Open the Emby web client &rarr; Click the **Settings** (gear) icon in the top right.
2. In the left sidebar under **Advanced**, select **API Keys**.
3. Click **New API Key**.
4. Enter `Omniscrobble` as the application name and click **OK**.
5. Copy the generated API Key.

#### Finding Your Emby User ID

1. In the Emby Server Dashboard, select **Users** in the left sidebar.
2. Click on your user account name.
3. Inspect the browser address bar:

   ```text
   http://<your-server-ip>:8096/web/index.html#!/users/useredit.html?userId=<your-user-id>
   ```

4. Copy the value of `userId=`.

#### Adding the Webhook to Emby

> ℹ️ **Requirement:** Requires Emby Premiere.

1. In Emby Server Settings, click **Webhooks** under the *Server* category.
2. Click **Add Webhook**.
3. Set **Webhook URL** to:

   ```text
   http://<your-omniscrobble-ip>:8080/webhook/emby?token=<WEBHOOK_SECRET>
   ```

4. Under **Events**, enable:
   - *Playback*: Playback Start, Playback Pause, Playback Unpause, Playback Stop.
   - *User Data*: Rating Changed / User Data Changed.
5. Click **Save**.

### Multi-Server Real-Time Mirroring & Standalone Player Bridge

#### Multi-Server Mirroring (Plex ⇄ Jellyfin / Emby)

When running multiple media servers concurrently in your homelab (e.g. Plex and Jellyfin), Omniscrobble can automatically mirror watched states and ratings across all active servers in real-time. When a scrobble completes or a rating is applied on Server A:

1. Omniscrobble searches for the matching title and provider ID (`imdb`, `tmdb`, `tvdb`) on Server B and Server C (`find_item`).
2. Marks the item as watched or applies the rating on target servers.
3. Automatically suppresses echo bounce-back loops using `LoopPreventionManager` (`ttl=180.0s`).

Enable via `.env`:

```ini
MULTI_SERVER_MIRRORING=true
```

Or toggle live in the **Dashboard Settings Hub &rarr; Two-Way Reconciliation** panel.

#### Standalone Player Direct REST Bridge

For lightweight clients (such as Infuse, Kodi, VLC, or Stremio) operating without a media server backend, Omniscrobble exposes a direct REST bridge:

- `GET /api/scrobble`: Descriptor endpoint returning payload JSON schemas and usage examples.
- `POST /api/scrobble?token=<WEBHOOK_SECRET>`: Ingests playback events (`play`, `pause`, `stop`, `scrobble`) directly with full multi-tracker scrobbling and rewatch detection.

---

## 3. Acquisition Stack (*Arr Automation)

Omniscrobble's **Content Bridge** connects your Trakt Watchlist directly to Sonarr and Radarr, automatically searching and queuing bookmarked movies and shows for download.

### Sonarr Setup & API Key

1. Open your Sonarr web interface.
2. Navigate to **Settings &rarr; General &rarr; Security**.
3. Under the *Security* section, locate **API Key**.
4. Click the copy icon to copy your 32-character key.
5. In Omniscrobble:
   - **SONARR_URL**: `http://<sonarr-ip>:8989` *(or `http://<sonarr-ip>:8989/sonarr` if you configured a URL Base)*.
   - **SONARR_API_KEY**: The API key copied above.

### Radarr Setup & API Key

1. Open your Radarr web interface.
2. Navigate to **Settings &rarr; General &rarr; Security**.
3. Locate and copy your **API Key**.
4. In Omniscrobble:
   - **RADARR_URL**: `http://<radarr-ip>:7878` *(or `http://<radarr-ip>:7878/radarr`)*.
   - **RADARR_API_KEY**: The API key copied above.

### Trakt Watchlist Auto-Downloader

Configure automated synchronization between your Trakt Watchlist and Sonarr/Radarr:

```ini
# Automatically add movies and shows added to your Trakt watchlist
AUTO_ADD_FROM_WATCHLIST=true

# Default Watch Lists lifecycle rules (overridable per list in Watch Lists -> Automation)
# Auto-remove finished movies and truly ended, fully watched TV shows/anime
WATCH_LISTS_AUTO_REMOVE_ON_FINISH=false
# Auto-remove items when Sonarr sends SeriesDelete or Radarr sends MovieDelete
WATCH_LISTS_AUTO_REMOVE_ON_ARR_DELETE=false

# Trigger an immediate download search when adding to Sonarr/Radarr
SEARCH_ON_ADD=true

# Polling interval in seconds (0 = manual via UI only, 1800 = every 30 minutes)
ARR_WATCHLIST_INTERVAL=1800

# Optional: Specific Quality Profile ID and Root Folder path
# If left blank, Omniscrobble automatically uses the first available profile and folder
SONARR_QUALITY_PROFILE_ID=
SONARR_ROOT_FOLDER=
RADARR_QUALITY_PROFILE_ID=
RADARR_ROOT_FOLDER=
```

### Overseerr / Jellyseerr Request Bridge

Route newly bookmarked Trakt Watchlist items to **Overseerr** or **Jellyseerr** as formal media requests rather than sending directly to Sonarr/Radarr. This honors user quotas, quality profiles, and approval workflows:

1. Sign in to your Overseerr or Jellyseerr web interface.
2. Navigate to **Settings** &rarr; **General** &rarr; **API Key**.
3. Configure the following variables in `.env` or the **Settings Hub (*Arr)**:

```ini
# Base URL to Overseerr / Jellyseerr
OVERSEERR_URL=http://<your-server-ip-or-domain>:5055

# API Key found in Settings -> General
OVERSEERR_API_KEY=your_overseerr_api_key_here

# Enable routing Trakt Watchlist acquisitions to Overseerr
OVERSEERR_ENABLED=true
```

> [!TIP]
> When `OVERSEERR_ENABLED=true`, watchlist items are routed to Overseerr/Jellyseerr. If a show or movie already exists or Overseerr is disabled, Omniscrobble automatically falls back to direct Sonarr/Radarr dispatch.

### Post-Watch *Arr Hygiene (Opt-In)

Optionally unmonitor or tag movies in Radarr and ended, fully watched series in Sonarr after the **primary viewer** completes playback (all disabled by default):

```ini
# Unmonitor movies in Radarr once watched by the primary viewer
POST_WATCH_UNMONITOR_RADARR=false

# Unmonitor ended series in Sonarr once the primary viewer finishes the final episode
POST_WATCH_UNMONITOR_SONARR_ENDED=false

# Optional tag labels applied in Radarr / Sonarr (leave blank to disable tagging)
POST_WATCH_RADARR_TAG=
POST_WATCH_SONARR_TAG=
```

These settings can also be toggled live from **Settings Hub &rarr; Automation**.

---

## 4. Tracker Developer Applications & OAuth Setup

### Trakt.tv (Primary Tracker)

1. Sign in to your account at [Trakt.tv](https://trakt.tv).
2. Go to [Trakt API Applications](https://trakt.tv/oauth/applications) and click **New Application**.
3. Fill in the application fields:
   - **Name**: `Omniscrobble` (or any label you prefer).
   - **Description**: `Media server scrobbler bridge`.
   - **Redirect URI**:

     ```text
     urn:ietf:wg:oauth:2.0:oob
     ```

   - **Permissions**: Check `/scrobble` and `/checkin`.
4. Click **Save Application**.
5. Copy the displayed **Client ID** and **Client Secret** into your `.env` (or configure them directly in **Settings Hub ⚙️ &rarr; Trackers**):

   ```ini
   TRAKT_CLIENT_ID=your_client_id_here
   TRAKT_CLIENT_SECRET=your_client_secret_here
   ```

6. Complete initial authorization by starting Omniscrobble and visiting `http://<your-server-ip>:8080/auth`.

---

### Simkl (Movies, Shows, Anime)

1. Sign in to [Simkl](https://simkl.com).
2. Go to the [Simkl Developer Applications](https://simkl.com/settings/developer/) page.
3. Click **New App**:
   - **App Name**: `Omniscrobble`
   - **Redirect URI**: `http://localhost` (or `urn:ietf:wg:oauth:2.0:oob`)
4. Copy the generated **Client ID** and **Client Secret**:

   ```ini
   SIMKL_ENABLED=true
   SIMKL_CLIENT_ID=your_simkl_client_id_here
   SIMKL_CLIENT_SECRET=your_simkl_client_secret_here
   ```

> [!TIP]
> **Client Secret Requirement**: If your Simkl application was created under **Server apps & services**, Simkl OAuth 2.0 strictly requires `SIMKL_CLIENT_SECRET` for token polling. You can enter both your Client ID and Client Secret in `.env` or in the web dashboard via **Settings Hub ⚙️ &rarr; Trackers**.

1. Authorize Simkl in Omniscrobble by opening `http://<your-server-ip>:8080/auth/simkl` (or clicking **Link Simkl** in the dashboard) and entering the generated PIN code on Simkl's activation page.

---

### AniList (Anime Engine)

1. Sign in to [AniList](https://anilist.co).
2. Navigate to [AniList Developer Settings](https://anilist.co/settings/developer).
3. Click **Create New Client**:
   - **Name**: `Omniscrobble`
   - **Redirect URL**:

     ```text
     http://<your-omniscrobble-ip>:8080/auth/anilist/callback
     ```

     *(If using a reverse proxy with a custom domain, use `https://omniscrobble.yourdomain.com/auth/anilist/callback`)*.
4. Click **Save**.
5. Copy your **Client ID** and **Client Secret**:

   ```ini
   ANIME_AUTO_DETECT=true
   ANILIST_ENABLED=true
   ANILIST_CLIENT_ID=your_anilist_client_id_here
   ANILIST_CLIENT_SECRET=your_anilist_client_secret_here
   ```

6. Authorize AniList by navigating to `http://<your-server-ip>:8080/auth/anilist`.

---

### MyAnimeList (MAL Anime Engine)

1. Sign in to [MyAnimeList](https://myanimelist.net).
2. Go to [MyAnimeList API Configuration](https://myanimelist.net/apiconfig).
3. Click **Create ID**:
   - **App Name**: `Omniscrobble`
   - **App Type**: Select **`other`**.
   - **App Redirect URL**:

     ```text
     http://<your-omniscrobble-ip>:8080/auth/mal/callback
     ```

4. Submit the form.
5. Copy your **Client ID** and **Client Secret**:

   ```ini
   MAL_ENABLED=true
   MAL_CLIENT_ID=your_mal_client_id_here
   MAL_CLIENT_SECRET=your_mal_client_secret_here
   ```

6. Authorize MyAnimeList by visiting `http://<your-server-ip>:8080/auth/mal`.

---

### Letterboxd (Social Film Diary)

> 🧪 **Community Beta** — Implemented to Letterboxd CSV import spec; unit-tested; awaiting live user import validation.

When enabled, Omniscrobble saves completed movies and ratings in a local Letterboxd-compatible diary (`data/letterboxd_diary.json`). Use the dashboard or `/api/letterboxd/export` to download a CSV and import it into Letterboxd. Existing entries remain available for export in every tracker state, subject to the current media and privacy rules.

The cloud sync worker writes `data/exports/letterboxd_diary.csv`. Omniscrobble
refreshes an existing snapshot at startup, after a backup restore, and when
an admin saves rules or tracker settings through the dashboard. Each download
evaluates the current rules. Previously downloaded or imported copies retain
the contents they had at export time.

1. In **Settings Hub → Trackers → Letterboxd**, save a username or select **Enable local diary without a username**. You can also configure a username in `.env`.

   ```ini
   LETTERBOXD_ENABLED=true
   LETTERBOXD_USERNAME=your_letterboxd_username
   ```

2. When movies are scrobbled or rated via your media server, Omniscrobble appends entries with movie title, year, IMDb/TMDb ID, rating, and watch date.
3. Navigate to **Dashboard &rarr; Social Diaries** to view your diary and click **Export Letterboxd CSV** to download a ready-to-import CSV file for [Letterboxd Import](https://letterboxd.com/import/).

---

### The Movie Database - TMDb (Lists & Ratings)

> 🧪 **Community Beta** — Implemented to TMDb API v3/v4 spec; unit-tested with mock fixtures; awaiting live user verification.

Sync your watch history, watchlist, and star ratings directly with TMDb.

1. Sign in to [The Movie Database (TMDb)](https://www.themoviedb.org).
2. Go to **Settings &rarr; API** and request a Developer API key.
3. Generate a User Session ID for account rating and watchlist sync. The optional v4 API Read Access Token supplies application credentials. It still requires a user session for account writes.
4. Configure in `.env` (or configure via **Settings Hub ⚙️ &rarr; Trackers**):

   ```ini
   TMDB_ENABLED=true
   TMDB_API_KEY=your_tmdb_api_key_here
   TMDB_SESSION_ID=your_tmdb_user_session_id_here
   # Optional: v4 Bearer token
   TMDB_READ_ACCESS_TOKEN=your_v4_read_access_token
   ```

### Primary Tracker Preference (Trakt-Optional Mode)

Omniscrobble can run with any configured tracker as the primary destination (without requiring Trakt):

```ini
# Preferred primary tracker: auto | trakt | simkl | anilist | mal | tmdb | letterboxd
PRIMARY_TRACKER=auto
```

When set to `auto`, Omniscrobble selects the first active tracker (preferring Trakt if authenticated). You can change this at runtime in **Settings Hub &rarr; Trackers**.

---

## 5. Watch Together & Multi-User Accounts

### Co-Watching Architecture

Omniscrobble's **Co-Watching Engine** solves the "shared watch history" dilemma. When you watch a TV show together with a partner or roommate, Omniscrobble automatically scrobbles and syncs the episode to **both** of your Trakt profiles simultaneously. Solo shows remain exclusive to your own profile.

```mermaid
flowchart LR
    Plex[Plex / Media Server] -->|Webhook: Finished Episode| Omni[Omniscrobble]
    Omni --> TraktSelf["Primary Trakt Account (@selits)"]
    Omni --> Check{"Co-Watch Eligible?<br/>1. Is show whitelisted?<br/>2. Is player authorized?<br/>3. Partner authenticated?"}
    Check -->|Yes: 👥 Co-Watched| TraktPartner["Partner Trakt Account (@partner)"]
    Check -->|No: 👥 Solo| Skip["Skip Partner Sync"]
```

### Configuring Partner Synchronization

1. Set the partner Trakt username in `.env`:

   ```ini
   CO_WATCH_USER=partner_username
   ```

2. Authorize the partner's Trakt account by visiting:

   ```text
   http://<your-omniscrobble-ip>:8080/auth?user=partner_username
   ```

   Token filenames preserve the profile's lowercase username, including dots, underscores, and hyphens. Trakt normally uses `data/tokens/partner_username_tokens.json`. Simkl, AniList, and MyAnimeList use tracker prefixes such as `data/tokens/_simkl.partner_username_tokens.json`. Trakt uses the `_trakt.` prefix when the account name would otherwise overlap a legacy filename. Startup inventories legacy filenames. Files with uncertain ownership stay in place for explicit admin review and reassignment through `/api/admin/tokens/legacy` and `/api/admin/tokens/legacy/reassign`.

   The username `default` is reserved for the primary tracker profile. An administrator can rename an existing `default` dashboard account in Accounts or through `PATCH /api/admin/accounts/default`. A rename preserves existing personal Incognito protection. Renamed and deleted usernames are retired to protect retained data.

### Whitelisting Shows & Hardware Players

```ini
# Comma-separated list of TV show titles to co-watch
CO_WATCH_SHOWS=The Bear, Severance, House of the Dragon, Succession

# Optional: Restrict co-watching to specific living room TV devices
CO_WATCH_PLAYERS=Living Room Apple TV, Shield TV Pro, Main TV

# Also dual-sync movies watched together
CO_WATCH_MOVIES=false
```

### Partner Multi-Tracker Cloud Destinations (Simkl, AniList, MAL)

Co-watch partners can also link and synchronize their own secondary cloud trackers alongside Trakt:

- **Simkl**: Authorize via `http://<your-server-ip-or-domain>:8080/auth/simkl?user=partner_username` (credentials saved to `data/tokens/{username}_simkl_tokens.json`).
- **AniList**: Authorize via `http://<your-server-ip-or-domain>:8080/auth/anilist?user=partner_username` (credentials saved to `data/tokens/{username}_anilist_tokens.json`).
- **MyAnimeList**: Authorize via `http://<your-server-ip-or-domain>:8080/auth/mal?user=partner_username` (credentials saved to `data/tokens/{username}_mal_tokens.json`).

All partner credentials are fully isolated in `data/tokens/`. During co-watched events, Omniscrobble dispatches to all partner-authenticated platforms concurrently with isolated error catching, ensuring partner network issues or token expirations never interfere with your primary scrobbles. The token health worker checks configured named Trakt and Simkl profiles every six hours and attempts renewal within the selected warning window. Trakt and Simkl support expiry metadata and refresh attempts; AniList and MAL tokens do not currently expose stored expiry metadata for advance warnings.

### Household Multi-Tenant Routing Rules (3+ Users)

For homes with 3 or more viewers (e.g. family members, kids profiles, or roommates), Omniscrobble provides a granular **Household Routing Engine**. Instead of syncing solely to a single partner account, you can create rule sets matching player hardware devices, media types, and show titles to dynamically target multiple authenticated user profiles.

- **Granular Filter Matching**: Rules match specific player devices (e.g. `Living Room Apple TV`), media types (`movie`, `episode`), and show titles (`*` for all shows or specific titles like `Severance`).
- **Multi-Target Dispatch**: Each rule can target one or more authenticated profiles simultaneously (e.g. Living Room TV scrobbles to `partner`, `kids`, and `roommate`).
- **Dynamic Dashboard Management**: Add, enable, disable, and delete rules directly from the **Co-Watch & Household Routing** card using the interactive modal.
- **Persistent Storage**: Rules are stored in `data/household_rules.json` (configurable via `HOUSEHOLD_RULES_DATA_FILE`).
- **Backward Compatibility**: Existing 2-user `CO_WATCH_*` environment variables remain fully supported alongside household rules.

> [!TIP]
> You can add shows dynamically to your shared co-watch whitelist on your mobile phone or desktop without restarting the service by clicking the **`+ Co-Watch`** button in the Recent Activity table. Connect and disconnect partner trackers anytime from the **Co-Watch & Multi-User** card on the dashboard.

---

## 6. Multi-Channel Notification Setup

Omniscrobble can send instant notifications when media is scrobbled, rated, added to collections, or when tracker APIs encounter rate limits or outages.

### Discord Webhook

1. In your Discord server, go to **Channel Settings &rarr; Integrations &rarr; Webhooks**.
2. Click **New Webhook**, customize the name and avatar, and click **Copy Webhook URL**.
3. In `.env`:

   ```ini
   DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/<your_webhook_id>/<your_webhook_token>
   ```

### Telegram Bot & Chat ID

1. Open Telegram and search for `@BotFather`. Send `/newbot`, choose a name, and copy the generated **Bot Token**.
2. Start a chat with your new bot and send `/start`.
3. To find your numeric **Chat ID**, send a message to `@userinfobot` on Telegram.
4. In `.env`:

   ```ini
   TELEGRAM_BOT_TOKEN=your_telegram_bot_token_here
   TELEGRAM_CHAT_ID=your_telegram_chat_id_here
   ```

### Ntfy Push Notifications

1. Choose a topic name on public [ntfy.sh](https://ntfy.sh) or your self-hosted Ntfy server.
2. In `.env`:

   ```ini
   NTFY_URL=https://ntfy.sh/your_topic_name
   NTFY_PRIORITY=default
   # Optional Bearer token if your self-hosted topic requires authentication:
   NTFY_AUTH_TOKEN=
   ```

### Pushover Push Alerts

1. Log in to [Pushover](https://pushover.net) and copy your **User Key**.
2. Click **Create an Application/API Token**, name it `Omniscrobble`, and copy the **API Token**.
3. In `.env`:

   ```ini
   PUSHOVER_USER_KEY=your_pushover_user_key_here
   PUSHOVER_API_TOKEN=your_pushover_api_token_here
   # Values above 1 are capped at high priority; emergency retry/expiry is not configured.
   PUSHOVER_PRIORITY=0
   ```

### Gotify Push Alerts

1. Log in to your self-hosted [Gotify](https://gotify.net) web UI.
2. Navigate to **Apps** &rarr; **Create Application**, name it `Omniscrobble`, and copy the generated **App Token**.
3. In `.env`:

   ```ini
   GOTIFY_URL=http://<your-server-ip-or-domain>:8080
   GOTIFY_TOKEN=your_gotify_app_token_here
   GOTIFY_PRIORITY=5
   ```

### Matrix Room Alerts

1. Create or select a dedicated alerts room in your Matrix client (Element, Cinny, etc.).
2. Obtain a Bot Access Token and the Internal Room ID (e.g., `!roomid:matrix.org`).
3. In `.env`:

   ```ini
   MATRIX_HOMESERVER_URL=https://matrix.org
   MATRIX_ACCESS_TOKEN=your_matrix_bot_access_token_here
   MATRIX_ROOM_ID=!roomid:matrix.org
   ```

### Scheduled Weekly Activity Digest

Omniscrobble can compile and dispatch an automated summary report across all enabled notification channels highlighting weekly watch hours, completed movies and episodes, ratings, co-watched sessions, active media servers, and playback clients:

```ini
# Enable scheduled weekly activity digest engine
WEEKLY_DIGEST_ENABLED=true

# Day of week to dispatch digest (sunday, monday, etc.)
WEEKLY_DIGEST_DAY=sunday

# Hour of day (0-23 in local server time, default: 20 for 8:00 PM)
WEEKLY_DIGEST_HOUR=20
```

> [!TIP]
> **Dashboard Configuration & Channel Testing**:
> All notification channels, event toggles (including **Queue Stalled / Failed Alerts** via `NOTIFY_ON_QUEUE_STALLED`, **Token Expiry Alerts** via `NOTIFY_ON_TOKEN_EXPIRY`, and **Upcoming Premiere & Co-Watch Drop Alerts** via `NOTIFY_ON_UPCOMING_DROPS`), digest settings, and the Trakt/Simkl reauthorization warning window can also be configured dynamically in the **Settings Hub ⚙️ &rarr; 🔔 Notifications** tab on your desktop or mobile browser without modifying `.env` or restarting the server. The warning window defaults to 24 hours and can be set to 48 or 72 hours. Each channel includes a 1-click **Test** button to verify delivery immediately, **⚡ Send Digest Now** tests the digest generator instantly, and **⚡ Run Drop Check Now** checks for upcoming premiere and Co-Watch drops on demand.

---

## 7. Complete Environment Variable Reference

### Server Access URL

`SERVER_HOST` and `SERVER_PORT` control where Omniscrobble listens. They do not
identify an address that notification recipients or media servers can reach.
Set `EXTERNAL_URL` to the browser-accessible address, including a custom port or
reverse-proxy path when needed (for example, `https://omniscrobble.example.com/app`).
The Settings Hub **General → Server Access** setting can override this value at
runtime; choosing **Use .env value** clears that override. Without a valid external
URL, token notifications provide manual instructions and omit action links.

| Variable | Default | Type | Runtime Editable? | Description |
| --- | --- | --- | :---: | --- |
| **`SERVER_HOST`** | `0.0.0.0` | String | No | Network interface binding. Must be `0.0.0.0` for Docker, LAN, and remote VPS access. |
| **`SERVER_PORT`** | `8080` | Integer | No | TCP port Omniscrobble listens on. |
| **`ROOT_PATH`** | `""` (empty) | String | No | Optional reverse-proxy URL subpath prefix (e.g. `/omniscrobble`). Normalized without a trailing slash; scopes assets, API calls, SSE, PWA/SW, and cookies. |
| **`FORWARDED_ALLOW_IPS`** | `127.0.0.1,::1` | String | No | Comma-separated trusted proxy IPs/CIDRs allowed to set `X-Forwarded-*` headers. |
| **`SSL_CERT_FILE`** | `""` | String | No | Path to TLS certificate for direct HTTPS termination in Uvicorn. |
| **`SSL_KEY_FILE`** | `""` | String | No | Path to TLS private key for direct HTTPS termination in Uvicorn. |
| **`EXTERNAL_URL`** | `""` | String | No | Public-facing base URL (e.g. `https://omniscrobble.example.com`) for reverse proxy links. |
| **`DEBUG`** | `false` | Boolean | No | Enables verbose debug logging and traceback outputs. |
| **`WEBHOOK_SECRET`** | `""` | String | No | Secret token protecting webhooks and enabling admin access. Admin access is denied when unset. |
| **`ALLOW_OPEN_ADMIN`** | `false` | Boolean | No | Explicitly enables legacy unauthenticated admin access. Use only in isolated local environments. |
| **`CONFIG_ENCRYPTION_KEY`** | `""` | String | No | Passphrase for AES-256-GCM authenticated encryption of tokens, credentials, and settings at rest. |
| **`BACKUP_RETENTION_COUNT`** | `5` | Integer | No | Number of newest local backup snapshots to retain in `data/backups/`; values are bounded to `1`–`50`. Overridable in **Settings Hub → General**. |
| **`BACKUP_SCHEDULE_ENABLED`** | `false` | Boolean | **Yes** | Opt-in scheduled local backup snapshots in `data/backups/`. Configurable in Settings Hub → General. |
| **`BACKUP_SCHEDULE_INTERVAL_HOURS`** | `24` | Integer | **Yes** | Interval in hours between automated local backup snapshots (bounded to `1`–`168`). Configurable in Settings Hub → General. |
| **`LOG_ARCHIVE_MAX_BYTES`** | `10485760` | Integer (bytes) | No | Default maximum size of the active sanitized log before rotation; bounded to 1 MiB–64 MiB. |
| **`LOG_ARCHIVE_BACKUP_COUNT`** | `5` | Integer | No | Default number of rotated log files to retain beside `data/logs/omniscrobble.log`; bounded to `1`–`50` and a 128 MiB combined archive cap. A saved dashboard value overrides this default. |
| **`COOKIE_SAMESITE`** | `lax` | String | No | Cookie SameSite policy (`lax`, `strict`, or `none`) for admin and CSRF session cookies. |
| **`PLEX_ENABLED`** | `false` | Boolean | **Yes** | Enables ingestion of incoming Plex webhooks (`/webhook`). |
| **`JELLYFIN_ENABLED`** | `false` | Boolean | **Yes** | Enables ingestion of incoming Jellyfin webhooks (`/webhook/jellyfin`). |
| **`EMBY_ENABLED`** | `false` | Boolean | **Yes** | Enables ingestion of incoming Emby webhooks (`/webhook/emby`). |
| **`TAUTULLI_ENABLED`** | `false` | Boolean | No | Enables ingestion of incoming Tautulli webhooks (`/webhook/tautulli`). Toggleable at runtime in **Settings Hub → Media Servers**. |
| **`PLEX_ALLOWED_USERS`** | `""` | String (CSV) | No | Comma-separated usernames allowed to scrobble. If empty, all users scrobble. Overridable in **Settings Hub → Rules & Filters**. |
| **`ALLOWED_LIBRARIES`** | `""` | String (CSV) | No | Whitelist of library section names to track (e.g., `Movies, TV Shows`). Overridable in **Settings Hub → Rules & Filters**. |
| **`EXCLUDED_LIBRARIES`** | `Home Videos...` | String (CSV) | **Yes** | Blacklist of library section names to ignore (e.g., `Fitness, Home Videos`). |
| **`MIN_DURATION_SECONDS`** | `300` | Integer | **Yes** | Minimum playback duration in seconds required to scrobble (bypasses trailers, short clips). |
| **`APPLY_MIN_DURATION_TO_EPISODES`** | `false` | Boolean | **Yes** | Whether minimum duration filter applies to TV episodes in addition to movies. |
| **`IGNORED_PATH_PATTERNS`** | `""` | String (CSV) | **Yes** | Comma-separated regex patterns to ignore based on media file path (e.g., `/extras/, \.sample\.`). |
| **`SCROBBLE_MODE`** | `scrobble` | String | No | `scrobble` (real-time play/pause/stop) or `watched_only` (marks watched at threshold). Overridable in **Settings Hub → Rules & Filters**. |
| **`EPISODE_SCROBBLE_THRESHOLD`** | `80.0` | Float (0–100) | **Yes** | Default completion percentage required for automatic episode history; runtime Settings can override it. |
| **`MOVIE_SCROBBLE_THRESHOLD`** | `90.0` | Float (0–100) | **Yes** | Default completion percentage required for automatic movie history; runtime Settings can override it. |
| **`MAX_EVENT_HISTORY`** | `100` | Integer | No | Maximum scrobble events retained in memory and persisted to `data/events.json` (`10`–`5000`). Overridable in **Settings Hub → General**. |
| **`SYNC_COLLECTION`** | `true` | Boolean | **Yes** | Default for automatic Trakt collection adds (`library.new`, Sonarr, Radarr). Runtime **Settings Hub → Trackers & Scrobblers → Automatic collection adds** overrides this without editing `.env` or restarting (persists across restarts and backup/restore; holds queued collection items pending while disabled). Separate from `NOTIFY_ON_COLLECTION`. |
| **`TRAKT_CLIENT_ID`** | `""` | String | **Yes** | Trakt API OAuth Application Client ID. Configurable live in Settings Hub. |
| **`TRAKT_CLIENT_SECRET`** | `""` | String | **Yes** | Trakt API OAuth Application Client Secret. Configurable live in Settings Hub. |
| **`PLEX_URL`** | `""` | String | **Yes** | Direct Plex Media Server connection for library sync and active playback measurement. |
| **`PLEX_TOKEN`** | `""` | String | **Yes** | Plex API token for library sync and active playback measurement. |
| **`JELLYFIN_URL`** | `""` | String | **Yes** | Direct connection URL to Jellyfin Media Server. |
| **`JELLYFIN_TOKEN`** | `""` | String | **Yes** | Jellyfin API Key. |
| **`JELLYFIN_USER_ID`** | `""` | String | **Yes** | Jellyfin internal 32-character User ID. |
| **`EMBY_URL`** | `""` | String | **Yes** | Direct connection URL to Emby Media Server. |
| **`EMBY_TOKEN`** | `""` | String | **Yes** | Emby API Key. |
| **`EMBY_USER_ID`** | `""` | String | **Yes** | Emby internal User ID. |
| **`REVERSE_SYNC_INTERVAL`** | `0` | Integer | **Yes** | Periodic reconciliation interval in seconds (`0` = manual via UI only). |
| **`REVERSE_SYNC_ON_STARTUP`** | `false` | Boolean | **Yes** | Run library reconciliation scan automatically on service startup. |
| **`REVERSE_SYNC_RATINGS`** | `true` | Boolean | **Yes** | Reconcile numerical and star ratings between media servers and Trakt. |
| **`BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS`** | `24` | Integer | No | Frequency of automated background cloud synchronization and Letterboxd diary export in hours (`0` = disabled, max `168`). Overridable in **Settings Hub → Trackers**. |
| **`MULTI_SERVER_MIRRORING`** | `false` | Boolean | **Yes** | Real-time multi-server mirroring (Plex ⇄ Jellyfin / Emby) on scrobble completion and ratings. |
| **`SESSION_POLLING_ENABLED`** | `false` | Boolean | **Yes** | Opt-in periodic session polling fallback using Plex/Jellyfin/Emby APIs (works without Plex Pass). |
| **`SESSION_POLLING_INTERVAL`** | `20` | Integer | **Yes** | Active session polling interval in seconds (`5`–`300`). Configurable in Settings Hub → Media Servers. |
| **`SONARR_URL`** | `""` | String | **Yes** | Base URL to Sonarr instance (e.g., `http://192.168.1.50:8989`). |
| **`SONARR_API_KEY`** | `""` | String | **Yes** | Sonarr 32-character API key. |
| **`RADARR_URL`** | `""` | String | **Yes** | Base URL to Radarr instance (e.g., `http://192.168.1.50:7878`). |
| **`RADARR_API_KEY`** | `""` | String | **Yes** | Radarr 32-character API key. |
| **`OVERSEERR_URL`** | `""` | String | **Yes** | Base URL to Overseerr or Jellyseerr instance (e.g., `http://192.168.1.50:5055`). |
| **`OVERSEERR_API_KEY`** | `""` | String | **Yes** | Overseerr / Jellyseerr API key found in Settings &rarr; General. |
| **`OVERSEERR_ENABLED`** | `false` | Boolean | **Yes** | Routes Trakt Watchlist bookmarks to Overseerr/Jellyseerr media requests. |
| **`AUTO_ADD_FROM_WATCHLIST`** | `false` | Boolean | **Yes** | Automatically grab movies/shows added to your Trakt watchlist. |
| **`WATCH_LISTS_AUTO_REMOVE_ON_FINISH`** | `false` | Boolean | **Yes** | Global default for auto-removing finished movies and truly ended, fully watched TV shows/anime from local Watch Lists (overridable per list). |
| **`WATCH_LISTS_AUTO_REMOVE_ON_ARR_DELETE`** | `false` | Boolean | **Yes** | Global default for auto-removing items from local Watch Lists on Sonarr `SeriesDelete` / Radarr `MovieDelete` webhooks (overridable per list). |
| **`SEARCH_ON_ADD`** | `true` | Boolean | **Yes** | Trigger immediate download searches in Sonarr/Radarr when importing. |
| **`ARR_WATCHLIST_INTERVAL`** | `0` | Integer | No | Watchlist sync polling frequency in seconds (`0` = manual, `1800` = 30m, max `86400`). Overridable in **Settings Hub → Automation & Arrs**. |
| **`ARR_NOTIFY_ON_ADD`** | `true` | Boolean | **Yes** | Dispatches a notification when Content Bridge adds a movie or series to Overseerr, Sonarr, or Radarr. |
| **`SIMKL_ENABLED`** | `false` | Boolean | **Yes** | Enables secondary scrobbling and sync to Simkl. |
| **`SIMKL_CLIENT_ID`** | `""` | String | **Yes** | Simkl OAuth developer application Client ID. Configurable live in Settings Hub. |
| **`SIMKL_CLIENT_SECRET`** | `""` | String | **Yes** | Simkl OAuth developer application Client Secret. Configurable live in Settings Hub. |
| **`ANIME_AUTO_DETECT`** | `true` | Boolean | No | Detects anime titles and activates GraphQL AniList ID resolution. Overridable in **Settings Hub → Trackers**. |
| **`ANILIST_ENABLED`** | `false` | Boolean | **Yes** | Enables dispatch to AniList. |
| **`ANILIST_CLIENT_ID`** | `""` | String | **Yes** | AniList API Client ID. Configurable live in Settings Hub. |
| **`ANILIST_CLIENT_SECRET`** | `""` | String | **Yes** | AniList API Client Secret. Configurable live in Settings Hub. |
| **`MAL_ENABLED`** | `false` | Boolean | **Yes** | Enables dispatch to MyAnimeList. |
| **`MAL_CLIENT_ID`** | `""` | String | **Yes** | MyAnimeList API Client ID. Configurable live in Settings Hub. |
| **`MAL_CLIENT_SECRET`** | `""` | String | **Yes** | MyAnimeList API Client Secret. Configurable live in Settings Hub. |
| **`TMDB_ENABLED`** | `true` | Boolean | **Yes** | Enables watch history, watchlist, and rating dispatch to TMDb. |
| **`TMDB_API_KEY`** | `""` | String | **Yes** | The Movie Database (TMDb) v3 API key. |
| **`TMDB_SESSION_ID`** | `""` | String | **Yes** | TMDb authenticated user session ID for ratings and scrobbles. |
| **`TMDB_READ_ACCESS_TOKEN`** | `""` | String | **Yes** | TMDb v4 API Read Access Token (Bearer). |
| **`LETTERBOXD_ENABLED`** | `true` | Boolean | **Yes** | Default pause preference for a configured Letterboxd diary. Configuration requires a username or explicit dashboard opt-in. |
| **`LETTERBOXD_USERNAME`** | `""` | String | **Yes** | Letterboxd account username. |
| **`CO_WATCH_USER`** | `""` | String | **Yes** | Target partner Trakt username for dual-syncing watched media. |
| **`CO_WATCH_SHOWS`** | `""` | String (CSV) | **Yes** | Whitelist of TV show titles eligible for dual-sync. |
| **`CO_WATCH_PLAYERS`** | `""` | String (CSV) | **Yes** | Whitelist of player/device names eligible for dual-sync. |
| **`CO_WATCH_MOVIES`** | `false` | Boolean | **Yes** | Enables dual-sync for feature movies. |
| **`HOUSEHOLD_RULES_DATA_FILE`** | `data/household_rules.json` | Path | No | Persistent JSON store for multi-tenant household routing rules. |
| **`TRAKT_TOKENS_FILE`** | `trakt_tokens.json` | Path | No | File path for primary Trakt OAuth token storage (Docker defaults to `/app/data/trakt_tokens.json`). |
| **`LOG_LEVEL`** | `INFO` | String | No | Root Python logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). Invalid values fall back to `INFO`. |
| **`QUEUE_DB_FILE`** | `data/queue.db` | String | No | SQLite database path for offline retry queue. |
| **`QUEUE_RETRY_INTERVAL`** | `300` | Integer | No | Offline queue retry worker cadence in seconds. |
| **`QUEUE_STALLED_PENDING_MINUTES`** | `120` | Integer | **Yes** | Age threshold (in minutes) after which pending/processing offline queue items are counted as stale in `GET /api/health/details` and trigger queue-stalled alerts. Configurable in Settings Hub → Notifications. |
| **`QUEUE_SAFETY_CHECK_TIME`** | `""` | String (`HH:MM`) | **Yes** | Optional daily 24-hour time for a scheduled queue safety check that bypasses the regular alert cooldown when items are failed or stale. Configurable in Settings Hub → Notifications. |
| **`QUEUE_SAFETY_CHECK_TIMEZONE`** | `UTC` | String (IANA TZ) | **Yes** | IANA timezone name (e.g., `America/Los_Angeles`) used to evaluate `QUEUE_SAFETY_CHECK_TIME` safely across DST transitions. Configurable in Settings Hub → Notifications. |
| **`KEEP_SAFE_ENABLED`** | `false` | Boolean | **Yes** | Enables daily syncing of a protected TV show list onto a Plex show label. Configurable in Settings Hub → General. |
| **`KEEP_SAFE_LABEL`** | `keep` | String | **Yes** | Plex label applied to protected shows (preserving all other existing labels). Configurable in Settings Hub → General. |
| **`KEEP_SAFE_SOURCE_TYPE`** | `""` | String | **Yes** | Source list type for Keep-Safe sync: `trakt_list`, `trakt_watchlist`, `simkl_watchlist`, or `mdblist_url`. Configurable in Settings Hub → General. |
| **`KEEP_SAFE_LIST_SLUG`** | `""` | String | **Yes** | Trakt list slug when `KEEP_SAFE_SOURCE_TYPE=trakt_list`. Configurable in Settings Hub → General. |
| **`KEEP_SAFE_LIST_USERNAME`** | `""` | String | **Yes** | Optional Trakt list owner username when `KEEP_SAFE_SOURCE_TYPE=trakt_list` (defaults to authenticated user `me`). Configurable in Settings Hub → General. |
| **`KEEP_SAFE_MDBLIST_URL`** | `""` | String (HTTPS URL) | **Yes** | SSRF-validated MDBList JSON URL when `KEEP_SAFE_SOURCE_TYPE=mdblist_url`. Configurable in Settings Hub → General. |
| **`KEEP_SAFE_SYNC_TIME`** | `02:45` | String (`HH:MM`) | **Yes** | Daily 24-hour time for the Keep-Safe Plex label sync. Configurable in Settings Hub → General. |
| **`KEEP_SAFE_SYNC_TIMEZONE`** | `UTC` | String (IANA TZ) | **Yes** | IANA timezone name used to evaluate `KEEP_SAFE_SYNC_TIME` safely across DST transitions. Configurable in Settings Hub → General. |
| **`PROMETHEUS_METRICS_ENABLED`** | `true` | Boolean | No | Exposes Prometheus telemetry at `/metrics`. |
| **`DISCORD_WEBHOOK_URL`** | `""` | String | **Yes** | Discord incoming webhook URL. |
| **`TELEGRAM_BOT_TOKEN`** | `""` | String | **Yes** | Telegram Bot API token from `@BotFather`. |
| **`TELEGRAM_CHAT_ID`** | `""` | String | **Yes** | Telegram target numeric Chat ID. |
| **`NTFY_URL`** | `""` | String | **Yes** | Ntfy server URL and topic name. |
| **`PUSHOVER_USER_KEY`** | `""` | String | **Yes** | Pushover User Key. |
| **`PUSHOVER_API_TOKEN`** | `""` | String | **Yes** | Pushover Application API Token. |
| **`PUSHOVER_PRIORITY`** | `0` | Integer | **No** | Delivery priority; values above 1 are capped at high priority because emergency retry/expiry is not configured. |
| **`GOTIFY_URL`** | `""` | String | **Yes** | Gotify push server base URL (e.g., `http://192.168.1.50:8080`). |
| **`GOTIFY_TOKEN`** | `""` | String | **Yes** | Gotify application token for push notifications. |
| **`GOTIFY_PRIORITY`** | `5` | Integer | **Yes** | Gotify notification delivery priority (0–10). |
| **`MATRIX_HOMESERVER_URL`** | `""` | String | **Yes** | Matrix homeserver base URL (e.g., `https://matrix.org`). |
| **`MATRIX_ACCESS_TOKEN`** | `""` | String | **Yes** | Matrix bot account access token (Bearer). |
| **`MATRIX_ROOM_ID`** | `""` | String | **Yes** | Matrix target internal Room ID (e.g., `!roomid:matrix.org`). |
| **`WEEKLY_DIGEST_ENABLED`** | `false` | Boolean | **Yes** | Enables scheduled background weekly activity digest dispatches. |
| **`WEEKLY_DIGEST_DAY`** | `sunday` | String | **Yes** | Day of week to dispatch the activity digest (`sunday`, `monday`, etc.). |
| **`WEEKLY_DIGEST_HOUR`** | `20` | Integer | **Yes** | Hour of day (0–23 in local server time) to dispatch the activity digest. |
| **`NOTIFY_ON_SCROBBLE`** | `true` | Boolean | **Yes** | Dispatches alerts on completed scrobbles. |
| **`NOTIFY_ON_RATE`** | `true` | Boolean | **Yes** | Dispatches alerts when items are rated. |
| **`NOTIFY_ON_COLLECTION`** | `true` | Boolean | **Yes** | Dispatches collection import notification alerts (**Collection Import Alerts** in Settings Hub; independent of `SYNC_COLLECTION` collection writes). |
| **`NOTIFY_ON_FAILURE`** | `true` | Boolean | **Yes** | Master toggle for failure alerts across tracker sync failures and scheduled backup failures. Granular per-category modes and narrowing tracker overrides live under **Settings Hub → Notifications → Failure Alerts**. |
| **`NOTIFY_ON_QUEUE_STALLED`** | `true` | Boolean | **Yes** | Dispatches a privacy-safe daily operational alert (aggregate counts only, no titles or usernames) when offline queue items are failed, awaiting confirmation, or pending longer than `QUEUE_STALLED_PENDING_MINUTES`. |
| **`NOTIFY_ON_TOKEN_EXPIRY`** | `true` | Boolean | **Yes** | Dispatches daily token expiration alerts when Trakt or Simkl OAuth tokens need reauthorization. |
| **`NOTIFY_ON_UPCOMING_DROPS`** | `false` | Boolean | **Yes** | Dispatches deduplicated notifications every 6 hours (via the **Weekly Digest / `digest`** notification route) for upcoming Sonarr season premieres (`E01`) and Co-Watch episode drops (Incognito-filtered, respects hidden Up Next shows). |
| **`PRIMARY_TRACKER`** | `auto` | Enum | **Yes** | Preferred primary tracker (`auto`, `trakt`, `simkl`, `anilist`, `mal`, `tmdb`, `letterboxd`). Allows Trakt-optional operation with any active tracker. |
| **`POST_WATCH_UNMONITOR_RADARR`** | `false` | Boolean | **Yes** | Opt-in: unmonitor a movie in Radarr after an eligible completed watch. |
| **`POST_WATCH_UNMONITOR_SONARR_ENDED`** | `false` | Boolean | **Yes** | Opt-in: unmonitor an `ended` series in Sonarr after its final episode is watched. |
| **`POST_WATCH_RADARR_TAG`** | `""` | String | **Yes** | Opt-in tag label (created automatically if missing) applied to watched movies in Radarr. |
| **`POST_WATCH_SONARR_TAG`** | `""` | String | **Yes** | Opt-in tag label (created automatically if missing) applied to completed ended series in Sonarr. |

---

## 8. Homelab Networking & Troubleshooting

### Docker Inter-Container Networking

When running Omniscrobble alongside Plex, Jellyfin, Sonarr, or Radarr in Docker, `localhost` refers to the container itself, **not** your host machine.

- **Bridge Network (Recommended)**: Place containers on a shared Docker network (e.g., `media-net`):

  ```yaml
  networks:
    media-net:
      external: true
  ```

  You can then address services directly by their container names:

  ```text
  SONARR_URL=http://sonarr:8989
  RADARR_URL=http://radarr:7878
  JELLYFIN_URL=http://jellyfin:8096
  ```

- **Host Networking**: If using `network_mode: host`, services can communicate via `http://127.0.0.1:<PORT>`.
- **Docker Host Gateway**: If Omniscrobble is containerized but Plex runs natively on the host:
  - Use `http://172.17.0.1:32400` or add `extra_hosts: ["host.docker.internal:host-gateway"]` and use `http://host.docker.internal:32400`.

### Reverse Proxy & SSL Headers

If you host Omniscrobble behind a reverse proxy (Nginx, Traefik, Caddy, Cloudflare Tunnels, or SWAG), ensure standard forwarding headers are preserved so that Omniscrobble properly validates secure cookies and reconstructs webhook callback URLs:

Set `FORWARDED_ALLOW_IPS` to the proxy's source IP or CIDR. The default is
`127.0.0.1,::1`; forwarded headers from other addresses are ignored. For Docker,
use the proxy container's address or the gateway address observed by the
Omniscrobble container. Avoid `*`, because untrusted clients could spoof their
IP address and HTTPS scheme.

If you launch Uvicorn directly, pass `--no-proxy-headers` so Omniscrobble can
apply its configured policy to the original connection. The standard launcher
already does this.

#### Nginx Configuration Snippet

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

#### Caddy Configuration Snippet

```caddy
omniscrobble.yourdomain.com {
    reverse_proxy 127.0.0.1:8080
}
```

### Local Self-Signed SSL Certificates

If your media servers use internal self-signed HTTPS certificates, ensure that the URL protocol is configured as `https://` and that your host system's certificate store trusts your local Certificate Authority (CA). The media server and acquisition connection tests accept HTTP or HTTPS base URLs, including private network destinations. Use a base URL without embedded credentials, a query string, or a fragment. If you change the saved base URL, re-enter the token or API key before running the connection test.

To save a changed URL for a media server, acquisition provider, ntfy, Gotify, or Matrix, re-enter or explicitly clear the saved credential. The ntfy, Gotify, and Matrix connection tests also require the credential to be entered when testing a changed destination. A cleared notification credential overrides its environment default.

---

> 📖 **Related Documentation:**
>
> - [**Feature Guides & Deep Dives**](./docs/FEATURES.md) — In-depth walkthroughs for Co-Watching, Two-Way Reconciliation, and Content Bridge.
> - [**Troubleshooting & Diagnostics**](./docs/TROUBLESHOOTING.md) — Solutions for common webhook error codes, health checks, and networking.
> - [**Deployment Guide**](./DEPLOYMENT.md) — 24/7 background operation with systemd, Docker, and reverse proxies.

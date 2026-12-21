# Omniscrobble Incognito Mode Guide

Incognito Mode lets you watch movies, TV episodes, and anime without Omniscrobble reporting that viewing to connected tracking services—either immediately during playback or retroactively later via reconciliation, retries, or exports.

Normal tracking remains the default when Incognito is inactive. Enabling or resuming Incognito never requires re-authentication, restarts, or deleting existing history on connected trackers.

---

## 1. Privacy Boundaries & Scope

### What Incognito protects

- **Live and delayed playback reporting**: Incoming webhooks (Plex, Jellyfin, Emby), direct `/api/scrobble` events, heartbeats, and automation replays are evaluated against Incognito before debugger capture, playback state, logs, activity persistence, notifications, or tracker writes.
- **Sticky session protection**: Any viewing session that overlaps a pause or is explicitly skipped remains excluded after the pause expires, after manual resume, and across application restarts.
- **Retroactive protection**: Protected viewings are withheld during two-way server reconciliation, cross-tracker reconciliation, scheduled cloud sync cycles, offline queue drains, Co-Watch fan-out, and Letterboxd CSV snapshot generation.
- **Existing history and later rewatches**: Watch history predating Incognito stays intact. Source watched flags on your media server are never cleared automatically. A later, distinct eligible viewing of the same item can sync normally when the upstream source provides reliable occurrence evidence.
- **Independent user actions**: Explicit ratings (except diary writes that also log a watch), collection updates, watchlist changes, and manual history removal remain governed by their existing eligibility rules.

### What Incognito does NOT do

- **Media server privacy**: Plex, Jellyfin, and Emby still record playback in their own local watch histories and dashboards.
- **External clients**: Independent scrobblers, official tracker plugins, or standalone scripts (such as `scripts/simulate_webhook.py` pointed directly at a tracker) operate outside Omniscrobble's enforcement boundary.
- **Previously delivered requests**: Requests already sent to an upstream tracker before Incognito was activated or before a session was skipped cannot be revoked automatically. The dashboard warns about this boundary and never claims prior delivery was undone.
- **Local host operator access**: Plain-text files on disk (such as rotated log archives or SQLite databases on the host volume) remain readable to host administrators; Incognito filters application-exposed disclosure surfaces and restricts database permissions (`0600`).

### V1 vs V2 scope

| Capability | Status |
| :--- | :--- |
| Timed pause presets (30m, 1h, 2h, 4h, 8h), indefinite pause, and manual resume | Implemented (V1) |
| Personal account scope (verified media-server binding) and admin global scope | Implemented (V1) |
| Skip current active playback session (confirmed Jellyfin/Emby or possible Plex match) | Implemented (V1) |
| Sticky session exclusions across expiry, resume, and restart | Implemented (V1) |
| Retroactive protection across reconciliation, retries, Co-Watch, exports, and anime progress | Implemented (V1) |
| One-time administrator manual history override with audit trail | Implemented (V1) |
| Permanent per-movie, per-episode, and per-series exclusion rules and search UI | Implemented (V2) |
| Custom pause durations (5–1440 minutes) and scheduled recurring pauses | Implemented (V2) |

---

## 2. Global vs Personal Controls

### Global scope (Administrators)

Administrators can activate or resume a global pause from the dashboard header **Incognito** button (or via `/api/incognito/*`). A global pause holds viewing writes across all users and media servers.

### Personal scope (Household Members)

Signed-in local dashboard accounts can manage a personal pause from the same header control (or via `/api/incognito/personal/*`) without affecting other household members who have their own verified bindings:

1. **Verified media-server binding required to activate**: Open **My Account** and link your Jellyfin or Emby account (authenticated against the configured server using a temporary session that is closed immediately) or your Plex account (via Plex PIN authorization with configured-server access verification). Dashboard usernames and profile labels are never treated as proof of upstream identity.
2. **Safe unlinking and account deletion**: A member can still resume their own active pause after unlinking their last media profile. Deleting a dashboard account automatically closes any active personal pause owned by that account so it cannot remain orphaned, while retaining all prior private session exclusions.
3. **Co-Watch and household isolation**: Automatic Co-Watch fan-out evaluates the original viewer's Incognito state before dispatching to each recipient. A personal pause blocks all recipients for the paused viewer (including mid-write if the session is still open), while another household member's independent watch continues normally.
4. **Unbound viewing safety**: When any personal pause is active, incoming viewing events whose upstream server/account cannot be attributed to a verified owner are held conservatively rather than risking a scope bypass.

---

## 3. Skipping an Active Playback Session

When no global pause is active, authorized users can mark a currently playing session private without pausing all other tracking:

- **Jellyfin and Emby (`confirmed` match)**: Identified by `(source_service, server_instance_id, upstream_account_id, playback_session_id)` scoped to the native item. Skipping removes the session from Now Playing without sending a tracker stop and protects only that session.
- **Plex (`possible` match)**: Plex webhooks do not supply a stable playback session ID. Skipping uses the current `(player_id, native_item_id)` pair. Because Plex cannot distinguish a later replay of the same item on that same player, the private decision can hold that later replay as well. The dialog surfaces this tradeoff before confirmation.
- **Stale selection guard**: Each active occurrence receives an opaque selection token (`session_id`). If playback stops, changes items, or changes account ownership before the skip commits, the server rejects the stale request with HTTP `409 Conflict` and refreshes the list.
- **Finished playback cards**: A watch that closed cleanly via `PlaybackStop` / `playback.stop` (Jellyfin/Emby) or `media.stop` (Plex) before a pause remains visible on the recently finished card during and after a later pause/resume. Replaying that Plex item on the same player during a pause immediately hides the card.

---

## 4. Retroactive Protection & Provider Limitations

Incognito stores minimal non-sensitive protection metadata in a dedicated SQLite database (`data/incognito.db`, schema v2) containing UTC pause intervals, sticky session decisions (`allowed`, `private`, `ambiguous`), canonical catalog IDs, season/episode coordinates, permanent `exclusion_rules`, and timezone-aware `pause_schedules`. Backup/restore unions V2 rules and schedules additively and remains backward-compatible with v1 archives. Display titles, file paths, credentials, and raw webhook payloads are never stored in `data/incognito.db`.

### How retroactive checks work

- **Two-way server reconciliation & mirroring**: Both preview and execution evaluate current Incognito rules. Matching protected items and rows without a reliable occurrence timestamp are held without modifying the media server's watched state.
- **Cross-tracker reconciliation & scheduled cloud sync**: Saved history is checked against pause intervals and saved exclusions in both directions. Later timestamped rewatches pass when the provider supplies comparable catalog IDs and a verified timestamp strictly after the pause/exclusion.
- **Offline retry queue**: Excluded writes are never enqueued. Queued items recheck Incognito before every replay attempt; held items spend zero retry attempts.
- **Ambiguous completions after resume**: Completions lacking session identity and a trustworthy occurrence timestamp (for example, standalone `/api/scrobble` completions without timestamps) stay held after a pause resumes when an earlier pause could explain them.
- **Cumulative anime progress**: Trackers that store only an episode count (AniList, MyAnimeList) would imply completion of earlier episodes if a higher episode number is written. Incognito holds cumulative progress updates that would cover a protected episode, while leaving ratings and unrelated series unaffected.
- **Letterboxd diary & CSV snapshots**: Date-only diary dates are treated as whole UTC days, so a date overlapping a pause stays held. Pause, resume, skip, and backup restore invalidate stale CSV snapshots before regenerating them; if a restore fails partway (such as a busy queue returning HTTP `409`), a pending marker ensures the next successful restore regenerates the CSV.

### Provider capability & verification matrix

| Provider | Identity / Timestamp Evidence | Incognito Handling & Limitations | Verification Status |
| :--- | :--- | :--- | :--- |
| **Plex** | Account, server UUID, player UUID, native `ratingKey`; no webhook session ID | Active skip uses `possible` player/item match (may also hold repeat on same player). `media.stop` bounds prior allowed watches. Aggregate watched flags without timestamps stay held. | Automated unit/integration/browser verified; **live server smoke deferred** |
| **Jellyfin** | Confirmed `PlaySessionId`, server ID, user ID, native item ID, `UtcTimestamp` | Full confirmed session isolation, clean stop closure, and post-resume timestamped start verification. | Automated unit/integration/browser verified (Community Beta; **live server smoke deferred**) |
| **Emby** | Confirmed `PlaySessionId`, server ID, user ID, native item ID, `Date` | Full confirmed session isolation, clean stop closure, and post-resume timestamped start verification. | Automated unit/integration/browser verified (Community Beta; **live server smoke deferred**) |
| **Standalone (`/api/scrobble`)** | No upstream session ID or verified occurrence timestamp | Held during pauses and conservatively held after resume if completion lacks session/timestamp evidence. | Automated unit/integration verified |
| **Trakt.tv** | Per-event playback/history with UTC timestamps and catalog IDs | Send-time eligibility rechecked before every POST, including after 401 refresh and 429 backoff. Later timestamped rewatches sync cleanly. | Automated mocked transport verified; **live server smoke deferred** |
| **Simkl** | Per-event playback/history with UTC timestamps and catalog IDs | Send-time eligibility rechecked before every POST, including after backoff. Cross-sync filters both directions. | Automated mocked transport verified; **live server smoke deferred** |
| **AniList / MyAnimeList** | Cumulative episode progress counts | Holds cumulative counts that would cover an excluded episode. Ratings remain independent. | Automated mocked transport verified (Community Beta) |
| **Letterboxd** | Local diary JSON and RFC-4180 CSV export (date-only) | Date-only entries treated as whole UTC days; CSV invalidated/regenerated on privacy changes and restores. Rating writes that log a watch are checked. | Automated unit/integration verified (Community Beta) |
| **TMDb** | Watchlist and rating endpoints | Viewing-derived watchlist writes are suppressed during pauses; independent ratings follow existing rules. | Automated mocked transport verified (Community Beta) |
| **Sonarr / Radarr** | Collection / watchlist acquisition | Independent from viewing history; unaffected by viewing pauses. | Automated unit/integration verified |

---

## 5. Privacy Surfaces

Incognito applies one shared disclosure projection across user-facing surfaces so protected viewings do not leak indirectly:

- **Dashboard Activity, Pagination, CSV/JSON Exports, Analytics, and Weekly Digests**: Filtered against current pause windows and saved exclusions; confirmed eligible rewatches appear independently.
- **Webhook Inspector & Automation Review Queue**: Private events are blocked before capture when active, and retained entries are rechecked before listing, inspecting, copying, testing, or approving. Protected reviews return HTTP `404 Not Found` (indistinguishable from absent entries).
- **Application Logs & Backup Log Archives**: Log lines (including multiline continuations) whose timestamps fall within a pause or observed private session window are omitted from the log viewer and backup downloads. Unrelated diagnostics sharing the same second can also be withheld; complete coverage failure withholds log disclosures.
- **Notifications & Failure Alerts**: Viewing notifications and tracker failure alerts recheck Incognito immediately before sending to each destination.

---

## 6. One-Time Administrator Override

When a manual **Mark Watched** action is held solely because of a saved historical exclusion after tracking has resumed (never during an active pause):

- An administrator can confirm a **one-time override** for **one** watched action to **one** selected tracker that supports direct viewing-history writes (for example, Trakt or Simkl), with **Co-Watch disabled**.
- Letterboxd diary/CSV exports, playback starts, household fan-out, queue retries, replays, and reconciliation cannot use the override.
- Before dispatch, the server rechecks active pauses and writes an audit entry (`incognito_manual_history_override`) recording only the acting administrator and generic action—no media title or ID.
- Override dispatches suppress viewing notifications and tracker failure alerts. If rate-limited into the offline queue, the queued row stays held under the original protection decision.

---

## 7. Backup, Restore, Fail-Closed Recovery & Rollback

### Fail-closed protection

- **Initialization marker**: After first successful initialization, Omniscrobble writes an owner-only marker (`data/.incognito.db.initialized`). If `data/incognito.db` is later missing, corrupted, or replaced with an empty file while the marker exists, startup keeps viewing writes held (`protection_coverage: "unavailable"`) rather than silently treating the volume as fresh.
- **Diagnostics**: Check **System → Setup and recovery checks → Incognito protection** (or `/api/incognito/status`). Resuming a pause never clears an `incomplete` or `unavailable` coverage hold.

### Additive backup & restore

- Backups include a consistent SQLite snapshot of `data/incognito.db` alongside account bindings and other application state.
- Restore preview validates the archive snapshot and warns when coverage is incomplete or local coverage is already held.
- Applying a restore **unions** pause intervals and session decisions additively so restoring an older backup never deletes newer protections. Restoring a legacy archive without `data/incognito.db` keeps local protections and sets coverage to `incomplete`, holding viewing writes until reconciled.

### Safe rollback procedure

Never downgrade directly to a build that does not enforce Incognito while webhooks or scheduled sync jobs can run against protected data:

1. Block incoming webhooks and dashboard writes, then stop the Omniscrobble service (see [Deployment Guide](../DEPLOYMENT.md)).
2. Preserve a private copy of the stopped `data/` volume, including `data/incognito.db`, `data/.incognito.db.initialized`, SQLite sidecar files, and account bindings, in addition to an encrypted application backup.
3. Start a compatible build in isolation and verify **System → Setup and recovery checks → Incognito protection** reports complete coverage before re-enabling webhooks or background reconciliation.
4. See [Incognito Readiness Contract — Rollback and recovery](INCOGNITO_CONTRACT.md#rollback-and-recovery) for the full step-by-step rehearsal checklist.

---

## 8. API Reference & Related Documentation

- **REST endpoints**: See [API Reference — Incognito endpoints](API.md#4-admin-session--authorization) for full schemas on `/api/incognito/*` and `/api/incognito/personal/*`.
- **Technical & readiness contract**: [Incognito Readiness Contract](INCOGNITO_CONTRACT.md) and [Gate C Readiness Review](INCOGNITO_READINESS.md).
- **Dashboard feature overview**: [Feature Guides — Review safeguards and household controls](FEATURES.md#review-safeguards-and-household-controls).
- **Testing & local verification**: [Local Testing Guide](LOCAL_TESTING.md). Live server smoke testing against dedicated Plex, Trakt, and Simkl test accounts remains deferred pending maintainer-authorized live runs.

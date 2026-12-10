# Release Notes

## Unreleased

### Added

- Webhook Listen Mode in server settings and a per-item Queue Inspector in
  Operations, with privacy-safe views and admin retry and discard controls.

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

### v4.1.0 Release Gates

- Keep the December 9 playback and unexpected primary Trakt history incident
  open until the incident replay, writer attribution, and live provider
  checks are documented. Resolve any further defects and add regression
  coverage before releasing. See the
  [threshold validation runbook](./SCROBBLE_THRESHOLD_VALIDATION.md).

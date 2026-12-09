# Release Notes

## Unreleased

### Fixed

- Enforced effective movie and episode scrobble thresholds across Plex, Jellyfin, Emby, standalone ingestion, tracker dispatch, household routing, and queued live-completion retries.
- Preserved reported playback progress instead of treating a server scrobble signal as 100% completion. When a stop event omits its offset, Omniscrobble can recover progress from a confidently matched active playback session.
- Kept active playback sessions available when an early watched signal is deferred, and withheld Trakt/Simkl stop calls that could mark a watch at their native 80% threshold before a higher Omniscrobble threshold.
- Added threshold status to active playback cards and actual progress/threshold outcomes to decision traces. Explicit manual watched-history actions remain supported.

# CQ-015 — Manual Scrobble, Rating and Recovery Workflows

**Status: In review; implementation complete on `chore/code-quality-baseline`.**
CQ3 remains In progress. Subsequent CQ-016 work is recorded in
[Recovery diagnostics](RECOVERY_DIAGNOSTICS.md); these measurements retain the
CQ-015 snapshot. No commit, push, release or GitHub matrix
execution is claimed. Incognito has not started; Gate C, scheduled after CQ5, remains closed.

## Component boundaries

`app/services/manual_scrobble.py` owns manual start, watched-history submission and
history removal through `ManualScrobbleWorkflow`. It receives explicit services,
clock, lifecycle task factory and activity/statistics/delivery callbacks. The
existing `ManualScrobbleRequest` and `RemoveHistoryRequest` models retain their
fields, defaults, extra-field policy and compatibility exports from the runtime.
The workflow imports no HTTP framework or production controller.

`app/routes/manual.py` owns the existing demo shortcut, authorization and cached
profile lookup. Real operations resolve the actor after authorization and call the
workflow. `ProductionRuntime` retains route declarations and thin compatibility
delegates, binding its current owned dependencies for each invocation. Constructing
these stateless bindings creates no clients, stores, tasks or persisted state.

Ratings already run through `MediaEventProcessor` and the existing multi-tracker
rating dispatcher. This task reuses that path and adds independent rating/retry
coverage. It adds no rating endpoint or new action to the manual history API.
Authorization remains specific to each existing endpoint. Shared synchronization
eligibility is implemented in CQ-022; later Incognito protections remain
subsequent roadmap work.

## Preserved contracts

- The demo shortcut returns synthetic tracker results without authentication,
  profile lookup, dispatch or persistence. Real requests require the existing
  admin check before resolving the profile; missing profile names fall back to
  `admin`. HTTP field validation, error responses and route metadata are unchanged.
- Manual start remains 1% progress and updates playback before dispatch; watched
  submission remains 100%, clears playback, uses the owned UTC timestamp and
  records watch statistics. Existing action normalization and watched fallback
  remain intact. Explicit fields retain precedence over nested media metadata,
  including explicit zero-valued season/year fields and selected tracker lists.
- Primary operations retain their requested tracker selection. The optional
  manual partner pass uses the partner's Trakt client when Trakt is selected or
  the selection is omitted. The primary pass owns all other tracker clients.
  Partner results reflect confirmed Trakt delivery, and watched writes use the
  same timestamp for both profiles.
- `MultiTrackerManager`, `ActivityDeliveryManager` and `QueueManager` remain the
  delivery/recovery primitives. Partial outcomes retain successful destinations,
  tracker errors and activity identity. Internal `retry_payloads` are removed from
  the public result after preserving original Trakt payloads for recovery.
- Confirmed HTTP 429 history failures are pending for automatic retry. Uncertain
  history outcomes remain failed and require explicit duplicate-history approval
  before requeueing. Simkl recovery retains normalized media and the original
  watched timestamp; unsupported retry destinations retain existing behavior.
- History removal keeps its distinct operation and response, without adding
  watched statistics, history writes or notification/retry behavior. Notifications
  for start/watched submissions retain selected successful trackers and run through
  the owning lifecycle.
- Rating events use the existing normalized processor, keep activity linkage and
  safe `sync_ratings` retries for transient failures, and do not create history or
  playback-start writes.

## Verification

The new independent HTTP/domain tests exercise these contracts without constructing
`ProductionRuntime`. The same 32 cases also pass against captured pre-extraction
method bodies, including existing rating behavior. New expectations describe
preserved behavior rather than a replacement workflow.

Results and tested source hashes are recorded in
`docs/baselines/cq3-manual-2026-11-30/verification.json`.

| Check | Result |
| --- | --- |
| Python 3.12.3 complete suite, seed `20261130` | **691 passed, 2 intentional skips**, 222.71 seconds; all three browsers; external networking disabled |
| Python 3.14.10 non-browser suite, seed `0` | **600 passed**, 31.79 seconds, outside sandbox; source state metadata unchanged |
| Focused manual/rating/recovery/existing contracts | **80 passed** |
| New cases against pre-extraction behavior | **32 passed**, same expectations also pass after extraction |
| Assertions | All **3,727** preexisting assertions retained; **50** new assertions |
| Coverage | **79.23% overall / 91.95% normalizer**; unchanged 76% / 90% floors |
| Extracted component coverage | **99.37%** manual workflow; **100.00%** manual HTTP boundary |
| Scoped quality | Strict mypy: **15 files**; formatting: **31 files**; Ruff: **783 legacy / 0 new** |
| Build/documentation/secret checks | Markdown, actionlint, shell syntax and dashboard bundle pass; changed-file Gitleaks finds zero leaks |

The two skips intentionally delegate mobile emulation to Chromium; Firefox and
WebKit run their other browser cases. The existing Starlette TestClient/httpx
deprecation warning remains. Python 3.14 ran outside the sandbox because of the
previous CQ-014 stall; this task's complete local run passed without a retry.

The complete default-app and two-independent-app OpenAPI schemas match CQ0:
163 method/path operations, 140 paths and 43 schemas. API/README counts remain
accurate. The manual API description now distinguishes start/watched behavior and
activity-ID availability. Architecture manifests and scoped quality commands include the new
components/tests. No environment variable, runtime dependency, persistence format,
SQL pragma, authorization rule or endpoint was added. Configuration documentation
and `.env.example` need no changes. Dashboard templates and demo-generation sources
were unchanged; the generated bundle remains current.

GitHub Python matrix execution remains pending; Python 3.10, 3.11 and 3.13 have
not been run locally. Prior CQ2 individual-process and two-shuffle results remain
historical. CQ-015 does not complete CQ3 or the Incognito readiness review.

## Timed Manual Playback Lifecycle (v4.4.3 Recovery Fix)

### Phase 0 Historical Investigation

Code history confirms that **automatic timer-based completion for manual starts never
existed** in Omniscrobble (`v2.0.0` `3fbd2fa` through `v4.4.3` `34d5988`):

| Revision | Milestone | Manual `action="start"` behavior |
| --- | --- | --- |
| `1c558325` | `v2.2.0` | Introduced `action="start"` at `progress=1.0` with no timer, stop, or history write. |
| `93dc48e0` | `v3.0.0` | Added `scrobble_heartbeat_worker_loop` (60s tick, 600s keep-alive, `scrobble_start` capped at 99%). |
| `6b6c964d31` | PR #97 | Added `CompletionPolicy` and offsetless webhook `recover_progress()`. |
| `99c825e916` | PR #107 | Changed Simkl starts to `/scrobble/start?min_progress=100`, stopped synthetic Simkl heartbeats, restricted `recover_progress()` to `observed_offset_ms`, persisted `playback_sessions.json`. |
| `9140e27ce7` | PR #108 | Added `measured_progress`, `expire_stale_sessions`, Plex `/status/sessions` polling, Trakt `scrobble_stop` 1-100% guard. |
| `34d5988b31` | `v4.4.3` | Identical to `e98b1931`, `3b17b93f`, `46aa2b61`, `5b8c5f65`, and `6a9baba6` for manual starts. |

The stuck 1% incident occurred because `core.js` omitted `duration_ms` (`TraktClient.search_media`
omitted `extended=full`), `manual_scrobble.py` started at `1.0%` using default `server_type="plex"`,
`estimate_position()` returned `None` without runtime, and the heartbeat loop refreshed Trakt
`POST /scrobble/start` at `1.0%` until the 6-hour stale timeout silently expired the session.

### Lifecycle Design and Guardrails

- **Explicit modes:** Legacy API calls without `manual_mode` remain `start_only`. The dashboard
  modal defaults to `timed` (with clear auto-completion copy) and offers `start_only` or immediate
  **Mark Watched**.
- **Authoritative runtime enrichment:** `app/services/manual_runtime.py` validates explicit
  `duration_ms` vs `duration_minutes` (never confusing units) and resolves missing runtime from
  Trakt catalog details, external ID lookup, or TMDb with canonical identity checks and a bounded
  TTL cache. Show and episode IDs are enriched separately so episode IDs never leak into `show.ids`.
  Viewing eligibility (`live_viewing`, including Incognito and minimum duration) is rechecked after
  async runtime enrichment before creating session state or logging Activity. Missing, invalid, or
  mismatched runtime returns `status: "runtime_required"` without creating a session or calling
  trackers.
- **Server-owned timer & schema v3:** Timed sessions persist in `data/playback_sessions.json`
  (version 3) with `server_type="dashboard"`, unique `PlaySessionId`, immutable `_generation`,
  active elapsed time, pause intervals, UTC anchors, and selected targets. Live intervals use
  monotonic time when available; restarts checkpoint pre-restart elapsed time, apply a bounded
  30-minute overdue catch-up (`restart_catchup_bounded`), and hold stale overdue sessions or clock
  regressions in `confirmation_required`. Restart-interrupted completion claims restore as
  `uncertain` (`completion_interrupted_restart`) instead of stuck `completing` so they never retry
  automatically and can be dismissed safely via Cancel or explicitly retried via Finish Now
  (`confirm_stale: true`). Legacy v1/v2 `Web Dashboard` sessions load as `legacy_stuck` and are
  never auto-completed.
- **Pause, resume, cancel, finish & overlap:** Admin/CSRF routes
  `/api/scrobble/manual/{pause,resume,cancel,finish}` control active generations idempotently.
  Cancelling below 80% stops Trakt safely; cancelling at or above 80% pauses Trakt instead of
  calling `scrobble_stop` (avoiding accidental auto-watch). Simkl cancel passes `min_progress=100`.
  Cancelling while live completion is in flight returns `completion_in_flight`. Cancelling an
  interrupted `uncertain` session dismisses it locally without calling trackers. Native
  Plex/Jellyfin/Emby/Tautulli playback for the same owner and canonical item holds overlapping
  manual sessions as `superseded_by_native`. Automatic completion revalidates playback state and
  current threshold at claim time (including after async awaits and restart catch-up). All active
  sessions expose per-session controls in the dashboard active playback card.
- **Confirmation, privacy, Co-Watch & diagnostics:** Lifecycle completions pass
  `require_item_confirmation=True` and require positive Trakt/Simkl item confirmation (never
  reporting `delivered` or sending watched notifications on Trakt 204 or empty Simkl 2xx bodies);
  unconfirmed 2xx responses record `uncertain` with `retry_disposition: "manual_only"` and are not
  blindly queued. Rate limits (`429`) queue automatically; `5xx`/timeouts quarantine for manual
  confirmation. Live movie Co-Watch overrides (`/api/cowatch/session-override`) persist and apply
  at manual completion time. Privacy rules (`live_viewing` and `saved_viewing`) are re-evaluated on
  start (before and after enrichment), resume, and due completion. `manual_playback` diagnostics
  export counts (including `uncertain`) and opaque correlation IDs with zero titles, IDs, or
  usernames and respect Incognito windows.

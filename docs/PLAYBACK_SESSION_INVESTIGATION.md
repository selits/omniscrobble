# Playback Session Integrity Investigation

## Playback recovery plan audit, 2026-12-15

Phase 0 audit compared the playback recovery plan against `origin/main` at
`69aad70` (PR #115, `fix: harden playback recovery and delivery diagnostics`),
which already advanced past the plan's `a9c1616` (PR #114) baseline.

### Overlap already landed in PR #115 (`69aad70`)

- `runtime.git_sha` in redacted diagnostic bundles (`OMNISCROBBLE_GIT_SHA`).
- `PlexApiClient.playback_parse_rejections` aggregate row-rejection counters
  (`missing_account_id`, `missing_player_id`, `missing_rating_key`,
  `unsupported_media_type`).
- Trakt HTTP 420 `collection_limit_reached` classification as a permanent
  rejection with non-retryable failure alerting and `SYNC_COLLECTION` queue
  hold.
- Partial Trakt ratings snapshot isolation in reverse sync (retaining history
  findings while suppressing rating actions and surfacing aggregate warnings).
- Redacted `delivery_summary` outcomes in diagnostic exports and safe operation
  labels on HTTP 4xx/5xx client logs.
- Partner Simkl token health evaluation and refresh locking.

### Confirmed code-level root causes at `69aad70`

1. `PlaybackManager.apply_plex_poll()` required exact case-sensitive raw-string
   equality across `server_id`, `account_id`, `player_id`, and `rating_key`.
   `parse_plex_session()` dropped `/status/sessions` rows lacking `Session.id`
   even when `sessionKey` was present, and had no verified `owner_account_alias`
   path when webhook `Account.id` and `/status/sessions` `User.id` differ on
   the same verified server, player, item, and `User.title`.
2. `plex_playback_poll` surfaced only an opaque `no_exact_match` outcome count
   without `session_count`, `candidate_count`, match strategies, or sanitized
   field-mismatch diagnostics.
3. Unknown Plex playback progress (`view_offset_ms is None`) was coerced to
   numeric `0.0` when passed to `CompletionPolicy.decide()` and logged on
   deferred `media.scrobble` as `progress 0.0%` instead of `progress unavailable`.
4. Offsetless `media.play`/`media.resume` triggered a single immediate targeted
   `/status/sessions` read and otherwise waited for the 60-second heartbeat
   worker; offsetless `media.pause` did not trigger a targeted read.

### Unverified production symptoms separated from code findings

- The exact raw Plex Fire TV webhook and `/status/sessions` identifier values
  from the December 15 `Only Murders in the Building` S06E03 viewing are not
  available locally.
- The exact writer and payload path behind the observed Simkl watched history
  during that incident remain unverified.
- The destination of the repeated 6-second HTTP 400 responses in production logs
  remains unverified (OAuth device-code polling is one candidate hypothesis, not
  confirmed).

### Work Group 1 & 2 implementation summary (Phases 0–5), 2026-12-15

- **Phase 1 (Identity & match diagnostics):** Normalized Plex server/player
  UUIDs, `/library/metadata/` rating keys, and account IDs; added `sessionKey`
  fallback when `Session.id` is absent and verified `owner_account_alias`
  matching; added sanitized `candidate_count`, `session_count`, `strategies`,
  and `mismatch_reasons` to `plex_playback_poll`.
- **Phase 2 (Authoritative progress & adaptive recovery):** Separated `unknown`
  progress from measured `0%` in `CompletionPolicy`, `PlaybackManager`, and
  deferred `media.scrobble` logs; preserved deferred starts across duplicate
  offsetless plays; enabled targeted polls on offsetless `media.pause` and
  bounded 5-second adaptive retries (`MAX_PLEX_AWAITING_FAST_RETRIES = 6`) in
  the heartbeat loop.
- **Phase 3 (Trakt scrobble lifecycle):** Reset the active viewing generation's
  heartbeat cadence when a deferred Trakt start succeeds without affecting
  replaced or ended sessions.
- **Phase 4 (Completion & restart-safe recovery):** Added owner-scoped
  `/library/metadata/{ratingKey}` lookup in terminal Plex resolution for real
  `viewOffset` recovery or fresh same-generation `viewCount >= 1` +
  `lastViewedAt` corroboration (never fabricating 100% progress, using direct
  `sync_history`, and refusing thresholds above 90%); persisted pending Plex
  terminal checks across restarts via `resume_pending_plex_terminals()`.
- **Phase 5 (Tracker consistency):** Unified `CompletionPolicy.decide()` with
  `corroborated_plex_watched` across `MediaEventProcessor`,
  `MultiTrackerManager`, Simkl/anime runtime dispatches, and `QueueManager`
  replay, preserving independent Trakt/Simkl recovery and Incognito checks.

### Work Group 3 & 4 implementation summary (Phases 6–9), 2026-12-15

- **Phase 6 (Co-Watch & OAuth resilience):** Added permanent OAuth rejection
  tracking (`HTTP 400`/`401` such as `invalid_grant`) in `TraktClient` and
  `SimklClient` so rejected refresh tokens bound retries to a single attempt
  per credential until reauthorization, emit sanitized logs (`operation=oauth_token_refresh`
  / `operation=oauth_device_poll`) without raw provider response text, and expose
  normalized `auth_state` (`unlinked`, `authenticated`, `refreshable`, `expired`,
  `reauth_required`) and `reauth_required` across `TokenHealthMonitor`,
  `UserClientManager`, `RecoveryDiagnostics`, `QueueManager`, and partner
  refresh loops. Queued household Trakt and Simkl deliveries hold safely
  without dropping or hammering upstream while reauthorization is pending, and
  recover without duplicates once reauthorized.
- **Phase 7 (Reconciliation & collection isolation):** Added a bounded 1-hour
  cooldown on Trakt HTTP 420 `collection_limit_reached` in `TraktClient.sync_collection()`
  while leaving playback, scrobbling, and watched-history writes isolated.
  Verified partial Trakt ratings snapshot handling retains unrelated watched
  history and surfaces aggregate warnings.
- **Phase 8 (Diagnostics & Dashboard UI clarity):** Added `deferred` outcome
  visibility across backend delivery summaries and dashboard SSR/CSR views,
  surfacing `"Playback detected · awaiting Plex progress measurement"` and
  `"Completion deferred · waiting for Plex verification"` in `#stream-delivery-status`,
  `⏳ Deferred` activity badges, and `Reauth Required` / `Reauthorize →` states
  in Co-Watch account and partner cards. Synced `app/static/dashboard.js` and
  `docs/index.html`.
- **Phase 9 (Complete regression matrix):** Added remaining scenarios (`T18`,
  `T19`, `T22`, `T24`, `T25`, `T26`, `T27`, `T30`, and Phase 8 UI checks) in
  `tests/test_playback_recovery_plan.py`. The Section 4 live Fire TV production
  acceptance smoke checklist remains open pending deployment to a target instance.

### Playback Recovery Plan regression coverage (`T01`–`T35`)

| Scenario | Test Coverage in `tests/test_playback_recovery_plan.py` |
| --- | --- |
| T01–T05 | `test_t01_normal_firetv_playback_matches_session_and_releases_deferred_start`, `test_t02_missing_webhook_offset_preserves_unknown_progress_without_zero_coercion`, `test_t03_delayed_plex_session_recovers_via_bounded_fast_polling`, `test_t04_identifier_format_differences_and_session_key_fallback_match`, `test_t05_ambiguous_sessions_never_guess_or_pick_arbitrarily` |
| T06–T10 | `test_t06_episode_transition_clears_previous_progress`, `test_t07_pause_and_resume_lifecycle_with_offsetless_pause_poll`, `test_t08_t09_seek_backward_updates_and_seek_forward_respects_threshold`, `test_t10_t23_disappearing_session_recovers_via_owner_metadata_without_fabricating_progress`, `test_t10_corroborated_plex_watched_triggers_direct_history_not_scrobble_stop_or_high_threshold` |
| T11–T17 | `test_t11_t12_abandoned_below_threshold_stays_unwatched`, `test_t13_t14_threshold_exceeded_delivers_completion`, `test_t15_t32_duplicate_completion_delivers_once`, `test_t16_t17_trakt_and_simkl_outcomes_remain_independent` |
| T18–T23 | `test_t18_partner_token_expired_reauth_required_does_not_affect_primary`, `test_t19_partner_reauthorized_recovers_queued_delivery_without_duplicates`, `test_t20_t21_multi_user_and_multi_device_isolation_preserved`, `test_t22_restart_mid_playback_recovers_active_session_safely`, `test_t10_t23_disappearing_session_recovers_via_owner_metadata_without_fabricating_progress` |
| T24–T30 | `test_t24_collection_limit_is_bounded_and_isolated_from_playback`, `test_t25_invalid_ratings_snapshot_handled_safely_in_reconciliation`, `test_t26_oversized_webhook_rejected_with_413`, `test_t27_valid_multipart_webhook_processed`, `test_t28_t29_incognito_live_and_queued_protection_preserved`, `test_t30_repeated_http_400_classified_sanitized_and_bounded` |
| T31–T35 | `test_t31_deferred_plex_completion_survives_restart_and_completes_or_drops_on_incognito`, `test_t15_t32_duplicate_completion_delivers_once`, `test_t33_measured_zero_is_distinct_from_unknown`, `test_t34_out_of_order_late_pause_rejected_without_reviving_ended_session`, `test_t35_diagnostic_export_surfaces_match_diagnostics_without_secrets` |

## Trakt ratings snapshot identity, 2026-12-15

Reverse sync previously rejected the entire Trakt ratings snapshot when any
single rating row had an invalid media type, unusable media identity, or invalid
rating. That prevented otherwise independent watched-history discrepancies from
being reviewed. Trakt now offers a reconciliation-specific reader that returns
valid rows and an aggregate rejected-row count only after the full paginated
snapshot has been retrieved. If any rating row is rejected, reverse sync retains
history findings, suppresses all rating discrepancies for that scan, and exposes
the aggregate warning in reconciliation status. Other consumers keep strict
snapshot validation. Pagination, transport, and watched-history failures still
abort the scan and invalidate cached actions.

Synthetic coverage confirms that malformed rating rows do not erase an unrelated
watched-history action or authorize a potentially incorrect rating write. The
production Trakt record and the origin of its invalid identity remain unknown.

## Fire TV `no_exact_match` follow-up, 2026-12-15

The production observation `{"state":"awaiting_measurement","outcomes":{"no_exact_match":1}}`
cannot identify a root cause. `PlexApiClient.get_playback_sessions()` filters each
`/status/sessions` row through `parse_plex_session()` before returning observations.
That parser silently rejects rows missing Plex user ID, player machine identifier,
or rating key, as well as rows whose media type is not `movie` or `episode`.
`PlaybackManager.apply_plex_poll()` increments `no_exact_match` when no returned
observation matches a candidate's account ID, player ID, rating key, and media type.
It also increments it when the successful poll returns no rows. Therefore the
current aggregate combines an empty session response, parser rejection, and a
mismatch in any join field. It deliberately contains no raw identifiers.

The candidate additionally requires a configured Plex server instance, account,
player and rating key, an allowed Plex username, a recent slot, and visibility
eligibility. Missing identity is reported separately only when the slot is native
Plex and otherwise eligible. Server mismatch, ambiguity, absent session ID/state,
session ID change, policy denial and missing measurement have separate counters.

The Fire TV cause remains unverified because the production session rows and
deployed runtime could not be inspected. Do not relax account/player/item matching
or add title matching based on this aggregate. A useful next production capture
must correlate one webhook and one `/status/sessions` response at the same time,
recording only whether each required field is present or matches rather than its
private value. This will distinguish filtering from a genuine join mismatch without
putting Plex identifiers in logs or support exports.

The targeted playback and diagnostics tests passed on the current local branch:
163 passed. The Plex session parser now counts rejected rows by missing account ID,
player ID, rating key, or unsupported media type. These aggregate counts join the
existing poll outcomes without exposing field values. An empty successful response
continues to report only `no_exact_match`; a non-empty response rejected for a
missing player now also reports `row_missing_player_id`. Tests cover all four parse
reasons and confirm that identifiers are absent from the support export. Existing
fixtures also verify missing candidate identity, exact measurement, server
mismatch, duplicate ambiguity, and missing session ID/state. They do not reproduce
the production Fire TV field values.

## Collection retry behavior, 2026-12-15

Automatic collection ingestion already checks `SYNC_COLLECTION` for `library.new`,
Sonarr, and Radarr. Before this follow-up, the offline queue worker could still
send a previously enqueued `sync_collection` operation after collection was
disabled. Queue processing now leaves those rows pending while the setting is
false. Both the background queue worker and the administrator-triggered queue
drain pass the current setting. Re-enabling collection resumes normal queue
processing without deleting or rewriting queued data. A regression test verifies
that a held collection row remains pending, makes no Trakt request, then completes
after the setting is re-enabled.

Trakt's HTTP 420 `collection_limit_reached` response is now classified as a
permanent collection rejection. It is returned without provider response text,
is not placed on the retry queue, updates collection outcomes as failed, and
produces a failure alert with guidance to disable collection adds or retry after
Trakt permits them. Direct library ingestion and Sonarr/Radarr responses report
failure and do not send the success-style collection notification. Tests confirm
these behaviors. There is no automatic collection retry after this provider
limit rejection.

## Retained tracker delivery summary, 2026-12-15

The redacted diagnostic bundle now aggregates recorded delivery badges from the
latest visible retained activity events by tracker, primary versus household
scope, and outcome. It applies the Incognito visibility projection before
counting and excludes media details, account/profile names, response text, and
provider payloads. Up to 50 recent outcome records include the opaque operation
correlation ID, allowlisted operation, category, HTTP status, and the normalizer's
retryability classification plus the shared policy's retry disposition. Retry
disposition distinguishes automatic retry from history confirmation when that
operation and response are known, but is not itself permission to enqueue. The
bundle does not include free-text reasons or attribute household outcomes to
named partners, to avoid exposing media or profile identity.

Generic HTTP failures are now logged with fixed integration operation labels
and response status codes. Trakt POST labels cover playback, history, ratings,
collection, and watchlist writes; GET requests use safe account, search, library,
or generic read labels. Simkl delivery observations include rating and history
removal writes as well as playback/history adds. The changed error logs omit
provider URLs and response bodies. An HTTP 400 can now be attributed to a
tracker and broad operation class, but the original production 400 destination
is still unknown because no live diagnostic capture is available.

## 4.0.1 follow-up, Phase 0

Phase 0 started from `60dbe531dffebd2da35c8c1ebf3f51351383c13a`, the PR #108
merge commit and current `origin/main` at branch creation. The source reports
4.0.0. The production checkout or image digest, configuration source, and live
schema versions still need to be verified on the deployment host.

The synthetic `test_phase_zero_consecutive_episode_progress_provenance` fixture
uses a fake clock and different durations for successive episodes on one player.
It reproduced these observations on the baseline.

| Input | First observable result |
| --- | --- |
| Missing opening offset, valid duration | The parser retains an absent offset and sets compatibility progress to zero. The active projection displays zero and can estimate from that anchor. |
| Valid episode pause measurements | The same playback generation advances to 13.4%, 18.6% and 86.7% from its own offsets. |
| Next episode 12 seconds later with missing or explicit-zero offset | The new generation gets its own duration and offset. The old poll candidate is invalidated and the previous completion flag is cleared. |
| Next episode with 2,177,280 ms already present in the synthetic webhook | Progress is 75.6% at parse time and the active projection estimates 76.4% after 23 seconds. An estimate above 80% cannot be recovered as a terminal measurement. A later 35.0% pause, resume and 88.9% pause retain the new generation. |

The synthetic high offset enters at the webhook boundary. The origin of the
production offset and the event that first corrected it remain open. Existing
mocked transport coverage also exercises recovery from missing or zero offsets
when a correctly identified Plex observation is available.

The missing-anchor case also reproduced on the Trakt keep-alive path. The worker
interpolated from zero and sent that estimate after the keep-alive interval.
Native Plex sessions now require a valid observed offset and duration before
interpolating. The keep-alive skips unavailable progress. Both dashboard renders
show `Progress unavailable` and omit threshold remaining and ETA until a
measurement arrives. The API carries the availability flag alongside its numeric
compatibility field. Manual starts keep their explicit progress.

The live webhook also sent compatibility progress as a real-time tracker
update when Plex supplied no valid offset or duration. A failing ASGI
fixture reproduced the send through both the default and automation routes.
Those routes now retain the local transition and skip the corresponding
Trakt and Simkl playback requests when position is unavailable. The tests
cover missing offset, missing duration, and explicit zero for play, resume,
pause, and stop. A valid zero still reaches providers that accept it for
that action.

The recently ended card also rendered a hard-coded 100% for early stops.
The dashboard now shows the available stop position and labels the state
`Playback Ended`. If Plex reports no valid position, the stop snapshot can
use a fresh same-item measurement. An expired or missing measurement leaves
the card at `Progress unavailable`. This applies to the initial dashboard
render and later polls.

The active card previously used one format for measured and estimated
progress. A fake-clock regression now exercises a displayed estimate
crossing the configured threshold, an expired measurement, and a verified
backward correction. The dashboard labels estimated and stale values,
displays an estimated threshold crossing as such, and waits for a fresh
measurement before showing remaining time again. The threshold forecast
applies only while playback is active and the underlying measurement is
fresh.

The Plex artwork path takes absolute `thumb` and `art` URLs directly from
webhook metadata. URLs with embedded credentials or sensitive query keys such
as `X-Plex-Token` are now rejected; an IMDb artwork URL is used when available.
When no usable URL exists or an image request fails, the card displays its
existing neutral placeholder. Parser and Chromium tests cover both cases. The
Yellowjackets screenshot does not reveal whether its missing artwork came from
absent metadata or a failed image request, so that production cause remains
unknown.

An offsetless Plex terminal event could recompute a cached 66.7% position as
90% by supplying a shorter runtime. The test reproduced a watched-history
send. Plex now discards a cached position when an offsetless event reports a
different runtime, while retaining the same viewing generation. This also
prevents a second terminal event from reusing the earlier position while a
lookup is pending. A separate test confirms that an exact Plex lookup can
complete with a fresh offset and its corresponding runtime.

The final `scripts/test_local.sh` run passed 1,707 unit and integration tests
and 97 browser tests. WebKit skipped 49 cases because host dependencies were
unavailable, and one mobile case runs only in Chromium.
The Simkl queue recovery test uses a controlled clock to verify lease expiry
from the claim when the reservation was created earlier.
Both CI Ruff format checks, the Ruff quality gate, mypy, JavaScript lint,
Markdown lint, and the dashboard bundle check passed. A regenerated static
demo matched the repository after normalizing sample dates and timestamps.
Gitleaks found no leaks in Git history or the working diff. The local quality
gate runs unit coverage and Playwright separately to match CI after the
combined shuffled run stalled during asyncio teardown. Unit coverage was
86.77% overall and 96.95% for the result normalizer.

The support bundle now includes `plex_playback_poll`, a read-only snapshot
of the latest Plex progress refresh, including whether it was periodic or
targeted and its elapsed time. It distinguishes a disabled or unconfigured
connection, an idle cycle, visible playback missing identity, a failed API
read, a read with no current match or measurement, and a measured or partially
measured cycle. Separate UTC timestamps show the last attempted read,
successful read and accepted measurement. The worker records its failure
count and scheduled retry delay. Tests exercise an exact match at measured
zero, missing identity, HTTP 401, a malformed response, an empty response,
recovery after HTTP 503, and Incognito suppression of the snapshot.

Aggregate outcomes retain server mismatch, no exact match, ambiguous match,
missing state or session ID, changed session ID, policy denial, and missing
measurement.
These counts come from visible candidates. Raw response rows, identifiers
and provider payloads are excluded. A no-match reason can still mean an absent
row, parser rejection, or a mismatch in one of the join fields.

Simkl documents `id_err` as failed item recognition and documents
`min_progress` for both start and stop. Playback and direct history are separate
requests. The client puts parsed IDs under `show.ids` and season/episode numbers
under `episode` for TV playback. The exact production request and catalog match
are unverified. The successful personal history was reported by the user, and
the writer, timestamps and duplicate counts remain unknown.
[Simkl scrobbling guide](https://api.simkl.org/guides/scrobble)

A mocked Simkl stop returning HTTP 404 `id_err` demonstrated an observation
gap. The queue removed the terminal reservation and the support export had
no separate result for that request. The live bundle now retains up to 24
redacted primary-account HTTP outcomes in memory. The test verifies that a
rejected native stop and a separately invoked history call remain visible
as distinct observations after queue cleanup. The reported production history
still has unknown attribution.

Identical Simkl start or pause requests rejected with `id_err` are held for
up to five minutes within the same Plex viewing and Simkl connection. The
bounded in-memory cache keeps only fingerprints and rejection times. Changed
requests, new viewings, and watched-history operations remain independent.
Rejections are scoped to the credentials that received the provider response,
including responses after a token refresh.

The maintainer confirmed that the available production evidence is final.
The read-only SSH check could not authenticate. The deployed revision,
Plex server and player field values, initial player position, first corrective
observation, and exact Simkl request and provider history details remain
unverified. The Phase 0 exit gate for production causes remains unmet. Use
synthetic fixtures to verify independently demonstrable behavior.

## Prior investigation

Investigation baseline is `1018578` on `origin/main`. PR #97 added shared
threshold enforcement. PR #107 added measured-offset recovery, duplicate
transition suppression, persisted sessions and completion claims, guarded
delivery, and webhook and queue diagnostics. See the
[threshold validation and writer attribution audit](SCROBBLE_THRESHOLD_VALIDATION.md).

## Existing flow

```mermaid
flowchart TD
    P["Plex webhook"] --> I["Ingestion: listener, secret, user and library filters"]
    I --> N["Plex parser: offset, duration, identity"]
    N --> E["MediaEventProcessor: recover missing evidence, apply eligibility and routing"]
    E <--> S["PlaybackManager: source slots, measured offset, display estimate, completion claim"]
    S <--> D["Private playback state file"]
    E --> C["CompletionPolicy: effective movie or episode threshold"]
    C --> T["Primary Trakt and routed or background tracker delivery"]
    T --> Q["Queue: classify failures, recheck eligibility and threshold"]
    W["Worker wakes every 60 seconds"] --> S
    S --> H["Eligible playing slot due after 600 seconds"]
    H --> K["Estimated Trakt start keep-alive"]
    H --> R["Update display progress and heartbeat time"]
    R --> S
    A["Plex API client"] --> B["Library reads and reconciliation"]
    B --> Y["Directional history reconciliation and echo suppression"]
```

## Findings

| Plan items | Repository finding | Production evidence still needed |
| --- | --- | --- |
| PSI-01, PSI-04 | The 60-second wakeup checks known sessions for a 600-second Trakt keep-alive. The worker makes zero Plex session requests. It reads the shared manager and writes the estimate and heartbeat time. It leaves measured offset and session update time at the webhook values. A recorded heartbeat can occur without a successful outbound request. | Worker cycle, provider request outcome, and measured progress freshness are separate signals. The incident summary does not establish whether the worker ran or whether Plex would have exposed a matching session. |
| PSI-02 | A missing offset on scrobble or stop can recover the last measured offset from a matching slot within the six-hour session lifetime. There is no separate measurement freshness check or terminal Plex lookup. The replay returns 46.4% after 41 minutes even with a display estimate above 90%. The same branch can reuse old above-threshold evidence. | Confirm what terminal payloads carried and whether current Plex progress was available on the affected server. |
| PSI-03 | Missing Plex offsets survive parsing as `None` but the numeric progress field is 0.0. Active updates can preserve prior measured evidence on a matched slot. Missing evidence after a slot closes or fails to match can produce zero-valued telemetry or requests. Explicit zero replaces the measured offset, negative offsets can calculate as zero, and values beyond duration can clamp to 100%. | Capture offset presence, validation and identity match separately from calculated progress. A logged 0% cannot establish whether Plex sent zero, omitted the field, or supplied unusable metadata. |
| PSI-05, PSI-07 | A late pause can recreate a stopped slot. Standard Plex webhook identity has no native playback session ID. The manager keys by server, account and player, matches media separately, and lacks general event ordering and explicit viewing generations. Existing completion claims and in-flight reservations guard several duplicate-delivery paths. | Establish event provenance and timing to distinguish retransmission, delay, seek and a new viewing. Prove restart and partial-delivery behavior per destination before strengthening idempotency claims. |
| PSI-06 | Trakt's client guards pause below 1%. Stop forwards any serialized value, including zero. The default below-threshold stop path and adapter or queue paths can reach that client. The replay captures the zero payload with a simulated 422 response. Current policy already withholds a below-threshold Trakt stop if the rounded wire progress may reach its native watched boundary. | Account-level provider validation remains open. A 422 in the incident summary alone does not identify the actual outbound value or its source event. |
| PSI-08 | Startup and periodic reverse sync log scan and execution intent and discard the reconciliation return value. The manager returns counts and updates progress on completion. Startup explicitly selects Trakt-to-server while other reconciliation callers can select the reverse direction. | The seven-item run cannot be classified as successful, failed or incomplete from the supplied summary. Correlate a future run's direction, initial count, outcomes and duration. |
| PSI-09, PSI-10 | Existing diagnostic traces and delivery records provide threshold and outcome information. The replay also emits routine HTTP info logs. The pipeline lacks a shared progress source and measurement age across events, and Trakt and background delivery results follow separate paths. | Capture logical operation, opaque playback ID, age, result and reason with existing redaction. Attribute the earlier primary-only episode history write using provider and reconciliation evidence. |

## Affected modules

| Module | Relevant functions or responsibilities |
| --- | --- |
| `app/routes/ingestion.py` | `_server_webhook` checks listener configuration and authentication, parses the payload, applies viewing admission and captures decision trace. |
| `app/plex_parser.py`, `app/media_identity.py` | `parse_plex_webhook`, `playback_source`, and `PlaybackSource.key` normalize progress and identify a provider-scoped slot. Plex rating key and external IDs help confirm an item match. |
| `app/services/playback_manager.py` | `update_playback` creates or replaces a slot. `recover_progress` reads cached measures. `suppress_duplicate_transition`, `observe_deferred_completion`, and `mark_scrobbled` can write measured evidence. `stop_playback` removes a matched slot and records a recently finished snapshot. `record_heartbeat` updates the estimate. `claim_completion` and `clear_completion_claim` manage completion reservations. `_load_state` and `_save_state` restore and persist sessions and claims. |
| `app/runtime.py`, `app/lifecycle.py`, `app/clients/plex_api_client.py` | `scrobble_heartbeat_worker_loop` estimates progress for existing slots. Lifecycle supervises the task. The Plex client handles library and reconciliation requests and has no live session discovery method at this baseline. |
| `app/services/media_events.py`, `app/services/completion_policy.py`, `app/services/eligibility.py` | `process_media_event` and the automation routing path evaluate `CompletionPolicy.decide` before watched delivery. Scrobble, qualifying stop and qualifying pause can complete a viewing. Active viewing admission and write eligibility enforce existing filters and Incognito. |
| `app/services/multi_tracker.py`, `app/services/tracker_adapters.py`, `app/clients/{trakt,simkl}_client.py` | Routed or background playback and history dispatch includes provider-native stop and direct history. Provider capability and routing checks remain relevant to each destination. |
| `app/services/queue_manager.py` | `process_queue` can replay a completion or playback operation. Existing replay protection classifies uncertain writes and checks saved live completion evidence against current policy. |
| `app/services/reverse_sync_manager.py`, `app/services/cloud_sync_manager.py`, `app/services/cross_tracker_sync.py` | Startup reconciliation and live mirroring can write to media servers. Bidirectional server reconciliation and cross-tracker imports can write primary history using existing watched records. Explicit manual history operations and imports use their own intended evidence and policy. |

## Provider contracts

- Plex documents the scrobble event and the server, account and player
  identifiers in the webhook payload. The event name supplies no exact position
  or proof that a separately configured threshold was met.
  [Plex webhook reference](https://support.plex.tv/articles/115002267687-webhooks/)
- Trakt's published legacy reference documents a 422 below 1% on stop, resume
  position storage below the watched boundary, and a watched-history side effect
  around 80%. The exact native boundary and current behavior need an account
  test. The current guard conservatively treats rounded wire values at or above
  80% as potentially completing.
  [Trakt scrobble reference](https://trakt.docs.apiary.io/reference/sync#scrobble)
- Simkl documents a default 80% watched boundary on stop and describes paused
  playback and direct history as separate operations. Validate the deployed
  behavior for pause and the existing `min_progress=100` incomplete-stop
  override before relying on either for all accounts.
  [Simkl scrobble reference](https://simkl.docs.apiary.io/reference/redirect#scrobble)

## Phase 0 reproduction and coverage

`tests/test_playback_sessions.py` initially added three characterization cases through the
ASGI Plex webhook and real playback manager. One replays the 0%, 4%, 5.2%,
18.1%, and 46.4% sequence and advances a fake clock by 41 minutes. Two cover
zero on the wire from an unmatched missing-offset stop and from an explicit reset
after 46.4%, then replay a delayed offsetless pause. Identifiers, title and runtime
are synthetic. Trakt responses are mocked. The original baseline assertions
captured the failure behavior before the session state and Trakt stop changes
described below.

The existing targeted suite covers thresholds, basic session matching and
recovery, repeat-event suppression, tracker gating, and reconciliation.
Remaining gaps include live observation matching, freshness independent of
slot lifetime, terminal lookup and expiry, ordering across generations,
and durable per-destination completion across restarts.

- Original full suite at `1018578` with Python 3.14.10: 1,612 passed, 45 skipped.
- Full suite with the three new characterization cases: 1,615 passed, 45 skipped.
- Targeted playback, completion, queue, Simkl and reconciliation suite: 196 passed.
- In each full run, 44 WebKit cases skipped because host dependencies were
  unavailable. One case skipped because mobile emulation runs in Chromium.

## Session state and progress validation

- The existing playback manager persists a private viewing generation and
  the source and receipt time of measured offsets. Known Plex sessions remain
  scoped to server, account and player and are matched to an item independently.
  Pausing or resuming the same item preserves the generation. A viewing started
  after stop gets a fresh generation and no previous offset. Legacy snapshots
  preserve their offsets for display and receive a generation on restore.
- The Plex parser retains explicit zero and discards malformed, negative or
  out-of-range offsets. A live terminal event missing its offset can use a
  matching measured offset up to 120 seconds old. Recovered offsets and
  estimated heartbeat updates preserve the original observation time.
  Old snapshots without a recorded measurement time cannot authorize Plex
  webhook completion. The existing response shape still represents unresolved
  numeric progress as 0.0.
- Trakt stop validation now checks the outgoing value against 1% through 100%
  in the client, including calls from queue replay. This guard landed early
  because withholding stale evidence can leave a stop without valid progress.
  The replay now verifies no Trakt stop request leaves the app at zero.
- Tests cover source isolation, private generations, restart compatibility,
  the 120-second boundary, valid current offsets, and invalid offsets. The
  41-minute replay now checks that old measurement and heartbeat interpolation
  both fail to establish completion. The full suite passed with 1,625 passing
  cases and the same 45 browser skips as Phase 0. Ruff, mypy and Markdown lint
  passed.
- Plex session discovery and terminal refresh are still pending. For standard
  Plex webhooks, concurrent viewings without a distinguishable player or native
  session identity remain ambiguous. The closure guard below addresses the
  reproduced delayed pause case. Production provider and reconciliation
  validation remains open.

## Plex heartbeat polling

- The existing 60-second worker reads `/status/sessions` when the Plex listener
  is enabled, a Plex connection is configured, and an eligible webhook slot
  has stable identity. It verifies the server via `/identity`, caches successful
  identity verification for that connection, and limits a poll to five seconds.
  Periodic and targeted reads share a retry deadline. Consecutive failures
  back off from two minutes to five minutes. The existing Trakt keep-alive
  cadence remains independent.
  [Plex current sessions API](https://developer.plex.tv/pms/#tag/Status)
- An admitted Plex play or resume with missing or invalid measured progress
  schedules this same refresh in a tracked background task after event handling.
  It requires a current matching slot with no available cached measurement.
  Starts covered by the current snapshot share its read. A synthetic test
  replaced an item after the first read began and reproduced the lost refresh
  for the new item. A successful read now triggers a fresh snapshot when a
  start arrives that the first snapshot cannot cover. The test confirms the
  old result cannot update the new item and the follow-up records its measured
  offset. Candidate identity, eligibility and snapshot checks govern each read.
  The webhook response does not wait for this targeted refresh. This improves
  recovery timing but does not establish that the historical stuck-at-zero
  event had a matching Plex row.
- A measured poll can release one deferred real-time start for the same
  active transition. It retains the original eligible tracker selection and
  updates the original activity entry. A pause, replacement, or changed
  measured position cancels the unsent start. A current automation rule can
  withhold all original destinations or narrow them. Both checks run again
  before a second tracker send after the first has begun. Automation uses
  the latest verified media metadata for the viewing.
- Polling matches server, account, player, item and media type and binds the
  Plex session ID to that viewing. Ambiguous results, changed local snapshots,
  and newly disallowed sessions do not supply progress. The captured measurement
  goes into the same state that completion reads. Existing admitted snapshots
  can be refreshed after restart. Unmatched Plex sessions stay outside local
  playback tracking until a webhook establishes an admitted slot.
- A matched API observation with a different runtime and no position clears
  the cached offset, just as a conflicting webhook does. The regression
  reproduced a stop sending 94% from the old runtime after such a poll.
- An exact Plex observation denied by the current media rules clears the
  cached offset and runtime. A subsequent stop rechecks the verified filter
  evidence even if the webhook supplies its own measurement. Only the denial
  marker is persisted. A restored viewing without in-memory evidence must
  satisfy the current filters using fresh evidence. An eligible poll can
  clear a restored denial. A close record retains a known policy denial for
  its lifetime, including across a restart.
- An eligible poll that supplies the first runtime can pair it with a fresh
  offset from the same viewing. A later playing observation can release a
  deferred start if buffering had held it. Every provider send rechecks the
  offset's age.
- An end-to-end fixture replays two consecutive episodes on the same Plex
  player, including a late stop for the first episode. It verifies one
  completion per episode for the primary account and the Co-Watch partner.
- Measured playing, paused and buffering states update the dashboard. A bound
  stream missing from a successful poll retains its last measured offset and
  stops advancing on the dashboard. A later successful poll clears the slot if
  the stream is still absent after at least 30 seconds. A stop or scrobble can
  still use a fresh measurement during the grace period. Polling and expiry
  alone never submit watched history.
- The mocked 41-minute replay verifies recovery from HTTP 503, the measured
  move from 46.4% to 95%, and a qualifying offsetless webhook using 95%.
  Additional cases cover wrong-server and ambiguous results, user and media
  filters, stale poll responses, privacy changes, buffering and disappearance.
  The full suite passed with 1,628 passing cases and the same 45 browser skips.
  Ruff, mypy, ESLint, Markdown lint, and dashboard bundle verification passed.
  Delayed-event ordering and live Plex interoperability remain open.

## Terminal-event progress lookup

- An admitted Plex stop or scrobble with unresolved progress can look up its
  exact active slot before completion evaluation. Fresh cached measurements
  take precedence over a network round trip. An explicitly invalid offset
  remains ineligible. Suppressed and held automation events skip the lookup.
- The lookup shares the existing Plex client and identity matching with the
  heartbeat. Session reads are serialized within the five-second deadline.
  Revalidate the slot and eligibility after the request and discard the result
  if the playback changed during the lookup. A successful match supplies one
  measured duration and offset pair to the existing completion policy.
- If a heartbeat updates the same slot while the terminal read waits, the
  terminal read can apply its own newer measurement. An unavailable read or
  an empty session list from the same server can use the fresh measurement the
  heartbeat just accepted. A replaced viewing or superseding webhook still
  cancels the lookup.
- Tests exercise the 90% movie boundary and a measured 89.99% below it, a
  failed API lookup, a different player, an in-flight viewing replacement, and
  automation routing. Unknown progress keeps its existing no-completion outcome.
- The full suite passed with 1,638 passing cases and the same 45 browser skips.
  Ruff, mypy, and Markdown lint passed.

## Deferred Plex terminal completion

- If an immediate lookup cannot establish progress for an eligible Plex
  viewing, the webhook returns `playback_progress_pending`. One in-memory
  reservation per viewing generation and terminal event type suppresses
  duplicates while checking, with a maximum of 128 live reservations.
- Near the end of the 30-second window, the follow-up uses any fresh measured
  progress received for the same viewing. If position is still unavailable,
  it attempts one final Plex lookup using the time left in the window. The
  existing completion workflow rechecks automation, Incognito, media filters,
  and thresholds. No additional HTTP request is counted.
- A new play after a pending stop starts a new generation. An explicit
  completion or a changed viewing can settle the original event while the
  retry waits. The recheck releases its reservation when it finishes or
  expires. Shutdown cancels the pending task, and pending events are dropped
  across restarts. A failed final check follows the existing below-threshold
  handling. General delayed-event ordering and live provider validation remain
  open.
- The focused terminal suite passed all 20 cases. The full suite passed with
  1,648 passing cases and the same 45 browser skips. Ruff, mypy, and Markdown
  lint passed.

## Plex transition ordering after closure

- A live Plex stop, an explicit replacement of an identified item, or a
  confirmed polling disappearance records a closure for 120 seconds. The
  playback state file stores only a hash of the server, account, player and item
  identity plus the close time. The guard retains at most 256 recent records
  and is compatible with playback files written before closure tracking.
- A delayed pause or resume cannot recreate the closed viewing or displace a
  newer title on the same player. A repeat incomplete stop is ignored. A later
  stop carrying qualifying measured progress can still use the existing
  completion claims and retry rules. An accepted explicit play clears the
  marker for the new viewing and can record a separate completion.
- The ASGI replays cover late pause and resume, duplicate stops, late qualifying
  evidence, a new title on the same player, and an explicit rewatch. State
  tests check restart, expiration, provider identity isolation, and polling
  disappearance. Standard Plex webhooks still leave some events ambiguous
  after a same-item restart on the same player. Durable per-tracker outcome
  recovery remains open.
- The full suite passed with 1,651 passing cases and the same 45 browser skips.
  Ruff, mypy, and Markdown lint passed.

## Plex ordering during active playback

- Ingestion assigns a private receipt sequence before it awaits a Plex request
  body. Accepted transitions advance the sequence for the identified server,
  account and player, including duplicates that require no provider call.
  An older request cannot apply a pause, resume, stop, play or scrobble after
  a newer accepted transition. Suppressed events leave the sequence alone.
- Playback policy also checks this order when later Trakt or Simkl sends are
  still pending, including automation routes and provider retries within the
  client call. The guard applies to realtime playback writes. Accepted watched
  history uses its existing completion claims and retry policy. A deferred check
  still follows the original viewing generation and its resolution window.
  Trakt keep-alives use the current session snapshot. A keep-alive response
  cannot overwrite a newer measurement accepted during delivery.
- The map is process-local and bounded to 2,048 identified Plex player slots.
  It represents request receipt order, and Plex events delivered out of order
  can still be ambiguous without a provider event timestamp. A provider request
  that already started can settle after a newer transition.
- Tests cover delayed-body pause and resume, stop versus replacement play,
  delayed play after stop, independent players, suppressed automation, and
  delayed Simkl fan-out in both the normal and automation-routed workflows.
  The full suite passed with 1,660 passing cases and the same 45 browser skips.
  Ruff, mypy, and Markdown lint passed.

## Live Simkl completion recovery

- Standard and automation-routed completions save eligible Simkl failures in
  the existing SQLite queue. Replay preserves the original native watched-stop
  request or direct history write and updates Simkl's delivery on the original
  activity. Successful Trakt deliveries stay complete during Simkl replay.
- Definite rate limits enter the pending queue. Uncertain writes require
  duplicate-history confirmation. Authorization rejections require
  reauthorization and confirmation. Permanent validation failures remain
  visible as activity failures. Replay rechecks current playback eligibility
  and the threshold before sending. When Simkl refreshes a token and resends
  a request, the retry decision uses the response to that resend.
- Standard and automation-routed delivery save the Simkl operation as pending
  before the initial Trakt write. The live dispatcher has a five-minute window
  to claim it. If the process exits during the Trakt call, the queue can send
  the still-pending Simkl operation after that window. Once the Simkl call starts,
  its processing lease requires duplicate-history confirmation after an
  interruption. A handled cancellation settles the same row immediately.
  Definitive successes and non-retryable failures clear the reservation.
- The pending Simkl operation keeps a durable identifier in its private queue
  metadata. Live dispatch and Activity linkage verify that identifier after a
  restore, where a different operation can have the same SQLite row ID.
- Standard delivery links the reservation to its activity before sending.
  Automation routes create activity after dispatch, so an interrupted route
  can leave a recoverable row in the admin queue without an Activity link.

## Live Trakt completion recovery

- Standard and automation-routed Trakt completions use the same SQLite
  reservation as Simkl. The row preserves the intended Trakt profile, source
  provenance and exact stop or history request. Direct history retains the
  original watched timestamp. An expired lease requires confirmation before
  retry.
- Definite rate limits become pending. Ambiguous outcomes stay linked to a
  single failed operation. A definitive client rejection can release the
  playback claim when Trakt is the only destination, so a later event can
  retry after the failure is corrected. When other destinations can write,
  the Trakt failure is retained separately.
- Tests cover native stops and direct history in both paths. The test saves
  a database snapshot during the first provider call and reopens it after
  lease expiry. Automatic replay stays blocked, and approved replay submits
  the original payload once. A Trakt request interrupted before Activity
  creation remains recoverable from Queue.

## Household Trakt completion recovery

- Each household Trakt history request reserves its exact payload and
  destination profile before sending. The row also identifies the household
  delivery and links it to the source Activity entry. Recovery can attribute
  the result after a restart even if Activity missed the original attempt.
- The episode coordinate fallback runs only after a definite no-add response.
  It gets its own reservation and keeps the original watched timestamp.
  The tests reopen database snapshots taken during each request, verify
  confirmation is required, and replay only the interrupted payload.
- A recovered household write updates only the affected profile. The owner's
  Trakt result and the other household destinations keep their own outcomes.

## Household Simkl completion recovery

- Household Simkl history reserves the original media and watched timestamp
  before sending. The SQLite row preserves the named partner profile and its
  Activity link. Definite rate limits can retry automatically. An expired
  initial lease requires duplicate-history confirmation.
- During replay, the queue resolves the saved partner's Simkl client. A missing
  resolver, a client that resolves to the owner, or a disconnected partner
  leaves the operation pending. Existing primary Simkl queue entries still use
  the primary connection.
- Tests reopen a snapshot taken during the provider call, confirm the retry,
  and verify that replay updates the partner's Simkl result independently of
  the owner's and household Trakt results. Recovery for other destinations
  and live provider validation remain open.

## Remaining tracker-side writes

| Tracker | What the current client writes | Constraint for recovery |
| --- | --- | --- |
| AniList | Absolute episode count and list status | An older replay can overwrite newer progress or status. |
| MyAnimeList | Absolute episode count and list status | An older replay can overwrite newer progress or status. |
| TMDb | Watchlist membership for a movie or series | Replaying an old addition can undo a later user removal. |
| Letterboxd | A local diary entry used by CSV export | The local diary matches source, title, and date to update an existing entry. Replay would need to carry the original watched date and source identity. |

These are code findings. Provider-account validation and a recovery policy for
these operations remain open.

## Reverse-sync completion summaries

- Startup and periodic reconciliation previously logged their intent before
  execution. They discarded the returned counts, while the manager kept them
  in memory. This explains how a batch can appear in the log without an
  outcome. The seven reported discrepancies still lack evidence of what
  happened to that specific batch.
- Both automation paths now apply the exact list returned by their fresh
  scan. Every executed batch logs its trigger, direction, discovered and
  selected counts, successes, skips, failures, remaining count, and elapsed
  time. Empty or cancelled batches also get a terminal summary.
- A Trakt failure status without an error string now counts as a failure.
  Confirmed writes clear only the matching cached discrepancies. Cancellation
  keeps unsettled items in the cache, and a scan result for another server
  or a newer discrepancy stays intact.
- Validating the behavior on the live account remains open.

## Active playback during automatic reconciliation

- Startup, periodic, and cloud server reconciliation defer watched updates
  in either direction when the item matches an admitted active viewing or
  an in-flight completion. Catalog matching requires a shared identifier
  and compatible episode coordinates. Plex native item keys can match
  when polling has verified the configured server's identity.
- A held item stays available to a later scan. Stale slots and Plex
  disappearance grace periods expire under the existing playback rules.
  An unverified native key or title alone provides insufficient evidence
  to defer. Manual reconciliation and rating updates retain their usual
  behavior.
- Both providers recheck the decision at the watched-write boundary. Server
  echo suppression is armed after that check, so a deferred write cannot
  suppress an incoming play event. Tests cover a viewing starting during
  Jellyfin account resolution, both directions, each automation trigger,
  and the manual path.

## Plex progress diagnostics

- Admin Activity and Webhook Inspector traces describe measured Plex input,
  accepted progress, and the previous eligible measurement and its age.
  Fixed source and reason codes identify the webhook, a session cache
  recovery, a direct Plex lookup, or a deferred recheck.
- Missing or rejected positions have no accepted measurement. An observed
  zero has a measured value. Previous offsets come from measured session
  evidence. Heartbeat display estimates stay outside this trace.
- The progress step stays in admin responses. Its details and debug log use
  numeric measurements and fixed labels. Native server, account, device,
  and playback session identifiers stay private.
- Tests cover fresh and expired cached evidence, automation routes, direct
  and deferred terminal lookups, invalid offsets, measured zero, and member
  disclosure. An opaque viewing reference links admitted Plex webhooks
  and matched poll debug logs. The reference is derived from a private
  viewing generation, so it survives session restore and changes for a
  new viewing. It stays out of member traces and active playback payloads.
- Poll debug records show the previous measurement and age, new measured
  position, state, and whether the matched read was periodic or terminal.
  Unmeasured polls leave the accepted value unknown.

## Routine HTTP logging

- Scoped HTTPX and Uvicorn access records place successful and redirect
  responses at DEBUG. Client failures stay visible at WARNING and server
  failures at ERROR. Outbound records retain the method and status.
- The Uvicorn formatter still receives its expected arguments and applies
  the owning application's redaction policy. Unscoped requests retain
  their existing logging behavior. Tests exercise both log levels,
  outbound request redaction, and formatted access logs.
- Live provider validation remains open.

## Integrated playback regression coverage

| Plan coverage | Automated tests |
| --- | --- |
| UT-01–UT-11, UT-14 | `tests/test_completion_policy.py`, `tests/test_playback_sessions.py`, and `tests/test_media_server_webhooks.py` exercise precise thresholds, valid zero, invalid and absent evidence, backward seek, and tracker request validation. |
| UT-12–UT-13, IT-01–IT-13 | `tests/test_playback_sessions.py` covers viewing identity, Plex polling and terminal lookup, ordering, duplicate events, and restart. `tests/test_lifecycle.py` covers worker overlap and shutdown. |
| IT-14–IT-17 | `tests/test_simkl.py`, `tests/test_queue_recovery.py`, and `tests/test_reverse_sync.py` cover independent deliveries, rate limits, permanent rejection, and reconciliation during live playback. |
| IT-18–IT-20 | `tests/test_ingestion.py`, `tests/test_settings_security.py`, `tests/test_viewing_eligibility.py`, and `tests/test_cowatch_sync.py` cover filters, allowed users, private viewing, and household delivery. |

- The zero-progress replay sends omitted and explicit zero positions through
  the Plex webhook and Trakt client. A Plex poll supplies measured progress,
  an explicit backward seek updates it, and an offsetless pause keeps the
  new measurement. The later terminal events produce no watched write.
- The 46.4% replay runs the recorded pause and resume sequence, advances a
  fake clock by 41 minutes, and recreates the application on the same
  fixture state. Mock Plex responses cover exactly 90%, 89.99%, and an
  unavailable provider. The real Trakt client submits a watched stop only
  at 90%. Conflicting transitions and delayed terminal events after a second
  restart leave the watched-write count unchanged.
- The heartbeat now prunes expired slots from memory and disk without a
  dashboard read. Tests exercise the 128-entry deferred terminal limit,
  reuse after cancellation or release, and fixed Plex and Trakt call counts
  in the incident timelines. These deterministic checks cover lifecycle
  behavior and network call counts. Sustained production traffic and live
  provider validation still need measurement.

## Pre-deployment compatibility and rollback

- Queue format v4 fences off the playback recovery records from older
  workers. A v3 worker routes all Simkl queue history to the primary
  account, so allowing it to read the new household rows could write to
  the wrong account. The migration keeps the v3 layout and its data.
  Tests cover startup and restore from v1–v3, plus an older worker's
  refusal to claim v4 rows.
- Existing listener defaults, account isolation and threshold configuration
  remain the compatibility baseline. The Plex measurement worker uses
  the existing Plex URL and token. The playback snapshot remains version 2.
- The [deployment guide](../DEPLOYMENT.md#playback-integrity-rollout-and-rollback)
  records backup, upgrade and rollback steps. A disposable rehearsal used
  the previous build's dashboard backup to start the candidate with a v3
  queue. The candidate preserved the existing retry and its destination
  during startup and after the backup preview and restore. Its next backup
  included both the retained retry and a new household Simkl retry. The
  previous build reported the v4 queue as unsupported in its health and
  compatibility endpoints and refused to claim rows. Restoring the saved
  v3 queue returned the previous build to a supported state.
- Production backup, deployment, the provider checklist, and
  post-deployment metrics still need a target installation.

## Implementation sequence after the investigation

1. Extend the existing manager and source matching. Track a viewing generation
   and separate measured position, source and observation time from display
   progress. Account for existing private snapshots and Incognito eligibility.
2. Normalize Plex observations and integrate measured Plex polling through the
   existing client and worker lifecycle. Confirm server, account, item and
   player/session compatibility before joining observations. Leave ambiguous
   sessions unresolved. Keep the tracker keep-alive cadence independent of
   measured polling.
3. Apply freshness to the existing completion decision and resolve terminal
   evidence with bounded lookup and expiry. Keep thresholds unrounded and never
   promote elapsed-time estimates into measured evidence.
4. Close delayed transition gaps and persist independent destination outcomes
   with existing retry semantics. Validate endpoint behavior and cover replay
   and restart cases. Coordinate shared poll plumbing with the platform plan.
5. Add reconciliation summaries, run the integrated regression matrix, and
   verify production behavior. Keep the earlier episode's provider writer
   attribution open until correlated records are available.

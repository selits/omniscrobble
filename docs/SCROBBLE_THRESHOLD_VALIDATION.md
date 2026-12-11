# Scrobble Threshold Live Validation

Use this runbook only with dedicated staging accounts and test media. The
workflow writes watched history to connected trackers; do not point it at a
personal production profile. Keep credentials in the staging environment's
local configuration and out of logs, screenshots, and test evidence.

## Preconditions

- Isolated Omniscrobble instance connected to a staging Plex server, Trakt
  account, and Simkl account.
- One unique test movie and one test episode, identified consistently by
  provider IDs. The test accounts must be safe to mark watched.
- Movie threshold set to 90% in runtime Settings. Record the effective value
  shown by the dashboard; do not rely only on `.env`.
- Webhook secret enabled and supplied only through the staging server's local
  configuration.
- Record each provider's history before testing. Clean up test history manually
  after evidence is reviewed; the validation does not delete history.

## Movie Scenarios

Use separate, uniquely identified media entries for each case if the provider
deduplicates repeated watches.

| Input | Expected Omniscrobble result | Expected tracker result |
| --- | --- | --- |
| Plex `media.scrobble` at 80% | Deferred; trace shows actual progress and 90% threshold | No watched history on Trakt or Simkl |
| `media.stop` at 79% | No watched-history operation | Trakt and Simkl may save resumable progress |
| `media.stop` at 80% or 89.9% | Trakt stop withheld. Simkl receives a resume-only stop with `min_progress=100`. | No watched history on Trakt or Simkl |
| Completion event at 90% | Eligible once; household and destination rules still apply | One intended history entry per eligible account |
| Missing offset with matching active session | Uses recovered session progress for the threshold decision | Follows the resulting eligibility decision |
| Missing offset without matching session evidence | Deferred | No automatic watched history |

For the 80% scrobble case, confirm that playback remains visible when the
session is still active. Confirm that Activity and Webhook Inspector show the
actual progress and threshold. Do not send an 80% stop and a 90% completion for
the same provider-deduplicated item unless the staging account is prepared for
multiple watch records.

## Isolation Scenarios

- Repeat an eligible completion with Co-Watch enabled and verify only eligible
  recipients receive history.
- Repeat with Incognito enabled and verify no automatic history is sent.
- Queue an eligible live completion, raise the runtime threshold before retry,
  and verify the retry is held for manual review.
- Submit an explicit manual watched-history action and confirm that it remains
  available independently of automatic playback thresholds.

## Evidence and Cleanup

Save redacted request/response summaries, effective threshold values, activity
decision traces, and before/after history counts. Do not save bearer tokens,
webhook secrets, private hostnames, or account identifiers. Remove any test
history or paused playback records manually from the dedicated staging
accounts after the evidence is reviewed.

## Mandatory v4.1.0 Incident Gates

Keep these gates open until each outcome is supported by recorded evidence.
The diagnostics export generated at 21:53 UTC on December 10 captures the
December 9 Pacific time incident. It records four starts and three intervening
pauses at 0.0% from 03:17:24 to 03:22:06 UTC, a deferred watched signal at
03:38:09 UTC against an 80% threshold, and a below-threshold stop at 03:40:16 UTC.
At 03:40:17 UTC, Trakt logged HTTP 422 `progress_too_low`. A further pause and a
separate HTTP 201 appear in that same second. The 422 is consistent with
rejection of the 0% stop. The export strips request URLs and contains no
provider success bodies or account identifiers, so the 201 and the unexpected
primary-account watch remain unattributed. The export-time queue was empty
and mirroring was disabled at export time.

- [ ] Replay the incident sequence with sanitized webhook evidence and a
  controlled clock. Explain which offsets were missing and which were
  explicit zero, why playback appeared stuck at 0.0%, and which repeated
  events were actual transitions, duplicates, or delayed deliveries.
- [ ] Verify same-session recovery with trusted offsets, including after
  repeated pauses and resumes. Cover zero offsets, backward seeks, stale or
  concurrent sessions, process restarts, heartbeat estimates, and later valid
  progress.
- [ ] Compare before/after Trakt history for the primary and partner accounts.
  Correlate each outbound action and provider result with its destination.
  Verify no watched write at zero, unknown, or below threshold and a single
  intended watch per eligible account at completion.
- [ ] Investigate native provider stop handling, explicit history writes,
  queue retries and replays, automation, server/cloud reconciliation,
  mirroring, and external integrations. Use provider history and correlated
  delivery evidence to identify the actual writer. Publish any evidence
  limitation with the gate still open.
- [ ] Fix each additional defect identified by the investigation and add
  regression tests. Run focused live Plex/Trakt/Simkl checks with dedicated
  accounts before clearing the incident gates and releasing v4.1.0.

The regression suite replays the logged timing with mocked provider actions and
verifies that a stop below 1% is withheld. It exercises both omitted and explicit zero offsets
because the log records normalized progress and omits the source payloads.
It also exercises the settled code defects
independently. Completion no longer uses wall-clock or heartbeat estimates,
a primary Trakt stop that rounds up to 80% is blocked below the configured
threshold, and a manual queue flush rechecks the threshold before delivery.
These cases establish possible application failure paths. The original
webhook bodies, provider write records, and deployment settings are still
needed to determine whether any path caused the reported incident.

## Writer Attribution

| Path | Evidence to correlate |
| --- | --- |
| Live webhook and automation routing | Webhook timestamps, measured offsets, media and playback identity, matched rule, and primary and partner delivery results. The replay of the reported sequence sends zero-progress starts on the mocked Trakt transport. The Trakt client skips zero-progress pauses and stops, and the replay sends no explicit history request. Compare with real provider history for these operations. |
| Offline queue and replay | Compare queue creation, claim, and delivery times with the original operation and its source profile. Include dashboard-triggered flushes and confirmed retries. Distinguish an interrupted write from a definite rejection before retrying. |
| Server reconciliation | Compare the server's native watched timestamp and reconciliation job times with `recent_history_imports` in `data/sync_state.json` or the admin `/api/sync/background/status` response. The startup scan only writes toward media servers. Server-to-Trakt reconciliation can write primary history when its direction allows it. The cloud cycle passes its configured direction, including `all`, to the server reconciler. The bounded audit records only successful imports from new cloud cycles and cannot attribute older entries. |
| Cross-tracker reconciliation and mirroring | Correlate `data/cross_sync_provenance.json` and the admin cross-sync provenance endpoint with source tracker history and primary Trakt history. Cross-tracker reconciliation can import watched records into the primary Trakt profile. Live mirroring updates media-server watched status, which can later surface in a server reconciliation. |
| Other writers | Check explicitly executed admin history actions, connected Plex and Trakt integrations, other instances, and pre-existing history. A history timestamp alone does not identify the integration that submitted it. |

Follow-up regressions cover a matched session receiving an overlapping
scrobble, resume, pause, and stop while delivery is in flight, plus an
explicit new play after stop. Jellyfin and Emby preserve omitted positions
and can recover missing position or duration from the matched session while
respecting explicit zero offsets. An actual stop, including a Jellyfin stop
reported as completed, closes the slot. Omniscrobble stopped sending synthetic
Simkl start heartbeats. Simkl documents that a start which replaces an
open session can finalize it, making this relevant to possible
Simkl-to-Trakt imports. The production sequence and any cross-tracker
history import during the incident still need corroboration.

Repeated start/resume or pause events for the same active source slot and item
are suppressed when the reported position is unchanged. A changed position
and a real pause-to-resume state change remain eligible for delivery.
The session still records a corrected runtime supplied by a repeated event.
A repeated pause can complete the watch if the new runtime establishes
above-threshold measured progress. An offsetless pause with unchanged
runtime cannot qualify from old progress alone.
When a resume omits the position, tracker starts use the last measured
position from a matched session. The dashboard can still show its elapsed
time estimate. A reported zero is preserved, and an unmatched session
supplies no progress. Verify the outbound start values during staging.

A deferred watched signal can update measured progress in a matching active
session. Regression tests start with 95% progress, then deliver a deferred
signal with an explicit zero, a seek back to 80%, or a corrected runtime
that places the same offset at 80%. A later stop without an offset or runtime
uses the updated evidence and produces no watched-history write.

A source-slot completion claim also suppresses a delayed duplicate terminal
scrobble after a qualifying stop has already closed the active session. The
claim is private, item-matched, expires with the session window, and clears on
an explicit new play after the previous slot ends and delivery settles.
A zero-offset start cannot erase the claim while a completion write is in
flight, even if a stop already closed the slot. The reservation includes
background tracker delivery, household delivery, and media-server mirroring.

A definite Trakt rejection releases the reservation if Trakt was the sole
destination. A later completion can then try again. When another destination
can write the same watch, the reservation stays in place and only the rejected
Trakt operation is held in the queue for review. Rate limits and uncertain
outcomes continue through the queue's automatic or confirmation-based recovery.
A live Trakt completion rejected with HTTP 401 or 403 can be requeued for
the original destination after reauthorization and explicit confirmation.
When a Trakt history response explicitly lists the item as unmatched and
reports zero additions, classify that operation as rejected. A later valid
completion can retry a Trakt-only write, and server reconciliation records
no successful import for that item.

Active sessions and completion claims now persist atomically in the ignored
`data/playback_sessions.json`. A restart regression restores a trusted measured
offset and retains the duplicate-completion claim. The snapshot stores only
source identity needed for Incognito checks from the original webhook. A skipped
session stays hidden and ineligible for tracker heartbeats after restart.
Validate the same behavior during the staging restart check.
[Simkl scrobbling guide](https://api.simkl.org/guides/scrobble)

During staging, replay a movie ending between Simkl's native threshold and
the configured Omniscrobble threshold. Check Simkl and Trakt history after
the stop, after a subsequent player start, and after the next cross-tracker
scan. Use distinct test media to distinguish an implicit Simkl
session replacement from a direct Trakt write or a later history import.
Verify the guarded Simkl start and stop calls at `min_progress=100`. Also
check a rejected or missing stop because a previous session Simkl itself
considers 100% complete can still finalize when replaced.

After a qualifying watch, capture the selected operation for each
destination. Trakt uses one native stop above 80% or one timestamped
history write at and below 80%. Simkl server watched signals and household
history use a single timestamped history request. A qualifying Simkl
playback stop above 80% uses its native stop. Check 429, 409, and uncertain
outcomes and confirm no alternate completion request follows them. If
reviewing a legacy queue pair, check its activity ID and Trakt destination
before retrying. A successful companion satisfies the watch and an
uncertain companion holds the alternate operation for review.

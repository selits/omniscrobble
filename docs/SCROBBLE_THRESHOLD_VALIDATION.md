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
| `media.stop` at 80% or 89.9% | Provider stop withheld below the configured threshold | No watched history on Trakt or Simkl |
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

# Gate C Incognito readiness review

**Gate C passed.** Commit `74d38d6` passed the GitHub matrix on Python 3.10
through 3.14. The Python 3.12 full suite passed 1,321 tests with 84.49%
application coverage. The two browser skips cover the Chromium-only mobile
emulation case on Firefox and WebKit. [GitHub Actions run](https://github.com/selits/omniscrobble/actions/runs/47144332744)

The [Incognito readiness contract](INCOGNITO_CONTRACT.md) records the I0
write-path review, identity and persistence decisions, and acceptance checks
for I1 and the later feature phases.

## Gate criteria

| Criterion | Result and evidence |
| --- | --- |
| Typed operations, identity, and outcomes exist | Met locally. The shared types distinguish observation, progress, history, ratings, collections, and watchlists. Current adoption projects activity and queue records and preserves their original payloads. [Operation context](OPERATION_CONTEXT.md) · [Media identity](MEDIA_IDENTITY.md) · [Delivery outcomes](DELIVERY_OUTCOMES.md) |
| Shared eligibility covers every applicable write and export | Verified locally for the CQ policy boundaries. Live admission checks observations, tracker calls recheck after authentication and backoff, and saved viewings use shared eligibility in queue replay, reconciliation, and diary export. The Incognito store and its timed pause decisions belong to I1–I3. [Eligibility policy](ELIGIBILITY_POLICY.md) |
| Existing semantics, capabilities, and retries are preserved | Verified locally. Ratings remain a separate operation. A hold consumes no queue retry. Trakt and Simkl retain an earlier HTTP rejection when policy blocks a subsequent retry. [Tracker adapters](TRACKER_ADAPTERS.md) · [Synchronization contracts](SYNC_CONTRACTS.md) |
| Reconciliation can enforce exclusions before writes | Verified locally. Preview and apply share current policy. An aggregate row can meet catalog-level rules if the source supplies their evidence. The occurrence guard holds aggregate rows that lack an original viewing. The server transport checks again after account lookup. [Reconciliation stages](RECONCILIATION_STAGES.md) |
| Settings, supervision, and account boundaries are verified | Verified locally. Tests keep destination routing separate from upstream account and session and exercise owned graph restart, retained queue state, restored diary data, and application-managed snapshots. [Settings domains](SETTINGS_DOMAINS.md) · [Lifecycle ownership](LIFECYCLE_OWNERSHIP.md) |
| Contract tests prove ordinary behavior with exclusions inactive | Verified locally. The scheduled sync tests preserve both history directions with filters inactive. The occurrence contract preserves an independently verified earlier watch and a later rewatch of the same media. |
| Missing paths and ambiguous identity are resolved or held | Verified locally. Missing evidence needed by active rules holds automatic writes and exports. Catalog IDs, provider summary timestamps, queue timestamps, and duplicate-history confirmations never supply original occurrence evidence. |

## History and progress path inventory

| Path | Current boundary and remaining evidence gap |
| --- | --- |
| Plex, Jellyfin, Emby, and standalone player ingestion | The routes check current viewing rules before debugger capture and share the same media processor. That processor checks admission before retaining activity or dispatching. A standalone profile label leaves the upstream account and viewing session unverified. |
| Live tracker playback, history, and progress | Trakt and Simkl start, pause, and stop can change playback state. Stop can also complete a watch. AniList, MAL, and Kitsu accept progress updates, Serializd logs episodes, and Letterboxd records films locally for later export. Preserve the distinction between starting playback, completing a watch, and reporting cumulative progress. |
| Heartbeat | Rechecks the candidate's current in-memory playback snapshot, media filter, destination policy, and authentication before each send. Trakt uses the resolved profile and Simkl uses the configured app client. Durable occurrence and account-specific exclusion policy remain open. |
| Manual start and mark watched | The manual workflow uses explicit targets and the normal provider and retry services. It can write without an original playback session. Manual history removal is a separate explicit operation and must stay independent of automatic privacy enforcement. |
| Webhook replay and automation review | Admin dispatch re-enters the live processor. Parse-only replay and demo responses are separate from live writes. Automation approval restores the saved path and upstream identifiers, and current-rule evidence requirements follow the event through tracker send and queue replay. The webhook simulator can write directly to Trakt when explicitly requested. |
| Co-Watch and household fan-out | Live and manual paths resolve recipient clients and check current provider policy before each send, including after a provider call or anime lookup. Automatic delivery also verifies that its recipient still matches current household rules. New retry rows keep their viewer evidence separate from the household recipient. |
| Offline retry | The scheduled worker and admin queue drain supply eligibility. New rows retain available source facts, media filter fields, and the original provider payload. Upgraded rows keep their existing retry state and unknown provenance. Older rows without filter metadata are held. Uncertain completion writes require item-specific duplicate confirmation. |
| Server reconciliation and reverse mirroring | Explicit preview/apply, startup, periodic reconciliation, and mirroring check viewing policy. Destination library and path are never treated as source viewing evidence. The occurrence guard holds aggregate watched flags. |
| Cross-tracker reconciliation | The worker rechecks current history eligibility at batch and send boundaries. Incomplete Trakt paginated reads fail the scan. Trakt and Simkl aggregate rows are held when the occurrence guard is installed. TMDb account comparison remains ratings-only. |
| Cloud sync and Letterboxd export | Scheduled snapshots, manual downloads, and the diary feed share admission. Legacy entries missing evidence are withheld under current filters. Existing app-managed CSVs are refreshed at startup, after rule or tracker changes, and after restore. |
| Restore and other disclosure paths | Activity, analytics, digests, backup, and restore withhold historical viewing bypasses. Application logs and new archives omit identifiable diagnostics. Restored queue and diary data retains its original evidence or remains unknown and receives the same automatic hold. |

Explicit ratings, acquisition collection events, watchlists, and Arr requests
have their own semantics. The planned privacy policy needs provenance to
distinguish a viewing-derived write from a separate user action. Retain
those actions and permissions under their current contracts.

## Reproduced findings and owners

The first review used four isolated probes with synthetic media and mocked
provider writes. All four have verified local repairs for the existing
application contracts.

| Finding | Observed result | Follow-up |
| --- | --- | --- |
| Cloud reconciliation used the wrong scan-result shape | Each real manager's list-shaped result produced `'list' object has no attribute 'get'` in the cloud cycle. Both apply spies recorded zero calls. | CQ-027 and CQ-024. Repaired locally. The cycle applies fresh scan results, respects the configured media-server direction, and counts successful writes after both managers finish. Regression cases cover policy skips, a failed write, a failed scan with a cached diff, and cancellation. [Cloud coordinator](../app/services/cloud_sync_manager.py) · [Cloud regression tests](../tests/test_cloud_trackers.py) |
| A second write could overtake a policy change | Pausing Simkl while the mocked stop request completed still allowed the follow-up history call. | CQ-022 and CQ-024. Repaired locally at the provider-call boundary. Regression cases change filters, tracker pause, household routing, or the active session during a preceding call. Provider-internal authentication and HTTP retry behavior still uses its existing contract. [Runtime dispatch](../app/runtime.py) |
| Queue rows lost source and session provenance | Enqueueing a viewing with an explicit server, account, and session yielded a typed queue record with those source fields absent. The recipient and provider payload remained available. | CQ-019 and CQ-025. Schema v3 saves available source facts alongside the original provider request and destination. Backup and restore preserve these facts and migrate legacy rows. Partial inputs still require a hold policy before Incognito. [Queue format](../app/services/queue_manager.py) · [Operation projection](../app/services/operation_conversion.py) |
| Letterboxd export had no per-row policy | An admin CSV download included the synthetic diary entry and never called the current media filter. The diary row had no source username. The scheduled snapshot used the same serializer. | CQ-019, CQ-022, and CQ-025. Fixed for current rules. The shared admission check evaluates recorded filter fields and respects tracker pause. Older exports can still include entries with unknown provenance. Restore retains the evidence and updates the live diary. [HTTP export](../app/routes/integrations.py) · [Diary storage and export](../app/clients/letterboxd_client.py) |

## Reassessment findings

Six isolated probes exercised production entry points with synthetic records,
temporary stores, and mock HTTP responses.

| Boundary | Observed behavior | Required CQ work |
| --- | --- | --- |
| Trakt history POST | Pausing Trakt while preparing authentication headers still allowed the first POST. Pausing after a mocked 401 refresh or 429 backoff still allowed the next POST. | CQ-021, CQ-022, and CQ-024. Repaired locally. Transport tests verify the request count and payload, and preserve the last HTTP rejection when a later send is denied. [Trakt client](../app/clients/trakt_client.py) |
| Simkl history POST | A 401 triggered refresh. Pausing Simkl during refresh still allowed the second POST. | CQ-021, CQ-022, and CQ-024. Repaired locally. The policy runs before the first send and before the retry. The operation scope resets when a call is cancelled. [Simkl client](../app/clients/simkl_client.py) |
| Automation approval | A Jellyfin review entry lost the original path and upstream session evidence. A newly configured path rule denied the original viewing. Approving the saved entry nevertheless sent Trakt history. | CQ-014, CQ-019, CQ-022, and CQ-028. Repaired locally. Current rules can hold approval or a later send when saved evidence is missing. Tests cover reload, retry provenance, and dashboard redaction. [Review evidence](../app/services/automation_review.py) · [Approval handler](../app/routes/automation.py) |
| Retained viewing data | A standalone viewing ignored by the duration rule appeared by title in the admin webhook debugger and activity feed. | CQ-014, CQ-022, and CQ-024. Admission now precedes capture. Regression coverage checks duration and path exclusions, replay, activity, analytics export, playback, logs, notification dispatch, digest input, and a new backup and restore round trip. [Ingestion](../app/routes/ingestion.py) · [Activity source](../app/services/media_events.py) |
| Historical filter bypasses | Earlier versions wrote a bypass row and a separate filter diagnostic, and copied those records into backups. Activity, analytics export, and digest telemetry still used the bypass rows. | Known bypasses are now withheld during disclosure and restore. Regression coverage preserves a separate allowed watch with the same title and provider ID and retains a bypassed explicit rating. Old snapshots and unstructured records without a reliable bypass marker remain outside this repair. [Retained activity policy](../app/services/retained_activity.py) |

### Acceptance checks for incomplete evidence

- Replay and retry should preserve the original account, occurrence, and
  session evidence where available. A replay timestamp or player slot cannot
  supply a missing viewing occurrence. A duplicate-history confirmation
  addresses delivery uncertainty. It cannot supply missing viewing facts.
- Aggregate reconciliation can identify the same film or episode from catalog
  IDs. Before backfilling a watched flag or cumulative progress, require
  evidence that distinguishes an eligible viewing from a potentially
  excluded one. Hold ambiguous rows where that distinction changes the
  outcome, including restored or legacy rows. Preserve independently
  eligible earlier history and distinguish a verified later rewatch.
- Retained-data verification should cover both capture and consumption. In
  addition to the reproduced debugger and activity cases, check the
  notification and digest send boundaries, analytics and export outputs,
  and restore of older records. A scheduled CSV reflects eligibility at
  generation time. A previously generated file needs a retention decision.
- Keep the existing behavior for operations when exclusions are inactive.
  Add tests for explicit user actions, unattempted denied writes, and a
  policy change after an attempted write. The test must verify whether a
  further HTTP request occurs and how the original attempt is classified.

## Retention of existing copies

- The app-managed Letterboxd CSV is a replaceable projection of the diary.
  Refresh it from current eligibility before normal use after startup,
  settings changes, or restore. Scheduled runs write the same projection.
- Keep existing app-owned backups within their configured, admin-only
  recovery retention. New backups filter identifiable viewing bypasses.
  When an older backup is used for recovery, restore applies the same
  filter and does not infer viewing evidence missing from queue or diary data.
- Old journal files and already distributed copies follow operator-managed
  retention. Their contents cannot be inferred or recalled by the app.
  This repair does not migrate or purge those files.

## Local verification

- The focused regression run passed **527 tests** across operation,
  delivery, identity, lifecycle, account isolation, live and manual playback,
  household delivery, queue replay, reconciliation, export, and settings.
- Four additional probes reproduced the original gaps.
- After the coordinator repair, 58 focused tests passed. The cloud tests use
  real reconciliation managers with isolated provider calls.
- After the cloud repair, the full suite passed 1,240 tests with 83.80%
  application coverage.
- OpenAPI matched the archived baseline across 163 method/path operations.
  Ruff, mypy, Markdown lint, the dashboard bundle check, and the working-tree
  secret scan passed.
- The dispatch eligibility follow-up passed 214 focused tests covering live
  delivery, manual dispatch, household fan-out, heartbeat, and queue replay.
  The full suite passed 1,254 tests with 83.99% application coverage.
- The queue provenance follow-up passed 290 focused tests. The final full
  suite for that repair passed 1,263 tests with 84.03% application coverage.
- The Letterboxd follow-up passed 189 focused tests. The full suite passed
  1,265 tests with 84.14% application coverage. Of its 32 browser skips,
  31 lacked WebKit host dependencies and one duplicated Chromium coverage.
- The reassessment passed 536 focused regression tests. Six separate probes
  reproduced the findings above.
- The send-time eligibility repair passed 387 focused service and client
  tests and 64 transport tests. The full suite passed 1,278 tests with
  84.13% application coverage.
- The automation approval repair passed 306 focused service tests and all
  13 automation tests. The full suite passed 1,282 tests with 84.17%
  application coverage. Of its 32 browser skips, 31 lacked WebKit host
  dependencies and one duplicated Chromium coverage.
- The observation admission repair passed 111 focused tests covering
  ingestion, replay, diagnostics, automation, media events, and the archived
  OpenAPI contract. The full suite passed 1,283 tests with 84.12%
  application coverage. Of its 32 browser skips, 31 lacked WebKit host
  dependencies and one duplicated Chromium coverage.
- The historical bypass repair passed 71 focused tests and the full suite
  passed 1,284 tests with 84.12% application coverage. Of 32 browser skips,
  31 lacked WebKit host dependencies and one duplicated Chromium coverage.
- The final saved viewing repair passed the full local suite with 1,291
  passing tests and 84.38% application coverage. Of 32 browser skips, 31 lacked
  WebKit host dependencies and one duplicated Chromium coverage. The CI
  shuffle seed passed 1,229 non-browser tests. The final focused rerun
  passed 121 tests and included the archived OpenAPI contract.
- The history-removal regression verifies that the occurrence guard leaves
  an explicit admin removal available. A settings regression verifies that
  saving a media rule refreshes the existing Letterboxd snapshot and preserves
  independently allowed entries. The Python 3.12 focused run passed 90 tests.
- The isolated Playwright run passed 91 tests across Chromium, Firefox, and
  WebKit. The two deliberate skips were the Chromium-only mobile-emulation
  case on the other engines.

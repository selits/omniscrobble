# Incognito readiness contract

I0 records the implementation boundary for Incognito. Gate C passed on
`74d38d6`. The code-quality branch contains the shared policy and typed
operation context. The Incognito state store and enforcement belong to the
feature phases below. [Gate C verification](INCOGNITO_READINESS.md) ·
[Incognito Mode guide](INCOGNITO.md)

## Write and disclosure paths

| Path | Current boundary | Incognito contract |
| --- | --- | --- |
| Plex, Jellyfin, Emby, and standalone ingestion | The ingestion and media-event handlers check admission before capturing observation details. The Incognito decision is shared with the playback, activity, and delivery paths. | Check the viewer and the viewing before debugger capture, playback state, logs, activity, notification, or dispatch. Preserve existing explicit rating and acquisition behavior. |
| Trakt and Simkl playback and history, and Trakt heartbeat | Runtime dispatch checks the selected client's policy. Both clients recheck before sends and retries. Heartbeat evaluates the current playback snapshot. | I2 checks again before each send, including after account lookup, authentication, or backoff. A stop can write history. Suppressing heartbeat must never send an automatic stop to end a private session. |
| Anime trackers, Serializd, and Letterboxd logging | The coordinator checks history and progress eligibility. Anime trackers can receive cumulative progress; Letterboxd diary writes are local before export. | I2 suppresses private viewing writes. I3 holds cumulative progress when a later eligible episode would imply completion of earlier private episodes. Keep independent ratings and list actions eligible under their existing rules. |
| Manual dashboard actions and Co-Watch | Explicit actions bypass only the optional occurrence-evidence guard. The Incognito guard still checks manual viewing creation. Automatic household delivery checks recipient routing and source media policy. | Keep explicit history removal independent from viewing creation. Manual start, mark-watched, and Co-Watch history creation respect Incognito by default. Any override requires narrow scope, authorization, and audit. Automatic fan-out uses the original viewer even when a different tracker account receives the write. |
| Webhook replay, automation review, and test webhook | Replay and approval re-enter media processing with retained provenance. The admin synthetic test webhook uses the shared eligibility policy before Trakt history delivery. The standalone simulator remains an independent operator tool and can send directly to Trakt. | Retain original provenance for replay and review. Keep the server test send behind the shared policy. Treat the direct simulator and other independent clients as outside the app's enforcement boundary. |
| Offline queue | Queue schema v4 retains source facts separately from destination routing. Automatic drain rechecks the shared policy. | I2 and I3 check before enqueue and before each replay attempt. Keep privacy-held work separate from delivery uncertainty. Confirmation of a potential duplicate cannot supply viewing evidence. |
| Server reconciliation, mirroring, cross-tracker sync, and cloud jobs | Preview and execution use current rules. The optional guard can hold aggregate discrepancies whose source lacks an original viewing. Mirroring rechecks after finding the destination item. | I3 holds ambiguous writes in both directions, including cached previews and scheduled runs. Preserve source watched state, existing provider history, and independently verified later watches. |
| Diary feed, CSV, analytics, logs, digests, and recovery | Diary admission filters rows. Previously marked bypasses are filtered from activity and log disclosure. Restore can retain raw diary and queue evidence for recovery. | I2 prevents private detail capture. I3 and I5 check current disclosure and recovery sources, including restored data. Keep protection records restricted and omit private content from ordinary status, logs, and exports. |

Use `EligibilityPolicy` for admission and execution. The Incognito domain
provides the viewing decision through the shared policy. It owns neither
tracker permissions nor provider request mapping. Site-wide configuration
and destination pause settings remain in their existing services.

### Current I2–I3 implementation evidence

The current feature branch attaches Incognito to shared eligibility and
checks saved viewing during server reconciliation, cross-tracker sync,
Letterboxd snapshot generation, and retained activity. Reconciliation
checks run again at execution and scheduled cloud cycles use the same
manager. Saved records match private or ambiguous decisions by canonical
provider IDs and source occurrence time. A matching row without reliable
time stays held; rows without IDs also stay held when protection records
exist. Later timestamped rewatches can pass when the provider supplies
enough evidence. A saved watch timestamp inside a prior pause is held even
when the app received no webhook for it. Letterboxd's date-only watch field
is treated as a whole UTC day, so a date that overlaps a pause stays held.
Earlier dates remain eligible under the normal media filters. Queue and
diary records preserve the source item ID when available. If a media server
reused a session ID, older records without the source item ID stay held
when the app cannot identify the correct viewing. Ratings and other
unrelated explicit operations retain their separate policy.

Pause, resume, and skip actions refresh an existing app-managed Letterboxd
CSV before returning success. A refresh removes the old projection before
regenerating it. If regeneration fails after the privacy change, the
change remains in effect and the API reports that the CSV is unavailable.

The mocked Trakt and Simkl reconciliation test mixes records from a private
watch, records without an occurrence time, and a later timestamped rewatch
of the same film. Both directions send only the later rewatch. The held rows
remain in the cached reconciliation results.

Saved exclusions treat `show` and `series` as one media type and compare
movies separately from TV. Series and episode comparisons use catalog IDs
scoped to the series when available. A compatible row stays held when its
IDs cannot establish that the viewing was different.

AniList, MyAnimeList, and Kitsu can write an episode count that implies earlier
episodes were watched. Live, manual, and household progress sends check the
proposed count against excluded episodes before writing. A comparable anime
catalog ID can distinguish an unrelated release. Legacy exclusions with
insufficient identification can hold progress when the app cannot establish a
safe episode bound. Ratings and independently eligible per-episode history
use their existing checks.

Dashboard activity and pagination, CSV and JSON exports, analytics summaries,
OmniWrapped, weekly digests, and the activity file in backup downloads project
the same current privacy decisions. Restored activity is checked when read.
Confirmed session references let a distinct eligible rewatch appear without
releasing a protected session. Legacy activity timestamps record when a row
was written, so a late row matching a protected session stays hidden when it
lacks confirmed session evidence. Local recovery data is retained.

The Webhook Inspector and automation review queue also check current
protection before showing retained viewing records. The Inspector applies
the check before its result limit and refreshes before opening, copying, or
testing a payload. A protected review is omitted from the queue and direct
resolution requests receive the same response as an absent review.

The application log viewer and backed-up log archives omit whole records,
including continuation lines, whose timestamps fall within a pause or an
observed private playback interval. The filter uses whole seconds because
older archives record timestamps at that precision. This can withhold
unrelated diagnostics in those intervals. With incomplete protection coverage,
the app withholds log records from disclosures and keeps the local archive.
Plain-text records outside the known intervals carry too little evidence to
associate delayed diagnostics with a particular viewing. Operator access to
local archive files and system journals is outside this disclosure filter.

The I4 control slice exposes admin-only global controls and local-account
personal controls. Members can pause and resume only their own verified media
identity scope and skip their own active Jellyfin or Emby session. Plex can be
skipped only as a possible player/item match, with the repeated-item privacy
tradeoff shown before selection. Mutations require CSRF validation and create
bounded audit entries without media details. Personal pause activation
requires at least one verified dashboard-to-media-server binding.
Members can end their own active pause after unlinking their last profile.
Previously protected playback stays private.
Listing or skipping personal playback requires both the recorded owner and
the current verified binding to match the signed-in account. If a binding
moves, the existing playback selection becomes unavailable for personal skip.
Disabled dashboard accounts retain their bindings. If another enabled account
claims one, the disabled account can be re-enabled once the conflict is cleared.

The Incognito dialog and the admin recovery report distinguish an active
pause, incomplete restore coverage, and an unavailable protection database.
Ending a pause leaves a coverage hold in effect. When a personal pause holds some viewing, the admin
dialog reports the hold without identifying the account and continues to
offer playback that passes the server's privacy checks.
While the dialog is open, the playback list refreshes with the status poll.
If the selected playback disappears, choose another session before skipping.
If the server rejects a stale skip selection, the dialog refreshes immediately.
A new occurrence receives a fresh selection ID when a server reuses the same
playback identifiers. The skip transaction checks that the selection still
identifies the open occurrence.

Restore preview explains
when additive restore will preserve an existing hold, and backup or apply
restore requires access to the live protection database. The first successful
initialization writes an owner-only marker alongside the store. If the
database goes missing or is replaced by an empty file, startup keeps viewing
writes held as long as that marker remains. Return the original database or
a known-good recovery copy before restarting. Loss of the whole data
directory also removes the marker.
Once a restore applies its Incognito changes, it removes the existing
Letterboxd CSV before restoring queue data. A later restore failure leaves
the old projection unavailable. A successful restore regenerates an existing
projection using the merged protections and restored diary.

The Incognito dashboard can skip active Jellyfin and Emby playback when the
source reports a server, account, session, and matching native item ID. It can
also skip a selected current Plex player/item match, which remains possible
evidence because Plex webhooks do not provide a session ID. The request
rechecks current playback, commits a private decision, and removes it from Now
Playing without sending a tracker stop. Because Plex cannot distinguish a
later replay of that item on that player, the private decision can hold that
replay too. This action is private-only; the app never treats a possible Plex
match as grounds to allow history. Household routing currently uses profile
labels and does not establish account ownership.

Active playback that may have overlapped a pause is hidden from the dashboard
and playback API. While the matching playback snapshot remains in memory,
the same check holds heartbeats and late viewing events after resume, even
for older players without confirmed session IDs. The local observation time
used for this check does not establish when a provider history entry occurred.
The recently finished playback card and playback API reuse this check against
the retained source observation, so a later session skip or coverage change
also removes the finished item from those views, while a watch that closed
cleanly before a later pause (`PlaybackStop` / `playback.stop` for confirmed
Jellyfin/Emby sessions or `media.stop` for a scoped Plex player/item match)
remains visible during and after the pause unless replayed during a pause.

A confirmed Jellyfin or Emby playback stop closes the matching session and
native item in the same transaction that reads its Incognito decision.
This preserves completed eligible viewings through a later pause and keeps
private decisions sticky when their stop arrives. A Plex `media.stop` similarly
bounds an allowed `possible` player/item match so a later pause does not
retroactively convert prior completed Plex watches; any subsequent replay on
that player re-evaluates pauses and refreshes ownership, while `private` and
`ambiguous` decisions remain sticky. A progress or watched
notification alone does not close the session. Receipt time bounds the
observed stop without supplying a watch timestamp to reconciliation.

A Jellyfin or Emby playback-start webhook with a timezone-qualified server
timestamp can establish a confirmed session began after resume or expiry.
The app uses Jellyfin's `UtcTimestamp` or `Timestamp` and Emby's `Date` on
start events. Progress, completion, and receipt times cannot establish the
start. If a server reports a start up to one second ahead of the app clock,
Incognito checks the earliest plausible start in that interval. Without
an upstream start timestamp, a live native start on a new session or
player/item match can resume tracking after the applicable pause ends. A
reported position past the first five seconds disqualifies this fallback.
This is a local observation. The app cannot tell when an untimestamped
start webhook was originally emitted. An earlier protected decision for
that identity remains sticky. Completion-only webhooks and replayed payloads
cannot establish a fresh start through this fallback.
A pause resumed at its start time covers no interval. Decisions already marked
private or ambiguous when that pause was activated remain protected.
A completion without session identity is also checked against saved viewing
exclusions after resume, including when no active playback remains.
A production-runtime test verifies this hold after restart and restore of a
backup taken before the pause. A duplicate private completion produces no
tracker requests or Inspector entry. The same media from another verified
household member and a later timestamped rewatch from the original member
still reach both mocked trackers, Trakt and Simkl.
Restoring a legacy archive without the protection database then holds even
that member's new viewing after restart. The status reports incomplete
coverage, and both tracker request counts stay unchanged.

Manual playback and mark-watched requests check saved exclusions because
they have no upstream session or verified occurrence time. Dashboard
history retries check the catalog identity in their original payload. A
matching protected item stays held after resume, and a queued hold spends
no retry attempt. Explicit history removal can still run.

An administrator can confirm a one-time override for one manual watched
action to one selected tracker that supports a direct viewing-history write,
with Co-Watch disabled. Letterboxd diary entries and CSV exports remain
subject to the saved viewing exclusions. The app rechecks active pause policy and audits the
requesting dashboard administrator and generic action before dispatch. The
audit entry omits media titles and IDs. Queue eligibility checks the stored
protection again. Starts, household fan-out,
retries, replay, and reconciliation cannot use it. The dashboard asks for
confirmation only when a saved exclusion is the reason the manual write was
held and the selected tracker supports the override. A rate-limited override
can leave a queued entry. The queue holds that entry under the original
Incognito decision without spending a retry attempt. Override attempts omit
viewing notifications and tracker failure alerts.

Co-Watch regression tests send a Jellyfin webhook through a household rule
with two recipients. A personal pause blocks both deliveries for the
original viewer, including when it starts during the primary tracker write
and the viewing is still open. If the server already confirmed the viewing
ended before the pause took effect, household delivery stays eligible.
An independent viewing by another member can still reach both recipients.

Media servers differ in their watch-time evidence. Some expose a last-viewed
timestamp; aggregate-only watched flags do not. When an aggregate row matches
a protected canonical item but has no occurrence time, the app holds it.
When source and protected records have no shared canonical ID namespace, the
app cannot prove item-level equivalence; it fails closed for saved rows when
protection exists. A differing ID in a shared namespace can distinguish an
unrelated item. These conservative holds can delay a legitimate rewatch until
the provider supplies a comparable ID or distinct timestamped record. User-facing
personal account scope is resolved only through verified media-server bindings.

## I1 persistence and identity contract

- Use a dedicated, application-owned SQLite store with a versioned schema,
  restricted permissions, and the existing injected UTC clock. Store pause
  intervals, sticky session decisions, and minimal historical protection
  evidence. Keep explicit allow and close decisions distinguishable from
  absent or ambiguous evidence. Omit display titles, paths, credentials,
  and raw webhook payloads from this store.
- Scope a confirmed playback session to upstream service, server instance,
  upstream account, and session ID. Keep this identity separate from the local
  owner, destination tracker profile, and media identity. A different native
  item reported under the same session ID receives its own decision. Associate personal
  scope only through a verified ownership binding. Local accounts can link
  Jellyfin/Emby by server authentication or Plex through Plex PIN authorization
  plus configured-server access verification. Jellyfin and Emby linking uses
  a fresh temporary session, closes it before saving the binding, and limits
  sign-in attempts per dashboard account. Plex PINs expire locally after the
  provider's reported lifetime, capped at 15 minutes. Expired PINs are
  discarded during linking requests. The dashboard username and
  standalone profile label are never treated as proof of upstream ownership.
  Personal controls require a local account session and CSRF validation.
- Jellyfin and Emby can supply `PlaySessionId` and upstream account and
  server identifiers. Plex supplies an upstream account, server, and player
  identifier, without a standard webhook session ID. Use a player and native
  item only as evidence of a possible match. A late webhook, concurrent
  player, or same-title rewatch with ambiguous occurrence stays held. Catalog
  IDs and season/episode coordinates identify media. Provider summary dates,
  receipt times, and queue times cannot establish original occurrence.
- Serialize pause and session updates in one store transaction. Assign pause
  and resume timestamps inside the write transaction. Use UTC
  half-open intervals beginning at activation and ending at expiry or resume.
  A viewing known to overlap a pause remains private after expiry, resume,
  or restart. Duplicate events keep protected decisions. If account linking
  changes, the current owner's pause can also hold the existing session. Preserve earlier
  completed eligible viewings and admit later distinct eligible viewings
  when the provider can represent them independently.
- Commit a private decision before acknowledging it or permitting related
  dispatch. Recheck the policy immediately before a provider request and at
  internal retries. Viewing notifications and viewing-related failure alerts
  recheck privacy before sending to each destination. A committed activation
  governs checks that follow it.
  A request already sent or admitted by the last check can still complete.
  Surface this boundary without claiming prior delivery was reversed.
- Use the existing backup manifest and restore validation paths with a
  separately versioned database payload. Preserve established protections
  during stale, partial, or legacy restore. Apply imported pause intervals to
  previously allowed sessions during the restore transaction. Restore keeps
  conflicting items separate and updates their saved activity references.
  Preview and apply validate pause and decision rows before merging. Restore
  uses the earliest start when both copies have one and keeps an uncertain
  start or open end when either copy lacks that evidence.
  When coverage cannot be proved, keep affected viewing writes held with
  redacted diagnostics. Database
  errors must fail closed for affected writes. Existing recovery operations
  and independent explicit actions retain their current authorization.

## Acceptance and rollout

| Phase | Required evidence |
| --- | --- |
| I1 | Default inactivity preserves ordinary tracking. Fake-clock tests cover timed and indefinite pauses, expiry and resume, duplicates and late decisions, personal and global isolation, concurrent mutations, store errors, restart, migration, and stale or legacy restore. |
| I2 | Exercise real ingestion and dispatch entry points with fake transports. Verify zero outbound requests and zero ordinary capture for excluded viewings, including a policy change during authentication or retry. Explicit history removal and unrelated ratings, collection, and watchlist actions keep their normal checks. |
| I3 | Exercise reconciliation in both directions, mirror, retry, household delivery, and diary export across pause, expiry, and restart. Distinguish an earlier verified watch and a later verified rewatch. Hold ambiguous provider summaries and preserve source watched state. |
| I4 | Verified Jellyfin, Emby, or Plex account binding; local-account-scoped personal pause, resume, and current playback skip; owner isolation; CSRF; audit redaction; browser and recovery coverage. Implemented. |
| I5 | Verify privacy behavior through restore, expiry, resume, and account-binding changes. Keep personal pause decisions sticky and preserve later eligible viewings for other owners. |
| I6 | Define and implement broader decision-resolution controls only after the provider contract matrix covers reliable session and occurrence evidence. |

I1 adds storage and domain behavior behind the existing default. I4 adds both
global admin and verified personal controls. I5 continues hardening restore and
identity-change behavior.

Gate D includes the one-time administrator override in the first Incognito
release. It applies to one explicitly confirmed watch on one tracker that
accepts a direct history write, with Co-Watch disabled. Active pauses continue to block the write, and
confirmed overrides are audited before dispatch. Live provider acceptance
remains open before release.

### Rollback and recovery

1. Before switching builds, block incoming webhooks and dashboard writes.
   Stop the Omniscrobble service and any operator-run jobs that write viewing
   history. Use the stop procedure for your installation in the
   [deployment guide](../DEPLOYMENT.md). Keep any build that cannot enforce
   Incognito disconnected from the protected data and provider accounts.
2. Preserve the stopped data volume, including `data/incognito.db`, its
   initialization marker, and the dashboard account bindings. An application
   backup contains a consistent SQLite snapshot and account data. Keep the
   stopped volume copy as well so it retains the initialization marker and any
   SQLite sidecar files. Store both copies as private recovery data.
3. Bring up a compatible build in isolation and check **System → Setup and
   recovery checks → Incognito protection** before reconnecting write paths.
   If the database is missing or unreadable, recover the original stopped
   volume or use a current, known-good recovery copy with the service stopped.
   The live database must be readable before the app can apply an archive.
   Use restore preview and review its coverage warnings before applying.
   A stale copy alone cannot establish protection for viewings after its
   snapshot. Keep writes stopped if that coverage cannot be established.
4. Rehearse with synthetic media and mock trackers on the isolated volume.
   Verify that a known private completion produces no tracker write after
   restart. Verify that an independently eligible viewing can still write.
   Check that an archive without Incognito data leaves protection held.
   Reconnect webhooks, dashboard writes, and background jobs only once the
   compatible build and recovered state pass these checks.

### Live provider acceptance

The mocked Plex PIN test covers pending authorization, rejection when the
account cannot access the configured server, and successful binding without
persisting the PIN or access token. The Simkl dispatch test activates
Incognito during an in-flight stop and confirms the subsequent history
request is withheld.

Use dedicated media and tracker accounts and an isolated application data
volume after the maintainer authorizes live writes. Record the build, server
and tracker versions, the observed results, and any unavailable capability.
Use redacted fixture labels in the release evidence.

| Check | Evidence to record |
| --- | --- |
| Plex identity and protection | Verify the linked account against the configured server. Record whether the actual webhook supplies account, server, player, and item identifiers. Verify the result of a possible player/item skip and document any hold on a repeat of that item on the same player. |
| Trakt and Simkl delivery | Confirm a normal test viewing reaches the enabled test tracker, then confirm a protected viewing adds no history after resume, restart, or reconciliation. Repeat for each tracker using an independently identifiable normal viewing as the positive control. |
| Ambiguous evidence | Record which providers omit session or occurrence evidence and confirm the app holds the ambiguous write. Record any replay or reconciliation surface that could not be exercised. |

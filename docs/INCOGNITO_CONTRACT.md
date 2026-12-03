# Incognito readiness contract

I0 records the implementation boundary for Incognito. Gate C passed on
`74d38d6`. The code-quality branch contains the shared policy and typed
operation context. The Incognito state store and enforcement belong to the
feature phases below. [Gate C verification](INCOGNITO_READINESS.md)

## Write and disclosure paths

| Path | Current boundary | Incognito contract |
| --- | --- | --- |
| Plex, Jellyfin, Emby, and standalone ingestion | The ingestion and media-event handlers check admission before capturing observation details. | I2 checks the viewer and the viewing before debugger capture, playback state, logs, activity, notification, or dispatch. Preserve existing explicit rating and acquisition behavior. |
| Trakt and Simkl playback, history, and heartbeat | Runtime dispatch checks the selected client's policy. Both clients recheck before sends and retries. Heartbeat evaluates the current playback snapshot. | I2 checks again before each send, including after account lookup, authentication, or backoff. A stop can write history. Suppressing heartbeat must never send an automatic stop to end a private session. |
| Anime trackers, Serializd, and Letterboxd logging | The coordinator checks history and progress eligibility. Anime trackers can receive cumulative progress; Letterboxd diary writes are local before export. | I2 suppresses private viewing writes. I3 holds cumulative progress when a later eligible episode would imply completion of earlier private episodes. Keep independent ratings and list actions eligible under their existing rules. |
| Manual dashboard actions and Co-Watch | Explicit actions set a private marker that bypasses the optional occurrence guard. Automatic household delivery checks recipient routing and source media policy. | I2 distinguishes explicit history removal from history creation. Manual start, mark-watched, and Co-Watch history creation must respect Incognito by default. I3 owns any narrowly scoped, authorized, auditable override. Automatic fan-out uses the original viewer even when a different tracker account receives the write. |
| Webhook replay, automation review, and test webhook | Replay and approval re-enter media processing. The admin test webhook can send Trakt history and builds its own policy. The standalone simulator can send directly to Trakt as an operator tool. | I2 retains original provenance for replay and review and routes the server's test send through the shared policy or keeps it simulation-only. Document the direct simulator and other independent clients outside the app's enforcement boundary. |
| Offline queue | Queue schema v3 retains source facts separately from destination routing. Automatic drain rechecks the shared policy. | I2 and I3 check before enqueue and before each replay attempt. Keep privacy-held work separate from delivery uncertainty. Confirmation of a potential duplicate cannot supply viewing evidence. |
| Server reconciliation, mirroring, cross-tracker sync, and cloud jobs | Preview and execution use current rules. The optional guard can hold aggregate discrepancies whose source lacks an original viewing. Mirroring rechecks after finding the destination item. | I3 holds ambiguous writes in both directions, including cached previews and scheduled runs. Preserve source watched state, existing provider history, and independently verified later watches. |
| Diary feed, CSV, analytics, logs, digests, and recovery | Diary admission filters rows. Previously marked bypasses are filtered from activity and log disclosure. Restore can retain raw diary and queue evidence for recovery. | I2 prevents private detail capture. I3 and I5 check current disclosure and recovery sources, including restored data. Keep protection records restricted and omit private content from ordinary status, logs, and exports. |

Use `EligibilityPolicy` for admission and execution. The Incognito domain
provides the viewing decision through the shared policy. It owns neither
tracker permissions nor provider request mapping. Site-wide configuration
and destination pause settings remain in their existing services.

## I1 persistence and identity contract

- Use a dedicated, application-owned SQLite store with a versioned schema,
  restricted permissions, and the existing injected UTC clock. Store pause
  intervals, sticky session decisions, and minimal historical protection
  evidence. Keep explicit allow and close decisions distinguishable from
  absent or ambiguous evidence. Omit display titles, paths, credentials,
  and raw webhook payloads from this store.
- Scope a confirmed playback session to upstream service, server instance,
  upstream account, and session ID. Keep this identity separate from the local
  owner, destination tracker profile, and media identity. Associate personal
  scope only through a verified ownership binding. The dashboard username and
  the standalone profile label are display or routing information. Before
  shipping personal controls, I4 and I5 must verify stable account bindings
  and reconcile member mutation permissions with `AGENTS.md`.
- Jellyfin and Emby can supply `PlaySessionId` and upstream account and
  server identifiers. Plex supplies an upstream account, server, and player
  identifier, without a standard webhook session ID. Use a player and native
  item only as evidence of a possible match. A late webhook, concurrent
  player, or same-title rewatch with ambiguous occurrence stays held. Catalog
  IDs and season/episode coordinates identify media. Provider summary dates,
  receipt times, and queue times cannot establish original occurrence.
- Serialize pause and session updates in one store transaction. Use UTC
  half-open intervals beginning at activation and ending at expiry or resume.
  A viewing known to overlap a pause remains private after expiry, resume,
  or restart. Duplicate events keep the existing decision. Preserve earlier
  completed eligible viewings and admit later distinct eligible viewings
  when the provider can represent them independently.
- Commit a private decision before acknowledging it or permitting related
  dispatch. Recheck the policy immediately before a provider request and at
  internal retries. A committed activation governs checks that follow it.
  A request already sent or admitted by the last check can still complete.
  Surface this boundary without claiming prior delivery was reversed.
- Use the existing backup manifest and restore validation paths with a
  separately versioned database payload. Preserve established protections
  during stale, partial, or legacy restore. When coverage cannot be proved,
  keep affected viewing writes held with redacted diagnostics. Database
  errors must fail closed for affected writes. Existing recovery operations
  and independent explicit actions retain their current authorization.

## Acceptance and rollout

| Phase | Required evidence |
| --- | --- |
| I1 | Default inactivity preserves ordinary tracking. Fake-clock tests cover timed and indefinite pauses, expiry and resume, duplicates and late decisions, personal and global isolation, concurrent mutations, store errors, restart, migration, and stale or legacy restore. |
| I2 | Exercise real ingestion and dispatch entry points with fake transports. Verify zero outbound requests and zero ordinary capture for excluded viewings, including a policy change during authentication or retry. Explicit history removal and unrelated ratings, collection, and watchlist actions keep their normal checks. |
| I3 | Exercise reconciliation in both directions, mirror, retry, household delivery, and diary export across pause, expiry, and restart. Distinguish an earlier verified watch and a later verified rewatch. Hold ambiguous provider summaries and preserve source watched state. |
| I4–I6 | Verify authorization, CSRF, personal and global scope, privacy-safe rendering, browser behavior, and recovery. Run the complete suite and provider contract matrix before making controls available. |

I1 adds storage and domain behavior behind the existing default. Feature
controls are ready for rollout only after end-to-end retroactive protection,
privacy verification, and the feature acceptance gate. During rollback,
pause affected reconciliation and retry workers until a compatible build
can read the protection store. An older application can backfill viewing
history if it runs without these checks.

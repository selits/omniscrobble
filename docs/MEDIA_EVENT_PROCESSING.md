# CQ-014 — Media Event Processing and Ingestion

**Status: In review; implementation complete on `chore/code-quality-baseline`.**
CQ3 remains In progress. Subsequent CQ-015 work is recorded in
[Manual workflows](MANUAL_SCROBBLE_WORKFLOWS.md); the measurements here retain the
CQ-014 snapshot.
No commit, push, release or GitHub matrix execution is claimed. Incognito has not
started; Gate C remains closed until the separate readiness review after CQ5.

## Component boundaries

`app/services/media_events.py` defines `MediaEventProcessor` over explicit service
references, owned counters and typed activity/dispatch callbacks. It imports no
production controller or HTTP framework. Echo suppression, media filters, ordered
automation, account/default fallback, playback transitions, watched thresholds,
Trakt delivery, retry queue linkage and activity/household/tracker/mirror delivery
now execute here. Existing services and delivery helpers remain in use; this does
not introduce another policy engine or tracker registry.

`app/routes/ingestion.py` defines the HTTP ingestion handlers and the unchanged
standalone request model. It owns secret verification, decoding, disabled-server
bypass, native parser calls and inspector status updates. The Plex, Jellyfin and
Emby HTTP workflows were compared before sharing their equivalent control flow.
Server, parser, metrics endpoint and canonical inspector path remain explicit.
The standalone adapter keeps its separate action/identity/media normalization.
Live ingestion and debugger replay share that normalization. The production
observation policy applies current media rules before inspector capture and
before the normalized processor creates activity or dispatches work. Denied
viewings retain only the HTTP request count and generic response.

`ProductionRuntime` retains route declarations and thin compatibility delegates.
For each invocation it binds its current owned services and callbacks into these
stateless components. No clients, stores, tasks or persistent state are created
by those bindings. This also preserves existing tests and callers that replace a
controller-owned service or dispatch callback. Approved automation review and
existing replay paths still reach the same normalized processor.

Activity persistence, statistics and some delivery callbacks remain in the
controller for later extraction. Sonarr and Radarr retain their distinct collection
workflows; they do not run through the normalized playback policy. Their existing
secret checks delegate to the extracted authentication boundary. GET information
handlers and route declarations remain later CQ work. Manual playback/history
workflows are now extracted in CQ-015, while ratings reuse the normalized processor.
CQ-014 did not complete CQ3 or later synchronization eligibility work. CQ-022
subsequently integrated shared eligibility across live dispatch, queue replay,
household delivery, heartbeat, reconciliation, cross-tracker sync and mirror
writes; see [Shared eligibility](./ELIGIBILITY_POLICY.md).

## Preserved behavior

- Secret verification precedes disabled-listener bypass and body decoding for
  media-server requests. Query tokens retain precedence over header tokens.
  JSON, form `payload`/`data`, uploaded JSON and raw-body fallback remain supported.
- Native payload units and shapes remain server-specific. Plex usernames retain
  case-sensitive allowlist matching; Jellyfin and Emby retain their case-insensitive
  matching. Static/dynamic library exclusions merge without mutating configuration.
- Standalone action aliases, ID normalization, episode title fallback, configured
  default user and supplied user remain unchanged. Its normalized `server_type`
  retains the existing `plex` default. Payload validation still uses Pydantic with
  the same field coercion and legacy-field migration.
- Echo and media filters precede automation/account lookup. Suppress/review holds
  cannot reach outbound work. Review payloads omit raw payload and file/art URLs;
  administrator-approved review bypasses ordered automation while retaining media
  filters. Explicit automation routes still honor paused tracker destinations.
- Background secondary-tracker delivery rechecks media filters when its owned
  task begins, before dispatching to Simkl or anime trackers.
- Profile/default fallback, pause/stop deduplication, best known stop position,
  below-threshold upstream session cleanup and completed-watch history behavior
  remain unchanged. Queue records retain username, event identity and operation
  types. Existing source labels passed to mirroring remain unchanged.
- Dispatch tasks use the owning lifecycle. Inspector success/error outcomes and
  public status/error responses retain their existing behavior.

## Verification

The new HTTP and domain tests instantiate these components without building the
production app. The same 61 new cases also ran against captured pre-extraction
method bodies, demonstrating that the expectations describe existing behavior.
The extraction adds no runtime dependency, environment variable, persistence
format, SQL pragma, route or authorization rule.

Machine-readable results and tested source hashes are recorded in
`docs/baselines/cq3-events-2026-11-30/verification.json`.

| Check | Result |
| --- | --- |
| Python 3.12.3 complete suite, seed `20261130` | **659 passed, 2 intentional skips**, 224.49 seconds; all three browsers; external networking disabled |
| Python 3.14.10 non-browser suite, seed `0` | **568 passed**, 32.96 seconds, retry outside sandbox; source state metadata unchanged across both runs |
| Focused ingestion/event/existing contracts | **127 passed** |
| New cases against pre-extraction behavior | **61 passed**, same expectations also pass after extraction |
| Assertions | All **3,650** preexisting assertions retained; **77** new assertions |
| Coverage | **78.98% overall / 91.95% normalizer**; unchanged 76% / 90% floors |
| Extracted component coverage | **83.24%** event processor; **89.86%** ingestion |
| Scoped quality | Strict mypy: **13 files**; formatting: **28 files**; Ruff: **783 legacy / 0 new** |
| Build/documentation/secret checks | Markdown, actionlint, shell syntax and dashboard bundle pass; changed-file Gitleaks finds zero leaks |

The initial Python 3.14 run stalled after three completed cases in the sandbox
and was stopped after the replacement run passed. The same first four cases also
passed together inside the sandbox. The exact stall cause is unconfirmed; it did
not reproduce in the complete same-order run outside the sandbox. No source
`.env`, token or `data/` metadata changed during the observation window spanning
both runs. No individual-process rerun of every case is claimed.

Both browser skips intentionally delegate mobile emulation to Chromium; Firefox
and WebKit run their other browser cases. The complete suite retains the existing
Starlette TestClient/httpx deprecation warning.

The complete default-app and two-independent-app OpenAPI schemas match CQ0:
163 method/path operations, 140 paths and 43 schemas. README/API counts remain
accurate. Architecture/module manifests and scoped quality commands include the
new components and tests. Configuration documentation and `.env.example` need no
changes. Dashboard templates and demo-generation sources were unchanged by this
extraction; the generated bundle remains current.

GitHub matrix execution remains pending. Python 3.10, 3.11 and 3.13 have not been
run locally. Prior CQ2 individual-process and two-shuffle evidence remains
historical; it does not represent a rerun of every case individually for CQ-014.

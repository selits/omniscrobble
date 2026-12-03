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

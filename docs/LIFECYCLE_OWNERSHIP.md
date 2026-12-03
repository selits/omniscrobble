# CQ-013 — Lifecycle and HTTP Ownership

**Status: In review; implementation complete on `chore/code-quality-baseline`.**
CQ3 backend modularization has begun. CQ1–2 remain in review with their existing
local evidence. No commit, push, release or GitHub matrix execution is claimed.
The subsequent CQ-014 webhook/direct event processor extraction is recorded in
[Media event processing](MEDIA_EVENT_PROCESSING.md). These measurements retain
the CQ-013 snapshot. Incognito remains behind Gate C after CQ5.

## Ownership boundary

`app/lifecycle.py` defines `ApplicationLifecycle` without importing the production
controller, route modules or HTTP framework. It receives configuration, the
service graph, a logger and worker callbacks. Focused lifecycle tests build these
dependencies directly; they do not construct `ProductionRuntime`.

The component owns startup diagnostics, conditional worker registration,
startup reconciliation, dispatch references and shutdown. Existing queue,
reconciliation, heartbeat, digest, acquisition, partner refresh, token monitor and
cloud-sync loop bodies and intervals remain in the controller for subsequent
extraction. `ProductionRuntime` supplies those callbacks and delegates its lifespan,
`create_task()` and `aclose()` methods. Legacy worker status attributes read the
service graph registry instead of maintaining a second set of task references.

All workers, including startup reconciliation, register before startup proceeds.
Shutdown cancels the workers and pending dispatch tasks before awaiting them,
then delegates client and log cleanup to `ProductionServices.aclose()`. Startup
or context-body errors retain precedence over cleanup errors; a worker or close
failure otherwise propagates after cleanup. Duplicate lifespan entry is rejected
before it can close the active context's resources. Closed owners reject new tasks
and startup. Concurrent close callers share one shielded cleanup operation, so a
cancelled waiter does not cancel that cleanup. Later close calls are harmless,
including after a reported cleanup failure.

## CQ-023 task supervision

`ApplicationLifecycle` records each owned worker's start time, latest cycle
heartbeat, finish time, terminal status, and sanitized exception text. The admin
recovery snapshot uses that state to distinguish a failed worker from one that
was never started. Fixed-cycle workers are marked stale when their heartbeat
exceeds a conservative interval; reverse sync is excluded because it may wait
indefinitely for configuration changes. Unexpected worker exits are visible and
logged. Lifecycle-owned dispatch tasks also report pending, completed, cancelled
and failed counts, plus a sanitized recent failure in admin recovery. These
failures produce a one-hour warning; dispatches pending longer than five minutes
also warn. Queue draining and playback heartbeat use
bounded restarts after a failure occurs at least five seconds into a run; each
allows three restarts with increasing delays. Queue claims and heartbeat state
make those retries safe. Other workers are not restarted because they can fail
after partial writes; each needs its own idempotency and recovery contract.

The runtime supplies the same monotonic clock to supervision and recovery
diagnostics. Wall timestamps and restart waits use the app's clock and delay
provider. Duplicate worker registration is rejected, and shutdown cancels
restarts during backoff. A periodic worker that returns unexpectedly is logged
and recorded as completed. Returning after startup reconciliation is expected.
Focused lifecycle and recovery tests cover these transitions with a controlled
clock, including the warning thresholds and sanitized failure text. See
[the CQ4 contract report](SYNC_CONTRACTS.md) for verification results.

Heartbeat Trakt writes use the profile recorded on each playback session. If a
non-default profile is unauthenticated, its Trakt keep-alive is skipped rather
than sent through the primary account.

## HTTP client ownership

The service graph now provides the only shutdown client inventory. Its existing
lazy adapters create sessions on first use and preserve caller-owned sessions.
The user manager receives an explicit exclusion list for shared graph-owned
clients, including the primary Trakt client; it closes each remaining cached
client once, clears caches and propagates the first close error after attempting
the remaining clients. This removes the previous duplicate primary-client close.
An archive-close failure cannot replace an earlier client-close failure.

Strict typing also exposed a startup diagnostic reading `KitsuClient.username`;
the diagnostic now uses its actual `user_name` field. A configured-account
regression proves startup succeeds. No environment variable, persisted schema,
SQL pragma, route, authorization rule, media policy or worker schedule changes.

## Verification

Verification results are recorded in the accompanying machine-readable evidence
under `docs/baselines/cq3-lifecycle-2026-11-30/verification.json`.

| Check | Result |
| --- | --- |
| Python 3.12.3 complete suite, seed `20261130` | **598 passed, 2 intentional skips**, 218.74 seconds; Chromium, Firefox and WebKit; external networking disabled |
| Python 3.14.10 non-browser suite, seed `0` | **507 passed**, source state metadata unchanged |
| Focused lifecycle and existing startup/isolation/clock contracts | **65 passed**, including 18 new lifecycle cases |
| Existing assertion statements | All **3,610** retained; **40** new lifecycle assertions |
| Coverage | **78.41% overall / 91.95% normalizer**; unchanged 76% / 90% floors |
| Lifecycle module coverage | **88.08%** |
| Scoped quality | Strict mypy: **11 files**; formatting: **24 files**; Ruff: **783 legacy / 0 new** |
| Documentation, build and secret checks | Markdown, actionlint, shell syntax and dashboard bundle pass; changed-file Gitleaks scan finds zero leaks |

The two skips intentionally delegate mobile emulation to Chromium; Firefox and
WebKit still run their other browser cases.

The focused tests cover conditional worker selection, startup recovery settings,
overlapping lifespans, startup/body failures alongside client/archive failures,
worker errors, dispatch cancellation, cancelled close waiters, borrowed sessions,
failed task creation, shared client exclusions, cache aliases and configured
Kitsu diagnostics. Existing full-app startup and two-app isolation regressions
remain intact. CI and local format checks include the new module/test; strict
mypy includes the new lifecycle boundary.

The complete OpenAPI schemas for the default app and two independently configured
apps match CQ0: 163 method/path operations, 140 paths and 43 schemas. API counts in
README/API/architecture remain accurate. Configuration documentation and
`.env.example` need no changes. Dashboard templates and demo generation sources
were not changed by this extraction; the bundle consistency check still applies.

At the CQ-013 snapshot, the configured GitHub Python matrix remained pending;
local Python 3.10, 3.11 and 3.13 had not been exercised, and CQ-023 supervision
and health-status work was still future work. The later CQ-023 follow-up is
recorded above. Neither snapshot opens the Incognito readiness gate.

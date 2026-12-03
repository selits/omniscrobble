# CQ-016 — Recovery Diagnostics and Connection Tests

**Status: In review; implementation complete on `chore/code-quality-baseline`.**
CQ3 remains In progress. Subsequent CQ-017 work is recorded in
[Dashboard view data](DASHBOARD_VIEW_DATA.md); these measurements retain the
CQ-016 snapshot. No commit, push, release or GitHub matrix execution is claimed.
Incognito has not started; Gate C remains closed pending readiness after CQ5.

## Boundaries and compatibility

`app/services/recovery_diagnostics.py` defines `RecoveryDiagnostics` over explicit
configuration, settings, trackers, stores, compatibility, log/clock callbacks,
environment source metadata and the owning lifecycle's worker/task-state registry.
It shapes the existing public health response, delegates token-health cycles and produces
local configuration/recovery snapshots. It imports no HTTP framework or production
controller and constructs no resources.

The worker check reports running, failed, stopped, completed and never-started
states, plus the latest cycle heartbeat and age. Fixed-cycle workers with an
overdue heartbeat are marked stale; the event-driven reconciliation worker has
no staleness deadline. Failure text is sanitized by the lifecycle owner before
it reaches the admin snapshot. Queue draining and playback heartbeat use bounded
three-attempt restart policies; other workers require per-worker retry contracts.

Lifecycle-owned dispatch tasks have a separate snapshot with pending, completed,
cancelled and failed counts. A sanitized failure from the last hour sets a warning;
older failures remain visible with their age but do not keep the warning active.
The oldest pending dispatch age is also reported; an item older than five minutes
sets a warning.

`app/routes/recovery.py` now contains typed `RecoveryHandlers` for authorization
and active connection-test orchestration. Existing router paths, app-state bindings,
request model, summaries, descriptions and error responses remain compatible.
`ProductionRuntime` keeps thin delegates and binds current owned dependencies.
The router explicitly retains its original response-model policy while adding
Python return annotations, preserving the complete OpenAPI schema.

Snapshots remain local and read-only. Active probes run only after an explicit
admin request through existing media-server, acquisition, tracker and notification
handlers, preserving their HTTP transport ownership. Token-health cycles retain
their separate admin authorization. Unsupported integrations/channels are rejected
before callbacks. Removed notification configuration prevents sending a probe.

Result shaping retains the existing success rules for dictionary responses and
`JSONResponse`, updates the owning compatibility manager on completed checks and
omits upstream hosts, credentials and exception details from public test results.
HTTP/generic failures retain their redacted failure response. Tracker tests still
require enabled, connected/configured rows without an explicit failed status.

## Ownership corrections

Extraction exposed two stale ownership paths from the old global controller:

- Worker diagnostics looked up module globals and therefore missed per-app tasks.
  They now read the live app registry. The required heartbeat label also now
  matches the displayed `Scrobble Heartbeat Worker` label, so a stopped heartbeat
  contributes to warning status. Display labels and response keys are unchanged.
- Configuration-source inspection used the global crypto manager. It now uses
  `settings_mgr.crypto`, so encrypted files belonging to an app are correctly
  reported as runtime settings without loading a compatibility default. Source
  inspection failure logs omit exception details.

Two new regressions fail against the captured old methods and pass with these
corrections. The other 30 new cases pass against both implementations. These are
explicit behavior corrections; other classification and response contracts remain
unchanged. Read-only snapshots do not refresh tokens or create HTTP sessions.

## Verification

Independent component tests cover configuration findings/source precedence,
redaction, future queue bypass, worker ownership, encrypted settings, public health,
owned token checks, authorization, probe routing, tracker classifications, callback
failures and response shaping. Existing full-app, compatibility and transport tests
remain intact. No preexisting test file or assertion was changed.

Machine-readable results and tested source hashes are recorded in
`docs/baselines/cq3-recovery-2026-11-30/verification.json`.

| Check | Result |
| --- | --- |
| Python 3.12.3 complete suite, seed `20261130` | **723 passed, 2 intentional skips**, 223.01 seconds; all three browsers; external networking disabled |
| Python 3.14.10 non-browser suite, seed `0` | **632 passed**, 32.66 seconds, outside sandbox; source state metadata unchanged |
| Focused recovery/compatibility/ownership/transport contracts | **97 passed** |
| New tests | **32 passed**: 30 preserved-contract cases also pass against captured old bodies; 2 ownership regressions fail on old behavior and pass after correction |
| Assertions | All **3,777** preexisting assertions and test files unchanged; **27** new assertions |
| Coverage | **79.33% overall / 91.95% normalizer**; unchanged 76% / 90% floors |
| Component coverage | **94.44%** diagnostics; **97.33%** recovery HTTP |
| Scoped quality | Strict mypy: **17 files**; formatting: **34 files**; Ruff: **782 legacy / 0 new** |
| Documentation/build/secret checks | Markdown, actionlint, shell syntax and bundle pass; changed-file Gitleaks finds zero leaks |

The two skips delegate mobile emulation to Chromium. Firefox and WebKit run their
other cases. The existing Starlette TestClient/httpx deprecation warning remains.

The default app and two independently configured apps retain the complete CQ0
OpenAPI schema: 163 method/path operations, 140 paths and 43 schemas. Architecture,
quality commands and recovery documentation are synchronized. One existing Ruff
import-order diagnostic in the modified recovery router was resolved and removed
from the baseline; no new debt was accepted. No runtime dependency, environment
variable, persistence schema, SQL pragma or endpoint was added. Configuration
manuals and `.env.example` need no changes. Dashboard/demo sources were unchanged;
the generated bundle remains current.

GitHub Python matrix execution remains pending; local Python 3.10, 3.11 and 3.13
have not run. Prior CQ2 individual-process and two-shuffle evidence remains
historical. CQ-016 does not complete CQ3 or later task-supervision/privacy work.

# CQ-018 — Focused Operational HTTP Handlers

**Status: In review; implementation complete on `chore/code-quality-baseline`.**
CQ3 backend modularization is implemented and In review after this task. Subsequent
CQ-019 work is recorded in [Operation context](OPERATION_CONTEXT.md). These
measurements retain the CQ-018 snapshot. No commit, push, release or GitHub matrix
execution is claimed. Incognito has not started; Gate C remains closed until the
separate readiness review after CQ5.

## Boundaries

Five focused modules own 45 existing method/path registrations and 36 extracted
handler implementations. Each validates its required router bindings and receives
explicit owned state, services and callbacks:

| Module | Responsibility |
| --- | --- |
| `app/routes/activity.py` | Activity projections/pagination, clear/statistics, scoped playback and sanitized logs |
| `app/routes/queue.py` | Queue drain/clear/prune and activity-linked retry/error responses |
| `app/routes/settings.py` | Settings Hub updates/aliases, dynamic reconfiguration, notification tools and digest triggers |
| `app/routes/automation.py` | Rule evaluation/preview and review claims, decisions and approved dispatch |
| `app/routes/webhooks.py` | Webhook aliases/setup, distinct collection ingestion, inspector, replay and synthetic tests |

`app/routes/ingestion.py` retains its previously extracted media-server/player
HTTP processing. The webhook router binds those existing delegates alongside the
collection/tools handlers. Normalized policy/dispatch, queue recovery, settings
validation/persistence, notification routing and automation evaluation stay with
their existing services. No second policy engine, resource owner, queue worker or
service locator was introduced.

Ten request models move into their HTTP family and remain re-exported from
`app/runtime.py`. Runtime compatibility methods keep their existing signatures and
docstrings, binding current owned references on each invocation. These bindings
construct no clients, stores or tasks. Router response-model inference is
explicitly disabled for these existing endpoints, preserving their previous
OpenAPI contract while implementation methods gain return annotations.

## Preserved contracts

Activity retains public masking, member-only records and playback, administrative
metadata, pagination totals and demo shortcuts. Logs remain admin-only outside
the synthetic demo. State mutation still uses the owning event/statistics stores.

Retry retains per-event queue linkage, exact status/error classifications, strict
boolean duplicate-history confirmation and delivery attempt accounting. Queue
drain uses the owning clients, user manager and delivery callback. Optional prune
bodies retain their default and explicit-zero behavior. No uncertain history write
becomes automatically retryable.

Settings update the existing manager before reconfiguring owned clients, logs,
reconciliation and acquisition. Worker signals and cache invalidation remain
explicit callbacks. Authorization, masked/public response shape, demo shortcuts,
notification-test JSON errors and digest behavior are unchanged. Validation and
transaction/rollback remain with the existing settings manager.

Automation retains its unconditional admin gate, even in demo requests. Approval
claims and persists the original review event before yielding to dispatch. Errors
and cancellation restore pending status and propagate; repeat approval cannot
claim a non-pending event. Approved replay uses the normalized processor with the
existing automation bypass, retaining media filters and event linkage.

Webhook secret verification still precedes Sonarr/Radarr decoding. Those distinct
collection flows retain source-specific parsing, metrics, retry payloads,
statistics, activity and lifecycle-owned notifications. Inspector read/clear,
synthetic tests and replay retain their different authorization rules. Demo may
parse a dry run; actual replay dispatch always needs admin access. Synthetic
history submission remains explicitly opt-in. Future synchronization policy work
must cover these existing write paths as well as ordinary ingestion.

Thirty-five moved method bodies are structurally identical to the captured
CQ-017 implementation. Standalone replay uses equivalent Pydantic dictionary
validation to type its legacy inputs; the optional legacy user fallback retains
ordinary attribute-lookup behavior. The same independent tests pass against both
versions. No behavior correction or new authorization rule is claimed here.

## Verification

Machine-readable results and tested source hashes are recorded in
`docs/baselines/cq3-routes-2026-12-01/verification.json`.

| Check | Result |
| --- | --- |
| Python 3.12.3 complete suite, seed `20261130` | **822 passed, 2 intentional skips**, 230.01 seconds; all three browsers; external networking disabled |
| Python 3.14.10 non-browser suite, seed `0` | **731 passed**, 34.62 seconds, outside sandbox; source state metadata unchanged |
| Focused extraction/import-safety suite | **71 passed**: 67 independent handler cases, one compatibility-export regression and three import-safety cases |
| Same independent contracts against captured CQ-017 bodies | **67 passed**; captured runtime hash matches the prior verification record |
| Assertions | All **3,860** previous assertions and test files unchanged; **66** new assertions |
| Coverage | **80.17% overall / 91.95% normalizer**; unchanged 76% / 90% floors |
| Scoped quality | Strict mypy: **24 files**; formatting: **43 files**; Ruff: **782 legacy / 0 new** |
| Documentation/build/security | Markdown, actionlint, shell syntax, bundle and source/history secret checks pass |

A fresh AST recount finds 3,860 preexisting assertion statements, two more than
the preceding report's arithmetic total of 3,858. All preexisting test files
match their recorded hashes; this corrects the inventory count without changing
any existing test. The final count is 3,926 including the 66 new statements.

Extracted component statement coverage: activity **98.84%**; queue **100.00%**; settings **94.87%**; automation **93.33%**; webhooks **90.48%**.

Both skips intentionally delegate mobile emulation to Chromium; Firefox and
WebKit execute their other browser cases. The existing Starlette TestClient/httpx
deprecation warning remains. The matching Playwright 1.63.0 container reuses the
previous task's constrained Python environment. Earlier collections before the
final compatibility-export regression passed 821 / 2 full and 730 non-browser;
the final results above include the delivered source and added regression.

Default and two independent apps retain the complete CQ0 OpenAPI schema: 163
method/path operations, 140 paths and 43 schemas. API authorization, request
validation and response contracts require no new endpoint documentation. The
architecture/route map, directory manifest, README and quality commands are
synchronized. No environment variable, runtime dependency, persisted format or SQL
pragma was introduced; configuration manuals and `.env.example` need no changes.
Dashboard/demo/asset sources were unchanged during this task; the full suite
verifies static-demo generation and checked-in CSS/JavaScript asset parity.

CQ3's local criteria are met: focused components are testable without production
app assembly, complete API schemas match and authorization/account/demo contracts
pass. CQ3 is implemented and **In review**, with CQ4/CQ-019 Ready. This does not
mark publication review or the unrun GitHub matrix Verified. Python 3.10, 3.11 and
3.13 remain untested locally. The runtime remains about 4.3k lines, above its
indicative intermediate target; backup/watch-list/household/analytics orchestration
and worker loop bodies remain explicit responsibilities. Later operation, policy,
supervision, reconciliation and frontend tasks still remain. No claim of whole
controller completion or Incognito readiness is made.

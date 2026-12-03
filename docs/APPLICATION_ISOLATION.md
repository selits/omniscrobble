# CQ2 — Application Construction and Test Isolation

**Status: In review; CQ2 implementation complete.** Application construction,
owned state, fixture isolation, clocks, transports and async delays are implemented
and verified locally on `chore/code-quality-baseline`. Local Gate B criteria are
met. GitHub matrix execution remains pending; no commit, push or release has been
made. CQ3 has now begun with the lifecycle extraction described in
[Lifecycle ownership](LIFECYCLE_OWNERSHIP.md); the measurements below record the
CQ2 snapshot, before that extraction.

## Construction and compatibility

- `app/application.py` retains the import-safe HTTP infrastructure constructor:
  explicit configuration, service references, selected routers, lifespan and the
  existing proxy/security/cache middleware. Bare imports do not load production
  configuration or initialize stores/clients.
- Its lazy `create_production_app(config, services=None, version=..., clock=...,
  monotonic=...)` constructor assembles every production route. When services are
  constructed, resolved configuration values are copied, including mutable lists.
  Supply distinct runtime paths for independent apps. An injected service graph
  must belong to that app and match its configuration and clock.
- `app/composition.py` builds core services with owned settings, encryption,
  tracker/media clients, accounts, partner tokens, queue, household rules,
  acquisition, reconciliation, notifications and related stores.
- `app/runtime.py` contains `ProductionRuntime`: 198 legacy handlers/helpers moved
  onto explicit instance dependencies. Activity/history, statistics, metrics,
  profile cache, unlock attempts, previews, handlers and workers belong to it.
  Request models, route paths/methods, authorization and OpenAPI schemas remain
  unchanged, including decorator alias registration order.
- `app/main.py` explicitly loads dotenv, constructs the default runtime and keeps the release version and
  legacy read imports. New handlers never resolve services through that module.
  Tests patch `app.state.runtime` or injected services. The root `main.py` service
  entrypoint still exposes the same default ASGI app.
- Dashboard rendering and token-health monitoring use their owning settings,
  configuration and caches. Demo analytics use the app's analytics dependency;
  synthetic partner labels stay generic.

The controller remains a large legacy implementation. Moving ownership does not
complete the planned domain decomposition or establish whole-application strict
typing. Service-module compatibility attributes now initialize lazily when
explicitly requested. Production construction injects dependencies directly;
importing library modules alone neither constructs clients/stores nor loads dotenv.
`app.config.Config` resolves process-environment defaults on import.
`Config.load_environment()` deliberately loads dotenv at default ASGI/auth startup;
`Config.ensure_environment()` initializes legacy access once, preserving later live
settings. The default entrypoint binds compatibility attributes to its runtime.
Programmatic callers supply resolved configuration and independent storage paths.
Four controlled environment comparisons preserve all prior resolved public values;
no environment names, defaults or precedence rules changed.

## Construction failure cleanup

`app/resources.py` provides a strictly typed construction scope. Registered
synchronous resources transfer to the completed object on success. On failure,
all callbacks run and the original error propagates even if a close fails. The
cleanup diagnostic contains no exception details or private configuration.

The complete factory and core graph construct no `httpx.AsyncClient` or background
task. Simkl, AniList and MyAnimeList now join the other clients in creating their
owned HTTP sessions on first use. Sessions are reused; closing an unused tracker
creates no session. Injected HTTP sessions remain their caller's responsibility.
A replacement created after an injected session closes belongs to the tracker.

Log construction tracks the buffer, archive handler and raw descriptor until each
transfers ownership. Partial setup restores root handlers, access filters and log
level. A late service or controller failure closes owned logging resources. Normal
log shutdown also attempts both handlers if one close raises.

Controller assembly publishes activity and task-factory bindings only after every
route and middleware registers successfully. If the caller supplied a graph, a
failed controller leaves its clients, workers, activity and task factories with
the caller; final archive size/count values are restored on failure. The same
graph can be retried. Tests verify that another running app remains available.
Rollback closes resources; it does not undo persistence writes or remove files
initialized during the attempt. After successful construction, normal ASGI
lifespan or `await runtime.aclose()` owns async task/client cleanup.

## Tasks, clocks and logs

Workers are registered as they start, including startup reconciliation. Cleanup
cancels every owned task before awaiting it and attempts every client close.
Startup failures, context-body exceptions, failed workers and failed closes are
covered; original startup/body errors are preserved and other cleanup failures
propagate. `ProductionServices.aclose()` closes its own graph, and
`ProductionRuntime.aclose()` now delegates dispatch/worker cleanup to
`ApplicationLifecycle`, which then closes the service graph. See the subsequent
[CQ-013 report](LIFECYCLE_OWNERSHIP.md) for the extracted ownership boundary.

Runtime dispatch, activity delivery, multi-tracker alerts and cross-sync jobs use
the runtime task owner. Child tasks carry its log context. Closing one app leaves
another app's workers and HTTP clients running.

`app/clocks.py` defines the strict epoch-seconds callable boundary and a stateless
system default. The explicit app clock now reaches account sessions/login
throttling/audits, queue timestamps/leases/retention, activity/debug history,
watch-list dates, automation windows, analytics/digests, reconciliation telemetry,
cloud schedules and synthetic demo dates. Trakt token status/OAuth timestamps and
HTTP-date Retry-After, Simkl timestamps, acquisition-client cache TTLs and
Letterboxd diary dates share that time source. Partner Trakt/Simkl clients receive
it through their user manager.

Playback, echo expiry, notification cooldowns and token-health monitoring retain
their existing clock inputs. A playback stop-path estimate now passes the owning
clock instead of falling back to system time. Acquisition's runtime configuration
cache retains its separate monotonic clock. UTC/local formatting, persistence
formats and default system-time behavior are preserved. Standard logging uses
LogRecord timestamps; the standalone position helper still accepts explicit `now`.

Ten new deterministic cases cover HTTP session expiry at the exact deadline,
login throttle/audit timing, history-versus-safe queue lease recovery and retention,
activity/watch-list/debug dates, synchronization durations/schedules, rolling
analytics/digest windows, automation time zones, client cache expiry, partner token
refresh and date-form Retry-After. They advance an owned fake clock without
elapsed-time waits. Existing lease regressions now advance time rather than edit
SQLite claim timestamps; loop-expiry tests no longer sleep. Applicable dispatch
checks await owned task chains through `drain_runtime_tasks`. I/O factories and
async delays are covered by the transport/delay ownership checks below.

`app/services/log_context.py` supplies typed context ownership. HTTP handling,
streaming responses and child tasks keep that context active; log handlers filter
records before writing their buffers and private archives. A stateless Uvicorn
access filter selects the current owner's sanitizer. Query/header secrets and
Bearer tokens retain redaction.

Dashboard live log reads use the app's buffer; its archive stays in owned storage. `auto` and
`journalctl` requests return `app_buffer`: a process-wide journal can contain
another app's private records. Operators can read it outside the dashboard;
the standalone journal reader remains supported.

## Transport and delay ownership

`app/transports.py` defines `TransportFactory`, a callable returning a fresh
`httpx.AsyncBaseTransport` for an outbound session. `create_production_app` and
`build_services` propagate it through primary/partner trackers, media servers,
acquisition, notifications, resolver/coordinator fallbacks and temporary connection
probes. Constructing and closing an unused graph invokes no transport factory and
creates no HTTP session. First use opens a session; later operations reuse it.
Closing its owner closes the used transport once. Factory failure propagates at
first use and a later attempt can retry.

A supplied HTTP client takes precedence and remains caller-owned, including Trakt.
Kitsu, TMDb, Serializd and MDBList retain direct `transport=` compatibility with
lazy, owned sessions; their previously unclosed internally created sessions now
close normally. Temporary connection-test clients close after use. A fallback Plex
probe uses the bridge's configuration and closes its temporary session; a borrowed
Plex client stays with its caller. Existing graph providers are inherited when
runtime I/O arguments are omitted.

`app.clocks.Sleep` accepts seconds and returns an awaitable. Its stateless default
preserves ordinary `asyncio.sleep` behavior. Trakt backoff, TMDb pacing, startup
warmup, simulated work and worker loops receive the owning delay. Reconciliation
configuration waits race an event against that delay and cancel/drain both child
waits on signal, timeout, cancellation or error. HTTPX request timeouts and the
standalone journal-reader process timeout keep their existing behavior.

Fifty-one additional I/O cases verify 21 owned client paths, 14 borrowed-client
constructors, four direct-transport adapters, unused construction, real HTTP
429/backoff and 401/refresh, controlled/cancelled startup, temporary probes, worker
shutdown and every signal/deadline outcome. Complete-app coexistence now uses the
public factory; the legacy backoff regression injects its delay instead of patching
process-wide sleep. No default success transport or external-network allowlist
was added.

## Test bootstrap and owned runtimes

`tests/conftest.py` configures safety before collection imports the application:

1. Rejects a process with pre-imported application configuration or the default app.
2. Clears application environment keys and disables dotenv loading.
3. Redirects bootstrap configuration paths into session temporary storage. The
   module-level `app.config.BASE_DIR` remains the source root for structural checks.
4. Rejects external DNS/TCP calls and fails teardown even if a handler swallowed
   the blocked exception. Local test IPC remains available.
5. Supplies an async `runtime` fixture: a complete production app with copied
   configuration, independent paths below that test's `tmp_path`, and owned state,
   clients, logs and tasks. Teardown awaits `runtime.aclose()`.
6. Restores process patches/environment and removes bootstrap storage at shutdown.

The settings adapter that patched every default-app consumer has been removed.
`isolated_settings` returns the fixture's manager directly. Integration and browser
request tests use `runtime.app` and patch that runtime or injected services. Pure
helpers/models use explicit imports; `tests/helpers.py` no longer imports the
production entrypoint or service singletons. Tests use function event loops, so
async fixture creation, execution and cleanup share a loop.

The fresh-process bootstrap probe runs two parameterized cases beside synthetic
source state. Each starts with empty history, statistics, queue, credentials and
listener settings. Configuration lists are independent. Teardown checks observe
closed HTTP sessions, cancelled tasks and closed archive streams. Source dotenv,
tokens and settings remain unchanged. Separate default-entrypoint tests retain
compatibility assertions and cleanup; building another graph must not rebind
those default exports.

All 3,560 pre-existing Python assertion statements remain (including the original
3,513 and 47 clock assertions), alongside 50 new I/O assertion statements. Incidental metadata/profile
calls retain explicit mocks, and provider behavior retains transport fixtures. No
broad fallback success transport or network-attempt allowlist was introduced.
Fresh-process pytest remains the supported entry point.

`--test-order-seed=<integer>` shuffles the entire collected suite reproducibly,
including browser and parameterized cases. Normal collection order remains the
default. CI uses seed `20261130`; the local quality runner uses seed `0`.

## Verification

| Check | Result |
| --- | --- |
| Python 3.12.3 full suite, Chromium/Firefox/WebKit | **580 passed, 2 intentional skips**, seed `0`, 240.73 seconds |
| Second full shuffle, seed `20261130` | **580 passed, 2 intentional skips**, 196.75 seconds; identical 582 case identities |
| Application statement coverage | **78.34%**, above unchanged 76% floor |
| Response normalizer coverage | **91.95%**, above unchanged 90% floor |
| Python 3.14.10 workspace non-browser suite | **489 passed**, 37.07 seconds |
| Source `.env` / token / `data/` metadata during workspace suite and individual runs | Unchanged; no state contents included in evidence |
| Focused construction/isolation suite | **110 passed**, 10.49 seconds |
| Non-browser cases run individually | **489 passed**, each in a fresh pytest process; source state metadata unchanged |
| Transport/delay regressions | **51 passed**, 2.42 seconds; lazy/borrowed/direct ownership, retry/refresh, startup, temporary clients and wait cleanup |
| Deterministic clock regressions | Ten cases, 47 new assertion statements; exact deadline, lease, retention, cache and rolling-window checks |
| Construction failure cases | Sixteen additional cases cover lazy sessions, graph/controller/log failures, raw descriptor cleanup, supplied graphs, running apps and cleanup errors |
| Fresh-process import checks | All library imports avoid private state, dotenv and client construction; complete explicit app leaves source state and lazy defaults unused; deliberate default startup preserves compatibility |
| Configuration characterization | All resolved public values match the prior implementation across four controlled environments |
| Complete OpenAPI comparison | Both complete apps and the default app match all 163 operations / 140 paths / existing schemas |
| Scoped mypy | Ten explicit files pass strict checking |
| Ruff | Zero new diagnostics; **783** legacy diagnostics remain |
| Formatting | Twenty-two selected quality/construction/isolation files pass |
| CI / local runner syntax | actionlint and `bash -n` pass |
| Dashboard bundle | Current; CSS/JS assets match generated demo assets |
| Static demo | Regenerated in the isolated checkout and synchronized to `docs/index.html` |

[Latest machine-readable verification](baselines/cq2-transport-2026-11-30/verification.json)
records checked source hashes and test summaries.
[Earlier clock evidence](baselines/cq2-clock-2026-11-30/verification.json),
[earlier fixture/order evidence](baselines/cq2-fixtures-2026-11-30/verification.json),
[earlier construction evidence](baselines/cq2-construction-2026-11-30/verification.json),
[earlier import-safety evidence](baselines/cq2-import-2026-11-30/verification.json),
[earlier HTTP/runtime evidence](baselines/cq2-http-2026-11-30/verification.json) and
[earlier core-service evidence](baselines/cq2-2026-11-30/verification.json) remain
historical. The full browser suite uses the Playwright 1.63.0 Noble container with
network access disabled and the ordinary pytest bootstrap active. The workspace
run uses the same guard outside the filesystem sandbox, which previously stalled
asynchronous tests. Both skips intentionally delegate mobile emulation to
Chromium; one upstream TestClient deprecation warning remains. The isolated checkout includes the installed 4.14.0 `axe-core` files for all accessibility checks.

The complete-app tests exercise real HTTP scrobbling through mock transports,
assert each outgoing credential, and verify separate history files, statistics,
metrics, settings, profile caches, account passwords/sessions and logs. Startup
failure and app shutdown preserve the other app's workers and clients. Clock tests
exercise uptime and acquisition cache expiry through the real HTTP API.

Earlier subprocess tests still prove bare factory import safety, dotenv/environment
isolation and protection of synthetic pre-existing state. Core-service tests cover
separate encrypted primary/partner tokens, household rules, queues, settings,
resource cleanup and unchanged default compatibility exports.

Earlier fixture migration moved coverage from 77.76% to 77.40% as it removed
incidental shared-state/default-construction execution; that evidence remains
historical. The 76% application and 90% normalizer floors are unchanged. Remaining
uncovered paths need focused characterization as the roadmap proceeds.

The controller and default entrypoint are lint-clean and formatted. Legacy lint
debt fell from 797 to 783 during this continuation; no new diagnostics were
accepted. The strict implementation gate now includes the transport boundary (ten files); the moved
controller keeps the previous legacy import policy. No runtime dependency,
environment variable, persistence format, SQL pragma or REST path/schema changed.

## CQ2 acceptance review

- [x] Bind the complete production route graph to owned runtime dependencies and
  test two complete apps with separate credentials, history, caches and workers.
- [x] Own active activity/history, statistics, metrics, unlock state and log capture.
- [x] Track startup and dispatch tasks; cover startup, worker and cleanup failures.
- [x] Remove import-created persistent defaults and default-configuration loading
  from the remaining service modules; preserve deliberate compatibility access.
- [x] Clean up partial service/controller construction failures.
- [x] Replace default-app fixture adapters with owned graphs and verify async cleanup.
- [x] Validate every non-browser case in a separate process and shuffle the complete
  browser-inclusive suite with two reproducible seeds.
- [x] Forward owned wall clocks through service graphs and relevant tracker clients;
  characterize critical expiry, retention, scheduling and window boundaries.
- [x] Propagate lazy transport factories and async delays through owned paths;
  verify borrowed resources, retries, startup and cancellation cleanup.
- [ ] Run the configured GitHub Python matrix when commits/pushes are authorized;
  Python 3.10, 3.11 and 3.13 have not been run locally.

Local Gate B acceptance was reviewed against the master plan:

| Criterion | Local evidence |
| --- | --- |
| Quality gates run; temporary data and mock integrations | Scoped Ruff/mypy/formatting, Markdown, workflow/shell, generated assets and secret checks pass; owned fixtures, clocks and transport tests pass |
| No production tokens, databases, settings or network writes | Workspace suite and all individual cases leave source state metadata unchanged; subprocess fixtures preserve seeded source contents; outbound guards and network-disabled full-suite containers remain active |
| Existing failures distinguished; startup/shutdown contracts retained | Both shuffled complete suites have zero failures; all existing assertions remain; startup failures, worker errors, borrowed ownership and cancellation cleanup have explicit regressions; full default/two-app OpenAPI matches |

**CQ2 is implemented and In review; local Gate B criteria are met.** Remaining
publication validation is the configured GitHub Python matrix, including versions
not exercised locally. This does not claim those jobs have run. CQ3 lifecycle and
HTTP ownership extraction is recorded separately in the
[CQ-013 report](LIFECYCLE_OWNERSHIP.md). **Incognito readiness remains closed**
until its separate Gate C after CQ5.

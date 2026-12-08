# Omniscrobble Developer & Contributor Guide

Welcome to Omniscrobble development! This document provides guidelines, environment setup instructions, and testing workflows for contributors and agents.

---

## 1. Quick Links

- [**Local Testing & Webhook Simulator Guide**](./docs/LOCAL_TESTING.md) — Setup, Webhook Simulator CLI, quality gate runner.
- [**System Architecture & Directory Map**](./docs/ARCHITECTURE.md) — Technical layers, data flow, and components.
- [**API Documentation**](./docs/API.md) — Endpoints, payloads, and authentication.
- [**Configuration Guide**](./CONFIGURATION.md) — Environment variables and runtime settings.
- [**Agent Guidelines & Project Instructions**](./AGENTS.md) — Security boundaries, architecture, development workflow, and Git rules.
- [**Code Quality Baseline (CQ0)**](./docs/CODE_QUALITY_BASELINE.md) — Measured source, test, API and synchronization baseline; known failures and readiness gates.
- [**Application Isolation (CQ2)**](./docs/APPLICATION_ISOLATION.md) — Import-safe HTTP construction, isolated test state, verification and remaining migration work.
- [**Settings Domains (CQ-025)**](./docs/SETTINGS_DOMAINS.md) — Defaults, runtime validation, snapshot migration, and atomic persistence.
- [**Notification Delivery (CQ-026)**](./docs/NOTIFICATION_DELIVERY.md) — Event preferences, provider requests, cooldowns, and diagnostic privacy.
- [**Reconciliation Stages (CQ-027)**](./docs/RECONCILIATION_STAGES.md) — Scan stages, preview and apply, and provider limitations.
- [**Media Identity (CQ-028)**](./docs/MEDIA_IDENTITY.md) — Provider, native, and playback identity rules and collision handling.
- [**Maintenance Cleanup (CQ-029)**](./docs/MAINTENANCE_CLEANUP.md) — Reachability evidence, dependency use, and packaging verification.
- [**Gate C Incognito Readiness**](./docs/INCOGNITO_READINESS.md) — Gate verification, write-path inventory, and the Incognito implementation contract.
- [**Architecture Verification & Closeout (CQ7)**](./docs/ARCHITECTURE_VERIFICATION.md) — Baseline-vs-final comparison, architectural decisions, remaining debt, rollback notes, and release checklist.

---

## 2. Environment Setup

Omniscrobble uses Python 3.12+ and a local virtual environment:

```bash
# Set up virtual environment
python3 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements.txt
pip install -r requirements-dev.txt

# Install Git pre-commit hook (runs unit tests and Gitleaks)
cp scripts/pre-commit-hook.sh .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit
```

Use a development checkout for the test suite. The early pytest bootstrap
disables dotenv loading, clears application environment values, redirects runtime
paths to a temporary directory and blocks external DNS/TCP calls before test
modules import the app. It refuses to run if application configuration was
already imported in that Python process. Keep production services in a separate
installation; the test bootstrap is for standalone pytest processes.

---

## 3. Local Testing & Webhook Simulation

You do not need an active media server to test changes. Omniscrobble provides a local webhook simulator CLI:

```bash
# Simulate a Plex movie finish scrobble
./scripts/simulate_webhook.py --server plex --scenario movie-finish --title "Inception" --year 2010

# Simulate a Jellyfin episode playback start
./scripts/simulate_webhook.py --server jellyfin --scenario episode-start --show "Severance" --season 2 --episode 1

# Simulate a Sonarr episode download
./scripts/simulate_webhook.py --server sonarr --scenario download --show "Lanterns" --season 1 --episode 1
```

For complete CLI options and simulation scenarios, see [**`docs/LOCAL_TESTING.md`**](./docs/LOCAL_TESTING.md).

Dashboard JavaScript is maintained in 20 ordered ES modules under `app/static/dashboard_modules/`. After editing a module, lint, rebuild, and verify the served bundle:

```bash
npm run lint:js
.venv/bin/python scripts/build_dashboard_bundle.py
.venv/bin/python scripts/build_dashboard_bundle.py --check
```

`npm ci` installs dev-only JavaScript tooling (`axe-core` and `eslint`); normal Python/Docker deployments do not require Node.js. CI runs both ESLint and the pure-Python bundle check, and the static-demo test verifies that the Pages JavaScript and CSS copies match the application assets.

---

## 4. Quality Gates & Verification

Ruff is pinned in `requirements-dev.txt`. Check the gradual Python quality gate
and the formatting of the new quality tooling with:

```bash
.venv/bin/python scripts/check_quality.py
.venv/bin/python -m ruff format --check \
  scripts/check_quality.py tests/test_quality_gate.py \
  app/services/settings_manager.py app/services/settings_defaults.py app/services/settings_domains.py app/services/settings_migration.py tests/test_settings_domains.py \
  app/services/notifier.py app/services/notification_preferences.py app/services/notification_delivery.py tests/test_notification_delivery.py \
  app/services/server_reconciliation.py app/services/tracker_reconciliation.py tests/test_reconciliation_stages.py \
  app/media_identity.py tests/test_media_identity.py \
  app/operations.py app/services/operation_conversion.py app/application.py app/lifecycle.py app/services/media_events.py app/routes/ingestion.py app/services/manual_scrobble.py app/routes/manual.py app/services/recovery_diagnostics.py app/routes/recovery.py app/services/dashboard_view.py app/routes/dashboard.py app/routes/activity.py app/routes/queue.py app/routes/settings.py app/routes/automation.py app/routes/webhooks.py app/dependencies.py app/composition.py app/runtime.py app/main.py \
  app/services/log_context.py app/config.py app/resources.py app/clocks.py app/transports.py auth.py tests/conftest.py \
  tests/test_application.py tests/test_lifecycle.py tests/test_media_events.py tests/test_ingestion.py tests/test_manual_workflows.py tests/test_recovery_diagnostics.py tests/test_dashboard_view.py tests/test_http_handler_extraction.py tests/test_operations.py tests/test_test_isolation.py tests/test_composition.py tests/test_runtime_isolation.py tests/test_import_safety.py tests/test_construction_failures.py tests/test_service_clocks.py tests/test_transport_injection.py
.venv/bin/python -m mypy
```

The gate covers `app/`, `tests/` and Python scripts, using E/F/I rules and a
120-character line limit from `pyproject.toml`. Existing diagnostics are recorded
in `scripts/ruff_baseline.json`; they remain debt. New diagnostics fail even if
another violation was fixed, and copying an accepted violation adds debt.
Fingerprints tolerate line moves. When a violation is fixed, the gate requires
its fingerprint to leave the baseline so it cannot be silently reintroduced.

After fixing diagnostics, explicitly regenerate the baseline and review that
the diff removes only the expected entries:

```bash
.venv/bin/python scripts/check_quality.py --write-baseline
.venv/bin/python scripts/check_quality.py
```

CI never regenerates the baseline. Changes to rule selection, line length,
scope or the pinned Ruff version require a deliberate baseline review. Full
repository formatting is deferred; the formatting check covers the new quality,
application construction and isolation files.

Application library imports resolve process-environment defaults without opening
`.env`, initializing stores or creating clients. The default `app.main:app` and
`auth.py` entrypoints call `Config.load_environment()` explicitly. Programmatic
callers that want dotenv defaults should call it before building their owned
configuration and service graph. Existing environment values keep precedence.
Legacy service singleton attributes initialize lazily when explicitly requested;
production constructors receive their dependencies directly. Avoid these default
attributes in new code. `Config.ensure_environment()` initializes legacy defaults
once without resetting live configuration on later access.

Production service and controller construction are synchronous. HTTP sessions are
created lazily on first use; constructing and closing an unused graph creates no
`httpx.AsyncClient`. `app.resources.construction_scope()` tracks synchronous
resources until ownership transfers to a completed object. On failure, it attempts
all registered closes and preserves the original error, even if cleanup fails.
Owned log handlers are closed after incomplete graph/controller construction.
Caller-supplied graphs stay with their caller on failed assembly; route registration
finishes before runtime activity/task bindings are published. Archive size/count
values are restored if final configuration fails. Already initialized persistent
files are retained. Successful apps still require `await app.state.runtime.aclose()`
or the ordinary ASGI lifespan to release tasks and active clients.

Mypy runs in strict mode, targeting Python 3.12, across the explicitly listed typed
boundaries in `tool.mypy.files` (currently 60 source files covering response
normalization, operation facts, eligibility policy, tracker adapters/capabilities,
settings domains, notification delivery, reconciliation stages, media identity,
Incognito state/store, HTTP route modules, dashboard view/card rendering, and
quality/bundle tooling). This is an incremental checked boundary; it does not claim
whole-app type coverage for legacy modules. Add new typed models, policy, adapters,
and persistence boundaries to `tool.mypy.files` as those modules are introduced.
Imported legacy module interfaces are analyzed with `follow_imports = "silent"` for
the explicitly listed legacy module families; their implementation errors remain
outside this gate. No `ignore_errors` or blanket `type: ignore` settings are
configured.

The full Python 3.13 suite uses pytest-cov with a 76% application statement coverage
floor (currently >85% overall) and a 90% floor on `app/services/result_normalizer.py`
(currently >96%). Run the coverage gates in an isolated development checkout:

```bash
.venv/bin/pytest --cov=app --cov-report=term-missing
.venv/bin/python -m coverage report --include=app/services/result_normalizer.py --fail-under=90
```

CI is configured for Python 3.12, 3.13, and 3.14 (push triggers filtered to `main`,
plus pull requests targeting `main`, with PR concurrency cancellation). It runs
parallel `quality` (Python 3.13: `gitleaks`, `pip-audit`, Ruff, `mypy`, dashboard
bundle, ESLint, and Markdown validation), `unit` (`3.12`/`3.13`/`3.14`
non-browser suite with coverage floors enforced on `3.13`), and `browser`
(`chromium`, `firefox`, and `webkit` Playwright + axe-core jobs in parallel on
Python 3.13), aggregated by a final `test` gatekeeper job.

### Reproducible test ordering

The repository's pytest hook supports `--test-order-seed=<integer>` without an
additional dependency. It shuffles every collected case, including browser and
parameterized cases. Omit the option for normal collection order. Use the same
seed to reproduce the ordering of a failure:

```bash
.venv/bin/pytest --test-order-seed=0
.venv/bin/pytest --test-order-seed=20261130
.venv/bin/pytest tests/test_settings_security.py::test_webhook_secret_authentication
```

CI uses seed `20261130`; the local quality runner uses seed `0`.

### Application construction and isolated fixtures

`app.application.create_app(config, services, version=..., routers=...,
lifespan=...)` constructs HTTP infrastructure from explicit inputs. Importing
that module does not import `app.main`, load `.env` or construct persistent
services. The factory installs the existing proxy, security and cache middleware
and only the supplied routers. `ApplicationServices` holds typed, application-owned
references; HTTP dependencies can use `get_services(request)`, while domain
services should receive their individual constructor dependencies.

`app.composition.build_services(config, clock=..., transport_factory=..., sleep=...)` constructs the core production
services from explicit settings, credentials, encryption and file paths. The
returned `ProductionServices` owns tracker/media clients, accounts, queue,
household, acquisition, reconciliation, notifications and related stores.
Call `await services.aclose()` to cancel owned workers and release clients.
Additional graphs do not register process-wide logging capture or replace the
default application's compatibility exports.

`app.application.create_production_app(config, services=None, version=...,
clock=..., monotonic=..., transport_factory=..., sleep=...)` assembles every production route around a fresh
`app.runtime.ProductionRuntime`. Supply distinct runtime paths for independent
apps. When it builds services, the factory copies the supplied configuration's
resolved values, including mutable lists. An injected service graph stays owned
by its caller and must match the supplied configuration. Build an injected graph
with the same clock used by its runtime.

Each runtime owns activity/history, statistics, metrics, profile caches, unlock
attempts, previews, handlers and worker references. HTTP and background-task log
capture use the owning application's context. Dashboard log reads stay inside
that app's buffer and archive; process-wide journals remain available to operators
outside the dashboard. The controller remains a large legacy implementation,
outside the strict implementation type gate; it is formatted and lint-clean.

`app.main:app` constructs the default runtime. Existing import paths expose its
read-only compatibility attributes; tests patch `app.state.runtime` or its injected
services. Full-app coexistence tests exercise real HTTP dispatch with mock
transports, separate credentials, accounts, history, caches, metrics, logs and
worker cleanup. Deliberate default-entrypoint checks remain separate from owned
integration workflows.

The `runtime` async fixture constructs a complete production app for each test,
with copied configuration and paths below that test's `tmp_path`. Teardown awaits
its task/client cleanup. Request tests use `runtime.app`; patches target the
runtime or its injected services. Tests use explicit imports for pure helpers and
models; `tests/helpers.py` contains HTTP utilities and the listener-enabling
fixture. The old consumer-by-consumer settings patch adapter has been removed.
`isolated_settings` now returns `runtime.settings_mgr` directly.

`_ensure_servers_enabled_for_tests` enables the fixture's public settings API.
Incidental anime/profile lookups are mocked explicitly in the workflow tests that
need them; resolver/client contract tests retain their transport coverage. An
unmocked outbound attempt fails teardown even when a handler caught it. The
fresh-process bootstrap probe runs twice with separate fixture graphs, checks
configuration/list isolation, and verifies clients, tasks and log streams close
after each case while synthetic source state remains unchanged.

Inside pytest, the bootstrap `Config.BASE_DIR` points to session temporary storage
for explicit default-entrypoint and standalone configuration tests. Each owned
runtime uses its own `runtime.Config.BASE_DIR` below the test directory.
`app.config.BASE_DIR` remains the source root for structural assertions.
The factory's `clock` callable now reaches account sessions/login throttling,
queue timestamps/leases/retention, activity/debug history, watch lists, automation,
analytics/digests, synchronization status/schedules and demo dates. Trakt token
health, OAuth timestamps, HTTP-date Retry-After, acquisition-client cache TTLs and
Letterboxd diary dates use the same clock, including partner tracker clients.
Existing timestamp formats and default system time remain unchanged. Playback stop
position estimation also uses the owning clock. The static standalone position
helper still accepts an explicit `now`; ordinary logging uses LogRecord timestamps.
Transport factories and async delays are explicit construction dependencies.
Playback, echo expiry and notification cooldowns retain their existing clock input.
`app.clocks.Clock` is a callable returning epoch seconds; `resolve_clock(None)`
uses the system wall clock without storing mutable global state. Supply a mutable
fake callable to `create_production_app(..., clock=...)` or `build_services` and
advance it for deterministic expiry tests. Local versus UTC formatting follows the
existing service contracts. Acquisition's runtime configuration cache still uses
its separate monotonic clock.

`tests/test_service_clocks.py` checks real HTTP session expiry, login throttling,
queue lease recovery/retention, rolling windows, synchronization telemetry, cache
expiry and partner token refresh without elapsed-time sleeps. Queue lease tests
advance their clock rather than edit `claimed_at` through SQLite. The loop TTL
regression no longer sleeps, and applicable dispatch tests await owned task chains
through `drain_runtime_tasks` instead of estimating completion time.

`TransportFactory` is a zero-argument callable returning a fresh
`httpx.AsyncBaseTransport` for each outbound session. Pass it to the production
factory or service builder. It reaches primary/partner trackers, notifications,
media servers, acquisition, resolver/coordinator fallbacks and temporary connection
probes. Construction and unused shutdown do not invoke it. Sessions open lazily,
reuse their transport and close through the owning lifecycle. A supplied
`httpx.AsyncClient` takes precedence and stays caller-owned, including Trakt.
Kitsu, TMDb, Serializd and MDBList retain their `transport=` input; its session is
now lazy and closes the transport when used.

`sleep` accepts seconds and returns an awaitable. Its default delegates to
`asyncio.sleep`, preserving retry backoff, startup warmup, demo pacing and worker
intervals. Reconciliation configuration waits race the signal against this delay
and drain both child tasks on signal, timeout, cancellation or failure. Use
recording waits for finite retry tests and event-gated, cancellable waits for
lifespan tests. HTTPX request timeouts and the standalone journal-reader process
timeout retain their existing behavior.

When supplying an existing graph, leave I/O options unset to inherit its providers.
Explicit graph/runtime configuration, clocks and providers must agree. Factories
return separate transports for independent sessions; a pre-built borrowed client
remains its caller's cleanup responsibility. Examples and ownership/cancellation
regressions live in `tests/test_transport_injection.py`. The complete-app HTTP
coexistence regression also uses the public transport factory.

The default lifespan covers startup failures, startup reconciliation, failed
workers and cleanup failures as well as normal/error exits. Runtime dispatch,
activity, multi-tracker and cross-sync tasks also use its owner. See the
[CQ2 construction and isolation record](./docs/APPLICATION_ISOLATION.md).

Dashboard requests bind current owned services to `DashboardViewBuilder`; its
typed scope and presentation values can be exercised without the production
controller. `DashboardHandlers` owns request identity, HTML response headers and
cookies, while `DashboardRenderer` retains the existing card markup and template
substitution. See the [dashboard extraction record](./docs/DASHBOARD_VIEW_DATA.md)
and `tests/test_dashboard_view.py` for privacy, member/demo scope and query-login
cookie/CSRF contracts. Template splitting and escaping-engine evaluation remain
later frontend work.

Activity, queue, settings, automation and webhook families now have typed HTTP
handlers and validated router bindings in `app/routes/`. The runtime retains thin
compatibility methods and binds current service/callback references on each call.
Request models live with their route family and remain available through existing
runtime imports. The [CQ-018 extraction record](./docs/HTTP_HANDLER_EXTRACTION.md)
and `tests/test_http_handler_extraction.py` cover these boundaries without building
the production app. Existing settings, retry, rule and dispatch services retain
their validation, persistence and lifecycle responsibilities.

`app/operations.py` defines immutable operation facts; explicit legacy conversion
lives in `app/services/operation_conversion.py`. Read owned queue/activity records
through `get_operation()` when typed facts are needed. Use the returned envelope's
`to_record()` or queue `to_payload()` to preserve legacy/provider JSON; do not
rebuild requests from the partial semantic projection. A false
`projection_complete` flags incomplete media enumeration, and a true value does
not validate identity, account resolution or permission. Preserve unknown source
time, instance and session values instead of deriving them from queue time,
titles or players. See [CQ-019 operation context](./docs/OPERATION_CONTEXT.md) and
`tests/test_operations.py`. Shared write eligibility remains subsequent work.

Before submitting pull requests or proposing commits, execute the unified local quality gate runner:

```bash
./scripts/test_local.sh
```

This script verifies:

1. **Git Privacy Verification**: Asserts that `git config user.email` uses the privacy email `selits@users.noreply.github.com`.
2. **State Isolation**: Asserts no `.env` or files under `data/` are tracked by git.
3. **Source Quality**: Verifies generated dashboard JavaScript, rejects new Ruff diagnostics, checks formatting of the quality tooling, and runs the scoped strict type check.
4. **Dependency Audit**: CI runs `pip-audit` against both `requirements.txt` (runtime lock) and `requirements-dev.txt` (development tools).
5. **Unit and Browser Tests**: Runs `.venv/bin/pytest -v --cov=app --cov-report=term-missing` with overall and response-normalizer coverage floors (0 failures allowed).
6. **Secret Scanning**: Runs Gitleaks across git history.
7. **Static Demo Validation**: Regenerates and validates `docs/index.html`.

---

## 5. Security & Git Guidelines

1. **Git Author Identity**:
   - Every commit must use: `selits <selits@users.noreply.github.com>`
   - Never commit using personal email addresses.
2. **No Direct Commits to Main**:
   - Always work in dedicated branches: `feature/...`, `fix/...`, `docs/...`.
3. **Scrub Personal Infrastructure**:
   - Never commit real server IPs, personal domains, high ports, or tokens.
   - Use placeholders: `<your-server-ip-or-domain>`, `<PORT>`, `your_client_id_here`.
4. **Static Demo Synchronization**:
   - Whenever dashboard templates (`app/templates/dashboard.html`) change, regenerate the static demo:

     ```bash
     .venv/bin/python scripts/generate_static_demo.py
     ```

---

## 6. Testing Tiers & Live Verification Transparency

Omniscrobble maintains a strict and transparent distinction between integrations that are live-tested in active production versus those that are unit-tested and simulated:

- **Tier 1 (Verified / Daily Driver)**:
  - **Platforms**: Plex, Trakt.tv, Simkl, Sonarr, Radarr.
  - **Scope**: Continuously tested and verified in the maintainer's primary homelab against physical media playback and real user account APIs.
- **Tier 2 (Community Beta / Mock Tested)**:
  - **Platforms**: Jellyfin, Emby, AniList, MyAnimeList, Kitsu, Letterboxd, Serializd, TMDb, MDBList, and SeriesGuide/Showly.
  - **Scope**: Implemented to official vendor API specifications and rigorously verified via provider unit tests and synthetic webhook simulations (`scripts/simulate_webhook.py`). **Not yet live-tested with active user accounts in production**.

For complete details on testing scenarios and simulator flags, consult [**`docs/LOCAL_TESTING.md`**](./docs/LOCAL_TESTING.md).

## Shared delivery outcomes

Use `delivery_outcome()` in the existing result normalizer to classify a client
response and its retry disposition. Pass `duplicate_sensitive=True` for watched
history and scrobble-stop writes; pass `interrupted=True` when a write was attempted
but its response was interrupted. Only a definite rate-limit rejection authorizes
automatic history retry. Unattempted household authentication waits can remain
pending; persisted activity badges alone never authorize execution.

`ActivityDeliveryManager.get_delivery_outcomes(event_id)` reads typed per-destination
outcomes while preserving the legacy activity schema and public state vocabulary.
Keep owner and household destinations separate, original payloads/timestamps intact,
and explanations sanitized through the activity manager. See
[CQ-020 delivery outcomes](./docs/DELIVERY_OUTCOMES.md) for compatibility evidence,
initial-delivery safety corrections and remaining path coverage limits.

## Provider delivery adapters

Keep descriptive capabilities in `app/services/tracker_capabilities.py`; the
coordinator re-exports the existing registry for compatibility. Capability support
is separate from authorization, account selection and execution eligibility.

`TraktDeliveryAdapter` and `SimklDeliveryAdapter` bind a caller-selected client and
perform one provider operation. Use their explicit playback, history, rating and
history-removal methods. Trakt manual history keeps its existing show/season
mapping; live direct-episode history and queued provider payloads retain their
separate representations. Simkl history continues through its existing client
mapping with the original watch timestamp. Keep resource ownership, retries,
notifications, activity linkage, thresholds and selection in their owning services.

Other providers already expose specific progress, rating, diary or watch-list
methods. Introduce another adapter only when concrete mapping or delivery logic
needs extraction. See [CQ-021 tracker adapters](./docs/TRACKER_ADAPTERS.md) for
per-provider decisions and compatibility evidence. Shared eligibility, including
explicit-target semantics, is tracked in CQ-022.

## Shared synchronization eligibility

Use `EligibilityPolicy` for structured media and destination decisions. Existing
media filters, tracker pause settings, capability metadata and Co-Watch checks
remain the policy sources. Explicit target lists state requested destinations;
they do not grant an exception to a pause or unsupported operation. Recheck media
filters immediately before dispatch. Keep authentication and HTTP authorization
with their existing owners. Queue replay and heartbeat recheck media filters and
destination pause state. Explicit household targets retain caller intent.
Cross-tracker, reverse reconciliation and mirror workers recheck eligibility at
their write boundary. Reconciliation checks that each destination remains
enabled. Those checks use only metadata retained by discrepancy records; older
records may not contain duration, library or path data. An explicit empty
tracker selection now means no destinations. New queue entries retain filter
metadata and replay rechecks it; legacy entries without that metadata fail for
manual review. See
[CQ-022 eligibility](./docs/ELIGIBILITY_POLICY.md).

## Background worker health

`ApplicationLifecycle` records owned worker start/finish times, latest cycle
heartbeats, terminal state and sanitized failure text. The admin recovery
snapshot distinguishes failed, stopped, completed and never-started workers.
Fixed-cycle workers can be marked stale based on heartbeat age. Failures are
visible and logged. Lifecycle-owned dispatch tasks expose counts and recent
sanitized failures in recovery status. Queue draining and playback heartbeat use
bounded three-attempt restarts; other workers require worker-specific
idempotency and recovery rules before automatic restart. Dispatch health warns
when the oldest pending task exceeds five minutes. See
[lifecycle ownership](./docs/LIFECYCLE_OWNERSHIP.md).

Run the [synchronization contracts](./docs/SYNC_CONTRACTS.md) when changing a
provider call, account selection, policy gate, replay lease, or worker lifecycle.
The tests use isolated state and mocked transports. They cover live, manual,
routed, household, heartbeat, queue, and reconciliation execution boundaries.

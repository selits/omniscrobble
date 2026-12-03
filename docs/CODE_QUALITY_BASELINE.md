# Code Quality Baseline — CQ0

Collected on **2026-11-30**, against freshly fetched `origin/main` at
`24cdf680f1fd6d91462f2ca99a518020c99c4f4d` (v3.5.0), on
`chore/code-quality-baseline`. The initial working tree was clean. This report
starts CQ-001–003 from the maintainer's code quality roadmap; it changes no
application behavior. **Initial status: collected, in review.** The
[follow-up record](#cq0-follow-up-and-cq1-foundation) describes the subsequent
verification and current CQ1 status; the original measurements remain historical.

## Evidence and measurement boundaries

- [Inventory, source hashes, coverage, test results and candidate calls](baselines/cq0-2026-11-30/inventory.json)
- [OpenAPI schema snapshot](baselines/cq0-2026-11-30/openapi.json)
- [Route owners, methods and declared response codes](baselines/cq0-2026-11-30/routes.json)
- [Static collector source](baselines/cq0-2026-11-30/collect-static.py.txt)
- [Contract exporter source](baselines/cq0-2026-11-30/export-contracts.py.txt)
- [Temporary process network guard](baselines/cq0-2026-11-30/network-guard.py.txt)

The executable snapshots were built from tracked files only, under a temporary
directory. No `.env`, tokens, `data/`, or other untracked application state was
copied. Test processes inherited a small environment allowlist, disabled dotenv
loading, and rejected non-loopback Python socket connections. Existing browser
fixtures intercept page requests. These measures protect this measurement;
they are not a replacement for CQ2's application-owned isolated fixtures.

The local interpreter is Python **3.14.10**, with FastAPI 0.141.1, Starlette 1.7.0,
HTTPX 0.28.1 and Pydantic 2.13.5. CI specifies Python 3.12; this run does not prove
the CI environment or the advertised Python 3.10+ range. Coverage 7.18.0,
Radon 6.0.1, Ruff 0.17.6 and Vulture 2.16 were installed into a temporary tooling
directory, without changing project requirements. Other installed versions are
recorded in the inventory.

## CQ-001 — Maintained source and quality inventory

| Measure | Observed baseline | Interpretation |
| --- | ---: | --- |
| Application Python files | 62 | `app/**/*.py`, excluding tests, scripts and generated frontend assets |
| Physical Python lines | 29,028 | `len(source.splitlines())`; terminal newlines do not add a line |
| Functions measured by Radon | 978 | Deduplicated by file, line and name; includes nested functions |
| Rank E / F functions | 25 / 24 | Complexity hotspots, not a reason to rewrite services |
| Dashboard JS source modules / lines | 18 / 7,447 | Ordered maintained modules; bundle and Pages copies excluded |
| Module-level assignments | 183 | Includes constants and aliases as well as stateful objects |
| Task creation sites | 38 | Includes workers, notifications and synchronization tasks |
| Ruff E/F/I diagnostics | 5,908 | Existing debt; no fixes or new lint gate introduced |
| Exact substantial function-body clone groups | 0 | Narrow syntactic detector; does not measure semantic duplication |

| Large maintained file | Physical lines |
| --- | ---: |
| `app/main.py` | 6,293 |
| `app/services/dashboard_renderer.py` | 1,311 |
| `app/services/multi_tracker.py` | 1,218 |
| `app/services/notifier.py` | 1,197 |
| `app/services/cross_tracker_sync.py` | 1,175 |
| `app/services/arr_bridge.py` | 1,088 |
| `app/services/demo_manager.py` | 1,073 |
| `app/services/settings_manager.py` | 991 |
| `app/services/reverse_sync_manager.py` | 968 |

| Function | Cyclomatic complexity |
| --- | ---: |
| `CrossTrackerSyncManager.scan_discrepancies` | 137 |
| `render_dashboard_response` | 129 |
| `MultiTrackerManager.dispatch_scrobble` | 107 |
| `ReverseSyncManager.scan_discrepancies` | 105 |
| `MultiTrackerManager.dispatch_manual_scrobble` | 105 |
| `AnalyticsManager.get_summary` | 103 |
| `parse_jellyfin_webhook` | 102 |

The clone detector hashes function bodies with names and docstrings excluded,
retains identifiers, and requires at least ten source lines and five AST
statements. Zero exact clones does not disprove overlap between live/manual
dispatch, server parsers, or tracker result handling. The roadmap's provisional
30% duplication reduction cannot be assessed with this metric; select a useful
semantic or token-based measure before adopting that target.

Ruff's largest groups are E501 (3,848), F405 (1,745), I001 (141), F401 (95),
and E402 (46). Enabling all E/F/I rules immediately would fail the baseline.
F405 is substantially affected by the legacy integration helpers' star imports.
Prioritize correctness findings and a ratchet before formatting work:

- `app/main.py:5625` references `RedirectResponse` without an import.
- `tests/test_dashboard_playwright.py:643–645` references an undefined `response`.
- `app/services/multi_tracker.py:144` repeats the `supports_ratings` dictionary key.
- Vulture's two findings at confidence >=80 are imports `Form` and
  `PlexTestConnectionRequest` in `app/main.py`. The latter may be a compatibility
  re-export; neither is authorization to remove a public symbol.

All seven runtime requirements have an evident responsibility: FastAPI,
Uvicorn, multipart parsing, dotenv loading, Pydantic, HTTPX and cryptography.
No runtime dependency removal is justified by this baseline. Playwright,
pytest and axe-core remain development dependencies. Generated dashboard
bundles, Pages copies and beta integrations remain supported assets.

## CQ-002 — Regression, coverage and HTTP contracts

| Check | Result |
| --- | --- |
| Full pytest suite under statement coverage | 435 passed, 1 failed, 32 skipped; 94.95 seconds |
| Browser subset within that run | 61 passed, 32 skipped |
| Isolated reproduction of failing test | Same failure, 0.54 seconds |
| Statement coverage | 12,155 / 15,923 statements, **76.34%** |
| Dashboard source bundle check | Passed |
| Markdown lint including report additions | Passed |
| Git history secret scan | Passed; 138 commits scanned, no leaks found |
| New evidence secret scan | Passed; no leaks found after storing checksums as explicit path/digest records |
| Git author identity / tracked sensitive state | Privacy email matches; no sensitive state tracked |
| Evidence consistency | JSON parses; source hashes unchanged; route operations match OpenAPI |
| Live integration smoke tests | Not run; no production accounts used |
| CI Python 3.12 and complete WebKit matrix | Not verified locally |

The 32 skips comprise 31 WebKit cases with missing host dependencies and one
Firefox mobile-emulation case intentionally covered by Chromium. Skips are not
passes. Browser time dominates the slowest test cases; the inventory records
the fifteen slowest complete case durations. Branch coverage was not measured.

| Service | Statement coverage |
| --- | ---: |
| `playback_manager.py` | 90.67% |
| `settings_manager.py` | 87.46% |
| `queue_manager.py` | 81.61% |
| `main.py` | 73.41% |
| `cross_tracker_sync.py` | 72.08% |
| `reverse_sync_manager.py` | 54.83% |
| `multi_tracker.py` | 52.68% |

### Known baseline failure B001

`tests/test_cowatch_household.py::test_webhook_records_cowatch_status_and_privacy`
expects a Co-Watch activity outcome. It mocks `trakt.scrobble_stop`, but the
`media.scrobble` branch also calls `active_client.sync_history` at
`app/main.py:1578`. That call is not mocked, attempts external transport, and is
blocked by the temporary network guard. The resulting activity has no Co-Watch
outcome. The same failure occurs in a fresh tracked-only snapshot when run alone,
so it is not explained by test ordering in this run.

This is an incomplete test transport fixture discovered on unchanged source,
not evidence of a new refactoring regression or a reason to remove the guard.
Correct the outbound mock in a separately characterized test-isolation change;
retain the Co-Watch and privacy assertions. No test was weakened or modified
during collection. A green full suite is still required before implementation
changes can be completed or committed.

### API and authorization baseline

The actual OpenAPI snapshot has **140 unique paths, 163 method/path operations,
and 43 component schemas**: GET 77, POST 71, DELETE 7, PUT 4 and PATCH 4. These
counts exclude FastAPI's documentation/schema routes. The README and architecture
manifest currently advertise 133 registered routes; record that documentation
debt for CQ-008 rather than mistaking it for an API change.

FastAPI 0.141.1 represents included routers lazily. Counting only direct
`APIRoute` objects finds 84 and misses six included routers. The exporter
recurses through their original routers and captures all 163 operations. Future
collectors must use the complete OpenAPI document or equivalent traversal.
OpenAPI captures declared schemas and statuses, not every runtime error or
authorization branch. Its `security` metadata is not a complete auth contract.

| Boundary | Existing behavior to preserve | Baseline evidence |
| --- | --- | --- |
| Legacy open mode | No configured webhook secret grants legacy admin access | `is_admin_request`, `get_dashboard_principal`, settings tests |
| Shared-secret admin | Query/header credentials and admin cookie are accepted; cookie mutations have CSRF checks | `test_settings_security.py` |
| Local admin/member sessions | Session role permissions and member CSRF/profile checks apply | `test_dashboard_auth_manager.py` |
| Member cross-profile access | Rejected with 403; own tracker summary can return 200 | `test_local_account_api_session_and_profile_scoping` |
| Admin operational telemetry | Unauthorized recovery access returns 401, including for a member | Account and recovery route tests |
| Reconciliation/acquisition mutations | Admin gate retained; unauthorized representative request returns 401 | `test_route_modules.py` |
| Webhooks | Shared secret validation, allowlist and disabled listener bypass | Settings, media-server and webhook tests |
| Backup/restore, logs, debugger | Admin access and validation/redaction contracts | Settings, analytics/debugger and recovery tests |
| Watch lists and tracker account actions | Existing owner/member permissions can authorize personal mutations | Account, watch-list and integration tests |

The route artifact records lexical authorization signals and source locations
for every handler. Delegated handlers require the tests and manual inspection
above; absence of a direct signal is not proof of a missing gate. Full runtime
responses for every method/role/payload combination are not yet characterized.
Add those incrementally before each CQ3 extraction.

The blanket admin-mutation instruction in `AGENTS.md` differs from existing
member-authorized account/tracker/list actions. This discrepancy must be resolved
explicitly before extending member mutations for Incognito. CQ0 preserves both
the instruction and observed behavior without silently selecting a new policy.

## CQ-003 — Ownership, state and operation flows

`main.py` constructs tracker clients, a multi-tracker coordinator, queue,
dashboard authentication, automation rules, watch lists and cross-sync services
at module import. Imported service modules also construct singleton managers.
Statistics/events load at import; settings fixtures save global settings during
setup/teardown. Config loads a repository-relative `.env`; several state paths
derive directly from `Config.BASE_DIR`. These are CQ2 isolation targets.

Eight named worker tasks are created in lifespan: queue retry, server
reconciliation, playback heartbeat, digest, optional Arr watchlist,
partner token refresh, token monitoring, and optional cloud synchronization.
They have cancellation/await shutdown paths. Startup reverse sync is separately
spawned without a saved task reference. Event notifications, household delivery,
mirroring and secondary tracker dispatch add other task sites; cross-tracker
sync also owns an execution task. Preserve current queue claims while assigning
all background work a clear owner in CQ-023. CQ-023 also records owned worker
terminal states and sanitized failures for recovery health. Automatic restarts,
remaining dispatch ownership, lifecycle tests and injected clocks
remain necessary; most ASGITransport tests do not execute lifespan automatically.

### Writes and delivery surfaces

The inventory contains a syntactic call index, including transport helpers and
some reads/token operations. It is a discovery aid, not proof that every dynamic
call is policy-gated. The following map classifies the observed write families.

| Entry / owner | Execution and destination | Provenance or policy concern |
| --- | --- | --- |
| Plex/Jellyfin/Emby ingestion, `process_media_event` | Owner Trakt writes; secondary dispatch; household; server mirroring | Authentication/listener/user/media filters and automation precede dispatch; completion may issue both stop and history writes |
| Direct API / manual scrobble, `manual_scrobble` | `dispatch_scrobble`, `dispatch_manual_scrobble`, `dispatch_rating`, `dispatch_unscrobble`; household and notifications | Explicit target lists, timestamps, start-now and manual history intent differ |
| Automation route / approved review | `execute_automation_route`, shared dispatch and per-profile household writes | Explicit destinations can override pause toggles; approval skips rule reevaluation, not all future privacy decisions |
| Debugger replay and synthetic webhook | Reenters ingestion through authenticated admin handlers | Raw payload and original timestamp/session evidence need consistent semantics |
| Playback heartbeat worker | Calls owner/default Trakt and Simkl `scrobble_start` directly | Independent write boundary; not routed through multi-tracker dispatch |
| Queue worker and admin retry | `process_queue` directly invokes Trakt/Simkl clients | Execution-time checks must preserve original user, payload and event linkage |
| Household / Co-Watch | `execute_cowatch_sync` uses per-profile Trakt, Simkl, AniList and MAL clients | Evaluate source privacy and each destination independently; preserve owner vs household outcomes |
| Server reconciliation | Scan/classify, then `execute_reconciliation`; Trakt history/ratings and server watched/rating writes | Preview and execution need equivalent eligibility; timestamps and aggregate watched flags differ |
| Server mirroring | `mirror_watched_status`, `mirror_rating` to configured enabled server clients | Loop-prevention tokens do not represent privacy exclusions |
| Cross-tracker reconciliation | `_run_sync_worker`; bulk Trakt/Simkl history/ratings and TMDb ratings | Batch payloads and conflict resolution must retain item/account provenance |
| Cloud scheduled/manual sync | `run_sync_cycle` orchestrates server/cross-tracker/Arr work and Letterboxd CSV generation | Reusing a coordinator does not guarantee every nested write has shared policy |
| Playback-derived list and diary writes | Letterboxd local diary, Serializd log, TMDb/MDBList watchlists | Incognito must distinguish playback-derived writes from explicit unrelated user actions |
| Explicit watchlist, collection and rating actions | Trakt and supported tracker/client methods | Preserve operation intent; do not apply history rules indiscriminately |
| Acquisition / Arr ingestion | Sonarr/Radarr collection sync; Arr bridge acquisition; Overseerr requests | Collection and acquisition are distinct operations, not playback history |
| Notifications and digest | Notifier providers, digest manager and operational notifications | Outbound viewing details need suppression before delivery or ordinary persistence |
| Exports / observability | Letterboxd HTTP/CSV snapshot; analytics CSV/JSON, activity, logs, debugger, metrics and wrapped reports | Read/export surfaces can disclose suppressed viewing even without a tracker write |
| OAuth / configuration | Token exchange/refresh, media-server webhook registration | Classify separately from viewing writes; preserve authentication and settings contracts |

### Tracker write families

| Destination | Existing write mechanism | Limitation to preserve or resolve |
| --- | --- | --- |
| Trakt | Scrobble start/pause/stop; history add/remove; ratings, watchlists, collection | Uncertain history writes can duplicate; original viewing time must survive retries |
| Simkl | Live scrobble; history/rating; bulk history/rating; remove history | Global client and per-profile clients differ; queue has a special Simkl payload |
| AniList | GraphQL mutations through query executor; progress, rating and removal | Transport POST can also be a read; cumulative progress is not per-viewing history |
| MyAnimeList / Kitsu | Progress/rating updates and progress removal | Anime identity and cumulative episode counts cannot prove individual viewings |
| Serializd | Episode logging and ratings | Diary/progress representation requires adapter-specific characterization |
| Letterboxd | Local movie diary followed by CSV generation | Local persistence and scheduled snapshots must be filtered as well as download |
| TMDb / MDBList | Rating and/or watchlist writes per capability registry | A playback-derived list update is still a disclosure; no generic history assumption |
| Media servers | Watched/unwatched and user-rating updates | Plex uses GET for some mutations; HTTP verb alone cannot inventory writes |
| SeriesGuide / Showly relay | Mobile/direct Trakt-oriented ingestion and relay behavior | Preserve actual capability and routing semantics; do not invent a new tracker client |

### Identity, timestamps, retries and precedence

- `ParsedMedia` carries username, server type, native item key, provider IDs and
  episode coordinates. It does not provide the proposed durable, server-instance
  scoped playback-session identity. `PlaybackManager._get_key` uses
  `username:player-or-device`; same-media detection and stop fallback also use
  display titles. State is in memory. These keys cannot be adopted unchanged as
  durable privacy identities across concurrent servers or restart.
- Live history defaults to processing-time UTC when no explicit `watched_at`
  is supplied. Manual history accepts separate intent. Reconciliation sources
  expose differing timestamp/count/progress evidence; current comparison keys
  are not proof that a record represents an eligible rewatch.
- Activity records have stable event/operation IDs. Queue rows retain username,
  event type, JSON payload, enqueue time, retry/claim state and optional event ID.
  They lack a universal source/session/account/provenance context. Do not infer
  original viewing time from enqueue time or drop legacy records without a
  versioned conversion and conservative ambiguity policy.
- Queue schema versioning, atomic claim leases, uncertain-history confirmation,
  activity linkage and separate household outcomes already exist. Retain them.
  Queue execution supports history, stop, ratings, collection, watchlist,
  start/pause and the special Simkl history event. A new generic adapter layer
  must not accidentally bypass these safety rules.
- Multi-tracker dispatch treats a non-null `selected_trackers` argument as an
  explicit target selection and can bypass runtime tracker pause checks.
  `selected_trackers=[]` also falls back to default target names through `or`;
  characterize this existing edge case before deciding its intended semantics.
  Heartbeat and queue dispatch have separate checks. None of these toggles
  establishes retrospective privacy protection.
- Before Incognito I1, define pause activation ordering, pre-pause queued writes,
  missing session keys, global/personal precedence, cumulative progress holds,
  explicit overrides and later eligible rewatch behavior. These are unresolved
  contracts, not implemented guarantees.

### Persistence and privacy surfaces

Current state families include settings, events/stats, tokens, queue SQLite,
household configuration, local accounts/audit, automation rules, watch lists,
Letterboxd diary, cross-sync provenance, cloud-sync status and log archives.
`create_backup`, restore validation/reload and `CompatibilityManager` encode
explicit file/schema expectations. A new exclusion store must join these
contracts, including safe handling of stale backups and older software.
The existing log sanitizer protects credentials, not private viewing titles.
Activity/analytics, webhook inspector, notification/digest and exports need
explicit privacy behavior before Incognito can ship. No such store exists in
this baseline.

## Proposed next changes and gates

| Priority | Bounded follow-up | Plan owner / acceptance |
| --- | --- | --- |
| 1 | Repair incomplete mock B001, retaining assertions and network isolation | CQ-002/CQ-011; green clean-state full suite, no external writes |
| 2 | Reproduce CI Python 3.12 and install missing WebKit host dependencies in a test environment | CQ-002/CQ-007; document complete browser results |
| 3 | Introduce Ruff with recorded existing debt and correctness-first fixes | CQ-004; gate new violations, separate formatting |
| 4 | Reconcile API metrics and obsolete test-file/CI statements in docs | CQ-008; use 163 operations / 140 paths with explicit definitions |
| 5 | Inject persistence/client dependencies and own application lifecycle | CQ-009–012; independent app instances and real-state-free tests |
| 6 | Characterize dispatch, queue, heartbeat, reconciliation and identity before extraction | CQ-019–028; no hidden write or account-policy bypass |

Keep the proposed module locations (`application.py`, `dependencies.py`,
`lifespan.py`, focused route/domain services) as candidates until CQ2 discovery
confirms ownership. Existing focused route handlers, result normalization,
activity delivery, atomic persistence and retry claims should be reused.

The observed 76.34% coverage supports starting with a measured ratchet; the
roadmap's 80% overall and 90% new critical-service targets remain proposals.
Prioritize multi-tracker and reverse-sync behavior rather than chasing an
overall percentage. Complexity and test isolation justify the sequence, but
this baseline does not validate the 63–122 hour program estimate. Re-estimate
after transport isolation and synchronization contracts are characterized.

CQ-001 and CQ-003 have initial discovery evidence; dynamic write coverage and
semantic duplication remain explicit limitations. CQ-002 has recorded results
and a reproduced known failure. None is marked Verified yet. Gate A requires
review of known failures, environment limitations and priorities before CQ1;
the Incognito readiness gate remains closed.

## Reproduction and documentation audit

Use a fresh archive of the recorded SHA, without copying ignored state. Preserve
the local virtual environment and browser cache as tools only. Clear inherited
application settings, set `PYTHON_DOTENV_DISABLED=1`, and install the recorded
network guard as `sitecustomize.py` on the test subprocess's `PYTHONPATH`.
Coverage should also be installed into a temporary tools directory and added
to that path. Do not run the legacy integration suite directly against a
checkout containing production state.

Commands executed within that isolated checkout or against maintained source:

```bash
# In the isolated tracked-only checkout, with the guarded environment:
.venv/bin/python -m coverage run --source=app .venv/bin/pytest \
  -q -ra --durations=15 --junitxml=/tmp/cq0-pytest.xml
.venv/bin/python -m coverage json -o /tmp/cq0-coverage.json
.venv/bin/pytest \
  tests/test_cowatch_household.py::test_webhook_records_cowatch_status_and_privacy \
  -q --tb=short
.venv/bin/python scripts/build_dashboard_bundle.py --check

# Static measurement, with the temporary measurement tools on PYTHONPATH/PATH:
.venv/bin/python -m radon cc app -j > /tmp/cq0-complexity.json
ruff check app tests --select E,F,I --output-format json > /tmp/cq0-ruff.json
.venv/bin/python -m vulture app --min-confidence 80
./scripts/lint_markdown.sh
```

For the archived collector, set `CQ0_OUTPUT` to a temporary evidence directory
containing `complexity.json` and `ruff.json`, then execute it from the baseline
checkout. The static collector emits the raw inventory; coverage summaries,
installed-version metadata, JUnit timing summaries, source hashes and additional
diary/GraphQL/helper call candidates were attached separately. The exporter
imports the application, so execute it only in a separate guarded tracked-only
snapshot, never alongside tests sharing the same state directory.

The source, API and configuration audit found no endpoint, schema, environment,
runtime or asset changes from this work. `docs/API.md`, `docs/ARCHITECTURE.md`,
`CONFIGURATION.md`, `.env.example`, README, feature guides and static-demo
regeneration have no implementation changes to synchronize. Historical plans
remain historical. The stale API counts and obsolete `test_scrobbler.py`
references are recorded above for CQ-008. This report is linked from the
developer guide. Markdown lint, `git diff --check`, JSON/OpenAPI consistency,
source hashes, Git privacy identity, tracked-state checks and the history secret
scan passed. Obsidian master/CQ progress records were updated deliberately;
no phase is marked Verified. The unified local runner was inspected and its
applicable components executed separately so its pytest/static-demo steps would
not touch the working checkout's state. The failing baseline and environment
limitations remain explicit requirements for the next review.

## CQ0 follow-up and CQ1 foundation

The maintainer requested continuation after reviewing the initial baseline.
CQ0's B001 mock omission is repaired without changing its privacy or household
assertions. The test now mocks both outbound writes and verifies each was
awaited once. The initial failing baseline above remains intact as evidence.

CQ1 foundation changes are implemented and ready for review on
`chore/code-quality-baseline`. [Follow-up verification data](baselines/cq1-2026-11-30/verification.json)
records current source hashes, test results, coverage and remaining limits.
No commit, push or release has been made.

| Task | Implemented boundary | Local evidence / remaining scope |
| --- | --- | --- |
| CQ-004 | Ruff E/F/I configuration and explicit debt ratchet; format only new quality tooling | Pinned Ruff 0.17.6; 3,158 existing diagnostics, zero new; four regression tests for debt accounting |
| CQ-005 | Strict mypy on response normalizer and quality checker, targeting Python 3.10 | Mypy 2.4.1 passes both files; no global ignores; future typed boundaries must extend the checked file list |
| CQ-006 | pytest-cov, application coverage report and initial floors | 76% application statement floor and 90% response-normalizer floor pass; broader service characterization remains CQ2–5 work |
| CQ-007 | CI lint, formatting, type, coverage, Markdown and Python-version jobs | Python 3.10–3.14 configured; full Chromium/Firefox/WebKit checks on 3.12; actionlint passes; GitHub execution remains pending |
| CQ-008 | Current test references, API metrics, missing API rows and manifest/tooling documentation | 163 documented method/path operations exactly match 140 OpenAPI paths; historical roadmap facts preserved |

The new ratchet uses a 120-character limit and includes Python scripts. Its
3,158 diagnostics are not directly comparable with the initial 5,908 findings
under the default 88-character limit and narrower scope. Fingerprints include
path, rule, message and source line, preserve duplicate counts, and tolerate
line relocation. New violations fail even when another one is fixed. Resolved
entries must leave the debt record before the check passes; CI never rewrites
that record. The baseline remains reviewable debt, not a claim that the legacy
application is lint-clean. Existing F821 and duplicate-key findings were fixed.

Mypy and Pyright were evaluated on the same initial boundaries. Strict mypy
identified an `int()` conversion whose argument could be `None`; an explicit
`None` check preserves the previous skip behavior. Strict Pyright reported 15
unknown-dictionary diagnostics. Their strict presets differ; the mypy choice
supports incremental checking of explicit boundaries without modeling every
legacy response payload now. These checks do not prove whole-application type
safety.

Correctness fixes found by CQ0 also import the missing `RedirectResponse` for
authenticated `/login` requests, remove an overwritten duplicate capability
key without changing its effective value, and remove unreachable browser-test
code referencing an undefined response. The account API regression now verifies
the authenticated login redirect. No API paths or schemas, environment variables,
persisted formats, tracker behavior or dashboard assets were added or removed.

### Follow-up verification

| Check | Result |
| --- | --- |
| Python 3.12.3, final full suite | **470 passed, 2 intentionally skipped**, 134.47 seconds |
| Browser engines | Chromium, Firefox and WebKit executed; only the two non-Chromium mobile-emulation cases skip |
| Application statement coverage | **76.32%**, passing the 76% floor |
| Response normalizer coverage | **91.95%**, passing the 90% floor |
| Python 3.14.10, non-browser suite | **379 passed**, 6.02 seconds |
| Ruff / new-tool formatting / scoped mypy | Passed |
| Workflow syntax and expressions | actionlint passed |
| Local runner shell syntax | `bash -n scripts/test_local.sh` passed |
| Requirements dependency audit | 37 resolved dependencies; zero known vulnerabilities reported |
| API contract comparison | OpenAPI unchanged from CQ0; API table now covers every method/path pair |
| Generated dashboard bundle | Passed; full suite also validates static-demo generation and asset parity |
| Markdown / diff validation | Passed |
| Changed-file secret scan | All 28 changed/new review files scanned; no leaks found |

The complete browser run used a tracked/unignored-source snapshot and an
official Playwright Python v1.63.0 Noble container, matching the installed
Playwright version. Dependencies were installed separately; test execution used
`--network none` plus the Python socket guard, with no production configuration
or tokens copied. This resolves the local WebKit host-library gap without
installing host packages. See the [Playwright Docker guide](https://playwright.dev/python/docs/docker)
for image/package version matching. A clean independent local snapshot provided
the Python 3.14 non-browser result. The container run reports one upstream
Starlette/HTTPX TestClient deprecation warning; no test failed.

The configured Python 3.10, 3.11 and 3.13 jobs have not been executed locally.
GitHub Actions execution remains pending because these changes have not been
committed or pushed. CQ1 is **In review**, not an unqualified claim that every
matrix job has passed. CQ2 application/test isolation is the next architectural
phase; Incognito remains behind its unchanged readiness gate. The Obsidian
master/CQ progress records were updated with the results and pending verification.

CQ2 continuation is recorded separately in
[Application Construction and Test Isolation](APPLICATION_ISOLATION.md). These
CQ0/CQ1 measurements remain historical; the CQ2 record tracks subsequent changes
and keeps the complete application-isolation gate open.

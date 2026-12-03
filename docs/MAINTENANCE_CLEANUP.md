# CQ-029 code and dependency cleanup

**Status:** Implemented and in review on `chore/code-quality-baseline`.

The audit used Ruff diagnostics, a Python definition inventory, and exact name
searches through source, tests, documentation, template attributes, and
JavaScript. Each removal was checked against runtime route registration, service
composition, dynamic exports, and both generated dashboard bundles.

| Removed | Reachability evidence |
| --- | --- |
| `NotificationDelivery.build_failure_discord_payload` | Failure alerts call `send_operational_notification`, which builds its own provider payloads. The older Discord builder had no caller. |
| `TokenHealthMonitor.get_cached_summary` and its stored summary and cycle timestamp | The worker and recovery diagnostic call `run_check_cycle`. It returns its evaluation directly. The saved summary and cycle timestamp had no readers. |
| `CrossTrackerSyncManager.set_clients` | Composition supplies Trakt, Simkl, and TMDb instances in the constructor. Credential updates operate on the existing clients. |
| `SettingsManager.set_weekly_digest_enabled` | The Settings Hub persists the weekly digest flag through `update_notifications`. The scheduler reads it via `is_weekly_digest_enabled`. |
| `disconnectPartnerTracker` | Its only references were its declaration and the generated copies. Account and tracker controls call their own disconnect handlers. |
| Unused imports and static-demo locals | Ruff identified the imports and assignments. Demo HTML matched before and after the cleanup with synthetic timestamps normalized. |

The audit retained model validators, logging overrides, compatibility exports,
and unreferenced provider-client methods that might serve external callers.
Integration support and route registrations remain in place.

## Packaging

| Dependency | Use |
| --- | --- |
| FastAPI and Uvicorn | HTTP routes, ASGI startup, and proxy headers |
| `python-multipart` | Multipart webhook and backup restore form parsing through Starlette |
| `python-dotenv` and Pydantic | Bootstrap environment settings, request models, and runtime field validation |
| HTTPX and cryptography | Async provider clients and encrypted settings, tokens, and backups |
| pytest, pytest-asyncio, Playwright, pytest-cov, Ruff, and mypy | The local and CI test and quality gates |
| `axe-core` | Browser accessibility tests |

Docker excludes the local `node_modules/` directory from the build context.
The browser suite still installs its JavaScript dependency separately.
The image's curl-based healthcheck still requires curl.

## Verification

| Check | Result |
| --- | --- |
| Full seeded suite on Python 3.14.10 (`20261130`) | 1,237 passed, 32 skipped in 131.02 seconds |
| Statement coverage | 83.82% overall, 96.03% for the result normalizer |
| OpenAPI | Matches the baseline with 163 operations across 140 paths |
| Dashboard and Pages | Both bundles differ only by the removed helper. JavaScript syntax checks passed. Generated demo HTML matches after normalizing synthetic timestamps. |
| Docker build context | A synthetic build copied a runtime marker and rejected the marker under `node_modules/`. |
| Quality and dependencies | Ruff, scoped mypy, formatting, Markdown lint, dashboard bundle verification, `pip check`, and Gitleaks passed. |

WebKit skipped 31 cases because host dependencies were unavailable. Chromium
covered one skipped duplicate mobile case. The GitHub matrix is pending.
Gate C readiness review is the next milestone after CQ5.

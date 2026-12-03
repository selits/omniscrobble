# CQ-023 and CQ-024 synchronization contracts

**Status:** Implemented and in review on `chore/code-quality-baseline`.
CQ-025 is documented in [settings domains](SETTINGS_DOMAINS.md).

CQ-023 verifies worker and dispatch ownership. CQ-024 adds contract cases for
the synchronization paths below. The tests exercise the existing HTTP, worker,
and coordinator entry points with isolated state and mocked providers. See
[lifecycle ownership](LIFECYCLE_OWNERSHIP.md) for the supervision behavior.

## Execution contracts

| Path | Contract checked |
| --- | --- |
| Lifecycle and recovery | A single task owns each worker. Queue and heartbeat can restart three times after an uncaught failure at least five seconds into an attempt. Shutdown cancels a pending restart. Recovery distinguishes staleness, restarts, unexpected exits, and recent dispatch failures using the application's clock. |
| Live media events | A paused Trakt destination skips start, pause, stop, completed history, rating, and collection writes. Local playback and eligible secondary dispatch can continue when Trakt is paused. Completed watches classify the Trakt stop and history writes separately. Simkl rechecks policy between stop and history. |
| Automation routes | Explicit tracker lists remain explicit when all listed trackers are paused. Profile-only routes use eligible household defaults. A follow-up history write rechecks policy after playback dispatch. |
| Manual, routed, and household writes | All nine tracker integrations retain their supported operations and payload mappings. Each call to a provider evaluates current media and destination eligibility. Tests change policy during anime lookup and between provider calls. Household episode matching rechecks policy before falling back to show coordinates. Automatic fan-out rechecks each recipient against current household rules. |
| Playback heartbeat | One cycle of the actual worker uses the recorded profile's Trakt client and the configured Simkl client. Paused or unauthenticated destinations skip their own writes. Tests change the media filter and stop or replace the session during the first send. The second send and progress update use only a current snapshot. |
| Offline queue | The eight replay operations retain the original request, timestamp, and event link. Replay checks current policy and resolves the original Trakt profile. Simkl keeps its configured primary account. Missing routing or a paused destination leaves work pending. Legacy rows without filter metadata fail for manual review. |
| Interrupted replay | Cancellation retains the lease. After expiry, an in-flight history write requires confirmation and a rating can retry. The test checks the provider call count both before and after expiry. |
| Reconciliation | Preview and apply agree on the destination for server and Trakt ratings. Apply checks destination availability again after preview. Tests assert the exact outbound rating payload and that the other destination receives no call. |

The provider adapter tests also cover capability aliases, missing credentials,
per-provider payloads, cancellation, and partial success. Delivery outcome
tests keep confirmed rate limits distinct from history failures that might have
written upstream. OAuth account verification and HTTP authorization belong to
their own boundaries.

## Verification

| Check | Result |
| --- | --- |
| Seeded suite on Python 3.14.10 (`20261130`) | **1,214 passed, 32 skipped**, 137.09 seconds |
| Focused lifecycle and synchronization suites | **586 passed** |
| Coverage | **81.93% overall**, **96.03% result normalizer**, **92.62% lifecycle**, **94.36% recovery diagnostics** |
| Default OpenAPI | Matches the CQ0 schema with **163 operations, 140 paths, and 43 component schemas** |
| Quality | Ruff passes with 759 baseline diagnostics. Scoped mypy covers 28 files, formatting covers 53 files, and Markdown lint and the dashboard bundle check pass. |

Chromium and Firefox ran their dashboard cases. WebKit skipped 31 cases because
host dependencies were unavailable. One duplicate mobile case was skipped
because Chromium covers it. Python 3.14 emitted SQLite connection resource
warnings during coverage. GitHub matrix verification remains pending.

## Limits before Incognito

The [Gate C review](INCOGNITO_READINESS.md) records the current write-path inventory and reproduced gaps.

- Legacy discrepancy records can be checked only against the metadata they
  retain. [CQ-027](RECONCILIATION_STAGES.md) documents comparison, policy, and
  execution. [CQ-028](MEDIA_IDENTITY.md) documents media, account, and playback identity.
- Explicit acquisition and watchlist actions, local exports, notification and
  digest delivery, and privacy rules for retained data each need separate
  treatment at the Incognito readiness review. The queue and lifecycle work
  does not add an exclusion store or implement Incognito behavior.
- Other workers have no automatic restart policy. Their partial-write recovery
  contracts must be established before retries are added.

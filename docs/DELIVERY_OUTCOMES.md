# CQ-020 — Shared Delivery Outcomes and History Retry Safety

**Status: In review; implementation complete on `chore/code-quality-baseline`.**
Later CQ4 work is tracked in the [CQ4 contract report](SYNC_CONTRACTS.md).
CQ1–3 and CQ-019 remain In review. Incognito has not started. Gate C remains
closed.

## Shared semantics and public compatibility

The existing `app/services/result_normalizer.py` keeps `normalize_result()` and
its classification order intact. An immutable `DeliveryOutcome` adds explicit
semantic state and retry disposition without keeping provider text or payloads.

| Internal state | Existing public/activity badge | Meaning |
| --- | --- | --- |
| `success` | `success` | Confirmed delivery or an existing idempotent conflict |
| `skipped` | `skipped` | Intentional omission |
| `failed` | `failed` | A failure without automatic retry permission |
| `retry_pending` | `queued` | Work already retained for later processing |
| `uncertain` | `failed` | An attempted history write may have reached its destination |
| `unsupported` | `skipped` | The existing classifier/category reports unsupported delivery |
| `partial` | `partial` | Mixed destination results under existing aggregate rules |

A failed response and its execution permission remain separate. `NONE` does not
authorize retry. `AUTOMATIC` permits transient retries for idempotent updates and
confirmed rate-limit rejections for duplicate-sensitive writes. `CONFIRM_HISTORY`
requires the existing explicit duplicate-history confirmation. Reading a queued
badge does not grant permission to perform a write.

`ActivityDeliveryManager.get_delivery_outcomes(event_id)` reads typed outcomes
from existing detail records and falls back to older tracker badges. It neither
rewrites activity nor saves a migration. Unknown/malformed legacy badge/detail
values are left intact and omitted from the typed projection. Owner, household
and queue-detail destinations retain their existing keys. Aggregate rules remain
distinct: owner success plus queued is queued; household success plus queued is
partial. Partial success and other household destinations survive recovery.

Activity redacts credential fields, query tokens, Bearer credentials and the
configured webhook secret in delivery diagnostics before saving new records. The
same redaction runs when older activity files load. Existing backup copies may
still include historical diagnostic text.

## Retry decisions and intentional safety corrections

Manual Trakt/Simkl recovery and queue replay now consume the shared outcome
decision. Existing confirmed-rate-limit and uncertain-history behavior remains.
Replay also treats an unclassified explicit history failure as uncertain rather
than assuming its outcome is known.

Initial live Trakt delivery, explicit automation routes and household Trakt work
previously queued ambiguous writes automatically. They now use the same policy:

- A confirmed HTTP 429 rejection remains pending for automatic processing.
- A transient, unclassified or interrupted attempted history write saved for
  recovery is failed and cannot be drained automatically. Linked event details
  explain the uncertainty and use the existing item-level confirmation action.
- A household profile awaiting authentication has not attempted a write and
  remains pending. Collection, rating and watch-list transient retries retain
  their existing automatic policy.
- Live completed-watch calls track attempts separately. If history fails after
  scrobble-stop succeeds, only history is held. If scrobble-stop is interrupted,
  it is held while the unattempted history call can remain pending. A later local
  statistics exception cannot requeue either successful write.
- Original provider payloads, watch timestamps, routing usernames and activity
  links survive. Initial failed entries use the existing `failed` queue state;
  owner and household aggregation remain separate. `queued` response flags now
  indicate pending work rather than an uncertain failed record alone.

The legacy `/api/cowatch/sync` endpoint also holds ambiguous transient history as
failed. Its existing response and target remain unchanged; it still creates no
activity event, so these unlinked failures have no event-level retry action.
An operator must review them before explicitly resubmitting. Broad ID/context
propagation and recovery for unlinked legacy operations remain later work.

CQ-020 originally shipped these outcomes against queue schema v2. The Gate C
follow-up adds private source provenance in schema v3 while keeping the retry
and confirmation behavior described here. See [operation context](OPERATION_CONTEXT.md).

## Verification

Final measurements and source hashes are recorded in
`docs/baselines/cq4-outcomes-2026-12-01/verification.json`.

| Check | Result |
| --- | --- |
| Python 3.12.3 complete suite, seed `20261130` | **1025 passed, 2 intentional skips**, 233.84 seconds; Chromium, Firefox and WebKit; external networking disabled |
| Python 3.14.10 non-browser suite, seed `0` | **934 passed**, 34.98 seconds, outside sandbox; source state metadata unchanged |
| Collection | All **912** prior cases retained; **115** new cases |
| Captured CQ-019 compatibility probes | **156 passed**, plus default-app complete OpenAPI equality; captured source hashes match the previous verification record |
| Assertions | **4,027** previous statements retained with intentional safety expectation revisions; **79** added; **4,106** total; only three previous test files changed |
| Coverage | **80.80% overall / 96.03% normalizer**; new outcome semantics **100% statement coverage**; unchanged 76% / 90% floors |
| Scoped quality | Strict mypy: **26 files**; formatting: **49 files**; Ruff: **772 legacy / 0 new**, ten existing diagnostics resolved |
| Documentation/build/security | Markdown, actionlint, shell syntax, bundle and source/history secret checks pass |

The existing tests are retained. Three existing test files were deliberately
updated: ambiguous failures now assert failed/confirmation-required behavior;
automatic-retry fixtures use confirmed 429 rejection. No assertion statements
were removed. New cases cover typed projections, immutability, public mappings,
owner/household truth tables, initial delivery and later-call failure safety.
Compatibility probes compare the unchanged behavior with captured CQ-019 sources
whose hashes match its verification record.

Default and two independent production apps retain the complete CQ0 OpenAPI:
163 operations, 140 paths and 43 schemas. API documentation describes the safety
correction without adding endpoint rows. Architecture, feature and developer
guides are synchronized; configuration manuals and `.env.example` need no
changes. Dashboard/demo and asset sources were unchanged in CQ-020; the full
suite checks their generated parity.

Broader provider adaptation, eligibility, task supervision and path inventory
remain CQ-021–024 work. Existing pending legacy rows with no trustworthy attempt
metadata are not reconstructed or migrated. Reconciliation, mirror, heartbeat
and other non-queue delivery paths retain their current provider handling; this
task does not claim complete policy coverage or Incognito readiness. GitHub matrix
execution remains pending; Python 3.10, 3.11 and 3.13 were not exercised locally.

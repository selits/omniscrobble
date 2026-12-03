# CQ-019 — Typed Operation Context and Legacy Conversion

**Status: In review; implementation complete on `chore/code-quality-baseline`.**
CQ-020–024 implementation and verification are tracked in the
[CQ4 contract report](SYNC_CONTRACTS.md). CQ1–3 remain In review. Incognito
has not started. Gate C remains closed.

## Operation facts

`app/operations.py` defines immutable facts independent of HTTP, persistence,
configuration, clocks and clients:

| Fact | Representation and limits |
| --- | --- |
| Identity | Separate operation ID, event ID and optional namespaced activity/queue record reference. Existing distinct IDs stay distinct; a missing operation ID may reference an existing event ID. Orphans receive no invented ID. |
| Source and destinations | Service, local routing-account label and explicit stable instance reference. These are facts/intent, not verified OAuth account identity or authorization. Multiple destinations are representable. |
| Media | Provider IDs, separate series IDs, media type, season/episode coordinates and an optional native reference. Display title/year remain display data; no title matching or cross-provider merge is introduced. Zero coordinates survive. |
| Timing | Source occurrence, activity recording and queue creation remain separate. Watch/rating/collection timestamps belong to their individual payload items, in their original representation. |
| Playback | Optional native session with source service, instance and account scope. Player/device labels do not synthesize a session identifier. |
| Provenance | Explicit boundary origin, preserved normalized event label, optional entrypoint and parent operation ID. Queue replay does not guess its original live/manual/reconciliation origin. |
| Selection | Unspecified tracker selection and an explicitly supplied empty selection are distinct model values. Existing controller selection behavior is unchanged. |

Distinct payload types describe activity observations, progress start/pause/stop,
history writes, ratings, collections, watch-list changes and history removal.
Unrecognized legacy command names remain unknown. Progress stop may create watched
history; its progress kind is not a privacy or retry exemption. Activity records
are aggregate observations, not outbound commands or evidence of permission.

The model contains no registry, ID generator, policy engine, client, matcher or
resource owner. New callers can provide original occurrence/session/provenance
facts explicitly. Existing generated activity identifiers are retained. This task
does not assign IDs before every first external write or retrofit missing legacy
metadata; that propagation belongs with subsequent adapters and eligibility work.

## Lossless legacy boundaries

`app/services/operation_conversion.py` captures decoded JSON records into immutable
snapshots and projects typed facts separately. `to_record()` returns fresh legacy
record values; queue `to_payload()` returns a fresh copy of the original provider
request. No provider payload is reconstructed from normalized media facts.
Unknown fields, extensions, ID value types, original timestamp text and nested
batch structure survive. Input/output mutation cannot change another envelope or
its typed context. Raw records are excluded from envelope representations.

Batch projection enumerates explicit movies, direct episodes, show-level targets,
seasons and nested episodes. Episode IDs and series IDs remain separate. Parent
watch timestamps are not borrowed for child episodes. Unknown sections, malformed
members or ambiguous progress targets make `projection_complete` false while
preserving the original payload. Completeness concerns media enumeration only:
a true value does not establish a valid provider request, complete identity,
resolved account, eligibility or permission.

Legacy queue rows often have no activity ID, instance, occurrence time or native
session. A row ID is only a scoped record key when a namespace is supplied. The
converter does not substitute queue creation time for original event time or
manufacture a session from username/player/title. Provider watch timestamps remain
per-item facts. Existing local activity timestamp text is retained without a new
timezone interpretation.

Queue destinations describe existing routing intent. Trakt retains the stored
profile label; the worker resolves it through its user manager. If a non-default
Trakt item has no profile resolver, it remains pending instead of using the
supplied primary client. Simkl replay uses its supplied primary client
independently of the row's username, so its context uses the `default` routing
role. These local routing roles do not assert an upstream account ID.

The queue stores filter metadata alongside the provider request in its existing
JSON column. Claiming an item reads that metadata separately for the replay
policy. Queue reads and typed operation projections expose the original provider
request.

The queue redacts credentials from failure messages before storage and before
reporting retry outcomes. Reads also redact error text from older rows. Older
database files and backups may still contain the original text.

## Initial adoption and compatibility

Runtime `log_event()` builds a typed observation and stores the same event ID,
operation ID, timestamp, username and server fields as before. All other activity
fields and formatting remain unchanged. No context object is added to the public
API or persisted activity records.

`QueueManager.get_operation()` and `ActivityDeliveryManager.get_operation()` expose
read-only typed envelopes over their owned records. Missing records return `None`;
newer-queue schema guards still apply. The queue worker projects claimed records
and sends the preserved provider request through its existing dispatch branches.
Authentication waits, account routing, leases, event linkage, retry classifications,
uncertain-history confirmation and result callbacks remain with the existing
queue implementation. The new context is not an eligibility bypass or a retry
approval.

The Gate C follow-up adds the nullable `source_context` column in SQLite
schema v3. Upgrade and restore retain existing rows and leave their missing
source fields unknown. New rows with normalized input retain the reported
source service, upstream account and instance IDs, native playback session ID
when present, original event, and separate viewer profile label. A native
session is fully scoped only when all required upstream IDs are known.
Plex player IDs and standalone profile labels cannot establish a native
session. Explicitly supplied source occurrence times are preserved separately
from queue timestamps and any provider-specific `watched_at` value.

The typed queue projection reads provenance alongside the original payload and
recipient. The existing queue record and provider request omit the private
provenance. SQLite backup includes committed WAL state. Restore validates and
migrates the staged snapshot before replacing the queue through SQLite.
SQLite pragmas and activity JSON retain their existing contracts. CQ-022
eligibility and duplicate-history confirmation still control replay.

## Verification

Machine-readable results and tested source hashes are recorded in
`docs/baselines/cq4-operations-2026-12-01/verification.json`.

| Check | Result |
| --- | --- |
| Python 3.12.3 complete suite, seed `20261130` | **910 passed, 2 intentional skips**, 231.64 seconds; Chromium, Firefox and WebKit; external networking disabled |
| Python 3.14.10 non-browser suite, seed `0` | **819 passed**, 34.47 seconds, outside sandbox; source state metadata unchanged |
| New operation/conversion contracts | **88 passed**; model variants, scope, timestamps, complete/partial batches, immutable snapshots, legacy shapes and real queue/activity boundaries |
| Same compatibility contracts against captured CQ-018 implementations | **11 passed**: eight queue dispatch types and three activity media types; captured source hashes match the previous verification record |
| Existing focused queue/delivery/event contracts | **62 passed** before the complete final runs |
| Assertions | All **3,926** previous assertions and test files unchanged; **101** new assertions; **4,027** total |
| Coverage | **80.57% overall / 91.95% normalizer**; unchanged 76% / 90% floors |
| New component statement coverage | **100.00%** operation model; **100.00%** conversion boundary |
| Scoped quality | Strict mypy: **26 files**; formatting: **46 files**; Ruff: **782 legacy / 0 new** |
| Documentation/build/security | Markdown, actionlint, shell syntax, bundle and changed-source and history secret checks pass |

Both browser skips intentionally delegate mobile emulation to Chromium; Firefox
and WebKit execute their other cases. The existing Starlette TestClient/httpx
deprecation warning remains. The container uses matching Playwright 1.63.0 and the
previously constrained Python dependencies; no dependency change was introduced.

Default and two independently configured production apps retain the complete CQ0
OpenAPI schema: 163 method/path operations, 140 paths and 43 schemas. The API count,
authorization and request/response contract need no new documentation rows. The
architecture/directory manifest and developer guide describe the new boundaries.
No environment variable, runtime dependency, SQL pragma or persisted schema was
added, so configuration manuals and `.env.example` need no changes. Dashboard/demo
and asset sources were unchanged; full-suite checks verify generated-demo and
CSS/JavaScript parity.

GitHub matrix execution remains pending; Python 3.10, 3.11 and 3.13 have not run
locally. This is one seeded final full collection, not a new two-shuffle or
individual-process proof. CQ-019 is implemented and In review; CQ4 remains In
progress. The unknown legacy facts and remaining propagation/policy work above
are explicit limits, not evidence that Incognito readiness has been met.

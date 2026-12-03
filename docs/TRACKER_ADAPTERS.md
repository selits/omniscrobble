# CQ-021 — Focused Tracker Delivery Adapters

**Status: In review; implementation complete on `chore/code-quality-baseline`.**
Later CQ4 work is tracked in the [CQ4 contract report](SYNC_CONTRACTS.md).
CQ1–3 and CQ-019–020 remain In review. Incognito has not started. Gate C
remains closed.

## Boundaries and ownership

`app/services/tracker_adapters.py` contains small `TraktDeliveryAdapter` and
`SimklDeliveryAdapter` classes. Each binds the exact client supplied by its caller
and exposes separate playback, history, rating and history-removal methods. They
construct no client, token store, HTTP transport, task, configuration or service
graph, and do not close resources. Client references are omitted from their
representations. Exceptions and cancellation propagate without an adapter retry.

`MultiTrackerManager` still selects destinations, checks authentication and its
existing enablement rules, applies completion thresholds, resolves anime IDs,
records per-provider results and retry metadata, and schedules failure alerts.
It binds adapters at the call site, so replacement or profile-specific clients
are not hidden behind a cached primary-account adapter. Existing manual workflows,
activity delivery and queue services retain recovery and event linkage.

The existing capability registry and skip-reason function now live in
`app/services/tracker_capabilities.py`, independent of client imports. There is
one registry. `multi_tracker.TRACKER_REGISTRY` remains the same object's compatible
re-export; public registry reads still return deep copies. All nine entries,
labels, media lists, derived Boolean flags and capability reasons are unchanged.
Descriptive capability support is separate from execution eligibility.

## Provider and operation decisions

| Provider | Existing mapping and delivery retained |
| --- | --- |
| Trakt | Adapter delegates playback through the existing client and `ParsedMedia` mapping. Manual history retains its show/season/episode form, zero coordinates, year/IDs and supplied watch timestamp. Live direct-episode IDs remain a separate parser representation. Rating uses the existing rating builder; removal uses its existing history builder. |
| Simkl | Adapter delegates playback/history/rating to the existing Simkl client, retaining its normalized-media mapping, progress and watch timestamp. The coordinator's show/season or movie removal mapping moves into its adapter without adding history timestamps. Simkl gains no watch-list capability. |
| TMDb | Existing client rating and watch-list calls remain specific. Completion remains watch-list ingestion; it does not become a history write. |
| AniList | Existing resolver-derived IDs, progress, ratings and deletion calls remain; completion thresholds and total-episode semantics stay in the coordinator. |
| MyAnimeList | Existing resolver-derived MAL IDs, progress, rating and deletion calls remain, with the existing `mal`/`myanimelist` aliases. |
| Kitsu | Existing resolved Kitsu IDs and separate progress/rating/deletion methods remain. |
| Letterboxd | Existing movie diary export and rating calls remain specific to movies. No live-playback or history-removal adapter is invented. |
| Serializd | Existing episode diary and rating calls remain specific to shows/episodes. Existing fallback coordinates remain unchanged. |
| MDBList | Existing watch-list ingestion remains a list operation. Unsupported rating behavior and capability reasons remain unchanged. |

The latter seven clients already expose provider-specific operation APIs. Their
coordinator calls contain no duplicated Trakt/Simkl-style history payload builder
that warranted another wrapper in this task. They were checked individually and
remain covered by before/after contract traces; no speculative generic adapter or
catch-all payload is introduced.

The coordinator decreases from 1,268 to 1,068 lines. The two focused modules add
261 lines, including the extracted registry. This is a separation of responsibilities,
not a claim that total source size decreased.

## Compatibility and explicit limits

This task changes no public route, request/response shape, capability, threshold,
account lookup, normalization rule, retry decision, activity key, SQL pragma,
queue schema, environment variable or dependency. Original Trakt retry payloads
and timestamps survive manual failure reporting. Trakt/Simkl partial success and
notification behavior remain in the coordinator. CQ-020 uncertain-history queue
safeguards remain in their existing owners.

At the CQ-021 snapshot, an explicit empty tracker list at the raw coordinator
boundary expanded to default targets, and explicit selections followed existing
enablement behavior. CQ-022 superseded that selection behavior: an explicit empty
list now means no destinations, and explicit targets do not bypass shared
eligibility. CQ-022 also integrated eligibility across dispatch, queue, heartbeat,
reconciliation, household and mirror paths. Account identity and HTTP
authorization remain separate. See [Shared eligibility](./ELIGIBILITY_POLICY.md)
for the current contract.

Direct live/household, queue replay, heartbeat, mirror, reconciliation and bulk
client paths retain their operation-specific implementations. This task does
not force them through a generic media command or infer missing source/account
facts. See the [CQ4 contract report](SYNC_CONTRACTS.md) for the later supervision
and path tests. Broader context propagation and reconciliation decomposition
remain part of the service and identity work before Incognito.

## Pre-send eligibility

Application callers bind the current operation's policy to the awaited
Trakt or Simkl call. The HTTP client evaluates it immediately before each
media POST, including after Trakt prepares authentication headers, after a
Trakt or Simkl token refresh, and after Trakt rate-limit backoff. The scope
is reset on completion or cancellation. Adapters still preserve the caller's
client, payload, and timestamp. Standalone client calls keep their existing
contract.

A blocked first send records a skip. A blocked retry after a definite HTTP
rejection preserves the observed status and records the retry denial
separately. A 429 stays eligible for the existing policy-checked queue replay.
A 401 stays an authentication failure. A blocked reconciliation batch keeps
its original payload and skips the entire send if any item becomes
ineligible before its first POST.

## Verification

Machine-readable results and tested source hashes are recorded in
`docs/baselines/cq4-adapters-2026-12-01/verification.json`.

| Check | Result |
| --- | --- |
| Python 3.12.3 complete suite, seed `20261130` | **1148 passed, 2 intentional skips**, 274.83 seconds; Chromium, Firefox and WebKit; external networking disabled |
| Python 3.14.10 non-browser suite, seed `0` | **1057 passed**, 44.98 seconds, outside sandbox; source state metadata unchanged |
| Collection and focused checks | All **1,027** prior cases retained; **123** new cases; **197** focused checks pass |
| Coordinator compatibility | **75 contracts pass before and after extraction**; serialized responses, provider arguments, enablement checks and alerts identical |
| Capability and OpenAPI probes | Complete registry metadata and **440** skip-reason combinations match captured CQ-020; complete default-app OpenAPI unchanged |
| Assertions | All **4,106** previous statements and test files unchanged; **54** new statements; **4,160** total |
| Coverage | **81.61% overall / 96.03% normalizer**; both new modules **100% statement coverage**; unchanged 76% / 90% floors |
| Scoped quality | Strict mypy: **28 files**; formatting: **53 files**; Ruff: **772 legacy / 0 new** |
| Documentation/build/security | Markdown, actionlint, shell syntax, bundle and source/history secret checks pass |

The 75 coordinator contracts were first run against the captured CQ-020 source,
then against the extracted implementation. Full recorded responses, provider
method names/arguments, enablement queries and alerts compare identically. The
captured source hash matches CQ-020's verification record. Separate probes compare
all registry metadata and 440 capability-reason combinations, and check complete
default-app OpenAPI equality. Direct adapter tests cover failure/cancellation,
resource ownership, actual client mapping and Trakt's minimum pause progress.

Default and two independently configured apps preserve the complete CQ0 OpenAPI:
163 operations, 140 paths and 43 schemas. API/README/feature/configuration audits
require no behavioral or metric changes. The architecture manifest and developer
guide describe the two modules. Dashboard/demo and asset sources were unchanged;
full-suite checks retain generated-demo and CSS/JavaScript parity.

The two browser skips intentionally delegate mobile emulation to Chromium;
Firefox and WebKit run their other cases. The existing Starlette TestClient/httpx
deprecation warning remains. GitHub matrix execution is pending; Python 3.10,
3.11 and 3.13 were not exercised locally. This is one seeded final full collection,
not a new multi-shuffle or individual-process proof. Earlier evidence remains
historical. Production credentials, state and external provider accounts were
not used for verification.

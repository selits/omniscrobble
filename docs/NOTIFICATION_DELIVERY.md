# CQ-026 notification delivery

**Status:** Implemented and in review on `chore/code-quality-baseline`.

| Responsibility | Code |
| --- | --- |
| Resolve saved overrides, event destinations, severity, profile subscriptions, and cooldowns | `app/services/notification_preferences.py` |
| Apply event conditions and coordinate provider delivery | `app/services/notifier.py` |
| Format provider payloads and perform asynchronous delivery | `app/services/notification_delivery.py` |
| Build weekly digest summaries and deliver them using the same destination settings and client | `app/services/digest_manager.py` |

All six notification providers keep their existing media, operational, token
expiry, test, and digest payloads. Explicit empty destinations disable delivery
for an event, and profile matching for media and failure alerts is
case-insensitive. Saved route severity determines provider limits and priority.

Tracker failure alerts reserve a 30-minute cooldown before delivery. The key
uses the title, tracker, and first 40 characters of the error. Token expiry
alerts reserve one in-flight attempt per service. A successful delivery
starts a separate 24-hour cooldown measured from the start of the attempt. Failed or cancelled token alerts
can be retried. Each app owns its own cooldown state and HTTP client.

Channel test failures retain their HTTP status or connection outcome. Raw
provider responses and exceptions can contain credentials or private URLs,
so those details stay out of app diagnostics. Outgoing HTTP request logs
retain the method and status and redact the destination URL.

The API continues to use the existing notification settings and authentication
rules. Those rules cover sending a test, previewing a route, and triggering a
weekly digest. See the [Settings Hub API](API.md#13-runtime-settings-hub).

## Verification

| Check | Result |
| --- | --- |
| Outbound request comparison | Methods, URLs, headers, and bodies matched for 784 requests across 24 scenarios. The cases covered all six providers, four severities, partial failures, disabled routes, and weekly digests. |
| Full seeded suite on Python 3.14.10 (`20261130`) | 1,226 passed, 32 skipped in 135.43 seconds |
| Statement coverage | 82.60% overall, 100% notification preferences and cooldowns |
| Default OpenAPI and static demo | 163 operations, 140 paths, and 43 schemas match the baseline. The regenerated demo matches after normalizing synthetic timestamps. |
| Quality | Ruff, scoped mypy, formatting, Markdown lint, dashboard bundle check, and Gitleaks passed. |

Chromium and Firefox ran their dashboard cases. WebKit skipped 31 cases because
host dependencies were unavailable. One duplicate mobile case was skipped
because Chromium covers it. The suite still emits resource warnings on Python
3.14. The GitHub matrix is pending.

## Incident-Aware Failure Controls (Updated)

Failure alerts now route through `app/services/failure_alerts.py` and
`app/services/notification_incidents.py` on top of the transport layer above:

- **Classification & Scope**: Tracker errors are classified into operational categories
  (`watch_history`, `realtime_playback`, `collection_quota`, `collection_failure`,
  `reconciliation`, `cowatch`) using the normalized `RetryDisposition` and failure reason.
  Watch-history HTTP 503/uncertain outcomes stay terminal (`uncertain_history`), while
  HTTP 429/automatic retries are suppressed when `transient_retry_alerts` is `false`.
- **Policy Precedence**: `NOTIFY_ON_FAILURE` and `notification_routes.failure` remain the
  master gate and destination route. Category modes (`all`, `terminal_only`,
  `first_incident`, `off`) apply first, and per-tracker overrides can only
  narrow—never widen—that mode. Incognito/private viewings never emit alerts or record
  incidents.
- **Persistent SQLite Incident Store**: `data/notification_incidents.db` (`PRAGMA user_version = 1`,
  WAL mode, `0o600` permissions) atomically reserves per-channel delivery slots so restarts,
  concurrent webhooks, or partial channel failures never double-send the initial alert or mask
  failed channels. If SQLite is unavailable or corrupted, the store falls back to a bounded
  in-memory cache without breaking scrobbling. Confirmed same-account/same-operation successes
  resolve the open incident and optionally emit a recovery notice.

See [CQ-027 reconciliation stages](RECONCILIATION_STAGES.md) for the reconciliation refactor.

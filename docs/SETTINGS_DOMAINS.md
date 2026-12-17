# CQ-025 settings domains

**Status:** Implemented and in review on `chore/code-quality-baseline`.

Settings Hub and the individual settings endpoints use the same runtime store.
The public and admin response shapes, credential masks, configuration variables,
and schema version are unchanged.

| Responsibility | Code |
| --- | --- |
| Resolve environment variables | `app/config.py` |
| Build domain defaults and detect existing media server listeners | `app/services/settings_defaults.py` |
| Validate known fields and legacy scalar values using Pydantic | `app/services/settings_domains.py` |
| Apply runtime patches, including clear commands and credential masking | `app/services/settings_manager.py` |
| Read legacy and current snapshots over startup defaults | `app/services/settings_migration.py` |
| Serialize changes, roll back a failed mutation, and atomically replace the JSON file | `app/services/persistence_guard.py`, `crypto_manager.py`, and `atomic_writer.py` |

## Defaults and reloads

Valid stored values override startup defaults. Missing and malformed fields use
those defaults. Listener upgrade detection respects explicit configuration
and checks installation history. An isolated application uses its own resolved
configuration for Plex detection.

Legacy unversioned documents are read in place and adopt schema version 1 on
the next successful settings save. `myanimelist` resolves to `mal`. Partial
notification routes inherit default fields. The store reads both plain and
encrypted JSON. It exposes recognized settings from newer documents and blocks
runtime writes to those documents.

Restoring a valid settings snapshot rebuilds the live configuration from that
snapshot and the startup defaults. Settings absent from the restored snapshot
fall back to defaults, including notification preferences. If a document
cannot be read, the active configuration stays in use.

## Runtime writes

A bulk update uses one atomic file replacement. If validation or persistence
raises, the mutation guard restores the prior settings and notification
overrides. Masked credential placeholders are ignored, and explicit clear
commands can remove values. The backup archive still contains the same
settings file and uses the existing restore endpoint.

## Verification

| Check | Result |
| --- | --- |
| Full seeded suite on Python 3.14.10 (`20261130`) | 1,217 passed, 32 skipped in 141.54 seconds |
| Statement coverage | 82.18% overall, 90.32% settings defaults, 95.45% settings validation, 94.59% settings manager, 100% settings migration |
| Default OpenAPI | Matches the CQ0 schema with 163 operations, 140 paths, and 43 component schemas |
| Static dashboard | Isolated generation matches the checked-in demo after normalizing synthetic timestamps. The dashboard source bundle is current. |
| Quality | Scoped mypy, Ruff ratchet, formatting, Markdown lint, and Gitleaks passed. |

Chromium and Firefox ran their dashboard cases. WebKit skipped 31 cases because
host dependencies were unavailable. One duplicate mobile case was skipped
because Chromium covers it. The suite still emits SQLite connection resource
warnings on Python 3.14. The GitHub matrix is pending.

## Failure Alert Settings

`NotificationSettings` now includes `failure_alerts` (`FailureAlertSettings` in
`app/services/settings_domains.py`) alongside legacy `notify_on_failure` and
`notification_routes.failure`:

- **Defaults & Migration**: Existing settings documents without `failure_alerts` inherit
  category defaults (`watch_history: terminal_only`, `collection_quota: first_incident`,
  `collection_failure: terminal_only`, `reconciliation: terminal_only`,
  `cowatch: terminal_only`, `realtime_playback: off`), `transient_retry_alerts: false`,
  `incident_reminder_24h: false`, `incident_recovery_alerts: false`, and empty narrowing
  `tracker_overrides` (`inherit`) without altering saved routes or master flags.
- **Validation & Precedence**: Partial updates deep-merge into existing `failure_alerts`,
  invalid modes or unknown categories are ignored by `failure_alert_fields()` without
  clobbering valid saved fields (consistent with `validate_fields()`), and tracker overrides
  can only narrow (never widen) the resolved category policy.

See [CQ-026 notification delivery](NOTIFICATION_DELIVERY.md) for notification routing and provider delivery.

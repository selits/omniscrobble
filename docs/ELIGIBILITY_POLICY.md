# Shared Synchronization Eligibility Policy

This document describes how Omniscrobble's shared `EligibilityPolicy` (`app/services/eligibility.py`) evaluates media filters, tracker pause state, provider capabilities, Co-Watch rules, and Incognito protections before admitting observations or dispatching writes.

## Observation & Disclosure Boundaries

The production observation check applies current media rules to new viewings before debugger capture or activity storage. A denied viewing returns a generic reason and never enters playback processing, notification dispatch, or retry scheduling. Explicit rating and acquisition events follow their existing media and destination rules.

Historical activity and application logs omit records that already identify a viewing as bypassed by the media filter. The same rule applies when exporting or restoring activity and logs. Automatic saved viewings require the evidence used by active library, path, and duration rules. Queue replay holds a row whose saved evidence is insufficient, and reconciliation and diary exports omit held viewings from their published results.

## Occurrence Evidence Guard

The optional occurrence guard in the production service graph receives an operation context requiring an upstream service, account, server instance, and a scoped session or original occurrence time. The application holds aggregate rows when this guard is installed, because a provider catalog ID or a summary's last-watched timestamp leaves the original occurrence unverified.

Explicit dashboard actions and independent ratings, collections, and watchlists continue through their operation-specific checks. History removal uses the administrator's request and applies current media filters and destination checks.

## Send-Time & Worker Re-evaluation

Use `EligibilityPolicy` for structured media and destination decisions. Existing media filters, tracker pause settings, capability metadata, and Co-Watch checks remain the policy sources:

- **Explicit targets:** Subject to current media filters, tracker pauses, and operation capabilities. Rules are evaluated immediately before each provider call in a paired write or fan-out, including after an anime lookup. Authentication and HTTP authorization remain with their existing owners.
- **Household routing:** Automatic household recipients are rechecked against current routing rules before sending. Explicit profile routes retain the recipients chosen by the caller.
- **Heartbeat:** Checks each active playback snapshot again after an awaited send so a stopped or replaced session cannot receive or record stale progress.
- **Queue replay:** Rechecks media filters and destination pause state using stored filter metadata. Legacy queue entries without that metadata fail for manual review rather than replaying without current filter checks.
- **Reconciliation & mirroring:** Cross-tracker sync, reverse reconciliation, and mirror workers recheck eligibility at their write boundaries, including after the target server resolves its account. Reconciliation holds any discrepancy whose source evidence is incomplete under current rules.
- **Explicit tracker selection:** An explicit empty tracker selection means no destinations. Automation routes that select only profiles use enabled tracker defaults for those profiles; when a route explicitly selects trackers, paused selections stay skipped and do not expand to other enabled trackers.

For Incognito privacy controls and provider limitations, see [INCOGNITO.md](./INCOGNITO.md) and [INCOGNITO_CONTRACT.md](./INCOGNITO_CONTRACT.md).

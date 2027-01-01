"""Normalize tracker responses for delivery and retry decisions."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any


@dataclass(frozen=True)
class NormalizedResult:
    state: str
    category: str
    retryable: bool = False
    status_code: int | None = None


_TRANSIENT_WORDS = (
    "connect",
    "timeout",
    "network",
    "service unavailable",
    "rate limit",
    "slow_down",
    "temporarily unavailable",
    "temporarily blocked",
)
_SUCCESS_STATES = {"success", "ok", "200", "201", "202", "204", "deleted"}
_SKIPPED_STATES = {"skipped", "ignored", "disabled", "not_configured", "unsupported"}


def normalize_result(result: Any) -> NormalizedResult:
    """Classify varied client response shapes without retaining response text."""
    if isinstance(result, dict) and result.get("send_blocked") is True:
        return NormalizedResult("skipped", "intentional_skip")
    if isinstance(result, int) and not isinstance(result, bool) and 100 <= result <= 599:
        if 200 <= result < 300 or result == 409:
            return NormalizedResult("success", "delivered", False, result)
        if result == 429 or result >= 500:
            return NormalizedResult("failed", "transient", True, result)
        if 400 <= result < 500:
            return NormalizedResult(
                "failed", "authorization_or_configuration" if result in {401, 403} else "permanent", False, result
            )
    if not isinstance(result, (dict, list)):
        return NormalizedResult("success" if result else "skipped", "delivered" if result else "intentional_skip")

    statuses: list[str] = []
    codes: list[int] = []
    messages: list[str] = []
    flags: set[str] = set()

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("status", "state"):
                item = value.get(key)
                if isinstance(item, (str, int)):
                    normalized = str(item).strip().lower()
                    statuses.append(normalized)
                    if normalized.isdigit() and 100 <= int(normalized) <= 599:
                        codes.append(int(normalized))
            for key in ("code", "status_code", "http_status"):
                item = value.get(key)
                if item is None:
                    continue
                try:
                    code = int(item)
                except (TypeError, ValueError):
                    continue
                if 100 <= code <= 599:
                    codes.append(code)
            for key in ("status",):
                item = value.get(key)
                if isinstance(item, int) and 100 <= item <= 599:
                    codes.append(item)
            for key in ("error", "reason", "message", "detail"):
                item = value.get(key)
                if isinstance(item, str):
                    messages.append(item.lower())
                    codes.extend(
                        int(match)
                        for match in re.findall(r"\b(?:http\s*)?(\d{3})\b", item.lower())
                        if 400 <= int(match) <= 599
                    )
            if value.get("queued"):
                flags.add("queued")
            for child in value.values():
                if isinstance(child, (dict, list)):
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(result)
    if "queued" in flags:
        return NormalizedResult("queued", "queued")
    code = next((c for c in codes if c >= 400), next(iter(codes), None))
    text = " ".join(messages + statuses)
    if code == 420 and "collection_limit_reached" in text:
        return NormalizedResult("failed", "collection_limit_reached", False, code)
    if code == 429 or (code is not None and code >= 500) or any(word in text for word in _TRANSIENT_WORDS):
        return NormalizedResult("failed", "transient", True, code)
    if code in {401, 403} or any(
        term in text for term in ("unauthorized", "not authenticated", "not configured", "invalid token")
    ):
        return NormalizedResult("failed", "authorization_or_configuration", False, code)
    if code == 409:
        return NormalizedResult("success", "already_delivered", False, code)
    if code is not None and 400 <= code < 500:
        return NormalizedResult("failed", "permanent", False, code)
    if any(status in {"error", "failed", "failure"} for status in statuses) or any("http 4" in m for m in messages):
        return NormalizedResult("failed", "unknown_failure", False, code)
    if any(status in _SUCCESS_STATES for status in statuses):
        return NormalizedResult("success", "delivered")
    if any(status in _SKIPPED_STATES for status in statuses):
        return NormalizedResult("skipped", "unsupported" if "unsupported" in statuses else "intentional_skip")
    if any(status.isdigit() and 200 <= int(status) < 300 for status in statuses):
        return NormalizedResult("success", "delivered", False, code)
    if isinstance(result, dict) and result.get("reason"):
        return NormalizedResult("skipped", "intentional_skip")
    return NormalizedResult("success", "delivered", False, code)


def trakt_history_result(result: dict[str, Any]) -> dict[str, Any]:
    """Treat an explicit unmatched history response with no additions as a definite rejection."""
    missing = result.get("not_found")
    added = result.get("added")
    if not isinstance(missing, dict) or not any(missing.values()) or not isinstance(added, dict):
        return result
    if any(added.values()) or result.get("error") or result.get("send_blocked") is True:
        return result
    normalized = normalize_result(result)
    if normalized.state != "success" or normalized.category == "already_delivered":
        return result
    return {**result, "status": 422, "error": "Trakt did not match the watched item."}


def trakt_history_confirmed(result: Any) -> bool | None:
    """Return True if Trakt confirmed an added/existing watch, False if explicit 0/unmatched, or None if unspecified."""
    if not isinstance(result, dict):
        return None
    if result.get("send_blocked") is True or result.get("error"):
        return False
    status = result.get("status")
    if status == 409 or result.get("action") == "conflict":
        return True
    added = result.get("added")
    existing = result.get("existing")
    if isinstance(added, dict) or isinstance(existing, dict):
        added_positive = isinstance(added, dict) and any(
            isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in added.values()
        )
        existing_positive = isinstance(existing, dict) and any(
            isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in existing.values()
        )
        return added_positive or existing_positive
    not_found = result.get("not_found")
    if isinstance(not_found, dict) and any(not_found.values()):
        return False
    return None


def trakt_rating_result(result: dict[str, Any]) -> dict[str, Any]:
    """Treat an explicit unmatched ratings response with no accepted writes as failure."""
    missing = result.get("not_found")
    added = result.get("added")
    if not isinstance(missing, dict) or not any(missing.values()) or not isinstance(added, dict):
        return result
    if any(added.values()) or result.get("error") or result.get("send_blocked") is True:
        return result
    normalized = normalize_result(result)
    if normalized.state != "success" or normalized.category == "already_delivered":
        return result
    return {**result, "status": 422, "error": "Trakt did not match the rated item."}


def _simkl_has_positive_counts(mapping: Any) -> bool:
    if not isinstance(mapping, dict):
        return False
    for value in mapping.values():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
        if isinstance(value, list) and len(value) > 0:
            return True
    return False


def _simkl_has_nonempty_entries(mapping: Any) -> bool:
    if not isinstance(mapping, dict):
        return False
    for value in mapping.values():
        if isinstance(value, list) and len(value) > 0:
            return True
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    return False


def simkl_history_result(result: dict[str, Any]) -> dict[str, Any]:
    """Validate Simkl /sync/history 2xx responses for item-level added vs not_found evidence."""
    if not isinstance(result, dict):
        return result
    if result.get("status") != "success" or result.get("send_blocked") is True:
        return result
    payload = result.get("data") if isinstance(result.get("data"), dict) else result
    if not isinstance(payload, dict):
        return {**result, "item_confirmed": None}
    added = payload.get("added")
    not_found = payload.get("not_found")
    if _simkl_has_nonempty_entries(not_found) and not _simkl_has_positive_counts(added):
        return {
            **result,
            "status": "error",
            "code": 422,
            "reason": "not_found",
            "error": "Simkl did not match the watched item.",
            "item_confirmed": False,
        }
    if _simkl_has_positive_counts(added):
        return {**result, "item_confirmed": True}
    return {**result, "item_confirmed": None}


def is_definite_identity_rejection(result: Any) -> bool:
    """Return True only when a provider definitively rejected an item due to catalog mismatch.

    Excludes auth errors (401/403), rate limits (429), 5xx, timeouts, network errors,
    and uncertain/malformed 2xx responses.
    """
    if not isinstance(result, dict):
        return False
    if result.get("send_blocked") is True or result.get("interrupted") is True:
        return False
    if result.get("item_confirmed") is False and str(result.get("reason") or "").lower() == "not_found":
        return True
    normalized = normalize_result(result)
    if normalized.state != "failed" or normalized.category != "permanent":
        return False
    code = normalized.status_code
    if code == 404:
        return True
    if code == 422:
        text = " ".join(str(result.get(k) or "").lower() for k in ("error", "reason", "detail", "message"))
        if any(marker in text for marker in ("not_found", "not found", "did not match", "no match")):
            return True
        missing = result.get("not_found")
        if isinstance(missing, dict) and any(missing.values()):
            return True
    return False


class DeliveryState(str, Enum):
    SUCCESS = "success"
    SKIPPED = "skipped"
    FAILED = "failed"
    RETRY_PENDING = "retry_pending"
    UNCERTAIN = "uncertain"
    UNSUPPORTED = "unsupported"
    PARTIAL = "partial"


class RetryDisposition(str, Enum):
    NONE = "none"
    AUTOMATIC = "automatic"
    CONFIRM_HISTORY = "confirm_history"


@dataclass(frozen=True)
class DeliveryOutcome:
    """Text-free internal outcome; legacy activity/queue formats remain unchanged."""

    state: DeliveryState
    category: str
    retry: RetryDisposition = RetryDisposition.NONE
    status_code: int | None = None

    @property
    def legacy_state(self) -> str:
        return {
            DeliveryState.UNCERTAIN: "failed",
            DeliveryState.UNSUPPORTED: "skipped",
            DeliveryState.RETRY_PENDING: "queued",
        }.get(self.state, self.state.value)

    @property
    def queue_status(self) -> str:
        """State for an attempted write saved for recovery, never a new retry grant."""
        return "pending" if self.retry == RetryDisposition.AUTOMATIC else "failed"


def delivery_outcome(
    result: Any = None, *, duplicate_sensitive: bool = False, interrupted: bool = False
) -> DeliveryOutcome:
    """Reuse legacy normalization and add an explicit write-retry decision.

    A rate limit confirms rejection. A transient or interrupted history write
    may already have reached the provider and needs duplicate-risk confirmation.
    """
    normalized = normalize_result(result) if not interrupted else NormalizedResult("failed", "transient", True)
    state = DeliveryState(normalized.state) if normalized.state != "queued" else DeliveryState.RETRY_PENDING
    retry = RetryDisposition.NONE
    if normalized.state == "failed":
        if duplicate_sensitive and (
            interrupted
            or (normalized.retryable and normalized.status_code != 429)
            or normalized.category == "unknown_failure"
        ):
            state = DeliveryState.UNCERTAIN
            retry = RetryDisposition.CONFIRM_HISTORY
        elif normalized.retryable:
            retry = RetryDisposition.AUTOMATIC
    elif normalized.category == "unsupported":
        state = DeliveryState.UNSUPPORTED
    return DeliveryOutcome(state, normalized.category, retry, normalized.status_code)


def recorded_outcome(state: str, category: str, *, uncertain: bool = False) -> DeliveryOutcome | None:
    """Read persisted badges without inferring permission to execute a retry."""
    if state not in {"success", "skipped", "failed", "queued", "partial"}:
        return None
    if state == "failed" and uncertain:
        return DeliveryOutcome(DeliveryState.UNCERTAIN, category, RetryDisposition.CONFIRM_HISTORY)
    if state == "skipped" and category == "unsupported":
        return DeliveryOutcome(DeliveryState.UNSUPPORTED, category)
    semantic_state = DeliveryState.RETRY_PENDING if state == "queued" else DeliveryState(state)
    return DeliveryOutcome(semantic_state, category)


def aggregate_delivery_states(states: Iterable[str], *, household: bool = False) -> str:
    """Keep the existing owner and household aggregation truth tables."""
    values = set(states)
    has_failure = bool(values.intersection({"failed", "partial"}))
    has_success = "success" in values
    has_queued = "queued" in values
    if household and has_success and len(values - {"skipped"}) > 1:
        return "partial"
    if has_failure and (has_success or has_queued):
        return "partial"
    if has_failure:
        return "failed"
    if has_queued:
        return "queued"
    if has_success:
        return "success"
    return "skipped"

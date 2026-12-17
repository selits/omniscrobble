"""Structured failure alert classification, incident keys, and actionable formatting."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal

from app.plex_parser import ParsedMedia
from app.services.result_normalizer import DeliveryState, RetryDisposition, delivery_outcome, normalize_result

FailureCategory = Literal[
    "watch_history",
    "collection_quota",
    "collection_failure",
    "realtime_playback",
    "reconciliation",
    "cowatch",
    "rating",
    "operational",
]
FailureAlertMode = Literal["off", "first_incident", "terminal_only", "all"]
TrackerOverrideMode = Literal["inherit", "off", "first_incident", "terminal_only"]

_TRACKER_LABELS: dict[str, str] = {
    "trakt": "Trakt",
    "simkl": "Simkl",
    "anilist": "AniList",
    "mal": "MyAnimeList",
    "tmdb": "TMDb",
    "letterboxd": "Letterboxd",
    "system": "System",
}

_OPERATION_LABELS: dict[str, str] = {
    "watch_history": "watch-history sync",
    "realtime_playback": "real-time playback sync",
    "collection": "collection import",
    "rating": "rating sync",
    "reconciliation": "reconciliation sync",
    "backup": "scheduled backup",
}

_REASON_DESCRIPTIONS: dict[str, str] = {
    "collection_limit_reached": "Trakt collection limit reached",
    "id_err": "The provider could not resolve the media identifier (id_err)",
    "not_found": "The provider did not match this item in its catalog",
    "rate_limited": "The provider rate limit was reached",
    "transient": "Temporary provider or network error",
    "auth_required": "Authentication expired or requires reauthorization",
    "uncertain_history": "Delivery outcome is uncertain; confirm history before replaying",
    "permanent": "The provider rejected the request",
    "unknown_failure": "Reason unavailable",
}

_REALTIME_OPERATIONS = frozenset(
    {
        "realtime_playback",
        "scrobble_start",
        "scrobble_pause",
        "scrobble_stop_uncompleted",
        "playback_start",
        "playback_pause",
        "playback_stop",
        "playback_stopped",
        "media.play",
        "media.pause",
        "media.resume",
    }
)
_HISTORY_OPERATIONS = frozenset(
    {
        "watch_history",
        "sync_history",
        "scrobble_stop",
        "mark_watched",
        "manual_scrobble",
        "media.scrobble",
        "simkl_sync_history",
        "simkl_scrobble_stop",
    }
)
_COLLECTION_OPERATIONS = frozenset({"collection", "sync_collection", "library.new"})
_RATING_OPERATIONS = frozenset({"rating", "rate", "sync_ratings", "media.rate"})
_RECONCILIATION_OPERATIONS = frozenset({"reconciliation", "reverse_sync"})


@dataclass(frozen=True)
class FailureAlertContext:
    """Normalized, privacy-safe failure context used for policy, dedup, and formatting."""

    category: FailureCategory
    tracker: str
    tracker_label: str
    account_scope: str
    is_household: bool
    operation_kind: str
    reason_code: str
    outcome: str
    retry_disposition: str
    is_terminal: bool
    operation_id: str | None
    item_fingerprint: str
    display_title: str | None
    partial_success_trackers: tuple[str, ...] = ()
    user: str = ""
    http_status: int | None = None


def normalize_tracker_key(failed_tracker: str) -> str:
    lowered = str(failed_tracker or "").strip().lower()
    if lowered in {"trakt", "trakt collection"} or lowered.startswith("trakt"):
        return "trakt"
    if lowered.startswith("simkl"):
        return "simkl"
    if lowered.startswith("anilist"):
        return "anilist"
    if lowered in {"mal", "myanimelist"} or "myanimelist" in lowered:
        return "mal"
    if lowered.startswith("tmdb"):
        return "tmdb"
    if lowered.startswith("letterboxd"):
        return "letterboxd"
    return "system"


def opaque_account_scope(account_scope: str | None = None, *, is_household: bool = False) -> str:
    raw = str(account_scope or "").strip()
    if not raw or raw.lower() in {"primary", "default"}:
        return "household:shared" if is_household else "primary"
    if raw.startswith("household:"):
        return raw
    digest = hashlib.sha256(raw.casefold().encode("utf-8")).hexdigest()[:12]
    prefix = "household" if is_household else "account"
    return f"{prefix}:{digest}"


def compute_media_fingerprint(media: ParsedMedia | None) -> str:
    if media is None:
        return hashlib.sha256(b"unknown").hexdigest()[:24]
    payload = {
        "media_type": media.media_type,
        "title": media.title or "",
        "show_title": media.show_title or "",
        "season": media.season,
        "episode": media.episode,
        "year": media.year,
        "ids": {str(k): str(v) for k, v in sorted((media.ids or {}).items())},
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:24]


def _normalize_operation_kind(operation: str | None, failed_tracker: str, media: ParsedMedia | None) -> str:
    op = str(operation or "").strip().lower()
    if op in _COLLECTION_OPERATIONS or "collection" in failed_tracker.lower():
        return "collection"
    if op in _REALTIME_OPERATIONS:
        return "realtime_playback"
    if op in _HISTORY_OPERATIONS:
        return "watch_history"
    if op in _RATING_OPERATIONS:
        return "rating"
    if op in _RECONCILIATION_OPERATIONS:
        return "reconciliation"
    if op == "backup":
        return "backup"
    if media is not None:
        event = str(getattr(media, "event", "") or "").lower()
        if event in _COLLECTION_OPERATIONS:
            return "collection"
        if event in _RATING_OPERATIONS:
            return "rating"
        if event in {"media.play", "media.pause", "media.resume"}:
            return "realtime_playback"
        if event in {"media.scrobble", "manual.scrobble"}:
            return "watch_history"
    return "unknown"


def _normalize_reason_code(
    error_msg: str,
    result: Any,
    operation_kind: str,
    *,
    is_retryable: bool,
) -> tuple[str, str, str, bool, int | None]:
    effective_result: Any = result
    if effective_result is None:
        effective_result = {"status": "error", "error": str(error_msg or "")}
    duplicate_sensitive = operation_kind == "watch_history"
    outcome = delivery_outcome(effective_result, duplicate_sensitive=duplicate_sensitive)
    norm = normalize_result(effective_result)
    raw_text = f"{error_msg or ''} {norm.category}".lower()

    if isinstance(effective_result, dict):
        raw_reason = str(effective_result.get("reason") or "").strip().lower()
        if raw_reason == "id_err" or "id_err" in raw_text:
            return "id_err", DeliveryState.FAILED.value, RetryDisposition.NONE.value, True, outcome.status_code or 404
        if raw_reason == "not_found" or "did not match" in raw_text:
            return (
                "not_found",
                DeliveryState.FAILED.value,
                RetryDisposition.NONE.value,
                True,
                outcome.status_code or 422,
            )

    if norm.category == "collection_limit_reached" or (
        operation_kind == "collection" and "collection_limit_reached" in raw_text
    ):
        return (
            "collection_limit_reached",
            DeliveryState.FAILED.value,
            RetryDisposition.NONE.value,
            True,
            outcome.status_code or 420,
        )

    if outcome.retry == RetryDisposition.CONFIRM_HISTORY or outcome.state == DeliveryState.UNCERTAIN:
        return (
            "uncertain_history",
            DeliveryState.UNCERTAIN.value,
            RetryDisposition.CONFIRM_HISTORY.value,
            True,
            outcome.status_code,
        )

    if norm.category == "authorization_or_configuration" or outcome.status_code in {401, 403}:
        return (
            "auth_required",
            DeliveryState.FAILED.value,
            RetryDisposition.NONE.value,
            True,
            outcome.status_code,
        )

    if outcome.status_code == 429 or "rate_limited" in raw_text or "rate limit" in raw_text:
        retry_disp = RetryDisposition.AUTOMATIC.value if is_retryable else outcome.retry.value
        is_term = not (is_retryable or retry_disp == RetryDisposition.AUTOMATIC.value)
        state = DeliveryState.RETRY_PENDING.value if not is_term else DeliveryState.FAILED.value
        return "rate_limited", state, retry_disp, is_term, 429

    if norm.category == "transient" or is_retryable or outcome.retry == RetryDisposition.AUTOMATIC:
        retry_disp = (
            RetryDisposition.AUTOMATIC.value
            if (is_retryable or outcome.retry == RetryDisposition.AUTOMATIC)
            else RetryDisposition.NONE.value
        )
        is_term = retry_disp != RetryDisposition.AUTOMATIC.value
        state = DeliveryState.RETRY_PENDING.value if not is_term else DeliveryState.FAILED.value
        return "transient", state, retry_disp, is_term, outcome.status_code

    if norm.category == "permanent" or (outcome.status_code is not None and 400 <= outcome.status_code < 500):
        return "permanent", DeliveryState.FAILED.value, RetryDisposition.NONE.value, True, outcome.status_code

    return "unknown_failure", DeliveryState.FAILED.value, RetryDisposition.NONE.value, True, outcome.status_code


def classify_failure_alert(
    media: ParsedMedia | None,
    failed_tracker: str,
    error_msg: str,
    *,
    user: str = "",
    is_retryable: bool = False,
    operation: str | None = None,
    result: Any = None,
    operation_id: str | None = None,
    is_household: bool = False,
    account_scope: str | None = None,
    partial_success_trackers: tuple[str, ...] | list[str] = (),
    retry_disposition: str | None = None,
    redact_title: bool = False,
) -> FailureAlertContext:
    """Build a normalized, privacy-safe FailureAlertContext from a failure signal."""
    tracker = normalize_tracker_key(failed_tracker)
    tracker_label = _TRACKER_LABELS.get(tracker, failed_tracker or "Tracker")
    operation_kind = _normalize_operation_kind(operation, failed_tracker, media)
    reason_code, outcome, inferred_retry, is_terminal, http_status = _normalize_reason_code(
        error_msg,
        result,
        operation_kind,
        is_retryable=is_retryable,
    )
    if retry_disposition is not None:
        inferred_retry = retry_disposition
        is_terminal = retry_disposition != RetryDisposition.AUTOMATIC.value
        if not is_terminal:
            outcome = DeliveryState.RETRY_PENDING.value
        elif retry_disposition == RetryDisposition.CONFIRM_HISTORY.value:
            outcome = DeliveryState.UNCERTAIN.value

    if operation_kind == "collection" and reason_code == "collection_limit_reached":
        category: FailureCategory = "collection_quota"
    elif is_household:
        category = "cowatch"
    elif operation_kind == "collection":
        category = "collection_failure"
    elif operation_kind == "realtime_playback":
        category = "realtime_playback"
    elif operation_kind == "watch_history":
        category = "watch_history"
    elif operation_kind == "reconciliation":
        category = "reconciliation"
    elif operation_kind == "rating":
        category = "rating"
    else:
        category = "operational"

    scope = opaque_account_scope(account_scope, is_household=is_household)
    raw_title = (media.title or "").strip() if media is not None else ""
    if media is not None and media.media_type == "episode" and media.show_title:
        season = f"S{media.season:02d}" if media.season is not None else ""
        episode = f"E{media.episode:02d}" if media.episode is not None else ""
        code = f"{season}{episode}"
        raw_title = f"{media.show_title} {code}".strip() if code else media.show_title
    display_title = None if (redact_title or is_household or not raw_title) else raw_title[:120]

    clean_partial = tuple(
        _TRACKER_LABELS.get(normalize_tracker_key(t), str(t).capitalize())
        for t in partial_success_trackers
        if str(t).strip()
    )

    return FailureAlertContext(
        category=category,
        tracker=tracker,
        tracker_label=tracker_label,
        account_scope=scope,
        is_household=is_household,
        operation_kind=operation_kind,
        reason_code=reason_code,
        outcome=outcome,
        retry_disposition=inferred_retry,
        is_terminal=is_terminal,
        operation_id=operation_id.strip() if isinstance(operation_id, str) and operation_id.strip() else None,
        item_fingerprint=compute_media_fingerprint(media),
        display_title=display_title,
        partial_success_trackers=clean_partial,
        user=str(user or ""),
        http_status=http_status,
    )


def build_incident_key(ctx: FailureAlertContext) -> str:
    """Create a deterministic, title-free, secret-free incident deduplication key."""
    if ctx.category == "collection_quota":
        return f"quota:{ctx.tracker}:{ctx.account_scope}:collection:collection_limit_reached"
    if ctx.category == "realtime_playback":
        return f"playback:{ctx.tracker}:{ctx.account_scope}:{ctx.item_fingerprint}:{ctx.reason_code}"
    item_or_op = ctx.operation_id or ctx.item_fingerprint
    return f"failure:{ctx.category}:{ctx.tracker}:{ctx.account_scope}:{item_or_op}:{ctx.reason_code}"


def format_failure_alert_message(
    ctx: FailureAlertContext,
    *,
    action_url: str | None = None,
    is_reminder: bool = False,
    suppressed_count: int = 0,
    is_sample: bool = False,
) -> tuple[str, str]:
    """Format an actionable, privacy-safe failure notification title and body."""
    sample_prefix = "[Sample] " if is_sample else ""
    if ctx.category == "collection_quota":
        title = f"{sample_prefix}{ctx.tracker_label} collection limit reached"
        reminder_note = (
            f" ({suppressed_count} additional title(s) suppressed while unresolved.)"
            if is_reminder and suppressed_count > 0
            else ""
        )
        body = (
            f"{ctx.tracker_label} collection limit reached. Automatic collection imports are blocked. "
            "Watch-history syncing is unaffected by this collection error. "
            "Disable automatic collection adds in Settings or resolve the quota. "
            f"No retry was queued.{reminder_note}"
        )
        if action_url:
            body += f" Review: {action_url}"
        return title, body

    op_label = _OPERATION_LABELS.get(ctx.operation_kind, "sync")
    scope_prefix = "Household " if ctx.is_household else ""
    title_part = f" — {ctx.display_title}" if ctx.display_title else ""
    title = f"{sample_prefix}{scope_prefix}{ctx.tracker_label} {op_label} failed{title_part}"

    reason_text = _REASON_DESCRIPTIONS.get(ctx.reason_code, "Reason unavailable")
    if ctx.http_status and ctx.reason_code in {"permanent", "transient", "auth_required", "rate_limited"}:
        reason_text = f"{reason_text} (HTTP {ctx.http_status})"

    if ctx.retry_disposition == RetryDisposition.AUTOMATIC.value:
        retry_text = "Automatic retry queued"
    elif ctx.retry_disposition == RetryDisposition.CONFIRM_HISTORY.value:
        retry_text = "Manual confirmation required before replay"
    else:
        retry_text = "No retry was queued"

    partial_note = (
        f" Other trackers succeeded: {', '.join(ctx.partial_success_trackers)}." if ctx.partial_success_trackers else ""
    )
    reminder_note = (
        f" ({suppressed_count} total suppressed alert(s) while unresolved.)"
        if is_reminder and suppressed_count > 0
        else ""
    )
    body = (
        f"{scope_prefix}{ctx.tracker_label} {op_label} failed{title_part}. "
        f"{reason_text}. Retry: {retry_text}.{partial_note}{reminder_note} "
        "Open Activity or Queue for details."
    )
    if action_url:
        body += f" {action_url}"
    return title, body


def format_recovery_alert_message(
    tracker: str,
    account_scope: str,
    operation_kind: str,
    *,
    action_url: str | None = None,
) -> tuple[str, str]:
    """Format an optional incident recovery notice."""
    tracker_label = _TRACKER_LABELS.get(normalize_tracker_key(tracker), tracker.capitalize())
    op_label = _OPERATION_LABELS.get(operation_kind, "sync")
    scope_label = "household " if account_scope.startswith("household:") else ""
    title = f"{tracker_label} {op_label} recovered"
    body = f"Previous {scope_label}{tracker_label} {op_label} incident has cleared after a confirmed delivery."
    if action_url:
        body += f" {action_url}"
    return title, body

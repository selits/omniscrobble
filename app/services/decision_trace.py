"""Compact, privacy-safe decision pipeline traces for processed media events."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_ACTIVE_TRACE: ContextVar[list[dict[str, Any]] | None] = ContextVar("active_decision_trace", default=None)


@contextmanager
def capture_decision_trace() -> Iterator[list[dict[str, Any]]]:
    """Capture the decision trace produced inside a nested media processing call."""
    bucket: list[dict[str, Any]] = []
    token = _ACTIVE_TRACE.set(bucket)
    try:
        yield bucket
    finally:
        _ACTIVE_TRACE.reset(token)


def record_decision_trace(trace: list[dict[str, Any]]) -> None:
    """Publish a decision trace into the enclosing capture_decision_trace scope, if any."""
    bucket = _ACTIVE_TRACE.get()
    if bucket is not None:
        bucket[:] = [dict(step) for step in trace if isinstance(step, dict)]


VALID_TRACE_STATUSES = frozenset({"pass", "skip", "hold", "fail"})
_DELIVERY_STATE_LABELS = {
    "success": "ok",
    "queued": "queued",
    "failed": "failed",
    "skipped": "skipped",
    "partial": "partial",
}


def make_trace_step(gate: str, status: str, detail: str = "") -> dict[str, str]:
    """Create one compact, normalized gate step for a decision trace."""
    normalized_status = status if status in VALID_TRACE_STATUSES else "pass"
    step: dict[str, str] = {"gate": str(gate).strip(), "status": normalized_status}
    cleaned_detail = str(detail or "").strip()
    if cleaned_detail:
        step["detail"] = cleaned_detail[:180]
    return step


def normalize_source_label(server_type: str | None, endpoint_name: str | None = None) -> str:
    """Resolve a short server/source label without hostnames or URLs."""
    raw = str(server_type or endpoint_name or "webhook").strip().lower()
    mapping = {
        "webhook": "plex",
        "webhook_jellyfin": "jellyfin",
        "webhook_emby": "emby",
        "webhook_tautulli": "tautulli",
        "api_scrobble": "standalone",
    }
    if raw in mapping:
        return mapping[raw]
    if raw.startswith("debug_replay_"):
        return raw.removeprefix("debug_replay_") or "replay"
    return raw


def build_delivery_step(
    delivery: Mapping[str, str] | None,
    *,
    fallback_status: str = "pass",
    fallback_detail: str = "",
) -> dict[str, str]:
    """Summarize tracker delivery states into a single compact delivery gate step."""
    entries = {
        str(tracker).lower(): str(state).lower()
        for tracker, state in (delivery or {}).items()
        if str(state).lower() in _DELIVERY_STATE_LABELS
    }
    if not entries:
        return make_trace_step("delivery", fallback_status, fallback_detail)

    parts = [f"{tracker}: {_DELIVERY_STATE_LABELS[state]}" for tracker, state in entries.items()]
    detail = ", ".join(parts)
    states = set(entries.values())
    if "failed" in states:
        status = "fail"
    elif "queued" in states or "partial" in states:
        status = "hold"
    elif "success" in states:
        status = "pass"
    else:
        status = "skip"
    return make_trace_step("delivery", status, detail)


def update_trace_delivery(
    trace: list[dict[str, Any]] | None,
    delivery: Mapping[str, str] | None,
) -> list[dict[str, str]] | None:
    """Update or append the delivery gate step in-place when tracker outcomes arrive."""
    if not isinstance(trace, list) or not trace:
        return trace
    step = build_delivery_step(delivery)
    for index, existing in enumerate(trace):
        if isinstance(existing, dict) and existing.get("gate") == "delivery":
            trace[index] = step
            return trace
    trace.append(step)
    return trace


def build_progress_step(
    *,
    status: str,
    reason: str,
    source: str,
    incoming: float | None,
    accepted: float | None,
    previous: float | None = None,
    previous_age: float | None = None,
    previous_source: str | None = None,
    cache_freshness: str | None = None,
) -> dict[str, str]:
    """Build a safe trace from measurement values and fixed source and reason labels."""
    details = {
        "measured_progress": "Measured progress",
        "cached_progress": "Recovered measured progress",
        "cached_duration": "Combined webhook offset with cached runtime",
        "terminal_lookup": "Refreshed from Plex",
        "terminal_recheck": "Refreshed from deferred Plex check",
        "corroborated_watched": "Corroborated Plex watched state",
        "waiting_for_plex": "Waiting for Plex",
        "playback_changed": "Playback changed during the Plex lookup",
        "playback_closed": "Playback already ended",
        "playback_superseded": "A newer Plex transition was accepted",
        "stale_cache": "Cached position expired",
        "runtime_mismatch": "Runtime changed without a measured position",
        "invalid_offset": "Invalid webhook offset",
        "missing_duration": "Runtime unavailable",
        "missing_offset": "Measured position unavailable",
    }
    parts = [details[reason]]
    parts.append(f"Incoming {incoming:.1f}%" if incoming is not None else "Incoming unknown")
    parts.append(f"accepted {accepted:.1f}%" if accepted is not None else "accepted unknown")
    if previous is not None:
        age = f" ({previous_age:.0f}s old)" if previous_age is not None else ""
        parts.append(f"previous {previous:.1f}%{age}")
    step = make_trace_step("progress", status, ", ".join(parts))
    step.update(reason_code=reason, source=source)
    for key, value in (
        ("incoming_percent", incoming),
        ("accepted_percent", accepted),
        ("previous_percent", previous),
        ("previous_age_seconds", previous_age),
    ):
        if value is not None:
            step[key] = str(value)
    if previous_source is not None:
        step["previous_source"] = previous_source
    if cache_freshness is not None:
        step["cache_freshness"] = cache_freshness
    return step


def build_threshold_step(
    *,
    event: str,
    media_type: str,
    progress: float | None,
    threshold: float,
    scrobble_mode: str = "scrobble",
    already_scrobbled: bool = False,
    sync_collection: bool = True,
    sync_collection_detail: str | None = None,
    corroborated_plex_watched: bool = False,
) -> dict[str, str] | None:
    """Build the threshold/trigger evaluation gate step for a media event."""
    if already_scrobbled:
        return make_trace_step("threshold", "skip", "Watch already recorded for this playback session")

    kind = "movie" if media_type == "movie" else "episode"
    if event == "library.new":
        if not sync_collection:
            return make_trace_step(
                "threshold",
                "skip",
                sync_collection_detail or "Collection sync disabled (SYNC_COLLECTION=false)",
            )
        return make_trace_step("threshold", "pass", "Collection sync enabled")
    if event == "media.rate":
        return make_trace_step("threshold", "pass", "Rating event")
    if progress is None:
        if corroborated_plex_watched and event == "media.scrobble":
            if threshold <= 90.0:
                return make_trace_step(
                    "threshold",
                    "pass",
                    f"Corroborated Plex completion (>= 90.0% >= {threshold:.1f}% {kind} threshold)",
                )
            return make_trace_step(
                "threshold",
                "skip",
                f"Corroborated Plex completion cannot establish {threshold:.1f}% {kind} threshold",
            )
        return make_trace_step("threshold", "skip", "Measured playback progress is unavailable")
    if event == "media.scrobble":
        if progress >= threshold:
            return make_trace_step("threshold", "pass", f"{progress:.1f}% >= {threshold:.1f}% {kind} threshold")
        return make_trace_step("threshold", "skip", f"{progress:.1f}% < {threshold:.1f}% {kind} threshold")
    if scrobble_mode != "scrobble" and event in {"media.play", "media.resume", "media.pause", "media.stop"}:
        return make_trace_step("threshold", "skip", f"SCROBBLE_MODE={scrobble_mode} ignores {event}")
    if event in {"media.play", "media.resume"}:
        return make_trace_step("threshold", "pass", f"Live playback ({progress:.1f}%)")
    if event == "media.pause":
        if progress >= threshold:
            return make_trace_step(
                "threshold",
                "pass",
                f"Paused at {progress:.1f}% >= {threshold:.1f}% {kind} threshold",
            )
        return make_trace_step(
            "threshold",
            "pass",
            f"Paused at {progress:.1f}% (< {threshold:.1f}% {kind} threshold)",
        )
    if event == "media.stop":
        if progress >= threshold:
            return make_trace_step("threshold", "pass", f"{progress:.1f}% >= {threshold:.1f}% {kind} threshold")
        return make_trace_step("threshold", "skip", f"{progress:.1f}% < {threshold:.1f}% {kind} threshold")
    return make_trace_step("threshold", "skip", f"Event '{event}' is not a playback trigger")


def build_base_trace(
    *,
    source: str,
    media_filter_status: str = "pass",
    media_filter_detail: str = "",
    include_incognito: bool = True,
) -> list[dict[str, str]]:
    """Build the standard pre-rule gate prefix for an admitted event."""
    steps = [
        make_trace_step("auth", "pass"),
        make_trace_step("server_enabled", "pass", source),
        make_trace_step("user_allowed", "pass"),
        make_trace_step("media_filter", media_filter_status, media_filter_detail),
    ]
    if include_incognito:
        steps.append(make_trace_step("incognito", "pass"))
    return steps


_MEMBER_VISIBLE_TRACKERS = frozenset({"trakt", "simkl", "anilist", "mal", "tmdb", "letterboxd"})


def project_member_decision_trace(
    trace: list[dict[str, Any]] | None,
    tracker_delivery: Mapping[str, str] | None = None,
) -> list[dict[str, str]]:
    """Return a member-safe trace omitting household routing, mirroring, filter regexes, and raw exceptions."""
    if not isinstance(trace, list):
        return []
    personal_delivery = {
        str(tracker).lower(): str(state).lower()
        for tracker, state in (tracker_delivery or {}).items()
        if str(tracker).lower() in _MEMBER_VISIBLE_TRACKERS
    }
    projected: list[dict[str, str]] = []
    for raw_step in trace:
        if not isinstance(raw_step, Mapping):
            continue
        gate = str(raw_step.get("gate") or "").strip()
        if gate not in {
            "auth",
            "server_enabled",
            "user_allowed",
            "media_filter",
            "incognito",
            "automation_rule",
            "threshold",
            "delivery",
            "loop_prevention",
        }:
            continue
        status = str(raw_step.get("status") or "pass").lower()
        if gate == "media_filter" and status != "pass":
            projected.append(make_trace_step(gate, status, "Excluded by media filter"))
        elif gate == "delivery":
            has_pending_state = any(state in {"queued", "partial"} for state in personal_delivery.values())
            if status == "hold" and not has_pending_state:
                projected.append(make_trace_step("delivery", "hold", "Held for review"))
            elif personal_delivery:
                projected.append(build_delivery_step(personal_delivery))
            elif status == "fail":
                projected.append(make_trace_step("delivery", "fail", "Delivery failed"))
            elif status == "hold":
                projected.append(make_trace_step("delivery", "hold", "Held or queued for delivery"))
            elif status == "skip":
                projected.append(make_trace_step("delivery", "skip", "Skipped"))
            else:
                projected.append(make_trace_step("delivery", status))
        else:
            projected.append(make_trace_step(gate, status))
    return projected


def build_automation_rule_step(rule_evaluation: Mapping[str, Any] | None) -> dict[str, str]:
    """Translate an automation_rules evaluation dict into a gate step."""
    if not isinstance(rule_evaluation, Mapping):
        return make_trace_step("automation_rule", "pass")
    decision = str(rule_evaluation.get("decision") or "allow").lower()
    matched = rule_evaluation.get("matched_rule")
    matched_name = ""
    if isinstance(matched, Mapping):
        matched_name = str(matched.get("name") or matched.get("id") or "").strip()
    elif isinstance(matched, str):
        matched_name = matched.strip()
    reason = str(rule_evaluation.get("reason") or "").strip()

    if decision == "suppress":
        return make_trace_step("automation_rule", "skip", reason or f"Suppressed by {matched_name or 'rule'}")
    if decision == "review":
        return make_trace_step("automation_rule", "hold", reason or f"Held for review by {matched_name or 'rule'}")
    if decision == "route":
        detail = f"Routed by {matched_name}" if matched_name else (reason or "Routed by rule")
        return make_trace_step("automation_rule", "pass", detail)
    return make_trace_step("automation_rule", "pass", f"Matched {matched_name}" if matched_name else "")

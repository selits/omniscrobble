"""Disclosure rules for records produced before viewing admission."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from app.services.decision_trace import project_member_decision_trace
from app.services.eligibility import is_viewing_observation

ACTIVITY_SESSION_KEY = "_incognito_session"
ActivityProjection = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
LogTimeFilter = Callable[[str | None], bool]

_SOURCE_TYPES = frozenset({"stream", "manual_reconcile"})
_STREAM_EVENTS = frozenset({"media.play", "media.pause", "media.resume", "media.stop"})
_MANUAL_RECONCILE_EVENTS = frozenset({"manual.scrobble", "reconciliation", "reverse_sync"})
_MANUAL_RECONCILE_ACTIONS = frozenset({"mark_watched", "manual_scrobble", "reconcile"})


def classify_event_source_type(
    event: str | None,
    *,
    server: str | None = None,
    action: str | None = None,
    has_active_session: bool = False,
) -> str | None:
    """Classify playback origin as 'stream' (real play) vs 'manual_reconcile'."""
    ev = str(event or "").strip().lower()
    srv = str(server or "").strip().lower()
    act = str(action or "").strip().lower()
    if srv == "tautulli" or ev in _STREAM_EVENTS:
        return "stream"
    if ev == "media.scrobble":
        return "stream" if has_active_session else "manual_reconcile"
    if ev in _MANUAL_RECONCILE_EVENTS:
        return "manual_reconcile"
    if act in _MANUAL_RECONCILE_ACTIONS and not has_active_session and srv != "tautulli":
        return "manual_reconcile"
    return None


_FILTER_LOG = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} \[\w+\] plex_trakt_scrobbler: )?"
    r"Rules filter: bypassing event '([^'\r\n]*)' for '"
)
_ARCHIVE_HEADER = re.compile(rb"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \[\w+\] [^:]+: ")

_PERSONAL_TRACKERS = {"trakt", "simkl", "anilist", "mal", "tmdb", "letterboxd"}
_DELIVERY_STATES = {"success", "queued", "failed", "skipped", "partial"}
_RESULT_STATES = _DELIVERY_STATES | {
    "ok",
    "ignored",
    "pending_review",
    "error",
    "suppressed",
    "bypassed",
    "200",
    "201",
    "500",
    "502",
    "503",
    "504",
}


def _visible_status(value: Any) -> str | None:
    return value if isinstance(value, str) and value in _RESULT_STATES else None


def project_dashboard_activity(
    event: Mapping[str, Any], *, member: bool, mask_username: Callable[[str | None], str]
) -> dict[str, Any]:
    """Build the same non-admin activity row for the dashboard and its feed."""
    raw_delivery = event.get("tracker_delivery")
    delivery = (
        {
            tracker: state
            for tracker, state in raw_delivery.items()
            if tracker in _PERSONAL_TRACKERS and isinstance(state, str) and state in _DELIVERY_STATES
        }
        if isinstance(raw_delivery, Mapping)
        else {}
    )
    row = {key: event.get(key) for key in ("timestamp", "event", "action", "title", "type", "progress")}
    raw_source_type = event.get("source_type")
    row.update(
        user=event.get("user") if member else mask_username(event.get("user")),
        is_anime=bool(event.get("is_anime")),
        show_title=event.get("show_title") if member else None,
        source_type=raw_source_type if isinstance(raw_source_type, str) and raw_source_type in _SOURCE_TYPES else None,
        tracker_delivery=delivery,
        delivery_status=_visible_status(event.get("delivery_status")),
        result_status=_visible_status(event.get("result_status")),
    )
    if member:
        rule = event.get("rule_evaluation")
        decision = rule.get("decision") if isinstance(rule, Mapping) else None
        source = event.get("server")
        row.update(
            event_id=event.get("event_id"),
            operation_id=event.get("operation_id"),
            server=source if source in ("plex", "jellyfin", "emby", "tautulli") else None,
            rule_evaluation={"decision": decision} if decision in ("allow", "suppress", "review", "route") else None,
            decision_trace=project_member_decision_trace(event.get("decision_trace"), delivery),
        )
    else:
        row["cowatch_status"] = None
    return row


def visible_activity_rows(document: object) -> list[dict[str, Any]]:
    """Exclude recorded viewing bypasses without matching or rewriting other occurrences."""
    if not isinstance(document, list):
        return []
    return [
        row
        for row in document
        if isinstance(row, dict) and not (row.get("action") == "bypassed" and is_viewing_observation(row.get("event")))
    ]


def visible_activity_json(
    payload: bytes,
    project: ActivityProjection | None = None,
    *,
    session_keys: Mapping[str, str] | None = None,
) -> bytes:
    """Project an activity file into a backup or a restored activity file."""
    document = json.loads(payload)
    visible = visible_activity_rows(document)
    if session_keys:
        visible = [
            {**row, ACTIVITY_SESSION_KEY: session_keys[key]}
            if isinstance(key := row.get(ACTIVITY_SESSION_KEY), str) and key in session_keys
            else row
            for row in visible
        ]
    if project is not None:
        visible = project(visible)
    return payload if visible == document else json.dumps(visible, ensure_ascii=False).encode("utf-8")


def is_excluded_activity_log(message: str) -> bool:
    """Identify historical media-filter diagnostics by the event they recorded."""
    matched = _FILTER_LOG.match(message)
    return matched is not None and is_viewing_observation(matched[1])


def visible_log_lines(lines: Iterable[bytes], permits_time: LogTimeFilter | None = None) -> Iterator[bytes]:
    """Omit excluded archive records and their continuation lines."""
    excluded = permits_time is not None and not permits_time(None)
    for line in lines:
        header = _ARCHIVE_HEADER.match(line)
        if header:
            excluded = (
                permits_time is not None and not permits_time(header[1].decode("ascii"))
            ) or is_excluded_activity_log(line[header.end() :].decode("utf-8", errors="replace"))
        elif is_excluded_activity_log(line.decode("utf-8", errors="replace")):
            excluded = True
        if not excluded:
            yield line

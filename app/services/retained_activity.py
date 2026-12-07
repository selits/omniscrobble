"""Disclosure rules for records produced before viewing admission."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from app.services.eligibility import is_viewing_observation

ACTIVITY_SESSION_KEY = "_incognito_session"
ActivityProjection = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
LogTimeFilter = Callable[[str | None], bool]

_FILTER_LOG = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} \[\w+\] plex_trakt_scrobbler: )?"
    r"Rules filter: bypassing event '([^'\r\n]*)' for '"
)
_ARCHIVE_HEADER = re.compile(rb"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \[\w+\] [^:]+: ")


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

"""Disclosure rules for records produced before viewing admission."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from typing import Any

from app.services.eligibility import is_viewing_observation

_FILTER_LOG = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} \[\w+\] plex_trakt_scrobbler: )?"
    r"Rules filter: bypassing event '([^'\r\n]*)' for '"
)
_ARCHIVE_HEADER = re.compile(rb"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z \[\w+\] [^:]+: ")


def visible_activity_rows(document: object) -> list[dict[str, Any]]:
    """Exclude recorded viewing bypasses without matching or rewriting other occurrences."""
    if not isinstance(document, list):
        return []
    return [
        row
        for row in document
        if isinstance(row, dict) and not (row.get("action") == "bypassed" and is_viewing_observation(row.get("event")))
    ]


def visible_activity_json(payload: bytes) -> bytes:
    """Project an activity file into a backup or a restored activity file."""
    document = json.loads(payload)
    visible = visible_activity_rows(document)
    return payload if visible == document else json.dumps(visible, ensure_ascii=False).encode("utf-8")


def is_excluded_activity_log(message: str) -> bool:
    """Identify historical media-filter diagnostics by the event they recorded."""
    matched = _FILTER_LOG.match(message)
    return matched is not None and is_viewing_observation(matched[1])


def visible_log_lines(lines: Iterable[bytes]) -> Iterator[bytes]:
    """Omit excluded archive records and their continuation lines."""
    excluded = False
    for line in lines:
        header = _ARCHIVE_HEADER.match(line)
        if header:
            excluded = is_excluded_activity_log(line[header.end() :].decode("utf-8", errors="replace"))
        elif is_excluded_activity_log(line.decode("utf-8", errors="replace")):
            excluded = True
        if not excluded:
            yield line

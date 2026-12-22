"""In-memory raw webhook inspector and payload debugger for Omniscrobble.

Maintains a secure, secret-redacted ring buffer of recent raw incoming payloads
across Plex, Jellyfin, Emby, Radarr, Sonarr, and standalone players, enabling
1-click live payload inspection, filter simulation, and interactive replaying.
"""

from __future__ import annotations

import collections
import datetime
import json
import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache, partial
from typing import Any, Optional, Protocol

from app.clocks import Clock, resolve_clock
from app.operations import OperationContext
from app.plex_parser import ParsedMedia
from app.services.log_manager import is_sensitive_key, sanitize_credentials, sanitize_diagnostic_data
from app.services.operation_conversion import saved_observation_context, source_facts_from_media
from app.services.retained_activity import ACTIVITY_SESSION_KEY, ActivityProjection

logger = logging.getLogger("omniscrobble.webhook_debugger")
MAX_WEBHOOK_CAPTURE_BYTES = 64 * 1024


class TextSanitizer(Protocol):
    def __call__(self, line: str, *, redact_bare_bearer: bool = True) -> str: ...


def sanitize_headers(
    headers: Optional[dict[str, str]], *, sanitize_text: TextSanitizer = sanitize_credentials
) -> dict[str, str]:
    """Return a copy of request headers with sensitive credentials redacted."""
    if not headers:
        return {}
    sanitized: dict[str, str] = {}
    for k, v in headers.items():
        if is_sensitive_key(k):
            sanitized[k] = "[REDACTED]"
        else:
            sanitized[k] = sanitize_text(str(v), redact_bare_bearer=False)
    return sanitized


def sanitize_payload(payload: Any, *, sanitize_text: TextSanitizer = sanitize_credentials) -> Any:
    """Recursively scrub sensitive credential tokens from captured payloads."""
    return sanitize_diagnostic_data(payload, partial(sanitize_text, redact_bare_bearer=False))


def _capture_issue(entry: dict[str, Any]) -> str | None:
    try:
        encoded = json.dumps(entry, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return "Payload could not be captured safely"
    if len(encoded) > MAX_WEBHOOK_CAPTURE_BYTES:
        return "Payload exceeded the diagnostic capture limit"
    return None


def _omit_payload(entry: dict[str, Any], reason: str) -> None:
    entry["payload"] = {"_truncated": True, "reason": reason}
    entry["payload_truncated"] = True


def _bound_capture(entry: dict[str, Any]) -> None:
    """Keep the complete public capture within its serialized byte budget."""
    issue = _capture_issue(entry)
    if issue is None:
        return
    if not entry.get("payload_truncated"):
        _omit_payload(entry, issue)
    if _capture_issue(entry) is not None:
        entry["headers"] = {}
        if _capture_issue(entry) is not None:
            entry["decision_trace"] = []


def _capture_label(
    value: Any, sanitize_text: TextSanitizer, *, limit: int = 256, redact_bare_bearer: bool = False
) -> str:
    if not isinstance(value, str):
        return ""
    clean = sanitize_text(value, redact_bare_bearer=redact_bare_bearer)[:limit]
    return clean.encode("utf-8", errors="replace").decode("utf-8")


@dataclass(frozen=True)
class _WebhookCapture:
    entry: dict[str, Any]
    evidence: dict[str, Any] | None


@dataclass(frozen=True)
class _ListenerAttempt:
    cursor: int
    timestamp: float
    metadata: dict[str, Any]
    evidence: dict[str, Any] | None


class WebhookDebugger:
    """Thread-safe ring buffer capturing raw incoming payloads for diagnostics and replay."""

    def __init__(
        self,
        maxlen: int = 25,
        *,
        clock: Clock | None = None,
        sanitize_text: TextSanitizer = sanitize_credentials,
        project_activity: ActivityProjection = list,
        activity_session_key: Callable[[OperationContext], str | None] | None = None,
        on_listener_attempt: Callable[[dict[str, Any]], Any] | None = None,
    ):
        self._clock = resolve_clock(clock)
        self._sanitize_text = sanitize_text
        self._maxlen = maxlen
        self._project_activity = project_activity
        self._activity_session_key = activity_session_key
        self._on_listener_attempt = on_listener_attempt
        self._buffer: collections.deque[_WebhookCapture] = collections.deque(maxlen=maxlen)
        self._auth_rejections: collections.deque[dict[str, Any]] = collections.deque(maxlen=100)
        self._listener_attempts: collections.deque[_ListenerAttempt] = collections.deque(maxlen=100)
        self._listener_cursor = 0
        self._lock = threading.Lock()

    def record_listener_attempt(
        self, source: str, endpoint: str, status: int, outcome: str, *, capture_id: str | None = None
    ) -> None:
        """Keep transport metadata with a private reference for disclosure checks."""
        now = self._clock()
        metadata = {
            "source": source,
            "endpoint": endpoint,
            "http_status": status,
            "outcome": outcome,
            "timestamp": datetime.datetime.fromtimestamp(now, datetime.timezone.utc).isoformat(),
        }
        with self._lock:
            evidence = None
            if capture_id is not None:
                capture = next((entry for entry in self._buffer if entry.entry["id"] == capture_id), None)
                if capture is None:
                    return
                evidence = capture.evidence
            self._listener_cursor += 1
            cursor = self._listener_cursor
            self._listener_attempts.append(
                _ListenerAttempt(
                    cursor,
                    now,
                    metadata,
                    evidence,
                )
            )
        if self._on_listener_attempt is not None:
            visible = evidence is None or bool(self._project_activity([evidence]))
            if visible:
                self._on_listener_attempt({"cursor": cursor, "attempt": dict(metadata)})

    def get_listener_status(self, since: float | None, after: int | None) -> dict[str, Any]:
        """Start a listener at the current cursor or read the first subsequent attempt."""
        with self._lock:
            if since is None and after is None:
                return {"cursor": self._listener_cursor, "attempt": None}
            cutoff = max(self._clock() - 60, since or 0)
            candidates = [
                attempt
                for attempt in self._listener_attempts
                if attempt.timestamp >= cutoff and (after is None or attempt.cursor > after)
            ]
        evidence = [attempt.evidence for attempt in candidates if attempt.evidence is not None]
        visible_ids = {row["event_id"] for row in self._project_activity(evidence)}
        for attempt in candidates:
            if attempt.evidence is None or attempt.evidence["event_id"] in visible_ids:
                return {"cursor": attempt.cursor, "attempt": dict(attempt.metadata)}
        return {"cursor": after or 0, "attempt": None}

    def record_auth_rejection(self, source: str, endpoint: str) -> None:
        """Record an auth failure without retaining request headers, tokens, payloads, or IPs."""
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc)
        with self._lock:
            self._auth_rejections.append(
                {
                    "source": str(source).lower(),
                    "endpoint": str(endpoint),
                    "timestamp": now.isoformat(),
                    "recorded_at": now.timestamp(),
                }
            )

    def get_auth_rejection_summary(self, window_seconds: int = 86400) -> dict[str, Any]:
        """Summarize recent authentication failures using endpoint counts only."""
        window_seconds = max(1, int(window_seconds))
        cutoff = self._clock() - window_seconds
        with self._lock:
            recent = [item for item in self._auth_rejections if item["recorded_at"] >= cutoff]
        by_endpoint: dict[str, int] = {}
        for item in recent:
            endpoint = item["endpoint"]
            by_endpoint[endpoint] = by_endpoint.get(endpoint, 0) + 1
        return {
            "window_seconds": window_seconds,
            "count": len(recent),
            "last_attempt": recent[-1]["timestamp"] if recent else None,
            "by_endpoint": by_endpoint,
        }

    def record(
        self,
        source: str,
        endpoint: str,
        payload: dict[str, Any],
        headers: Optional[dict[str, str]] = None,
        status: str = "received",
        reason: Optional[str] = None,
        event: Optional[str] = None,
        media_title: Optional[str] = None,
        media: ParsedMedia | None = None,
        decision_trace: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Record an incoming raw webhook event into the ring buffer."""
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc)
        payload_event = payload.get("event") or payload.get("NotificationType") or payload.get("action")
        metadata = payload.get("Metadata") or payload.get("Item")
        metadata_title = metadata.get("title") if isinstance(metadata, dict) else None
        inferred_event = event or payload_event or (media.event if media is not None else None)
        inferred_title = (
            media_title or metadata_title or payload.get("title") or (media.title if media is not None else None)
        )

        try:
            clean_payload = sanitize_payload(payload, sanitize_text=self._sanitize_text)
        except RecursionError:
            clean_payload = None
        clean_headers = sanitize_headers(headers, sanitize_text=self._sanitize_text)
        clean_trace = sanitize_diagnostic_data(list(decision_trace or []), self._sanitize_text)
        entry_id = f"wh_{uuid.uuid4().hex[:8]}"

        entry = {
            "id": entry_id,
            "iso_timestamp": now.isoformat(),
            "timestamp": now.isoformat(),
            "source": _capture_label(source, self._sanitize_text).lower(),
            "endpoint": _capture_label(endpoint, self._sanitize_text),
            "headers": clean_headers,
            "payload": clean_payload,
            "status": _capture_label(status, self._sanitize_text, redact_bare_bearer=True),
            "reason": _capture_label(reason, self._sanitize_text, limit=1024, redact_bare_bearer=True),
            "event": _capture_label(inferred_event, self._sanitize_text) or "unknown",
            "media_title": _capture_label(inferred_title, self._sanitize_text),
            "decision_trace": clean_trace,
        }
        if clean_payload is None:
            _omit_payload(entry, "Payload could not be captured safely")
        _bound_capture(entry)

        evidence = None
        if media is not None:
            context = saved_observation_context(media, source_facts_from_media(media))
            series_ids = {item.provider: item.value for item in context.media[0].series_ids} if context.media else {}
            evidence = {
                "event_id": entry_id,
                "event": media.event,
                "timestamp": entry["timestamp"],
                "media_payload": {
                    "media_type": media.media_type,
                    "ids": dict(media.ids),
                    "series_ids": series_ids,
                    "season": media.season,
                    "episode": media.episode,
                },
            }
            if self._activity_session_key is not None:
                key = self._activity_session_key(context)
                if key is not None:
                    evidence[ACTIVITY_SESSION_KEY] = key

        with self._lock:
            self._buffer.appendleft(_WebhookCapture(entry, evidence))

        return dict(entry)

    def get_history(self, limit: int = 15) -> list[dict[str, Any]]:
        """Return the most recent webhook payloads eligible for disclosure."""
        with self._lock:
            captures = list(self._buffer)
        return self._visible_entries(captures)[:limit]

    def get_payload(self, entry_id: str) -> Optional[dict[str, Any]]:
        """Find a specific recorded webhook payload by unique ID."""
        with self._lock:
            captures = [capture for capture in self._buffer if capture.entry["id"] == entry_id]
        return next(iter(self._visible_entries(captures)), None)

    def _visible_entries(self, captures: list[_WebhookCapture]) -> list[dict[str, Any]]:
        evidence = [capture.evidence for capture in captures if capture.evidence is not None]
        visible_ids = {row["event_id"] for row in self._project_activity(evidence)}
        return [
            dict(capture.entry)
            for capture in captures
            if capture.evidence is None or capture.entry["id"] in visible_ids
        ]

    def update_status(
        self,
        entry_id: str,
        status: str,
        reason: Optional[str] = None,
        decision_trace: Optional[list[dict[str, Any]]] = None,
    ) -> bool:
        """Update the processing outcome for a captured webhook."""
        with self._lock:
            for index, capture in enumerate(self._buffer):
                if capture.entry["id"] == entry_id:
                    item = dict(capture.entry)
                    item["status"] = _capture_label(status, self._sanitize_text, redact_bare_bearer=True)
                    if reason:
                        item["reason"] = _capture_label(
                            str(reason), self._sanitize_text, limit=1024, redact_bare_bearer=True
                        )
                    if decision_trace is not None:
                        item["decision_trace"] = sanitize_diagnostic_data(list(decision_trace), self._sanitize_text)
                    _bound_capture(item)
                    self._buffer[index] = _WebhookCapture(item, capture.evidence)
                    return True
        return False

    def clear(self) -> None:
        """Purge the in-memory ring buffer."""
        with self._lock:
            self._buffer.clear()
            self._auth_rejections.clear()
            self._listener_attempts.clear()


@lru_cache(maxsize=1)
def _legacy_default() -> WebhookDebugger:
    """Construct the compatibility default only when explicitly requested."""
    return WebhookDebugger()


def __getattr__(name: str) -> Any:
    if name == "webhook_debugger":
        return _legacy_default()
    raise AttributeError(name)

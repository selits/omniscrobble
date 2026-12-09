import hashlib
import json
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any, Optional

from app.media_identity import (
    IdentityIndex,
    PlaybackSource,
    conflicting_ids,
    identifier,
    playback_source,
    projected_media_identity,
)

try:
    from app.plex_parser import ParsedMedia
    from app.services.notifier import format_media_title, get_trakt_url
except ImportError:
    from notifier import format_media_title, get_trakt_url
    from plex_parser import ParsedMedia


def mask_username_simple(username: Optional[str]) -> str:
    """Mask username for non-admin viewers."""
    if not username:
        return ""
    if len(username) <= 2:
        return username[0] + "*" * (len(username) - 1) if len(username) == 2 else "*"
    if len(username) <= 4:
        return username[:1] + "*" * (len(username) - 1)
    return username[:2] + "*" * (len(username) - 2)


class PlaybackManager:
    """Tracks active Plex streaming sessions and recently finished playback."""

    def __init__(
        self,
        stale_timeout_seconds: int = 21600,
        clock=None,
        *,
        visibility_guard: Callable[[ParsedMedia, float], bool] | None = None,
        finished_visibility_guard: Callable[[ParsedMedia, float], bool] | None = None,
    ):
        self._clock = clock or (lambda: time.time())
        self.stale_timeout_seconds = stale_timeout_seconds
        self._visibility_guard = visibility_guard
        self._finished_visibility_guard = (
            finished_visibility_guard if finished_visibility_guard is not None else visibility_guard
        )
        self.sessions: dict[str, dict[str, Any]] = {}
        self.recently_finished: Optional[dict[str, Any]] = None

    @staticmethod
    def estimate_position(session: dict[str, Any], now: Optional[float] = None) -> Optional[tuple[float, float]]:
        """Estimate (current_sec, duration_sec) for a session, or None if duration is unknown.

        A missing/None view_offset_ms is treated as 0 (playback started from the beginning).
        Only advances with wall-clock time while the session state is "playing".
        """
        dur_ms = session.get("duration_ms")
        if not dur_ms or dur_ms <= 0:
            return None
        now = time.time() if now is None else now
        dur_sec = dur_ms / 1000.0
        offset_sec = (session.get("view_offset_ms") or 0) / 1000.0
        current_sec = offset_sec
        if session.get("state", "playing") == "playing":
            elapsed = max(0.0, now - session.get("updated_at", now))
            current_sec = min(dur_sec, offset_sec + elapsed)
        return current_sec, dur_sec

    @staticmethod
    def _source(media: ParsedMedia) -> PlaybackSource:
        return playback_source(media.server_type, media.username, media.player, media.device, media.raw_payload)

    def _get_key(self, media: ParsedMedia) -> str:
        # Do not publish provider account, server, device, or session IDs.
        return hashlib.sha256(json.dumps(self._source(media).key()).encode()).hexdigest()

    @staticmethod
    def _same_item(media: ParsedMedia, current: ParsedMedia, *, allow_legacy_slot: bool = False) -> bool:
        first, second = projected_media_identity(media), projected_media_identity(current)
        if first.kind != second.kind or conflicting_ids(first, second):
            return False
        if first.coordinates and second.coordinates and first.coordinates != second.coordinates:
            return False
        left_native, right_native = identifier(media.rating_key), identifier(current.rating_key)
        if left_native and right_native:
            return left_native == right_native
        index: IdentityIndex[bool] = IdentityIndex()
        index.add(second, True)
        if index.match(first).value:
            return True
        # Older webhooks only have a named player and running time. Restrict
        # this fallback to the exact player slot and never use it for lookup.
        return bool(
            allow_legacy_slot and first.title and first.title == second.title
            and first.year == second.year and first.coordinates == second.coordinates
            and media.duration_ms and media.duration_ms == current.duration_ms
        )

    def _matches_session(self, media: ParsedMedia, session: dict[str, Any] | None) -> bool:
        previous = session.get("parsed_media") if session else None
        return isinstance(previous, ParsedMedia) and self._same_item(media, previous, allow_legacy_slot=True)

    def recover_progress(self, media: ParsedMedia) -> float | None:
        """Return progress from a confidently matching active session if offset is absent."""
        session = self.sessions.get(self._get_key(media))
        if not self._matches_session(media, session) or session is None:
            return None
        estimate = self.estimate_position(session, self._clock())
        if estimate:
            current_seconds, duration_seconds = estimate
            return min(100.0, max(0.0, current_seconds / duration_seconds * 100.0))
        return float(session.get("progress") or 0.0)

    def update_playback(self, media: ParsedMedia, state: str = "playing") -> dict[str, Any]:
        """Record or update active streaming session."""
        key = self._get_key(media)
        title_str = format_media_title(media)
        trakt_url = get_trakt_url(media)

        now = self._clock()
        existing_session = self.sessions.get(key)
        same_media = self._matches_session(media, existing_session)
        last_hb = existing_session.get("last_heartbeat_at", now) if same_media and existing_session else now

        view_offset_ms = media.view_offset_ms
        progress = media.progress
        if same_media and existing_session and view_offset_ms is None:
            # Webhooks may omit position on play/resume updates. Carry forward
            # the estimated current position so refreshing the session does not
            # repeatedly restart dashboard progress at zero.
            estimate = self.estimate_position(existing_session, now)
            if estimate:
                current_sec, duration_sec = estimate
                view_offset_ms = int(current_sec * 1000)
                progress = max(progress, current_sec / duration_sec * 100.0)
            else:
                view_offset_ms = existing_session.get("view_offset_ms")
                progress = max(progress, float(existing_session.get("progress") or 0.0))

        session = {
            "key": key,
            "username": media.username,
            "player": media.player or "Plex Client",
            "device": media.device or "",
            "media_type": media.media_type,
            "title": title_str,
            "show_title": media.show_title,
            "season": media.season,
            "episode": media.episode,
            "year": media.year,
            "state": state,  # "playing" or "paused"
            "progress": round(progress, 1),
            "duration_ms": media.duration_ms or (existing_session.get("duration_ms") if same_media and existing_session else None),
            "view_offset_ms": view_offset_ms,
            "updated_at": now,
            "last_heartbeat_at": last_hb,
            "trakt_url": trakt_url,
            "poster_url": media.poster_url,
            "backdrop_url": media.backdrop_url,
            "ids": media.ids,
            "parsed_media": media,
            "_first_observed_at": existing_session.get("_first_observed_at", now) if same_media else now,
            # Preserve completion and live movie Co-Watch override across pause/resume updates.
            "scrobbled": bool(same_media and existing_session.get("scrobbled")),
            "cowatch_override": existing_session.get("cowatch_override") if same_media and existing_session else None,
        }
        self.sessions[key] = session
        return session

    def set_cowatch_override(self, session_key: str, mode: Optional[str]) -> Optional[dict[str, Any]]:
        """Set or clear a per-session movie Co-Watch override ('include', 'exclude', or None)."""
        if mode not in (None, "include", "exclude"):
            raise ValueError("Co-Watch session override mode must be 'include', 'exclude', or 'default'.")
        now = self._clock()
        session = self.sessions.get(session_key)
        if not session or now - session.get("updated_at", 0) > self.stale_timeout_seconds:
            return None
        if not self._allows_active_snapshot(session):
            return None
        if session.get("media_type") != "movie":
            raise ValueError("Per-session Co-Watch override is only supported for active movies.")
        session["cowatch_override"] = mode
        return session

    def get_cowatch_override(self, media: ParsedMedia) -> Optional[str]:
        """Return any active per-session Co-Watch override for this media session."""
        session = self.sessions.get(self._get_key(media))
        if not session or not self._matches_session(media, session):
            return None
        if self._clock() - session.get("updated_at", 0) > self.stale_timeout_seconds:
            return None
        override = session.get("cowatch_override")
        return override if override in ("include", "exclude") else None

    def is_scrobbled(self, media: ParsedMedia) -> bool:
        """Return whether the active player session already recorded completion."""
        session = self.sessions.get(self._get_key(media))
        return bool(self._matches_session(media, session) and session and session.get("scrobbled"))

    def mark_scrobbled(self, media: ParsedMedia) -> None:
        """Mark an active playback session as completed for duplicate suppression."""
        session = self.sessions.get(self._get_key(media))
        if session and self._matches_session(media, session):
            session["scrobbled"] = True

    def stop_playback(self, media: ParsedMedia) -> Optional[dict[str, Any]]:
        """Remove session when playback stops or scrobbles, saving to recently finished."""
        key = self._get_key(media)
        title_str = format_media_title(media)
        existing = self.sessions.get(key)
        if self._matches_session(media, existing):
            self.sessions.pop(key, None)
        else:
            existing = None
            source = self._source(media)
            # An explicitly identified device or session cannot stop a different slot.
            if not any((source.device_id, source.reference.session_id, media.player, media.device)):
                candidates = []
                for session_key, session in self.sessions.items():
                    previous = session.get("parsed_media")
                    if not isinstance(previous, ParsedMedia):
                        continue
                    previous_source = self._source(previous)
                    if previous_source.key()[:3] == source.key()[:3] and self._same_item(media, previous):
                        candidates.append(session_key)
                if len(candidates) == 1:
                    existing = self.sessions.pop(candidates[0])

        # Stop webhooks often omit the final position or report zero. Preserve
        # the best position observed during this session for the dashboard and
        # threshold decision made by the caller.
        progress = media.progress
        if existing:
            progress = max(progress, float(existing.get("progress") or 0.0))
            estimate = self.estimate_position(existing, self._clock())
            if estimate:
                current_sec, duration_sec = estimate
                progress = max(progress, current_sec / duration_sec * 100.0)

        trakt_url = get_trakt_url(media)
        finished_entry = {
            "title": title_str,
            "username": media.username,
            "player": media.player or (existing.get("player") if existing else "Plex Client"),
            "device": media.device or (existing.get("device") if existing else ""),
            "media_type": media.media_type,
            "progress": round(progress, 1),
            "duration_ms": media.duration_ms or (existing.get("duration_ms") if existing else None),
            "view_offset_ms": media.view_offset_ms if media.view_offset_ms is not None else (existing.get("view_offset_ms") if existing else None),
            "finished_at": self._clock(),
            "trakt_url": trakt_url,
            "poster_url": media.poster_url or (existing.get("poster_url") if existing else None),
            "backdrop_url": media.backdrop_url or (existing.get("backdrop_url") if existing else None),
            "remaining_str": "Finished",
            "scrobbled": bool(existing and existing.get("scrobbled")),
            "cowatch_override": existing.get("cowatch_override") if existing else None,
        }
        # Keep the source observation only in the manager's private snapshot so
        # later skips or coverage changes can retract this dashboard card.
        visibility_media = (
            existing.get("parsed_media")
            if existing and isinstance(existing.get("parsed_media"), ParsedMedia)
            else media
        )
        self.recently_finished = {
            **finished_entry,
            "_parsed_media": visibility_media,
            "_first_observed_at": (
                existing.get("_first_observed_at", finished_entry["finished_at"])
                if existing
                else finished_entry["finished_at"]
            ),
        }
        return finished_entry

    def get_active_sessions(self, is_admin: bool = True, profile_username: Optional[str] = None) -> list[dict[str, Any]]:
        """Return non-stale active streaming sessions, applying privacy masking if needed."""
        now = self._clock()
        active = []
        for key, s in list(self.sessions.items()):
            if now - s.get("updated_at", 0) > self.stale_timeout_seconds:
                self.sessions.pop(key, None)
                continue
            if profile_username is not None and str(s.get("username") or "").strip().lower() != profile_username.lower():
                continue
            if not self._allows_active_snapshot(s):
                continue
            item = dict(s)
            item.pop("parsed_media", None)
            item.pop("_first_observed_at", None)

            # Estimate real-time playback progress when streaming
            pos = self.estimate_position(s, now)
            if pos:
                current_sec, dur_sec = pos
                rem_min = int(round(max(0.0, dur_sec - current_sec) / 60.0))
                if s.get("state") == "playing":
                    est_prog = min(99.0, max(0.0, (current_sec / dur_sec) * 100.0))
                    item["progress"] = round(est_prog, 1)
                    item["remaining_str"] = f"{rem_min}m left"
                else:
                    item["remaining_str"] = f"{rem_min}m left (paused)"

            if not is_admin:
                item["username"] = mask_username_simple(item["username"])
                item["player"] = ""
                item["device"] = ""
                item["key"] = f"{item['username']}:client"
                item.pop("cowatch_override", None)
            active.append(item)

        active.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
        return active

    def _allows_active_snapshot(self, session: dict[str, Any]) -> bool:
        if self._visibility_guard is None:
            return True
        media = session.get("parsed_media")
        if not isinstance(media, ParsedMedia):
            return False
        try:
            return self._visibility_guard(media, session.get("_first_observed_at", session["updated_at"]))
        except Exception:
            return False

    def admits_active_observation(self, media: ParsedMedia) -> bool:
        """Keep a matching hidden playback slot from dispatching after resume."""
        session = self.sessions.get(self._get_key(media))
        if session is None or not self._matches_session(media, session):
            return True
        if self._clock() - session["updated_at"] > self.stale_timeout_seconds:
            return True
        return self._allows_active_snapshot(session)

    def get_heartbeat_candidates(self, interval_seconds: int = 600) -> list[dict[str, Any]]:
        """Return active streaming sessions in playing state that need keep-alive heartbeats."""
        now = self._clock()
        candidates = []
        for session in list(self.sessions.values()):
            if self._heartbeat_is_due(session, now, interval_seconds):
                candidates.append(session)
        return candidates

    def _heartbeat_is_due(self, session: dict[str, Any], now: float, interval_seconds: int) -> bool:
        updated_at = session.get("updated_at", 0)
        return (
            session.get("state") == "playing"
            and now - updated_at <= self.stale_timeout_seconds
            and now - session.get("last_heartbeat_at", updated_at) >= interval_seconds
            and self._allows_active_snapshot(session)
        )

    def heartbeat_is_current(self, session: dict[str, Any], interval_seconds: int = 600) -> bool:
        """Reject a candidate that was replaced, paused, removed, or aged out during a write."""
        return (
            self.sessions.get(session.get("key", "")) is session
            and self._heartbeat_is_due(session, self._clock(), interval_seconds)
        )

    def record_heartbeat(self, key: str, progress: Optional[float] = None) -> None:
        """Update heartbeat timestamp and optional estimated progress for an active session."""
        if key in self.sessions:
            self.sessions[key]["last_heartbeat_at"] = self._clock()
            if progress is not None:
                self.sessions[key]["progress"] = round(progress, 1)

    def get_active_count(self) -> int:
        """Return the number of currently active playback sessions."""
        return len(self.get_active_sessions(is_admin=True))


    def get_recently_finished(self, is_admin: bool = True, profile_username: Optional[str] = None) -> Optional[dict[str, Any]]:
        """Return recently finished media item if within 24h, applying privacy masking if needed."""
        if not self.recently_finished:
            return None
        if self._clock() - self.recently_finished.get("finished_at", 0) > 86400:
            self.recently_finished = None
            return None

        if profile_username is not None and str(self.recently_finished.get("username") or "").strip().lower() != profile_username.lower():
            return None
        if not self._allows_finished_snapshot(self.recently_finished):
            return None
        entry = dict(self.recently_finished)
        entry.pop("_parsed_media", None)
        entry.pop("_first_observed_at", None)
        if not is_admin:
            entry["username"] = mask_username_simple(entry["username"])
            entry["player"] = ""
            entry["device"] = ""
            entry.pop("cowatch_override", None)
        return entry

    def _allows_finished_snapshot(self, entry: dict[str, Any]) -> bool:
        if self._finished_visibility_guard is None:
            return True
        media = entry.get("_parsed_media")
        if not isinstance(media, ParsedMedia):
            return False
        try:
            return self._finished_visibility_guard(media, entry.get("_first_observed_at", entry["finished_at"]))
        except Exception:
            return False

    def clear(self) -> None:
        """Clear all active and finished playback history."""
        self.sessions.clear()
        self.recently_finished = None


@lru_cache(maxsize=1)
def _legacy_default():
    """Construct the compatibility default only when explicitly requested."""
    return PlaybackManager()


def __getattr__(name):
    if name == "playback_mgr":
        return _legacy_default()
    raise AttributeError(name)

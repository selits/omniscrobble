import hashlib
import json
import logging
import time
from asyncio import Task
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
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
    from app.services.atomic_writer import atomic_write_json
    from app.services.notifier import format_media_title, get_trakt_url
except ImportError:
    from atomic_writer import atomic_write_json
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
        state_path: Path | None = None,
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
        # Private, source-scoped claims prevent a late terminal webhook from
        # writing the same completion again after its active session was closed.
        self._completion_claims: dict[str, tuple[ParsedMedia, float]] = {}
        self._inflight_completions: dict[object, tuple[str, ParsedMedia]] = {}
        self._state_path = state_path
        if self._state_path is not None:
            self._load_state()

    @staticmethod
    def _stored_media(media: ParsedMedia) -> dict[str, Any]:
        """Persist only fields needed to restore session identity and measured progress."""
        fields = {
            "event", "username", "media_type", "title", "show_title", "show_year", "season", "episode",
            "year", "progress", "duration_ms", "view_offset_ms", "player", "device", "server_type",
            "rating_key", "ids",
        }
        values = media.model_dump(include=fields)
        playback = PlaybackManager._source(media)
        source = playback.reference.source
        # Keep only the source identity needed to recheck Incognito on restore.
        if media.server_type == "plex":
            values["raw_payload"] = {
                "Server": {"uuid": source.instance},
                "Account": {"id": source.account},
                "Player": {"uuid": playback.device_id},
            }
        elif media.server_type in {"jellyfin", "emby"}:
            values["raw_payload"] = {
                "ServerId": source.instance,
                "UserId": source.account,
                "DeviceId": playback.device_id,
                "PlaySessionId": playback.reference.session_id,
            }
        return values

    def _load_state(self) -> None:
        """Restore fresh sessions and completion claims without raw webhook payloads."""
        assert self._state_path is not None
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") not in {1, 2}:
                return
            now = self._clock()
            for item in data.get("sessions", []):
                if not isinstance(item, dict) or now - float(item.get("updated_at", 0)) > self.stale_timeout_seconds:
                    continue
                media_data = item.get("media")
                if not isinstance(media_data, dict):
                    continue
                media = ParsedMedia(**media_data)
                restored_key = self._get_key(media)
                key = item.get("key")
                if self._visibility_guard is not None and key != restored_key:
                    # Older snapshots lack the native identity behind their slot key.
                    continue
                key = key if isinstance(key, str) else restored_key
                session = {name: value for name, value in item.items() if name != "media"}
                session.update(key=key, parsed_media=media)
                session.setdefault("last_heartbeat_at", session.get("updated_at", now))
                self.sessions[key] = session
            for item in data.get("completion_claims", []):
                if not isinstance(item, dict) or now - float(item.get("claimed_at", 0)) > self.stale_timeout_seconds:
                    continue
                media_data = item.get("media")
                key = item.get("key")
                if isinstance(media_data, dict) and isinstance(key, str):
                    self._completion_claims[key] = (ParsedMedia(**media_data), float(item["claimed_at"]))
        except FileNotFoundError:
            return
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            logging.getLogger("omniscrobble.playback").warning("Could not restore playback session state: %s", exc)

    def _save_state(self) -> None:
        """Atomically persist private session state without raw webhook bodies."""
        if self._state_path is None:
            return
        try:
            data = {
                "version": 2,
                "sessions": [
                    {
                        **{name: value for name, value in session.items() if name != "parsed_media"},
                        "media": self._stored_media(session["parsed_media"]),
                    }
                    for session in self.sessions.values()
                    if isinstance(session.get("parsed_media"), ParsedMedia)
                ],
                "completion_claims": [
                    {"key": key, "claimed_at": claimed_at, "media": self._stored_media(media)}
                    for key, (media, claimed_at) in self._completion_claims.items()
                ],
            }
            atomic_write_json(self._state_path, data)
        except (OSError, TypeError, ValueError) as exc:
            logging.getLogger("omniscrobble.playback").warning("Could not persist playback session state: %s", exc)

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
            allow_legacy_slot
            and first.title
            and first.title == second.title
            and first.year == second.year
            and first.coordinates == second.coordinates
            and media.duration_ms
            and media.duration_ms == current.duration_ms
        )

    def _matches_session(self, media: ParsedMedia, session: dict[str, Any] | None) -> bool:
        previous = session.get("parsed_media") if session else None
        return bool(
            isinstance(previous, ParsedMedia)
            and session
            and self._clock() - session["updated_at"] <= self.stale_timeout_seconds
            and self._same_item(media, previous, allow_legacy_slot=True)
        )

    def recover_progress(self, media: ParsedMedia, *, require_new_evidence: bool = False) -> ParsedMedia:
        """Fill missing evidence from a matching session, excluding display and heartbeat estimates."""
        session = self.sessions.get(self._get_key(media))
        if not self._matches_session(media, session) or session is None:
            return media
        duration = media.duration_ms or session["duration_ms"]
        if not duration or duration <= 0:
            return media
        offset = media.view_offset_ms
        if offset is None:
            if require_new_evidence and (not media.duration_ms or media.duration_ms == session["duration_ms"]):
                return media
            offset = session.get("observed_offset_ms")
        if offset is None:
            return media
        return media.model_copy(
            update={
                "duration_ms": duration,
                "view_offset_ms": offset,
                "progress": min(100.0, max(0.0, offset / duration * 100.0)),
            }
        )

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
        observed_offset_ms = view_offset_ms
        progress = media.progress
        if same_media and existing_session and view_offset_ms is None:
            observed_offset_ms = existing_session.get("observed_offset_ms")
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
            "duration_ms": media.duration_ms
            or (existing_session.get("duration_ms") if same_media and existing_session else None),
            "view_offset_ms": view_offset_ms,
            "observed_offset_ms": observed_offset_ms,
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
        self._save_state()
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

    def suppress_duplicate_transition(self, media: ParsedMedia, state: str) -> bool:
        """Keep new runtime evidence without dispatching a repeated playback transition."""
        session = self.sessions.get(self._get_key(media))
        if not self._matches_session(media, session) or session is None or session.get("state") != state:
            return False
        offset = session.get("observed_offset_ms")
        if media.view_offset_ms is not None and media.view_offset_ms != offset:
            return False
        duration = media.duration_ms
        if not session.get("scrobbled") and duration and duration > 0 and duration != session.get("duration_ms"):
            if offset is None:
                session["duration_ms"] = duration
            else:
                self._update_measured_position(session, self.recover_progress(media))
            self._save_state()
        return True

    def claim_completion(self, media: ParsedMedia) -> bool:
        """Claim one completion per source slot and item within the session lifetime."""
        if self.is_completion_in_flight(media):
            return False
        now = self._clock()
        for key, (_, claimed_at) in list(self._completion_claims.items()):
            if now - claimed_at > self.stale_timeout_seconds:
                self._completion_claims.pop(key, None)
        key = self._get_key(media)
        previous = self._completion_claims.get(key)
        if previous and self._same_item(media, previous[0], allow_legacy_slot=True):
            return False
        self._completion_claims[key] = (media, now)
        # Bound memory if many distinct sessions complete before expiration.
        while len(self._completion_claims) > 256:
            oldest = min(self._completion_claims, key=lambda item: self._completion_claims[item][1])
            self._completion_claims.pop(oldest, None)
        self._save_state()
        return True

    def is_completion_in_flight(self, media: ParsedMedia) -> bool:
        key = self._get_key(media)
        return any(
            key == reserved_key and self._same_item(media, reserved_media, allow_legacy_slot=True)
            for reserved_key, reserved_media in self._inflight_completions.values()
        )

    @contextmanager
    def completion_delivery(self, media: ParsedMedia) -> Iterator[None]:
        """Hold the reservation through provider I/O even after the active slot closes."""
        token = object()
        self._inflight_completions[token] = (self._get_key(media), media)
        try:
            yield
        finally:
            self._inflight_completions.pop(token, None)

    def hold_completion_for_task(self, media: ParsedMedia, task: Task[Any]) -> None:
        """Reserve completion before scheduled work can run and release it on every task exit."""
        token = object()
        self._inflight_completions[token] = (self._get_key(media), media)
        task.add_done_callback(lambda _: self._inflight_completions.pop(token, None))

    def clear_completion_claim(self, media: ParsedMedia) -> None:
        """Allow a new play after the preceding slot has ended."""
        key = self._get_key(media)
        if self._matches_session(media, self.sessions.get(key)) or self.is_completion_in_flight(media):
            return
        previous = self._completion_claims.get(key)
        if previous and self._same_item(media, previous[0], allow_legacy_slot=True):
            self._completion_claims.pop(key, None)
            self._save_state()

    def release_rejected_completion(self, media: ParsedMedia) -> None:
        """Release this reservation after a definite rejection with no other delivery."""
        key = self._get_key(media)
        previous = self._completion_claims.get(key)
        if not previous or previous[0] is not media:
            return
        self._completion_claims.pop(key)
        session = self.sessions.get(key)
        if session and self._matches_session(media, session):
            session["scrobbled"] = False
        self._save_state()

    def _update_measured_position(self, session: dict[str, Any], media: ParsedMedia) -> None:
        session.update(
            progress=round(media.progress, 1),
            duration_ms=media.duration_ms,
            view_offset_ms=media.view_offset_ms,
            observed_offset_ms=media.view_offset_ms,
            updated_at=self._clock(),
        )

    def observe_deferred_completion(self, media: ParsedMedia) -> None:
        """Save a changed position from a deferred watched signal in the matched active slot."""
        if media.view_offset_ms is None or not media.duration_ms:
            return
        session = self.sessions.get(self._get_key(media))
        if not session or not self._matches_session(media, session) or session.get("scrobbled"):
            return
        if (session.get("observed_offset_ms"), session.get("duration_ms")) == (media.view_offset_ms, media.duration_ms):
            return
        self._update_measured_position(session, media)
        self._save_state()

    def mark_scrobbled(self, media: ParsedMedia) -> None:
        """Claim a matching session's completion and retain its measured position until stop."""
        session = self.sessions.get(self._get_key(media))
        if session and self._matches_session(media, session):
            session["scrobbled"] = True
            if media.view_offset_ms is not None and media.duration_ms:
                self._update_measured_position(session, media)
            self._save_state()

    def stop_playback(self, media: ParsedMedia) -> Optional[dict[str, Any]]:
        """Remove an ended playback session, saving it to recently finished."""
        if media.view_offset_ms is None or not media.duration_ms:
            media = self.recover_progress(media)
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

        trakt_url = get_trakt_url(media)
        finished_entry = {
            "title": title_str,
            "username": media.username,
            "player": media.player or (existing.get("player") if existing else "Plex Client"),
            "device": media.device or (existing.get("device") if existing else ""),
            "media_type": media.media_type,
            "progress": round(media.progress, 1),
            "duration_ms": media.duration_ms or (existing.get("duration_ms") if existing else None),
            "view_offset_ms": media.view_offset_ms,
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
        self._save_state()
        return finished_entry

    def get_active_sessions(
        self, is_admin: bool = True, profile_username: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """Return non-stale active streaming sessions, applying privacy masking if needed."""
        now = self._clock()
        active = []
        for key, s in list(self.sessions.items()):
            if now - s.get("updated_at", 0) > self.stale_timeout_seconds:
                self.sessions.pop(key, None)
                continue
            if (
                profile_username is not None
                and str(s.get("username") or "").strip().lower() != profile_username.lower()
            ):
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
            and not session.get("scrobbled")
            and now - updated_at <= self.stale_timeout_seconds
            and now - session.get("last_heartbeat_at", updated_at) >= interval_seconds
            and self._allows_active_snapshot(session)
        )

    def heartbeat_is_current(self, session: dict[str, Any], interval_seconds: int = 600) -> bool:
        """Reject a candidate that was replaced, paused, removed, or aged out during a write."""
        return self.sessions.get(session.get("key", "")) is session and self._heartbeat_is_due(
            session, self._clock(), interval_seconds
        )

    def record_heartbeat(self, key: str, progress: Optional[float] = None) -> None:
        """Update heartbeat timestamp and optional estimated progress for an active session."""
        if key in self.sessions:
            self.sessions[key]["last_heartbeat_at"] = self._clock()
            if progress is not None:
                self.sessions[key]["progress"] = round(progress, 1)
            self._save_state()

    def get_active_count(self) -> int:
        """Return the number of currently active playback sessions."""
        return len(self.get_active_sessions(is_admin=True))

    def get_recently_finished(
        self, is_admin: bool = True, profile_username: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        """Return recently finished media item if within 24h, applying privacy masking if needed."""
        if not self.recently_finished:
            return None
        if self._clock() - self.recently_finished.get("finished_at", 0) > 86400:
            self.recently_finished = None
            return None

        if (
            profile_username is not None
            and str(self.recently_finished.get("username") or "").strip().lower() != profile_username.lower()
        ):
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
        self._completion_claims.clear()
        self._save_state()


@lru_cache(maxsize=1)
def _legacy_default():
    """Construct the compatibility default only when explicitly requested."""
    return PlaybackManager()


def __getattr__(name):
    if name == "playback_mgr":
        return _legacy_default()
    raise AttributeError(name)

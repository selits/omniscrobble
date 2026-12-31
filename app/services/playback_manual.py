"""Timed manual playback session lifecycle mixin for PlaybackManager."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Mapping
from math import ceil
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from app.media_identity import identifier
from app.plex_parser import ParsedMedia
from app.services.notifier import format_media_title, get_trakt_url

logger = logging.getLogger("omniscrobble.playback")

MANUAL_RESTART_CATCHUP_MAX_OVERDUE_SECONDS = 1800.0
MANUAL_CLOCK_REGRESSION_TOLERANCE_SECONDS = 30.0
MAX_MANUAL_GENERATION_OUTCOMES = 256
MAX_MANUAL_TELEMETRY_EVENTS = 50
NATIVE_MEDIA_SERVERS = frozenset({"plex", "jellyfin", "emby", "tautulli"})


class ManualPlaybackMixin:
    """Manual timed/start-only session management mixed into PlaybackManager."""

    if TYPE_CHECKING:
        _clock: Callable[[], float]
        sessions: dict[str, dict[str, Any]]
        recently_finished: dict[str, Any] | None
        _manual_generation_outcomes: dict[str, dict[str, Any]]
        _manual_telemetry_counts: Counter[str]
        _manual_telemetry_records: list[tuple[float, str]]
        _recent_manual_telemetry: list[dict[str, Any]]
        _save_state: Callable[[], None]
        _notify_change: Callable[[str, str | None], None]
        _record_manual_telemetry: Callable[..., None]
        _manual_correlation_id: Callable[[str], str]
        _manual_session_stale_limit: Callable[[dict[str, Any]], float]
        _stored_media: Callable[[ParsedMedia], dict[str, Any]]
        _get_key: Callable[[ParsedMedia], str]
        _same_item: Callable[..., bool]
        _allows_active_snapshot: Callable[[dict[str, Any]], bool]
        _allows_finished_snapshot: Callable[[dict[str, Any]], bool]
        effective_manual_cowatch: Callable[[Mapping[str, Any]], bool]
        clear_completion_claim: Callable[[ParsedMedia], None]
        mark_scrobbled: Callable[[ParsedMedia], None]
        has_completion_claim: Callable[[ParsedMedia], bool]
        is_scrobbled: Callable[[ParsedMedia], bool]
        _monotonic: Callable[[], float] | None
        _completion_claims: dict[str, tuple[str, ParsedMedia, float]]
        stale_timeout_seconds: int
        is_completion_in_flight: Callable[[ParsedMedia], bool]

    def _record_manual_outcome(
        self,
        generation: str,
        status: str,
        reason_code: str,
        *,
        destination_outcomes: dict[str, Any] | None = None,
        watched_at: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "status": status,
            "reason_code": reason_code,
            "recorded_at": self._clock(),
            "correlation_id": correlation_id or self._manual_correlation_id(generation),
        }
        if destination_outcomes is not None:
            record["destination_outcomes"] = destination_outcomes
        if watched_at is not None:
            record["watched_at"] = watched_at
        self._manual_generation_outcomes[generation] = record
        while len(self._manual_generation_outcomes) > MAX_MANUAL_GENERATION_OUTCOMES:
            oldest_gen = next(iter(self._manual_generation_outcomes))
            self._manual_generation_outcomes.pop(oldest_gen, None)
        return record

    def _manual_elapsed_details(self, session: dict[str, Any], now: float | None = None) -> tuple[int, bool]:
        manual = session.get("manual_playback")
        if not isinstance(manual, dict):
            return (0, False)
        raw_base = manual.get("active_elapsed_ms") or 0
        base_elapsed = max(0, int(raw_base)) if isinstance(raw_base, (int, float)) else 0
        raw_dur = manual.get("runtime_ms")
        runtime_ms = (
            int(raw_dur) if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) and raw_dur > 0 else 0
        )
        if (
            session.get("state") != "playing"
            or manual.get("mode") != "timed"
            or not isinstance(manual.get("playing_since_utc"), (int, float))
        ):
            return (min(runtime_ms, base_elapsed) if runtime_ms else base_elapsed, False)
        now = self._clock() if now is None else now
        wall_elapsed = now - float(manual["playing_since_utc"])
        mono_anchor = session.get("_playing_since_monotonic")
        if self._monotonic is not None and isinstance(mono_anchor, (int, float)):
            mono_elapsed = self._monotonic() - float(mono_anchor)
            if mono_elapsed < -MANUAL_CLOCK_REGRESSION_TOLERANCE_SECONDS:
                return (min(runtime_ms, base_elapsed) if runtime_ms else base_elapsed, True)
            elapsed_sec = max(0.0, mono_elapsed)
            discontinuity = False
        else:
            if wall_elapsed < -MANUAL_CLOCK_REGRESSION_TOLERANCE_SECONDS:
                return (min(runtime_ms, base_elapsed) if runtime_ms else base_elapsed, True)
            elapsed_sec = max(0.0, wall_elapsed)
            discontinuity = False
        total = base_elapsed + int(round(elapsed_sec * 1000.0))
        return (min(runtime_ms, total) if runtime_ms else total, discontinuity)

    def manual_elapsed_ms(self, session: dict[str, Any], now: float | None = None) -> int:
        """Return safe elapsed active playback milliseconds for a manual session."""
        return self._manual_elapsed_details(session, now)[0]

    def start_manual_session(
        self,
        media: ParsedMedia,
        *,
        mode: Literal["timed", "start_only"],
        runtime_ms: int | None,
        runtime_source: str,
        threshold_percent: float = 90.0,
        min_duration_seconds: int = 0,
        selected_trackers: list[str] | None = None,
        cowatch_intended: bool = False,
        cowatch_partner: str | None = None,
        activity_event_id: int | str | None = None,
        start_outcomes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Register a new dashboard-owned manual playback session with an immutable generation."""
        now = self._clock()
        raw_payload = dict(media.raw_payload) if isinstance(media.raw_payload, dict) else {}
        if not identifier(raw_payload.get("PlaySessionId")):
            raw_payload["PlaySessionId"] = f"m-{uuid4().hex[:16]}"
        valid_runtime = int(runtime_ms) if runtime_ms is not None and runtime_ms > 0 else None
        session_media = media.model_copy(
            update={
                "server_type": "dashboard",
                "raw_payload": raw_payload,
                "duration_ms": valid_runtime if valid_runtime is not None else media.duration_ms,
                "player": media.player or "Web Dashboard",
            }
        )
        key = self._get_key(session_media)
        generation = uuid4().hex
        corr = self._manual_correlation_id(generation)
        effective_mode: Literal["timed", "start_only"] = (
            "timed" if mode == "timed" and valid_runtime is not None else "start_only"
        )
        threshold = min(100.0, max(1.0, float(threshold_percent or 90.0)))
        required_ms = ceil(valid_runtime * (threshold / 100.0)) if effective_mode == "timed" and valid_runtime else None
        due_at_utc = (now + required_ms / 1000.0) if required_ms is not None else None
        normalized_trackers = (
            [str(t).strip().lower() for t in selected_trackers if str(t).strip()]
            if selected_trackers is not None
            else None
        )
        manual_meta: dict[str, Any] = {
            "version": 1,
            "source_kind": "manual",
            "session_id": str(raw_payload["PlaySessionId"]),
            "correlation_id": corr,
            "mode": effective_mode,
            "auto_complete": effective_mode == "timed",
            "status": "playing",
            "reason_code": "manual_timed_started" if effective_mode == "timed" else "manual_start_only_started",
            "runtime_ms": valid_runtime,
            "runtime_source": runtime_source,
            "started_at_utc": now,
            "playing_since_utc": now if effective_mode == "timed" else None,
            "active_elapsed_ms": 0,
            "total_paused_ms": 0,
            "pause_intervals": [],
            "threshold_percent": threshold,
            "min_duration_seconds": max(0, int(min_duration_seconds or 0)),
            "due_at_utc": due_at_utc,
            "selected_trackers": normalized_trackers,
            "cowatch_intended": bool(cowatch_intended),
            "cowatch_partner": cowatch_partner,
            "start_outcomes": dict(start_outcomes) if start_outcomes else {},
            "destination_outcomes": {},
            "completion_claimed": False,
            "completion_operation_id": None,
            "watched_at": None,
            "activity_event_id": activity_event_id,
            "restored_catchup": False,
        }
        session: dict[str, Any] = {
            "key": key,
            "title": format_media_title(session_media),
            "username": session_media.username,
            "player": session_media.player or "Web Dashboard",
            "device": session_media.device or "",
            "server_type": "dashboard",
            "media_type": session_media.media_type,
            "state": "playing",
            "progress": 0.0 if effective_mode == "timed" else round(float(media.progress or 1.0), 1),
            "duration_ms": valid_runtime,
            "view_offset_ms": 0 if effective_mode == "timed" else None,
            "observed_offset_ms": None,
            "updated_at": now,
            "last_heartbeat_at": now,
            "scrobbled": False,
            "trakt_url": get_trakt_url(session_media),
            "poster_url": session_media.poster_url,
            "backdrop_url": session_media.backdrop_url,
            "cowatch_override": None,
            "parsed_media": session_media,
            "_generation": generation,
            "_first_observed_at": now,
            "_native_plex": False,
            "_progress_observed_at": None,
            "_progress_source": None,
            "_last_webhook_state": "playing",
            "manual_playback": manual_meta,
        }
        if self._monotonic is not None and effective_mode == "timed":
            session["_playing_since_monotonic"] = self._monotonic()
        self.sessions[key] = session
        visible = self._allows_active_snapshot(session)
        if visible:
            self._record_manual_telemetry(
                "manual_start",
                manual_meta["reason_code"],
                corr,
            )
        self._save_state()
        if visible:
            self._notify_change("updated", session_media.username)
        return session

    def get_manual_generation_outcome(self, generation: str | None) -> dict[str, Any] | None:
        """Return recorded outcome for a completed, cancelled, or superseded manual generation."""
        if not generation:
            return None
        return self._manual_generation_outcomes.get(generation)

    def find_matching_manual_session(
        self,
        media: ParsedMedia,
        *,
        session_key: str | None = None,
        generation: str | None = None,
    ) -> dict[str, Any] | None:
        """Find a uniquely matching manual playback session by key/generation or owner + canonical identity."""
        if session_key:
            session = self.sessions.get(session_key)
            if session is None or not isinstance(session.get("manual_playback"), dict):
                return None
            if generation and session.get("_generation") != generation:
                return None
            return session
        owner = media.username.strip().casefold()
        if not owner:
            return None
        matches: list[dict[str, Any]] = []
        for session in self.sessions.values():
            if not isinstance(session.get("manual_playback"), dict):
                continue
            if str(session.get("username") or "").strip().casefold() != owner:
                continue
            s_media = session.get("parsed_media")
            if isinstance(s_media, ParsedMedia) and self._same_item(media, s_media, allow_legacy_slot=False):
                matches.append(session)
        return matches[0] if len(matches) == 1 else None

    def update_manual_start_outcomes(
        self,
        session_key: str,
        generation: str,
        outcomes: dict[str, Any],
        *,
        activity_event_id: int | str | None = None,
    ) -> bool:
        """Store per-destination manual start outcomes for the matching active generation."""
        session = self.sessions.get(session_key)
        if session is None or session.get("_generation") != generation:
            return False
        manual = session.get("manual_playback")
        if not isinstance(manual, dict):
            return False
        manual["start_outcomes"] = dict(outcomes)
        if activity_event_id is not None:
            manual["activity_event_id"] = activity_event_id
        self._save_state()
        if self._allows_active_snapshot(session):
            self._notify_change("updated", session.get("username"))
        return True

    def update_manual_threshold(self, session_key: str, generation: str, threshold_percent: float) -> bool:
        """Re-apply completion threshold to an active timed manual session without losing elapsed time."""
        session = self.sessions.get(session_key)
        if session is None or session.get("_generation") != generation:
            return False
        manual = session.get("manual_playback")
        if not isinstance(manual, dict) or manual.get("mode") != "timed" or manual.get("completion_claimed"):
            return False
        threshold = min(100.0, max(1.0, float(threshold_percent)))
        manual["threshold_percent"] = threshold
        runtime_ms = manual.get("runtime_ms")
        if isinstance(runtime_ms, (int, float)) and not isinstance(runtime_ms, bool) and runtime_ms > 0:
            now = self._clock()
            required_ms = ceil(float(runtime_ms) * (threshold / 100.0))
            elapsed_ms, discontinuity = self._manual_elapsed_details(session, now)
            if session.get("state") == "playing" and isinstance(manual.get("playing_since_utc"), (int, float)):
                if not discontinuity:
                    if elapsed_ms < required_ms:
                        if manual.get("status") == "completion_due":
                            manual["status"] = "playing"
                            manual["restored_catchup"] = False
                            manual["reason_code"] = "threshold_updated"
                        manual["due_at_utc"] = now + max(0.0, (required_ms - elapsed_ms) / 1000.0)
                    else:
                        existing_due = manual.get("due_at_utc")
                        if not isinstance(existing_due, (int, float)) or float(existing_due) > now:
                            manual["due_at_utc"] = now
        self._save_state()
        return True

    def pause_manual_session(
        self, session_key: str, generation: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        """Pause a timed manual playback session, preserving accumulated elapsed playback time."""
        session = self.sessions.get(session_key)
        if session is None:
            if generation and generation in self._manual_generation_outcomes:
                return (None, "already_completed")
            return (None, "not_found")
        manual = session.get("manual_playback")
        if not isinstance(manual, dict):
            return (None, "not_manual")
        if generation and session.get("_generation") != generation:
            return (None, "generation_conflict")
        media = session.get("parsed_media")
        if isinstance(media, ParsedMedia) and self.is_completion_in_flight(media):
            return (session, "completion_in_flight")
        if manual.get("completion_interrupted"):
            return (session, "uncertain_completion")
        if manual.get("completion_claimed"):
            return (session, "completion_in_flight")
        if manual.get("mode") != "timed":
            return (session, "not_timed")
        if session.get("state") == "paused" and manual.get("status") == "paused":
            return (session, "already_paused")
        now = self._clock()
        elapsed_ms, _ = self._manual_elapsed_details(session, now)
        manual["active_elapsed_ms"] = elapsed_ms
        manual["playing_since_utc"] = None
        manual["due_at_utc"] = None
        manual["status"] = "paused"
        manual["reason_code"] = "paused_by_user"
        intervals = list(manual.get("pause_intervals") or [])
        intervals.append({"paused_at_utc": now, "resumed_at_utc": None})
        manual["pause_intervals"] = intervals[-100:]
        session["state"] = "paused"
        session["updated_at"] = now
        session.pop("_playing_since_monotonic", None)
        visible = self._allows_active_snapshot(session)
        if visible:
            self._record_manual_telemetry("manual_pause", "paused_by_user", str(manual.get("correlation_id") or ""))
        self._save_state()
        if visible:
            self._notify_change("updated", session.get("username"))
        return (session, "paused")

    def resume_manual_session(
        self, session_key: str, generation: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        """Resume a paused or confirmation-required timed manual session and recalculate its due time."""
        session = self.sessions.get(session_key)
        if session is None:
            if generation and generation in self._manual_generation_outcomes:
                return (None, "already_completed")
            return (None, "not_found")
        manual = session.get("manual_playback")
        if not isinstance(manual, dict):
            return (None, "not_manual")
        if generation and session.get("_generation") != generation:
            return (None, "generation_conflict")
        media = session.get("parsed_media")
        if isinstance(media, ParsedMedia) and self.is_completion_in_flight(media):
            return (session, "completion_in_flight")
        if manual.get("completion_interrupted"):
            return (session, "uncertain_completion")
        if manual.get("completion_claimed"):
            return (session, "completion_in_flight")
        if manual.get("mode") != "timed":
            return (session, "not_timed")
        if session.get("state") == "playing" and manual.get("status") in {"playing", "completion_due"}:
            return (session, "already_playing")
        now = self._clock()
        intervals = list(manual.get("pause_intervals") or [])
        if intervals and intervals[-1].get("resumed_at_utc") is None:
            paused_at = float(intervals[-1].get("paused_at_utc") or now)
            intervals[-1]["resumed_at_utc"] = now
            manual["total_paused_ms"] = int(manual.get("total_paused_ms") or 0) + max(
                0, int(round((now - paused_at) * 1000.0))
            )
            manual["pause_intervals"] = intervals[-100:]
        runtime_ms = int(manual.get("runtime_ms") or 0)
        base_elapsed = max(0, int(manual.get("active_elapsed_ms") or 0))
        threshold_pct = float(manual.get("threshold_percent") or 90.0)
        required_ms = ceil(runtime_ms * (threshold_pct / 100.0)) if runtime_ms > 0 else 0
        manual["playing_since_utc"] = now
        manual["auto_complete"] = True
        if required_ms > 0 and base_elapsed >= required_ms:
            manual["status"] = "completion_due"
            manual["due_at_utc"] = now
        else:
            manual["status"] = "playing"
            manual["due_at_utc"] = now + max(0.0, (required_ms - base_elapsed) / 1000.0)
        manual["reason_code"] = "resumed_by_user"
        session["state"] = "playing"
        session["updated_at"] = now
        session["last_heartbeat_at"] = now
        if self._monotonic is not None:
            session["_playing_since_monotonic"] = self._monotonic()
        visible = self._allows_active_snapshot(session)
        if visible:
            self._record_manual_telemetry("manual_resume", "resumed_by_user", str(manual.get("correlation_id") or ""))
        self._save_state()
        if visible:
            self._notify_change("updated", session.get("username"))
        return (session, "resumed")

    def cancel_manual_session(
        self, session_key: str, generation: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        """Cancel a manual playback session if no completion write is currently in flight or claimed."""
        session = self.sessions.get(session_key)
        if session is None:
            if generation and generation in self._manual_generation_outcomes:
                outcome = self._manual_generation_outcomes[generation]
                return (None, "already_cancelled" if outcome.get("status") == "cancelled" else "already_completed")
            return (None, "not_found")
        manual = session.get("manual_playback")
        if not isinstance(manual, dict):
            return (None, "not_manual")
        if generation and session.get("_generation") != generation:
            return (None, "generation_conflict")
        media = session.get("parsed_media")
        if isinstance(media, ParsedMedia) and self.is_completion_in_flight(media):
            return (session, "completion_in_flight")
        if manual.get("completion_claimed") and not manual.get("completion_interrupted"):
            return (session, "completion_in_flight")
        visible = self._allows_active_snapshot(session)
        self.sessions.pop(session_key, None)
        gen = str(session.get("_generation") or "")
        corr = str(manual.get("correlation_id") or self._manual_correlation_id(gen))
        if manual.get("completion_interrupted"):
            if gen:
                self._record_manual_outcome(gen, "uncertain", "interrupted_completion_dismissed", correlation_id=corr)
            if visible:
                self._record_manual_telemetry("manual_cancel", "interrupted_completion_dismissed", corr)
            self._save_state()
            if visible:
                self._notify_change("ended", session.get("username"))
            return (session, "dismissed_uncertain")
        if gen:
            self._record_manual_outcome(gen, "cancelled", "cancelled_by_user", correlation_id=corr)
        if visible:
            self._record_manual_telemetry("manual_cancel", "cancelled_by_user", corr)
        self._save_state()
        if visible:
            self._notify_change("ended", session.get("username"))
        return (session, "cancelled")

    def earliest_manual_due_at(self, now: float | None = None, *, visible_only: bool = False) -> float | None:
        """Return the earliest due UTC timestamp among active timed manual sessions."""
        _ = now
        earliest: float | None = None
        for session in self.sessions.values():
            manual = session.get("manual_playback")
            if not isinstance(manual, dict):
                continue
            if (
                manual.get("mode") != "timed"
                or manual.get("auto_complete") is not True
                or manual.get("completion_claimed")
                or session.get("state") != "playing"
                or manual.get("status") not in {"playing", "completion_due"}
            ):
                continue
            if visible_only and not self._allows_active_snapshot(session):
                continue
            due_at = manual.get("due_at_utc")
            if isinstance(due_at, (int, float)) and not isinstance(due_at, bool):
                val = float(due_at)
                if earliest is None or val < earliest:
                    earliest = val
        return earliest

    def get_due_manual_sessions(self, now: float | None = None) -> list[dict[str, Any]]:
        """Return active timed manual sessions whose completion threshold has been reached."""
        now = self._clock() if now is None else now
        due: list[dict[str, Any]] = []
        for session in list(self.sessions.values()):
            manual = session.get("manual_playback")
            if not isinstance(manual, dict):
                continue
            if (
                manual.get("mode") != "timed"
                or manual.get("auto_complete") is not True
                or manual.get("completion_claimed")
                or session.get("state") != "playing"
                or manual.get("status") not in {"playing", "completion_due"}
            ):
                continue
            runtime_raw = manual.get("runtime_ms")
            if not isinstance(runtime_raw, (int, float)) or isinstance(runtime_raw, bool) or runtime_raw <= 0:
                continue
            elapsed_ms, discontinuity = self._manual_elapsed_details(session, now)
            if discontinuity:
                manual["active_elapsed_ms"] = elapsed_ms
                manual["playing_since_utc"] = None
                manual["due_at_utc"] = None
                manual["status"] = "confirmation_required"
                manual["reason_code"] = "clock_discontinuity_confirmation_required"
                session["state"] = "paused"
                session["updated_at"] = now
                session.pop("_playing_since_monotonic", None)
                if self._allows_active_snapshot(session):
                    corr = str(
                        manual.get("correlation_id")
                        or self._manual_correlation_id(str(session.get("_generation") or ""))
                    )
                    self._record_manual_telemetry("manual_clock", "clock_discontinuity_confirmation_required", corr)
                    self._notify_change("updated", session.get("username"))
                self._save_state()
                continue
            threshold_pct = float(manual.get("threshold_percent") or 90.0)
            required_ms = ceil(float(runtime_raw) * (threshold_pct / 100.0))
            if elapsed_ms < required_ms:
                if manual.get("status") == "completion_due":
                    manual["status"] = "playing"
                    manual["restored_catchup"] = False
                    manual["due_at_utc"] = now + max(0.0, (required_ms - elapsed_ms) / 1000.0)
                    self._save_state()
                continue
            due.append(session)
        return due

    def claim_manual_completion(
        self,
        session_key: str,
        generation: str | None = None,
        *,
        reason_code: str = "threshold_reached",
        watched_at_utc: float | None = None,
        allow_stale: bool = False,
        automatic: bool = False,
        required_threshold_percent: float | None = None,
        allow_interrupted_retry: bool = False,
    ) -> tuple[dict[str, Any] | None, str]:
        """Atomically claim completion for a manual session generation before any external write."""
        session = self.sessions.get(session_key)
        if session is None:
            if generation and generation in self._manual_generation_outcomes:
                return (None, "already_completed")
            return (None, "not_found")
        manual = session.get("manual_playback")
        if not isinstance(manual, dict):
            return (None, "not_manual")
        gen = str(session.get("_generation") or "")
        if generation and gen != generation:
            return (None, "generation_conflict")
        if gen in self._manual_generation_outcomes and self._manual_generation_outcomes[gen].get("status") not in {
            "superseded_by_native"
        }:
            return (session, "already_completed")
        media = session.get("parsed_media")
        if isinstance(media, ParsedMedia) and self.is_completion_in_flight(media):
            return (session, "completion_in_flight")
        if manual.get("completion_claimed"):
            if manual.get("completion_interrupted"):
                if automatic or not allow_interrupted_retry:
                    return (session, "confirmation_required")
                manual["completion_interrupted"] = False
            else:
                return (session, "completion_in_flight")
        if manual.get("status") in {"confirmation_required", "legacy_stuck", "uncertain"} and not allow_stale:
            return (session, "confirmation_required")
        now = self._clock()
        if automatic:
            if (
                manual.get("mode") != "timed"
                or manual.get("auto_complete") is not True
                or session.get("state") != "playing"
                or manual.get("status") not in {"playing", "completion_due"}
            ):
                return (session, "not_due")
            runtime_raw = manual.get("runtime_ms")
            if not isinstance(runtime_raw, (int, float)) or isinstance(runtime_raw, bool) or runtime_raw <= 0:
                return (session, "not_due")
            threshold_pct = (
                min(100.0, max(1.0, float(required_threshold_percent)))
                if required_threshold_percent is not None
                else float(manual.get("threshold_percent") or 90.0)
            )
            if required_threshold_percent is not None:
                manual["threshold_percent"] = threshold_pct
            elapsed_ms, discontinuity = self._manual_elapsed_details(session, now)
            if discontinuity:
                manual["active_elapsed_ms"] = elapsed_ms
                manual["playing_since_utc"] = None
                manual["due_at_utc"] = None
                manual["status"] = "confirmation_required"
                manual["reason_code"] = "clock_discontinuity_confirmation_required"
                session["state"] = "paused"
                session["updated_at"] = now
                session.pop("_playing_since_monotonic", None)
                self._save_state()
                return (session, "confirmation_required")
            required_ms = ceil(float(runtime_raw) * (threshold_pct / 100.0))
            if elapsed_ms < required_ms:
                if manual.get("status") == "completion_due":
                    manual["status"] = "playing"
                    manual["restored_catchup"] = False
                manual["due_at_utc"] = now + max(0.0, (required_ms - elapsed_ms) / 1000.0)
                self._save_state()
                return (session, "not_due")
            if isinstance(media, ParsedMedia) and self.has_overlapping_native_playback(media):
                return (session, "superseded_by_native")
        manual["completion_claimed"] = True
        manual["completion_interrupted"] = False
        manual["completion_operation_id"] = f"op-{uuid4().hex[:16]}"
        manual["status"] = "completing"
        manual["reason_code"] = reason_code
        manual["watched_at"] = watched_at_utc if watched_at_utc is not None else now
        session["scrobbled"] = True
        session["updated_at"] = now
        if self._allows_active_snapshot(session):
            self._record_manual_telemetry(
                "manual_completion_claim",
                reason_code,
                str(manual.get("correlation_id") or self._manual_correlation_id(gen)),
            )
        self._save_state()
        return (session, "claimed")

    def complete_manual_session(
        self,
        session_key: str,
        generation: str,
        *,
        status: str,
        reason_code: str,
        destination_outcomes: dict[str, Any],
        watched_at_iso: str | None = None,
        finished_entry: dict[str, Any] | None = None,
    ) -> bool:
        """Finalize a claimed manual session, remove it from active playback, and record its terminal outcome."""
        session = self.sessions.get(session_key)
        if session is not None and session.get("_generation") != generation:
            return False
        manual = session.get("manual_playback") if isinstance(session, dict) else None
        corr = (
            str(manual.get("correlation_id") or self._manual_correlation_id(generation))
            if isinstance(manual, dict)
            else self._manual_correlation_id(generation)
        )
        was_visible = session is not None and self._allows_active_snapshot(session)
        if session is not None:
            self.sessions.pop(session_key, None)
        self._record_manual_outcome(
            generation,
            status,
            reason_code,
            destination_outcomes=destination_outcomes,
            watched_at=watched_at_iso,
            correlation_id=corr,
        )
        if finished_entry is not None and status != "blocked_privacy" and session is not None:
            media = session.get("parsed_media")
            finished_snapshot = {
                **finished_entry,
                "_parsed_media": media,
                "_first_observed_at": session.get("_first_observed_at", finished_entry.get("finished_at", 0.0)),
            }
            if self._allows_finished_snapshot(finished_snapshot):
                self.recently_finished = finished_snapshot
                was_visible = True
        if was_visible and status != "blocked_privacy":
            self._record_manual_telemetry("manual_completion_result", reason_code, corr)
            for dest, outcome in destination_outcomes.items():
                if not isinstance(outcome, dict):
                    continue
                self._record_manual_telemetry(
                    "manual_destination",
                    str(outcome.get("status") or "unknown"),
                    corr,
                    destination=str(dest),
                    http_status=(int(outcome["http_status"]) if isinstance(outcome.get("http_status"), int) else None),
                    item_confirmed=(
                        bool(outcome["item_confirmed"]) if isinstance(outcome.get("item_confirmed"), bool) else None
                    ),
                    retry_disposition=(str(outcome["retry_disposition"]) if outcome.get("retry_disposition") else None),
                )
        self._save_state()
        if was_visible:
            self._notify_change("ended", session.get("username") if session is not None else None)
        return True

    def mark_manual_superseded(self, session_key: str, generation: str, *, now: float | None = None) -> bool:
        """Hold a manual session as superseded by native playback, persist, and notify SSE subscribers."""
        session = self.sessions.get(session_key)
        if session is None or str(session.get("_generation") or "") != generation:
            return False
        manual = session.get("manual_playback")
        if not isinstance(manual, dict):
            return False
        now_ts = self._clock() if now is None else now
        elapsed_ms = self.manual_elapsed_ms(session, now_ts)
        manual["active_elapsed_ms"] = elapsed_ms
        manual["playing_since_utc"] = None
        manual["due_at_utc"] = None
        manual["auto_complete"] = False
        manual["status"] = "superseded_by_native"
        manual["reason_code"] = "native_playback_overlap_held"
        session["state"] = "paused"
        session["updated_at"] = now_ts
        session.pop("_playing_since_monotonic", None)
        corr = str(manual.get("correlation_id") or self._manual_correlation_id(generation))
        self._record_manual_outcome(
            generation,
            "superseded_by_native",
            "native_playback_overlap_held",
            correlation_id=corr,
        )
        visible = self._allows_active_snapshot(session)
        if visible:
            self._record_manual_telemetry("manual_overlap", "native_playback_overlap_held", corr)
        self._save_state()
        if visible:
            self._notify_change("updated", session.get("username"))
        return True

    def reconcile_native_overlap(self, native_media: ParsedMedia) -> list[dict[str, Any]]:
        """Hold any manual session owned by the same user for the same canonical item as native playback."""
        if native_media.server_type not in NATIVE_MEDIA_SERVERS:
            return []
        native_owner = native_media.username.strip().casefold()
        if not native_owner:
            return []
        now = self._clock()
        superseded: list[dict[str, Any]] = []
        for session in list(self.sessions.values()):
            manual = session.get("manual_playback")
            if not isinstance(manual, dict) or manual.get("completion_claimed"):
                continue
            if manual.get("status") == "superseded_by_native":
                continue
            if str(session.get("username") or "").strip().casefold() != native_owner:
                continue
            manual_media = session.get("parsed_media")
            if not isinstance(manual_media, ParsedMedia):
                continue
            if not self._same_item(native_media, manual_media, allow_legacy_slot=False):
                continue
            elapsed_ms, _ = self._manual_elapsed_details(session, now)
            manual["active_elapsed_ms"] = elapsed_ms
            manual["playing_since_utc"] = None
            manual["due_at_utc"] = None
            manual["auto_complete"] = False
            manual["status"] = "superseded_by_native"
            manual["reason_code"] = "native_playback_overlap_held"
            session["state"] = "paused"
            session["updated_at"] = now
            session.pop("_playing_since_monotonic", None)
            gen = str(session.get("_generation") or "")
            corr = str(manual.get("correlation_id") or self._manual_correlation_id(gen))
            if gen:
                self._record_manual_outcome(
                    gen, "superseded_by_native", "native_playback_overlap_held", correlation_id=corr
                )
            if self._allows_active_snapshot(session):
                self._record_manual_telemetry("manual_overlap", "native_playback_overlap_held", corr)
            superseded.append(session)
        if superseded:
            self._save_state()
        return superseded

    def has_overlapping_native_playback(self, manual_media: ParsedMedia) -> bool:
        """Return whether native playback is active or recently claimed for the same owner and canonical item."""
        owner = manual_media.username.strip().casefold()
        if not owner:
            return False
        now = self._clock()
        for session in self.sessions.values():
            s_media = session.get("parsed_media")
            if not isinstance(s_media, ParsedMedia) or s_media.server_type not in NATIVE_MEDIA_SERVERS:
                continue
            if str(s_media.username or "").strip().casefold() != owner:
                continue
            if self._same_item(s_media, manual_media, allow_legacy_slot=False):
                return True
        for _, claim_media, claimed_at in self._completion_claims.values():
            if now - claimed_at > self.stale_timeout_seconds:
                continue
            if claim_media.server_type not in NATIVE_MEDIA_SERVERS:
                continue
            if str(claim_media.username or "").strip().casefold() != owner:
                continue
            if self._same_item(claim_media, manual_media, allow_legacy_slot=False):
                return True
        return False

    def manual_playback_diagnostics(self, permits_time: Callable[[float], bool] | None = None) -> dict[str, Any]:
        """Return sanitized manual playback lifecycle diagnostics excluding protected viewings and PII."""
        counts = {
            "timed": 0,
            "start_only": 0,
            "legacy_stuck": 0,
            "paused": 0,
            "confirmation_required": 0,
            "superseded_by_native": 0,
            "uncertain": 0,
        }
        for session in self.sessions.values():
            manual = session.get("manual_playback")
            if not isinstance(manual, dict):
                continue
            if not self._allows_active_snapshot(session):
                continue
            status = str(manual.get("status") or "")
            mode = str(manual.get("mode") or "start_only")
            if status == "legacy_stuck":
                counts["legacy_stuck"] += 1
            elif status == "uncertain":
                counts["uncertain"] += 1
            elif status == "confirmation_required":
                counts["confirmation_required"] += 1
            elif status == "superseded_by_native":
                counts["superseded_by_native"] += 1
            elif session.get("state") == "paused" or status == "paused":
                counts["paused"] += 1
            elif mode == "timed":
                counts["timed"] += 1
            else:
                counts["start_only"] += 1
        recent = [
            dict(entry)
            for entry in self._recent_manual_telemetry
            if permits_time is None or permits_time(float(entry.get("recorded_at", 0.0)))
        ]
        filtered_counts: Counter[str] = Counter()
        for recorded_at, count_key in self._manual_telemetry_records:
            if permits_time is None or permits_time(recorded_at):
                filtered_counts[count_key] += 1
        return {
            "schema_version": 3,
            "active_manual_counts": counts,
            "earliest_due_at": self.earliest_manual_due_at(visible_only=True),
            "telemetry_counts": dict(filtered_counts),
            "recent_events": recent,
        }

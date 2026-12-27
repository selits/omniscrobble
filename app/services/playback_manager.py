import hashlib
import json
import logging
import time
from asyncio import Task
from collections import Counter
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from itertools import count
from math import ceil, isfinite
from pathlib import Path
from typing import Any, Literal, Optional
from uuid import uuid4

from app.media_identity import (
    IdentityIndex,
    PlaybackSource,
    conflicting_ids,
    identifier,
    normalize_plex_account_id,
    normalize_plex_rating_key,
    normalize_plex_uuid,
    playback_source,
    projected_media_identity,
)
from app.plex_parser import ParsedMedia, PlexSessionObservation
from app.services.atomic_writer import atomic_write_json
from app.services.notifier import format_media_title, get_trakt_url

logger = logging.getLogger("omniscrobble.playback")

PlexPollCandidate = tuple[dict[str, Any], dict[str, Any]]
PlexStartDelivery = Callable[["ParsedMedia"], Coroutine[Any, Any, None]]
PLEX_CLOSE_GUARD_SECONDS = 120.0
PLEX_COMPLETION_OFFSET_MAX_AGE = 120.0
PLEX_DISAPPEARANCE_GRACE_SECONDS = 30.0
MAX_PLEX_CLOSE_RECORDS = 256
MAX_PLEX_RECEIPT_SLOTS = 2048
MAX_PENDING_PLEX_TERMINALS = 128
PLEX_ORDERED_EVENTS = frozenset({"media.play", "media.resume", "media.pause", "media.stop", "media.scrobble"})
MANUAL_RESTART_CATCHUP_MAX_OVERDUE_SECONDS = 1800.0
MANUAL_CLOCK_REGRESSION_TOLERANCE_SECONDS = 30.0
MAX_MANUAL_GENERATION_OUTCOMES = 256
MAX_MANUAL_TELEMETRY_EVENTS = 50
NATIVE_MEDIA_SERVERS = frozenset({"plex", "jellyfin", "emby", "tautulli"})


@dataclass(frozen=True)
class PlaybackMeasurement:
    progress: float
    age_seconds: float | None
    source: Literal["playback_event", "plex_poll"] | None
    duration_ms: float


def measured_progress(offset: object, duration: object) -> float | None:
    """Report a percentage only when an offset and runtime are both valid."""
    if (
        isinstance(offset, (int, float))
        and isinstance(duration, (int, float))
        and not isinstance(offset, bool)
        and not isinstance(duration, bool)
        and isfinite(duration)
        and 0 < duration
        and 0 <= offset <= duration
    ):
        return offset / duration * 100
    return None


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
        clock: Callable[[], float] | None = None,
        *,
        monotonic: Callable[[], float] | None = None,
        state_path: Path | None = None,
        visibility_guard: Callable[[ParsedMedia, float], bool] | None = None,
        finished_visibility_guard: Callable[[ParsedMedia, float], bool] | None = None,
        plex_media_filter: Callable[[ParsedMedia], bool] | None = None,
        on_change: Callable[[str, str | None], Any] | None = None,
    ):
        self._clock = clock or (lambda: time.time())
        self._monotonic = monotonic
        self.stale_timeout_seconds = stale_timeout_seconds
        self._visibility_guard = visibility_guard
        self._plex_media_filter = plex_media_filter
        self._finished_visibility_guard = (
            finished_visibility_guard if finished_visibility_guard is not None else visibility_guard
        )
        self._on_change = on_change
        self.sessions: dict[str, dict[str, Any]] = {}
        self.recently_finished: Optional[dict[str, Any]] = None
        # Private, source-scoped claims prevent a late terminal webhook from
        # writing the same completion again after its active session was closed.
        # Keyed per (slot_key, item_signature) so advancing to the next episode
        # does not evict the preceding episode's claim before late terminal events.
        self._completion_claims: dict[str, tuple[str, ParsedMedia, float]] = {}
        self._inflight_completions: dict[object, tuple[str, ParsedMedia]] = {}
        self._completion_suppression_counts: Counter[tuple[str, str]] = Counter()
        self._recent_completion_suppressions: list[dict[str, Any]] = []
        self._manual_generation_outcomes: dict[str, dict[str, Any]] = {}
        self._manual_telemetry_counts: Counter[str] = Counter()
        self._manual_telemetry_records: list[tuple[float, str]] = []
        self._recent_manual_telemetry: list[dict[str, Any]] = []
        self._pending_plex_terminals: set[tuple[str, str]] = set()
        self._pending_plex_terminal_records: dict[tuple[str, str], dict[str, Any]] = {}
        self._closed_plex_viewings: dict[str, float] = {}
        self._closed_plex_policy_denials: set[str] = set()
        self._plex_receipts = count(1)
        self._latest_plex_receipt: dict[str, int] = {}
        self._state_path = state_path
        if self._state_path is not None:
            self._load_state()

    @staticmethod
    def _stored_media(media: ParsedMedia) -> dict[str, Any]:
        """Persist only fields needed to restore session identity and measured progress."""
        fields = {
            "event",
            "username",
            "media_type",
            "title",
            "show_title",
            "show_year",
            "season",
            "episode",
            "year",
            "progress",
            "duration_ms",
            "view_offset_ms",
            "player",
            "device",
            "server_type",
            "rating_key",
            "ids",
            "show_ids",
            "ids_scope",
        }
        values = media.model_dump(include=fields)
        playback = PlaybackManager._source(media)
        source = playback.reference.source
        # Keep only the source identity needed to recheck Incognito on restore.
        if media.server_type == "plex":
            raw = media.raw_payload if isinstance(media.raw_payload, dict) else {}
            plex_payload: dict[str, Any] = {
                "Server": {"uuid": source.instance},
                "Account": {"id": source.account},
                "Player": {"uuid": playback.device_id},
            }
            if isinstance(raw.get("owner"), bool):
                plex_payload["owner"] = raw["owner"]
            values["raw_payload"] = plex_payload
        elif media.server_type in {"jellyfin", "emby"}:
            values["raw_payload"] = {
                "ServerId": source.instance,
                "UserId": source.account,
                "DeviceId": playback.device_id,
                "PlaySessionId": playback.reference.session_id,
            }
        elif media.server_type == "dashboard" and playback.reference.session_id:
            values["raw_payload"] = {"PlaySessionId": playback.reference.session_id}
        return values

    @staticmethod
    def _manual_correlation_id(generation: str) -> str:
        digest = hashlib.sha256(f"omniscrobble:manual-trace:v1:{generation}".encode()).hexdigest()
        return f"m-{digest[:16]}"

    def _record_manual_telemetry(
        self,
        event_kind: str,
        reason_code: str,
        correlation_id: str,
        *,
        destination: str | None = None,
        http_status: int | None = None,
        item_confirmed: bool | None = None,
        retry_disposition: str | None = None,
    ) -> None:
        """Record bounded, sanitized manual playback lifecycle diagnostics without titles/IDs/users."""
        now = self._clock()
        kind = str(event_kind or "unknown")[:48]
        reason = str(reason_code or "unknown")[:64]
        count_key = f"{kind}:{reason}"
        self._manual_telemetry_counts[count_key] += 1
        self._manual_telemetry_records.append((now, count_key))
        if len(self._manual_telemetry_records) > 512:
            self._manual_telemetry_records = self._manual_telemetry_records[-512:]
        entry: dict[str, Any] = {
            "event": kind,
            "reason_code": reason,
            "correlation_id": str(correlation_id)[:32],
            "recorded_at": now,
        }
        if destination is not None:
            entry["destination"] = str(destination)[:32]
        if http_status is not None:
            entry["http_status"] = int(http_status)
        if item_confirmed is not None:
            entry["item_confirmed"] = bool(item_confirmed)
        if retry_disposition is not None:
            entry["retry_disposition"] = str(retry_disposition)[:32]
        self._recent_manual_telemetry.append(entry)
        if len(self._recent_manual_telemetry) > MAX_MANUAL_TELEMETRY_EVENTS:
            self._recent_manual_telemetry = self._recent_manual_telemetry[-MAX_MANUAL_TELEMETRY_EVENTS:]

    def _manual_session_stale_limit(self, session: dict[str, Any]) -> float:
        manual = session.get("manual_playback")
        if (
            isinstance(manual, dict)
            and manual.get("mode") == "timed"
            and session.get("state") == "playing"
            and isinstance(manual.get("runtime_ms"), (int, float))
            and manual["runtime_ms"] > 0
        ):
            return max(float(self.stale_timeout_seconds), float(manual["runtime_ms"]) / 1000.0 + 3600.0)
        return float(self.stale_timeout_seconds)

    def _load_state(self) -> None:
        """Restore fresh sessions and completion claims without raw webhook payloads."""
        assert self._state_path is not None
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") not in {1, 2, 3}:
                return
            now = self._clock()
            for item in data.get("sessions", []):
                if not isinstance(item, dict):
                    continue
                stale_limit = self._manual_session_stale_limit(item)
                if now - float(item.get("updated_at", 0)) > stale_limit:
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
                if not session.get("_generation"):
                    session["_generation"] = uuid4().hex
                # Legacy snapshots retain measured offsets but do not establish
                # when they were measured. updated_at also tracks lifecycle changes.
                session.setdefault("_progress_observed_at", None)
                session.setdefault("_progress_source", None)
                session.setdefault("_native_plex", self._is_native_plex(media))
                if session["_native_plex"]:
                    session["_plex_restored"] = True
                session.setdefault("_last_webhook_state", session.get("state"))
                session.setdefault("last_heartbeat_at", session.get("updated_at", now))
                session_generation = str(session["_generation"])
                if not session["_native_plex"] and (
                    isinstance(session.get("manual_playback"), dict) or session.get("player") == "Web Dashboard"
                ):
                    visible_on_restore = self._allows_active_snapshot(session)
                    if not isinstance(session.get("manual_playback"), dict):
                        # Legacy v1/v2 stuck manual session: never migrate into auto-completion.
                        corr = self._manual_correlation_id(session_generation)
                        raw_dur = session.get("duration_ms")
                        session["manual_playback"] = {
                            "version": 1,
                            "source_kind": "legacy_manual",
                            "session_id": f"legacy-{session_generation[:12]}",
                            "correlation_id": corr,
                            "mode": "start_only",
                            "auto_complete": False,
                            "status": "legacy_stuck",
                            "reason_code": "legacy_session_confirmation_required",
                            "runtime_ms": int(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None,
                            "runtime_source": "legacy",
                            "started_at_utc": float(session.get("_first_observed_at", session.get("updated_at", now))),
                            "playing_since_utc": None,
                            "active_elapsed_ms": 0,
                            "total_paused_ms": 0,
                            "pause_intervals": [],
                            "threshold_percent": 90.0,
                            "min_duration_seconds": 0,
                            "due_at_utc": None,
                            "selected_trackers": None,
                            "cowatch_intended": False,
                            "cowatch_partner": None,
                            "start_outcomes": {},
                            "completion_claimed": False,
                            "completion_operation_id": None,
                            "watched_at": None,
                            "restored_catchup": False,
                        }
                        if visible_on_restore:
                            self._record_manual_telemetry(
                                "manual_restore", "legacy_session_confirmation_required", corr
                            )
                    else:
                        manual = dict(session["manual_playback"])
                        corr = str(manual.get("correlation_id") or self._manual_correlation_id(session_generation))
                        manual["correlation_id"] = corr
                        session["manual_playback"] = manual
                        if manual.get("completion_claimed") or manual.get("status") in {"completing", "uncertain"}:
                            session["state"] = "paused"
                            manual["status"] = "uncertain"
                            manual["reason_code"] = "completion_interrupted_restart"
                            manual["auto_complete"] = False
                            manual["completion_claimed"] = True
                            manual["completion_interrupted"] = True
                            manual["playing_since_utc"] = None
                            manual["due_at_utc"] = None
                            if visible_on_restore:
                                self._record_manual_telemetry("manual_restore", "completion_interrupted_restart", corr)
                        elif (
                            manual.get("mode") == "timed"
                            and manual.get("auto_complete") is True
                            and not manual.get("completion_claimed")
                            and session.get("state") == "playing"
                            and isinstance(manual.get("runtime_ms"), (int, float))
                            and manual["runtime_ms"] > 0
                            and isinstance(manual.get("playing_since_utc"), (int, float))
                        ):
                            playing_since = float(manual["playing_since_utc"])
                            runtime_ms = int(manual["runtime_ms"])
                            base_elapsed = max(0, int(manual.get("active_elapsed_ms") or 0))
                            threshold_pct = float(manual.get("threshold_percent") or 90.0)
                            required_ms = ceil(runtime_ms * (threshold_pct / 100.0))
                            if now < playing_since - MANUAL_CLOCK_REGRESSION_TOLERANCE_SECONDS:
                                session["state"] = "paused"
                                manual["status"] = "confirmation_required"
                                manual["reason_code"] = "clock_discontinuity_confirmation_required"
                                manual["playing_since_utc"] = None
                                manual["due_at_utc"] = None
                                if visible_on_restore:
                                    self._record_manual_telemetry(
                                        "manual_restore", "clock_discontinuity_confirmation_required", corr
                                    )
                            else:
                                elapsed_ms = base_elapsed + int(round(max(0.0, now - playing_since) * 1000.0))
                                if elapsed_ms < required_ms:
                                    manual["status"] = "playing"
                                    manual["reason_code"] = "restored_in_progress"
                                    manual["active_elapsed_ms"] = elapsed_ms
                                    manual["playing_since_utc"] = now
                                    manual["due_at_utc"] = now + max(0.0, (required_ms - elapsed_ms) / 1000.0)
                                    if self._monotonic is not None:
                                        session["_playing_since_monotonic"] = self._monotonic()
                                    if visible_on_restore:
                                        self._record_manual_telemetry("manual_restore", "restored_in_progress", corr)
                                else:
                                    due_at = playing_since + max(0.0, (required_ms - base_elapsed) / 1000.0)
                                    overdue = now - due_at
                                    if (
                                        0.0 <= overdue <= MANUAL_RESTART_CATCHUP_MAX_OVERDUE_SECONDS
                                        and visible_on_restore
                                    ):
                                        manual["status"] = "completion_due"
                                        manual["reason_code"] = "restart_catchup_bounded"
                                        manual["restored_catchup"] = True
                                        manual["active_elapsed_ms"] = min(runtime_ms, elapsed_ms)
                                        manual["playing_since_utc"] = now
                                        manual["due_at_utc"] = due_at
                                        if self._monotonic is not None:
                                            session["_playing_since_monotonic"] = self._monotonic()
                                        self._record_manual_telemetry("manual_restore", "restart_catchup_bounded", corr)
                                    else:
                                        session["state"] = "paused"
                                        manual["status"] = "confirmation_required"
                                        manual["reason_code"] = "restart_stale_confirmation_required"
                                        manual["active_elapsed_ms"] = min(runtime_ms, elapsed_ms)
                                        manual["playing_since_utc"] = None
                                        manual["due_at_utc"] = None
                                        if visible_on_restore:
                                            self._record_manual_telemetry(
                                                "manual_restore", "restart_stale_confirmation_required", corr
                                            )
                self.sessions[key] = session
            outcomes = data.get("manual_generation_outcomes", {})
            if isinstance(outcomes, dict):
                self._manual_generation_outcomes = {
                    gen: rec for gen, rec in outcomes.items() if isinstance(gen, str) and isinstance(rec, dict)
                }
                while len(self._manual_generation_outcomes) > MAX_MANUAL_GENERATION_OUTCOMES:
                    oldest_gen = next(iter(self._manual_generation_outcomes))
                    self._manual_generation_outcomes.pop(oldest_gen, None)
            for item in data.get("completion_claims", []):
                if not isinstance(item, dict) or now - float(item.get("claimed_at", 0)) > self.stale_timeout_seconds:
                    continue
                media_data = item.get("media")
                key = item.get("key")
                if isinstance(media_data, dict) and isinstance(key, str):
                    claim_media = ParsedMedia(**media_data)
                    claim_key = self._completion_claim_key(key, claim_media)
                    self._completion_claims[claim_key] = (key, claim_media, float(item["claimed_at"]))
            closed = data.get("closed_plex_viewings", {})
            if isinstance(closed, dict):
                self._closed_plex_viewings = {
                    key: stamp for key, stamp in closed.items() if isinstance(stamp, (int, float))
                }
                self._prune_plex_close_records(now)
            denied = data.get("closed_plex_policy_denials", [])
            if isinstance(denied, list):
                self._closed_plex_policy_denials = {
                    key for key in denied if isinstance(key, str) and key in self._closed_plex_viewings
                }
            session_generations = {
                session.get("_generation")
                for session in self.sessions.values()
                if isinstance(session.get("_generation"), str) and session.get("_generation")
            }
            for item in data.get("pending_plex_terminals", []):
                if not isinstance(item, dict) or len(self._pending_plex_terminals) >= MAX_PENDING_PLEX_TERMINALS:
                    continue
                generation = item.get("generation")
                event = item.get("event")
                deadline_epoch = item.get("deadline_epoch")
                media_data = item.get("media")
                if (
                    not isinstance(generation, str)
                    or generation not in session_generations
                    or event not in {"media.stop", "media.scrobble"}
                    or not isinstance(deadline_epoch, (int, float))
                    or isinstance(deadline_epoch, bool)
                    or not (0 < float(deadline_epoch) - now <= 120.0)
                    or not isinstance(media_data, dict)
                ):
                    continue
                restored_media = ParsedMedia(**media_data)
                restored_media._live_webhook = True
                restored_media._plex_viewing_generation = generation
                key = (generation, event)
                self._pending_plex_terminals.add(key)
                self._pending_plex_terminal_records[key] = {
                    "generation": generation,
                    "event": event,
                    "deadline_epoch": float(deadline_epoch),
                    "media": self._stored_media(restored_media),
                }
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
                "version": 3,
                "sessions": [
                    {
                        **{
                            name: value
                            for name, value in session.items()
                            if name
                            not in {
                                "parsed_media",
                                "_deferred_plex_start",
                                "_plex_poll_filter_evidence",
                                "_plex_restored",
                                "_playing_since_monotonic",
                            }
                        },
                        "media": self._stored_media(session["parsed_media"]),
                    }
                    for session in self.sessions.values()
                    if isinstance(session.get("parsed_media"), ParsedMedia)
                ],
                "completion_claims": [
                    {"key": slot_key, "claimed_at": claimed_at, "media": self._stored_media(media)}
                    for slot_key, media, claimed_at in self._completion_claims.values()
                ],
                "manual_generation_outcomes": self._manual_generation_outcomes,
                "closed_plex_viewings": self._closed_plex_viewings,
                "closed_plex_policy_denials": sorted(self._closed_plex_policy_denials),
                "pending_plex_terminals": list(self._pending_plex_terminal_records.values()),
            }
            atomic_write_json(self._state_path, data)
        except (OSError, TypeError, ValueError) as exc:
            logging.getLogger("omniscrobble.playback").warning("Could not persist playback session state: %s", exc)

    @staticmethod
    def estimate_position(session: dict[str, Any], now: Optional[float] = None) -> Optional[tuple[float, float]]:
        """Estimate position and duration in seconds from an available display anchor."""
        dur_ms = session.get("duration_ms")
        if not dur_ms or dur_ms <= 0:
            return None
        offset_ms = session.get("view_offset_ms")
        if session.get("_native_plex"):
            observed_offset = session.get("observed_offset_ms")
            if measured_progress(observed_offset, dur_ms) is None:
                return None
            if measured_progress(offset_ms, dur_ms) is None:
                offset_ms = observed_offset
        now = time.time() if now is None else now
        dur_sec = dur_ms / 1000.0
        offset_sec = (offset_ms or 0) / 1000.0
        current_sec = offset_sec
        if session.get("state", "playing") == "playing":
            elapsed = max(0.0, now - session.get("updated_at", now))
            current_sec = min(dur_sec, offset_sec + elapsed)
        return current_sec, dur_sec

    @staticmethod
    def _source(media: ParsedMedia) -> PlaybackSource:
        return playback_source(media.server_type, media.username, media.player, media.device, media.raw_payload)

    @staticmethod
    def _is_native_plex(media: ParsedMedia) -> bool:
        if media.server_type != "plex":
            return False
        # Manual starts also use the default server type on ParsedMedia.
        source = PlaybackManager._source(media)
        return bool(
            media._live_webhook
            or "Metadata" in media.raw_payload
            or identifier(media.rating_key)
            or source.reference.source.instance
            or source.reference.source.account
            or source.device_id
        )

    def _get_key(self, media: ParsedMedia) -> str:
        # Do not publish provider account, server, device, or session IDs.
        return hashlib.sha256(json.dumps(self._source(media).key()).encode()).hexdigest()

    @staticmethod
    def _compatible_slot(left: ParsedMedia, right: ParsedMedia) -> bool:
        """Return whether two playback observations provably refer to the same user/device slot."""
        if left.server_type != right.server_type:
            return False
        left_src = PlaybackManager._source(left)
        right_src = PlaybackManager._source(right)
        left_user = left.username.strip().casefold()
        right_user = right.username.strip().casefold()
        if left.server_type == "plex":
            left_srv = normalize_plex_uuid(left_src.reference.source.instance)
            right_srv = normalize_plex_uuid(right_src.reference.source.instance)
            left_dev = normalize_plex_uuid(left_src.device_id)
            right_dev = normalize_plex_uuid(right_src.device_id)
            if not (
                left_srv and right_srv and left_srv == right_srv and left_dev and right_dev and left_dev == right_dev
            ):
                return False
            left_acc = normalize_plex_account_id(left_src.reference.source.account)
            right_acc = normalize_plex_account_id(right_src.reference.source.account)
            if left_acc and right_acc and left_acc == right_acc:
                return True
            return bool(left_user and left_user == right_user and (left_acc in {None, "1"} or right_acc in {None, "1"}))
        if left.server_type in {"jellyfin", "emby"}:
            left_srv = (identifier(left_src.reference.source.instance) or "").casefold()
            right_srv = (identifier(right_src.reference.source.instance) or "").casefold()
            left_dev = (identifier(left_src.device_id) or "").casefold()
            right_dev = (identifier(right_src.device_id) or "").casefold()
            if not (
                left_srv and right_srv and left_srv == right_srv and left_dev and right_dev and left_dev == right_dev
            ):
                return False
            left_acc = (identifier(left_src.reference.source.account) or "").casefold()
            right_acc = (identifier(right_src.reference.source.account) or "").casefold()
            if left_acc and right_acc:
                if left_acc != right_acc:
                    return False
            elif not (left_user and left_user == right_user):
                return False
            left_sid = (identifier(left_src.reference.session_id) or "").casefold()
            right_sid = (identifier(right_src.reference.session_id) or "").casefold()
            if left_sid and right_sid and left_sid != right_sid:
                return False
            return True
        return False

    def _resolve_session_key(self, media: ParsedMedia) -> str:
        """Resolve an observation to an existing compatible active slot, or fall back to its exact key."""
        exact_key = self._get_key(media)
        if exact_key in self.sessions:
            return exact_key
        matches = [
            key
            for key, session in self.sessions.items()
            if isinstance(session.get("parsed_media"), ParsedMedia)
            and self._compatible_slot(media, session["parsed_media"])
        ]
        if len(matches) == 1:
            return matches[0]
        return exact_key

    def get_matching_session(self, media: ParsedMedia) -> dict[str, Any] | None:
        """Return the active session matching this media across proven source aliases."""
        session = self.sessions.get(self._resolve_session_key(media))
        if session is not None and self._matches_session(media, session):
            return session
        return None

    @staticmethod
    def _completion_claim_key(slot_key: str, media: ParsedMedia) -> str:
        """Build a stable per-(slot, item) claim key so next-episode starts keep prior claims."""
        native_id = normalize_plex_rating_key(media.rating_key)
        if native_id:
            item_token: list[object] = ["native", media.media_type, native_id]
        else:
            identity = projected_media_identity(media)
            ids_part = sorted(identity.ids.items())
            coords_part = list(identity.coordinates) if identity.coordinates else None
            item_token = ["id", identity.kind, identity.title, identity.year, coords_part, ids_part]
        return hashlib.sha256(json.dumps([slot_key, item_token]).encode()).hexdigest()

    def record_completion_suppression(
        self,
        media: ParsedMedia,
        *,
        event_origin: str,
        suppression_reason: str = "same_viewing_completion_already_claimed",
    ) -> None:
        """Record bounded, sanitized duplicate-completion suppression telemetry."""
        now = self._clock()
        if not self._allows_active_media(media, now):
            return
        session = self.get_matching_session(media)
        if session is not None and not self._allows_active_snapshot(session):
            return
        origin = str(event_origin or "unknown")[:48]
        reason = str(suppression_reason or "unknown")[:64]
        self._completion_suppression_counts[(origin, reason)] += 1
        entry = {
            "event_origin": origin,
            "viewing_reference": self._viewing_reference(session) if session is not None else None,
            "suppression_reason": reason,
            "recorded_at": now,
        }
        self._recent_completion_suppressions.append(entry)
        if len(self._recent_completion_suppressions) > 50:
            self._recent_completion_suppressions = self._recent_completion_suppressions[-50:]

    def completion_suppression_diagnostics(self) -> dict[str, Any]:
        """Return bounded, sanitized completion suppression telemetry for read-only diagnostics."""
        by_origin_reason = [
            {"event_origin": origin, "suppression_reason": reason, "count": count}
            for (origin, reason), count in sorted(self._completion_suppression_counts.items())
        ]
        return {
            "total_suppressed": sum(self._completion_suppression_counts.values()),
            "counts": by_origin_reason,
            "recent": list(self._recent_completion_suppressions[-20:]),
        }

    def next_plex_receipt(self) -> int:
        """Allocate a process-local receipt before asynchronously decoding the webhook."""
        return next(self._plex_receipts)

    def _plex_receipt_key(self, media: ParsedMedia) -> str | None:
        if (
            media.server_type != "plex"
            or not media._live_webhook
            or media._plex_receipt_sequence is None
            or media.event not in PLEX_ORDERED_EVENTS
        ):
            return None
        source = self._source(media)
        endpoint = source.reference.source
        if not (endpoint.instance and endpoint.account and source.device_id):
            return None
        return self._resolve_session_key(media)

    def plex_receipt_is_superseded(self, media: ParsedMedia) -> bool:
        if media._plex_terminal_retry_deadline is not None:
            # Deferred checks already verify that they still belong to the original viewing.
            return False
        key = self._plex_receipt_key(media)
        receipt = media._plex_receipt_sequence
        return key is not None and receipt is not None and receipt < self._latest_plex_receipt.get(key, 0)

    def plex_realtime_is_current(self, media: ParsedMedia) -> bool:
        guard = media._plex_recovered_start_guard
        return (guard is None or guard()) and not self.plex_receipt_is_superseded(media)

    def defer_plex_start(self, session: dict[str, Any], send: PlexStartDelivery) -> None:
        if self.sessions.get(session["key"]) is session:
            session["_deferred_plex_start"] = send

    def _take_plex_start(
        self,
        session: dict[str, Any],
        evidence: ParsedMedia,
        measurement: PlaybackMeasurement,
        allow_media: Callable[[ParsedMedia], bool],
    ) -> tuple[PlexStartDelivery, ParsedMedia] | None:
        send = session.get("_deferred_plex_start")
        if send is None:
            return None
        offset = session.get("observed_offset_ms")

        def current() -> bool:
            latest = self._measurement(session, self._clock())
            return (
                self.sessions.get(session["key"]) is session
                and session.get("state") == "playing"
                and session.get("duration_ms") == evidence.duration_ms
                and session.get("observed_offset_ms") == offset
                and latest is not None
                and latest.age_seconds is not None
                and latest.age_seconds <= PLEX_COMPLETION_OFFSET_MAX_AGE
                and not session.get("scrobbled")
                and not any(generation == session["_generation"] for generation, _ in self._pending_plex_terminals)
                and self._allows_active_snapshot(session)
                and allow_media(session.get("_plex_poll_filter_evidence", evidence))
            )

        if not current():
            return None
        session.pop("_deferred_plex_start")
        media = evidence.model_copy(
            update={
                "duration_ms": session["duration_ms"],
                "view_offset_ms": offset,
                "progress": measurement.progress,
            }
        )
        # Poll recovery belongs to the current transition. Duplicate webhook receipts
        # may advance ordering without replacing that transition.
        media._plex_receipt_sequence = None
        media._plex_recovered_start_guard = current
        return send, media

    def plex_automation_evidence(self, media: ParsedMedia) -> ParsedMedia:
        """Use the last verified facts from the same viewing for deferred routing."""
        session = self.sessions.get(self._resolve_session_key(media))
        if session is not None and session.get("_generation") == media._plex_viewing_generation:
            evidence: ParsedMedia = session.get("_plex_poll_filter_evidence", media)
            return evidence
        return media

    def _record_plex_receipt(self, media: ParsedMedia) -> None:
        """Record an accepted observation without lowering the player's receipt order."""
        key = self._plex_receipt_key(media)
        receipt = media._plex_receipt_sequence
        if key is None or receipt is None or receipt <= self._latest_plex_receipt.get(key, 0):
            return
        self._latest_plex_receipt.pop(key, None)
        self._latest_plex_receipt[key] = receipt
        if len(self._latest_plex_receipt) > MAX_PLEX_RECEIPT_SLOTS:
            self._latest_plex_receipt.pop(next(iter(self._latest_plex_receipt)))

    def _plex_close_key(self, media: ParsedMedia) -> str | None:
        """Scope recent closures to a native item on an identified Plex player."""
        if media.server_type != "plex":
            return None
        source = self._source(media)
        endpoint = source.reference.source
        rating_key = identifier(media.rating_key)
        if not (endpoint.instance and endpoint.account and source.device_id and rating_key):
            return None
        identity = (*source.key(), media.media_type, rating_key)
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def is_closed_plex_transition(self, media: ParsedMedia) -> bool:
        """Check whether a live transition refers to a recently ended Plex viewing."""
        if not media._live_webhook or media.event not in {"media.pause", "media.resume", "media.stop"}:
            return False
        return self._recent_plex_close_key(media) is not None

    def _recent_plex_close_key(self, media: ParsedMedia) -> str | None:
        key = self._plex_close_key(media)
        if key is None:
            return None
        closed_at = self._closed_plex_viewings.get(key)
        if closed_at is None:
            return None
        if not 0 <= self._clock() - closed_at < PLEX_CLOSE_GUARD_SECONDS:
            self._forget_plex_close(key)
            return None
        return key

    def _forget_plex_close(self, key: str) -> None:
        self._closed_plex_viewings.pop(key, None)
        self._closed_plex_policy_denials.discard(key)

    def _prune_plex_close_records(self, now: float) -> None:
        recent = [
            (key, closed_at)
            for key, closed_at in self._closed_plex_viewings.items()
            if 0 <= now - closed_at < PLEX_CLOSE_GUARD_SECONDS
        ]
        recent.sort(key=lambda pair: pair[1])
        self._closed_plex_viewings = dict(recent[-MAX_PLEX_CLOSE_RECORDS:])
        self._closed_plex_policy_denials.intersection_update(self._closed_plex_viewings)

    def _record_plex_close(self, media: ParsedMedia, now: float, session: dict[str, Any] | None = None) -> None:
        key = self._plex_close_key(media)
        if key is None:
            return
        self._prune_plex_close_records(now)
        if session is not None and not self._plex_session_rules_allow(session, media):
            self._closed_plex_policy_denials.add(key)
        if key in self._closed_plex_viewings:
            return
        self._closed_plex_viewings[key] = now
        if len(self._closed_plex_viewings) > MAX_PLEX_CLOSE_RECORDS:
            self._forget_plex_close(next(iter(self._closed_plex_viewings)))

    @staticmethod
    def _same_item(media: ParsedMedia, current: ParsedMedia, *, allow_legacy_slot: bool = False) -> bool:
        first, second = projected_media_identity(media), projected_media_identity(current)
        if first.kind != second.kind or conflicting_ids(first, second):
            return False
        if first.coordinates and second.coordinates and first.coordinates != second.coordinates:
            return False
        left_native = normalize_plex_rating_key(media.rating_key)
        right_native = normalize_plex_rating_key(current.rating_key)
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
            and (
                media.event != "media.play"
                or (
                    session.get("state") != "ending"
                    and (session.get("_generation"), "media.stop") not in self._pending_plex_terminals
                )
            )
            and self._same_item(media, previous, allow_legacy_slot=True)
        )

    def _visible_matching_session(self, media: ParsedMedia) -> dict[str, Any] | None:
        session = self.sessions.get(self._resolve_session_key(media))
        if session is None or not self._matches_session(media, session) or not self._allows_active_snapshot(session):
            return None
        return session

    @staticmethod
    def _viewing_reference(session: dict[str, Any]) -> str | None:
        generation = session.get("_generation")
        if not isinstance(generation, str) or not generation:
            return None
        digest = hashlib.sha256(f"omniscrobble:playback-trace:v1:{generation}".encode()).hexdigest()
        return f"v-{digest[:16]}"

    def viewing_reference(self, media: ParsedMedia) -> str | None:
        """Correlate eligible playback diagnostics without exposing the private slot or generation."""
        session = self._visible_matching_session(media)
        return self._viewing_reference(session) if session is not None else None

    def viewing_progress_context(self, media: ParsedMedia) -> tuple[str | None, PlaybackMeasurement | None]:
        """Read diagnostics from the matching visible slot without refreshing it."""
        session = self._visible_matching_session(media)
        if session is None:
            return None, None
        return self._viewing_reference(session), self._measurement(session, self._clock())

    @staticmethod
    def _measurement(session: dict[str, Any], now: float) -> PlaybackMeasurement | None:
        duration = session.get("duration_ms")
        progress = measured_progress(session.get("observed_offset_ms"), duration)
        if progress is None or not isinstance(duration, (int, float)):
            return None
        observed_at = session.get("_progress_observed_at")
        elapsed = now - observed_at if isinstance(observed_at, (int, float)) else None
        age = elapsed if elapsed is not None and isfinite(elapsed) and elapsed >= 0 else None
        source = session.get("_progress_source")
        return PlaybackMeasurement(
            progress, age, source if source in ("playback_event", "plex_poll") else None, duration
        )

    @staticmethod
    def _plex_runtime_conflicts(media: ParsedMedia, session: dict[str, Any]) -> bool:
        duration = media.duration_ms
        previous_duration = session.get("duration_ms")
        return bool(
            duration is not None
            and duration > 0
            and previous_duration
            and previous_duration > 0
            and duration != previous_duration
            and PlaybackManager._is_native_plex(media)
        )

    @staticmethod
    def _clear_position_for_runtime(session: dict[str, Any], duration_ms: int | None) -> None:
        session.update(
            duration_ms=duration_ms,
            progress=0.0,
            view_offset_ms=None,
            observed_offset_ms=None,
            _progress_observed_at=None,
            _progress_source=None,
        )

    @classmethod
    def _apply_observed_runtime_without_offset(cls, session: dict[str, Any], duration_ms: int) -> None:
        """Accept an initial runtime for an existing offset, or discard a conflicting runtime."""
        previous_duration = session.get("duration_ms")
        if previous_duration and previous_duration > 0 and duration_ms != previous_duration:
            cls._clear_position_for_runtime(session, duration_ms)
            return
        observed_offset = session.get("observed_offset_ms")
        if observed_offset is not None and not 0 <= observed_offset <= duration_ms:
            cls._clear_position_for_runtime(session, duration_ms)
            return
        session["duration_ms"] = duration_ms
        if observed_offset is not None:
            session["view_offset_ms"] = observed_offset
            session["progress"] = round(observed_offset / duration_ms * 100, 1)

    def recover_progress(
        self, media: ParsedMedia, *, require_new_evidence: bool = False, max_offset_age: float | None = None
    ) -> ParsedMedia:
        """Fill missing evidence from a matching session, excluding display and heartbeat estimates."""
        session = self.sessions.get(self._resolve_session_key(media))
        if not self._matches_session(media, session) or session is None:
            return media
        duration = media.duration_ms or session["duration_ms"]
        if not duration or duration <= 0:
            return media
        offset = media.view_offset_ms
        if offset is None:
            if self._plex_runtime_conflicts(media, session):
                return media
            if require_new_evidence and (not media.duration_ms or media.duration_ms == session["duration_ms"]):
                return media
            if max_offset_age is not None:
                observed_at = session.get("_progress_observed_at")
                if (
                    media._playback_offset_rejected
                    or not isinstance(observed_at, (int, float))
                    or not 0 <= self._clock() - observed_at <= max_offset_age
                ):
                    return media
            offset = session.get("observed_offset_ms")
        if offset is None:
            return media
        if (max_offset_age is not None or (media._live_webhook and media.server_type == "plex")) and not (
            0 <= offset <= duration
        ):
            return media
        recovered = media.model_copy(
            update={
                "duration_ms": duration,
                "view_offset_ms": offset,
                "progress": min(100.0, max(0.0, offset / duration * 100.0)),
            }
        )
        recovered._playback_offset_recovered = media._playback_offset_recovered or media.view_offset_ms is None
        return recovered

    def update_playback(self, media: ParsedMedia, state: str = "playing") -> dict[str, Any]:
        """Record or update active streaming session."""
        key = self._resolve_session_key(media)
        title_str = format_media_title(media)
        trakt_url = get_trakt_url(media)

        now = self._clock()
        existing_session = self.sessions.get(key)
        previous = existing_session if existing_session and self._matches_session(media, existing_session) else {}

        duration_ms = media.duration_ms or previous.get("duration_ms")
        view_offset_ms = media.view_offset_ms
        if (
            media._live_webhook
            and media.server_type == "plex"
            and view_offset_ms is not None
            and duration_ms
            and view_offset_ms > duration_ms
        ):
            view_offset_ms = None
        observed_offset_ms = view_offset_ms
        progress = media.progress
        previous_position = previous
        if view_offset_ms is None and previous and self._plex_runtime_conflicts(media, previous):
            previous_position = {}
        if previous_position and view_offset_ms is None:
            observed_offset_ms = previous_position.get("observed_offset_ms")
            # Webhooks may omit position on play/resume updates. Carry forward
            # the estimated current position so refreshing the session does not
            # repeatedly restart dashboard progress at zero.
            estimate = self.estimate_position(previous_position, now)
            if estimate:
                current_sec, duration_sec = estimate
                view_offset_ms = int(current_sec * 1000)
                progress = max(progress, current_sec / duration_sec * 100.0)
            else:
                view_offset_ms = previous_position.get("view_offset_ms")
                progress = max(progress, float(previous_position.get("progress") or 0.0))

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
            "duration_ms": duration_ms,
            "view_offset_ms": view_offset_ms,
            "observed_offset_ms": observed_offset_ms,
            "updated_at": now,
            "last_heartbeat_at": previous.get("last_heartbeat_at", now),
            "trakt_url": trakt_url,
            "poster_url": media.poster_url,
            "backdrop_url": media.backdrop_url,
            "ids": media.ids,
            "parsed_media": media,
            "_first_observed_at": previous.get("_first_observed_at", now),
            "_generation": previous["_generation"] if previous else uuid4().hex,
            "_progress_observed_at": previous_position.get("_progress_observed_at"),
            "_progress_source": previous_position.get("_progress_source"),
            "_native_plex": self._is_native_plex(media),
            "_plex_session_id": previous.get("_plex_session_id"),
            "_last_webhook_state": state,
            # Preserve completion and live movie Co-Watch override across pause/resume updates.
            "scrobbled": bool(previous.get("scrobbled")),
            "cowatch_override": previous.get("cowatch_override"),
        }
        if media.view_offset_ms == observed_offset_ms:
            self._record_progress_observation(session, media, now)
        for name in ("_plex_poll_filter_evidence", "_plex_poll_policy_denied", "_plex_restored"):
            if name in previous:
                session[name] = previous[name]
        if "_deferred_plex_start" in previous and state == "playing" and observed_offset_ms is None:
            session["_deferred_plex_start"] = previous["_deferred_plex_start"]
        if media._live_webhook and media.server_type == "plex":
            media._plex_viewing_generation = session["_generation"]
        self.sessions[key] = session
        self._record_plex_receipt(media)
        if media._live_webhook and media.event == "media.play":
            replaced = existing_session.get("parsed_media") if existing_session and not previous else None
            if isinstance(replaced, ParsedMedia):
                self._record_plex_close(replaced, now, existing_session)
            closed_key = self._plex_close_key(media)
            if closed_key is not None:
                self._forget_plex_close(closed_key)
        if media.server_type in NATIVE_MEDIA_SERVERS and state == "playing":
            self.reconcile_native_overlap(media)
        self._save_state()
        if self._allows_active_snapshot(session):
            self._notify_change("updated", session.get("username"))
        return session

    def refresh_polled_progress(self, media: ParsedMedia) -> bool:
        """Update active session position from a periodic session poll without dispatching a transition."""
        key = self._resolve_session_key(media)
        session = self.sessions.get(key)
        if session is None or not self._matches_session(media, session):
            return False
        now = self._clock()
        prev_progress = float(session.get("progress") or 0.0)
        prev_offset = session.get("observed_offset_ms")
        if media.view_offset_ms is not None:
            self._update_measured_position(session, media)
        else:
            session["updated_at"] = now
            if not session.get("duration_ms") and media.duration_ms and media.duration_ms > 0:
                session["duration_ms"] = media.duration_ms
        self._save_state()
        if (
            media.view_offset_ms is not None
            and (media.view_offset_ms != prev_offset or round(media.progress, 1) != round(prev_progress, 1))
            and self._allows_active_snapshot(session)
        ):
            self._notify_change("updated", session.get("username"))
        return True

    def _notify_change(self, reason: str, username: str | None) -> None:
        if self._on_change is not None:
            self._on_change(reason, username)

    @staticmethod
    def effective_manual_cowatch(session: Mapping[str, Any]) -> bool:
        """Resolve effective Co-Watch intent for a manual session, honoring live overrides."""
        override = session.get("cowatch_override")
        if override == "exclude":
            return False
        if override == "include":
            return True
        manual = session.get("manual_playback")
        return bool(manual.get("cowatch_intended")) if isinstance(manual, Mapping) else False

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
        self._save_state()
        self._notify_change("updated", session.get("username"))
        return session

    def get_cowatch_override(self, media: ParsedMedia) -> Optional[str]:
        """Return any active per-session Co-Watch override for this media session."""
        session = self.sessions.get(self._resolve_session_key(media))
        if not session or not self._matches_session(media, session):
            return None
        if self._clock() - session.get("updated_at", 0) > self.stale_timeout_seconds:
            return None
        override = session.get("cowatch_override")
        return override if override in ("include", "exclude") else None

    def is_scrobbled(self, media: ParsedMedia) -> bool:
        """Return whether the active player session already recorded completion."""
        session = self.sessions.get(self._resolve_session_key(media))
        return bool(self._matches_session(media, session) and session and session.get("scrobbled"))

    def has_completion_claim(self, media: ParsedMedia) -> bool:
        """Return whether completion is already claimed, in flight, or recorded for this viewing."""
        if self.is_scrobbled(media) or self.is_completion_in_flight(media):
            return True
        now = self._clock()
        slot_key = self._resolve_session_key(media)
        for claim_slot_key, claim_media, claimed_at in list(self._completion_claims.values()):
            if now - claimed_at > self.stale_timeout_seconds:
                continue
            if (claim_slot_key == slot_key or self._compatible_slot(media, claim_media)) and self._same_item(
                media, claim_media, allow_legacy_slot=True
            ):
                return True
        return False

    def suppress_duplicate_transition(self, media: ParsedMedia, state: str) -> bool:
        """Keep new runtime evidence without dispatching a repeated playback transition."""
        session = self.sessions.get(self._resolve_session_key(media))
        if (
            not self._matches_session(media, session)
            or session is None
            or session.get("_last_webhook_state", session.get("state")) != state
            or session.get("state") != state
        ):
            return False
        offset = session.get("observed_offset_ms")
        if media.view_offset_ms is not None and media.view_offset_ms != offset:
            return False
        self._record_plex_receipt(media)
        duration = media.duration_ms
        if not session.get("scrobbled") and duration and duration > 0 and duration != session.get("duration_ms"):
            if media.view_offset_ms is None and self._plex_runtime_conflicts(media, session):
                self._clear_position_for_runtime(session, duration)
            elif offset is None:
                session["duration_ms"] = duration
            else:
                recovered = self.recover_progress(media)
                if recovered.view_offset_ms is None:
                    self._clear_position_for_runtime(session, duration)
                else:
                    self._update_measured_position(session, recovered)
            self._save_state()
        return True

    def claim_completion(self, media: ParsedMedia) -> bool:
        """Claim one completion per source slot and item within the session lifetime."""
        if self.is_completion_in_flight(media):
            return False
        now = self._clock()
        for claim_key, (_, _, claimed_at) in list(self._completion_claims.items()):
            if now - claimed_at > self.stale_timeout_seconds:
                self._completion_claims.pop(claim_key, None)
        slot_key = self._resolve_session_key(media)
        for existing_slot_key, existing_media, _ in self._completion_claims.values():
            if (existing_slot_key == slot_key or self._compatible_slot(media, existing_media)) and self._same_item(
                media, existing_media, allow_legacy_slot=True
            ):
                return False
        claim_key = self._completion_claim_key(slot_key, media)
        self._completion_claims[claim_key] = (slot_key, media, now)
        # Bound memory if many distinct sessions complete before expiration.
        while len(self._completion_claims) > 256:
            oldest = min(self._completion_claims, key=lambda item: self._completion_claims[item][2])
            self._completion_claims.pop(oldest, None)
        if media.server_type in NATIVE_MEDIA_SERVERS:
            self.reconcile_native_overlap(media)
        self._save_state()
        return True

    def is_completion_in_flight(self, media: ParsedMedia) -> bool:
        slot_key = self._resolve_session_key(media)
        return any(
            (slot_key == reserved_key or self._compatible_slot(media, reserved_media))
            and self._same_item(media, reserved_media, allow_legacy_slot=True)
            for reserved_key, reserved_media in self._inflight_completions.values()
        )

    @contextmanager
    def completion_delivery(self, media: ParsedMedia) -> Iterator[None]:
        """Hold the reservation through provider I/O even after the active slot closes."""
        token = object()
        self._inflight_completions[token] = (self._resolve_session_key(media), media)
        try:
            yield
        finally:
            self._inflight_completions.pop(token, None)

    def hold_completion_for_task(self, media: ParsedMedia, task: Task[Any]) -> None:
        """Reserve completion before scheduled work can run and release it on every task exit."""
        token = object()
        self._inflight_completions[token] = (self._resolve_session_key(media), media)
        task.add_done_callback(lambda _: self._inflight_completions.pop(token, None))

    def clear_completion_claim(self, media: ParsedMedia) -> None:
        """Allow a new play after the preceding slot has ended."""
        slot_key = self._resolve_session_key(media)
        if self._matches_session(media, self.sessions.get(slot_key)) or self.is_completion_in_flight(media):
            return
        removed = False
        for claim_key, (existing_slot_key, existing_media, _) in list(self._completion_claims.items()):
            if (existing_slot_key == slot_key or self._compatible_slot(media, existing_media)) and self._same_item(
                media, existing_media, allow_legacy_slot=True
            ):
                self._completion_claims.pop(claim_key, None)
                removed = True
        if removed:
            self._save_state()

    def release_rejected_completion(self, media: ParsedMedia) -> None:
        """Release this reservation after a definite rejection with no other delivery."""
        matched_key: str | None = None
        matched_slot_key: str | None = None
        for claim_key, (existing_slot_key, existing_media, _) in self._completion_claims.items():
            if existing_media is media:
                matched_key = claim_key
                matched_slot_key = existing_slot_key
                break
        if matched_key is None or matched_slot_key is None:
            return
        self._completion_claims.pop(matched_key, None)
        session = self.sessions.get(matched_slot_key) or self.sessions.get(self._resolve_session_key(media))
        if session and self._matches_session(media, session):
            session["scrobbled"] = False
        self._save_state()

    @staticmethod
    def _record_progress_observation(session: dict[str, Any], media: ParsedMedia, now: float) -> None:
        if media.view_offset_ms is not None and not media._playback_offset_recovered:
            session["_progress_observed_at"] = now
            session["_progress_source"] = "playback_event"

    def _update_measured_position(self, session: dict[str, Any], media: ParsedMedia) -> None:
        now = self._clock()
        session.update(
            progress=round(media.progress, 1),
            duration_ms=media.duration_ms,
            view_offset_ms=media.view_offset_ms,
            observed_offset_ms=media.view_offset_ms,
            updated_at=now,
        )
        self._record_progress_observation(session, media, now)

    def observe_deferred_completion(self, media: ParsedMedia) -> None:
        """Apply terminal evidence or discard a position tied to a different Plex runtime."""
        if not media.duration_ms:
            return
        session = self.sessions.get(self._resolve_session_key(media))
        if not session or not self._matches_session(media, session) or session.get("scrobbled"):
            return
        if media.view_offset_ms is None:
            if self._plex_runtime_conflicts(media, session):
                self._clear_position_for_runtime(session, media.duration_ms)
                self._record_plex_receipt(media)
                self._save_state()
            return
        if (session.get("observed_offset_ms"), session.get("duration_ms")) == (media.view_offset_ms, media.duration_ms):
            return
        self._update_measured_position(session, media)
        self._record_plex_receipt(media)
        self._save_state()

    def mark_scrobbled(self, media: ParsedMedia) -> None:
        """Claim a matching session's completion and retain its measured position until stop."""
        session = self.sessions.get(self._resolve_session_key(media))
        if session and self._matches_session(media, session):
            session["scrobbled"] = True
            self._record_plex_receipt(media)
            if media.view_offset_ms is not None and media.duration_ms:
                self._update_measured_position(session, media)
            self._save_state()

    def stop_playback(self, media: ParsedMedia) -> Optional[dict[str, Any]]:
        """Remove an ended playback session and retain its available position."""
        native_plex = self._is_native_plex(media)
        if media.view_offset_ms is None or not media.duration_ms:
            media = self.recover_progress(media, max_offset_age=PLEX_COMPLETION_OFFSET_MAX_AGE if native_plex else None)
        key = self._resolve_session_key(media)
        title_str = format_media_title(media)
        existing = self.sessions.get(key)
        matched = self._matches_session(media, existing)
        if media._live_webhook and media.event == "media.stop":
            self._record_plex_close(media, self._clock(), existing if matched else None)
        if existing is None or matched:
            self._record_plex_receipt(media)
        if matched:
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
        stop_progress = measured_progress(media.view_offset_ms, media.duration_ms) if native_plex else media.progress
        finished_entry = {
            "title": title_str,
            "username": media.username,
            "player": media.player or (existing.get("player") if existing else "Plex Client"),
            "device": media.device or (existing.get("device") if existing else ""),
            "media_type": media.media_type,
            "progress": round(stop_progress, 1) if stop_progress is not None else 0.0,
            "progress_available": stop_progress is not None,
            "progress_state": (
                "completed"
                if (existing and existing.get("scrobbled"))
                else ("measured" if stop_progress is not None else "unknown")
            ),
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
        finished_snapshot = {
            **finished_entry,
            "_parsed_media": visibility_media,
            "_first_observed_at": (
                existing.get("_first_observed_at", finished_entry["finished_at"])
                if existing
                else finished_entry["finished_at"]
            ),
        }
        was_visible = (
            existing is not None and self._allows_active_snapshot(existing)
        ) or self._allows_finished_snapshot(finished_snapshot)
        self.recently_finished = finished_snapshot
        self._save_state()
        if was_visible:
            self._notify_change("ended", media.username)
        return finished_entry

    def expire_stale_sessions(self, *, now: float | None = None) -> None:
        """Remove expired viewing slots and persist the remaining active state."""
        now = self._clock() if now is None else now
        expired = [
            key
            for key, session in self.sessions.items()
            if now - session.get("updated_at", 0) > self._manual_session_stale_limit(session)
        ]
        visible_expired = any(self._allows_active_snapshot(self.sessions[key]) for key in expired)
        for key in expired:
            self.sessions.pop(key, None)
        if expired:
            self._save_state()
            if visible_expired:
                self._notify_change("expired", None)

    def get_active_sessions(
        self, is_admin: bool = True, profile_username: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """Return non-stale active streaming sessions, applying privacy masking if needed."""
        now = self._clock()
        self.expire_stale_sessions(now=now)
        active = []
        for s in list(self.sessions.values()):
            if (
                profile_username is not None
                and str(s.get("username") or "").strip().lower() != profile_username.lower()
            ):
                continue
            if not self._allows_active_snapshot(s):
                continue
            item = {name: value for name, value in s.items() if not name.startswith("_") and name != "parsed_media"}
            manual = s.get("manual_playback")
            if isinstance(manual, dict):
                item.pop("manual_playback", None)
                mode = str(manual.get("mode") or "start_only")
                status = str(manual.get("status") or ("playing" if s.get("state") == "playing" else "paused"))
                runtime_raw = manual.get("runtime_ms")
                runtime_ms = (
                    int(runtime_raw)
                    if isinstance(runtime_raw, (int, float)) and not isinstance(runtime_raw, bool) and runtime_raw > 0
                    else None
                )
                threshold_pct = float(manual.get("threshold_percent") or 90.0)
                elapsed_ms, clock_discontinuity = self._manual_elapsed_details(s, now)
                item["is_manual"] = True
                item["manual_mode"] = mode
                item["manual_status"] = status
                item["manual_reason_code"] = (
                    "clock_discontinuity_confirmation_required"
                    if clock_discontinuity and mode == "timed"
                    else manual.get("reason_code")
                )
                item["runtime_ms"] = runtime_ms
                item["runtime_source"] = manual.get("runtime_source")
                item["due_at_utc"] = manual.get("due_at_utc")
                item["threshold_percent"] = threshold_pct
                item["cowatch_intended"] = self.effective_manual_cowatch(s)
                item["elapsed_ms"] = elapsed_ms if mode == "timed" else None
                item["remaining_ms"] = (
                    max(0, runtime_ms - elapsed_ms) if mode == "timed" and runtime_ms is not None else None
                )
                if mode == "timed" and runtime_ms is not None:
                    item["progress_available"] = True
                    item["progress_estimated"] = True
                    item["progress_stale"] = bool(
                        clock_discontinuity or status in {"confirmation_required", "uncertain"}
                    )
                    item["progress_source"] = "manual_timer"
                    item["measurement_age_seconds"] = None
                    pct = min(100.0, max(0.0, (elapsed_ms / runtime_ms) * 100.0))
                    item["progress"] = round(pct, 1)
                    rem_min = int(round(max(0, runtime_ms - elapsed_ms) / 60000.0))
                    if status == "uncertain":
                        item["progress_state"] = "uncertain"
                        item["remaining_str"] = "Completion interrupted — check history"
                    elif status == "confirmation_required":
                        item["progress_state"] = "confirmation_required"
                        item["remaining_str"] = "Confirmation required"
                    elif status == "completion_due":
                        item["progress_state"] = "due"
                        item["remaining_str"] = "Completion due"
                    elif status == "superseded_by_native":
                        item["progress_state"] = "superseded"
                        item["remaining_str"] = "Superseded by player"
                    elif s.get("state") == "paused":
                        item["progress_state"] = "estimated"
                        item["remaining_str"] = f"{rem_min}m left (paused)"
                    else:
                        item["progress_state"] = "estimated"
                        item["remaining_str"] = f"{rem_min}m left"
                else:
                    item["progress_available"] = False
                    item["progress_estimated"] = False
                    item["progress_stale"] = status == "uncertain"
                    item["progress_source"] = "none"
                    item["measurement_age_seconds"] = None
                    item["progress"] = round(float(s.get("progress") or 0.0), 1)
                    if status == "uncertain":
                        item["progress_state"] = "uncertain"
                        item["remaining_str"] = "Completion interrupted — check history"
                    elif status == "legacy_stuck":
                        item["progress_state"] = "legacy_stuck"
                        item["remaining_str"] = "Legacy session — confirmation required"
                    else:
                        item["progress_state"] = "start_only"
                        item["remaining_str"] = "Start-only (manual finish)"
                if is_admin:
                    item["generation"] = s.get("_generation")
                    item["selected_trackers"] = manual.get("selected_trackers")
                    item["start_outcomes"] = manual.get("start_outcomes") or {}
                    item["destination_outcomes"] = manual.get("destination_outcomes") or {}
                    item["cowatch_partner"] = manual.get("cowatch_partner")
                    item["activity_event_id"] = manual.get("activity_event_id")
            else:
                # Estimate real-time playback progress when streaming
                pos = self.estimate_position(s, now)
                measurement = None
                if s.get("_native_plex"):
                    item["progress_available"] = pos is not None
                    if pos is None:
                        item["progress"] = 0.0
                    else:
                        measurement = self._measurement(s, now)
                if pos:
                    current_sec, dur_sec = pos
                    rem_min = int(round(max(0.0, dur_sec - current_sec) / 60.0))
                    if s.get("state") == "playing":
                        ceiling = max(99.0, measurement.progress) if measurement else 99.0
                        est_prog = min(ceiling, max(0.0, (current_sec / dur_sec) * 100.0))
                        item["progress"] = round(est_prog, 1)
                        item["remaining_str"] = f"{rem_min}m left"
                    elif s.get("state") == "paused":
                        item["remaining_str"] = f"{rem_min}m left (paused)"
                    else:
                        item["remaining_str"] = f"{rem_min}m left"

                if measurement is not None:
                    item["progress_estimated"] = item["progress"] != round(measurement.progress, 1)
                    age = measurement.age_seconds
                    item["progress_stale"] = age is None or age > PLEX_COMPLETION_OFFSET_MAX_AGE
                    item["progress_source"] = measurement.source or "none"
                    item["measurement_age_seconds"] = round(age, 1) if age is not None else None
                    if item["progress_stale"]:
                        item.pop("remaining_str", None)
                else:
                    item["progress_source"] = "none"
                    item["measurement_age_seconds"] = None

                if s.get("scrobbled"):
                    item["progress_state"] = "completed"
                elif s.get("_native_plex") and pos is None:
                    item["progress_state"] = "unknown"
                elif measurement is not None:
                    if item.get("progress_stale"):
                        item["progress_state"] = "stale"
                    elif item.get("progress_estimated"):
                        item["progress_state"] = "estimated"
                    else:
                        item["progress_state"] = "measured"
                else:
                    item["progress_state"] = "measured"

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
        return self._allows_active_media(
            session.get("parsed_media"), session.get("_first_observed_at", session.get("updated_at", 0.0))
        )

    def _allows_active_media(self, media: object, observed_at: float) -> bool:
        if self._visibility_guard is None:
            return True
        if not isinstance(media, ParsedMedia):
            return False
        try:
            return self._visibility_guard(media, observed_at)
        except Exception:
            return False

    def has_matching_viewing_for_reconciliation(self, media: ParsedMedia, server_instance: str | None = None) -> bool:
        """Find an active viewing or unsettled completion for a watched update."""
        target = projected_media_identity(media)
        target_native = identifier(media.rating_key)
        now = self._clock()

        def matches(current: ParsedMedia) -> bool:
            active = projected_media_identity(current)
            if target.kind != active.kind or conflicting_ids(target, active):
                return False
            if target.coordinates and active.coordinates and target.coordinates != active.coordinates:
                return False
            if (
                server_instance
                and current.server_type == media.server_type
                and target_native
                and identifier(current.rating_key) == target_native
                and self._source(current).reference.source.instance == server_instance
            ):
                return True
            if target.kind == "episode" and (target.coordinates is None or active.coordinates is None):
                return False
            return bool(target.ids.items() & active.ids.items())

        for session in self.sessions.values():
            current = session.get("parsed_media")
            age = now - session["updated_at"]
            grace = session.get("_plex_missing_since")
            if (
                not isinstance(current, ParsedMedia)
                or not 0 <= age <= self.stale_timeout_seconds
                or (
                    session.get("state") == "ending"
                    and (not isinstance(grace, (int, float)) or now - grace >= PLEX_DISAPPEARANCE_GRACE_SECONDS)
                )
            ):
                continue
            if matches(current) and self._allows_active_snapshot(session):
                return True

        return any(
            matches(current) and self._allows_active_media(current, now)
            for _, current in self._inflight_completions.values()
        )

    def admits_active_observation(self, media: ParsedMedia) -> bool:
        """Require a matching viewing to pass both visibility and known Plex media rules."""
        if media._live_webhook and media.event in {"media.pause", "media.resume", "media.stop", "media.scrobble"}:
            closed_key = self._recent_plex_close_key(media)
            if closed_key is not None and closed_key in self._closed_plex_policy_denials:
                return False
        session = self.sessions.get(self._resolve_session_key(media))
        if session is None or not self._matches_session(media, session):
            return True
        if self._clock() - session["updated_at"] > self.stale_timeout_seconds:
            return True
        return self._allows_active_snapshot(session) and self._plex_session_rules_allow(session, media)

    def _plex_session_rules_allow(self, session: dict[str, Any], media: ParsedMedia) -> bool:
        evidence = session.get("_plex_poll_filter_evidence")
        if evidence is not None and self._plex_media_filter is not None:
            return self._plex_media_filter(evidence)
        if session.get("_plex_poll_policy_denied"):
            return False
        if not session.get("_plex_restored") or self._plex_media_filter is None:
            return True
        previous = session["parsed_media"]
        candidate = media.model_copy(
            update={
                "duration_ms": media.duration_ms or session.get("duration_ms"),
                "library_section_title": media.library_section_title or previous.library_section_title,
                "file_path": media.file_path or previous.file_path,
            }
        )
        candidate._requires_filter_evidence = True
        return self._plex_media_filter(candidate)

    def _can_poll_plex(
        self,
        session: dict[str, Any],
        allowed_users: Sequence[str],
        now: float,
        outcomes: Counter[str] | None = None,
    ) -> bool:
        media = session.get("parsed_media")
        if (
            not isinstance(media, ParsedMedia)
            or media.server_type != "plex"
            or (allowed_users and media.username not in allowed_users)
            or now - session["updated_at"] > self.stale_timeout_seconds
        ):
            return False
        source = self._source(media)
        if not (
            identifier(media.rating_key)
            and source.reference.source.instance
            and source.reference.source.account
            and source.device_id
        ):
            if outcomes is not None and session.get("_native_plex") and self._allows_active_snapshot(session):
                outcomes["missing_identity"] += 1
            return False
        return self._allows_active_snapshot(session)

    def plex_poll_candidates(
        self, allowed_users: Sequence[str], *, outcomes: Counter[str] | None = None
    ) -> list[PlexPollCandidate]:
        """Snapshot admitted, identified slots before awaiting Plex."""
        now = self._clock()
        return [
            (session, session.copy())
            for session in self.sessions.values()
            if self._can_poll_plex(session, allowed_users, now, outcomes)
        ]

    def plex_terminal_poll_candidate(
        self, media: ParsedMedia, allowed_users: Sequence[str]
    ) -> PlexPollCandidate | None:
        """Target one exact media-server item for a terminal lookup."""
        session = self.sessions.get(self._resolve_session_key(media))
        if (
            session is None
            or session.get("scrobbled")
            or self.is_completion_in_flight(media)
            or not self._can_poll_plex(session, allowed_users, self._clock())
            or normalize_plex_rating_key(media.rating_key)
            != normalize_plex_rating_key(session["parsed_media"].rating_key)
            or not self._matches_session(media, session)
        ):
            return None
        return session, session.copy()

    def plex_poll_candidate_is_current(self, candidate: PlexPollCandidate) -> bool:
        session, snapshot = candidate
        return (
            self.sessions.get(session["key"]) is session
            and session == snapshot
            and self._allows_active_snapshot(session)
        )

    def reserve_plex_terminal(
        self,
        generation: str,
        event: str,
        *,
        media: ParsedMedia | None = None,
        deadline_epoch: float | None = None,
    ) -> Literal["reserved", "pending", "full"]:
        key = (generation, event)
        if key in self._pending_plex_terminals:
            return "pending"
        if len(self._pending_plex_terminals) >= MAX_PENDING_PLEX_TERMINALS:
            return "full"
        self._pending_plex_terminals.add(key)
        if media is not None and deadline_epoch is not None:
            self._pending_plex_terminal_records[key] = {
                "generation": generation,
                "event": event,
                "deadline_epoch": float(deadline_epoch),
                "media": self._stored_media(media),
            }
            self._save_state()
        return "reserved"

    def release_plex_terminal(self, generation: str, event: str, *, preserve_persisted: bool = False) -> None:
        key = (generation, event)
        self._pending_plex_terminals.discard(key)
        if not preserve_persisted and self._pending_plex_terminal_records.pop(key, None) is not None:
            self._save_state()

    def get_pending_plex_terminals(self) -> list[tuple[str, str, float, ParsedMedia]]:
        """Return unexpired persisted pending Plex terminal checks and prune expired entries."""
        now = self._clock()
        ready: list[tuple[str, str, float, ParsedMedia]] = []
        expired: list[tuple[str, str]] = []
        session_generations = {
            session.get("_generation")
            for session in self.sessions.values()
            if isinstance(session.get("_generation"), str) and session.get("_generation")
        }
        for key, record in list(self._pending_plex_terminal_records.items()):
            generation, event = key
            deadline_epoch = record.get("deadline_epoch")
            media_data = record.get("media")
            if (
                generation not in session_generations
                or not isinstance(deadline_epoch, (int, float))
                or float(deadline_epoch) <= now
                or not isinstance(media_data, dict)
            ):
                expired.append(key)
                continue
            media = ParsedMedia(**media_data)
            media._live_webhook = True
            media._plex_viewing_generation = generation
            ready.append((generation, event, float(deadline_epoch), media))
        if expired:
            for key in expired:
                self._pending_plex_terminals.discard(key)
                self._pending_plex_terminal_records.pop(key, None)
            self._save_state()
        return ready

    def mark_plex_poll_policy_denied(self, session: dict[str, Any]) -> None:
        """Record media-rule denial on an active Plex slot and clear any cached position."""
        if self.sessions.get(session.get("key", "")) is not session:
            return
        changed = not session.get("_plex_poll_policy_denied")
        session["_plex_poll_policy_denied"] = True
        if session.get("duration_ms") is not None or session.get("observed_offset_ms") is not None:
            self._clear_position_for_runtime(session, None)
            changed = True
        if changed:
            self._save_state()

    def apply_plex_item_measurement(
        self, session: dict[str, Any], duration_ms: int, offset_ms: int, evidence: ParsedMedia
    ) -> bool:
        """Apply a fresh Plex metadata offset/duration pair to a matching active slot."""
        if (
            self.sessions.get(session.get("key", "")) is not session
            or duration_ms <= 0
            or not 0 <= offset_ms <= duration_ms
        ):
            return False
        now = self._clock()
        session["_plex_poll_filter_evidence"] = evidence
        session.pop("_plex_poll_policy_denied", None)
        session.update(
            duration_ms=duration_ms,
            view_offset_ms=offset_ms,
            observed_offset_ms=offset_ms,
            progress=round(offset_ms / duration_ms * 100, 1),
            _progress_source="plex_poll",
            _progress_observed_at=now,
            updated_at=now,
        )
        self._save_state()
        return True

    def plex_terminal_generation_is_current(self, media: ParsedMedia, generation: str) -> bool:
        session = self.sessions.get(self._resolve_session_key(media))
        return bool(
            session
            and session.get("_generation") == generation
            and self._matches_session(media, session)
            and self._allows_active_snapshot(session)
        )

    def apply_plex_poll(
        self,
        server_id: str,
        observations: Sequence[PlexSessionObservation],
        candidates: Sequence[PlexPollCandidate],
        allow_media: Callable[[ParsedMedia], bool],
        *,
        terminal: bool = False,
        require_paused: bool = False,
        outcomes: Counter[str] | None = None,
        deferred_starts: list[tuple[PlexStartDelivery, ParsedMedia]] | None = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> int:
        """Apply only unique observations to the same admitted slots that started the poll."""
        indexed: dict[tuple[str, str, str, str], list[PlexSessionObservation]] = {}
        by_player_item: dict[tuple[str, str, str], list[PlexSessionObservation]] = {}
        normalized_observations: list[tuple[str, str, str, str, PlexSessionObservation]] = []
        for obs in observations:
            norm_account = normalize_plex_account_id(obs.account_id) or ""
            norm_player = normalize_plex_uuid(obs.player_id) or ""
            norm_rating = normalize_plex_rating_key(obs.rating_key) or ""
            norm_type = obs.media_type.strip().lower()
            key = (norm_account, norm_player, norm_rating, norm_type)
            indexed.setdefault(key, []).append(obs)
            by_player_item.setdefault((norm_player, norm_rating, norm_type), []).append(obs)
            normalized_observations.append((norm_account, norm_player, norm_rating, norm_type, obs))

        now = self._clock()
        changed = False
        matched = 0
        evaluated_candidates = 0
        reasons: Counter[str] = Counter()
        strategies: Counter[str] = Counter()
        mismatch_reasons: Counter[str] = Counter()
        norm_server_id = normalize_plex_uuid(server_id)
        for candidate in candidates:
            if not self.plex_poll_candidate_is_current(candidate):
                continue
            evaluated_candidates += 1
            session, _ = candidate
            media = session["parsed_media"]
            source = self._source(media)
            raw_server_id = source.reference.source.instance
            if normalize_plex_uuid(raw_server_id) != norm_server_id:
                reasons["server_mismatch"] += 1
                continue
            raw_account = identifier(source.reference.source.account) or ""
            raw_player = identifier(source.device_id) or ""
            raw_rating = identifier(media.rating_key) or ""
            cand_account = normalize_plex_account_id(raw_account) or ""
            cand_player = normalize_plex_uuid(raw_player) or ""
            cand_rating = normalize_plex_rating_key(raw_rating) or ""
            cand_type = media.media_type.strip().lower()

            matches = indexed.get((cand_account, cand_player, cand_rating, cand_type), [])
            match_strategy: str | None = None
            if len(matches) > 1:
                reasons["ambiguous_match"] += 1
                continue
            observation: PlexSessionObservation | None = None
            if len(matches) == 1:
                observation = matches[0]
                raw_exact = (
                    raw_server_id == server_id
                    and raw_account == observation.account_id
                    and raw_player == observation.player_id
                    and raw_rating == observation.rating_key
                    and media.media_type == observation.media_type
                )
                match_strategy = "exact_id" if raw_exact else "normalized_id"
            elif media.username.strip():
                expected_user = media.username.strip().casefold()
                alias_candidates = [
                    obs
                    for obs in by_player_item.get((cand_player, cand_rating, cand_type), [])
                    if obs.account_title
                    and obs.account_title.casefold() == expected_user
                    and (cand_account == "1" or normalize_plex_account_id(obs.account_id) == "1")
                ]
                if len(alias_candidates) > 1:
                    reasons["ambiguous_match"] += 1
                    continue
                if len(alias_candidates) == 1:
                    observation = alias_candidates[0]
                    match_strategy = "owner_account_alias"

            known_id = session.get("_plex_session_id")
            if observation is not None and (not observation.session_id or not observation.state):
                reasons["missing_session_id_or_state"] += 1
                continue
            if observation is None or (known_id and known_id != observation.session_id):
                if observation is None:
                    reasons["no_exact_match"] += 1
                    if not observations:
                        mismatch_reasons["empty_sessions_response"] += 1
                    elif any(
                        (obs_p, obs_r, obs_t) == (cand_player, cand_rating, cand_type)
                        for _, obs_p, obs_r, obs_t, _ in normalized_observations
                    ):
                        mismatch_reasons["account_id_mismatch"] += 1
                    elif any(
                        (obs_a, obs_r, obs_t) == (cand_account, cand_rating, cand_type)
                        for obs_a, _, obs_r, obs_t, _ in normalized_observations
                    ):
                        mismatch_reasons["player_id_mismatch"] += 1
                    elif any(
                        (obs_a, obs_p, obs_t) == (cand_account, cand_player, cand_type)
                        for obs_a, obs_p, _, obs_t, _ in normalized_observations
                    ):
                        mismatch_reasons["rating_key_mismatch"] += 1
                    elif any(
                        (obs_a, obs_p, obs_r) == (cand_account, cand_player, cand_rating)
                        for obs_a, obs_p, obs_r, _, _ in normalized_observations
                    ):
                        mismatch_reasons["media_type_mismatch"] += 1
                    else:
                        mismatch_reasons["multiple_field_mismatch"] += 1
                else:
                    reasons["session_id_changed"] += 1
                if known_id and not terminal:
                    self._observe_plex_disappearance(session, now)
                    changed = True
                continue
            if observation is None:
                continue
            if require_paused and (
                observation.state != "paused"
                or measured_progress(observation.offset_ms, observation.duration_ms) is None
            ):
                continue
            if match_strategy is not None:
                strategies[match_strategy] += 1
            previous_evidence: Any = session.get("_plex_poll_filter_evidence") or media
            evidence = media.model_copy(
                update={
                    "duration_ms": observation.duration_ms or session.get("duration_ms") or media.duration_ms,
                    "library_section_title": (
                        observation.library or previous_evidence.library_section_title or media.library_section_title
                    ),
                    "file_path": observation.file_path or previous_evidence.file_path or media.file_path,
                }
            )
            evidence._requires_filter_evidence = True
            session["_plex_poll_filter_evidence"] = evidence
            if not allow_media(evidence):
                reasons["policy_denied"] += 1
                if not session.get("_plex_poll_policy_denied"):
                    session["_plex_poll_policy_denied"] = True
                    changed = True
                # Rejected evidence cannot refresh progress or leave the old pair available for a later stop.
                if session.get("duration_ms") is not None or session.get("observed_offset_ms") is not None:
                    self._clear_position_for_runtime(session, None)
                    changed = True
                continue
            if session.pop("_plex_poll_policy_denied", None):
                changed = True
            if terminal and observation.offset_ms is None:
                reasons["missing_measurement"] += 1
                if observation.duration_ms and observation.duration_ms != session.get("duration_ms"):
                    self._apply_observed_runtime_without_offset(session, observation.duration_ms)
                    changed = True
                continue
            supplied_initial_runtime = observation.duration_ms is not None and not session.get("duration_ms")
            self._apply_plex_observation(session, observation, now, terminal=terminal)
            measurement = self._measurement(session, now)
            fresh = (
                measurement is not None
                and measurement.age_seconds is not None
                and measurement.age_seconds <= PLEX_COMPLETION_OFFSET_MAX_AGE
            )
            if fresh and (observation.offset_ms is not None or supplied_initial_runtime):
                reasons["measured"] += 1
            else:
                reasons["missing_measurement"] += 1
            if (
                fresh
                and measurement is not None
                and deferred_starts is not None
                and (start := self._take_plex_start(session, evidence, measurement, allow_media))
            ):
                deferred_starts.append(start)
            matched += 1
            changed = True
        if diagnostics is not None:
            diagnostics.update(
                candidate_count=evaluated_candidates,
                matched_count=matched,
                strategies=dict(strategies),
                mismatch_reasons=dict(mismatch_reasons),
            )
        if reasons:
            logger.debug("Plex poll outcomes kind=%s counts=%s", "terminal" if terminal else "periodic", dict(reasons))
            if outcomes is not None:
                outcomes.update(reasons)
        if changed:
            self._save_state()
            if matched:
                self._notify_change("updated", None)
        return matched

    def _freeze_display_position(self, session: dict[str, Any], now: float) -> None:
        position = self.estimate_position(session, now)
        if position is not None:
            current, duration = position
            session["view_offset_ms"] = int(current * 1000)
            session["progress"] = round(current / duration * 100, 1)

    def _apply_plex_observation(
        self, session: dict[str, Any], observation: PlexSessionObservation, now: float, *, terminal: bool
    ) -> None:
        if logger.isEnabledFor(logging.DEBUG):
            self._log_plex_poll(session, observation, now, terminal=terminal)
        session["_plex_session_id"] = observation.session_id
        session.pop("_plex_missing_since", None)
        if observation.duration_ms and observation.offset_ms is not None:
            session.update(
                duration_ms=observation.duration_ms,
                view_offset_ms=observation.offset_ms,
                observed_offset_ms=observation.offset_ms,
                progress=round(observation.offset_ms / observation.duration_ms * 100, 1),
                _progress_source="plex_poll",
                _progress_observed_at=now,
            )
        elif observation.duration_ms and observation.duration_ms != session.get("duration_ms"):
            self._apply_observed_runtime_without_offset(session, observation.duration_ms)
            self._freeze_display_position(session, now)
        else:
            self._freeze_display_position(session, now)
        session.update(state=observation.state, updated_at=now)

    def _log_plex_poll(
        self, session: dict[str, Any], observation: PlexSessionObservation, now: float, *, terminal: bool
    ) -> None:
        previous = self._measurement(session, now)
        observed = measured_progress(observation.offset_ms, observation.duration_ms)
        logger.debug(
            "Plex poll viewing=%s kind=%s state=%s previous_percent=%s previous_age_seconds=%s "
            "observed_percent=%s accepted_percent=%s reason=%s",
            self._viewing_reference(session) or "unknown",
            "terminal" if terminal else "periodic",
            observation.state if observation.state in {"playing", "paused", "buffering"} else "unknown",
            previous.progress if previous is not None else None,
            previous.age_seconds if previous is not None else None,
            observed,
            observed,
            "measured_progress" if observed is not None else "missing_measurement",
        )

    def _observe_plex_disappearance(self, session: dict[str, Any], now: float) -> None:
        missing_since = session.get("_plex_missing_since")
        if isinstance(missing_since, (float, int)) and now - missing_since >= PLEX_DISAPPEARANCE_GRACE_SECONDS:
            self._record_plex_close(session["parsed_media"], now, session)
            self.sessions.pop(session["key"])
        elif missing_since is None:
            self._freeze_display_position(session, now)
            session.update(state="ending", _plex_missing_since=now)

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

    def get_heartbeat_candidates(self, interval_seconds: int = 600) -> list[dict[str, Any]]:
        """Return active streaming sessions in playing state that need keep-alive heartbeats."""
        now = self._clock()
        candidates = []
        for session in list(self.sessions.values()):
            if self._heartbeat_is_due(session, now, interval_seconds):
                candidates.append(session)
        return candidates

    def _heartbeat_is_due(self, session: dict[str, Any], now: float, interval_seconds: int) -> bool:
        manual = session.get("manual_playback")
        if isinstance(manual, dict):
            if manual.get("mode") != "timed" or manual.get("status") != "playing" or manual.get("completion_claimed"):
                return False
            runtime_raw = manual.get("runtime_ms")
            if not isinstance(runtime_raw, (int, float)) or isinstance(runtime_raw, bool) or runtime_raw <= 0:
                return False
            elapsed_ms, discontinuity = self._manual_elapsed_details(session, now)
            if discontinuity:
                return False
            threshold_pct = float(manual.get("threshold_percent") or 90.0)
            if (elapsed_ms / float(runtime_raw)) * 100.0 >= threshold_pct:
                return False
        updated_at = session.get("updated_at", 0)
        return (
            session.get("state") == "playing"
            and not session.get("scrobbled")
            and now - updated_at <= self._manual_session_stale_limit(session)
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

    def record_heartbeat_for_generation(self, key: str, generation: str, progress: Optional[float] = None) -> bool:
        """Reset heartbeat timing only if the exact viewing generation is still active."""
        session = self.sessions.get(key)
        if session is None or session.get("_generation") != generation:
            return False
        session["last_heartbeat_at"] = self._clock()
        if progress is not None:
            session["progress"] = round(progress, 1)
        self._save_state()
        return True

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
            for field in (
                "generation",
                "selected_trackers",
                "cowatch_intended",
                "cowatch_partner",
                "destination_outcomes",
                "start_outcomes",
                "activity_event_id",
            ):
                entry.pop(field, None)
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
        self._completion_suppression_counts.clear()
        self._recent_completion_suppressions.clear()
        self._manual_generation_outcomes.clear()
        self._manual_telemetry_counts.clear()
        self._manual_telemetry_records.clear()
        self._recent_manual_telemetry.clear()
        self._pending_plex_terminals.clear()
        self._pending_plex_terminal_records.clear()
        self._closed_plex_viewings.clear()
        self._closed_plex_policy_denials.clear()
        self._latest_plex_receipt.clear()
        self._save_state()


@lru_cache(maxsize=1)
def _legacy_default() -> PlaybackManager:
    """Construct the compatibility default only when explicitly requested."""
    return PlaybackManager()


def __getattr__(name: str) -> Any:
    if name == "playback_mgr":
        return _legacy_default()
    raise AttributeError(name)

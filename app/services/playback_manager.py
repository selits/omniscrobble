import hashlib
import json
import logging
import time
from asyncio import Task
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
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
from app.plex_parser import ParsedMedia
from app.services.atomic_writer import atomic_write_json
from app.services.notifier import format_media_title, get_trakt_url
from app.services.playback_manual import (
    MANUAL_CLOCK_REGRESSION_TOLERANCE_SECONDS as MANUAL_CLOCK_REGRESSION_TOLERANCE_SECONDS,
)
from app.services.playback_manual import (
    MANUAL_RESTART_CATCHUP_MAX_OVERDUE_SECONDS as MANUAL_RESTART_CATCHUP_MAX_OVERDUE_SECONDS,
)
from app.services.playback_manual import (
    MAX_MANUAL_GENERATION_OUTCOMES as MAX_MANUAL_GENERATION_OUTCOMES,
)
from app.services.playback_manual import (
    MAX_MANUAL_TELEMETRY_EVENTS as MAX_MANUAL_TELEMETRY_EVENTS,
)
from app.services.playback_manual import (
    NATIVE_MEDIA_SERVERS as NATIVE_MEDIA_SERVERS,
)
from app.services.playback_manual import (
    ManualPlaybackMixin,
)
from app.services.playback_plex import (
    MAX_PENDING_PLEX_TERMINALS as MAX_PENDING_PLEX_TERMINALS,
)
from app.services.playback_plex import (
    MAX_PLEX_CLOSE_RECORDS as MAX_PLEX_CLOSE_RECORDS,
)
from app.services.playback_plex import (
    MAX_PLEX_RECEIPT_SLOTS as MAX_PLEX_RECEIPT_SLOTS,
)
from app.services.playback_plex import (
    PLEX_CLOSE_GUARD_SECONDS as PLEX_CLOSE_GUARD_SECONDS,
)
from app.services.playback_plex import (
    PLEX_COMPLETION_OFFSET_MAX_AGE as PLEX_COMPLETION_OFFSET_MAX_AGE,
)
from app.services.playback_plex import (
    PLEX_DISAPPEARANCE_GRACE_SECONDS as PLEX_DISAPPEARANCE_GRACE_SECONDS,
)
from app.services.playback_plex import (
    PLEX_ORDERED_EVENTS as PLEX_ORDERED_EVENTS,
)
from app.services.playback_plex import (
    PlexPlaybackMixin,
)
from app.services.playback_plex import (
    PlexPollCandidate as PlexPollCandidate,
)
from app.services.playback_plex import (
    PlexStartDelivery as PlexStartDelivery,
)

logger = logging.getLogger("omniscrobble.playback")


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


class PlaybackManager(PlexPlaybackMixin, ManualPlaybackMixin):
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

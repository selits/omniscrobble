"""Plex receipt ordering, closure guard, and polling mixin for PlaybackManager."""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Callable, Coroutine, Sequence
from itertools import count
from typing import TYPE_CHECKING, Any, Literal

from app.media_identity import (
    identifier,
    normalize_plex_account_id,
    normalize_plex_rating_key,
    normalize_plex_uuid,
)
from app.plex_parser import ParsedMedia, PlexSessionObservation

if TYPE_CHECKING:
    from app.services.playback_manager import PlaybackMeasurement

logger = logging.getLogger("omniscrobble.playback")

PlexPollCandidate = tuple[dict[str, Any], dict[str, Any]]
PlexStartDelivery = Callable[[ParsedMedia], Coroutine[Any, Any, None]]
PLEX_CLOSE_GUARD_SECONDS = 120.0
PLEX_COMPLETION_OFFSET_MAX_AGE = 120.0
PLEX_DISAPPEARANCE_GRACE_SECONDS = 30.0
MAX_PLEX_CLOSE_RECORDS = 256
MAX_PLEX_RECEIPT_SLOTS = 2048
MAX_PENDING_PLEX_TERMINALS = 128
PLEX_ORDERED_EVENTS = frozenset({"media.play", "media.resume", "media.pause", "media.stop", "media.scrobble"})


def _measured_progress_local(offset: object, duration: object) -> float | None:
    from app.services.playback_manager import measured_progress

    return measured_progress(offset, duration)


class PlexPlaybackMixin:
    """Plex receipt ordering, closure guard, and polling logic mixed into PlaybackManager."""

    if TYPE_CHECKING:
        _clock: Callable[[], float]
        sessions: dict[str, dict[str, Any]]
        _plex_receipts: count[int]
        _latest_plex_receipt: dict[str, int]
        _closed_plex_viewings: dict[str, float]
        _closed_plex_policy_denials: set[str]
        _pending_plex_terminals: set[tuple[str, str]]
        _pending_plex_terminal_records: dict[tuple[str, str], dict[str, Any]]
        _plex_media_filter: Callable[[ParsedMedia], bool] | None
        _save_state: Callable[[], None]
        _notify_change: Callable[[str, str | None], None]
        _is_native_plex: Callable[[ParsedMedia], bool]
        _source: Callable[[ParsedMedia], Any]
        _same_item: Callable[..., bool]
        _matches_session: Callable[[ParsedMedia, dict[str, Any] | None], bool]
        _plex_runtime_conflicts: Callable[[ParsedMedia, dict[str, Any]], bool]
        _clear_position_for_runtime: Callable[[dict[str, Any], int | None], None]
        _apply_observed_runtime_without_offset: Callable[[dict[str, Any], int], None]
        _update_measured_position: Callable[[dict[str, Any], ParsedMedia], None]
        _record_progress_observation: Callable[[dict[str, Any], ParsedMedia, float], None]
        _stored_media: Callable[[ParsedMedia], dict[str, Any]]
        _viewing_reference: Callable[[dict[str, Any]], str | None]
        _resolve_session_key: Callable[[ParsedMedia], str]
        _allows_active_snapshot: Callable[[dict[str, Any]], bool]
        admits_active_observation: Callable[[ParsedMedia], bool]
        suppress_duplicate_transition: Callable[[ParsedMedia, str], bool]
        is_completion_in_flight: Callable[[ParsedMedia], bool]
        has_completion_claim: Callable[[ParsedMedia], bool]
        mark_scrobbled: Callable[[ParsedMedia], None]
        _measurement: Callable[[dict[str, Any], float], Any]
        estimate_position: Callable[..., Any]
        stale_timeout_seconds: int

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
                or _measured_progress_local(observation.offset_ms, observation.duration_ms) is None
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
        observed = _measured_progress_local(observation.offset_ms, observation.duration_ms)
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

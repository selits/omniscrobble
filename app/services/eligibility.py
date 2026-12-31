"""Shared media and destination eligibility decisions for synchronization writes."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, TypeVar

from app.operations import MediaIdentity, OperationContext, OperationOrigin
from app.plex_parser import ParsedMedia
from app.services.operation_conversion import saved_observation_context, source_facts_from_media
from app.services.tracker_capabilities import capability_skip_reason

logger = logging.getLogger(__name__)
OBSERVATION_EXCLUDED_REASON = "Observation excluded by policy."
ObservationGuard = Callable[[ParsedMedia, str], bool]
ViewingGuard = Callable[[OperationContext], bool]
IncognitoGuard = Callable[[OperationContext | None], bool]
ReadonlyIncognitoGuard = Callable[[OperationContext | None, object | None], bool]
SavedViewingGuard = Callable[[ParsedMedia | MediaIdentity, object | None], bool]


def is_viewing_observation(event: object) -> bool:
    """Keep ratings, library acquisition, and explicit history removal independent."""
    return event not in ("media.rate", "library.new", "manual.unscrobble")


@dataclass(frozen=True)
class EligibilityDecision:
    eligible: bool
    reason: str
    code: str


class MediaSendHeld(Exception):
    """A boolean-returning client stopped before making its media write."""


_T = TypeVar("_T")
_send_check: ContextVar[Callable[[], EligibilityDecision] | None] = ContextVar("media_send_check", default=None)


def media_file_path(media: Any) -> str:
    """Find the path the current media rules can evaluate."""
    explicit = str(getattr(media, "file_path", "") or "").strip()
    if explicit:
        return explicit
    raw = getattr(media, "raw_payload", None)
    if not isinstance(raw, dict):
        return ""

    def first_record(value: object) -> dict[str, Any]:
        return value[0] if isinstance(value, list) and value and isinstance(value[0], dict) else {}

    metadata = raw.get("Metadata")
    parts = first_record(metadata.get("Media") if isinstance(metadata, dict) else None).get("Part")
    item = raw.get("Item")
    item_path = item.get("Path") if isinstance(item, dict) else None
    return str(first_record(parts).get("file") or item_path or raw.get("Path") or "").strip()


async def send_with_eligibility(check: Callable[[], EligibilityDecision], request: Awaitable[_T]) -> _T:
    """Bind the operation decision to this awaited client call and its internal retries."""
    token = _send_check.set(check)
    try:
        return await request
    finally:
        _send_check.reset(token)


def blocked_media_send() -> dict[str, Any] | None:
    """Evaluate the bound decision immediately before a provider media POST."""
    check = _send_check.get()
    if check is not None:
        decision = check()
        if not decision.eligible:
            return {
                "status": "skipped",
                "reason": decision.reason,
                "code": decision.code,
                "send_blocked": True,
            }
    return None


def require_media_send() -> None:
    blocked = blocked_media_send()
    if blocked is not None:
        raise MediaSendHeld(blocked["reason"])


class EligibilityPolicy:
    """Compose existing media filters, household rules and tracker capabilities.

    Authentication and HTTP authorization stay with their respective owners.
    Explicit destinations express intent; they do not override global pause,
    capability, or media-filter rules.
    """

    def __init__(
        self,
        *,
        media_filter: Callable[[Any], tuple[bool, str]],
        tracker_enabled: Callable[[str], bool],
        observation_guard: ObservationGuard | None = None,
        viewing_guard: ViewingGuard | None = None,
        incognito_guard: IncognitoGuard | None = None,
        readonly_incognito_guard: ReadonlyIncognitoGuard | None = None,
        saved_viewing_guard: SavedViewingGuard | None = None,
        manual_override_guard: Callable[[ParsedMedia], bool] | None = None,
        active_playback_guard: Callable[[ParsedMedia], bool] | None = None,
        realtime_playback_guard: Callable[[ParsedMedia], bool] | None = None,
        anime_progress_guard: Callable[[ParsedMedia, Mapping[str, Any]], bool] | None = None,
        collection_enabled: Callable[[], bool] | None = None,
        collection_disabled_reason: Callable[[], tuple[str, str]] | None = None,
    ):
        self._media_filter = media_filter
        self._tracker_enabled = tracker_enabled
        self._observation_guard = observation_guard
        self._viewing_guard = viewing_guard
        self._incognito_guard = incognito_guard
        self._readonly_incognito_guard = readonly_incognito_guard
        self._saved_viewing_guard = saved_viewing_guard
        self._manual_override_guard = manual_override_guard
        self._active_playback_guard = active_playback_guard
        self._realtime_playback_guard = realtime_playback_guard
        self._anime_progress_guard = anime_progress_guard
        self._collection_enabled = collection_enabled
        self._collection_disabled_reason = collection_disabled_reason

    @property
    def observation_guard_enabled(self) -> bool:
        return (
            self._observation_guard is not None
            or self._viewing_guard is not None
            or self._incognito_guard is not None
            or self._active_playback_guard is not None
        )

    def admits_observation(self, parsed: ParsedMedia | None, entrypoint: str) -> bool:
        """Admit event detail before capture. Unknown inputs fail closed with a configured guard."""
        if not self.observation_guard_enabled:
            return True
        if parsed is None:
            return False
        try:
            if self._observation_guard is not None and not self._observation_guard(parsed, entrypoint):
                return False
            return self._live_occurrence(parsed).eligible
        except Exception:
            logger.warning("Observation admission failed; input was withheld.")
            return False

    def media(self, parsed: ParsedMedia) -> EligibilityDecision:
        allowed, reason = self._media_filter(parsed)
        return EligibilityDecision(allowed, reason, "allowed" if allowed else "media_filtered")

    def saved_viewing(
        self,
        media: ParsedMedia,
        *,
        context: OperationContext | None = None,
        occurred_at: object | None = None,
        persist: bool = True,
    ) -> EligibilityDecision:
        """Evaluate saved evidence without treating a library summary as a viewing."""
        if context is not None and not is_viewing_observation(context.provenance.original_event):
            return self.media(media)
        if context is not None and context.source.service == "dashboard":
            decision = self.media(media)
            if not decision.eligible:
                return decision
            # A manual retry has intent and catalog IDs, but its queue time
            # and submitted watch timestamp do not establish a new occurrence.
            for item in context.media or (media,):
                decision = self._saved_privacy(item)
                if not decision.eligible:
                    return decision
            return decision
        if context is not None and context.source.service == "letterboxd_import":
            decision = self.media(media)
            if not decision.eligible:
                return decision
            # Imported CSV rows lack media-server duration/library/path evidence,
            # so skip filter-evidence checks while still enforcing Incognito privacy.
            effective_time = occurred_at if occurred_at is not None else context.timing.occurred_at
            for item in context.media or (media,):
                decision = self._saved_privacy(item, effective_time)
                if not decision.eligible:
                    return decision
            return decision
        candidate = media.model_copy()
        candidate._requires_filter_evidence = True
        decision = self.media(candidate)
        if not decision.eligible:
            return decision
        if context is not None:
            decision = self._occurrence(context, persist=persist, saved_at=occurred_at)
            if not decision.eligible:
                return decision
            # A confirmed session decision already proves this viewing is
            # distinct. Without one, check saved exclusions against the
            # operation's catalog media rather than a minimal queue wrapper.
            if not (context.playback and context.playback.scoped_key):
                effective_time = occurred_at if occurred_at is not None else context.timing.occurred_at
                for item in context.media or (media,):
                    decision = self._saved_privacy(item, effective_time)
                    if not decision.eligible:
                        return decision
            return decision
        decision = self._saved_privacy(media, occurred_at)
        return self._occurrence(context, persist=persist) if decision.eligible else decision

    def _saved_privacy(
        self, media: ParsedMedia | MediaIdentity, occurred_at: object | None = None
    ) -> EligibilityDecision:
        if self._saved_viewing_guard is not None:
            try:
                if not self._saved_viewing_guard(media, occurred_at):
                    return EligibilityDecision(False, OBSERVATION_EXCLUDED_REASON, "viewing_excluded")
            except Exception:
                logger.warning("Incognito saved-viewing admission failed; delivery was withheld.")
                return EligibilityDecision(False, OBSERVATION_EXCLUDED_REASON, "viewing_excluded")
        return EligibilityDecision(True, "Allowed", "eligible")

    def _occurrence(
        self,
        context: OperationContext | None,
        *,
        apply_viewing_guard: bool = True,
        persist: bool = True,
        saved_at: object | None = None,
    ) -> EligibilityDecision:
        try:
            allowed = True
            if not persist and self._readonly_incognito_guard is not None:
                allowed = self._readonly_incognito_guard(context, saved_at)
            elif self._incognito_guard is not None:
                allowed = self._incognito_guard(context)
        except Exception:
            logger.warning("Incognito admission failed; delivery was withheld.")
            allowed = False
        if not allowed:
            return EligibilityDecision(False, OBSERVATION_EXCLUDED_REASON, "viewing_excluded")
        if self._viewing_guard is None or not apply_viewing_guard:
            return EligibilityDecision(True, "Allowed", "eligible")
        playback_identity = False
        if context and context.playback:
            playback = context.playback
            source = playback.source
            playback_identity = bool(
                source.service
                and source.account
                and source.instance
                and (
                    playback.session_id
                    or (
                        playback.player_id
                        and (
                            playback.native_item_id
                            or (context.media and context.media[0].native and context.media[0].native.item_id)
                        )
                    )
                )
            )
        if (
            context is None
            or not all((context.source.service, context.source.account, context.source.instance))
            or (context.timing.occurred_at is None and not playback_identity)
        ):
            return EligibilityDecision(
                False, "Viewing source or occurrence could not be verified.", "viewing_unverified"
            )
        try:
            if self._viewing_guard(context):
                return EligibilityDecision(True, "Allowed", "eligible")
        except Exception:
            logger.warning("Viewing admission failed; delivery was withheld.")
        return EligibilityDecision(False, OBSERVATION_EXCLUDED_REASON, "viewing_excluded")

    def _live_occurrence(self, parsed: ParsedMedia) -> EligibilityDecision:
        if not is_viewing_observation(parsed.event):
            return EligibilityDecision(True, "Allowed", "eligible")
        if self._viewing_guard is None and self._incognito_guard is None and self._active_playback_guard is None:
            return EligibilityDecision(True, "Allowed", "eligible")
        origin = OperationOrigin.MANUAL if parsed._explicit_viewing else OperationOrigin.ACTIVITY
        context = saved_observation_context(parsed, source_facts_from_media(parsed), origin=origin)
        decision = self._occurrence(context, apply_viewing_guard=not parsed._explicit_viewing)
        if decision.eligible and parsed._explicit_viewing:
            manual_override_available = False
            if parsed._manual_history_action and self._manual_override_guard is not None:
                try:
                    manual_override_available = self._manual_override_guard(parsed)
                except Exception:
                    logger.warning("Incognito manual override eligibility failed; confirmation was withheld.")
            confirmed_override = manual_override_available and parsed._incognito_override_confirmed
            if not confirmed_override:
                decision = self._saved_privacy(parsed)
                if not decision.eligible and manual_override_available:
                    decision = EligibilityDecision(False, decision.reason, "manual_override_available")
        if decision.eligible and self._active_playback_guard is not None and not self._active_playback_guard(parsed):
            return EligibilityDecision(False, OBSERVATION_EXCLUDED_REASON, "viewing_excluded")
        return decision

    def live_viewing(self, parsed: ParsedMedia) -> EligibilityDecision:
        decision = self.media(parsed)
        return self._live_occurrence(parsed) if decision.eligible else decision

    def destination(self, tracker: str, capability: str, media_type: str) -> EligibilityDecision:
        key = "mal" if tracker.lower() == "myanimelist" else tracker.lower()
        if not self._tracker_enabled(key):
            return EligibilityDecision(False, "Tracker is paused in global settings.", "tracker_paused")
        reason = capability_skip_reason(key, capability, media_type)
        if reason:
            return EligibilityDecision(False, reason, "unsupported")
        if capability == "collection" and self._collection_enabled is not None and not self._collection_enabled():
            disabled_reason = "Collection sync is disabled."
            if self._collection_disabled_reason is not None:
                disabled_reason, _ = self._collection_disabled_reason()
            return EligibilityDecision(False, disabled_reason, "collection_disabled")
        return EligibilityDecision(True, "Eligible for this tracker operation.", "eligible")

    @staticmethod
    def household(parsed: ParsedMedia, cowatch_manager: Any) -> EligibilityDecision:
        eligible, reason = cowatch_manager.check_cowatch_eligibility(parsed)
        return EligibilityDecision(eligible, reason, "eligible" if eligible else "household_ineligible")

    def destinations(
        self, trackers: list[str], capability: str, media_type: str, *, explicit: bool = False
    ) -> tuple[list[str], dict[str, str]]:
        """Return allowed destinations and reason codes; explicitness never bypasses policy."""
        allowed: list[str] = []
        skipped: dict[str, str] = {}
        for tracker in trackers:
            decision = self.destination(tracker, capability, media_type)
            if decision.eligible:
                allowed.append(tracker)
            else:
                skipped[tracker] = decision.reason
        return allowed, skipped

    def execution(self, parsed: ParsedMedia, tracker: str, capability: str) -> EligibilityDecision:
        viewing = capability in ("history", "progress", "realtime_playback")
        media_decision = self.live_viewing(parsed) if viewing else self.media(parsed)
        if not media_decision.eligible:
            return media_decision
        if (
            capability == "realtime_playback"
            and self._realtime_playback_guard is not None
            and not self._realtime_playback_guard(parsed)
        ):
            return EligibilityDecision(
                False, "A newer Plex transition was already accepted.", "playback_event_superseded"
            )
        destination_guard = parsed._plex_recovered_start_destination_guard
        if capability == "realtime_playback" and destination_guard is not None and not destination_guard(tracker):
            return EligibilityDecision(
                False, "Current automation rules withhold this deferred playback start.", "automation_rule_changed"
            )
        return self.destination(tracker, capability, parsed.media_type)

    def viewing_triggered(self, parsed: ParsedMedia, tracker: str, capability: str) -> EligibilityDecision:
        """Check a viewing-triggered write even when the destination uses a non-history capability."""
        media_decision = self.live_viewing(parsed)
        if not media_decision.eligible:
            return media_decision
        return self.destination(tracker, capability, parsed.media_type)

    def viewing_write_for_rating(self, parsed: ParsedMedia, tracker: str) -> EligibilityDecision:
        """Check a rating destination whose write also records a watched-diary entry."""
        rating_decision = self.execution(parsed, tracker, "ratings")
        if not rating_decision.eligible:
            return rating_decision
        history_dest = self.destination(tracker, "history", parsed.media_type)
        if not history_dest.eligible:
            return history_dest
        diary_media = parsed.model_copy(update={"event": "media.scrobble"})
        context = saved_observation_context(
            diary_media,
            source_facts_from_media(diary_media),
            origin=OperationOrigin.MANUAL if parsed._explicit_viewing else OperationOrigin.ACTIVITY,
        )
        if self._saved_viewing_guard is not None:
            decision = self._saved_privacy(parsed)
            if not decision.eligible:
                return decision
            if context.timing.occurred_at is not None:
                decision = self._saved_privacy(parsed, context.timing.occurred_at)
                if not decision.eligible:
                    return decision
            if self._viewing_guard is not None and not parsed._explicit_viewing:
                decision = self._occurrence(context, apply_viewing_guard=True, persist=False)
                if not decision.eligible:
                    return decision
        else:
            decision = self._occurrence(context, apply_viewing_guard=not parsed._explicit_viewing, persist=False)
            if not decision.eligible:
                return decision
        if self._active_playback_guard is not None and not self._active_playback_guard(diary_media):
            return EligibilityDecision(False, OBSERVATION_EXCLUDED_REASON, "viewing_excluded")
        return EligibilityDecision(True, "Allowed", "eligible")

    async def send(self, parsed: ParsedMedia, tracker: str, capability: str, request: Awaitable[_T]) -> _T:
        return await send_with_eligibility(lambda: self.execution(parsed, tracker, capability), request)

    async def send_viewing_triggered(
        self, parsed: ParsedMedia, tracker: str, capability: str, request: Awaitable[_T]
    ) -> _T:
        return await send_with_eligibility(lambda: self.viewing_triggered(parsed, tracker, capability), request)

    async def send_viewing_rating(self, parsed: ParsedMedia, tracker: str, request: Awaitable[_T]) -> _T:
        return await send_with_eligibility(lambda: self.viewing_write_for_rating(parsed, tracker), request)

    async def send_anime_progress(
        self,
        parsed: ParsedMedia,
        tracker: str,
        resolved: Mapping[str, Any],
        request: Callable[[], Awaitable[dict[str, Any]]],
        *,
        check: Callable[[], EligibilityDecision] | None = None,
    ) -> dict[str, Any]:
        def decision() -> EligibilityDecision:
            eligibility = check() if check is not None else self.execution(parsed, tracker, "progress")
            if not eligibility.eligible or self._anime_progress_guard is None:
                return eligibility
            try:
                if self._anime_progress_guard(parsed, resolved):
                    return eligibility
            except Exception:
                logger.warning("Incognito anime progress eligibility failed; delivery was withheld.")
            return EligibilityDecision(False, "Cumulative viewing progress was withheld.", "viewing_excluded")

        initial = decision()
        if not initial.eligible:
            return {"status": "skipped", "reason": initial.reason, "send_blocked": True}
        return await send_with_eligibility(decision, request())

"""Shared media and destination eligibility decisions for synchronization writes."""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, TypeVar

from app.operations import OperationContext
from app.plex_parser import ParsedMedia
from app.services.operation_conversion import saved_observation_context, source_facts_from_media
from app.services.tracker_capabilities import capability_skip_reason

logger = logging.getLogger(__name__)
OBSERVATION_EXCLUDED_REASON = "Observation excluded by policy."
ObservationGuard = Callable[[ParsedMedia, str], bool]
ViewingGuard = Callable[[OperationContext], bool]


def is_viewing_observation(event: object) -> bool:
    """Keep explicit ratings and library acquisition on their existing paths."""
    return event not in ("media.rate", "library.new")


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
            return {"status": "skipped", "reason": decision.reason, "send_blocked": True}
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
    ):
        self._media_filter = media_filter
        self._tracker_enabled = tracker_enabled
        self._observation_guard = observation_guard
        self._viewing_guard = viewing_guard

    @property
    def observation_guard_enabled(self) -> bool:
        return self._observation_guard is not None or self._viewing_guard is not None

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

    def saved_viewing(self, media: ParsedMedia, *, context: OperationContext | None = None) -> EligibilityDecision:
        """Evaluate saved evidence without treating a library summary as a viewing."""
        if context is not None and (
            context.source.service == "dashboard" or not is_viewing_observation(context.provenance.original_event)
        ):
            return self.media(media)
        candidate = media.model_copy()
        candidate._requires_filter_evidence = True
        decision = self.media(candidate)
        if not decision.eligible:
            return decision
        return self._occurrence(context)

    def _occurrence(self, context: OperationContext | None) -> EligibilityDecision:
        if self._viewing_guard is None:
            return EligibilityDecision(True, "Allowed", "eligible")
        if (
            context is None
            or not all((context.source.service, context.source.account, context.source.instance))
            or (context.timing.occurred_at is None and not (context.playback and context.playback.scoped_key))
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
        if self._viewing_guard is None or parsed._explicit_viewing or not is_viewing_observation(parsed.event):
            return EligibilityDecision(True, "Allowed", "eligible")
        return self._occurrence(saved_observation_context(parsed, source_facts_from_media(parsed)))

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
        return self.destination(tracker, capability, parsed.media_type)

    async def send(self, parsed: ParsedMedia, tracker: str, capability: str, request: Awaitable[_T]) -> _T:
        return await send_with_eligibility(lambda: self.execution(parsed, tracker, capability), request)

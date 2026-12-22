"""Shared threshold decisions for automatic watched-history operations."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any

NATIVE_WATCH_THRESHOLD = 80.0
PLEX_SERVER_SCROBBLE_THRESHOLD = 90.0


@dataclass(frozen=True)
class CompletionDecision:
    eligible: bool
    media_type: str
    progress: float | None
    required_threshold: float
    reason: str
    progress_source: str
    progress_state: str = "measured"

    @property
    def progress_available(self) -> bool:
        """Return whether a finite numeric completion progress was established."""
        return self.progress is not None

    def native_stop_would_complete_early(self, wire_progress: float) -> bool:
        """Whether the provider's stop endpoint could write below the configured threshold."""
        return not self.eligible and wire_progress >= NATIVE_WATCH_THRESHOLD

    @property
    def uses_native_stop(self) -> bool:
        """Whether an eligible completion can be delivered as a provider stop."""
        return self.eligible and self.progress is not None and round(self.progress, 1) > NATIVE_WATCH_THRESHOLD

    def as_dict(self) -> dict[str, Any]:
        return {
            "eligible": self.eligible,
            "media_type": self.media_type,
            "progress": self.progress,
            "progress_available": self.progress_available,
            "progress_state": self.progress_state,
            "required_threshold": self.required_threshold,
            "reason": self.reason,
            "progress_source": self.progress_source,
        }


class CompletionPolicy:
    """Resolve effective settings once and evaluate verified completion progress."""

    def __init__(self, settings_manager: Any, fallback_config: Any = None):
        self.settings_manager = settings_manager
        self.fallback_config = fallback_config

    def decide(
        self,
        media_type: str,
        progress: object,
        *,
        progress_source: str = "webhook",
        manual: bool = False,
        corroborated_plex_watched: bool = False,
    ) -> CompletionDecision:
        normalized_type = "episode" if str(media_type).lower().strip() in {"episode", "show", "tv"} else "movie"
        get_threshold = getattr(self.settings_manager, "get_effective_threshold", None)
        if callable(get_threshold):
            configured = get_threshold(normalized_type)
        else:
            configured = None
        if isinstance(configured, (int, float)) and not isinstance(configured, bool) and isfinite(float(configured)):
            threshold = float(configured)
        elif self.fallback_config is not None:
            threshold = float(self.fallback_config.get_threshold(normalized_type))
        else:
            threshold = 90.0 if normalized_type == "movie" else 80.0
        value: float | None
        raw_progress: Any = progress
        try:
            value = float(raw_progress)
            if not isfinite(value):
                value = None
        except (TypeError, ValueError):
            value = None
        corroborated_eligible = bool(
            corroborated_plex_watched and value is None and threshold <= PLEX_SERVER_SCROBBLE_THRESHOLD
        )
        eligible = manual or corroborated_eligible or (value is not None and value > 0 and value >= threshold)
        reason = (
            "manual_override"
            if manual
            else (
                "plex_watched_corroborated"
                if corroborated_eligible
                else ("threshold_met" if eligible else "below_completion_threshold")
            )
        )
        progress_state = (
            "manual"
            if manual
            else ("corroborated" if corroborated_eligible else ("unknown" if value is None else "measured"))
        )
        return CompletionDecision(
            eligible=eligible,
            media_type=normalized_type,
            progress=value,
            required_threshold=threshold,
            reason=reason,
            progress_source=progress_source,
            progress_state=progress_state,
        )

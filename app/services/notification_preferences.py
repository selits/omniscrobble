"""Resolve notification settings and cooldowns before provider delivery."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, TypeVar, cast

from app.config import Config
from app.services.failure_alerts import FailureAlertMode, TrackerOverrideMode
from app.services.settings_domains import (
    FAILURE_ALERT_CATEGORIES,
    FAILURE_ALERT_MODES,
    FAILURE_TRACKER_OVERRIDES,
    FAILURE_TRACKERS,
    NOTIFICATION_CHANNELS,
)

SettingValue = TypeVar("SettingValue", str, int)
Severity = Literal["low", "normal", "high", "critical"]
FAILURE_COOLDOWN_SECONDS = 1_800
TOKEN_COOLDOWN_SECONDS = 86_400
OPERATIONAL_COOLDOWN_SECONDS = 86_400
INCIDENT_REMINDER_SECONDS = 86_400

_DEFAULT_FAILURE_CATEGORY_MODES: dict[str, FailureAlertMode] = {
    "watch_history": "terminal_only",
    "collection_quota": "first_incident",
    "collection_failure": "terminal_only",
    "realtime_playback": "off",
    "reconciliation": "terminal_only",
    "cowatch": "terminal_only",
}
_STRICTNESS_RANK: dict[str, int] = {
    "off": 0,
    "first_incident": 1,
    "terminal_only": 2,
    "all": 3,
}


@dataclass(frozen=True)
class FailureAlertPolicy:
    master_enabled: bool
    categories: dict[str, FailureAlertMode]
    transient_retry_alerts: bool
    incident_reminder_24h: bool
    incident_recovery_alerts: bool
    tracker_overrides: dict[str, TrackerOverrideMode]

    def resolve_mode(self, category: str, tracker: str) -> tuple[FailureAlertMode, str]:
        """Resolve effective failure mode and reason enforcing narrowing-only tracker overrides."""
        if not self.master_enabled:
            return "off", "Master failure alerts toggle (NOTIFY_ON_FAILURE) is disabled."
        cat_mode: FailureAlertMode = self.categories.get(category, "terminal_only")
        if cat_mode == "off":
            return "off", f"Category '{category}' failure alerts are set to Off."
        override: TrackerOverrideMode = self.tracker_overrides.get(tracker.lower().strip(), "inherit")
        if override == "inherit":
            return cat_mode, f"Inherited category policy ({cat_mode})."
        if override == "off":
            return "off", f"Tracker override for '{tracker}' is set to Off."
        if _STRICTNESS_RANK.get(override, 2) < _STRICTNESS_RANK.get(cat_mode, 2):
            return override, f"Narrowed by tracker override for '{tracker}' ({override})."
        return (
            cat_mode,
            f"Category policy ({cat_mode}) is already as narrow as or narrower than tracker override ({override}).",
        )


@dataclass(frozen=True)
class DeliveryRoute:
    destinations: frozenset[str]
    severity: Severity
    profiles: frozenset[str]

    def includes_profile(self, username: str) -> bool:
        return not self.profiles or (username or "").casefold() in self.profiles


class NotificationPreferences:
    def __init__(self, config: type[Config], get_overrides: Callable[[], Mapping[str, Any]]) -> None:
        self.config = config
        self._get_overrides = get_overrides

    def get_setting(
        self, name: str, config_attr: str, default: SettingValue, *, allow_empty_override: bool = False
    ) -> SettingValue:
        value = self._get_overrides().get(name)
        if value is not None and (allow_empty_override or str(value).strip()):
            return cast(SettingValue, value)
        return cast(SettingValue, getattr(self.config, config_attr, default))

    def is_enabled(self, name: str, config_attr: str, default: bool = True) -> bool:
        value = self._get_overrides().get(name)
        return bool(value if value is not None else getattr(self.config, config_attr, default))

    def route(self, event: str) -> DeliveryRoute:
        routes = self._get_overrides().get("notification_routes")
        route = routes.get(event) if isinstance(routes, dict) else None
        if not isinstance(route, dict):
            route = {}
        raw_destinations = route.get("destinations")
        destinations = (
            NOTIFICATION_CHANNELS.intersection(channel for channel in raw_destinations if isinstance(channel, str))
            if isinstance(raw_destinations, list)
            else NOTIFICATION_CHANNELS
        )
        raw_severity = route.get("severity")
        severity: Severity = raw_severity if raw_severity in ("low", "high", "critical") else "normal"
        raw_profiles = route.get("profiles")
        profiles = (
            frozenset(str(profile).casefold() for profile in raw_profiles)
            if isinstance(raw_profiles, list)
            else frozenset()
        )
        return DeliveryRoute(frozenset(destinations), severity, profiles)

    def failure_policy(self) -> FailureAlertPolicy:
        master_enabled = self.is_enabled("notify_on_failure", "NOTIFY_ON_FAILURE", True)
        raw = self._get_overrides().get("failure_alerts")
        raw_dict = raw if isinstance(raw, Mapping) else {}
        categories: dict[str, FailureAlertMode] = dict(_DEFAULT_FAILURE_CATEGORY_MODES)
        raw_cats = raw_dict.get("categories")
        if isinstance(raw_cats, Mapping):
            for cat in FAILURE_ALERT_CATEGORIES:
                mode = raw_cats.get(cat)
                if mode in FAILURE_ALERT_MODES:
                    categories[cat] = mode
        overrides: dict[str, TrackerOverrideMode] = {tracker: "inherit" for tracker in FAILURE_TRACKERS}
        raw_overrides = raw_dict.get("tracker_overrides")
        if isinstance(raw_overrides, Mapping):
            for tracker in FAILURE_TRACKERS:
                mode = raw_overrides.get(tracker)
                if mode in FAILURE_TRACKER_OVERRIDES:
                    overrides[tracker] = mode
        return FailureAlertPolicy(
            master_enabled=master_enabled,
            categories=categories,
            transient_retry_alerts=bool(raw_dict.get("transient_retry_alerts", False)),
            incident_reminder_24h=bool(raw_dict.get("incident_reminder_24h", False)),
            incident_recovery_alerts=bool(raw_dict.get("incident_recovery_alerts", False)),
            tracker_overrides=overrides,
        )


class NotificationCooldowns:
    """Track attempted failure alerts and successful token alerts independently."""

    def __init__(self) -> None:
        self._failure_attempts: dict[tuple[str, str, str], float] = {}
        self._token_deliveries: dict[str, float] = {}
        self._tokens_in_flight: set[str] = set()
        self._operational_deliveries: dict[str, float] = {}
        self._operational_in_flight: set[str] = set()

    def begin_failure(self, title: str, tracker: str, error: str, now: float) -> bool:
        expired = [
            key for key, timestamp in self._failure_attempts.items() if now - timestamp >= FAILURE_COOLDOWN_SECONDS
        ]
        for key in expired:
            del self._failure_attempts[key]
        key = (title, tracker.lower(), error[:40])
        if key in self._failure_attempts:
            return False
        self._failure_attempts[key] = now
        return True

    def begin_token(self, service: str, now: float) -> bool:
        key = self._token_key(service)
        last_sent = self._token_deliveries.get(key)
        if key in self._tokens_in_flight or (last_sent is not None and now - last_sent < TOKEN_COOLDOWN_SECONDS):
            return False
        self._tokens_in_flight.add(key)
        return True

    def has_recent_token(self, service: str, now: float) -> bool:
        key = self._token_key(service)
        last_sent = self._token_deliveries.get(key)
        return key in self._tokens_in_flight or (last_sent is not None and now - last_sent < TOKEN_COOLDOWN_SECONDS)

    def finish_token(self, service: str, delivered_at: float | None) -> None:
        key = self._token_key(service)
        if delivered_at is not None:
            self._token_deliveries[key] = delivered_at
        self._tokens_in_flight.remove(key)

    def begin_operational(
        self, key: str, now: float, *, cooldown_seconds: float = OPERATIONAL_COOLDOWN_SECONDS
    ) -> bool:
        normalized = key.lower().strip()
        last_sent = self._operational_deliveries.get(normalized)
        if normalized in self._operational_in_flight or (last_sent is not None and now - last_sent < cooldown_seconds):
            return False
        self._operational_in_flight.add(normalized)
        return True

    def finish_operational(self, key: str, delivered_at: float | None) -> None:
        normalized = key.lower().strip()
        if delivered_at is not None:
            self._operational_deliveries[normalized] = delivered_at
        self._operational_in_flight.discard(normalized)

    @staticmethod
    def _token_key(service: str) -> str:
        normalized = service.strip().lower().replace(" ", "_")
        return "mal" if normalized == "myanimelist" else normalized

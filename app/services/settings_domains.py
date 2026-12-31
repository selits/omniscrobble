"""Typed fields shared by runtime settings patches and legacy file loading."""

from functools import lru_cache
from typing import Any, Literal, get_type_hints

from pydantic import TypeAdapter, ValidationError
from typing_extensions import TypedDict

NOTIFICATION_CHANNELS = {"discord", "telegram", "ntfy", "pushover", "gotify", "matrix"}
NOTIFICATION_ROUTE_EVENTS = {
    "scrobble",
    "rate",
    "collection",
    "arr_add",
    "playback_start",
    "queue_recovery",
    "token_expiry",
    "digest",
    "failure",
}
FAILURE_ALERT_CATEGORIES = (
    "watch_history",
    "collection_quota",
    "collection_failure",
    "realtime_playback",
    "reconciliation",
    "cowatch",
)
FAILURE_ALERT_MODES = ("off", "first_incident", "terminal_only", "all")
FAILURE_TRACKER_OVERRIDES = ("inherit", "off", "first_incident", "terminal_only")
FAILURE_TRACKERS = ("trakt", "simkl", "anilist", "mal", "tmdb", "letterboxd")


class ReconciliationSettings(TypedDict, total=False):
    enabled: bool
    server_type: Literal["plex", "jellyfin", "emby"]
    plex_url: str
    plex_token: str
    jellyfin_url: str
    jellyfin_token: str
    jellyfin_user_id: str
    emby_url: str
    emby_token: str
    emby_user_id: str
    interval_minutes: int
    sync_on_startup: bool
    sync_ratings: bool
    direction_default: str


class ReconciliationPatch(ReconciliationSettings, total=False):
    clear_token: bool
    clear_plex_token: bool
    clear_jellyfin_token: bool
    clear_emby_token: bool


class AcquisitionSettings(TypedDict, total=False):
    sonarr_url: str
    sonarr_api_key: str
    radarr_url: str
    radarr_api_key: str
    overseerr_url: str
    overseerr_api_key: str
    overseerr_enabled: bool
    auto_add_from_watchlist: bool
    watch_lists_auto_remove_on_finish: bool
    watch_lists_auto_remove_on_arr_delete: bool
    search_on_add: bool
    watchlist_interval_seconds: int
    sonarr_quality_profile_id: int | None
    sonarr_root_folder: str | None
    radarr_quality_profile_id: int | None
    radarr_root_folder: str | None
    list_sources: list[dict[str, Any]]


class AcquisitionPatch(AcquisitionSettings, total=False):
    clear_sonarr_api_key: bool
    clear_radarr_api_key: bool
    clear_overseerr_api_key: bool


class MediaRules(TypedDict, total=False):
    scrobble_threshold: int
    movie_scrobble_threshold: int
    min_duration_seconds: int
    apply_min_duration_to_episodes: bool
    ignore_libraries: list[str]
    ignore_path_patterns: list[str]
    scrobble_mode: Literal["scrobble", "watched_only"]
    allowed_users: list[str]
    allowed_libraries: list[str]


class NotificationRoute(TypedDict, total=False):
    destinations: list[str]
    severity: Literal["low", "normal", "high", "critical"]
    profiles: list[str]


class FailureAlertSettings(TypedDict, total=False):
    categories: dict[str, Literal["off", "first_incident", "terminal_only", "all"]]
    transient_retry_alerts: bool
    incident_reminder_24h: bool
    incident_recovery_alerts: bool
    tracker_overrides: dict[str, Literal["inherit", "off", "first_incident", "terminal_only"]]


class NotificationSettings(TypedDict, total=False):
    discord_webhook_url: str
    telegram_bot_token: str
    telegram_chat_id: str
    ntfy_url: str
    ntfy_auth_token: str
    pushover_user_key: str
    pushover_api_token: str
    gotify_url: str
    gotify_token: str
    gotify_priority: int
    matrix_homeserver_url: str
    matrix_access_token: str
    matrix_room_id: str
    weekly_digest_enabled: bool
    weekly_digest_day: str
    weekly_digest_hour: int
    token_expiry_warning_hours: Literal[24, 48, 72]
    notify_on_scrobble: bool
    notify_on_rate: bool
    notify_on_collection: bool
    notify_on_failure: bool
    notify_on_queue_stalled: bool
    notify_on_token_expiry: bool
    notify_on_upcoming_drops: bool
    queue_stalled_pending_minutes: int
    queue_safety_check_time: str
    queue_safety_check_timezone: str
    notification_routes: dict[str, NotificationRoute]
    failure_alerts: FailureAlertSettings


class KeepSafeSettings(TypedDict, total=False):
    enabled: bool
    label: str
    source_type: str
    list_slug: str
    list_username: str
    mdblist_url: str
    sync_time: str
    sync_timezone: str


ALLOWED_PRIMARY_TRACKERS: frozenset[str] = frozenset({"auto", "trakt", "simkl", "anilist", "mal", "tmdb", "letterboxd"})


class PostWatchHygieneSettings(TypedDict, total=False):
    unmonitor_radarr_on_watch: bool
    unmonitor_sonarr_ended_on_watch: bool
    radarr_watched_tag: str
    sonarr_watched_tag: str


def post_watch_hygiene_fields(data: Any) -> PostWatchHygieneSettings:
    if not isinstance(data, dict):
        return {}
    out: PostWatchHygieneSettings = {}
    if isinstance(data.get("unmonitor_radarr_on_watch"), bool):
        out["unmonitor_radarr_on_watch"] = data["unmonitor_radarr_on_watch"]
    if isinstance(data.get("unmonitor_sonarr_ended_on_watch"), bool):
        out["unmonitor_sonarr_ended_on_watch"] = data["unmonitor_sonarr_ended_on_watch"]
    if "radarr_watched_tag" in data and isinstance(data["radarr_watched_tag"], str):
        out["radarr_watched_tag"] = data["radarr_watched_tag"].strip()[:64]
    if "sonarr_watched_tag" in data and isinstance(data["sonarr_watched_tag"], str):
        out["sonarr_watched_tag"] = data["sonarr_watched_tag"].strip()[:64]
    return out


BACKUP_SCHEDULE_INTERVAL_MIN_HOURS = 1
BACKUP_SCHEDULE_INTERVAL_MAX_HOURS = 168
BACKUP_RETENTION_MIN = 1
BACKUP_RETENTION_MAX = 50
MAX_EVENT_HISTORY_MIN = 10
MAX_EVENT_HISTORY_MAX = 5000
ARR_WATCHLIST_INTERVAL_MAX = 86400
CLOUD_SYNC_INTERVAL_MAX_HOURS = 168
SESSION_POLLING_INTERVAL_MIN_SECONDS = 5
SESSION_POLLING_INTERVAL_MAX_SECONDS = 300


class BackupScheduleSettings(TypedDict, total=False):
    enabled: bool
    interval_hours: int


class SessionPollingServers(TypedDict, total=False):
    plex: bool
    jellyfin: bool
    emby: bool


class SessionPollingSettings(TypedDict, total=False):
    enabled: bool
    interval_seconds: int
    servers: SessionPollingServers


class LogArchiveSettings(TypedDict, total=False):
    max_bytes: int
    backup_count: int


_BOOL = TypeAdapter(bool)
_CREDENTIAL = TypeAdapter(str, config={"coerce_numbers_to_str": True})


@lru_cache
def _field_adapters(domain: type) -> dict[str, TypeAdapter[Any]]:
    return {name: TypeAdapter(annotation) for name, annotation in get_type_hints(domain).items()}


def validate_fields(domain: type, data: object) -> dict[str, Any]:
    """Project known fields independently so an invalid value cannot hide valid siblings."""
    if not isinstance(data, dict):
        return {}
    result = {}
    for name, adapter in _field_adapters(domain).items():
        if name not in data or data[name] is None:
            continue
        try:
            result[name] = adapter.validate_python(data[name])
        except ValidationError:
            continue
    return result


def validate_toggle(value: object) -> bool | None:
    try:
        return _BOOL.validate_python(value)
    except ValidationError:
        return None


def validate_credential(value: object) -> str | None:
    try:
        return _CREDENTIAL.validate_python(value).strip()
    except ValidationError:
        return None


def toggle_settings(data: object, *, trackers: bool = False) -> dict[str, bool]:
    result: dict[str, bool] = {}
    if isinstance(data, dict):
        for name, value in data.items():
            enabled = validate_toggle(value)
            if enabled is not None:
                key = str(name).lower().strip()
                result["mal" if trackers and key == "myanimelist" else key] = enabled
    return result


def failure_alert_fields(data: object) -> FailureAlertSettings:
    if not isinstance(data, dict):
        return {}
    result: FailureAlertSettings = {}
    categories = data.get("categories")
    if isinstance(categories, dict):
        valid_categories: dict[str, Literal["off", "first_incident", "terminal_only", "all"]] = {}
        for cat, mode in categories.items():
            if cat in FAILURE_ALERT_CATEGORIES and mode in FAILURE_ALERT_MODES:
                valid_categories[cat] = mode
        if valid_categories:
            result["categories"] = valid_categories
    for flag in ("transient_retry_alerts", "incident_reminder_24h", "incident_recovery_alerts"):
        if flag in data:
            parsed = validate_toggle(data[flag])
            if parsed is not None:
                result[flag] = parsed
    overrides = data.get("tracker_overrides")
    if isinstance(overrides, dict):
        valid_overrides: dict[str, Literal["inherit", "off", "first_incident", "terminal_only"]] = {}
        for tracker, mode in overrides.items():
            key = "mal" if str(tracker).lower().strip() == "myanimelist" else str(tracker).lower().strip()
            if key in FAILURE_TRACKERS and mode in FAILURE_TRACKER_OVERRIDES:
                valid_overrides[key] = mode
        if valid_overrides:
            result["tracker_overrides"] = valid_overrides
    return result


def keep_safe_fields(data: dict[str, Any]) -> dict[str, Any]:
    return validate_fields(KeepSafeSettings, data)


def notification_fields(data: dict[str, Any]) -> dict[str, Any]:
    fields = validate_fields(
        NotificationSettings,
        {key: value for key, value in data.items() if key not in {"notification_routes", "failure_alerts"}},
    )
    routes = data.get("notification_routes")
    if isinstance(routes, dict):
        validated = {}
        for event, route in routes.items():
            if event not in NOTIFICATION_ROUTE_EVENTS or not isinstance(route, dict):
                continue
            patch = validate_fields(NotificationRoute, route)
            if any(key in route and key not in patch for key in ("destinations", "severity")):
                continue
            if "profiles" in route and "profiles" not in patch:
                patch["profiles"] = []
            validated[event] = patch
        fields["notification_routes"] = validated
    if "failure_alerts" in data:
        fa = failure_alert_fields(data.get("failure_alerts"))
        if fa:
            fields["failure_alerts"] = fa
    return fields

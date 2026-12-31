"""Environment-backed defaults and listener detection for legacy installations."""

import json
from pathlib import Path

from app.config import Config
from app.services.settings_domains import (
    ALLOWED_PRIMARY_TRACKERS,
    BACKUP_SCHEDULE_INTERVAL_MAX_HOURS,
    BACKUP_SCHEDULE_INTERVAL_MIN_HOURS,
    FAILURE_TRACKERS,
    NOTIFICATION_CHANNELS,
    NOTIFICATION_ROUTE_EVENTS,
    SESSION_POLLING_INTERVAL_MAX_SECONDS,
    SESSION_POLLING_INTERVAL_MIN_SECONDS,
    AcquisitionSettings,
    BackupScheduleSettings,
    FailureAlertSettings,
    KeepSafeSettings,
    MediaRules,
    NotificationSettings,
    PostWatchHygieneSettings,
    ReconciliationSettings,
    SessionPollingSettings,
)


def default_backup_schedule(config: type[Config]) -> BackupScheduleSettings:
    """Detect initial automated local backup schedule settings from Config."""
    try:
        raw_interval = int(getattr(config, "BACKUP_SCHEDULE_INTERVAL_HOURS", 24))
    except (TypeError, ValueError):
        raw_interval = 24
    return {
        "enabled": bool(getattr(config, "BACKUP_SCHEDULE_ENABLED", False)),
        "interval_hours": max(
            BACKUP_SCHEDULE_INTERVAL_MIN_HOURS, min(BACKUP_SCHEDULE_INTERVAL_MAX_HOURS, raw_interval)
        ),
    }


def default_session_polling(config: type[Config]) -> SessionPollingSettings:
    """Detect initial session polling fallback settings from Config."""
    try:
        raw_interval = int(getattr(config, "SESSION_POLLING_INTERVAL", 20))
    except (TypeError, ValueError):
        raw_interval = 20
    return {
        "enabled": bool(getattr(config, "SESSION_POLLING_ENABLED", False)),
        "interval_seconds": max(
            SESSION_POLLING_INTERVAL_MIN_SECONDS,
            min(SESSION_POLLING_INTERVAL_MAX_SECONDS, raw_interval),
        ),
        "servers": {
            "plex": True,
            "jellyfin": True,
            "emby": True,
        },
    }


def default_failure_alerts() -> FailureAlertSettings:
    """Return recommended incident-aware defaults for granular failure alerts."""
    return {
        "categories": {
            "watch_history": "terminal_only",
            "collection_quota": "first_incident",
            "collection_failure": "terminal_only",
            "realtime_playback": "off",
            "reconciliation": "terminal_only",
            "cowatch": "terminal_only",
        },
        "transient_retry_alerts": False,
        "incident_reminder_24h": False,
        "incident_recovery_alerts": False,
        "tracker_overrides": {tracker: "inherit" for tracker in FAILURE_TRACKERS},
    }


def default_notifications(config: type[Config]) -> NotificationSettings:
    """Detect initial default notification settings from Config."""
    return {
        "discord_webhook_url": getattr(config, "DISCORD_WEBHOOK_URL", "") or "",
        "telegram_bot_token": getattr(config, "TELEGRAM_BOT_TOKEN", "") or "",
        "telegram_chat_id": getattr(config, "TELEGRAM_CHAT_ID", "") or "",
        "ntfy_url": getattr(config, "NTFY_URL", "") or "",
        "ntfy_auth_token": getattr(config, "NTFY_AUTH_TOKEN", "") or "",
        "pushover_user_key": getattr(config, "PUSHOVER_USER_KEY", "") or "",
        "pushover_api_token": getattr(config, "PUSHOVER_API_TOKEN", "") or "",
        "gotify_url": getattr(config, "GOTIFY_URL", "") or "",
        "gotify_token": getattr(config, "GOTIFY_TOKEN", "") or "",
        "gotify_priority": int(getattr(config, "GOTIFY_PRIORITY", 5)),
        "matrix_homeserver_url": getattr(config, "MATRIX_HOMESERVER_URL", "") or "",
        "matrix_access_token": getattr(config, "MATRIX_ACCESS_TOKEN", "") or "",
        "matrix_room_id": getattr(config, "MATRIX_ROOM_ID", "") or "",
        "weekly_digest_enabled": bool(getattr(config, "WEEKLY_DIGEST_ENABLED", False)),
        "weekly_digest_day": getattr(config, "WEEKLY_DIGEST_DAY", "sunday") or "sunday",
        "weekly_digest_hour": int(getattr(config, "WEEKLY_DIGEST_HOUR", 20)),
        "token_expiry_warning_hours": 24,
        "notify_on_scrobble": bool(getattr(config, "NOTIFY_ON_SCROBBLE", True)),
        "notify_on_rate": bool(getattr(config, "NOTIFY_ON_RATE", True)),
        "notify_on_collection": bool(getattr(config, "NOTIFY_ON_COLLECTION", True)),
        "notify_on_failure": bool(getattr(config, "NOTIFY_ON_FAILURE", True)),
        "notify_on_queue_stalled": bool(getattr(config, "NOTIFY_ON_QUEUE_STALLED", True)),
        "notify_on_token_expiry": bool(getattr(config, "NOTIFY_ON_TOKEN_EXPIRY", True)),
        "notify_on_upcoming_drops": bool(getattr(config, "NOTIFY_ON_UPCOMING_DROPS", False)),
        "queue_stalled_pending_minutes": max(1, int(getattr(config, "QUEUE_STALLED_PENDING_MINUTES", 120))),
        "queue_safety_check_time": str(getattr(config, "QUEUE_SAFETY_CHECK_TIME", "") or ""),
        "queue_safety_check_timezone": str(getattr(config, "QUEUE_SAFETY_CHECK_TIMEZONE", "UTC") or "UTC"),
        "notification_routes": {
            event: {"destinations": sorted(NOTIFICATION_CHANNELS), "severity": "normal", "profiles": []}
            for event in NOTIFICATION_ROUTE_EVENTS
        },
        "failure_alerts": default_failure_alerts(),
    }


def default_keep_safe(config: type[Config]) -> KeepSafeSettings:
    """Detect initial Keep-Safe Plex label sync settings from Config."""
    return {
        "enabled": bool(getattr(config, "KEEP_SAFE_ENABLED", False)),
        "label": str(getattr(config, "KEEP_SAFE_LABEL", "keep") or "keep").strip() or "keep",
        "source_type": str(getattr(config, "KEEP_SAFE_SOURCE_TYPE", "") or "").strip().lower(),
        "list_slug": str(getattr(config, "KEEP_SAFE_LIST_SLUG", "") or "").strip(),
        "list_username": str(getattr(config, "KEEP_SAFE_LIST_USERNAME", "") or "").strip(),
        "mdblist_url": str(getattr(config, "KEEP_SAFE_MDBLIST_URL", "") or "").strip(),
        "sync_time": str(getattr(config, "KEEP_SAFE_SYNC_TIME", "02:45") or "02:45").strip() or "02:45",
        "sync_timezone": str(getattr(config, "KEEP_SAFE_SYNC_TIMEZONE", "UTC") or "UTC").strip() or "UTC",
    }


def default_primary_tracker(config: type[Config]) -> str:
    """Detect initial preferred primary tracker from Config (defaults to 'auto')."""
    raw = str(getattr(config, "PRIMARY_TRACKER", "auto") or "auto").strip().lower()
    return raw if raw in ALLOWED_PRIMARY_TRACKERS else "auto"


def default_post_watch_hygiene(config: type[Config]) -> PostWatchHygieneSettings:
    """Detect initial opt-in post-watch *Arr hygiene settings from Config."""
    return {
        "unmonitor_radarr_on_watch": bool(getattr(config, "POST_WATCH_UNMONITOR_RADARR", False)),
        "unmonitor_sonarr_ended_on_watch": bool(getattr(config, "POST_WATCH_UNMONITOR_SONARR_ENDED", False)),
        "radarr_watched_tag": str(getattr(config, "POST_WATCH_RADARR_TAG", "") or "").strip()[:64],
        "sonarr_watched_tag": str(getattr(config, "POST_WATCH_SONARR_TAG", "") or "").strip()[:64],
    }


def default_credentials(config: type[Config]) -> dict[str, dict[str, str]]:
    """Detect initial default API credentials from Config."""
    return {
        "simkl": {
            "client_id": getattr(config, "SIMKL_CLIENT_ID", "") or "",
            "client_secret": getattr(config, "SIMKL_CLIENT_SECRET", "") or "",
        },
        "anilist": {
            "client_id": getattr(config, "ANILIST_CLIENT_ID", "") or "",
            "client_secret": getattr(config, "ANILIST_CLIENT_SECRET", "") or "",
        },
        "mal": {
            "client_id": getattr(config, "MAL_CLIENT_ID", "") or "",
            "client_secret": getattr(config, "MAL_CLIENT_SECRET", "") or "",
        },
        "trakt": {
            "client_id": getattr(config, "TRAKT_CLIENT_ID", "") or "",
            "client_secret": getattr(config, "TRAKT_CLIENT_SECRET", "") or "",
        },
        "tmdb": {
            "api_key": getattr(config, "TMDB_API_KEY", "") or "",
            "access_token": getattr(config, "TMDB_READ_ACCESS_TOKEN", "") or getattr(config, "TMDB_ACCESS_TOKEN", ""),
            "session_id": getattr(config, "TMDB_SESSION_ID", "") or "",
        },
        "letterboxd": {
            "username": getattr(config, "LETTERBOXD_USERNAME", "") or "",
        },
    }


def default_arr(config: type[Config]) -> AcquisitionSettings:
    """Detect initial default *Arr acquisition settings from Config."""
    return {
        "sonarr_url": getattr(config, "SONARR_URL", "") or "",
        "sonarr_api_key": getattr(config, "SONARR_API_KEY", "") or "",
        "radarr_url": getattr(config, "RADARR_URL", "") or "",
        "radarr_api_key": getattr(config, "RADARR_API_KEY", "") or "",
        "auto_add_from_watchlist": bool(getattr(config, "AUTO_ADD_FROM_WATCHLIST", False)),
        "watch_lists_auto_remove_on_finish": bool(getattr(config, "WATCH_LISTS_AUTO_REMOVE_ON_FINISH", False)),
        "watch_lists_auto_remove_on_arr_delete": bool(getattr(config, "WATCH_LISTS_AUTO_REMOVE_ON_ARR_DELETE", False)),
        "search_on_add": bool(getattr(config, "SEARCH_ON_ADD", True)),
        "sonarr_quality_profile_id": getattr(config, "SONARR_QUALITY_PROFILE_ID", None),
        "sonarr_root_folder": getattr(config, "SONARR_ROOT_FOLDER", None),
        "radarr_quality_profile_id": getattr(config, "RADARR_QUALITY_PROFILE_ID", None),
        "radarr_root_folder": getattr(config, "RADARR_ROOT_FOLDER", None),
        "overseerr_url": getattr(config, "OVERSEERR_URL", "") or "",
        "overseerr_api_key": getattr(config, "OVERSEERR_API_KEY", "") or "",
        "overseerr_enabled": bool(getattr(config, "OVERSEERR_ENABLED", False)),
    }


def default_rules(config: type[Config]) -> MediaRules:
    """Detect initial default scrobble rules and filters configuration from Config."""
    excluded_libs = list(getattr(config, "EXCLUDED_LIBRARIES", []) or [])
    return {
        "scrobble_threshold": int(
            getattr(config, "EPISODE_SCROBBLE_THRESHOLD", getattr(config, "SCROBBLE_THRESHOLD", 80))
        ),
        "movie_scrobble_threshold": int(getattr(config, "MOVIE_SCROBBLE_THRESHOLD", 90)),
        "min_duration_seconds": int(getattr(config, "MIN_DURATION_SECONDS", 300)),
        "apply_min_duration_to_episodes": bool(getattr(config, "APPLY_MIN_DURATION_TO_EPISODES", False)),
        "ignore_libraries": excluded_libs,
        "ignore_path_patterns": list(getattr(config, "IGNORED_PATH_PATTERNS", []) or []),
    }


def default_reconciliation(config: type[Config]) -> ReconciliationSettings:
    """Detect initial default reconciliation settings from Config."""
    plex_url = getattr(config, "PLEX_URL", "")
    plex_token = getattr(config, "PLEX_TOKEN", "")
    jellyfin_url = getattr(config, "JELLYFIN_URL", "")
    jellyfin_token = getattr(config, "JELLYFIN_TOKEN", "")
    jellyfin_user_id = getattr(config, "JELLYFIN_USER_ID", "")
    emby_url = getattr(config, "EMBY_URL", "")
    emby_token = getattr(config, "EMBY_TOKEN", "")
    emby_user_id = getattr(config, "EMBY_USER_ID", "")
    interval = getattr(config, "REVERSE_SYNC_INTERVAL", 0)
    sync_startup = getattr(config, "REVERSE_SYNC_ON_STARTUP", False)
    sync_ratings = getattr(config, "REVERSE_SYNC_RATINGS", True)
    enabled = bool((plex_url and plex_token) or (jellyfin_url and jellyfin_token) or (emby_url and emby_token))
    return {
        "enabled": enabled,
        "server_type": "plex",
        "plex_url": plex_url,
        "plex_token": plex_token,
        "jellyfin_url": jellyfin_url,
        "jellyfin_token": jellyfin_token,
        "jellyfin_user_id": jellyfin_user_id,
        "emby_url": emby_url,
        "emby_token": emby_token,
        "emby_user_id": emby_user_id,
        "interval_minutes": interval,
        "sync_on_startup": sync_startup,
        "sync_ratings": sync_ratings,
        "direction_default": "all",
    }


def default_servers(config: type[Config], data_dir: Path) -> dict[str, bool]:
    """Detect initial default enablement for media servers.

    All media servers default to False (disabled) out-of-the-box.
    On upgrade or first run:
    - If explicitly configured in environment variables (PLEX_ENABLED, JELLYFIN_ENABLED, EMBY_ENABLED),
      respect the environment setting.
    - Otherwise, detect whether the server was previously active:
      * Plex: enabled if PLEX_URL / PLEX_TOKEN / PLEX_ALLOWED_USERS are set,
        or if trakt_tokens.json exists (upgraded legacy install),
        or if historical Plex events exist in data/events.json,
        or if prior database / co-watch configuration exists.
      * Jellyfin: enabled only if JELLYFIN_ENABLED is set or historical Jellyfin events exist.
      * Emby: enabled only if EMBY_ENABLED is set or historical Emby events exist.
    """
    defaults = {
        "plex": False,
        "jellyfin": False,
        "emby": False,
        "tautulli": False,
    }

    # 1. Explicit env configuration overrides
    env_plex = getattr(config, "PLEX_ENABLED", None)
    if env_plex is not None:
        defaults["plex"] = bool(env_plex)

    env_jellyfin = getattr(config, "JELLYFIN_ENABLED", None)
    if env_jellyfin is not None:
        defaults["jellyfin"] = bool(env_jellyfin)

    env_emby = getattr(config, "EMBY_ENABLED", None)
    if env_emby is not None:
        defaults["emby"] = bool(env_emby)

    env_tautulli = getattr(config, "TAUTULLI_ENABLED", None)
    if env_tautulli is not None:
        defaults["tautulli"] = bool(env_tautulli)

    # 2. Upgrade detection: inspect data directory and tokens for existing deployment
    base_dir = getattr(config, "BASE_DIR", Path("."))
    tokens_file = getattr(config, "TRAKT_TOKENS_FILE", base_dir / "trakt_tokens.json")
    has_plex_env = bool(
        getattr(config, "PLEX_ALLOWED_USERS", [])
        or getattr(config, "PLEX_URL", "")
        or getattr(config, "PLEX_TOKEN", "")
    )
    is_existing_upgrade = (
        has_plex_env
        or tokens_file.exists()
        or (base_dir / "trakt_tokens.json").exists()
        or (data_dir / "trakt_tokens.json").exists()
        or (data_dir / "events.json").exists()
        or (data_dir / "queue.db").exists()
        or (data_dir / "cowatch_shows.json").exists()
    )

    if is_existing_upgrade:
        if env_plex is None:
            defaults["plex"] = True

        # Check if Jellyfin or Emby had historical events
        events_file = data_dir / "events.json"
        if events_file.exists():
            try:
                with open(events_file, "r", encoding="utf-8") as f:
                    events = json.load(f)
                    if isinstance(events, list):
                        for ev in events:
                            if not isinstance(ev, dict):
                                continue
                            srv = str(ev.get("server", "")).lower()
                            if srv == "jellyfin" and env_jellyfin is None:
                                defaults["jellyfin"] = True
                            elif srv == "emby" and env_emby is None:
                                defaults["emby"] = True
            except (OSError, ValueError):
                pass

    return defaults

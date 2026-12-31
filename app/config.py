"""Resolved environment settings with deliberate dotenv loading at entrypoints."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
_VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def resolve_log_level(raw: str | None) -> tuple[str, int]:
    """Validate a log level name, defaulting to ('INFO', logging.INFO)."""
    candidate = (raw or "").strip().upper()
    if candidate in _VALID_LOG_LEVELS:
        return candidate, int(getattr(logging, candidate))
    return "INFO", logging.INFO


def resolve_timezone_name(raw: str | None) -> str:
    """Validate an IANA timezone name, defaulting to 'UTC'."""
    candidate = (raw or "").strip()
    if candidate:
        try:
            ZoneInfo(candidate)
            return candidate
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return "UTC"


def parse_daily_time(raw: str | None) -> tuple[int, int] | None:
    """Parse an HH:MM 24-hour time string, returning None if empty or invalid."""
    candidate = (raw or "").strip()
    if not candidate:
        return None
    parts = candidate.split(":")
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    hour, minute = int(parts[0]), int(parts[1])
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def normalize_root_path(raw: str | None) -> str:
    """Normalize a reverse-proxy subpath prefix (e.g. 'subpath/' -> '/subpath', '/' -> '')."""
    value = (raw or "").strip().rstrip("/")
    if not value:
        return ""
    if not value.startswith("/"):
        value = f"/{value}"
    return value


class Config:
    """Process-environment defaults; importing this module never opens .env."""

    _dotenv_initialized: bool = False
    BASE_DIR: Path = BASE_DIR
    BACKUP_RETENTION_COUNT: int
    BACKUP_SCHEDULE_ENABLED: bool
    BACKUP_SCHEDULE_INTERVAL_HOURS: int
    SESSION_POLLING_ENABLED: bool
    SESSION_POLLING_INTERVAL: int
    LOG_ARCHIVE_MAX_TOTAL_BYTES: int
    LOG_ARCHIVE_MAX_FILE_BYTES: int
    LOG_ARCHIVE_MAX_BYTES: int
    LOG_ARCHIVE_BACKUP_COUNT: int
    TRAKT_CLIENT_ID: str
    TRAKT_CLIENT_SECRET: str
    TRAKT_API_URL: str
    _tokens_env: Optional[str]
    TRAKT_TOKENS_FILE: Path
    _queue_env: Optional[str]
    QUEUE_DB_FILE: Path
    QUEUE_RETRY_INTERVAL: int
    QUEUE_STALLED_PENDING_MINUTES: int
    QUEUE_SAFETY_CHECK_TIME: str
    QUEUE_SAFETY_CHECK_TIMEZONE: str
    KEEP_SAFE_ENABLED: bool
    KEEP_SAFE_LABEL: str
    KEEP_SAFE_SOURCE_TYPE: str
    KEEP_SAFE_LIST_SLUG: str
    KEEP_SAFE_LIST_USERNAME: str
    PRIMARY_TRACKER: str
    POST_WATCH_UNMONITOR_RADARR: bool
    POST_WATCH_UNMONITOR_SONARR_ENDED: bool
    POST_WATCH_RADARR_TAG: str
    POST_WATCH_SONARR_TAG: str
    KEEP_SAFE_MDBLIST_URL: str
    KEEP_SAFE_SYNC_TIME: str
    KEEP_SAFE_SYNC_TIMEZONE: str
    LOG_LEVEL: str
    WEBHOOK_SECRET: str
    ALLOW_OPEN_ADMIN: bool
    ALLOW_QUERY_ADMIN_TOKEN: bool
    PLEX_ALLOWED_USERS: list[str]
    _settings_env: Optional[str]
    SETTINGS_FILE: Path
    _plex_env: Optional[str]
    PLEX_ENABLED: Optional[bool]
    _jellyfin_env: Optional[str]
    JELLYFIN_ENABLED: Optional[bool]
    _emby_env: Optional[str]
    _tautulli_env: Optional[str]
    EMBY_ENABLED: Optional[bool]
    TAUTULLI_ENABLED: Optional[bool]
    TRAKT_ENABLED: bool
    SERVER_HOST: str
    SERVER_PORT: int
    ROOT_PATH: str
    FORWARDED_ALLOW_IPS: str
    DEBUG: bool
    SCROBBLE_MODE: str
    SCROBBLE_THRESHOLD: float
    EPISODE_SCROBBLE_THRESHOLD: float
    MOVIE_SCROBBLE_THRESHOLD: float
    MAX_EVENT_HISTORY: int
    DISCORD_WEBHOOK_URL: str
    TELEGRAM_BOT_TOKEN: str
    TELEGRAM_CHAT_ID: str
    NTFY_URL: str
    NTFY_AUTH_TOKEN: str
    NTFY_PRIORITY: str
    PUSHOVER_USER_KEY: str
    PUSHOVER_API_TOKEN: str
    PUSHOVER_PRIORITY: int
    GOTIFY_URL: str
    GOTIFY_TOKEN: str
    GOTIFY_PRIORITY: int
    MATRIX_HOMESERVER_URL: str
    MATRIX_ACCESS_TOKEN: str
    MATRIX_ROOM_ID: str
    WEEKLY_DIGEST_ENABLED: bool
    WEEKLY_DIGEST_DAY: str
    WEEKLY_DIGEST_HOUR: int
    NOTIFY_ON_SCROBBLE: bool
    NOTIFY_ON_RATE: bool
    NOTIFY_ON_COLLECTION: bool
    NOTIFY_ON_FAILURE: bool
    NOTIFY_ON_QUEUE_STALLED: bool
    NOTIFY_ON_TOKEN_EXPIRY: bool
    NOTIFY_ON_UPCOMING_DROPS: bool
    SYNC_COLLECTION: bool
    _allowed_libs_env: Optional[str]
    ALLOWED_LIBRARIES: list[str]
    _excluded_libs_env: Optional[str]
    EXCLUDED_LIBRARIES: list[str]
    MIN_DURATION_SECONDS: int
    APPLY_MIN_DURATION_TO_EPISODES: bool
    _ignored_paths_env: Optional[str]
    IGNORED_PATH_PATTERNS: list[str]
    PROMETHEUS_METRICS_ENABLED: bool
    CO_WATCH_USER: str
    _cowatch_shows_env: Optional[str]
    CO_WATCH_SHOWS: list[str]
    _cowatch_players_env: Optional[str]
    CO_WATCH_PLAYERS: list[str]
    CO_WATCH_MOVIES: bool
    _cowatch_shows_file_env: Optional[str]
    CO_WATCH_DATA_FILE: Path
    _cowatch_devices_file_env: Optional[str]
    CO_WATCH_DEVICES_DATA_FILE: Path
    _household_rules_file_env: Optional[str]
    HOUSEHOLD_RULES_DATA_FILE: Path
    SONARR_URL: str
    SONARR_API_KEY: str
    RADARR_URL: str
    RADARR_API_KEY: str
    AUTO_ADD_FROM_WATCHLIST: bool
    WATCH_LISTS_AUTO_REMOVE_ON_FINISH: bool
    WATCH_LISTS_AUTO_REMOVE_ON_ARR_DELETE: bool
    SEARCH_ON_ADD: bool
    ARR_WATCHLIST_INTERVAL: int
    SONARR_QUALITY_PROFILE_ID: Optional[int]
    SONARR_ROOT_FOLDER: Optional[str]
    RADARR_QUALITY_PROFILE_ID: Optional[int]
    RADARR_ROOT_FOLDER: Optional[str]
    ARR_NOTIFY_ON_ADD: bool
    OVERSEERR_URL: str
    OVERSEERR_API_KEY: str
    OVERSEERR_ENABLED: bool
    PLEX_URL: str
    PLEX_TOKEN: str
    JELLYFIN_URL: str
    JELLYFIN_TOKEN: str
    JELLYFIN_USER_ID: str
    EMBY_URL: str
    EMBY_TOKEN: str
    EMBY_USER_ID: str
    REVERSE_SYNC_INTERVAL: int
    REVERSE_SYNC_ON_STARTUP: bool
    REVERSE_SYNC_RATINGS: bool
    BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS: int
    SIMKL_CLIENT_ID: str
    SIMKL_CLIENT_SECRET: str
    SIMKL_API_URL: str
    SIMKL_ENABLED: bool
    _simkl_tokens_env: Optional[str]
    SIMKL_TOKENS_FILE: Path
    ANIME_AUTO_DETECT: bool
    _anime_cache_env: Optional[str]
    ANIME_CACHE_FILE: Path
    ANILIST_CLIENT_ID: str
    ANILIST_CLIENT_SECRET: str
    ANILIST_ENABLED: bool
    _anilist_tokens_env: Optional[str]
    ANILIST_TOKENS_FILE: Path
    MAL_CLIENT_ID: str
    MAL_CLIENT_SECRET: str
    MAL_ENABLED: bool
    _mal_tokens_env: Optional[str]
    MAL_TOKENS_FILE: Path
    TMDB_API_KEY: str
    TMDB_READ_ACCESS_TOKEN: str
    TMDB_SESSION_ID: str
    TMDB_ACCOUNT_ID: str
    TMDB_ENABLED: bool
    LETTERBOXD_USERNAME: str
    LETTERBOXD_ENABLED: bool
    _letterboxd_diary_env: Optional[str]
    LETTERBOXD_DIARY_FILE: Path
    LETTERBOXD_DATA_FILE: Path
    SSL_CERTFILE: str
    SSL_KEYFILE: str
    EXTERNAL_URL: str
    CONFIG_ENCRYPTION_KEY: str
    COOKIE_SAMESITE: str
    MULTI_SERVER_MIRRORING: bool

    @classmethod
    def normalize_log_archive_settings(cls, max_bytes: int, backup_count: int) -> dict[str, int]:
        """Clamp log archive settings and keep their estimated total under 128 MiB."""
        size = max(1_048_576, min(cls.LOG_ARCHIVE_MAX_FILE_BYTES, int(max_bytes)))
        count = max(1, min(50, int(backup_count)))
        allowed_count = max(1, min(50, cls.LOG_ARCHIVE_MAX_TOTAL_BYTES // size - 1))
        return {"max_bytes": size, "backup_count": min(count, allowed_count)}

    @classmethod
    def get_threshold(cls, media_type: str) -> float:
        """Return the scrobble threshold percentage for the given media type."""
        mt = str(media_type).lower()
        if mt == "movie":
            return cls.MOVIE_SCROBBLE_THRESHOLD
        if mt == "episode":
            return cls.EPISODE_SCROBBLE_THRESHOLD
        return cls.SCROBBLE_THRESHOLD

    @classmethod
    def _read_environment(cls) -> None:
        cls.BACKUP_RETENTION_COUNT = max(1, min(50, int(os.getenv("BACKUP_RETENTION_COUNT", "5"))))
        cls.BACKUP_SCHEDULE_ENABLED = os.getenv("BACKUP_SCHEDULE_ENABLED", "false").lower() in ("true", "1", "yes")
        raw_backup_interval = os.getenv("BACKUP_SCHEDULE_INTERVAL_HOURS", "24").strip()
        try:
            cls.BACKUP_SCHEDULE_INTERVAL_HOURS = max(1, min(168, int(raw_backup_interval)))
        except ValueError:
            cls.BACKUP_SCHEDULE_INTERVAL_HOURS = 24
        cls.SESSION_POLLING_ENABLED = os.getenv("SESSION_POLLING_ENABLED", "false").lower() in ("true", "1", "yes")
        raw_session_polling_interval = os.getenv("SESSION_POLLING_INTERVAL", "20").strip()
        try:
            cls.SESSION_POLLING_INTERVAL = max(5, min(300, int(raw_session_polling_interval)))
        except ValueError:
            cls.SESSION_POLLING_INTERVAL = 20
        cls.LOG_ARCHIVE_MAX_TOTAL_BYTES = 128 * 1024 * 1024
        cls.LOG_ARCHIVE_MAX_FILE_BYTES = 64 * 1024 * 1024
        cls.LOG_ARCHIVE_MAX_BYTES = max(1_048_576, min(67_108_864, int(os.getenv("LOG_ARCHIVE_MAX_BYTES", "10485760"))))
        cls.LOG_ARCHIVE_BACKUP_COUNT = max(1, min(50, int(os.getenv("LOG_ARCHIVE_BACKUP_COUNT", "5"))))
        cls.TRAKT_CLIENT_ID = os.getenv("TRAKT_CLIENT_ID", "")
        cls.TRAKT_CLIENT_SECRET = os.getenv("TRAKT_CLIENT_SECRET", "")
        cls.TRAKT_API_URL = os.getenv("TRAKT_API_URL", "https://api.trakt.tv").rstrip("/")
        cls._tokens_env = os.getenv("TRAKT_TOKENS_FILE", "trakt_tokens.json")
        cls.TRAKT_TOKENS_FILE = (
            Path(cls._tokens_env) if Path(cls._tokens_env).is_absolute() else (cls.BASE_DIR / cls._tokens_env)
        )
        cls._queue_env = os.getenv("QUEUE_DB_FILE", "data/queue.db")
        cls.QUEUE_DB_FILE = (
            Path(cls._queue_env) if Path(cls._queue_env).is_absolute() else (cls.BASE_DIR / cls._queue_env)
        )
        cls.QUEUE_RETRY_INTERVAL = int(os.getenv("QUEUE_RETRY_INTERVAL", "300"))
        raw_stalled_pending = os.getenv("QUEUE_STALLED_PENDING_MINUTES", "120").strip()
        try:
            cls.QUEUE_STALLED_PENDING_MINUTES = max(1, int(raw_stalled_pending))
        except ValueError:
            cls.QUEUE_STALLED_PENDING_MINUTES = 120
        parsed_safety_time = parse_daily_time(os.getenv("QUEUE_SAFETY_CHECK_TIME", ""))
        cls.QUEUE_SAFETY_CHECK_TIME = (
            f"{parsed_safety_time[0]:02d}:{parsed_safety_time[1]:02d}" if parsed_safety_time is not None else ""
        )
        cls.QUEUE_SAFETY_CHECK_TIMEZONE = resolve_timezone_name(os.getenv("QUEUE_SAFETY_CHECK_TIMEZONE", "UTC"))
        cls.KEEP_SAFE_ENABLED = os.getenv("KEEP_SAFE_ENABLED", "false").lower() in ("true", "1", "yes")
        cls.KEEP_SAFE_LABEL = os.getenv("KEEP_SAFE_LABEL", "keep").strip() or "keep"
        raw_primary = os.getenv("PRIMARY_TRACKER", "auto").strip().lower()
        cls.PRIMARY_TRACKER = (
            raw_primary if raw_primary in {"auto", "trakt", "simkl", "anilist", "mal", "tmdb", "letterboxd"} else "auto"
        )
        cls.POST_WATCH_UNMONITOR_RADARR = os.getenv("POST_WATCH_UNMONITOR_RADARR", "false").lower() in (
            "true",
            "1",
            "yes",
        )
        cls.POST_WATCH_UNMONITOR_SONARR_ENDED = os.getenv("POST_WATCH_UNMONITOR_SONARR_ENDED", "false").lower() in (
            "true",
            "1",
            "yes",
        )
        cls.POST_WATCH_RADARR_TAG = os.getenv("POST_WATCH_RADARR_TAG", "").strip()[:64]
        cls.POST_WATCH_SONARR_TAG = os.getenv("POST_WATCH_SONARR_TAG", "").strip()[:64]
        keep_safe_src = os.getenv("KEEP_SAFE_SOURCE_TYPE", "").strip().lower()
        cls.KEEP_SAFE_SOURCE_TYPE = (
            keep_safe_src
            if keep_safe_src in {"trakt_list", "trakt_watchlist", "simkl_watchlist", "mdblist_url"}
            else ""
        )
        cls.KEEP_SAFE_LIST_SLUG = os.getenv("KEEP_SAFE_LIST_SLUG", "").strip()
        cls.KEEP_SAFE_LIST_USERNAME = os.getenv("KEEP_SAFE_LIST_USERNAME", "").strip()
        cls.KEEP_SAFE_MDBLIST_URL = os.getenv("KEEP_SAFE_MDBLIST_URL", "").strip()
        parsed_keep_time = parse_daily_time(os.getenv("KEEP_SAFE_SYNC_TIME", "02:45"))
        cls.KEEP_SAFE_SYNC_TIME = (
            f"{parsed_keep_time[0]:02d}:{parsed_keep_time[1]:02d}" if parsed_keep_time is not None else "02:45"
        )
        cls.KEEP_SAFE_SYNC_TIMEZONE = resolve_timezone_name(os.getenv("KEEP_SAFE_SYNC_TIMEZONE", "UTC"))
        cls.LOG_LEVEL, _ = resolve_log_level(os.getenv("LOG_LEVEL", "INFO"))
        cls.WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
        cls.ALLOW_OPEN_ADMIN = os.getenv("ALLOW_OPEN_ADMIN", "false").lower() in ("true", "1", "yes")
        cls.ALLOW_QUERY_ADMIN_TOKEN = False
        cls.PLEX_ALLOWED_USERS = [u.strip() for u in os.getenv("PLEX_ALLOWED_USERS", "").split(",") if u.strip()]
        cls._settings_env = os.getenv("SETTINGS_FILE", "data/settings.json")
        cls.SETTINGS_FILE = (
            Path(cls._settings_env) if Path(cls._settings_env).is_absolute() else (cls.BASE_DIR / cls._settings_env)
        )
        cls._plex_env = os.getenv("PLEX_ENABLED")
        cls.PLEX_ENABLED = cls._plex_env.lower() in ("true", "1", "yes") if cls._plex_env is not None else None
        cls._jellyfin_env = os.getenv("JELLYFIN_ENABLED")
        cls.JELLYFIN_ENABLED = (
            cls._jellyfin_env.lower() in ("true", "1", "yes") if cls._jellyfin_env is not None else None
        )
        cls._emby_env = os.getenv("EMBY_ENABLED")
        cls.EMBY_ENABLED = cls._emby_env.lower() in ("true", "1", "yes") if cls._emby_env is not None else None
        cls._tautulli_env = os.getenv("TAUTULLI_ENABLED")
        cls.TAUTULLI_ENABLED = (
            cls._tautulli_env.lower() in ("true", "1", "yes") if cls._tautulli_env is not None else None
        )
        cls.TRAKT_ENABLED = os.getenv("TRAKT_ENABLED", "true").lower() in ("true", "1", "yes")
        cls.SERVER_HOST = os.getenv("SERVER_HOST", "0.0.0.0")
        cls.SERVER_PORT = int(os.getenv("SERVER_PORT", "8080"))
        cls.ROOT_PATH = normalize_root_path(os.getenv("ROOT_PATH", ""))
        cls.FORWARDED_ALLOW_IPS = os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1,::1").strip()
        cls.DEBUG = os.getenv("DEBUG", "false").lower() in ("true", "1", "yes")
        cls.SCROBBLE_MODE = os.getenv("SCROBBLE_MODE", "scrobble").lower()
        cls.SCROBBLE_THRESHOLD = float(os.getenv("SCROBBLE_THRESHOLD", "80.0"))
        cls.EPISODE_SCROBBLE_THRESHOLD = float(
            os.getenv("EPISODE_SCROBBLE_THRESHOLD", os.getenv("SCROBBLE_THRESHOLD", "80.0"))
        )
        cls.MOVIE_SCROBBLE_THRESHOLD = float(
            os.getenv("MOVIE_SCROBBLE_THRESHOLD", os.getenv("SCROBBLE_THRESHOLD", "90.0"))
        )
        cls.MAX_EVENT_HISTORY = int(os.getenv("MAX_EVENT_HISTORY", "100"))
        cls.DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
        cls.TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        cls.TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        cls.NTFY_URL = os.getenv("NTFY_URL", "").strip()
        cls.NTFY_AUTH_TOKEN = os.getenv("NTFY_AUTH_TOKEN", "").strip()
        cls.NTFY_PRIORITY = os.getenv("NTFY_PRIORITY", "default").strip()
        cls.PUSHOVER_USER_KEY = os.getenv("PUSHOVER_USER_KEY", "").strip()
        cls.PUSHOVER_API_TOKEN = os.getenv("PUSHOVER_API_TOKEN", "").strip()
        cls.PUSHOVER_PRIORITY = int(os.getenv("PUSHOVER_PRIORITY", "0"))
        cls.GOTIFY_URL = os.getenv("GOTIFY_URL", "").strip().rstrip("/")
        cls.GOTIFY_TOKEN = os.getenv("GOTIFY_TOKEN", "").strip()
        cls.GOTIFY_PRIORITY = int(os.getenv("GOTIFY_PRIORITY", "5"))
        cls.MATRIX_HOMESERVER_URL = os.getenv("MATRIX_HOMESERVER_URL", "").strip().rstrip("/")
        cls.MATRIX_ACCESS_TOKEN = os.getenv("MATRIX_ACCESS_TOKEN", "").strip()
        cls.MATRIX_ROOM_ID = os.getenv("MATRIX_ROOM_ID", "").strip()
        cls.WEEKLY_DIGEST_ENABLED = os.getenv("WEEKLY_DIGEST_ENABLED", "false").lower() in ("true", "1", "yes")
        cls.WEEKLY_DIGEST_DAY = os.getenv("WEEKLY_DIGEST_DAY", "sunday").strip().lower()
        cls.WEEKLY_DIGEST_HOUR = int(os.getenv("WEEKLY_DIGEST_HOUR", "20"))
        cls.NOTIFY_ON_SCROBBLE = os.getenv("NOTIFY_ON_SCROBBLE", "true").lower() in ("true", "1", "yes")
        cls.NOTIFY_ON_RATE = os.getenv("NOTIFY_ON_RATE", "true").lower() in ("true", "1", "yes")
        cls.NOTIFY_ON_COLLECTION = os.getenv("NOTIFY_ON_COLLECTION", "true").lower() in ("true", "1", "yes")
        cls.NOTIFY_ON_FAILURE = os.getenv("NOTIFY_ON_FAILURE", "true").lower() in ("true", "1", "yes")
        cls.NOTIFY_ON_QUEUE_STALLED = os.getenv("NOTIFY_ON_QUEUE_STALLED", "true").lower() in ("true", "1", "yes")
        cls.NOTIFY_ON_TOKEN_EXPIRY = os.getenv("NOTIFY_ON_TOKEN_EXPIRY", "true").lower() in ("true", "1", "yes")
        cls.NOTIFY_ON_UPCOMING_DROPS = os.getenv("NOTIFY_ON_UPCOMING_DROPS", "false").lower() in ("true", "1", "yes")
        cls.SYNC_COLLECTION = os.getenv("SYNC_COLLECTION", "true").lower() in ("true", "1", "yes")
        cls._allowed_libs_env = os.getenv("ALLOWED_LIBRARIES", "")
        cls.ALLOWED_LIBRARIES = [s.strip() for s in cls._allowed_libs_env.split(",") if s.strip()]
        cls._excluded_libs_env = os.getenv("EXCLUDED_LIBRARIES", "")
        cls.EXCLUDED_LIBRARIES = [s.strip() for s in cls._excluded_libs_env.split(",") if s.strip()]
        cls.MIN_DURATION_SECONDS = int(os.getenv("MIN_DURATION_SECONDS", "300"))
        cls.APPLY_MIN_DURATION_TO_EPISODES = os.getenv("APPLY_MIN_DURATION_TO_EPISODES", "false").lower() in (
            "true",
            "1",
            "yes",
        )
        cls._ignored_paths_env = os.getenv("IGNORED_PATH_PATTERNS", "")
        cls.IGNORED_PATH_PATTERNS = [s.strip() for s in cls._ignored_paths_env.split(",") if s.strip()]
        cls.PROMETHEUS_METRICS_ENABLED = os.getenv("PROMETHEUS_METRICS_ENABLED", "true").lower() in ("true", "1", "yes")
        cls.CO_WATCH_USER = os.getenv("CO_WATCH_USER", "").strip()
        cls._cowatch_shows_env = os.getenv("CO_WATCH_SHOWS", "")
        cls.CO_WATCH_SHOWS = [s.strip() for s in cls._cowatch_shows_env.split(",") if s.strip()]
        cls._cowatch_players_env = os.getenv("CO_WATCH_PLAYERS", "")
        cls.CO_WATCH_PLAYERS = [p.strip() for p in cls._cowatch_players_env.split(",") if p.strip()]
        cls.CO_WATCH_MOVIES = os.getenv("CO_WATCH_MOVIES", "false").lower() in ("true", "1", "yes")
        cls._cowatch_shows_file_env = os.getenv("CO_WATCH_DATA_FILE", "data/cowatch_shows.json")
        cls.CO_WATCH_DATA_FILE = (
            Path(cls._cowatch_shows_file_env)
            if Path(cls._cowatch_shows_file_env).is_absolute()
            else (cls.BASE_DIR / cls._cowatch_shows_file_env)
        )
        cls._cowatch_devices_file_env = os.getenv("CO_WATCH_DEVICES_DATA_FILE", "data/cowatch_devices.json")
        cls.CO_WATCH_DEVICES_DATA_FILE = (
            Path(cls._cowatch_devices_file_env)
            if Path(cls._cowatch_devices_file_env).is_absolute()
            else (cls.BASE_DIR / cls._cowatch_devices_file_env)
        )
        cls._household_rules_file_env = os.getenv("HOUSEHOLD_RULES_DATA_FILE", "data/household_rules.json")
        cls.HOUSEHOLD_RULES_DATA_FILE = (
            Path(cls._household_rules_file_env)
            if Path(cls._household_rules_file_env).is_absolute()
            else (cls.BASE_DIR / cls._household_rules_file_env)
        )
        cls.SONARR_URL = os.getenv("SONARR_URL", "").strip().rstrip("/")
        cls.SONARR_API_KEY = os.getenv("SONARR_API_KEY", "").strip()
        cls.RADARR_URL = os.getenv("RADARR_URL", "").strip().rstrip("/")
        cls.RADARR_API_KEY = os.getenv("RADARR_API_KEY", "").strip()
        cls.AUTO_ADD_FROM_WATCHLIST = os.getenv("AUTO_ADD_FROM_WATCHLIST", "false").lower() in ("true", "1", "yes")
        cls.WATCH_LISTS_AUTO_REMOVE_ON_FINISH = os.getenv("WATCH_LISTS_AUTO_REMOVE_ON_FINISH", "false").lower() in (
            "true",
            "1",
            "yes",
        )
        cls.WATCH_LISTS_AUTO_REMOVE_ON_ARR_DELETE = os.getenv(
            "WATCH_LISTS_AUTO_REMOVE_ON_ARR_DELETE", "false"
        ).lower() in ("true", "1", "yes")
        cls.SEARCH_ON_ADD = os.getenv("SEARCH_ON_ADD", "true").lower() in ("true", "1", "yes")
        cls.ARR_WATCHLIST_INTERVAL = int(os.getenv("ARR_WATCHLIST_INTERVAL", "0"))
        cls.SONARR_QUALITY_PROFILE_ID = (
            int(os.getenv("SONARR_QUALITY_PROFILE_ID", "").strip())
            if os.getenv("SONARR_QUALITY_PROFILE_ID", "").strip()
            else None
        )
        cls.SONARR_ROOT_FOLDER = os.getenv("SONARR_ROOT_FOLDER", "").strip() or None
        cls.RADARR_QUALITY_PROFILE_ID = (
            int(os.getenv("RADARR_QUALITY_PROFILE_ID", "").strip())
            if os.getenv("RADARR_QUALITY_PROFILE_ID", "").strip()
            else None
        )
        cls.RADARR_ROOT_FOLDER = os.getenv("RADARR_ROOT_FOLDER", "").strip() or None
        cls.ARR_NOTIFY_ON_ADD = os.getenv("ARR_NOTIFY_ON_ADD", "true").lower() in ("true", "1", "yes")
        cls.OVERSEERR_URL = os.getenv("OVERSEERR_URL", os.getenv("JELLYSEERR_URL", "")).strip().rstrip("/")
        cls.OVERSEERR_API_KEY = os.getenv("OVERSEERR_API_KEY", os.getenv("JELLYSEERR_API_KEY", "")).strip()
        cls.OVERSEERR_ENABLED = os.getenv("OVERSEERR_ENABLED", os.getenv("JELLYSEERR_ENABLED", "false")).lower() in (
            "true",
            "1",
            "yes",
        )
        cls.PLEX_URL = os.getenv("PLEX_URL", "").strip().rstrip("/")
        cls.PLEX_TOKEN = os.getenv("PLEX_TOKEN", "").strip()
        cls.JELLYFIN_URL = os.getenv("JELLYFIN_URL", "").strip().rstrip("/")
        cls.JELLYFIN_TOKEN = os.getenv("JELLYFIN_TOKEN", "").strip()
        cls.JELLYFIN_USER_ID = os.getenv("JELLYFIN_USER_ID", "").strip()
        cls.EMBY_URL = os.getenv("EMBY_URL", "").strip().rstrip("/")
        cls.EMBY_TOKEN = os.getenv("EMBY_TOKEN", "").strip()
        cls.EMBY_USER_ID = os.getenv("EMBY_USER_ID", "").strip()
        cls.REVERSE_SYNC_INTERVAL = int(os.getenv("REVERSE_SYNC_INTERVAL", "0"))
        cls.REVERSE_SYNC_ON_STARTUP = os.getenv("REVERSE_SYNC_ON_STARTUP", "false").lower() in ("true", "1", "yes")
        cls.REVERSE_SYNC_RATINGS = os.getenv("REVERSE_SYNC_RATINGS", "true").lower() in ("true", "1", "yes")
        cls.BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS = int(os.getenv("BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS", "24"))
        cls.SIMKL_CLIENT_ID = os.getenv("SIMKL_CLIENT_ID", "").strip()
        cls.SIMKL_CLIENT_SECRET = os.getenv("SIMKL_CLIENT_SECRET", "").strip()
        cls.SIMKL_API_URL = os.getenv("SIMKL_API_URL", "https://api.simkl.com").rstrip("/")
        cls.SIMKL_ENABLED = os.getenv("SIMKL_ENABLED", "true" if os.getenv("SIMKL_CLIENT_ID") else "false").lower() in (
            "true",
            "1",
            "yes",
        )
        cls._simkl_tokens_env = os.getenv("SIMKL_TOKENS_FILE", "data/simkl_tokens.json")
        cls.SIMKL_TOKENS_FILE = (
            Path(cls._simkl_tokens_env)
            if Path(cls._simkl_tokens_env).is_absolute()
            else (cls.BASE_DIR / cls._simkl_tokens_env)
        )
        cls.ANIME_AUTO_DETECT = os.getenv("ANIME_AUTO_DETECT", "true").lower() in ("true", "1", "yes")
        cls._anime_cache_env = os.getenv("ANIME_CACHE_FILE", "data/anime_cache.json")
        cls.ANIME_CACHE_FILE = (
            Path(cls._anime_cache_env)
            if Path(cls._anime_cache_env).is_absolute()
            else (cls.BASE_DIR / cls._anime_cache_env)
        )
        cls.ANILIST_CLIENT_ID = os.getenv("ANILIST_CLIENT_ID", "").strip()
        cls.ANILIST_CLIENT_SECRET = os.getenv("ANILIST_CLIENT_SECRET", "").strip()
        cls.ANILIST_ENABLED = os.getenv("ANILIST_ENABLED", "true").lower() in ("true", "1", "yes")
        cls._anilist_tokens_env = os.getenv("ANILIST_TOKENS_FILE", "data/anilist_tokens.json")
        cls.ANILIST_TOKENS_FILE = (
            Path(cls._anilist_tokens_env)
            if Path(cls._anilist_tokens_env).is_absolute()
            else (cls.BASE_DIR / cls._anilist_tokens_env)
        )
        cls.MAL_CLIENT_ID = os.getenv("MAL_CLIENT_ID", "").strip()
        cls.MAL_CLIENT_SECRET = os.getenv("MAL_CLIENT_SECRET", "").strip()
        cls.MAL_ENABLED = os.getenv("MAL_ENABLED", "true").lower() in ("true", "1", "yes")
        cls._mal_tokens_env = os.getenv("MAL_TOKENS_FILE", "data/mal_tokens.json")
        cls.MAL_TOKENS_FILE = (
            Path(cls._mal_tokens_env)
            if Path(cls._mal_tokens_env).is_absolute()
            else (cls.BASE_DIR / cls._mal_tokens_env)
        )
        cls.TMDB_API_KEY = os.getenv("TMDB_API_KEY", "").strip()
        cls.TMDB_READ_ACCESS_TOKEN = os.getenv("TMDB_READ_ACCESS_TOKEN", "").strip()
        cls.TMDB_SESSION_ID = os.getenv("TMDB_SESSION_ID", "").strip()
        cls.TMDB_ACCOUNT_ID = os.getenv("TMDB_ACCOUNT_ID", "").strip()
        cls.TMDB_ENABLED = os.getenv("TMDB_ENABLED", "true").lower() in ("true", "1", "yes")
        cls.LETTERBOXD_USERNAME = os.getenv("LETTERBOXD_USERNAME", "").strip()
        cls.LETTERBOXD_ENABLED = os.getenv("LETTERBOXD_ENABLED", "true").lower() in ("true", "1", "yes")
        cls._letterboxd_diary_env = os.getenv("LETTERBOXD_DIARY_FILE", "data/letterboxd_diary.json")
        cls.LETTERBOXD_DIARY_FILE = (
            Path(cls._letterboxd_diary_env)
            if Path(cls._letterboxd_diary_env).is_absolute()
            else (cls.BASE_DIR / cls._letterboxd_diary_env)
        )
        cls.LETTERBOXD_DATA_FILE = cls.LETTERBOXD_DIARY_FILE
        cls.SSL_CERTFILE = os.getenv("SSL_CERTFILE", "").strip()
        cls.SSL_KEYFILE = os.getenv("SSL_KEYFILE", "").strip()
        cls.EXTERNAL_URL = os.getenv("EXTERNAL_URL", "").strip()
        cls.CONFIG_ENCRYPTION_KEY = os.getenv("CONFIG_ENCRYPTION_KEY", "").strip()
        cls.COOKIE_SAMESITE = os.getenv("COOKIE_SAMESITE", "lax").strip().lower()
        cls.MULTI_SERVER_MIRRORING = os.getenv("MULTI_SERVER_MIRRORING", "false").lower() in ("true", "1", "yes")

    @classmethod
    def load_environment(cls, path: Path | None = None) -> type[Config]:
        """Load a chosen dotenv file explicitly and refresh resolved defaults.

        Existing environment values keep python-dotenv's normal precedence. A
        missing/disabled file leaves already resolved or injected values intact.
        """
        if load_dotenv(path if path is not None else cls.BASE_DIR / ".env"):
            cls._read_environment()
        cls._dotenv_initialized = True
        return cls

    @classmethod
    def ensure_environment(cls) -> type[Config]:
        """Initialize deliberate legacy access once without resetting live values."""
        if not cls._dotenv_initialized:
            cls.load_environment()
        return cls


# Reading process environment values is pure; filesystem loading is explicit.
Config._read_environment()

"""Read-only operational health and configuration diagnostics over owned services."""

from __future__ import annotations

import asyncio
import logging
import platform
import re
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, cast
from urllib.parse import quote, quote_plus, urlparse

from app.plex_parser import ParsedMedia
from app.services.incognito_store import INCOGNITO_SCHEMA_VERSION
from app.services.log_manager import is_sensitive_key, sanitize_credentials
from app.services.operation_conversion import from_queue_record
from app.services.queue_manager import ELIGIBILITY_MEDIA_KEY, QUEUE_SCHEMA_VERSION
from app.services.url_resolver import ExternalUrlResolver
from app.services.user_manager import (
    PRIMARY_PROFILE_KEY,
    is_valid_named_profile,
    named_profile_key,
    parse_token_filename,
)

if TYPE_CHECKING:
    from app.clients.sonarr_client import SonarrClient
    from app.config import Config
    from app.dependencies import TrackerClients
    from app.services.automation_rules import AutomationRulesManager
    from app.services.compatibility_manager import CompatibilityManager
    from app.services.dashboard_auth_manager import DashboardAuthManager
    from app.services.incognito_manager import IncognitoManager
    from app.services.log_manager import LogManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.notifier import Notifier
    from app.services.queue_manager import QueueManager
    from app.services.settings_manager import SettingsManager
    from app.services.token_health_monitor import TokenHealthMonitor
    from app.services.user_manager import UserClientManager
    from app.services.watch_list_manager import WatchListManager
    from app.services.webhook_debugger import WebhookDebugger


_BUNDLE_URL_RE = re.compile(r"(?:https?|wss?|rtsp|smb)://[^\s\"'<>)\]]+", flags=re.IGNORECASE)
_BUNDLE_QUERY_PARAM_RE = re.compile(
    r"([?&](?:token|api_key|apikey|secret|key|x-plex-token|user|username|password|passwd)=)[^&\s\"'<>]+",
    flags=re.IGNORECASE,
)
_BUNDLE_IPV4_RE = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?!\d)")
_BUNDLE_IPV6_RE = re.compile(
    r"(?:"
    r"\[(?:"
    r"(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}"
    r"|(?:[0-9a-f]{1,4}:){1,7}:"
    r"|:(?::[0-9a-f]{1,4}){1,7}"
    r"|(?:[0-9a-f]{1,4}:){1,6}:[0-9a-f]{1,4}"
    r"|(?:[0-9a-f]{1,4}:){1,5}(?::[0-9a-f]{1,4}){1,2}"
    r"|(?:[0-9a-f]{1,4}:){1,4}(?::[0-9a-f]{1,4}){1,3}"
    r"|(?:[0-9a-f]{1,4}:){1,3}(?::[0-9a-f]{1,4}){1,4}"
    r"|(?:[0-9a-f]{1,4}:){1,2}(?::[0-9a-f]{1,4}){1,5}"
    r"|[0-9a-f]{1,4}:(?::[0-9a-f]{1,4}){1,6}"
    r"|::ffff:(?:\d{1,3}\.){3}\d{1,3}"
    r"|::"
    r")(?:%[A-Za-z0-9._-]+)?\](?::\d{1,5})?"
    r"|(?<![0-9a-fA-F])(?:"
    r"(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}"
    r"|(?:[0-9a-f]{1,4}:){1,7}:"
    r"|:(?::[0-9a-f]{1,4}){1,7}"
    r"|(?:[0-9a-f]{1,4}:){1,6}:[0-9a-f]{1,4}"
    r"|(?:[0-9a-f]{1,4}:){1,5}(?::[0-9a-f]{1,4}){1,2}"
    r"|(?:[0-9a-f]{1,4}:){1,4}(?::[0-9a-f]{1,4}){1,3}"
    r"|(?:[0-9a-f]{1,4}:){1,3}(?::[0-9a-f]{1,4}){1,4}"
    r"|(?:[0-9a-f]{1,4}:){1,2}(?::[0-9a-f]{1,4}){1,5}"
    r"|[0-9a-f]{1,4}:(?::[0-9a-f]{1,4}){1,6}"
    r"|::ffff:(?:\d{1,3}\.){3}\d{1,3}"
    r")(?:%[A-Za-z0-9._-]+)?(?![0-9a-fA-F:]))",
    flags=re.IGNORECASE,
)
_PUBLIC_WEBHOOK_HOSTS = frozenset({"discord.com", "discordapp.com", "hooks.slack.com", "api.telegram.org"})
_BUNDLE_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_QUEUE_NON_VIEWING_EVENTS = frozenset({"sync_ratings", "sync_collection", "sync_watchlist"})
_CREDENTIAL_SCALAR_KEYS = frozenset(
    {"client_id", "session_id", "user_key", "user_id", "account_id", "chat_id", "room_id", "api_key"}
)


@dataclass(kw_only=True)
class RecoveryDiagnostics:
    """Shape local health using explicit app state, without HTTP or active probes."""

    config: type[Config]
    settings_mgr: SettingsManager
    queue_mgr: QueueManager
    incognito_mgr: IncognitoManager
    trackers: TrackerClients
    user_mgr: UserClientManager
    multi_tracker: MultiTrackerManager
    notifier: Notifier
    compatibility_mgr: CompatibilityManager
    watch_list_mgr: WatchListManager
    automation_rules_mgr: AutomationRulesManager
    dashboard_auth_mgr: DashboardAuthManager
    webhook_debugger: WebhookDebugger
    token_health_mgr: TokenHealthMonitor
    sonarr: SonarrClient
    logger: logging.Logger
    now: Callable[[tzinfo | None], datetime]
    get_cached_trakt_profile: Callable[[], Awaitable[dict[str, Any] | None]]
    get_uptime_str: Callable[[], str]
    scrobble_stats: dict[str, int]
    APP_VERSION: str
    environment: Mapping[str, str]
    worker_tasks: Mapping[str, asyncio.Task[Any]]
    activity_events: Callable[[], list[dict[str, Any]]] | None = None
    visible_activity: Callable[[Iterable[dict[str, Any]]], list[dict[str, Any]]] | None = None
    worker_states: Mapping[str, Mapping[str, Any]] | None = None
    dispatch_state: Mapping[str, Any] | None = None
    plex_poll_status: Mapping[str, Any] | None = None
    get_completion_suppressions: Callable[[], dict[str, Any]] | None = None
    get_manual_playback_diagnostics: Callable[[Callable[[float], bool] | None], dict[str, Any]] | None = None
    log_mgr: LogManager | None = None
    metrics_registry: Any = None
    monotonic: Callable[[], float] = time.monotonic

    async def health_check(self) -> dict[str, Any]:
        profile = await self.get_cached_trakt_profile()
        token_info = self.trackers.trakt.get_token_info()
        return {
            "status": "healthy",
            "app_name": "Omniscrobble",
            "version": self.APP_VERSION,
            "authenticated": self.trackers.trakt.is_authenticated(),
            "trakt_user": profile.get("username") if profile else None,
            "servers_supported": ["plex", "jellyfin", "emby"],
            "scrobble_thresholds": {
                "episode": self.config.EPISODE_SCROBBLE_THRESHOLD,
                "movie": self.config.MOVIE_SCROBBLE_THRESHOLD,
            },
            "allowed_users": (
                self.settings_mgr.get_allowed_users()
                if hasattr(self.settings_mgr, "get_allowed_users")
                else self.config.PLEX_ALLOWED_USERS
            )
            or "all",
            "allowed_libraries": (
                self.settings_mgr.get_allowed_libraries()
                if hasattr(self.settings_mgr, "get_allowed_libraries")
                else self.config.ALLOWED_LIBRARIES
            )
            or "all",
            "excluded_libraries": self.config.EXCLUDED_LIBRARIES or "none",
            "sync_collection": self.settings_mgr.is_sync_collection_enabled(),
            "scrobble_mode": (
                self.settings_mgr.get_scrobble_mode()
                if hasattr(self.settings_mgr, "get_scrobble_mode")
                else self.config.SCROBBLE_MODE
            ),
            "webhook_secret_enabled": bool(self.config.WEBHOOK_SECRET),
            "sonarr": {
                "configured": self.sonarr.is_configured,
            },
            "radarr": {
                "endpoint": "/radarr",
            },
            "uptime": self.get_uptime_str(),
            "token_health": token_info,
            "stats": self.scrobble_stats,
            "queue": self.queue_mgr.get_health_summary(
                stale_pending_minutes=max(
                    1,
                    int(
                        (
                            self.settings_mgr.get_notifications(mask=False).get("queue_stalled_pending_minutes")
                            if hasattr(self.settings_mgr, "get_notifications")
                            else None
                        )
                        or getattr(self.config, "QUEUE_STALLED_PENDING_MINUTES", 120)
                    ),
                ),
                item_allowed=self.queue_item_allowed,
            ),
            "notifications": self.notifier.get_status(),
        }

    async def token_health(self) -> dict[str, Any]:
        """Retrieve detailed expiration and health status across all configured tracker and partner tokens."""
        return await self.token_health_mgr.run_check_cycle(
            trakt_client=self.trackers.trakt,
            simkl_client=self.trackers.simkl,
            mal_client=self.trackers.mal,
            user_mgr=self.user_mgr,
        )

    def configuration_diagnostics(self, active_trackers: list[str]) -> dict[str, Any]:
        """Validate effective local settings and report safe source metadata."""
        all_settings = self.settings_mgr.get_all_settings(mask_token=False)
        rules = all_settings.get("rules", {})
        arr = all_settings.get("arr", {})
        notifications = all_settings.get("notifications", {})
        trackers = all_settings.get("trackers", {})
        persisted: dict[str, Any] = {}
        try:
            persisted = self.settings_mgr.crypto.read_secure_json(self.settings_mgr.settings_file) or {}
        except Exception:
            self.logger.debug("Unable to inspect settings source metadata")

        def source(
            section: str,
            key: str,
            env_key: Optional[str | tuple[str, ...]] = None,
            default: str = "application default",
        ) -> str:
            if key in (persisted.get(section) or {}):
                return "runtime settings"
            env_keys = (env_key,) if isinstance(env_key, str) else (env_key or ())
            if any(self.environment.get(name) is not None for name in env_keys):
                return "environment"
            return default

        effective_settings = []
        env_key: str | tuple[str, ...]
        for name, key, env_key, value in (
            ("Plex listener", "plex", "PLEX_ENABLED", self.settings_mgr.is_server_enabled("plex")),
            ("Jellyfin listener", "jellyfin", "JELLYFIN_ENABLED", self.settings_mgr.is_server_enabled("jellyfin")),
            ("Emby listener", "emby", "EMBY_ENABLED", self.settings_mgr.is_server_enabled("emby")),
        ):
            effective_settings.append(
                {
                    "name": name,
                    "value": bool(value),
                    "source": source("servers", key, env_key, "upgrade detection or clean-install default"),
                }
            )
        for name, key, env_key, value in (
            (
                "Episode scrobble threshold",
                "scrobble_threshold",
                ("EPISODE_SCROBBLE_THRESHOLD", "SCROBBLE_THRESHOLD"),
                rules.get("scrobble_threshold"),
            ),
            (
                "Movie scrobble threshold",
                "movie_scrobble_threshold",
                "MOVIE_SCROBBLE_THRESHOLD",
                rules.get("movie_scrobble_threshold"),
            ),
            (
                "Minimum playback duration",
                "min_duration_seconds",
                "MIN_DURATION_SECONDS",
                rules.get("min_duration_seconds"),
            ),
        ):
            effective_settings.append({"name": name, "value": value, "source": source("rules", key, env_key)})
        effective_settings.append(
            {
                "name": "Scrobble mode",
                "value": self.config.SCROBBLE_MODE,
                "source": "environment" if self.environment.get("SCROBBLE_MODE") is not None else "application default",
            }
        )
        external_override = self.settings_mgr.get_external_url_override()
        external_env = str(getattr(self.config, "EXTERNAL_URL", "") or "").strip()
        external_configured = ExternalUrlResolver(self.config, self.settings_mgr).configured_base_url() is not None
        effective_settings.append(
            {
                "name": "External Server URL",
                "value": "configured" if external_configured else "not configured",
                "source": "dashboard" if external_override else "environment" if external_env else "unset",
            }
        )

        findings: list[dict[str, str]] = []

        def add(severity: str, code: str, message: str, setting: str) -> None:
            findings.append({"severity": severity, "code": code, "message": message, "setting": setting})

        if self.config.SCROBBLE_MODE not in {"scrobble", "watched_only"}:
            add("error", "invalid_scrobble_mode", "SCROBBLE_MODE must be scrobble or watched_only.", "SCROBBLE_MODE")
        for key, label in (
            ("scrobble_threshold", "Episode scrobble threshold"),
            ("movie_scrobble_threshold", "Movie scrobble threshold"),
        ):
            value = rules.get(key)
            try:
                if not 0 <= float(value) <= 100:
                    add("error", "threshold_out_of_range", f"{label} must be between 0 and 100 percent.", key)
            except (TypeError, ValueError):
                add("error", "invalid_threshold", f"{label} must be a number between 0 and 100 percent.", key)
        try:
            if int(rules.get("min_duration_seconds", 0)) < 0:
                add(
                    "error",
                    "negative_min_duration",
                    "Minimum playback duration cannot be negative.",
                    "min_duration_seconds",
                )
        except (TypeError, ValueError):
            add(
                "error",
                "invalid_min_duration",
                "Minimum playback duration must be a whole number of seconds.",
                "min_duration_seconds",
            )

        day = str(notifications.get("weekly_digest_day", self.config.WEEKLY_DIGEST_DAY)).lower()
        hour = notifications.get("weekly_digest_hour", self.config.WEEKLY_DIGEST_HOUR)
        if day not in {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}:
            add("error", "invalid_digest_day", "Weekly digest day must be a weekday name.", "weekly_digest_day")
        try:
            if not 0 <= int(hour) <= 23:
                add(
                    "error", "invalid_digest_hour", "Weekly digest hour must be between 0 and 23.", "weekly_digest_hour"
                )
        except (TypeError, ValueError):
            add("error", "invalid_digest_hour", "Weekly digest hour must be between 0 and 23.", "weekly_digest_hour")

        channel_pairs = (
            (("telegram_bot_token", "telegram_chat_id"), "Telegram requires both a bot token and a chat ID."),
            (("pushover_user_key", "pushover_api_token"), "Pushover requires both a user key and an API token."),
            (("gotify_url", "gotify_token"), "Gotify requires both a server URL and an app token."),
            (
                ("matrix_homeserver_url", "matrix_access_token", "matrix_room_id"),
                "Matrix requires a homeserver, access token, and room ID.",
            ),
        )
        for keys, message in channel_pairs:
            present = [bool(str(notifications.get(key) or "").strip()) for key in keys]
            if any(present) and not all(present):
                add("warning", "incomplete_notification", message, keys[0])
        if notifications.get("ntfy_auth_token") and not notifications.get("ntfy_url"):
            add(
                "warning",
                "incomplete_notification",
                "Ntfy authentication is configured without a server URL.",
                "ntfy_url",
            )

        arr_configured = any(
            bool(str(arr.get(key) or "").strip()) for key in ("sonarr_api_key", "radarr_api_key", "overseerr_api_key")
        )
        for service, url_key, key_key in (
            ("Sonarr", "sonarr_url", "sonarr_api_key"),
            ("Radarr", "radarr_url", "radarr_api_key"),
        ):
            has_url = bool(str(arr.get(url_key) or "").strip())
            has_key = bool(str(arr.get(key_key) or "").strip())
            if has_url != has_key:
                add(
                    "warning",
                    "incomplete_arr_connection",
                    f"{service} requires both a server URL and API key.",
                    url_key,
                )
        if arr.get("auto_add_from_watchlist") and not arr_configured:
            add(
                "warning",
                "arr_automation_unconfigured",
                (
                    "Watch-list acquisition is enabled, but no Sonarr"
                    ", Radarr, or request-service credentials are con"
                    "figured."
                ),
                "auto_add_from_watchlist",
            )
        notification_state = self.notifier.get_status()
        if not external_configured and (
            any(self.settings_mgr.is_server_enabled(server) for server in ("plex", "jellyfin", "emby"))
            or any(
                notification_state.get(channel)
                for channel in ("discord", "telegram", "ntfy", "pushover", "gotify", "matrix")
            )
        ):
            add(
                "warning",
                "external_url_missing",
                (
                    "Set External Server URL in Settings Hub → General or configure EXTERNAL_URL. "
                    "Notification action links and prefilled webhook addresses will be unavailable."
                ),
                "external_url",
            )
        if notifications.get("weekly_digest_enabled") and not any(
            notification_state.get(channel)
            for channel in ("discord", "telegram", "ntfy", "pushover", "gotify", "matrix")
        ):
            add(
                "warning",
                "digest_without_channel",
                "Weekly digest is enabled, but no notification channel is configured.",
                "weekly_digest_enabled",
            )

        credential_keys = {
            "trakt": ("client_id", "client_secret"),
            "simkl": ("client_id", "client_secret"),
            "tmdb": ("api_key", "access_token", "session_id"),
            "anilist": ("client_id", "client_secret"),
            "mal": ("client_id", "client_secret"),
            "letterboxd": ("username",),
        }
        credentials = all_settings.get("credentials", {})
        for tracker_id, required_keys in credential_keys.items():
            configured = any(bool(str(credentials.get(tracker_id, {}).get(key) or "").strip()) for key in required_keys)
            enabled_key = "mal" if tracker_id == "myanimelist" else tracker_id
            enabled = trackers.get(enabled_key, True)
            if configured and not enabled:
                add(
                    "warning",
                    "configured_tracker_disabled",
                    f"{tracker_id} credentials are configured, but this tracker is disabled in runtime settings.",
                    enabled_key,
                )
            elif (
                configured
                and enabled
                and tracker_id != "letterboxd"
                and tracker_id not in {name.lower().replace("myanimelist", "mal") for name in active_trackers}
            ):
                add(
                    "warning",
                    "tracker_not_authenticated",
                    f"{tracker_id} is enabled and configured, but no authenticated connection is available.",
                    enabled_key,
                )

        return {
            "status": "warning" if any(item["severity"] in {"warning", "error"} for item in findings) else "healthy",
            "findings": findings,
            "effective_settings": effective_settings,
            "summary": f"{len(findings)} configuration issue(s) found."
            if findings
            else "Configuration values and enabled integrations passed local checks.",
        }

    def recovery_health(self) -> dict[str, Any]:
        """Return a read-only, secret-free snapshot of local setup and recovery signals."""
        checked_at = self.now(timezone.utc).isoformat()
        queue_future_schema = self.queue_mgr._future_schema_version is not None
        queue_error = False
        queue_counts: dict[str, int] = {}
        if not queue_future_schema:
            try:
                queue_counts = self.queue_mgr.get_all_count()
            except RuntimeError:
                queue_future_schema = self.queue_mgr._future_schema_version is not None
                queue_error = not queue_future_schema
                queue_counts = {}
            except sqlite3.Error:
                queue_error = True
                queue_counts = {}
        incognito = self.incognito_mgr.global_status()
        incognito_summary = {
            "complete": "Incognito protection coverage is complete.",
            "incomplete": "Viewing writes are held because restored protection coverage is incomplete.",
            "unavailable": "Viewing writes are held because the Incognito protection database is unavailable.",
        }
        protection_summary = incognito_summary[incognito.coverage]
        if incognito.pause is not None:
            protection_summary += " A global pause is active."
        active_listeners = [name for name in ("plex", "jellyfin", "emby") if self.settings_mgr.is_server_enabled(name)]
        tracker_clients: dict[str, Any] = {
            "Trakt": self.trackers.trakt,
            "Simkl": self.trackers.simkl,
            "AniList": self.trackers.anilist,
            "MyAnimeList": self.trackers.mal,
            "Letterboxd": self.trackers.letterboxd,
        }
        active_trackers = [
            name
            for name, client in tracker_clients.items()
            if self.settings_mgr.is_tracker_enabled(name.lower().replace("myanimelist", "mal"))
            and callable(getattr(client, "is_authenticated", None))
            and client.is_authenticated()
        ]
        token_ready = bool(active_trackers)
        configuration_diagnostics = self.configuration_diagnostics(active_trackers)
        capability_registry = self.multi_tracker.get_registered_trackers()
        enabled_tracker_capabilities = [
            {
                "id": tracker_id,
                "name": details["name"],
                "media_types": list(details["media_types"]),
                "capabilities": list(details["capabilities"]),
                "supports_realtime_scrobble": bool(details["supports_realtime_scrobble"]),
                "supports_history": bool(details["supports_history"]),
                "supports_progress": bool(details["supports_progress"]),
                "supports_ratings": bool(details["supports_ratings"]),
                "supports_watchlist": bool(details["supports_watchlist"]),
                "supports_collection": bool(details["supports_collection"]),
                "supports_search": bool(details["supports_search"]),
            }
            for tracker_id, details in capability_registry.items()
            if self.settings_mgr.is_tracker_enabled("mal" if tracker_id == "myanimelist" else tracker_id)
        ]
        notification_channels = self.notifier.get_status()
        channels_configured = [
            channel
            for channel in ("discord", "telegram", "ntfy", "pushover", "gotify", "matrix")
            if notification_channels.get(channel)
        ]
        recent_webhooks = self.webhook_debugger.get_history(limit=25)
        webhook_processing_errors = sum(1 for item in recent_webhooks if item.get("status") == "error")
        webhook_auth_rejections = self.webhook_debugger.get_auth_rejection_summary()
        worker_names = (
            ("queue_worker_task", "queue"),
            ("token_monitor_task", "token_monitor"),
            ("scrobble_heartbeat_worker_task", "heartbeat"),
            ("weekly_digest_worker_task", "digest"),
            ("reverse_sync_worker_task", "reconciliation"),
            ("startup_reconciliation_task", "startup_reconciliation"),
            ("arr_watchlist_worker_task", "acquisition"),
            ("partner_refresh_worker_task", "partner_refresh"),
            ("background_cloud_sync_task", "cloud_sync"),
            ("backup_schedule_worker_task", "backup_schedule"),
            ("session_polling_worker_task", "session_polling"),
        )
        workers = []
        observed_at = self.monotonic()
        for name, key in worker_names:
            task = self.worker_tasks.get(key)
            state = (self.worker_states or {}).get(key, {})
            heartbeat = state.get("last_heartbeat_monotonic")
            heartbeat_age = max(0.0, observed_at - heartbeat) if isinstance(heartbeat, (int, float)) else None
            # A worker that has not been started is inactive; only required
            # workers below determine the overall worker health state.
            if task is not None and not task.done():
                if state.get("status") == "restarting":
                    status = "restarting"
                else:
                    stale_after = self._worker_stale_after(key)
                    status = (
                        "stale"
                        if stale_after is not None and heartbeat_age is not None and heartbeat_age > stale_after
                        else "healthy"
                    )
            else:
                recorded_status = state.get("status")
                status = recorded_status if recorded_status in {"failed", "stopped", "completed"} else "inactive"
            worker: dict[str, Any] = {
                "name": name.removesuffix("_task").replace("_", " ").title(),
                "status": status,
            }
            if heartbeat_age is not None:
                worker["heartbeat_age_seconds"] = round(heartbeat_age, 1)
            for field in ("started_at", "last_heartbeat_at", "last_restart_at", "finished_at", "last_error"):
                value = state.get(field)
                if isinstance(value, str) and value:
                    worker[field] = value
            if isinstance(state.get("restart_count"), int):
                worker["restart_count"] = state["restart_count"]
            workers.append(worker)
        required_workers = [
            worker
            for worker in workers
            if worker["name"] in {"Queue Worker", "Token Monitor", "Scrobble Heartbeat Worker"}
        ]
        worker_status = "healthy" if all(worker["status"] == "healthy" for worker in required_workers) else "warning"
        dispatch = self.dispatch_state or {}
        last_failure_monotonic = dispatch.get("last_failure_monotonic")
        last_failure_age = (
            max(0.0, observed_at - last_failure_monotonic) if isinstance(last_failure_monotonic, (int, float)) else None
        )
        oldest_pending_monotonic = dispatch.get("oldest_pending_monotonic")
        oldest_pending_age = (
            max(0.0, observed_at - oldest_pending_monotonic)
            if isinstance(oldest_pending_monotonic, (int, float))
            else None
        )
        recent_failure = last_failure_age is not None and last_failure_age <= 3600
        dispatch_stalled = oldest_pending_age is not None and oldest_pending_age > 300
        dispatch_status = "warning" if recent_failure or dispatch_stalled else "healthy"
        dispatch_details: dict[str, Any] = {
            "pending": int(dispatch.get("pending", 0)),
            "oldest_pending_age_seconds": round(oldest_pending_age, 1) if oldest_pending_age is not None else None,
            "completed": int(dispatch.get("completed", 0)),
            "failed": int(dispatch.get("failed", 0)),
            "cancelled": int(dispatch.get("cancelled", 0)),
            "last_failure_age_seconds": round(last_failure_age, 1) if last_failure_age is not None else None,
        }
        if isinstance(dispatch.get("last_failure"), str):
            dispatch_details["last_failure"] = dispatch["last_failure"]
        if isinstance(dispatch.get("last_failure_at"), str):
            dispatch_details["last_failure_at"] = dispatch["last_failure_at"]
        compatibility = self.compatibility_mgr.inspect(
            app_version=self.APP_VERSION,
            python_version=(sys.version_info.major, sys.version_info.minor),
            settings_version=self.settings_mgr._loaded_schema_version,
            settings_exists=self.settings_mgr.settings_file.exists(),
            watch_lists_path=self.watch_list_mgr.file_path,
            automation_path=self.automation_rules_mgr.rules_file,
            accounts_path=self.dashboard_auth_mgr.accounts_file,
            queue_path=self.queue_mgr.db_path,
        )

        checks = [
            {
                "id": "compatibility",
                "label": "Version and data compatibility",
                "status": "warning" if compatibility["status"] in {"warning", "action_required"} else "healthy",
                "summary": compatibility["summary"],
                "compatibility_items": compatibility["schemas"],
                "runtime": compatibility["runtime"],
                "application": compatibility["application"],
                "integrations": compatibility["integrations"],
                "integration_version_policy": compatibility["integration_version_policy"],
                "ruleset": compatibility["ruleset"],
                "next_action": "compatibility",
                "last_checked": checked_at,
            },
            {
                "id": "configuration",
                "label": "Configuration validation",
                "status": configuration_diagnostics["status"],
                "summary": configuration_diagnostics["summary"],
                "findings": configuration_diagnostics["findings"],
                "effective_settings": configuration_diagnostics["effective_settings"],
                "next_action": "servers",
                "last_checked": checked_at,
            },
            {
                "id": "trackers",
                "label": "Tracker authentication",
                "status": "healthy" if token_ready else "action_required",
                "summary": f"Connected trackers: {', '.join(active_trackers)}."
                if token_ready
                else "No enabled tracker account is connected. Link a tracker to deliver playback activity.",
                "next_action": "trackers",
                "test_integrations": ["trackers"],
                "last_checked": checked_at,
            },
            {
                "id": "listeners",
                "label": "Media server listeners",
                "status": "healthy" if active_listeners else "optional",
                "summary": f"Enabled listeners: {', '.join(active_listeners)}."
                if active_listeners
                else "No listeners are enabled. Enable one only if you want webhook ingestion.",
                "next_action": "servers",
                "last_checked": checked_at,
            },
            {
                "id": "webhook_auth",
                "label": "Webhook authentication",
                "status": "healthy"
                if self.config.WEBHOOK_SECRET and not webhook_processing_errors and not webhook_auth_rejections["count"]
                else "warning",
                "summary": (
                    (
                        "Webhook secret is configured. "
                        f"{webhook_auth_rejections['count']}"
                        " authentication rejections were recorded in the "
                        "last 24 hours; "
                        f"{webhook_processing_errors}"
                        " captured payloads had processing errors."
                    )
                    if self.config.WEBHOOK_SECRET
                    else (
                        "Set WEBHOOK_SECRET in the environment and restar"
                        "t to require admin and incoming webhook authenti"
                        "cation."
                    )
                )
                + (
                    " Failed-auth telemetry stores only bounded count"
                    "s by endpoint; it does not retain request data, "
                    "tokens, or client IPs."
                ),
                "next_action": "webhook" if self.config.WEBHOOK_SECRET else "webhook_setup",
                "last_checked": checked_at,
                "auth_rejections": webhook_auth_rejections,
            },
            {
                "id": "tracker_capabilities",
                "label": "Tracker capabilities",
                "status": "healthy" if active_trackers else "optional",
                "summary": (
                    f"Capabilities are available for {len(enabled_tracker_capabilities)} enabled trackers."
                    if active_trackers
                    else "Enable and connect a tracker to review its supported actions."
                )
                + " OAuth permission scopes are not introspected by these checks.",
                "next_action": "trackers",
                "tracker_capabilities": enabled_tracker_capabilities,
                "last_checked": checked_at,
            },
            {
                "id": "queue",
                "label": "Offline delivery queue",
                "status": "unsupported"
                if queue_future_schema
                else "unavailable"
                if queue_error
                else "warning"
                if queue_counts.get("failed", 0)
                else "healthy",
                "summary": "Queue access is disabled: its schema is newer than this application supports."
                if queue_future_schema
                else "Queue database is temporarily unavailable or unreadable."
                if queue_error
                else f"{queue_counts.get('pending', 0)} pending, {queue_counts.get('failed', 0)} failed.",
                "next_action": "queue",
                "last_checked": checked_at,
            },
            {
                "id": "incognito",
                "label": "Incognito protection",
                "status": "healthy" if incognito.coverage == "complete" else "action_required",
                "summary": protection_summary,
                "protection_coverage": incognito.coverage,
                "viewing_held": incognito.viewing_held,
                "next_action": "incognito",
                "last_checked": checked_at,
            },
            {
                "id": "notifications",
                "label": "Notification delivery",
                "status": "healthy" if channels_configured else "optional",
                "summary": f"Configured channels: {', '.join(channels_configured)}."
                if channels_configured
                else "No notification channel is configured; alerts are optional.",
                "next_action": "notifications",
                "test_integrations": [f"notification:{channel}" for channel in channels_configured],
                "last_checked": checked_at,
            },
            {
                "id": "integrations",
                "label": "Integration reachability",
                "status": "optional",
                "summary": "Connection tests contact each service only when you select a test button.",
                "next_action": "servers",
                "test_integrations": ["plex", "jellyfin", "emby", "sonarr", "radarr", "overseerr"],
                "last_checked": checked_at,
            },
            {
                "id": "workers",
                "label": "Background workers",
                "status": worker_status,
                "summary": "Required background workers are running."
                if worker_status == "healthy"
                else "A required background worker stopped, failed or missed its heartbeat window.",
                "next_action": "logs",
                "last_checked": checked_at,
                "workers": workers,
            },
            {
                "id": "background_dispatches",
                "label": "Background dispatch tasks",
                "status": dispatch_status,
                "summary": "No recent background dispatch failures."
                if dispatch_status == "healthy" and not dispatch_stalled
                else "A background dispatch has been pending for over five minutes."
                if dispatch_stalled
                else "A background dispatch failed in the last hour.",
                "next_action": "logs",
                "last_checked": checked_at,
                "dispatches": dispatch_details,
            },
        ]
        return {"checked_at": checked_at, "read_only": True, "checks": checks}

    def _worker_stale_after(self, worker: str) -> float | None:
        """Return a conservative heartbeat bound for workers with fixed cycles."""
        if worker == "queue":
            return max(60.0, float(max(5, self.config.QUEUE_RETRY_INTERVAL) * 5))
        if worker in {"heartbeat", "digest"}:
            return 300.0
        if worker == "token_monitor":
            return 20 * 3600.0
        if worker == "partner_refresh":
            return 60 * 3600.0
        if worker == "acquisition":
            wl_interval = (
                self.settings_mgr.get_arr_watchlist_interval()
                if hasattr(self.settings_mgr, "get_arr_watchlist_interval")
                else self.config.ARR_WATCHLIST_INTERVAL
            )
            return float(max(60, wl_interval) * 5) if wl_interval > 0 else None
        if worker == "cloud_sync":
            interval = (
                self.settings_mgr.get_background_cloud_sync_interval_hours()
                if hasattr(self.settings_mgr, "get_background_cloud_sync_interval_hours")
                else getattr(self.config, "BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS", 24)
            )
            return float(interval * 3600 * 5) if interval > 0 else None
        # Reverse sync can intentionally wait indefinitely for a settings update.
        return None

    def _collect_bundle_redaction_terms(
        self,
    ) -> tuple[list[str], list[str], list[str], list[str], list[str], list[str]]:
        """Collect configured secrets, hosts/URLs, usernames, libraries, and path patterns for scrubbing."""
        secrets_set: set[str] = set()
        hosts_set: set[str] = set()
        users_set: set[str] = set()
        short_users_set: set[str] = set()
        libraries_set: set[str] = set()
        paths_set: set[str] = set()

        def add_secret(value: Any) -> None:
            if isinstance(value, str):
                cleaned = value.strip()
                if len(cleaned) >= 4:
                    secrets_set.add(cleaned)
                    for encoded in (quote(cleaned, safe=""), quote_plus(cleaned)):
                        if len(encoded) >= 4 and encoded != cleaned:
                            secrets_set.add(encoded)

        def add_host_or_url(value: Any, *, treat_webhook_secret: bool = False) -> None:
            if not isinstance(value, str):
                return
            cleaned = value.strip()
            if not cleaned:
                return
            if "://" in cleaned:
                parsed = urlparse(cleaned)
                if parsed.password:
                    add_secret(parsed.password)
                if parsed.username:
                    add_user(parsed.username)
                hostname_lower = (parsed.hostname or "").lower()
                if treat_webhook_secret:
                    add_secret(cleaned)
                    for segment in (parsed.path or "").split("/"):
                        seg = segment.strip()
                        if len(seg) >= 8 and seg.lower() not in {"api", "webhooks", "webhook"}:
                            add_secret(seg)
                if hostname_lower and hostname_lower not in _PUBLIC_WEBHOOK_HOSTS:
                    hosts_set.add(cleaned)
                    if hostname_lower not in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}:
                        hosts_set.add(parsed.hostname or "")
                    if parsed.netloc and hostname_lower not in {"localhost", "127.0.0.1"}:
                        hosts_set.add(parsed.netloc)
            elif cleaned.lower() not in {"localhost", "127.0.0.1", "0.0.0.0", "::", "::1"} and len(cleaned) >= 4:
                hosts_set.add(cleaned)

        def add_user(value: Any) -> None:
            if isinstance(value, str):
                cleaned = value.strip()
                if not cleaned or cleaned.lower() in {
                    "default",
                    "admin",
                    "user",
                    "plex",
                    "jellyfin",
                    "emby",
                }:
                    return
                if len(cleaned) >= 3:
                    users_set.add(cleaned)
                    for encoded in (quote(cleaned, safe=""), quote_plus(cleaned)):
                        if len(encoded) >= 3 and encoded != cleaned:
                            users_set.add(encoded)
                else:
                    short_users_set.add(cleaned)

        def add_library(value: Any) -> None:
            if isinstance(value, str):
                cleaned = value.strip()
                if len(cleaned) >= 3 and cleaned.lower() not in {"movies", "shows", "tv", "anime"}:
                    libraries_set.add(cleaned)

        def add_path(value: Any) -> None:
            if isinstance(value, str):
                cleaned = value.strip()
                if len(cleaned) >= 4:
                    paths_set.add(cleaned)

        for attr in (
            "WEBHOOK_SECRET",
            "CONFIG_ENCRYPTION_KEY",
            "TRAKT_CLIENT_ID",
            "TRAKT_CLIENT_SECRET",
            "SIMKL_CLIENT_ID",
            "SIMKL_CLIENT_SECRET",
            "TMDB_API_KEY",
            "TMDB_READ_ACCESS_TOKEN",
            "TMDB_SESSION_ID",
            "TMDB_ACCOUNT_ID",
            "ANILIST_CLIENT_ID",
            "ANILIST_CLIENT_SECRET",
            "MAL_CLIENT_ID",
            "MAL_CLIENT_SECRET",
            "PLEX_TOKEN",
            "JELLYFIN_TOKEN",
            "JELLYFIN_USER_ID",
            "EMBY_TOKEN",
            "EMBY_USER_ID",
            "SONARR_API_KEY",
            "RADARR_API_KEY",
            "OVERSEERR_API_KEY",
            "DISCORD_WEBHOOK_URL",
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "NTFY_AUTH_TOKEN",
            "PUSHOVER_USER_KEY",
            "PUSHOVER_API_TOKEN",
            "GOTIFY_TOKEN",
            "MATRIX_ACCESS_TOKEN",
            "MATRIX_ROOM_ID",
        ):
            add_secret(getattr(self.config, attr, None))

        for attr in (
            "EXTERNAL_URL",
            "SERVER_HOST",
            "PLEX_URL",
            "JELLYFIN_URL",
            "EMBY_URL",
            "SONARR_URL",
            "RADARR_URL",
            "OVERSEERR_URL",
            "NTFY_URL",
            "GOTIFY_URL",
            "MATRIX_HOMESERVER_URL",
        ):
            add_host_or_url(getattr(self.config, attr, None))

        for user in getattr(self.config, "PLEX_ALLOWED_USERS", ()) or ():
            add_user(user)
        add_user(getattr(self.config, "CO_WATCH_USER", None))
        add_user(getattr(self.config, "LETTERBOXD_USERNAME", None))

        for lib in getattr(self.config, "ALLOWED_LIBRARIES", ()) or ():
            add_library(lib)
        for lib in getattr(self.config, "EXCLUDED_LIBRARIES", ()) or ():
            add_library(lib)

        try:
            all_settings = self.settings_mgr.get_all_settings(mask_token=False)
        except Exception:
            all_settings = {}

        def walk_settings(obj: Any, parent_key: str = "", *, in_credentials: bool = False) -> None:
            if isinstance(obj, dict):
                for key, val in obj.items():
                    key_lower = str(key).lower()
                    child_in_creds = in_credentials or key_lower == "credentials"
                    if isinstance(val, dict):
                        if key_lower == "notification_routes":
                            for route_cfg in val.values():
                                if isinstance(route_cfg, dict):
                                    for profile in route_cfg.get("profiles") or ():
                                        add_user(profile)
                        walk_settings(val, key_lower, in_credentials=child_in_creds)
                        continue
                    if isinstance(val, list):
                        if key_lower == "ignore_libraries":
                            for item in val:
                                add_library(item)
                        elif key_lower == "ignore_path_patterns":
                            for item in val:
                                add_path(item)
                        else:
                            walk_settings(val, key_lower, in_credentials=child_in_creds)
                        continue
                    if key_lower in {"username", "user", "account"}:
                        add_user(val)
                    elif key_lower.endswith("_root_folder"):
                        add_path(val)
                    elif "webhook" in key_lower:
                        add_host_or_url(val, treat_webhook_secret=True)
                    elif (
                        child_in_creds
                        or is_sensitive_key(key)
                        or key_lower in _CREDENTIAL_SCALAR_KEYS
                        or any(
                            suffix in key_lower for suffix in ("_key", "_secret", "_token", "_id", "chat_id", "room_id")
                        )
                        and key_lower not in {"theme_id"}
                    ):
                        if "url" in key_lower:
                            add_host_or_url(val)
                        add_secret(val)
                    elif "url" in key_lower or "host" in key_lower:
                        add_host_or_url(val)
            elif isinstance(obj, list):
                for item in obj:
                    walk_settings(item, parent_key, in_credentials=in_credentials)

        walk_settings(all_settings)

        # Read live OAuth tokens from primary clients WITHOUT mutating non-Trakt clients
        for client in (
            self.trackers.trakt,
            self.trackers.simkl,
            self.trackers.anilist,
            self.trackers.mal,
            self.trackers.tmdb,
            self.trackers.letterboxd,
        ):
            for attr in ("access_token", "refresh_token", "client_secret", "api_key", "session_id"):
                add_secret(getattr(client, attr, None))
            for attr in ("user_name", "username"):
                add_user(getattr(client, attr, None))
        trakt_loader = getattr(self.trackers.trakt, "load_tokens", None)
        if callable(trakt_loader):
            try:
                loaded = trakt_loader() or {}
                if isinstance(loaded, dict):
                    for key, val in loaded.items():
                        if is_sensitive_key(key):
                            add_secret(val)
            except Exception:
                pass

        # Collect partner usernames and token secrets read-only from tokens_dir (no client mutation)
        tokens_dir = getattr(self.user_mgr, "tokens_dir", None)
        user_crypto = getattr(self.user_mgr, "crypto", None) or getattr(self.settings_mgr, "crypto", None)
        if isinstance(tokens_dir, Path) and tokens_dir.exists():
            for path in sorted(tokens_dir.glob("*.json")):
                if path.is_symlink():
                    continue
                parsed = parse_token_filename(path.name)
                if parsed and is_valid_named_profile(parsed[0]):
                    add_user(parsed[0])
                    if not path.name.startswith("_") and parsed[1] != "trakt":
                        add_user(path.stem.removesuffix("_tokens"))
                if user_crypto is not None and callable(getattr(user_crypto, "read_secure_json", None)):
                    try:
                        token_data = user_crypto.read_secure_json(path) or {}
                        if isinstance(token_data, dict):
                            for key, val in token_data.items():
                                if is_sensitive_key(key):
                                    add_secret(val)
                                elif str(key).lower() in {"username", "user", "user_name"}:
                                    add_user(val)
                    except Exception:
                        pass

        # Also inspect cached Trakt and multi-tracker clients without constructing new ones
        cached_clients = getattr(self.user_mgr, "_clients", None)
        if isinstance(cached_clients, dict):
            for uname, client in cached_clients.items():
                if uname not in {"default", PRIMARY_PROFILE_KEY}:
                    add_user(uname)
                for attr in ("access_token", "refresh_token"):
                    add_secret(getattr(client, attr, None))
        cached_tracker_clients = getattr(self.user_mgr, "_tracker_clients", None)
        if isinstance(cached_tracker_clients, dict):
            for cache_key, client in cached_tracker_clients.items():
                if isinstance(cache_key, tuple) and cache_key and cache_key[0] not in {"default", PRIMARY_PROFILE_KEY}:
                    add_user(cache_key[0])
                for attr in ("access_token", "refresh_token", "client_secret"):
                    add_secret(getattr(client, attr, None))
                for attr in ("user_name", "username"):
                    add_user(getattr(client, attr, None))

        list_accounts = getattr(self.dashboard_auth_mgr, "list_accounts", None)
        if callable(list_accounts):
            try:
                for account in list_accounts() or ():
                    if isinstance(account, dict):
                        add_user(account.get("username"))
            except Exception:
                pass

        return (
            sorted(secrets_set, key=len, reverse=True),
            sorted(hosts_set, key=len, reverse=True),
            sorted(users_set, key=len, reverse=True),
            sorted(short_users_set, key=len, reverse=True),
            sorted(libraries_set, key=len, reverse=True),
            sorted(paths_set, key=len, reverse=True),
        )

    def _build_bundle_redactor(self) -> Callable[[str], str]:
        """Return a text redactor that removes secrets, URLs, IPs, hostnames, usernames, and libraries."""
        secrets_list, hosts_list, users_list, short_users_list, libraries_list, paths_list = (
            self._collect_bundle_redaction_terms()
        )
        log_sanitize = self.log_mgr.sanitize_line if self.log_mgr is not None else sanitize_credentials
        user_patterns = [
            re.compile(rf"(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])", flags=re.IGNORECASE) for user in users_list
        ]
        short_user_patterns = [
            re.compile(
                rf"(@|user=|user '|for |partner_|/)({re.escape(user)})(?![A-Za-z0-9])",
                flags=re.IGNORECASE,
            )
            for user in short_users_list
        ]
        host_patterns = [re.compile(re.escape(host), flags=re.IGNORECASE) for host in hosts_list]
        library_patterns = [
            re.compile(rf"(?<![A-Za-z0-9]){re.escape(lib)}(?![A-Za-z0-9])", flags=re.IGNORECASE)
            for lib in libraries_list
        ]
        path_patterns = [re.compile(re.escape(path), flags=re.IGNORECASE) for path in paths_list]

        def redact(text: str) -> str:
            if not text:
                return ""
            cleaned = log_sanitize(str(text))
            for secret in secrets_list:
                if secret in cleaned:
                    cleaned = cleaned.replace(secret, "[REDACTED]")
            cleaned = _BUNDLE_URL_RE.sub("[redacted-url]", cleaned)
            cleaned = _BUNDLE_QUERY_PARAM_RE.sub(r"\1[REDACTED]", cleaned)
            cleaned = _BUNDLE_IPV6_RE.sub("[redacted-ip]", cleaned)
            cleaned = _BUNDLE_IPV4_RE.sub("[redacted-ip]", cleaned)
            cleaned = _BUNDLE_EMAIL_RE.sub("[redacted-email]", cleaned)
            for pattern in host_patterns:
                cleaned = pattern.sub("[redacted-host]", cleaned)
            for pattern in path_patterns:
                cleaned = pattern.sub("[redacted-path]", cleaned)
            for pattern in library_patterns:
                cleaned = pattern.sub("[redacted-library]", cleaned)
            for pattern in user_patterns:
                cleaned = pattern.sub("[redacted-user]", cleaned)
            for pattern in short_user_patterns:
                cleaned = pattern.sub(r"\1[redacted-user]", cleaned)
            return cleaned

        return redact

    def _inspect_incognito_schema(self) -> dict[str, Any]:
        """Read-only inspection of the Incognito SQLite schema version and coverage."""
        status = self.incognito_mgr.global_status()
        store = getattr(self.incognito_mgr, "store", None)
        db_path = getattr(store, "db_path", None)
        init_marker = getattr(store, "_initialization_marker", None)
        init_error = getattr(store, "_initialization_error", None)
        future_version = getattr(store, "_future_schema_version", None)
        observed: int | None = int(future_version) if isinstance(future_version, int) else None
        schema_status = (
            "unsupported" if (observed is not None and observed > INCOGNITO_SCHEMA_VERSION) else "unavailable"
        )
        if db_path is not None and schema_status != "unsupported":
            path = Path(db_path)
            if path.is_symlink():
                schema_status = "unavailable"
            elif not path.exists():
                marker_exists = isinstance(init_marker, Path) and init_marker.exists()
                schema_status = "unavailable" if (marker_exists or status.coverage == "unavailable") else "not_created"
            else:
                try:
                    file_size = path.stat().st_size
                except OSError:
                    file_size = 0
                if file_size == 0:
                    schema_status = "unavailable"
                else:
                    try:
                        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
                            observed = int(conn.execute("PRAGMA user_version").fetchone()[0])
                        if observed > INCOGNITO_SCHEMA_VERSION:
                            schema_status = "unsupported"
                        elif init_error is not None or status.coverage == "unavailable" or observed <= 0:
                            schema_status = "unavailable"
                        elif observed < INCOGNITO_SCHEMA_VERSION:
                            schema_status = "legacy_supported"
                        else:
                            schema_status = "supported"
                    except (OSError, sqlite3.Error, TypeError, ValueError):
                        schema_status = "unavailable" if status.coverage == "unavailable" else "unknown"
        return {
            "observed_version": observed,
            "current_version": INCOGNITO_SCHEMA_VERSION,
            "status": schema_status,
            "coverage": status.coverage,
            "viewing_held": bool(status.viewing_held),
            "global_pause_active": status.pause is not None,
        }

    def _token_health_summary(self) -> dict[str, Any]:
        """Return a strictly local, secret-free, username-free token health summary."""
        now_ts = self.now(timezone.utc).timestamp()

        def summarize_oauth(
            client: Any,
            *,
            enabled_key: str,
            configured: bool,
            token_loader: Callable[[], dict[str, Any] | None] | None = None,
            created_at: Any = None,
            expires_in: Any = None,
        ) -> dict[str, Any]:
            enabled = bool(self.settings_mgr.is_tracker_enabled(enabled_key))
            authenticated = bool(callable(getattr(client, "is_authenticated", None)) and client.is_authenticated())
            if not authenticated:
                return {
                    "enabled": enabled,
                    "configured": bool(configured),
                    "authenticated": False,
                    "status": "not_authenticated" if configured else "unconfigured",
                    "auth_state": "unlinked",
                    "refreshable": False,
                    "days_remaining": 0,
                    "needs_reauth": bool(enabled and configured),
                }
            has_refresh = False
            if token_loader is not None:
                try:
                    tokens = token_loader() or {}
                    created_at = tokens.get("created_at")
                    expires_in = tokens.get("expires_in")
                    has_refresh = bool(isinstance(tokens, dict) and tokens.get("refresh_token"))
                except Exception:
                    created_at, expires_in = None, None
            else:
                raw_refresh = getattr(client, "refresh_token", None)
                has_refresh = isinstance(raw_refresh, str) and bool(raw_refresh)

            reauth_required = getattr(client, "_reauth_required", False) is True
            has_expiry = (
                isinstance(created_at, (int, float))
                and isinstance(expires_in, (int, float))
                and created_at > 0
                and expires_in > 0
            )
            seconds_remaining = ((created_at + expires_in) - now_ts) if has_expiry else None
            days_remaining = max(0, int(seconds_remaining // 86400)) if seconds_remaining is not None else None

            if reauth_required:
                return {
                    "enabled": enabled,
                    "configured": True,
                    "authenticated": True,
                    "status": "reauth_required",
                    "auth_state": "reauth_required",
                    "refreshable": False,
                    "days_remaining": days_remaining if days_remaining is not None else 0,
                    "needs_reauth": True,
                }
            if seconds_remaining is not None:
                assert days_remaining is not None
                if seconds_remaining <= 0:
                    status = "expired"
                    auth_state = "expired" if has_refresh else "reauth_required"
                elif seconds_remaining <= 86400:
                    status = "near_expiry"
                    auth_state = "refreshable" if has_refresh else "authenticated"
                elif days_remaining < 7:
                    status = "expiring_soon"
                    auth_state = "authenticated"
                else:
                    status = "healthy"
                    auth_state = "authenticated"
                return {
                    "enabled": enabled,
                    "configured": True,
                    "authenticated": True,
                    "status": status,
                    "auth_state": auth_state,
                    "refreshable": has_refresh,
                    "days_remaining": days_remaining,
                    "needs_reauth": status in {"expired", "near_expiry"},
                }
            return {
                "enabled": enabled,
                "configured": True,
                "authenticated": True,
                "status": "healthy",
                "auth_state": "authenticated",
                "refreshable": has_refresh,
                "days_remaining": None,
                "needs_reauth": False,
            }

        trakt_client = self.trackers.trakt
        simkl_client = self.trackers.simkl
        anilist_client = self.trackers.anilist
        mal_client = self.trackers.mal
        tmdb_client = self.trackers.tmdb
        letterboxd_client = self.trackers.letterboxd

        letterboxd_configured = letterboxd_client.is_configured()
        trackers_summary: dict[str, Any] = {
            "trakt": summarize_oauth(
                trakt_client,
                enabled_key="trakt",
                configured=bool(getattr(trakt_client, "client_id", None)),
                token_loader=getattr(trakt_client, "load_tokens", None),
            ),
            "simkl": summarize_oauth(
                simkl_client,
                enabled_key="simkl",
                configured=bool(getattr(simkl_client, "effective_client_id", None)),
                created_at=getattr(simkl_client, "created_at", None),
                expires_in=getattr(simkl_client, "expires_in", None),
            ),
            "anilist": summarize_oauth(
                anilist_client,
                enabled_key="anilist",
                configured=bool(
                    getattr(anilist_client, "effective_client_id", None) or getattr(anilist_client, "client_id", None)
                ),
            ),
            "mal": summarize_oauth(
                mal_client,
                enabled_key="mal",
                configured=bool(getattr(mal_client, "effective_client_id", None)),
            ),
            "tmdb": summarize_oauth(
                tmdb_client,
                enabled_key="tmdb",
                configured=bool(
                    getattr(tmdb_client, "api_key", None)
                    or getattr(tmdb_client, "access_token", None)
                    or getattr(tmdb_client, "effective_api_key", None)
                ),
            ),
            "letterboxd": {
                "enabled": letterboxd_configured and self.settings_mgr.is_tracker_enabled("letterboxd"),
                "configured": letterboxd_configured,
                "authenticated": False,
                "status": "healthy" if letterboxd_configured else "unconfigured",
                "days_remaining": None,
                "needs_reauth": False,
            },
        }

        # Summarize partner accounts by aggregate count only (read-only, zero partner usernames)
        partner_keys: set[str] = set()

        def register_partner(raw_name: Any) -> None:
            text = str(raw_name or "").strip()
            if not text or text.lower() in {"default", PRIMARY_PROFILE_KEY.lower()}:
                return
            if not is_valid_named_profile(text):
                return
            partner_keys.add(named_profile_key(text))

        register_partner(getattr(self.config, "CO_WATCH_USER", ""))
        tokens_dir = getattr(self.user_mgr, "tokens_dir", None)
        if isinstance(tokens_dir, Path) and tokens_dir.exists():
            for path in sorted(tokens_dir.glob("*.json")):
                parsed = parse_token_filename(path.name)
                if not path.is_symlink() and parsed and is_valid_named_profile(parsed[0]):
                    try:
                        if self.user_mgr.get_tokens_file(*parsed, allow_primary=False) == path:
                            register_partner(parsed[0])
                    except ValueError:
                        continue
        cached_clients = getattr(self.user_mgr, "_clients", None)
        if isinstance(cached_clients, dict):
            for uname in cached_clients:
                register_partner(uname)
        cached_tracker_clients = getattr(self.user_mgr, "_tracker_clients", None)
        if isinstance(cached_tracker_clients, dict):
            for cache_key in cached_tracker_clients:
                if isinstance(cache_key, tuple) and cache_key:
                    register_partner(cache_key[0])

        partner_authenticated = 0
        partner_healthy = 0
        partner_needs_reauth = 0
        partner_reauth_required = 0
        user_crypto = getattr(self.user_mgr, "crypto", None) or getattr(self.settings_mgr, "crypto", None)
        for partner_key in sorted(partner_keys):
            p_tokens: dict[str, Any] = {}
            p_authenticated = False
            p_reauth_required = False
            if isinstance(cached_clients, dict) and partner_key in cached_clients:
                pclient = cached_clients[partner_key]
                if getattr(pclient, "_reauth_required", False) is True:
                    p_reauth_required = True
                if callable(getattr(pclient, "is_authenticated", None)) and pclient.is_authenticated():
                    p_authenticated = True
                    loader = getattr(pclient, "load_tokens", None)
                    if callable(loader):
                        try:
                            loaded = loader()
                            if isinstance(loaded, dict):
                                p_tokens = loaded
                        except Exception:
                            p_tokens = {}
            if not p_authenticated and isinstance(cached_tracker_clients, dict):
                for tracker_id in ("simkl", "anilist", "mal"):
                    tclient = cached_tracker_clients.get((partner_key, tracker_id))
                    if tclient is not None and getattr(tclient, "_reauth_required", False) is True:
                        p_reauth_required = True
                    if tclient is not None and callable(getattr(tclient, "is_authenticated", None)):
                        if tclient.is_authenticated():
                            p_authenticated = True
                            break
            if not p_authenticated and isinstance(tokens_dir, Path) and user_crypto is not None:
                for tracker_id in ("trakt", "simkl", "anilist", "mal"):
                    try:
                        token_file = self.user_mgr.get_tokens_file(partner_key, tracker_id, allow_primary=False)
                        if not token_file.is_file():
                            continue
                        loaded = user_crypto.read_secure_json(token_file)
                        if isinstance(loaded, dict) and loaded.get("access_token"):
                            p_tokens = loaded
                            p_authenticated = True
                            break
                    except Exception:
                        continue

            if not p_authenticated:
                if bool(getattr(self.trackers.trakt, "client_id", None)) and self.settings_mgr.is_tracker_enabled(
                    "trakt"
                ):
                    partner_needs_reauth += 1
                continue

            partner_authenticated += 1
            if p_reauth_required:
                partner_reauth_required += 1
                partner_needs_reauth += 1
                continue
            created_at = p_tokens.get("created_at")
            expires_in = p_tokens.get("expires_in")
            if (
                isinstance(created_at, (int, float))
                and isinstance(expires_in, (int, float))
                and created_at > 0
                and expires_in > 0
            ):
                seconds_remaining = (created_at + expires_in) - now_ts
                days_remaining = max(0, int(seconds_remaining // 86400))
                if seconds_remaining <= 86400:
                    partner_needs_reauth += 1
                elif days_remaining >= 7:
                    partner_healthy += 1
            else:
                partner_healthy += 1

        return {
            "trackers": trackers_summary,
            "partners": {
                "configured_count": len(partner_keys),
                "authenticated_count": partner_authenticated,
                "healthy_count": partner_healthy,
                "needs_reauth_count": partner_needs_reauth,
                "reauth_required_count": partner_reauth_required,
            },
        }

    def queue_item_allowed(self, candidate: dict[str, Any]) -> bool:
        """Fail closed for Incognito-protected or unverifiable viewing queue errors."""
        event_type = str(candidate.get("event_type") or "")
        if event_type in _QUEUE_NON_VIEWING_EVENTS:
            return True
        if self.incognito_mgr.global_status().coverage != "complete":
            return False
        eligibility = getattr(self.multi_tracker, "eligibility", None)
        if eligibility is None:
            return False
        eligibility_data = candidate.get(ELIGIBILITY_MEDIA_KEY)
        if not isinstance(eligibility_data, dict):
            return False
        try:
            operation = from_queue_record(candidate, source_context=candidate.get("_source_context"))
            queued_media = ParsedMedia(
                event="queue.retry",
                username=operation.context.provenance.source_profile or "",
                server_type=operation.context.source.service or "",
                media_type=str(eligibility_data.get("media_type") or "movie"),
                title="",
                duration_ms=eligibility_data.get("duration_ms"),
                library_section_title=eligibility_data.get("library_section_title"),
                file_path=eligibility_data.get("file_path"),
            )
            effective_occurred_at = (
                operation.context.timing.occurred_at
                if operation.context.timing.occurred_at is not None
                else candidate.get("created_at")
            )
            decision = eligibility.saved_viewing(
                queued_media,
                context=operation.context,
                occurred_at=effective_occurred_at,
                persist=False,
            )
            return bool(decision.eligible)
        except Exception:
            return False

    def _scrub_incognito_recovery_errors(
        self, recovery_snapshot: dict[str, Any], permits_time: Callable[[str | None], bool]
    ) -> None:
        """Withhold worker and dispatch error strings recorded during Incognito windows."""
        coverage_complete = self.incognito_mgr.global_status().coverage == "complete"
        for check in recovery_snapshot.get("checks", []):
            if not isinstance(check, dict):
                continue
            workers = check.get("workers")
            if isinstance(workers, list):
                for worker in workers:
                    if not isinstance(worker, dict) or "last_error" not in worker:
                        continue
                    timestamps = [
                        worker.get(field)
                        for field in ("last_restart_at", "finished_at", "last_heartbeat_at")
                        if isinstance(worker.get(field), str) and worker.get(field)
                    ]
                    if not coverage_complete or not timestamps or any(not permits_time(ts) for ts in timestamps):
                        worker["last_error"] = "[redacted-by-privacy-policy]"
            dispatches = check.get("dispatches")
            if isinstance(dispatches, dict) and "last_failure" in dispatches:
                failure_at = dispatches.get("last_failure_at")
                if not coverage_complete or not isinstance(failure_at, str) or not permits_time(failure_at):
                    dispatches["last_failure"] = "[redacted-by-privacy-policy]"

    def _deployment_git_sha_info(self) -> tuple[str | None, str]:
        """Resolve validated deployment commit SHA from environment or local .git checkout."""
        value = str(self.environment.get("OMNISCROBBLE_GIT_SHA", "")).strip()
        if re.fullmatch(r"[0-9a-fA-F]{7,40}", value):
            return value.lower(), "environment"
        base_dir = Path(getattr(self.config, "BASE_DIR", Path(".")))
        dot_git = base_dir / ".git"
        git_dir: Path | None = None
        try:
            if dot_git.is_dir():
                git_dir = dot_git
            elif dot_git.is_file():
                pointer = dot_git.read_text(encoding="utf-8").strip()
                if pointer.startswith("gitdir:"):
                    target = pointer.partition(":")[2].strip()
                    candidate = Path(target)
                    git_dir = candidate if candidate.is_absolute() else (base_dir / candidate)
            if git_dir is not None and (git_dir / "HEAD").is_file():
                head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
                if re.fullmatch(r"[0-9a-fA-F]{7,40}", head):
                    return head.lower(), "git_checkout"
                if head.startswith("ref:"):
                    ref_name = head.partition(":")[2].strip()
                    if ref_name.startswith("refs/") and ".." not in Path(ref_name).parts:
                        ref_file = git_dir / ref_name
                        if ref_file.is_file():
                            sha = ref_file.read_text(encoding="utf-8").strip()
                            if re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
                                return sha.lower(), "git_checkout"
                        packed = git_dir / "packed-refs"
                        if packed.is_file():
                            for line in packed.read_text(encoding="utf-8").splitlines():
                                if not line or line.startswith(("#", "^")):
                                    continue
                                parts = line.split(" ", 1)
                                if len(parts) == 2 and parts[1].strip() == ref_name:
                                    sha = parts[0].strip()
                                    if re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
                                        return sha.lower(), "git_checkout"
        except OSError:
            pass
        return None, "unknown"

    def _deployment_git_sha(self) -> str | None:
        """Return only a full or abbreviated hexadecimal commit identifier."""
        return self._deployment_git_sha_info()[0]

    def _recent_delivery_summary(self) -> dict[str, Any]:
        """Aggregate visible delivery badges without exposing event or profile identity."""
        if self.activity_events is None or self.visible_activity is None:
            return {"state": "unavailable", "events_with_outcomes": 0, "destinations": [], "recent_outcomes": []}
        try:
            recent = self.activity_events()[:200]
            visible = self.visible_activity(recent)
        except Exception:
            return {"state": "withheld", "events_with_outcomes": 0, "destinations": [], "recent_outcomes": []}

        allowed_trackers = {"trakt", "simkl", "anilist", "mal", "tmdb", "letterboxd"}
        allowed_states = {"success", "queued", "failed", "skipped", "partial", "deferred"}
        allowed_operations = {
            "media.play",
            "media.pause",
            "media.resume",
            "media.stop",
            "media.scrobble",
            "library.new",
            "media.rate",
            "scrobble_start",
            "scrobble_pause",
            "scrobble_stop",
            "playback_start",
            "playback_pause",
            "playback_stop",
            "playback_stopped",
            "mark_watched",
            "manual_start",
            "manual_scrobble",
            "unscrobble",
            "rate",
            "rating",
            "scrobble",
            "collection",
            "sync_collection",
            "sync_history",
            "sync_ratings",
            "sync_watchlist",
            "bypassed",
        }
        counts: Counter[tuple[str, str, str]] = Counter()
        event_ids: set[str] = set()
        recent_outcomes: list[dict[str, Any]] = []
        for event in visible:
            if not isinstance(event, dict):
                continue
            details = event.get("tracker_delivery_details")
            badges = event.get("tracker_delivery")
            if not isinstance(details, dict):
                details = {}
            if not isinstance(badges, dict):
                badges = {}
            destinations = sorted(key for key in set(details) | set(badges) if isinstance(key, str))
            for destination in destinations:
                scope = "household" if ":" in destination else "primary"
                tracker = destination.rsplit(":", 1)[-1].lower()
                if tracker == "myanimelist":
                    tracker = "mal"
                if tracker not in allowed_trackers:
                    continue
                detail = details.get(destination)
                state = detail.get("state") if isinstance(detail, dict) else badges.get(destination)
                if not isinstance(state, str) or state not in allowed_states:
                    continue
                counts[(tracker, scope, state)] += 1
                event_id = event.get("event_id")
                if isinstance(event_id, str):
                    event_ids.add(event_id)
                correlation_id = event.get("operation_id")
                if not isinstance(correlation_id, str) or not re.fullmatch(r"[a-fA-F0-9]{24}", correlation_id):
                    continue
                operation_candidate = event.get("action") or event.get("event")
                if isinstance(operation_candidate, str) and operation_candidate.startswith("rate ("):
                    operation_candidate = "rate"
                operation = (
                    operation_candidate
                    if isinstance(operation_candidate, str) and operation_candidate in allowed_operations
                    else "other"
                )
                outcome: dict[str, Any] = {
                    "correlation_id": correlation_id.lower(),
                    "operation": operation,
                    "tracker": tracker,
                    "scope": scope,
                    "outcome": state,
                }
                if isinstance(detail, dict):
                    category = detail.get("category")
                    if isinstance(category, str) and re.fullmatch(r"[a-z_]{1,48}", category):
                        outcome["category"] = category
                    status_code = detail.get("http_status")
                    if isinstance(status_code, int) and not isinstance(status_code, bool) and 100 <= status_code <= 599:
                        outcome["http_status"] = status_code
                    retryable = detail.get("retryable")
                    if isinstance(retryable, bool):
                        outcome["classified_retryable"] = retryable
                    retry_disposition = detail.get("retry_disposition")
                    if isinstance(retry_disposition, str) and retry_disposition in {
                        "none",
                        "automatic",
                        "confirm_history",
                    }:
                        outcome["retry_disposition"] = retry_disposition
                recent_outcomes.append(outcome)

        grouped: dict[tuple[str, str], Counter[str]] = {}
        for (tracker, scope, state), count in counts.items():
            grouped.setdefault((tracker, scope), Counter())[state] = count
        return {
            "state": "available",
            "events_with_outcomes": len(event_ids),
            "destinations": [
                {"tracker": tracker, "scope": scope, "outcomes": dict(sorted(outcomes.items()))}
                for (tracker, scope), outcomes in sorted(grouped.items())
            ],
            "recent_outcomes": recent_outcomes[:50],
        }

    def diagnostic_bundle(self) -> dict[str, Any]:
        """Build a read-only, strictly redacted, Incognito-filtered support bundle."""
        redact = self._build_bundle_redactor()
        permits_time = self.incognito_mgr.log_disclosure()
        generated_at = self.now(timezone.utc).isoformat()
        recovery_snapshot = self.recovery_health()
        self._scrub_incognito_recovery_errors(recovery_snapshot, permits_time)
        compatibility_check: dict[str, Any] = next(
            (item for item in recovery_snapshot.get("checks", []) if item.get("id") == "compatibility"),
            {},
        )
        compat_by_id = {
            row["id"]: {
                "observed_version": row.get("observed_version"),
                "current_version": row.get("current_version"),
                "status": row.get("status"),
            }
            for row in compatibility_check.get("compatibility_items", [])
            if isinstance(row, dict) and row.get("id")
        }
        rules = self.settings_mgr.get_rules_settings()
        notifications = self.notifier.get_status()
        configured_channels = [
            channel
            for channel in ("discord", "telegram", "ntfy", "pushover", "gotify", "matrix")
            if notifications.get(channel)
        ]

        is_docker = Path("/.dockerenv").exists() or bool(self.environment.get("CONTAINER"))
        log_entries = self.log_mgr.get_buffer_entries(lines=200) if self.log_mgr is not None else []
        raw_log_lines = [entry.get("line", "") for entry in log_entries if permits_time(entry.get("timestamp"))]
        plex_poll = self.plex_poll_status
        if not plex_poll:
            plex_poll_summary: dict[str, Any] = {"state": "not_sampled"}
        elif not (permits_time(plex_poll.get("started_at")) and permits_time(plex_poll.get("checked_at"))):
            plex_poll_summary = {"state": "withheld"}
        else:
            plex_poll_summary = {
                key: value
                for key, value in plex_poll.items()
                if key != "started_at" and (not key.startswith("last_") or permits_time(value))
            }
        simkl_outcomes = [
            {key: value for key, value in entry.items() if key != "started_at"}
            for entry in self.trackers.simkl.get_delivery_observations()
            if permits_time(entry["started_at"]) and permits_time(entry["observed_at"])
        ]

        queue_summary = self.queue_mgr.get_diagnostic_summary(
            max_errors=10,
            item_allowed=self.queue_item_allowed,
        )

        git_sha, git_sha_source = self._deployment_git_sha_info()
        sync_collection_info = self.settings_mgr.get_sync_collection_info()
        collection_policy_summary = (
            self.metrics_registry.get_collection_policy_summary()
            if self.metrics_registry is not None
            else {"totals": {}, "by_origin": {}}
        )
        notification_incidents = self.notifier.incident_store.summary(limit=25)
        completion_suppressions = (
            self.get_completion_suppressions()
            if self.get_completion_suppressions is not None
            else {"total_suppressed": 0, "counts": [], "recent": []}
        )

        def permits_epoch(ts: float) -> bool:
            return permits_time(datetime.fromtimestamp(ts, tz=timezone.utc).isoformat())

        manual_playback = (
            self.get_manual_playback_diagnostics(permits_epoch)
            if self.get_manual_playback_diagnostics is not None
            else {
                "schema_version": 3,
                "active_manual_counts": {},
                "earliest_due_at": None,
                "telemetry_counts": {},
                "recent_events": [],
            }
        )

        bundle: dict[str, Any] = {
            "bundle_version": 1,
            "generated_at": generated_at,
            "redaction_notice": {
                "included": [
                    "Application, Python, OS/runtime mode, build provenance, and local schema versions",
                    "Feature flags, effective collection setting source, server/tracker enablement, "
                    "and scrobble thresholds",
                    "Read-only setup and recovery check summary",
                    "Latest Plex playback poll state and aggregate outcomes",
                    "Sanitized duplicate-completion suppression counts and recent opaque viewing references "
                    "(excluding Incognito viewings)",
                    "Sanitized manual playback lifecycle counts and recent opaque correlation events "
                    "(excluding Incognito viewings, titles, IDs, and usernames)",
                    "Recent primary Simkl playback and history request outcomes with item confirmation status",
                    "Recent visible tracker delivery outcomes with opaque correlation IDs, status codes, "
                    "and retry classification",
                    "Collection policy enforcement counts by origin and redacted failure-alert incident state",
                    "Webhook auth rejection counts by endpoint",
                    "Local tracker token health summary (without usernames or URLs)",
                    "Offline queue status/event-type counts and redacted recent errors",
                    "Last 200 sanitized and Incognito-filtered application log lines",
                ],
                "excluded": [
                    "OAuth tokens, API keys, passwords, and WEBHOOK_SECRET",
                    "Server URLs, hostnames, IP addresses, and webhook URLs",
                    "Usernames, partner accounts, email addresses, and library names",
                    "Queue payloads, media titles in queue items or incidents, "
                    "and Incognito-protected viewings or logs",
                ],
            },
            "runtime": {
                "app_name": "Omniscrobble",
                "app_version": self.APP_VERSION,
                "git_sha": git_sha,
                "git_sha_source": git_sha_source,
                "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
                "os_system": platform.system(),
                "os_machine": platform.machine(),
                "runtime_mode": "docker" if is_docker else "host",
                "uptime": self.get_uptime_str(),
            },
            "schema_versions": {
                "queue_db": compat_by_id.get(
                    "offline_queue",
                    {"observed_version": None, "current_version": QUEUE_SCHEMA_VERSION, "status": "unknown"},
                ),
                "incognito_db": self._inspect_incognito_schema(),
                "notification_incidents_db": self.notifier.incident_store.schema_status(),
                "watch_lists_json": compat_by_id.get("watch_lists", {"status": "unknown"}),
                "settings_json": compat_by_id.get("settings", {"status": "unknown"}),
                "automation_rules_json": compat_by_id.get("automation_rules", {"status": "unknown"}),
                "dashboard_accounts_json": compat_by_id.get("dashboard_accounts", {"status": "unknown"}),
            },
            "feature_flags": {
                "servers": {
                    server: bool(self.settings_mgr.is_server_enabled(server)) for server in ("plex", "jellyfin", "emby")
                },
                "trackers": {
                    tracker: state == "active" for tracker, state in self.multi_tracker.tracker_states().items()
                },
                "scrobble_mode": str(
                    self.settings_mgr.get_scrobble_mode()
                    if hasattr(self.settings_mgr, "get_scrobble_mode")
                    else self.config.SCROBBLE_MODE
                ),
                "thresholds": {
                    "episode": rules.get("scrobble_threshold", self.config.EPISODE_SCROBBLE_THRESHOLD),
                    "movie": rules.get("movie_scrobble_threshold", self.config.MOVIE_SCROBBLE_THRESHOLD),
                    "min_duration_seconds": rules.get("min_duration_seconds", self.config.MIN_DURATION_SECONDS),
                },
                "multi_server_mirroring": bool(self.settings_mgr.is_multi_server_mirroring_enabled()),
                "sync_collection": bool(sync_collection_info["effective"]),
                "sync_collection_info": sync_collection_info,
                "backup_schedule_enabled": bool(self.settings_mgr.get_backup_schedule_settings().get("enabled", False)),
                "session_polling_enabled": bool(self.settings_mgr.get_session_polling_settings().get("enabled", False)),
                "webhook_secret_enabled": bool(self.config.WEBHOOK_SECRET),
                "allow_open_admin": bool(getattr(self.config, "ALLOW_OPEN_ADMIN", False)),
                "cookie_samesite": str(getattr(self.config, "COOKIE_SAMESITE", "lax") or "lax"),
                "allowed_users_configured": bool(
                    self.settings_mgr.get_allowed_users()
                    if hasattr(self.settings_mgr, "get_allowed_users")
                    else self.config.PLEX_ALLOWED_USERS
                ),
                "allowed_libraries_configured": bool(
                    self.settings_mgr.get_allowed_libraries()
                    if hasattr(self.settings_mgr, "get_allowed_libraries")
                    else self.config.ALLOWED_LIBRARIES
                ),
                "excluded_libraries_configured": bool(self.config.EXCLUDED_LIBRARIES or rules.get("ignore_libraries")),
                "configured_notification_channels": configured_channels,
            },
            "recovery_summary": recovery_snapshot,
            "plex_playback_poll": plex_poll_summary,
            "completion_suppressions": completion_suppressions,
            "manual_playback": manual_playback,
            "delivery_summary": self._recent_delivery_summary(),
            "collection_policy_summary": collection_policy_summary,
            "notification_incidents": notification_incidents,
            "simkl_delivery": {"destination_scope": "primary", "outcomes": simkl_outcomes},
            "webhook_auth_rejections": self.webhook_debugger.get_auth_rejection_summary(),
            "token_health": self._token_health_summary(),
            "offline_queue": queue_summary,
            "logs": {
                "source": "app_buffer",
                "line_count": len(raw_log_lines),
                "lines": raw_log_lines,
            },
        }

        def redact_strings(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: redact_strings(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return [redact_strings(item) for item in value]
            if isinstance(value, str):
                return redact(value)
            return value

        return cast(dict[str, Any], redact_strings(bundle))

    BETA_SELF_TEST_INTEGRATIONS: tuple[str, ...] = ("jellyfin", "emby", "anilist", "mal", "tmdb", "letterboxd")

    async def run_beta_self_test(
        self,
        integration: str = "all",
        *,
        test_media_server: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """Run strictly non-destructive, read-only smoke tests for Community Beta integrations."""
        target = str(integration or "all").strip().lower()
        if target != "all" and target not in self.BETA_SELF_TEST_INTEGRATIONS:
            raise ValueError(f"Unsupported beta self-test target: {integration}")

        targets = self.BETA_SELF_TEST_INTEGRATIONS if target == "all" else (target,)
        checked_at = self.now(timezone.utc).isoformat()
        results: list[dict[str, Any]] = []
        summary: Counter[str] = Counter()

        redact = self._build_bundle_redactor()

        def _redact_msg(msg: Any) -> str:
            return redact(str(msg or "")).strip()[:240]

        for name in targets:
            checks: list[dict[str, Any]] = []
            verdict = "not_configured"
            try:
                if name in {"jellyfin", "emby"}:
                    recon = self.settings_mgr.get_reconciliation_settings()
                    url = str(recon.get(f"{name}_url") or "").strip()
                    token = str(recon.get(f"{name}_token") or "").strip()
                    configured = bool(url and token)
                    checks.append(
                        {
                            "name": "configuration",
                            "status": "pass" if configured else "skip",
                            "detail": "URL and token configured." if configured else "Not configured.",
                        }
                    )
                    if configured and test_media_server is not None:
                        resp = await test_media_server(name)
                        connected = isinstance(resp, dict) and resp.get("status") == "connected"
                        checks.append(
                            {
                                "name": "auth_connection",
                                "status": "pass" if connected else "fail",
                                "detail": _redact_msg(
                                    resp.get("message")
                                    or resp.get("server_name")
                                    or ("Connected." if connected else "Failed.")
                                )
                                if isinstance(resp, dict)
                                else "Unexpected response.",
                            }
                        )
                        has_meta = isinstance(resp, dict) and bool(
                            resp.get("server_name") or resp.get("version") or resp.get("status") == "connected"
                        )
                        checks.append(
                            {
                                "name": "metadata_read",
                                "status": "pass" if has_meta else "fail",
                                "detail": "Server identity readable." if has_meta else "No server metadata returned.",
                            }
                        )
                        verdict = "verified_ready" if (connected and has_meta) else "failed"
                    elif configured:
                        verdict = "partial"
                elif name in {"anilist", "mal", "tmdb"}:
                    client = getattr(self.trackers, name, None)
                    enabled = (
                        bool(client.is_enabled())
                        if (client is not None and hasattr(client, "is_enabled"))
                        else bool(self.settings_mgr.is_tracker_enabled(name))
                    )
                    authenticated = bool(
                        client is not None and hasattr(client, "is_authenticated") and client.is_authenticated()
                    )
                    has_cfg = bool(
                        client is not None
                        and callable(getattr(client, "is_configured", None))
                        and client.is_configured()
                    )
                    configured = bool(
                        client is not None
                        and (
                            has_cfg
                            or authenticated
                            or getattr(client, "effective_client_id", "")
                            or getattr(client, "effective_api_key", "")
                        )
                    )
                    checks.append(
                        {
                            "name": "configuration",
                            "status": "pass" if configured else "skip",
                            "detail": (
                                f"Enabled={enabled}, authenticated={authenticated}."
                                if configured
                                else "Not configured."
                            ),
                        }
                    )
                    if configured and client is not None and hasattr(client, "check_connection"):
                        status_data = await client.check_connection()
                        ok = isinstance(status_data, dict) and bool(
                            status_data.get("authenticated")
                            or status_data.get("connected")
                            or status_data.get("status") in {"connected", "ok", "authenticated"}
                        )
                        checks.append(
                            {
                                "name": "auth_connection",
                                "status": "pass" if ok else "fail",
                                "detail": _redact_msg(
                                    status_data.get("message")
                                    or status_data.get("error")
                                    or ("Authenticated read passed." if ok else "Connection check failed.")
                                )
                                if isinstance(status_data, dict)
                                else "Unexpected response.",
                            }
                        )
                        meta_ok = isinstance(status_data, dict) and bool(
                            status_data.get("username") or status_data.get("user") or status_data.get("user_name") or ok
                        )
                        checks.append(
                            {
                                "name": "metadata_read",
                                "status": "pass" if meta_ok else "fail",
                                "detail": "Profile metadata readable." if meta_ok else "No profile metadata returned.",
                            }
                        )
                        verdict = "verified_ready" if (ok and meta_ok) else "failed"
                    elif configured:
                        verdict = "partial"
                elif name == "letterboxd":
                    lb = getattr(self.trackers, "letterboxd", None)
                    local_diary = bool(
                        hasattr(self.settings_mgr, "is_letterboxd_local_diary_enabled")
                        and self.settings_mgr.is_letterboxd_local_diary_enabled()
                    )
                    configured = lb is not None and (bool(lb.is_enabled()) or local_diary)
                    checks.append(
                        {
                            "name": "configuration",
                            "status": "pass" if configured else "skip",
                            "detail": (
                                f"Enabled={bool(lb.is_enabled()) if lb else False}, local_diary={local_diary}."
                                if configured
                                else "Not configured."
                            ),
                        }
                    )
                    if configured and lb is not None:
                        entries = lb.get_diary_entries(limit=1)
                        checks.append(
                            {
                                "name": "auth_connection",
                                "status": "pass",
                                "detail": f"Local diary readable ({len(entries)} sample row(s)).",
                            }
                        )
                        csv_text = lb.generate_csv()
                        csv_ok = isinstance(csv_text, str) and "Title" in csv_text
                        checks.append(
                            {
                                "name": "metadata_read",
                                "status": "pass" if csv_ok else "fail",
                                "detail": "CSV export smoke test passed." if csv_ok else "CSV header missing.",
                            }
                        )
                        verdict = "verified_ready" if csv_ok else "failed"
            except Exception as exc:
                checks.append(
                    {
                        "name": "error",
                        "status": "fail",
                        "detail": _redact_msg(f"{type(exc).__name__}: {exc}"),
                    }
                )
                verdict = "failed"

            summary[verdict] += 1
            if verdict in {"verified_ready", "failed"}:
                try:
                    self.compatibility_mgr.record_integration_check(
                        name,
                        status="connected" if verdict == "verified_ready" else "failed",
                    )
                except Exception:
                    pass
            results.append({"integration": name, "verdict": verdict, "checks": checks})

        return {
            "checked_at": checked_at,
            "target": target,
            "summary": {
                "verified_ready": summary["verified_ready"],
                "partial": summary["partial"],
                "not_configured": summary["not_configured"],
                "failed": summary["failed"],
            },
            "results": results,
        }

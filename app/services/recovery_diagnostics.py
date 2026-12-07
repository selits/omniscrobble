"""Read-only operational health and configuration diagnostics over owned services."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from app.clients.sonarr_client import SonarrClient
    from app.config import Config
    from app.dependencies import TrackerClients
    from app.services.automation_rules import AutomationRulesManager
    from app.services.compatibility_manager import CompatibilityManager
    from app.services.dashboard_auth_manager import DashboardAuthManager
    from app.services.incognito_manager import IncognitoManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.notifier import Notifier
    from app.services.queue_manager import QueueManager
    from app.services.settings_manager import SettingsManager
    from app.services.token_health_monitor import TokenHealthMonitor
    from app.services.user_manager import UserClientManager
    from app.services.watch_list_manager import WatchListManager
    from app.services.webhook_debugger import WebhookDebugger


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
    worker_states: Mapping[str, Mapping[str, Any]] | None = None
    dispatch_state: Mapping[str, Any] | None = None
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
            "allowed_users": self.config.PLEX_ALLOWED_USERS or "all",
            "allowed_libraries": self.config.ALLOWED_LIBRARIES or "all",
            "excluded_libraries": self.config.EXCLUDED_LIBRARIES or "none",
            "sync_collection": self.config.SYNC_COLLECTION,
            "scrobble_mode": self.config.SCROBBLE_MODE,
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
            "queue": {
                "pending": None if self.queue_mgr._future_schema_version else self.queue_mgr.get_pending_count(),
                "status": "unsupported" if self.queue_mgr._future_schema_version else "supported",
            },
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
            "kitsu": ("api_token",),
            "letterboxd": ("username",),
            "serializd": ("token", "username"),
            "mdblist": ("api_key",),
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
        queue_unavailable = self.queue_mgr._future_schema_version is not None
        queue_counts = {} if queue_unavailable else self.queue_mgr.get_all_count()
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
            "Kitsu": self.trackers.kitsu,
            "Letterboxd": self.trackers.letterboxd,
            "Serializd": self.trackers.serializd,
            "MDBList": self.trackers.mdblist,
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
                if queue_unavailable
                else "warning"
                if queue_counts.get("failed", 0)
                else "healthy",
                "summary": "Queue access is disabled: its schema is newer than this application supports."
                if queue_unavailable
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
            return float(max(60, self.config.ARR_WATCHLIST_INTERVAL) * 5)
        if worker == "cloud_sync":
            interval = max(1, getattr(self.config, "BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS", 24))
            return float(interval * 3600 * 5)
        # Reverse sync can intentionally wait indefinitely for a settings update.
        return None

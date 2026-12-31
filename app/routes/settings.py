"""Settings Hub, notification-test and digest HTTP handlers."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool

from app.services.connection_target import ConnectionTargetError
from app.services.url_resolver import ExternalUrlError, normalize_external_url

if TYPE_CHECKING:
    from app.clients.mal_client import MyAnimeListClient
    from app.clients.simkl_client import SimklClient
    from app.clients.tmdb_client import TMDbClient
    from app.clients.trakt_client import TraktClient
    from app.config import Config
    from app.services.arr_bridge import ArrBridgeManager
    from app.services.digest_manager import DigestManager
    from app.services.log_manager import LogManager
    from app.services.notifier import Notifier
    from app.services.reverse_sync_manager import ReverseSyncManager
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager


class SettingsToggleRequest(BaseModel):
    category: str  # "servers" or "trackers"
    key: str  # "plex", "jellyfin", "emby", "trakt", "simkl", "anilist", "mal"
    enabled: bool


class SettingsUpdateRequest(BaseModel):
    external_url: Optional[str] = None
    servers: Optional[dict[str, bool]] = None
    trackers: Optional[dict[str, bool]] = None
    letterboxd_local_diary: Optional[bool] = None
    credentials: Optional[dict[str, dict[str, Any]]] = None
    reconciliation: Optional[dict[str, Any]] = None
    arr: Optional[dict[str, Any]] = None
    rules: Optional[dict[str, Any]] = None
    notifications: Optional[dict[str, Any]] = None
    backup_schedule: Optional[dict[str, Any]] = None
    keep_safe: Optional[dict[str, Any]] = None
    primary_tracker: Optional[str] = None
    post_watch_hygiene: Optional[dict[str, Any]] = None
    session_polling: Optional[dict[str, Any]] = None
    logs: Optional[dict[str, int]] = None
    multi_server_mirroring: Optional[bool] = None
    sync_collection: Optional[StrictBool] = None
    backup_retention_count: Optional[int] = None
    anime_auto_detect: Optional[StrictBool] = None
    background_cloud_sync_interval_hours: Optional[int] = None
    max_event_history: Optional[int] = None

    model_config = {"extra": "ignore"}


class NotificationTestRequest(BaseModel):
    channel: str
    discord_webhook_url: Optional[str] = None
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    ntfy_url: Optional[str] = None
    ntfy_auth_token: Optional[str] = None
    pushover_user_key: Optional[str] = None
    pushover_api_token: Optional[str] = None
    gotify_url: Optional[str] = None
    gotify_token: Optional[str] = None
    gotify_priority: Optional[int] = None
    matrix_homeserver_url: Optional[str] = None
    matrix_access_token: Optional[str] = None
    matrix_room_id: Optional[str] = None


class NotificationRoutePreviewRequest(BaseModel):
    event: str
    category: Optional[str] = None
    tracker: Optional[str] = None
    dry_run: bool = False
    is_terminal: bool = True

    model_config = {"extra": "ignore"}


def _demo_settings_payload() -> dict[str, Any]:
    return {
        "servers": {"plex": True, "jellyfin": False, "emby": False, "tautulli": False},
        "trackers": {
            "trakt": True,
            "simkl": True,
            "anilist": True,
            "mal": True,
            "tmdb": False,
            "letterboxd": True,
        },
        "tracker_states": {
            "trakt": "active",
            "simkl": "active",
            "anilist": "active",
            "mal": "active",
            "tmdb": "unconfigured",
            "letterboxd": "active",
        },
        "letterboxd_local_diary": True,
        "multi_server_mirroring": False,
        "backup_schedule": {"enabled": False, "interval_hours": 24},
        "keep_safe": {
            "enabled": False,
            "label": "keep",
            "source_type": "",
            "list_slug": "",
            "list_username": "",
            "mdblist_url": "",
            "sync_time": "02:45",
            "sync_timezone": "UTC",
        },
        "primary_tracker": "auto",
        "post_watch_hygiene": {
            "unmonitor_radarr_on_watch": False,
            "unmonitor_sonarr_ended_on_watch": False,
            "radarr_watched_tag": "",
            "sonarr_watched_tag": "",
        },
        "backup_retention_count": 5,
        "session_polling": {
            "enabled": False,
            "interval_seconds": 20,
            "servers": {"plex": True, "jellyfin": True, "emby": True},
        },
        "sync_collection": True,
        "sync_collection_info": {
            "override": None,
            "environment": True,
            "effective": True,
            "source": "environment",
        },
        "anime_auto_detect": True,
        "background_cloud_sync_interval_hours": 24,
        "max_event_history": 100,
    }


def _demo_rules_payload() -> dict[str, Any]:
    return {
        "scrobble_threshold": 80,
        "movie_scrobble_threshold": 90,
        "min_duration_seconds": 300,
        "apply_min_duration_to_episodes": False,
        "ignore_libraries": [],
        "ignore_path_patterns": [],
        "scrobble_mode": "scrobble",
        "allowed_users": [],
        "allowed_libraries": [],
    }


@dataclass(kw_only=True)
class SettingsHandlers:
    config: type[Config]
    settings_mgr: SettingsManager
    trakt: TraktClient
    simkl: SimklClient
    mal: MyAnimeListClient
    tmdb: TMDbClient
    tracker_states: Callable[[], dict[str, str]]
    user_mgr: UserClientManager
    log_mgr: LogManager
    reverse_sync_mgr: ReverseSyncManager
    reverse_sync_config_updated: asyncio.Event
    backup_schedule_config_updated: asyncio.Event | None = None
    session_polling_config_updated: asyncio.Event | None = None
    arr_watchlist_config_updated: asyncio.Event | None = None
    cloud_sync_config_updated: asyncio.Event | None = None
    on_max_event_history_changed: Callable[[], None] | None = None
    arr_bridge: ArrBridgeManager
    notifier: Notifier
    digest_mgr: DigestManager
    is_admin_request: Callable[[Request], bool]
    invalidate_arr_acquisition_config_cache: Callable[[], None]
    run_keep_safe_sync: Optional[Callable[[], Awaitable[dict[str, Any]]]] = None
    scrobble_stats: Optional[dict[str, int]] = None

    def get_settings_endpoint(self, request: Request) -> dict[str, Any]:
        """Retrieve current runtime enablement settings for servers and trackers."""
        if request and request.query_params.get("demo") == "true":
            demo_s = _demo_settings_payload()
            return {
                "status": "success",
                "settings": demo_s,
                **demo_s,
            }
        all_s = self.settings_mgr.get_all_settings()
        if not self.is_admin_request(request):
            # Public dashboard views only need feature enablement flags. Keep private
            # server URLs, usernames, routing rules, and credential metadata private.
            all_s = {
                "servers": all_s.get("servers", {}),
                "trackers": all_s.get("trackers", {}),
                "multi_server_mirroring": all_s.get("multi_server_mirroring", False),
            }
        else:
            all_s["notification_profiles"] = self.settings_mgr.get_allowed_users()
            all_s["tracker_states"] = self.tracker_states()
        return {
            "status": "success",
            "settings": all_s,
            **all_s,
        }

    def update_settings_endpoint(self, payload: SettingsUpdateRequest, request: Request) -> dict[str, Any]:
        """Update runtime settings, tracker credentials, reconciliation, or arr settings."""
        if request and request.query_params.get("demo") == "true":
            return {"status": "success", "settings": _demo_settings_payload()}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        data = payload.model_dump(exclude_unset=True)
        if "external_url" in data:
            try:
                normalize_external_url(data["external_url"])
            except ExternalUrlError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            updated = self.settings_mgr.update_all_settings(data)
        except ConnectionTargetError:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not payload.arr and {"servers", "trackers", "credentials", "reconciliation"}.intersection(data):
            self.arr_bridge.invalidate_public_status()

        # Dynamic in-memory reconfiguration
        if payload.credentials:
            if "trakt" in payload.credentials:
                trakt_creds = self.settings_mgr.get_tracker_credentials("trakt", mask=False)
                self.trakt.update_credentials(
                    client_id=trakt_creds.get("client_id"), client_secret=trakt_creds.get("client_secret")
                )
                self.user_mgr.update_credentials(
                    client_id=trakt_creds.get("client_id"), client_secret=trakt_creds.get("client_secret")
                )
            if "simkl" in payload.credentials:
                simkl_creds = self.settings_mgr.get_tracker_credentials("simkl", mask=False)
                self.simkl.update_credentials(
                    client_id=simkl_creds.get("client_id"), client_secret=simkl_creds.get("client_secret")
                )
            if "mal" in payload.credentials:
                mal_creds = self.settings_mgr.get_tracker_credentials("mal", mask=False)
                self.mal.update_credentials(
                    client_id=mal_creds.get("client_id"), client_secret=mal_creds.get("client_secret")
                )
            if "tmdb" in payload.credentials:
                tmdb_creds = self.settings_mgr.get_tracker_credentials("tmdb", mask=False)
                self.tmdb.update_credentials(
                    api_key=tmdb_creds["api_key"],
                    access_token=tmdb_creds["access_token"],
                    session_id=tmdb_creds["session_id"],
                )

        if payload.logs is not None:
            try:
                archive = self.settings_mgr.get_log_archive_settings()
                self.log_mgr.reconfigure_archive(
                    max_bytes=archive["max_bytes"],
                    backup_count=archive["backup_count"],
                )
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        if payload.reconciliation:
            raw_recon = self.settings_mgr.get_reconciliation_settings(mask_token=False)
            self.reverse_sync_mgr.update_config(
                server=raw_recon.get("server_type"),
                plex_url=raw_recon.get("plex_url"),
                plex_token=raw_recon.get("plex_token"),
                jellyfin_url=raw_recon.get("jellyfin_url"),
                jellyfin_token=raw_recon.get("jellyfin_token"),
                jellyfin_user_id=raw_recon.get("jellyfin_user_id"),
                emby_url=raw_recon.get("emby_url"),
                emby_token=raw_recon.get("emby_token"),
                emby_user_id=raw_recon.get("emby_user_id"),
            )
            self.reverse_sync_config_updated.set()

        if payload.backup_schedule is not None and self.backup_schedule_config_updated is not None:
            self.backup_schedule_config_updated.set()

        if self.session_polling_config_updated is not None and (
            payload.session_polling is not None or payload.reconciliation is not None or payload.servers is not None
        ):
            self.session_polling_config_updated.set()

        if payload.arr is not None and self.arr_watchlist_config_updated is not None:
            self.arr_watchlist_config_updated.set()

        if "background_cloud_sync_interval_hours" in data and self.cloud_sync_config_updated is not None:
            self.cloud_sync_config_updated.set()

        if "max_event_history" in data and self.on_max_event_history_changed is not None:
            self.on_max_event_history_changed()

        if payload.arr:
            arr_cfg = self.settings_mgr.get_arr_settings(mask=False)
            self.arr_bridge.update_config(
                sonarr_url=arr_cfg.get("sonarr_url"),
                sonarr_api_key=arr_cfg.get("sonarr_api_key"),
                radarr_url=arr_cfg.get("radarr_url"),
                radarr_api_key=arr_cfg.get("radarr_api_key"),
                overseerr_url=arr_cfg.get("overseerr_url"),
                overseerr_api_key=arr_cfg.get("overseerr_api_key"),
            )
            self.invalidate_arr_acquisition_config_cache()

        updated["tracker_states"] = self.tracker_states()
        return {"status": "success", "settings": updated}

    def save_all_settings_alias(self, payload: SettingsUpdateRequest, request: Request) -> dict[str, Any]:
        """Atomically save all Settings Hub configurations to data/settings.json."""
        return self.update_settings_endpoint(payload, request)

    def get_rules_endpoint(self, request: Request) -> dict[str, Any]:
        """Retrieve current dynamic scrobble rules and filters configuration."""
        if request and request.query_params.get("demo") == "true":
            return {"status": "success", "rules": _demo_rules_payload()}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return {
            "status": "success",
            "rules": self.settings_mgr.get_rules_settings(),
        }

    def update_rules_endpoint(self, payload: dict[str, Any], request: Request) -> dict[str, Any]:
        """Update dynamic scrobble rules and filters configuration."""
        if request and request.query_params.get("demo") == "true":
            return {"status": "success", "rules": _demo_rules_payload()}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        updated = self.settings_mgr.update_rules_settings(payload)
        return {"status": "success", "rules": updated}

    def toggle_setting_endpoint(self, payload: SettingsToggleRequest, request: Request) -> dict[str, Any]:
        """Toggle enablement state for a media server or tracker dynamically."""
        if request and request.query_params.get("demo") == "true":
            return {"status": "success", "settings": _demo_settings_payload()}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        cat = payload.category.lower().strip()
        k = payload.key.lower().strip()
        if cat in ("servers", "server"):
            updated = self.settings_mgr.set_server_enabled(k, payload.enabled)
        elif cat in ("trackers", "tracker"):
            updated = self.settings_mgr.set_tracker_enabled(k, payload.enabled)
        else:
            raise HTTPException(status_code=400, detail=f"Invalid category '{payload.category}'")

        self.arr_bridge.invalidate_public_status()
        updated["tracker_states"] = self.tracker_states()
        return {"status": "success", "category": cat, "key": k, "enabled": payload.enabled, "settings": updated}

    async def test_notification_endpoint(
        self, payload: NotificationTestRequest, request: Request
    ) -> dict[str, Any] | JSONResponse:
        """Send an immediate test alert to verify notification channel setup."""
        if request and request.query_params.get("demo") == "true":
            return {
                "status": "success",
                "success": True,
                "message": f"Demo Mode: Test notification dispatched successfully to {payload.channel.capitalize()}!",
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        success, msg = await self.notifier.send_test_notification(
            channel=payload.channel,
            discord_webhook_url=payload.discord_webhook_url,
            telegram_bot_token=payload.telegram_bot_token,
            telegram_chat_id=payload.telegram_chat_id,
            ntfy_url=payload.ntfy_url,
            ntfy_auth_token=payload.ntfy_auth_token,
            pushover_user_key=payload.pushover_user_key,
            pushover_api_token=payload.pushover_api_token,
            gotify_url=payload.gotify_url,
            gotify_token=payload.gotify_token,
            gotify_priority=payload.gotify_priority,
            matrix_homeserver_url=payload.matrix_homeserver_url,
            matrix_access_token=payload.matrix_access_token,
            matrix_room_id=payload.matrix_room_id,
        )
        if not success:
            return JSONResponse(status_code=400, content={"status": "error", "success": False, "message": msg})
        return {"status": "success", "success": True, "message": msg}

    async def preview_notification_route_endpoint(
        self, payload: NotificationRoutePreviewRequest, request: Request
    ) -> dict[str, Any]:
        """Send a sample alert through one saved event route without creating a media event."""
        from app.services.failure_alerts import FailureAlertContext, format_failure_alert_message
        from app.services.settings_domains import (
            FAILURE_ALERT_CATEGORIES,
            FAILURE_TRACKERS,
            NOTIFICATION_ROUTE_EVENTS,
        )

        is_failure_policy_preview = payload.event == "failure" and (
            payload.dry_run or payload.category is not None or payload.tracker is not None
        )
        if request.query_params.get("demo") == "true":
            if is_failure_policy_preview:
                cat = payload.category if payload.category in FAILURE_ALERT_CATEGORIES else "watch_history"
                trk = payload.tracker if payload.tracker in FAILURE_TRACKERS else "trakt"
                return {
                    "status": "success",
                    "success": True,
                    "dry_run": payload.dry_run,
                    "preview": {
                        "category": cat,
                        "tracker": trk,
                        "effective_mode": "first_incident" if cat == "collection_quota" else "terminal_only",
                        "would_send": cat != "realtime_playback",
                        "reason": "Demo policy preview.",
                        "destinations": ["discord"],
                        "severity": "normal",
                        "cooldown_summary": "Demo mode policy evaluation.",
                    },
                    "message": "Demo failure policy evaluated.",
                }
            return {"status": "success", "success": True, "message": "Demo route preview delivered."}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        if payload.event not in NOTIFICATION_ROUTE_EVENTS:
            raise HTTPException(status_code=400, detail="Unknown notification event")

        if is_failure_policy_preview:
            cat = payload.category or "watch_history"
            if cat not in FAILURE_ALERT_CATEGORIES:
                raise HTTPException(status_code=400, detail="Unknown failure alert category")
            trk_raw = (payload.tracker or "trakt").lower().strip()
            trk = "mal" if trk_raw == "myanimelist" else trk_raw
            if trk not in FAILURE_TRACKERS:
                raise HTTPException(status_code=400, detail="Unknown failure alert tracker")
            preview = self.notifier.preview_failure_policy(
                category=cat,
                tracker=trk,
                is_terminal=payload.is_terminal,
            )
            if payload.dry_run:
                return {
                    "status": "success",
                    "success": bool(preview["would_send"]),
                    "dry_run": True,
                    "preview": preview,
                    "message": preview["reason"],
                }
            if not preview["would_send"]:
                return {
                    "status": "warning",
                    "success": False,
                    "dry_run": False,
                    "preview": preview,
                    "message": f"Sample suppressed: {preview['reason']}",
                }
            sample_ctx = FailureAlertContext(
                category=cat,  # type: ignore[arg-type]
                tracker=trk,
                tracker_label=trk.upper() if trk == "tmdb" else ("MyAnimeList" if trk == "mal" else trk.capitalize()),
                account_scope="primary",
                is_household=(cat == "cowatch"),
                operation_kind=(
                    "collection"
                    if cat in {"collection_quota", "collection_failure"}
                    else (
                        "realtime_playback"
                        if cat == "realtime_playback"
                        else ("reconciliation" if cat == "reconciliation" else "watch_history")
                    )
                ),
                reason_code="collection_limit_reached" if cat == "collection_quota" else "permanent",
                outcome="failed",
                retry_disposition="none" if payload.is_terminal else "automatic",
                is_terminal=payload.is_terminal,
                operation_id=None,
                item_fingerprint="sample",
                display_title="Sample Title",
            )
            title, message = format_failure_alert_message(
                sample_ctx,
                action_url=self.notifier._safe_action_url(),
                is_sample=True,
            )
            delivered = await self.notifier.send_operational_notification(
                "failure",
                title,
                message,
                severity=preview["severity"],
            )
            return {
                "status": "success" if delivered else "warning",
                "success": delivered,
                "dry_run": False,
                "preview": preview,
                "message": "Sample failure alert delivered."
                if delivered
                else "No configured selected channel accepted the sample.",
            }

        delivered = await self.notifier.send_operational_notification(
            payload.event,
            f"Omniscrobble route preview: {payload.event.replace('_', ' ').title()}",
            "Sample notification. This preview used the saved destinations and severity for this event.",
            severity="normal",
        )
        return {
            "status": "success" if delivered else "warning",
            "success": delivered,
            "message": "Route preview delivered."
            if delivered
            else "No configured selected channel accepted the route preview.",
        }

    def get_notification_incidents_endpoint(self, request: Request) -> dict[str, Any]:
        """List redacted failure-alert incident deduplication status for admins."""
        if request.query_params.get("demo") == "true":
            return {
                "status": "success",
                "open_count": 0,
                "total_suppressed": 0,
                "last_notified_at": None,
                "incidents": [],
                "store_status": "demo",
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return {"status": "success", **self.notifier.incident_store.summary(limit=50)}

    def reset_notification_incident_endpoint(self, incident_key: str, request: Request) -> dict[str, Any]:
        """Resolve and reset one failure-alert incident so future occurrences can alert again."""
        if request.query_params.get("demo") == "true":
            return {"status": "success", "reset": True, "incident_key": incident_key}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if not self.notifier.incident_store.reset_incident(incident_key):
            raise HTTPException(status_code=404, detail="Incident not found")
        return {"status": "success", "reset": True, "incident_key": incident_key}

    async def trigger_weekly_digest_endpoint(
        self,
        request: Request,
        days: int = 7,
        profile: Optional[str] = None,
    ) -> dict[str, Any]:
        """Trigger an immediate dispatch of the weekly or custom-window activity digest."""
        if not (1 <= days <= 366):
            raise HTTPException(status_code=400, detail="days must be between 1 and 366.")
        is_demo = request.query_params.get("demo") == "true"
        sanitized_profile = re.sub(r"[\r\n\t]+", " ", str(profile)).strip()[:64] if profile else None
        if is_demo:
            if days == 7 and not sanitized_profile:
                return await self.digest_mgr.send_digest(demo=True)
            return await self.digest_mgr.send_digest(demo=True, days=days, profile_username=sanitized_profile)
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        clean_profile: Optional[str] = None
        if sanitized_profile:
            allowed_users = self.settings_mgr.get_allowed_users()
            configured = {name.casefold(): name for name in allowed_users}
            if configured and sanitized_profile.casefold() not in configured:
                raise HTTPException(status_code=400, detail="profile must be one of the configured media profiles.")
            clean_profile = (
                configured.get(sanitized_profile.casefold(), sanitized_profile) if configured else sanitized_profile
            )
        return await self.digest_mgr.send_digest(days=days, profile_username=clean_profile)

    def get_onboarding_status(self, request: Request) -> dict[str, Any]:
        """Return first-run onboarding checklist status (admin-only)."""
        if request.query_params.get("demo") == "true":
            return {
                "needs_setup": False,
                "steps": {"server_ready": True, "tracker_ready": True, "webhook_tested": True},
                "enabled_servers": ["plex"],
                "primary_tracker": "trakt",
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        enabled_servers = [k for k in ("plex", "jellyfin", "emby") if self.settings_mgr.is_server_enabled(k)]
        server_ready = bool(enabled_servers)
        tracker_ready = any(v == "active" for v in self.tracker_states().values())
        webhook_tested = bool((self.scrobble_stats or {}).get("total", 0) > 0)
        return {
            "needs_setup": not (server_ready and tracker_ready),
            "steps": {
                "server_ready": server_ready,
                "tracker_ready": tracker_ready,
                "webhook_tested": webhook_tested,
            },
            "enabled_servers": enabled_servers,
            "primary_tracker": self.settings_mgr.get_primary_tracker(),
        }

    async def trigger_keep_safe_sync_endpoint(self, request: Request) -> dict[str, Any]:
        """Trigger an immediate Keep-Safe Plex label sync."""
        if request.query_params.get("demo") == "true":
            return {
                "status": "ok",
                "label": "keep",
                "list_count": 3,
                "matched": 3,
                "added": 1,
                "removed": 0,
                "errors": 0,
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if self.run_keep_safe_sync is None:
            return {"status": "skipped", "reason": "Keep-safe sync is unavailable."}
        return await self.run_keep_safe_sync()


_ROUTES = (
    ("/api/settings", "get_settings_endpoint", ["GET"]),
    ("/api/settings", "update_settings_endpoint", ["PUT"]),
    ("/api/settings", "update_settings_endpoint", ["POST"]),
    ("/api/notifications/test", "test_notification_endpoint", ["POST"]),
    ("/api/notifications/preview-route", "preview_notification_route_endpoint", ["POST"]),
    ("/api/notifications/incidents", "get_notification_incidents_endpoint", ["GET"]),
    ("/api/notifications/incidents/{incident_key}/reset", "reset_notification_incident_endpoint", ["POST"]),
    ("/api/notifications/digest", "trigger_weekly_digest_endpoint", ["POST"]),
    ("/api/keep-safe/sync", "trigger_keep_safe_sync_endpoint", ["POST"]),
    ("/api/settings/save-all", "save_all_settings_alias", ["POST"]),
    ("/api/settings/rules", "get_rules_endpoint", ["GET"]),
    ("/api/settings/rules", "update_rules_endpoint", ["POST"]),
    ("/api/settings/toggle", "toggle_setting_endpoint", ["POST"]),
    ("/api/onboarding/status", "get_onboarding_status", ["GET"]),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    required = {name for _, name, _ in _ROUTES}
    missing = sorted(required - handlers.keys())
    if missing:
        raise ValueError(f"Missing settings route handlers: {', '.join(missing)}")
    router = APIRouter()
    for path, name, methods in _ROUTES:
        router.add_api_route(path, handlers[name], methods=methods, name=name, response_model=None)
    return router

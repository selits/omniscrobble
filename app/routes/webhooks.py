"""Webhook setup, collection ingestion, inspection and replay HTTP handlers."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, Protocol

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.clients.sonarr_client import parse_radarr_webhook, parse_sonarr_webhook
from app.emby_parser import parse_emby_webhook
from app.jellyfin_parser import parse_jellyfin_webhook
from app.plex_parser import ParsedMedia, parse_plex_webhook
from app.routes.ingestion import ProcessMediaEvent, StandaloneScrobblePayload
from app.services.decision_trace import (
    build_base_trace,
    build_delivery_step,
    capture_decision_trace,
    make_trace_step,
)
from app.services.eligibility import OBSERVATION_EXCLUDED_REASON, EligibilityPolicy, send_with_eligibility
from app.services.log_manager import sanitize_credentials, sanitize_diagnostic_data
from app.services.media_events import EventLog
from app.services.result_normalizer import DeliveryState, delivery_outcome
from app.tautulli_parser import parse_tautulli_webhook

if TYPE_CHECKING:
    from app.clients.trakt_client import TraktClient
    from app.config import Config
    from app.metrics import MetricsRegistry
    from app.services.demo_manager import DemoManager
    from app.services.household_manager import HouseholdManager
    from app.services.notifier import Notifier
    from app.services.queue_manager import QueueManager
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager
    from app.services.webhook_debugger import WebhookDebugger


class CowatchSync(Protocol):
    def __call__(self, parsed: ParsedMedia, action: str, *, targets: list[str]) -> Coroutine[Any, Any, Any]: ...


class TestWebhookRequest(BaseModel):
    event: str = "media.scrobble"
    media_type: str = "episode"
    title: str = "Synthetic Test Title"
    show_title: Optional[str] = "Synthetic Test Show"
    season: Optional[int] = 1
    episode: Optional[int] = 1
    year: Optional[int] = 2025
    progress: float = 100.0
    execute_trakt: bool = False
    library_section_title: Optional[str] = None
    file_path: Optional[str] = None


class ReplayWebhookRequest(BaseModel):
    source: str = Field(..., description="Source format: plex, jellyfin, emby, tautulli, radarr, sonarr, or standalone")
    payload: dict[str, Any] = Field(..., description="Raw JSON webhook payload")
    dispatch: bool = Field(
        False,
        description=(
            "If True, dispatches to actual scrobbler / multi_"
            "tracker pipeline; if False, only performs parser"
            " dry-run simulation"
        ),
    )


@dataclass(kw_only=True)
class WebhookHandlers:
    config: type[Config]
    settings_mgr: SettingsManager
    queue_mgr: QueueManager
    user_mgr: UserClientManager
    trakt: TraktClient
    notifier: Notifier
    cowatch_mgr: HouseholdManager
    demo_mgr: DemoManager
    webhook_debugger: WebhookDebugger
    metrics_registry: MetricsRegistry
    scrobble_stats: dict[str, int]
    logger: logging.Logger
    is_admin_request: Callable[[Request], bool]
    verify_webhook_token: Callable[[Request, str], None]
    get_effective_excluded_libraries: Callable[[], list[str]]
    is_temporary_error: Callable[[dict[str, Any]], bool]
    create_task: Callable[[Coroutine[Any, Any, Any]], asyncio.Task[Any]]
    log_event: EventLog
    process_media_event: ProcessMediaEvent
    execute_cowatch_sync: CowatchSync
    observation_policy: EligibilityPolicy | None = None
    on_arr_watch_list_event: Callable[[str, str, ParsedMedia], list[dict[str, str]]] | None = None

    def get_webhook_info(self) -> dict[str, Any]:
        """Friendly information endpoint when /webhook is visited in a browser (HTTP GET)."""
        return {
            "status": "online",
            "message": "Plex Webhook endpoint is active and waiting for HTTP POST events from Plex Media Server.",
            "dashboard_url": "/",
        }

    def jellyfin_info(self) -> dict[str, Any]:
        """Information endpoint for Jellyfin Webhook plugin integration."""
        return {
            "status": "online",
            "service": "Omniscrobble Jellyfin Webhook Handler",
            "method": "POST",
            "instructions": (
                "In Jellyfin, install the Webhook plugin and conf"
                "igure a Generic Webhook targeting this endpoint "
                "(e.g. /webhook/jellyfin or /webhook/jellyfin?tok"
                "en=...)."
            ),
        }

    def tautulli_info(self) -> dict[str, Any]:
        return {
            "service": "omniscrobble (Tautulli Webhook Listener)",
            "status": "online",
            "methods": ["POST"],
            "note": (
                "Configure a Tautulli Webhook Notification Agent to send HTTP POST JSON payloads here "
                "(e.g. /webhook/tautulli or /webhook/tautulli?token=...)."
            ),
        }

    def emby_info(self) -> dict[str, Any]:
        """Information endpoint for Emby Server Webhooks integration."""
        return {
            "status": "online",
            "service": "Omniscrobble Emby Webhook Handler",
            "method": "POST",
            "instructions": (
                "In Emby, go to Server Settings -> Webhooks -> Ad"
                "d Webhook and point the URL to this endpoint (e."
                "g. /webhook/emby or /webhook/emby?token=...)."
            ),
        }

    def standalone_scrobble_info(self) -> dict[str, Any]:
        """Information and contract specification for the Standalone Player Scrobble REST bridge."""
        return {
            "status": "online",
            "service": "Omniscrobble Standalone Player REST Bridge",
            "method": "POST",
            "description": (
                "Direct scrobbler endpoint for standalone video p"
                "layers (Infuse, Kodi, VLC, Stremio, MPV, etc.) w"
                "ithout requiring a media server."
            ),
            "payload_schema": {
                "title": "string (required)",
                "year": "integer (optional)",
                "progress": "float (0-100, optional, default: 0.0)",
                "action": "string ('play', 'pause', 'stop', 'scrobble', 'rate', optional, default: 'play')",
                "media_type": "string ('movie' or 'episode', optional, default: 'movie')",
                "show_title": "string (optional for episodes)",
                "season": "integer (optional for episodes)",
                "episode": "integer (optional for episodes)",
                "ids": "object (optional e.g. {'imdb': 'tt...', 'tmdb': '...', 'tvdb': '...'})",
                "player": "string (optional e.g. 'Infuse', 'Kodi', 'VLC', 'Stremio')",
                "user": "string (optional username)",
                "rating": "float (optional rating 1-10)",
            },
        }

    def sonarr_info(self) -> dict[str, Any]:
        """Friendly information endpoint for Sonarr webhook setup."""
        return {
            "status": "online",
            "service": "Sonarr Webhook Handler",
            "method": "POST",
            "instructions": (
                "In Sonarr, go to Settings -> Connect -> Add Webh"
                "ook and point the URL to this endpoint (e.g. /so"
                "narr or /sonarr?token=...)."
            ),
        }

    def radarr_info(self) -> dict[str, Any]:
        """Friendly information endpoint for Radarr webhook setup."""
        return {
            "status": "online",
            "service": "Radarr Webhook Handler",
            "method": "POST",
            "instructions": (
                "In Radarr, go to Settings -> Connect -> Add Webh"
                "ook and point the URL to this endpoint (e.g. /ra"
                "darr or /radarr?token=...)."
            ),
        }

    async def sonarr_webhook(self, request: Request) -> dict[str, Any]:
        """Receives webhooks from Sonarr for instant Trakt collection sync."""
        self.verify_webhook_token(request, "sonarr")

        try:
            payload = await request.json()
        except HTTPException:
            raise
        except Exception as e:
            self.logger.error(f"Failed to parse Sonarr JSON payload: {e}")
            self.metrics_registry.record_request("sonarr", 400)
            raise HTTPException(status_code=400, detail="Invalid JSON payload")

        debug_entry = self.webhook_debugger.record(
            source="sonarr",
            endpoint="/sonarr",
            payload=payload if isinstance(payload, dict) else {"raw": str(payload)},
            headers=dict(request.headers),
            status="processing",
        )

        event_type, trakt_payload, parsed = parse_sonarr_webhook(payload)

        if event_type == "test":
            self.logger.info("Received Sonarr test webhook - connection verified!")
            self.metrics_registry.record_request("sonarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status="test",
                reason="Connection verified",
                decision_trace=[
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "sonarr"),
                    make_trace_step("delivery", "pass", "Test webhook verified"),
                ],
            )
            return {"status": "success", "message": "Sonarr webhook received successfully"}

        if event_type in ("series_delete", "series_add") and parsed is not None:
            if not self.config.WEBHOOK_SECRET and not self.config.ALLOW_OPEN_ADMIN:
                reject_reason = "WEBHOOK_SECRET must be configured for Watch List webhook mutations"
                self.metrics_registry.record_request("sonarr", 401)
                self.webhook_debugger.update_status(
                    debug_entry["id"],
                    status="rejected",
                    reason=reject_reason,
                    decision_trace=[make_trace_step("auth", "fail", reject_reason)],
                )
                raise HTTPException(status_code=401, detail=reject_reason)
            try:
                affected = (
                    self.on_arr_watch_list_event("sonarr", event_type, parsed)
                    if self.on_arr_watch_list_event is not None
                    else []
                )
            except Exception as exc:
                self.logger.error(f"Error handling Sonarr watch-list event '{event_type}': {exc}")
                self.metrics_registry.record_request("sonarr", 500)
                self.webhook_debugger.update_status(
                    debug_entry["id"],
                    status="error",
                    reason=str(exc),
                    decision_trace=[
                        make_trace_step("auth", "pass"),
                        make_trace_step("server_enabled", "pass", "sonarr"),
                        make_trace_step("delivery", "fail", str(exc)),
                    ],
                )
                return {"status": "error", "error": str(exc)}
            action_name = "watch_list_remove" if event_type == "series_delete" else "watch_list_add"
            status_label = "processed" if affected else "ignored"
            reason = (
                f"Updated {len(affected)} watch list(s)"
                if affected
                else f"No matching watch lists opted in for '{event_type}'"
            )
            self.metrics_registry.record_request("sonarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status=status_label,
                reason=reason,
                decision_trace=[
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "sonarr"),
                    make_trace_step("delivery", "pass" if affected else "skip", reason),
                ],
            )
            return {
                "status": "success" if affected else "ignored",
                "event": parsed.event,
                "action": action_name,
                "updated_count": len(affected),
            }

        if event_type == "ignored" or not trakt_payload or not parsed:
            event_label = payload.get("eventType") if isinstance(payload, dict) else "unknown"
            self.metrics_registry.record_request("sonarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status="ignored",
                reason=f"Event '{event_label}' ignored",
                decision_trace=[
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "sonarr"),
                    make_trace_step("threshold", "skip", f"Event '{event_label}' ignored"),
                ],
            )
            return {"status": "ignored", "reason": f"Event '{event_label}' ignored"}

        if (
            event_type == "download"
            and parsed is not None
            and self.on_arr_watch_list_event is not None
            and (self.config.WEBHOOK_SECRET or self.config.ALLOW_OPEN_ADMIN)
        ):
            try:
                self.on_arr_watch_list_event("sonarr", "download", parsed)
            except Exception as exc:
                self.logger.warning(f"Watch-list availability update failed for Sonarr download: {exc}")

        if not self.settings_mgr.is_sync_collection_enabled():
            reason, trace_detail = self.settings_mgr.get_collection_disabled_reason()
            source = str(self.settings_mgr.get_sync_collection_info().get("source") or "unknown")
            self.metrics_registry.record_collection_policy("sonarr", "blocked", source)
            self.metrics_registry.record_request("sonarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status="ignored",
                reason=reason,
                decision_trace=[
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "sonarr"),
                    make_trace_step("threshold", "skip", trace_detail),
                ],
            )
            return {"status": "ignored", "reason": reason}

        active_client = self.user_mgr.get_client()
        action_taken = "collection"
        self.logger.info(
            (
                "Sonarr: Adding new media to Trakt collection: "
                f"{parsed.show_title}"
                " S"
                f"{parsed.season:02d}"
                "E"
                f"{parsed.episode:02d}"
            )
        )
        try:
            result = await self._send_trakt(parsed, "collection", active_client.sync_collection(trakt_payload))
            source = str(self.settings_mgr.get_sync_collection_info().get("source") or "unknown")
            if result.get("send_blocked") is True:
                if result.get("code") == "collection_disabled" or not self.settings_mgr.is_sync_collection_enabled():
                    self.metrics_registry.record_collection_policy("sonarr", "blocked", source)
                block_reason = str(result.get("reason") or "Collection sync is disabled.")
                sonarr_trace = [
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "sonarr"),
                    make_trace_step("threshold", "skip", block_reason),
                    build_delivery_step({"trakt": "skipped"}),
                ]
                self.log_event(parsed, action_taken, result, decision_trace=sonarr_trace)
                self.metrics_registry.record_request("sonarr", 200)
                self.webhook_debugger.update_status(
                    debug_entry["id"],
                    status="ignored",
                    reason=block_reason,
                    decision_trace=sonarr_trace,
                )
                return {"status": "ignored", "reason": block_reason}

            if not result.get("suppressed"):
                self.metrics_registry.record_collection_policy("sonarr", "attempted", source)
            outcome = delivery_outcome(result)
            temporary_error = self.is_temporary_error(result)
            was_queued = False
            if temporary_error and self.settings_mgr.is_sync_collection_enabled() and not result.get("retry_blocked"):
                self.queue_mgr.enqueue(
                    "sync_collection",
                    trakt_payload,
                    error=str(result.get("error", "")),
                    username="default",
                    eligibility_media=parsed,
                    source_service="sonarr",
                )
                was_queued = True
                self.metrics_registry.record_collection("episode", "queued")
            elif result.get("status") != "skipped":
                self.metrics_registry.record_collection("episode", outcome.legacy_state)

            if outcome.category == "collection_limit_reached":
                self.create_task(
                    self.notifier.send_failure_alert(
                        parsed,
                        "Trakt collection",
                        "collection_limit_reached",
                        user=parsed.username,
                        is_retryable=False,
                        operation="collection",
                        result=result,
                        account_scope="primary",
                    )
                )
            elif outcome.state == DeliveryState.SUCCESS:
                record_recovery = getattr(self.notifier, "record_recovery", None)
                if callable(record_recovery):
                    self.create_task(record_recovery("trakt", "primary", "collection"))

            if was_queued or outcome.state == DeliveryState.SUCCESS:
                self.scrobble_stats["collections"] = self.scrobble_stats.get("collections", 0) + 1
            sonarr_state = "queued" if was_queued else outcome.legacy_state
            sonarr_trace = [
                make_trace_step("auth", "pass"),
                make_trace_step("server_enabled", "pass", "sonarr"),
                make_trace_step("threshold", "pass", "Collection sync enabled"),
                build_delivery_step({"trakt": sonarr_state}),
            ]
            self.log_event(parsed, action_taken, result, decision_trace=sonarr_trace)

            if self.settings_mgr.is_collection_notification_enabled() and (
                was_queued or outcome.state == DeliveryState.SUCCESS
            ):
                self.create_task(self.notifier.dispatch(parsed, "collection"))

            self.metrics_registry.record_request("sonarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status="processed" if sonarr_state in ("success", "queued") else "error",
                reason=(
                    "Collection sync queued"
                    if sonarr_state == "queued"
                    else "Collection sync success"
                    if sonarr_state == "success"
                    else "Collection sync failed"
                ),
                decision_trace=sonarr_trace,
            )
            root_state = "success" if sonarr_state == "queued" else sonarr_state
            return {"status": root_state, "event": "sonarr.download", "action": "collection", "result": result}
        except Exception as e:
            self.logger.error(f"Error processing Sonarr collection sync: {e}")
            queued = False
            if self.settings_mgr.is_sync_collection_enabled():
                self.queue_mgr.enqueue(
                    "sync_collection",
                    trakt_payload,
                    error=str(e),
                    username="default",
                    eligibility_media=parsed,
                    source_service="sonarr",
                )
                queued = True
                self.metrics_registry.record_collection("episode", "queued")
            sonarr_fail_trace = [
                make_trace_step("auth", "pass"),
                make_trace_step("server_enabled", "pass", "sonarr"),
                make_trace_step(
                    "delivery",
                    "hold" if queued else "fail",
                    "Queued for retry after error" if queued else str(e)[:180],
                ),
            ]
            self.log_event(parsed, action_taken, {"error": str(e), "queued": queued}, decision_trace=sonarr_fail_trace)
            self.metrics_registry.record_request("sonarr", 500)
            self.webhook_debugger.update_status(
                debug_entry["id"], status="error", reason=str(e), decision_trace=sonarr_fail_trace
            )
            return {"status": "error", "error": str(e), "queued": queued}

    async def radarr_webhook(self, request: Request) -> dict[str, Any]:
        """Receives webhooks from Radarr for instant Trakt collection sync."""
        self.verify_webhook_token(request, "radarr")

        try:
            payload = await request.json()
        except HTTPException:
            raise
        except Exception as e:
            self.logger.error(f"Failed to parse Radarr JSON payload: {e}")
            self.metrics_registry.record_request("radarr", 400)
            raise HTTPException(status_code=400, detail="Invalid JSON payload")

        debug_entry = self.webhook_debugger.record(
            source="radarr",
            endpoint="/radarr",
            payload=payload if isinstance(payload, dict) else {"raw": str(payload)},
            headers=dict(request.headers),
            status="processing",
        )

        event_type, trakt_payload, parsed = parse_radarr_webhook(payload)

        if event_type == "test":
            self.logger.info("Received Radarr test webhook - connection verified!")
            self.metrics_registry.record_request("radarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status="test",
                reason="Connection verified",
                decision_trace=[
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "radarr"),
                    make_trace_step("delivery", "pass", "Test webhook verified"),
                ],
            )
            return {"status": "success", "message": "Radarr webhook received successfully"}

        if event_type in ("movie_delete", "movie_add") and parsed is not None:
            if not self.config.WEBHOOK_SECRET and not self.config.ALLOW_OPEN_ADMIN:
                reject_reason = "WEBHOOK_SECRET must be configured for Watch List webhook mutations"
                self.metrics_registry.record_request("radarr", 401)
                self.webhook_debugger.update_status(
                    debug_entry["id"],
                    status="rejected",
                    reason=reject_reason,
                    decision_trace=[make_trace_step("auth", "fail", reject_reason)],
                )
                raise HTTPException(status_code=401, detail=reject_reason)
            try:
                affected = (
                    self.on_arr_watch_list_event("radarr", event_type, parsed)
                    if self.on_arr_watch_list_event is not None
                    else []
                )
            except Exception as exc:
                self.logger.error(f"Error handling Radarr watch-list event '{event_type}': {exc}")
                self.metrics_registry.record_request("radarr", 500)
                self.webhook_debugger.update_status(
                    debug_entry["id"],
                    status="error",
                    reason=str(exc),
                    decision_trace=[
                        make_trace_step("auth", "pass"),
                        make_trace_step("server_enabled", "pass", "radarr"),
                        make_trace_step("delivery", "fail", str(exc)),
                    ],
                )
                return {"status": "error", "error": str(exc)}
            action_name = "watch_list_remove" if event_type == "movie_delete" else "watch_list_add"
            status_label = "processed" if affected else "ignored"
            reason = (
                f"Updated {len(affected)} watch list(s)"
                if affected
                else f"No matching watch lists opted in for '{event_type}'"
            )
            self.metrics_registry.record_request("radarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status=status_label,
                reason=reason,
                decision_trace=[
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "radarr"),
                    make_trace_step("delivery", "pass" if affected else "skip", reason),
                ],
            )
            return {
                "status": "success" if affected else "ignored",
                "event": parsed.event,
                "action": action_name,
                "updated_count": len(affected),
            }

        if event_type == "ignored" or not trakt_payload or not parsed:
            event_label = payload.get("eventType") if isinstance(payload, dict) else "unknown"
            self.metrics_registry.record_request("radarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status="ignored",
                reason=f"Event '{event_label}' ignored",
                decision_trace=[
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "radarr"),
                    make_trace_step("threshold", "skip", f"Event '{event_label}' ignored"),
                ],
            )
            return {"status": "ignored", "reason": f"Event '{event_label}' ignored"}

        if (
            event_type == "download"
            and parsed is not None
            and self.on_arr_watch_list_event is not None
            and (self.config.WEBHOOK_SECRET or self.config.ALLOW_OPEN_ADMIN)
        ):
            try:
                self.on_arr_watch_list_event("radarr", "download", parsed)
            except Exception as exc:
                self.logger.warning(f"Watch-list availability update failed for Radarr download: {exc}")

        if not self.settings_mgr.is_sync_collection_enabled():
            reason, trace_detail = self.settings_mgr.get_collection_disabled_reason()
            source = str(self.settings_mgr.get_sync_collection_info().get("source") or "unknown")
            self.metrics_registry.record_collection_policy("radarr", "blocked", source)
            self.metrics_registry.record_request("radarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status="ignored",
                reason=reason,
                decision_trace=[
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "radarr"),
                    make_trace_step("threshold", "skip", trace_detail),
                ],
            )
            return {"status": "ignored", "reason": reason}

        active_client = self.user_mgr.get_client()
        action_taken = "collection"
        self.logger.info(f"Radarr: Adding new movie to Trakt collection: {parsed.title} ({parsed.year})")
        try:
            result = await self._send_trakt(parsed, "collection", active_client.sync_collection(trakt_payload))
            source = str(self.settings_mgr.get_sync_collection_info().get("source") or "unknown")
            if result.get("send_blocked") is True:
                if result.get("code") == "collection_disabled" or not self.settings_mgr.is_sync_collection_enabled():
                    self.metrics_registry.record_collection_policy("radarr", "blocked", source)
                block_reason = str(result.get("reason") or "Collection sync is disabled.")
                radarr_trace = [
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", "radarr"),
                    make_trace_step("threshold", "skip", block_reason),
                    build_delivery_step({"trakt": "skipped"}),
                ]
                self.log_event(parsed, action_taken, result, decision_trace=radarr_trace)
                self.metrics_registry.record_request("radarr", 200)
                self.webhook_debugger.update_status(
                    debug_entry["id"],
                    status="ignored",
                    reason=block_reason,
                    decision_trace=radarr_trace,
                )
                return {"status": "ignored", "reason": block_reason}

            if not result.get("suppressed"):
                self.metrics_registry.record_collection_policy("radarr", "attempted", source)
            outcome = delivery_outcome(result)
            temporary_error = self.is_temporary_error(result)
            was_queued = False
            if temporary_error and self.settings_mgr.is_sync_collection_enabled() and not result.get("retry_blocked"):
                self.queue_mgr.enqueue(
                    "sync_collection",
                    trakt_payload,
                    error=str(result.get("error", "")),
                    username="default",
                    eligibility_media=parsed,
                    source_service="radarr",
                )
                was_queued = True
                self.metrics_registry.record_collection("movie", "queued")
            elif result.get("status") != "skipped":
                self.metrics_registry.record_collection("movie", outcome.legacy_state)

            if outcome.category == "collection_limit_reached":
                self.create_task(
                    self.notifier.send_failure_alert(
                        parsed,
                        "Trakt collection",
                        "collection_limit_reached",
                        user=parsed.username,
                        is_retryable=False,
                        operation="collection",
                        result=result,
                        account_scope="primary",
                    )
                )
            elif outcome.state == DeliveryState.SUCCESS:
                record_recovery = getattr(self.notifier, "record_recovery", None)
                if callable(record_recovery):
                    self.create_task(record_recovery("trakt", "primary", "collection"))

            if was_queued or outcome.state == DeliveryState.SUCCESS:
                self.scrobble_stats["collections"] = self.scrobble_stats.get("collections", 0) + 1
            radarr_state = "queued" if was_queued else outcome.legacy_state
            radarr_trace = [
                make_trace_step("auth", "pass"),
                make_trace_step("server_enabled", "pass", "radarr"),
                make_trace_step("threshold", "pass", "Collection sync enabled"),
                build_delivery_step({"trakt": radarr_state}),
            ]
            self.log_event(parsed, action_taken, result, decision_trace=radarr_trace)

            if self.settings_mgr.is_collection_notification_enabled() and (
                was_queued or outcome.state == DeliveryState.SUCCESS
            ):
                self.create_task(self.notifier.dispatch(parsed, "collection"))

            self.metrics_registry.record_request("radarr", 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status="processed" if radarr_state in ("success", "queued") else "error",
                reason=(
                    "Collection sync queued"
                    if radarr_state == "queued"
                    else "Collection sync success"
                    if radarr_state == "success"
                    else "Collection sync failed"
                ),
                decision_trace=radarr_trace,
            )
            root_state = "success" if radarr_state == "queued" else radarr_state
            return {"status": root_state, "event": "radarr.download", "action": "collection", "result": result}
        except Exception as e:
            self.logger.error(f"Error processing Radarr collection sync: {e}")
            queued = False
            if self.settings_mgr.is_sync_collection_enabled():
                self.queue_mgr.enqueue(
                    "sync_collection",
                    trakt_payload,
                    error=str(e),
                    username="default",
                    eligibility_media=parsed,
                    source_service="radarr",
                )
                queued = True
                self.metrics_registry.record_collection("movie", "queued")
            radarr_fail_trace = [
                make_trace_step("auth", "pass"),
                make_trace_step("server_enabled", "pass", "radarr"),
                make_trace_step(
                    "delivery",
                    "hold" if queued else "fail",
                    "Queued for retry after error" if queued else str(e)[:180],
                ),
            ]
            self.log_event(parsed, action_taken, {"error": str(e), "queued": queued}, decision_trace=radarr_fail_trace)
            self.metrics_registry.record_request("radarr", 500)
            self.webhook_debugger.update_status(
                debug_entry["id"], status="error", reason=str(e), decision_trace=radarr_fail_trace
            )
            return {"status": "error", "error": str(e), "queued": queued}

    async def _send_trakt(
        self,
        media: ParsedMedia,
        capability: str,
        request: Awaitable[dict[str, Any]],
    ) -> dict[str, Any]:
        policy = self.observation_policy or EligibilityPolicy(
            media_filter=self.settings_mgr.is_media_allowed,
            tracker_enabled=self.settings_mgr.is_tracker_enabled,
            collection_enabled=self.settings_mgr.is_sync_collection_enabled,
            collection_disabled_reason=self.settings_mgr.get_collection_disabled_reason,
        )
        if capability == "collection":
            return await send_with_eligibility(
                lambda: policy.destination("trakt", capability, media.media_type), request
            )
        return await policy.send(media, "trakt", capability, request)

    async def trigger_test_webhook(self, payload: TestWebhookRequest, request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        allowed_users = self.settings_mgr.get_allowed_users()
        username = allowed_users[0] if allowed_users else "admin"
        mock_payload = {
            "event": payload.event,
            "user": True,
            "Account": {"id": 1, "title": username},
            "Server": {"title": "SyntheticPlexServer", "uuid": "synthetic-uuid"},
            "Player": {
                "title": self.config.CO_WATCH_PLAYERS[0] if self.config.CO_WATCH_PLAYERS else "Living Room TV",
                "local": True,
            },
            "Metadata": {
                "librarySectionType": "show" if payload.media_type == "episode" else "movie",
                "librarySectionTitle": payload.library_section_title
                or ("TV Shows" if payload.media_type == "episode" else "Movies"),
                "type": payload.media_type,
                "title": payload.title,
                "year": payload.year,
                "duration": 3600000,
                "viewOffset": int(3600000 * (payload.progress / 100.0)),
                "grandparentTitle": payload.show_title if payload.media_type == "episode" else None,
                "parentIndex": payload.season if payload.media_type == "episode" else None,
                "index": payload.episode if payload.media_type == "episode" else None,
                "Guid": [{"id": "imdb://tt0000001"}],
                "Media": [{"Part": [{"file": payload.file_path}]}] if payload.file_path else [],
            },
        }

        parsed = parse_plex_webhook(
            mock_payload,
            allowed_users=allowed_users,
            allowed_libraries=self.settings_mgr.get_allowed_libraries(),
            excluded_libraries=self.get_effective_excluded_libraries(),
        )
        if not parsed:
            return {"status": "ignored", "reason": "Filtered or invalid media payload"}

        allowed, bypass_reason = self.settings_mgr.is_media_allowed(parsed)
        if not allowed:
            return {"status": "ignored", "reason": bypass_reason}

        eligible, reason = self.cowatch_mgr.check_cowatch_eligibility(parsed)
        targets = self.cowatch_mgr.resolve_targets(parsed)
        simulated_result: dict[str, Any] = {"status": "ok", "mode": "simulated"}
        cowatch_synced = False

        if payload.execute_trakt:
            if not self.settings_mgr.is_tracker_enabled("trakt"):
                simulated_result = {"status": "skipped", "reason": "Tracker is paused in global settings."}
            elif self.trakt.is_authenticated():
                simulated_result = await self._send_trakt(
                    parsed, "history", self.trakt.sync_history(parsed.to_trakt_history_payload())
                )
                if targets or (eligible and self.config.CO_WATCH_USER):
                    requested = targets or [self.config.CO_WATCH_USER]
                    outcome = await self.execute_cowatch_sync(parsed, "test_webhook", targets=requested)
                    cowatch_synced = outcome == "success"
            else:
                simulated_result = {"status": "warning", "message": "Trakt not authenticated"}

        action_name = "test_webhook"
        primary_target = targets[0] if targets else self.config.CO_WATCH_USER
        cw_info = {
            "synced": cowatch_synced,
            "reason": reason,
            "target": primary_target,
            "targets": targets,
        }
        test_trace = build_base_trace(source="plex")
        test_trace.append(make_trace_step("automation_rule", "pass", "Synthetic test"))
        test_detail = str(
            simulated_result.get("reason")
            or simulated_result.get("error")
            or simulated_result.get("message")
            or simulated_result.get("mode")
            or "ok"
        )
        sim_status = str(simulated_result.get("status") or "").lower()
        if sim_status in {"error", "failed"} or simulated_result.get("error"):
            test_delivery_status = "fail"
        elif sim_status in {"skipped", "warning"}:
            test_delivery_status = "skip"
        else:
            test_delivery_status = "pass"
        test_trace.append(make_trace_step("delivery", test_delivery_status, test_detail))
        self.log_event(parsed, action_name, simulated_result, cowatch_status=cw_info, decision_trace=test_trace)

        return {
            "status": "success",
            "parsed": {
                "title": parsed.title,
                "media_type": parsed.media_type,
                "show_title": parsed.show_title,
                "season": parsed.season,
                "episode": parsed.episode,
                "progress": parsed.progress,
                "duration_ms": parsed.duration_ms,
                "view_offset_ms": parsed.view_offset_ms,
            },
            "cowatch": {
                "eligible": eligible or bool(targets),
                "reason": reason,
                "partner": self.config.CO_WATCH_USER,
                "targets": targets,
            },
            "result": simulated_result,
        }

    def get_listen_status(
        self, request: Request, since: float | None = None, after: int | None = None
    ) -> dict[str, Any]:
        """Return metadata for the first recent Plex, Jellyfin or Emby attempt."""
        if request.query_params.get("demo") == "true":
            return {"cursor": 0, "attempt": None}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=403, detail="Admin authorization required to test webhooks")
        return self.webhook_debugger.get_listener_status(since, after)

    async def get_debug_webhooks(self, request: Request, limit: int = 15, demo: bool = False) -> dict[str, Any]:
        """Retrieve recent captured raw webhook payloads for in-browser inspection."""
        is_demo = demo or request.query_params.get("demo") == "true"
        if is_demo:
            return {"webhooks": self.demo_mgr.get_demo_webhook_debug_history()[:limit]}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=403, detail="Admin authorization required to view raw webhook payloads")
        return {"webhooks": self.webhook_debugger.get_history(limit=limit)}

    async def clear_debug_webhooks(self, request: Request) -> dict[str, Any]:
        """Purge the in-memory raw webhook ring buffer."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=403, detail="Admin authorization required to clear webhook payloads")
        self.webhook_debugger.clear()
        return {"status": "ok", "message": "Webhook debugger buffer cleared"}

    async def replay_debug_webhook(self, request: Request, body: ReplayWebhookRequest) -> dict[str, Any]:
        """Replay or simulate a captured webhook payload through parser and pipeline."""
        is_demo = request.query_params.get("demo") == "true"
        is_admin = self.is_admin_request(request)
        if not is_admin and not is_demo:
            raise HTTPException(status_code=403, detail="Admin authorization required to replay webhooks")

        # Pipeline dispatch strictly requires admin authorization (cannot be bypassed via ?demo=true)
        if body.dispatch and (is_demo or not is_admin):
            raise HTTPException(
                status_code=403,
                detail="Admin authorization required to dispatch replayed webhooks into the pipeline",
            )

        source = body.source.lower().strip()
        raw = body.payload
        if is_demo:
            fixture = next(
                (
                    entry["payload"]
                    for entry in self.demo_mgr.get_demo_webhook_debug_history()
                    if entry.get("source") == ("standalone" if source == "player" else source)
                ),
                None,
            )
            if fixture is None:
                return {"status": "filtered", "message": "No demo webhook fixture for this source."}
            raw = fixture
        parsed: Optional[ParsedMedia] = None
        entrypoint = f"debug_replay_{source}"
        guard = self.observation_policy if not is_demo or body.dispatch else None
        providers = {
            "plex": parse_plex_webhook,
            "jellyfin": parse_jellyfin_webhook,
            "emby": parse_emby_webhook,
            "tautulli": parse_tautulli_webhook,
        }

        if source in providers:
            try:
                parsed = providers[source](
                    raw,
                    allowed_users=[] if is_demo else self.settings_mgr.get_allowed_users(),
                    allowed_libraries=[] if is_demo else self.settings_mgr.get_allowed_libraries(),
                    excluded_libraries=[] if is_demo else self.get_effective_excluded_libraries(),
                )
            except (AttributeError, KeyError, TypeError, ValueError):
                if guard is not None and guard.observation_guard_enabled:
                    return {"status": "error", "message": "Invalid media payload."}
                raise
        elif source == "sonarr":
            _, _, parsed = parse_sonarr_webhook(raw)
        elif source == "radarr":
            _, _, parsed = parse_radarr_webhook(raw)
        elif source in ("standalone", "player"):
            try:
                parsed = StandaloneScrobblePayload(**raw).to_media(
                    [] if is_demo else self.settings_mgr.get_allowed_users()
                )
            except Exception as e:
                if guard is not None and guard.observation_guard_enabled:
                    return {"status": "error", "message": "Invalid media payload."}
                return {"status": "error", "message": f"Invalid standalone scrobble payload: {e}"}
        else:
            return {"status": "error", "message": f"Unsupported webhook source '{source}'"}

        if (
            guard is not None
            and source not in {"sonarr", "radarr"}
            and not guard.admits_observation(parsed, entrypoint)
        ):
            return {"status": "filtered", "message": OBSERVATION_EXCLUDED_REASON}
        if not parsed:
            return {
                "status": "filtered",
                "message": (
                    "Payload was filtered out or ignored (non-media event, excluded user/library, or invalid format)"
                ),
                "source": source,
            }

        parsed_dict = {
            "event": parsed.event,
            "media_type": parsed.media_type,
            "title": parsed.title,
            "year": parsed.year,
            "progress": parsed.progress,
            "show_title": parsed.show_title,
            "season": parsed.season,
            "episode": parsed.episode,
            "user": parsed.username or getattr(parsed, "user"),
            "player": parsed.player,
            "ids": parsed.ids,
            "rating": parsed.rating,
        }

        if not body.dispatch:
            return {
                "status": "simulated",
                "message": "Payload successfully parsed in dry-run mode (not dispatched)",
                "parsed": parsed_dict,
            }

        with capture_decision_trace() as replay_trace:
            dispatch_res = await self.process_media_event(parsed, endpoint_name=entrypoint)
        if dispatch_res.get("reason") == OBSERVATION_EXCLUDED_REASON:
            return {"status": "filtered", "message": OBSERVATION_EXCLUDED_REASON}

        def sanitize_replay_text(text: str) -> str:
            cleaned = sanitize_credentials(text)
            secret = getattr(self.config, "WEBHOOK_SECRET", "")
            return cleaned.replace(secret, "●●●●●●●●") if secret else cleaned

        return {
            "status": "dispatched",
            "message": "Payload parsed and dispatched through pipeline",
            "parsed": parsed_dict,
            "result": sanitize_diagnostic_data(dispatch_res, sanitize_replay_text),
            "decision_trace": sanitize_diagnostic_data(replay_trace, sanitize_replay_text),
        }


_ROUTES = (
    ("/webhook", "get_webhook_info", ["GET"]),
    ("/webhook", "plex_webhook", ["POST"]),
    ("/jellyfin", "jellyfin_info", ["GET"]),
    ("/webhook/jellyfin", "jellyfin_info", ["GET"]),
    ("/jellyfin", "jellyfin_webhook", ["POST"]),
    ("/webhook/jellyfin", "jellyfin_webhook", ["POST"]),
    ("/emby", "emby_info", ["GET"]),
    ("/webhook/emby", "emby_info", ["GET"]),
    ("/emby", "emby_webhook", ["POST"]),
    ("/webhook/emby", "emby_webhook", ["POST"]),
    ("/tautulli", "tautulli_info", ["GET"]),
    ("/webhook/tautulli", "tautulli_info", ["GET"]),
    ("/tautulli", "tautulli_webhook", ["POST"]),
    ("/webhook/tautulli", "tautulli_webhook", ["POST"]),
    ("/api/scrobble", "standalone_scrobble_info", ["GET"]),
    ("/api/scrobble", "standalone_scrobble_endpoint", ["POST"]),
    ("/sonarr", "sonarr_info", ["GET"]),
    ("/sonarr", "sonarr_webhook", ["POST"]),
    ("/radarr", "radarr_info", ["GET"]),
    ("/radarr", "radarr_webhook", ["POST"]),
    ("/api/test/webhook", "trigger_test_webhook", ["POST"]),
    ("/api/debug/webhooks", "get_debug_webhooks", ["GET"]),
    ("/api/debug/listen-status", "get_listen_status", ["GET"]),
    ("/api/debug/webhooks", "clear_debug_webhooks", ["DELETE"]),
    ("/api/debug/replay", "replay_debug_webhook", ["POST"]),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    required = {name for _, name, _ in _ROUTES}
    missing = sorted(required - handlers.keys())
    if missing:
        raise ValueError(f"Missing webhooks route handlers: {', '.join(missing)}")
    router = APIRouter()
    for path, name, methods in _ROUTES:
        router.add_api_route(path, handlers[name], methods=methods, name=name, response_model=None)
    return router

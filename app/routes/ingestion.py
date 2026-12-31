"""Authentication, payload decoding and server-specific media ingestion."""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, Protocol

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from app.application import WebhookBodyTooLarge
from app.emby_parser import parse_emby_webhook
from app.jellyfin_parser import parse_jellyfin_webhook
from app.plex_parser import ParsedMedia, parse_plex_webhook
from app.services.decision_trace import capture_decision_trace, make_trace_step
from app.services.eligibility import OBSERVATION_EXCLUDED_REASON
from app.services.log_manager import sanitize_credentials
from app.tautulli_parser import parse_tautulli_webhook

if TYPE_CHECKING:
    from app.config import Config
    from app.metrics import MetricsRegistry
    from app.services.eligibility import EligibilityPolicy
    from app.services.settings_manager import SettingsManager
    from app.services.webhook_debugger import WebhookDebugger


class StandaloneScrobblePayload(BaseModel):
    title: str = Field(..., description="Movie title or episode/show title")
    year: Optional[int] = Field(None, description="Release year")
    progress: float = Field(0.0, description="Playback progress percentage (0.0 - 100.0)")
    action: str = Field("play", description="Playback action: play, start, resume, pause, stop, scrobble, rate")
    media_type: str = Field("movie", description="Media type: 'movie' or 'episode'")
    show_title: Optional[str] = Field(None, description="Show title (for episodes)")
    season: Optional[int] = Field(None, description="Season number (for episodes)")
    episode: Optional[int] = Field(None, description="Episode number (for episodes)")
    episode_title: Optional[str] = Field(None, description="Episode title")
    ids: Optional[dict[str, Any]] = Field(
        default_factory=dict, description="External provider IDs (imdb, tmdb, tvdb, trakt)"
    )
    player: Optional[str] = Field(
        "Standalone Player", description="Client player name (e.g. Infuse, Kodi, VLC, Stremio)"
    )
    device: Optional[str] = Field(None, description="Device name or client platform")
    user: Optional[str] = Field(None, description="Username or user identifier")
    rating: Optional[float] = Field(None, description="User rating (1-10) for rating events")
    duration_ms: Optional[int] = Field(None, description="Duration in milliseconds")
    view_offset_ms: Optional[int] = Field(None, description="Playback offset in milliseconds")

    def to_media(self, allowed_users: list[str]) -> ParsedMedia:
        action_lower = self.action.strip().lower()
        if action_lower in ("play", "start", "resume"):
            event = "media.play"
        elif action_lower in ("pause",):
            event = "media.pause"
        elif action_lower in ("stop",):
            event = "media.stop"
        elif action_lower in ("scrobble", "finish", "watched", "complete"):
            event = "media.scrobble"
        elif action_lower in ("rate", "rating"):
            event = "media.rate"
        else:
            event = f"media.{action_lower}"

        clean_ids: dict[str, str] = {}
        if self.ids:
            for k, v in self.ids.items():
                if v:
                    clean_ids[str(k).lower().strip()] = str(v).strip()

        title_val = self.title
        show_title_val = self.show_title
        if self.media_type == "episode" and not show_title_val and self.episode_title:
            show_title_val = self.title
            title_val = self.episode_title

        default_user = allowed_users[0] if allowed_users else "user"
        user_val = (self.user or default_user).strip()

        return ParsedMedia.model_validate(
            dict(
                event=event,
                media_type=self.media_type,
                title=title_val,
                year=self.year,
                progress=self.progress,
                rating=self.rating,
                season=self.season,
                episode=self.episode,
                show_title=show_title_val,
                grandparent_title=show_title_val,
                ids=clean_ids,
                player=self.player or "Standalone Player",
                device=self.device or self.player or "Standalone Device",
                username=user_val,
                duration_ms=self.duration_ms,
                view_offset_ms=self.view_offset_ms,
            )
        )


class ProcessMediaEvent(Protocol):
    def __call__(
        self, parsed: ParsedMedia, endpoint_name: str = "webhook", skip_automation_rules: bool = False
    ) -> Awaitable[dict[str, Any]]: ...


@dataclass(kw_only=True)
class IngestionHandlers:
    """Receive authenticated inputs without owning policy, playback or clients."""

    config: type[Config]
    settings_mgr: SettingsManager
    metrics_registry: MetricsRegistry
    webhook_debugger: WebhookDebugger
    logger: logging.Logger
    process_media_event: ProcessMediaEvent
    observation_policy: EligibilityPolicy | None = None
    next_plex_receipt: Callable[[], int] | None = None

    def _observes(self, media: ParsedMedia | None, entrypoint: str) -> bool:
        return self.observation_policy is None or self.observation_policy.admits_observation(media, entrypoint)

    def verify_webhook_token(self, request: Request, endpoint_name: str = "webhook") -> None:
        if self.config.WEBHOOK_SECRET:
            token = request.query_params.get("token") or request.headers.get("x-webhook-secret")
            if not token or not secrets.compare_digest(token, self.config.WEBHOOK_SECRET):
                self.logger.warning(f"Rejected unauthorized {endpoint_name} request: invalid or missing token.")
                self.webhook_debugger.record_auth_rejection(endpoint_name, request.url.path)
                self.metrics_registry.record_request(endpoint_name, 401)
                raise HTTPException(status_code=401, detail="Unauthorized: invalid or missing webhook token")

    async def extract_webhook_payload(self, request: Request, endpoint_name: str = "webhook") -> Any:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            try:
                return await request.json()
            except (ValueError, RecursionError):
                self.logger.error("Failed to parse raw JSON body.")
                self.metrics_registry.record_request(endpoint_name, 400)
                raise HTTPException(status_code=400, detail="Invalid JSON body")

        try:
            async with request.form() as form:
                payload_field = form.get("payload") or form.get("data")
                if payload_field is not None:
                    if hasattr(payload_field, "read"):
                        content = await payload_field.read()
                        if isinstance(content, bytes):
                            content = content.decode("utf-8")
                        return json.loads(content)
                    elif isinstance(payload_field, str):
                        return json.loads(payload_field)
                    else:
                        return json.loads(str(payload_field))
        except WebhookBodyTooLarge:
            raise
        except Exception:
            self.logger.error("Failed to parse multipart form data.")
            self.metrics_registry.record_request(endpoint_name, 400)
            raise HTTPException(status_code=400, detail="Invalid multipart payload.")

        try:
            body = await request.body()
            if body:
                return json.loads(body.decode("utf-8"))
        except WebhookBodyTooLarge:
            raise
        except Exception:
            pass

        return None

    def get_effective_excluded_libraries(self) -> list[str]:
        """Combines static Config.EXCLUDED_LIBRARIES with dynamic rules ignore_libraries."""
        base = list(self.config.EXCLUDED_LIBRARIES or [])
        rules_libs = self.settings_mgr.get_rules_settings().get("ignore_libraries", [])
        for lib in rules_libs:
            if lib and lib not in base:
                base.append(lib)
        return base

    async def plex_webhook(self, request: Request) -> dict[str, Any]:
        """Receives multipart/form-data or json webhook notifications from Plex Media Server."""
        return await self._server_webhook(request, "plex", "webhook", "/webhook", parse_plex_webhook)

    async def jellyfin_webhook(self, request: Request) -> dict[str, Any]:
        """Receives webhook notifications from Jellyfin Media Server."""
        return await self._server_webhook(
            request, "jellyfin", "webhook_jellyfin", "/webhook/jellyfin", parse_jellyfin_webhook
        )

    async def emby_webhook(self, request: Request) -> dict[str, Any]:
        """Receives webhook notifications from Emby Media Server."""
        return await self._server_webhook(request, "emby", "webhook_emby", "/webhook/emby", parse_emby_webhook)

    async def tautulli_webhook(self, request: Request) -> dict[str, Any]:
        """Receives webhook notifications from Tautulli."""
        return await self._server_webhook(
            request, "tautulli", "webhook_tautulli", "/webhook/tautulli", parse_tautulli_webhook
        )

    def _sanitize_error_text(self, exc: Exception) -> str:
        cleaned = sanitize_credentials(str(exc))
        secret = getattr(self.config, "WEBHOOK_SECRET", "")
        return cleaned.replace(secret, "●●●●●●●●") if secret else cleaned

    async def standalone_scrobble_endpoint(
        self, request: Request, payload: StandaloneScrobblePayload
    ) -> dict[str, Any]:
        """Direct scrobble bridge endpoint for standalone players (Infuse, Kodi, VLC, Stremio)."""
        try:
            self.verify_webhook_token(request, "api_scrobble")
        except HTTPException:
            self.metrics_registry.record_webhook_ingestion("standalone", "auth_rejected")
            raise

        parsed = payload.to_media(self.settings_mgr.get_allowed_users())
        if not self._observes(parsed, "api_scrobble"):
            self.metrics_registry.record_request("api_scrobble", 200)
            return {"status": "ignored", "reason": OBSERVATION_EXCLUDED_REASON}

        debug_entry = self.webhook_debugger.record(
            source=payload.player or "standalone",
            endpoint="/api/scrobble",
            payload=payload.model_dump(),
            headers=dict(request.headers),
            status="processing",
            media=parsed,
        )
        with capture_decision_trace() as trace:
            try:
                res = await self.process_media_event(parsed, endpoint_name="api_scrobble")
                res_status = res.get("status")
                status = "ignored" if res_status == "ignored" else "error" if res_status == "error" else "processed"
                self.webhook_debugger.update_status(
                    debug_entry["id"],
                    status=status,
                    reason=res.get("reason") or res.get("message") or res.get("status"),
                    decision_trace=trace,
                )
                self.metrics_registry.record_webhook_ingestion("standalone", status)
                return res
            except Exception as exc:
                self.metrics_registry.record_webhook_ingestion("standalone", "error")
                safe_exc = self._sanitize_error_text(exc)
                if not trace:
                    trace[:] = [
                        make_trace_step("auth", "pass"),
                        make_trace_step("server_enabled", "pass", "standalone"),
                        make_trace_step("delivery", "fail", safe_exc[:180]),
                    ]
                self.webhook_debugger.update_status(
                    debug_entry["id"], status="error", reason=safe_exc, decision_trace=trace
                )
                raise

    async def _server_webhook(
        self,
        request: Request,
        server: str,
        endpoint_name: str,
        debug_path: str,
        parser: Callable[..., ParsedMedia | None],
    ) -> dict[str, Any]:
        try:
            self.verify_webhook_token(request, endpoint_name)
        except HTTPException as exc:
            self.webhook_debugger.record_listener_attempt(server, debug_path, exc.status_code, "auth_rejected")
            self.metrics_registry.record_webhook_ingestion(server, "auth_rejected")
            raise

        if not self.settings_mgr.is_server_enabled(server):
            self.webhook_debugger.record_listener_attempt(server, debug_path, 200, "disabled")
            self.metrics_registry.record_request(endpoint_name, 200)
            self.metrics_registry.record_webhook_ingestion(server, "disabled")
            return {"status": "ignored", "reason": f"{server.capitalize()} ingestion is paused in settings"}

        def record_listener_outcome(status: int, outcome: str) -> None:
            self.webhook_debugger.record_listener_attempt(
                server, debug_path, status, outcome, capture_id=getattr(request.state, "webhook_capture_id", None)
            )

        try:
            result = await self._handle_enabled_webhook(request, server, endpoint_name, debug_path, parser)
        except WebhookBodyTooLarge:
            self.metrics_registry.record_webhook_ingestion(server, "error")
            raise
        except HTTPException as exc:
            record_listener_outcome(exc.status_code, "error")
            self.metrics_registry.record_webhook_ingestion(server, "error")
            raise
        except Exception:
            record_listener_outcome(500, "error")
            self.metrics_registry.record_webhook_ingestion(server, "error")
            raise
        if result.get("reason") != OBSERVATION_EXCLUDED_REASON:
            record_listener_outcome(200, "received")
            res_status = str(result.get("status") or "").strip().lower()
            outcome = "ignored" if res_status == "ignored" else "error" if res_status == "error" else "processed"
            self.metrics_registry.record_webhook_ingestion(server, outcome)
        return result

    async def _handle_enabled_webhook(
        self,
        request: Request,
        server: str,
        endpoint_name: str,
        debug_path: str,
        parser: Callable[..., ParsedMedia | None],
    ) -> dict[str, Any]:
        plex_receipt = self.next_plex_receipt() if server == "plex" and self.next_plex_receipt is not None else None
        raw_data = await self.extract_webhook_payload(request, endpoint_name)
        if not raw_data:
            self.metrics_registry.record_request(endpoint_name, 400)
            raise HTTPException(status_code=400, detail="No payload found in request")

        def capture(media: ParsedMedia | None = None) -> dict[str, Any]:
            entry = self.webhook_debugger.record(
                source=server,
                endpoint=debug_path,
                payload=raw_data if isinstance(raw_data, dict) else {"raw": str(raw_data)},
                headers=dict(request.headers),
                status="processing",
                media=media,
            )
            request.state.webhook_capture_id = entry["id"]
            return entry

        guarded = self.observation_policy is not None and self.observation_policy.observation_guard_enabled
        debug_entry = None if guarded else capture()
        try:
            parsed = parser(
                raw_data,
                allowed_users=self.settings_mgr.get_allowed_users(),
                allowed_libraries=self.settings_mgr.get_allowed_libraries(),
                excluded_libraries=self.get_effective_excluded_libraries(),
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            if not guarded:
                raise
            self.metrics_registry.record_request(endpoint_name, 400)
            raise HTTPException(status_code=400, detail="Invalid media payload.") from None
        if parsed is not None:
            parsed._live_webhook = True
            parsed._plex_receipt_sequence = plex_receipt
        if not self._observes(parsed, endpoint_name):
            self.metrics_registry.record_request(endpoint_name, 200)
            return {"status": "ignored", "reason": OBSERVATION_EXCLUDED_REASON}
        if debug_entry is None:
            debug_entry = capture(parsed)
        if not parsed:
            self.metrics_registry.record_request(endpoint_name, 200)
            self.webhook_debugger.update_status(
                debug_entry["id"],
                status="ignored",
                reason="Non-media event, filtered user/library, or unsupported media type",
                decision_trace=[
                    make_trace_step("auth", "pass"),
                    make_trace_step("server_enabled", "pass", server),
                    make_trace_step(
                        "user_allowed",
                        "skip",
                        "Non-media event, filtered user/library, or unsupported media type",
                    ),
                ],
            )
            return {"status": "ignored", "reason": "Non-media event, filtered user/library, or unsupported media type"}

        with capture_decision_trace() as trace:
            try:
                res = await self.process_media_event(parsed, endpoint_name=endpoint_name)
                res_status = res.get("status")
                status = "ignored" if res_status == "ignored" else "error" if res_status == "error" else "processed"
                self.webhook_debugger.update_status(
                    debug_entry["id"],
                    status=status,
                    reason=res.get("reason") or res.get("message") or res.get("status"),
                    decision_trace=trace,
                )
                return res
            except Exception as exc:
                safe_exc = self._sanitize_error_text(exc)
                if not trace:
                    trace[:] = [
                        make_trace_step("auth", "pass"),
                        make_trace_step("server_enabled", "pass", server),
                        make_trace_step("delivery", "fail", safe_exc[:180]),
                    ]
                self.webhook_debugger.update_status(
                    debug_entry["id"], status="error", reason=safe_exc, decision_trace=trace
                )
                raise

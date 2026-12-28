"""Manual scrobble/history HTTP authorization, demo and actor resolution."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

from app.services.manual_scrobble import (
    ManualScrobbleRequest,
    ManualScrobbleWorkflow,
    ManualSessionControlRequest,
    ManualSessionFinishRequest,
    RemoveHistoryRequest,
)

if TYPE_CHECKING:
    from app.services.dashboard_auth_manager import DashboardPrincipal


def _map_session_outcome(result: dict[str, Any]) -> dict[str, Any]:
    status = result.get("status")
    if status in {"not_found", "not_manual"}:
        raise HTTPException(status_code=404, detail="Manual playback session not found.")
    if status == "generation_conflict":
        raise HTTPException(status_code=409, detail="Manual playback session generation has changed.")
    return result


@dataclass(kw_only=True)
class ManualScrobbleHandlers:
    workflow: ManualScrobbleWorkflow
    is_admin_request: Callable[[Request], bool]
    get_cached_trakt_profile: Callable[[], Awaitable[dict[str, Any] | None]]
    record_audit: Callable[[str, str, str], None]
    get_dashboard_principal: Callable[[Request], DashboardPrincipal | None]

    async def manual_scrobble(self, payload: ManualScrobbleRequest, request: Request) -> dict[str, Any]:
        """Manually scrobble or start playback for a movie or episode across selected/all trackers."""
        req_action = (payload.action or "watched").lower().strip()

        if request and request.query_params.get("demo") == "true":
            targets = payload.trackers or ["trakt", "simkl"]
            demo_response: dict[str, Any] = {
                "status": "success",
                "action": req_action,
                "result": {"synced_trackers": targets},
                "cowatch_synced": bool(payload.cowatch),
            }
            if req_action == "start":
                mode = payload.manual_mode or "start_only"
                demo_response.update(
                    {
                        "session_key": "demo-manual-session",
                        "generation": "demo-manual-gen",
                        "manual_mode": mode,
                        "manual_status": "playing",
                        "runtime_ms": (
                            payload.duration_ms
                            if payload.duration_ms
                            else (int(payload.duration_minutes * 60000) if payload.duration_minutes else None)
                        ),
                        "runtime_source": payload.runtime_source or "catalog_search",
                    }
                )
            if payload.source_event_id:
                demo_response["source_event_id"] = payload.source_event_id
                demo_response["source_event_updated"] = True
            if payload.remember_mapping:
                demo_response["match_override_saved"] = True
            return demo_response
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        if payload.incognito_override_confirmed and payload.incognito_override_target() is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Incognito override requires one manual watched action, one direct history destination, "
                    "and Co-Watch disabled. Letterboxd CSV exports are ineligible."
                ),
            )

        profile = await self.get_cached_trakt_profile()
        admin_user = (profile.get("username") if profile else None) or "admin"

        try:
            if payload.incognito_override_confirmed:
                principal = self.get_dashboard_principal(request)
                if principal is None or not self.is_admin_request(request):
                    raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

                def audit_override() -> None:
                    self.record_audit(
                        principal.username, "incognito_manual_history_override", "single-tracker-manual-history"
                    )

                return await self.workflow.scrobble(payload, admin_user, audit_override=audit_override)
            return await self.workflow.scrobble(payload, admin_user)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def pause_manual_playback(self, payload: ManualSessionControlRequest, request: Request) -> dict[str, Any]:
        """Pause an active timed manual playback session."""
        if request and request.query_params.get("demo") == "true":
            return {
                "status": "paused",
                "session_key": payload.session_key,
                "generation": payload.generation,
                "manual_status": "paused",
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        profile = await self.get_cached_trakt_profile()
        admin_user = (profile.get("username") if profile else None) or "admin"
        try:
            return _map_session_outcome(await self.workflow.pause_session(payload, admin_user))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def resume_manual_playback(self, payload: ManualSessionControlRequest, request: Request) -> dict[str, Any]:
        """Resume a paused or confirmation-required timed manual playback session."""
        if request and request.query_params.get("demo") == "true":
            return {
                "status": "resumed",
                "session_key": payload.session_key,
                "generation": payload.generation,
                "manual_status": "playing",
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        profile = await self.get_cached_trakt_profile()
        admin_user = (profile.get("username") if profile else None) or "admin"
        try:
            return _map_session_outcome(await self.workflow.resume_session(payload, admin_user))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def cancel_manual_playback(self, payload: ManualSessionControlRequest, request: Request) -> dict[str, Any]:
        """Cancel an active manual playback session without creating watched history."""
        if request and request.query_params.get("demo") == "true":
            return {
                "status": "cancelled",
                "session_key": payload.session_key,
                "generation": payload.generation,
                "manual_status": "cancelled",
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        profile = await self.get_cached_trakt_profile()
        admin_user = (profile.get("username") if profile else None) or "admin"
        try:
            return _map_session_outcome(await self.workflow.cancel_session(payload, admin_user))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def finish_manual_playback(self, payload: ManualSessionFinishRequest, request: Request) -> dict[str, Any]:
        """Finish an active manual playback session and record watched history across intended destinations."""
        if request and request.query_params.get("demo") == "true":
            return {
                "status": "success",
                "session_key": payload.session_key,
                "generation": payload.generation,
                "manual_status": "delivered",
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        profile = await self.get_cached_trakt_profile()
        admin_user = (profile.get("username") if profile else None) or "admin"
        try:
            return _map_session_outcome(await self.workflow.finish_session(payload, admin_user))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def remove_history_endpoint(self, payload: RemoveHistoryRequest, request: Request) -> dict[str, Any]:
        """Remove a movie or episode from watched history across selected/all trackers with optional co-watch."""
        if request and request.query_params.get("demo") == "true":
            targets = payload.trackers or ["trakt", "simkl"]
            return {
                "status": "success",
                "result": {"removed_trackers": targets},
                "cowatch_removed": bool(payload.cowatch),
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        profile = await self.get_cached_trakt_profile()
        admin_user = (profile.get("username") if profile else None) or "admin"

        return await self.workflow.remove_history(payload, admin_user)

"""Manual scrobble/history HTTP authorization, demo and actor resolution."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

from app.services.manual_scrobble import ManualScrobbleRequest, ManualScrobbleWorkflow, RemoveHistoryRequest

if TYPE_CHECKING:
    from app.services.dashboard_auth_manager import DashboardPrincipal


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

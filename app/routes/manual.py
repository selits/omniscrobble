"""Manual scrobble/history HTTP authorization, demo and actor resolution."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request

from app.services.manual_scrobble import ManualScrobbleRequest, ManualScrobbleWorkflow, RemoveHistoryRequest


@dataclass(kw_only=True)
class ManualScrobbleHandlers:
    workflow: ManualScrobbleWorkflow
    is_admin_request: Callable[[Request], bool]
    get_cached_trakt_profile: Callable[[], Awaitable[dict[str, Any] | None]]

    async def manual_scrobble(self, payload: ManualScrobbleRequest, request: Request) -> dict[str, Any]:
        """Manually scrobble or start playback for a movie or episode across selected/all trackers."""
        req_action = (payload.action or "watched").lower().strip()

        if request and request.query_params.get("demo") == "true":
            targets = payload.trackers or ["trakt", "simkl"]
            return {
                "status": "success",
                "action": req_action,
                "result": {"synced_trackers": targets},
                "cowatch_synced": bool(payload.cowatch),
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        profile = await self.get_cached_trakt_profile()
        admin_user = (profile.get("username") if profile else None) or "admin"

        return await self.workflow.scrobble(payload, admin_user)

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

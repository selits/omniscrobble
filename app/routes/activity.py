"""Activity feed, playback and sanitized-log HTTP handlers."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.services.automation_review import REVIEW_EVIDENCE_KEY, REVIEW_MEDIA_EXCLUDED_FIELDS
from app.services.retained_activity import ACTIVITY_SESSION_KEY, project_dashboard_activity

if TYPE_CHECKING:
    from app.services.dashboard_auth_manager import DashboardPrincipal
    from app.services.demo_manager import DemoManager
    from app.services.household_manager import HouseholdManager
    from app.services.log_manager import LogManager
    from app.services.playback_manager import PlaybackManager
    from app.services.settings_manager import SettingsManager
    from app.services.up_next_manager import UpNextManager


class UpNextShowRequest(BaseModel):
    show_title: str = Field(..., min_length=1, max_length=240)


@dataclass(kw_only=True)
class ActivityHandlers:
    recent_events: deque[dict[str, Any]]
    scrobble_stats: dict[str, int]
    demo_mgr: DemoManager
    playback_mgr: PlaybackManager
    cowatch_mgr: HouseholdManager
    log_mgr: LogManager
    get_dashboard_principal: Callable[[Request], DashboardPrincipal | None]
    is_admin_request: Callable[[Request], bool]
    mask_username: Callable[[str | None], str]
    save_recent_events: Callable[[], None]
    save_scrobble_stats: Callable[[], None]
    project_activity: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
    up_next_mgr: UpNextManager | None = None
    settings_mgr: SettingsManager | None = None
    notifier: Any = None
    on_events_cleared: Callable[[], Any] | None = None

    def get_events(
        self,
        request: Request,
        limit: Optional[int] = None,
        offset: int = 0,
        source_type: Optional[str] = None,
    ) -> dict[str, Any]:
        normalized_source_type = (source_type or "").strip().lower()
        if normalized_source_type not in {"stream", "manual_reconcile"}:
            normalized_source_type = ""
        if request.query_params.get("demo") == "true":
            all_demo = self.demo_mgr.get_demo_events()
            if normalized_source_type:
                all_demo = [ev for ev in all_demo if ev.get("source_type") == normalized_source_type]
            total_demo = len(all_demo)
            paged_demo = all_demo[offset : offset + limit] if limit is not None else all_demo
            return {"events": paged_demo, "total": total_demo}
        principal = self.get_dashboard_principal(request)
        is_admin = bool(principal and principal.role == "admin")
        raw_events = self.project_activity(list(self.recent_events))
        if normalized_source_type:
            raw_events = [ev for ev in raw_events if ev.get("source_type") == normalized_source_type]
        if principal and principal.role == "member":
            raw_events = [
                event
                for event in raw_events
                if str(event.get("user") or "").strip().lower() == principal.username.lower()
            ]
        total_count = len(raw_events)
        events: list[dict[str, Any]]
        if not is_admin:
            events = [
                project_dashboard_activity(ev, member=bool(principal), mask_username=self.mask_username)
                for ev in raw_events
            ]
        else:
            events = [
                {key: value for key, value in event.items() if key not in {REVIEW_EVIDENCE_KEY, ACTIVITY_SESSION_KEY}}
                for event in raw_events
            ]
            for ev in events:
                review = ev.get("review_payload")
                if isinstance(review, dict):
                    ev["review_payload"] = {
                        key: value for key, value in review.items() if key not in REVIEW_MEDIA_EXCLUDED_FIELDS
                    }
                show = ev.get("show_title") or (ev.get("title") if ev.get("type") == "show" else None)
                if not show and ev.get("media_payload") and ev.get("media_payload", {}).get("media_type") == "show":
                    show = ev["media_payload"].get("title")
                ev["is_cowatch_show"] = self.cowatch_mgr.is_cowatch_show(show) if show else False
                ev.setdefault("source_type", None)
        if limit is not None:
            events = events[offset : offset + limit]
        return {"events": events, "total": total_count}

    def clear_events(self, request: Request) -> dict[str, Any]:
        if request.query_params.get("demo") == "true":
            return {"status": "cleared"}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        self.recent_events.clear()
        self.save_recent_events()
        if self.on_events_cleared is not None:
            self.on_events_cleared()
        return {"status": "cleared"}

    def reset_stats_endpoint(self, request: Request) -> dict[str, Any]:
        """Reset scrobble statistics counters."""
        if request.query_params.get("demo") == "true":
            return {"status": "ok", "stats": self.demo_mgr.get_demo_stats()}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        for k in self.scrobble_stats:
            self.scrobble_stats[k] = 0
        self.save_scrobble_stats()
        return {"status": "ok", "stats": self.scrobble_stats}

    def get_playback_status(self, request: Request) -> dict[str, Any]:
        if request.query_params.get("demo") == "true":
            return {
                "active_sessions": [self.demo_mgr.get_demo_playback()],
                "recently_finished": None,
            }
        is_admin = self.is_admin_request(request)
        principal = self.get_dashboard_principal(request)
        member_profile = principal.username if principal and principal.role == "member" else None
        active_sessions = self.playback_mgr.get_active_sessions(is_admin=is_admin, profile_username=member_profile)
        if is_admin:
            for item in active_sessions:
                if item.get("is_manual"):
                    item["cowatch_available"] = False
                    continue
                if item.get("media_type") != "movie":
                    continue
                raw_session = self.playback_mgr.sessions.get(str(item.get("key") or ""))
                parsed = raw_session.get("parsed_media") if raw_session else None
                if parsed is not None:
                    override = item.get("cowatch_override")
                    include_targets = self.cowatch_mgr.resolve_targets(parsed, session_override="include")
                    item["cowatch_available"] = bool(include_targets)
                    eligible, reason = self.cowatch_mgr.check_cowatch_eligibility(parsed, session_override=override)
                    targets = self.cowatch_mgr.resolve_targets(parsed, session_override=override)
                    item["cowatch_effective"] = bool(targets or eligible)
                    item["cowatch_reason"] = reason
                else:
                    item["cowatch_available"] = False
        return {
            "active_sessions": active_sessions,
            "recently_finished": self.playback_mgr.get_recently_finished(
                is_admin=is_admin, profile_username=member_profile
            ),
        }

    async def get_system_logs(
        self,
        request: Request,
        lines: int = 150,
        source: str = "auto",
    ) -> dict[str, Any]:
        """Return sanitized server logs from journalctl or in-memory ring buffer."""
        if request.query_params.get("demo") == "true":
            return {
                "source": "demo (simulated journal)",
                "lines": self.demo_mgr.get_demo_logs(lines=lines),
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required to view logs")
        result = await self.log_mgr.get_logs(lines=lines, source=source)
        result["archive_settings"] = self.log_mgr.get_archive_settings()
        return result

    async def get_up_next(self, request: Request, days: int = 7, force: bool = False) -> dict[str, Any]:
        """Return Up Next episode suggestions and upcoming Sonarr/Radarr releases."""
        if request.query_params.get("demo") == "true":
            return self.demo_mgr.get_demo_up_next()
        principal = self.get_dashboard_principal(request)
        is_admin = bool(principal and principal.role == "admin")
        is_member = bool(principal and principal.role == "member")
        if self.up_next_mgr is None:
            return {
                "up_next": [],
                "upcoming": [],
                "up_next_count": 0,
                "upcoming_count": 0,
                "hidden_shows": [],
                "hidden_count": 0,
                "masked": not (is_admin or is_member),
                "sources": {"sonarr": False, "radarr": False},
                "days": max(1, min(int(days), 30)),
            }
        hidden_shows = (
            self.settings_mgr.get_up_next_hidden_shows() if (is_admin and self.settings_mgr is not None) else []
        )
        return await self.up_next_mgr.get_up_next(
            list(self.recent_events),
            days=days,
            username=principal.username if is_member and principal else None,
            mask_private=not (is_admin or is_member),
            force_refresh=bool(force and is_admin),
            hidden_shows=hidden_shows,
        )

    def hide_up_next_show(self, payload: UpNextShowRequest, request: Request) -> dict[str, Any]:
        """Hide a show title from the Up Next card (admin-only)."""
        title = payload.show_title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="show_title is required")
        if request.query_params.get("demo") == "true":
            return {"status": "hidden", "show_title": title, "hidden_shows": [title]}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if self.settings_mgr is None:
            raise HTTPException(status_code=503, detail="Settings manager unavailable")
        hidden = self.settings_mgr.hide_up_next_show(title)
        return {"status": "hidden", "show_title": title, "hidden_shows": hidden}

    def unhide_up_next_show(self, payload: UpNextShowRequest, request: Request) -> dict[str, Any]:
        """Restore a hidden show title to the Up Next card (admin-only)."""
        title = payload.show_title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="show_title is required")
        if request.query_params.get("demo") == "true":
            return {"status": "unhidden", "show_title": title, "hidden_shows": []}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if self.settings_mgr is None:
            raise HTTPException(status_code=503, detail="Settings manager unavailable")
        hidden = self.settings_mgr.unhide_up_next_show(title)
        return {"status": "unhidden", "show_title": title, "hidden_shows": hidden}

    async def check_up_next_alerts(self, request: Request) -> dict[str, Any]:
        """Manually run the upcoming premiere & Co-Watch drop alert check (admin-only)."""
        if request.query_params.get("demo") == "true":
            return {"status": "ok", "checked": 1, "sent": 1, "skipped_duplicate": 0}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if self.up_next_mgr is None:
            return {"status": "disabled", "checked": 0, "sent": 0, "skipped_duplicate": 0}
        try:
            return await self.up_next_mgr.check_and_notify_upcoming_drops(
                list(self.recent_events),
                notifier=self.notifier,
                settings_mgr=self.settings_mgr,
                days=1,
                force_refresh=True,
                raise_on_error=True,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail="Could not reach Sonarr calendar.") from exc


_ROUTES = (
    ("/api/events", "get_events", ["GET"]),
    ("/api/up-next", "get_up_next", ["GET"]),
    ("/api/up-next/hide", "hide_up_next_show", ["POST"]),
    ("/api/up-next/unhide", "unhide_up_next_show", ["POST"]),
    ("/api/up-next/check-alerts", "check_up_next_alerts", ["POST"]),
    ("/api/events/clear", "clear_events", ["POST"]),
    ("/api/stats/reset", "reset_stats_endpoint", ["POST"]),
    ("/api/playback", "get_playback_status", ["GET"]),
    ("/api/logs", "get_system_logs", ["GET"]),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    required = {name for _, name, _ in _ROUTES}
    missing = sorted(required - handlers.keys())
    if missing:
        raise ValueError(f"Missing activity route handlers: {', '.join(missing)}")
    router = APIRouter()
    for path, name, methods in _ROUTES:
        router.add_api_route(path, handlers[name], methods=methods, name=name, response_model=None)
    return router

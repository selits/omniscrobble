"""Activity feed, playback and sanitized-log HTTP handlers."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from fastapi import APIRouter, HTTPException, Request

from app.services.automation_review import REVIEW_EVIDENCE_KEY, REVIEW_MEDIA_EXCLUDED_FIELDS
from app.services.decision_trace import project_member_decision_trace
from app.services.retained_activity import ACTIVITY_SESSION_KEY

if TYPE_CHECKING:
    from app.services.dashboard_auth_manager import DashboardPrincipal
    from app.services.demo_manager import DemoManager
    from app.services.household_manager import HouseholdManager
    from app.services.log_manager import LogManager
    from app.services.playback_manager import PlaybackManager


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

    def get_events(self, request: Request, limit: Optional[int] = None, offset: int = 0) -> dict[str, Any]:
        if request.query_params.get("demo") == "true":
            all_demo = self.demo_mgr.get_demo_events()
            total_demo = len(all_demo)
            paged_demo = all_demo[offset : offset + limit] if limit is not None else all_demo
            return {"events": paged_demo, "total": total_demo}
        principal = self.get_dashboard_principal(request)
        is_admin = bool(principal and principal.role == "admin")
        raw_events = self.project_activity(list(self.recent_events))
        if principal and principal.role == "member":
            raw_events = [
                event
                for event in raw_events
                if str(event.get("user") or "").strip().lower() == principal.username.lower()
            ]
        total_count = len(raw_events)
        events: list[dict[str, Any]]
        if principal and principal.role == "member":
            events = [
                {
                    "event_id": ev.get("event_id"),
                    "operation_id": ev.get("operation_id"),
                    "timestamp": ev.get("timestamp"),
                    "user": ev.get("user"),
                    "server": ev.get("server"),
                    "event": ev.get("event"),
                    "action": ev.get("action"),
                    "title": ev.get("title"),
                    "type": ev.get("type"),
                    "show_title": ev.get("show_title"),
                    "progress": ev.get("progress"),
                    "is_anime": bool(ev.get("is_anime", False)),
                    "tracker_delivery": dict(ev.get("tracker_delivery") or {}),
                    "tracker_delivery_details": dict(ev.get("tracker_delivery_details") or {}),
                    "delivery_status": ev.get("delivery_status"),
                    "result_status": ev.get("result_status"),
                    "rule_evaluation": {
                        key: value
                        for key, value in (ev.get("rule_evaluation") or {}).items()
                        if key not in {"profiles", "trackers"}
                    },
                    "decision_trace": project_member_decision_trace(
                        ev.get("decision_trace"),
                        ev.get("tracker_delivery"),
                    ),
                }
                for ev in raw_events
            ]
        elif not is_admin:
            events = [
                {
                    "timestamp": ev.get("timestamp"),
                    "user": self.mask_username(ev.get("user")),
                    "event": ev.get("event"),
                    "action": ev.get("action"),
                    "title": ev.get("title"),
                    "type": ev.get("type"),
                    "show_title": None,
                    "progress": ev.get("progress"),
                    "is_anime": bool(ev.get("is_anime", False)),
                    "tracker_delivery": {
                        str(tracker): state
                        for tracker, state in (ev.get("tracker_delivery") or {}).items()
                        if tracker in {"trakt", "simkl", "anilist", "mal", "tmdb", "letterboxd"}
                        and state in {"success", "queued", "failed", "skipped"}
                    },
                    "delivery_status": ev.get("delivery_status"),
                    "result_status": ev.get("result_status"),
                    "cowatch_status": None,
                }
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


_ROUTES = (
    ("/api/events", "get_events", ["GET"]),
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

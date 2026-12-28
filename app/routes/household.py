"""Co-watch and household rule HTTP handlers and route bindings."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.plex_parser import ParsedMedia
from app.routes.route_binding import RouteSpec, create_bound_router
from app.services.household_manager import LEGACY_COWATCH_RULE_ID
from app.services.result_normalizer import RetryDisposition, delivery_outcome
from app.services.user_manager import is_valid_named_profile, named_profile_key

if TYPE_CHECKING:
    from app.clients.sonarr_client import SonarrClient
    from app.config import Config
    from app.services.cowatch_manager import CoWatchManager
    from app.services.demo_manager import DemoManager
    from app.services.household_manager import HouseholdManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.playback_manager import PlaybackManager
    from app.services.queue_manager import QueueManager
    from app.services.user_manager import UserClientManager

_ROUTES: tuple[RouteSpec, ...] = (
    ("/api/cowatch", "get_cowatch_details", ("GET",), {}),
    ("/api/cowatch/shows", "add_cowatch_show", ("POST",), {}),
    ("/api/cowatch/shows", "delete_cowatch_show", ("DELETE",), {}),
    ("/api/cowatch/devices", "add_cowatch_device", ("POST",), {}),
    ("/api/cowatch/devices", "delete_cowatch_device", ("DELETE",), {}),
    ("/api/sonarr/shows", "get_sonarr_shows", ("GET",), {}),
    ("/api/cowatch/sync", "cowatch_manual_sync", ("POST",), {}),
    ("/api/cowatch/settings", "update_cowatch_settings", ("POST",), {}),
    ("/api/cowatch/session-override", "set_cowatch_session_override", ("POST",), {}),
    ("/api/cowatch/trackers", "get_cowatch_trackers_status", ("GET",), {}),
    ("/api/household/rules", "get_household_rules", ("GET",), {}),
    ("/api/household/rules", "save_household_rule", ("POST",), {}),
    ("/api/household/rules/{rule_id}", "delete_household_rule", ("DELETE",), {}),
    ("/api/household/rules/{rule_id}/toggle", "toggle_household_rule", ("POST",), {}),
)


class AddShowRequest(BaseModel):
    show: str


class CowatchSyncRequest(BaseModel):
    media_type: str
    title: str
    year: Optional[int] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    ids: dict[str, Any] = {}
    target_user: Optional[str] = None


class AddDeviceRequest(BaseModel):
    device: str


class CowatchSettingsRequest(BaseModel):
    co_watch_movies: Optional[bool] = None


class CowatchSessionOverrideRequest(BaseModel):
    session_key: str
    mode: Literal["include", "exclude", "default"]


class HouseholdRuleRequest(BaseModel):
    id: Optional[str] = None
    name: str
    targets: list[str]
    devices: Optional[list[str]] = None
    shows: Optional[list[str]] = None
    media_types: Optional[list[str]] = None
    enabled: Optional[bool] = True


@dataclass(kw_only=True)
class HouseholdHandlers:
    """Co-watch partner, device, session-override and household routing HTTP handlers."""

    config: type[Config]
    cowatch_mgr: CoWatchManager
    household_mgr: HouseholdManager
    user_mgr: UserClientManager
    demo_mgr: DemoManager
    sonarr: SonarrClient
    playback_mgr: PlaybackManager
    queue_mgr: QueueManager
    multi_tracker: MultiTrackerManager
    is_admin_request: Callable[[Request], bool]
    mask_username: Callable[[str | None], str]
    is_temporary_error: Callable[[Any], bool]

    def get_cowatch_details(self, request: Request) -> dict[str, Any]:
        is_admin = self.is_admin_request(request)
        status = self.cowatch_mgr.get_status()
        if not is_admin:
            return {
                "status": {
                    "co_watch_user": "●●●●●●●●" if status.get("co_watch_user") else None,
                    "enabled": bool(status.get("enabled")),
                    "shows_count": len(status.get("shows", [])),
                    "shows": [],
                    "co_watch_players": [],
                },
                "configured_users": [],
            }
        return {
            "status": status,
            "configured_users": self.user_mgr.list_configured_users(),
        }

    def add_cowatch_show(self, payload: AddShowRequest, request: Request) -> dict[str, Any]:
        if request and request.query_params.get("demo") == "true":
            current = self.demo_mgr.get_demo_cowatch_shows()
            if payload.show and payload.show not in current:
                current.append(payload.show)
            return {"status": "ok", "shows": sorted(current, key=lambda x: x.lower())}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if not payload.show.strip():
            raise HTTPException(status_code=400, detail="Show name cannot be empty")
        shows = self.cowatch_mgr.add_show(payload.show)
        return {"status": "ok", "shows": shows}

    def delete_cowatch_show(self, show: str, request: Request) -> dict[str, Any]:
        if request and request.query_params.get("demo") == "true":
            current = [s for s in self.demo_mgr.get_demo_cowatch_shows() if s.lower() != show.lower()]
            return {"status": "ok", "shows": sorted(current, key=lambda x: x.lower())}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        shows = self.cowatch_mgr.remove_show(show)
        return {"status": "ok", "shows": shows}

    def add_cowatch_device(self, payload: AddDeviceRequest, request: Request) -> dict[str, Any]:
        if request and request.query_params.get("demo") == "true":
            devices = self.demo_mgr.add_demo_cowatch_device(payload.device)
            return {"status": "ok", "devices": devices}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if not payload.device.strip():
            raise HTTPException(status_code=400, detail="Device name cannot be empty")
        devices = self.cowatch_mgr.add_device(payload.device)
        return {"status": "ok", "devices": devices}

    def delete_cowatch_device(self, device: str, request: Request) -> dict[str, Any]:
        if request and request.query_params.get("demo") == "true":
            devices = self.demo_mgr.remove_demo_cowatch_device(device)
            return {"status": "ok", "devices": devices}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        devices = self.cowatch_mgr.remove_device(device)
        return {"status": "ok", "devices": devices}

    async def get_sonarr_shows(
        self, request: Request, q: str = "", limit: int = 15, exclude_shared: bool = True
    ) -> dict[str, Any]:
        """Search series from Sonarr for Co-Watch autocomplete, excluding already whitelisted shows."""
        if request and request.query_params.get("demo") == "true":
            return {"configured": True, "shows": self.demo_mgr.get_demo_sonarr_shows(q)}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if not self.sonarr.is_configured:
            return {"configured": False, "shows": []}
        exclude = self.cowatch_mgr.get_shows() if exclude_shared else None
        shows = await self.sonarr.search_series(query=q, limit=limit, exclude=exclude)
        return {"configured": True, "shows": shows}

    async def cowatch_manual_sync(self, payload: CowatchSyncRequest, request: Request) -> dict[str, Any]:
        if request and request.query_params.get("demo") == "true":
            return {"status": "success", "result": {"synced": True}}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        target_user = payload.target_user or self.config.CO_WATCH_USER
        if not target_user:
            raise HTTPException(status_code=400, detail="No co-watch target user configured")
        if not is_valid_named_profile(target_user):
            raise HTTPException(status_code=400, detail="Co-watch target must be a valid named profile.")
        target_user = named_profile_key(target_user)
        media = ParsedMedia(
            event="manual.cowatch",
            username=target_user,
            media_type=payload.media_type,
            title=payload.title,
            year=payload.year,
            ids=payload.ids or {},
        )
        media._explicit_viewing = True
        eligibility = self.multi_tracker.eligibility.execution(media, "trakt", "history")
        if not eligibility.eligible:
            return {
                "status": "success",
                "target_user": target_user,
                "result": {"status": "skipped", "reason": eligibility.reason},
            }
        cw_client = self.user_mgr.get_client(target_user)
        if not cw_client.is_authenticated():
            raise HTTPException(status_code=400, detail=f"User '{target_user}' Trakt account is not authenticated")

        if payload.media_type == "episode":
            history_payload: dict[str, Any] = {
                "shows": [
                    {
                        "title": payload.title,
                        "seasons": [
                            {
                                "number": payload.season if payload.season is not None else 1,
                                "episodes": [{"number": payload.episode if payload.episode is not None else 1}],
                            }
                        ],
                    }
                ]
            }
            if payload.year:
                history_payload["shows"][0]["year"] = payload.year
            if payload.ids:
                history_payload["shows"][0]["ids"] = payload.ids
        else:
            movie_item: dict[str, Any] = {"title": payload.title}
            if payload.year:
                movie_item["year"] = payload.year
            if payload.ids:
                movie_item["ids"] = payload.ids
            history_payload = {"movies": [movie_item]}

        res = await self.multi_tracker.eligibility.send(
            media, "trakt", "history", cw_client.sync_history(history_payload)
        )
        if self.is_temporary_error(res):
            outcome = delivery_outcome(res, duplicate_sensitive=True)
            reason = str(res.get("error", ""))
            if outcome.retry == RetryDisposition.CONFIRM_HISTORY:
                reason = "Outcome uncertain after manual household delivery; retry may duplicate watch history."
            self.queue_mgr.enqueue(
                "sync_history",
                history_payload,
                error=reason,
                username=target_user,
                status=outcome.queue_status,
                eligibility_media=media,
                source_service="dashboard",
                household=True,
            )
        return {"status": "success", "target_user": target_user, "result": res}

    def update_cowatch_settings(self, payload: CowatchSettingsRequest, request: Request) -> dict[str, Any]:
        if request and request.query_params.get("demo") == "true":
            return {
                "status": "ok",
                "co_watch_movies": payload.co_watch_movies if payload.co_watch_movies is not None else False,
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if payload.co_watch_movies is not None:
            self.cowatch_mgr.set_cowatch_movies(payload.co_watch_movies)
        return {"status": "ok", "co_watch_movies": self.cowatch_mgr.config.CO_WATCH_MOVIES}

    def set_cowatch_session_override(self, payload: CowatchSessionOverrideRequest, request: Request) -> dict[str, Any]:
        """Set or clear a live per-session Co-Watch override for an active movie playback."""
        if request and request.query_params.get("demo") == "true":
            override_val = None if payload.mode == "default" else payload.mode
            return {
                "status": "ok",
                "session_key": payload.session_key,
                "mode": payload.mode,
                "cowatch_override": override_val,
                "cowatch_effective": payload.mode == "include",
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        override_val = None if payload.mode == "default" else payload.mode
        try:
            session = self.playback_mgr.set_cowatch_override(payload.session_key, override_val)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if session is None:
            raise HTTPException(status_code=404, detail="Active playback session not found.")
        manual = session.get("manual_playback")
        effective = False
        reason = ""
        if isinstance(manual, dict):
            has_partner = bool(manual.get("cowatch_partner") or is_valid_named_profile(self.config.CO_WATCH_USER))
            intended = self.playback_mgr.effective_manual_cowatch(session)
            effective = intended and has_partner
            if override_val == "exclude":
                reason = "Manual session Co-Watch excluded by override."
            elif intended and not has_partner:
                reason = "No valid Co-Watch partner configured."
            elif effective:
                reason = "Manual session Co-Watch enabled."
            else:
                reason = "Manual session set to Solo."
        else:
            parsed = session.get("parsed_media")
            if parsed is not None:
                eligible, reason = self.cowatch_mgr.check_cowatch_eligibility(parsed, session_override=override_val)
                targets = self.cowatch_mgr.resolve_targets(parsed, session_override=override_val)
                effective = bool(targets or eligible)
        return {
            "status": "ok",
            "session_key": payload.session_key,
            "mode": payload.mode,
            "cowatch_override": override_val,
            "cowatch_effective": effective,
            "cowatch_reason": reason,
        }

    def get_cowatch_trackers_status(self, request: Request) -> dict[str, Any]:
        """Return configured and authenticated trackers matrix for the co-watch partner."""
        is_demo = request.query_params.get("demo") == "true"
        if is_demo:
            return dict(self.demo_mgr.get_demo_cowatch_trackers())
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to inspect household tracker status.")
        target_user = request.query_params.get("user") or self.config.CO_WATCH_USER
        if not target_user:
            return {"configured": False, "user": None, "trackers": {}}
        if not is_valid_named_profile(target_user):
            raise HTTPException(status_code=400, detail="Household target must be a valid named profile.")
        target_user = named_profile_key(target_user)
        trackers = self.user_mgr.get_user_trackers_status(target_user)
        is_admin = self.is_admin_request(request)
        display_user = target_user if is_admin else self.mask_username(target_user)
        return {
            "configured": True,
            "user": display_user,
            "raw_user": target_user if is_admin else None,
            "trackers": trackers,
        }

    def get_household_rules(self, request: Request) -> dict[str, Any]:
        """Return configured household multi-tenant routing rules."""
        is_demo = request.query_params.get("demo") == "true"
        if is_demo:
            demo_rules = self.demo_mgr.get_demo_household_rules()
            demo_partner_rule = {
                "id": LEGACY_COWATCH_RULE_ID,
                "name": "Default Co-Watch Partner",
                "targets": ["demo_partner"],
                "devices": list(self.demo_mgr.get_demo_cowatch_devices()),
                "shows": list(self.demo_mgr.get_demo_cowatch_shows()),
                "media_types": ["episode"],
                "enabled": True,
                "source": "legacy_cowatch",
                "read_only": True,
            }
            demo_effective = [
                demo_partner_rule,
                *[{**rule, "source": "household_rule", "read_only": False} for rule in demo_rules],
            ]
            return {"status": "ok", "rules": demo_rules, "effective_rules": demo_effective}
        is_admin = self.is_admin_request(request)
        rules = self.household_mgr.get_rules()
        if not is_admin:
            rules = [{"enabled": bool(rule.get("enabled")), "targets": []} for rule in rules]
            return {"status": "ok", "rules": rules}
        return {"status": "ok", "rules": rules, "effective_rules": self.household_mgr.get_effective_rules()}

    def save_household_rule(self, payload: HouseholdRuleRequest, request: Request) -> dict[str, Any]:
        """Create or update a household multi-tenant routing rule."""
        if request.query_params.get("demo") == "true":
            demo_rule = self.demo_mgr.add_demo_household_rule(payload.model_dump())
            return {"status": "ok", "rule": demo_rule}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        cleaned_rule_id = payload.id.strip() if payload.id else None
        if cleaned_rule_id == LEGACY_COWATCH_RULE_ID:
            raise HTTPException(status_code=400, detail="Default Co-Watch rule cannot be modified as a custom rule.")

        clean_targets = [t.strip() for t in payload.targets if t and t.strip()]
        if not clean_targets:
            raise HTTPException(status_code=400, detail="Rule must have at least one target username")
        if any(not is_valid_named_profile(t) for t in clean_targets):
            raise HTTPException(status_code=400, detail="Rule targets must be valid named profiles.")
        clean_targets = [named_profile_key(t) for t in clean_targets]

        if cleaned_rule_id:
            existing = self.household_mgr.update_rule(cleaned_rule_id, payload.model_dump(exclude_unset=True))
            if existing:
                return {"status": "ok", "rule": existing}

        rule = self.household_mgr.add_rule(
            name=payload.name,
            targets=clean_targets,
            devices=payload.devices,
            shows=payload.shows,
            media_types=payload.media_types,
            enabled=True if payload.enabled is None else payload.enabled,
            rule_id=cleaned_rule_id,
        )
        return {"status": "ok", "rule": rule}

    def delete_household_rule(self, rule_id: str, request: Request) -> dict[str, Any]:
        """Delete a household routing rule by ID."""
        if request.query_params.get("demo") == "true":
            self.demo_mgr.delete_demo_household_rule(rule_id)
            return {"status": "ok", "deleted": True}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        deleted = self.household_mgr.delete_rule(rule_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Rule not found")
        return {"status": "ok", "deleted": True}

    def toggle_household_rule(self, rule_id: str, request: Request) -> dict[str, Any]:
        """Toggle enabled status of a household routing rule."""
        if request.query_params.get("demo") == "true":
            new_state = self.demo_mgr.toggle_demo_household_rule(rule_id)
            return {"status": "ok", "enabled": new_state}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        new_state = self.household_mgr.toggle_rule(rule_id)
        if new_state is None:
            raise HTTPException(status_code=404, detail="Rule not found")
        return {"status": "ok", "enabled": new_state}


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    return create_bound_router(handlers, _ROUTES, "household")

"""Global and personal Incognito pause status and controls."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from app.plex_parser import ParsedMedia
from app.services.incognito_manager import (
    MAX_PAUSE_DURATION_MINUTES,
    MIN_PAUSE_DURATION_MINUTES,
    IncognitoManager,
    PlaybackSessionIdentity,
)
from app.services.incognito_store import IncognitoStoreError
from app.services.operation_conversion import source_facts_from_media
from app.services.playback_manager import PlaybackManager


class IncognitoPauseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duration_minutes: int | None = 60

    @field_validator("duration_minutes", mode="before")
    @classmethod
    def validate_duration(cls, value: Any) -> int | None:
        if value is None:
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not (MIN_PAUSE_DURATION_MINUTES <= value <= MAX_PAUSE_DURATION_MINUTES)
        ):
            raise ValueError(
                f"Choose a duration between {MIN_PAUSE_DURATION_MINUTES} and {MAX_PAUSE_DURATION_MINUTES} minutes, "
                "or null for an indefinite pause."
            )
        return value


class IncognitoSkipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{24}$")


@contextmanager
def _protection_store_access() -> Iterator[None]:
    try:
        yield
    except (IncognitoStoreError, OSError, sqlite3.Error) as exc:
        raise HTTPException(
            status_code=503, detail="Incognito protection is unavailable. Viewing writes are held."
        ) from exc


class IncognitoHandlers:
    """Incognito operations whose authority and audit dependencies are explicit."""

    def __init__(
        self,
        *,
        incognito_mgr: IncognitoManager,
        playback_mgr: PlaybackManager,
        dashboard_auth_mgr: Any,
        is_admin_request: Callable[[Request], bool],
        get_dashboard_principal: Callable[[Request], Any],
        require_dashboard_permission: Callable[..., Any],
        refresh_diary_snapshot: Callable[[], None],
        refresh_expired_diary_snapshot: Callable[[], None] | None = None,
        on_state_change: Callable[[str, str | None, str | None, bool], None] | None = None,
    ) -> None:
        self.incognito_mgr = incognito_mgr
        self.playback_mgr = playback_mgr
        self.dashboard_auth_mgr = dashboard_auth_mgr
        self.is_admin_request = is_admin_request
        self.get_dashboard_principal = get_dashboard_principal
        self.require_dashboard_permission = require_dashboard_permission
        self.refresh_diary_snapshot = refresh_diary_snapshot
        self.refresh_expired_diary_snapshot = refresh_expired_diary_snapshot
        self.on_state_change = on_state_change

    def _notify_state_change(
        self,
        scope: str,
        username: str | None = None,
        privacy_owner_id: str | None = None,
        *,
        session_skipped: bool = False,
    ) -> None:
        if self.on_state_change is not None:
            self.on_state_change(scope, username, privacy_owner_id, session_skipped)

    def _require_admin(self, request: Request) -> None:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

    def _require_personal_account(self, request: Request) -> Any:
        principal = self.require_dashboard_permission(request, "view_activity")
        if not principal or principal.source != "local_account":
            raise HTTPException(status_code=401, detail="Sign in with a local dashboard account for personal controls.")
        return principal

    def _record_change(self, request: Request, action: str, subject: str) -> None:
        principal = self.get_dashboard_principal(request)
        actor = str(getattr(principal, "username", "admin") or "admin")
        try:
            self.refresh_diary_snapshot()
        except OSError as exc:
            raise HTTPException(
                status_code=503,
                detail="Incognito was updated. The app-managed Letterboxd CSV could not be refreshed.",
            ) from exc
        finally:
            self.dashboard_auth_mgr.record_audit(actor, action, subject)

    @staticmethod
    def _iso_timestamp(value: float | None) -> str | None:
        return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None

    def status(self, request: Request) -> dict[str, Any]:
        self._require_admin(request)
        if self.refresh_expired_diary_snapshot is not None:
            self.refresh_expired_diary_snapshot()
        status = self.incognito_mgr.global_status()
        global_pause = status.pause
        global_schedule = status.active_schedule
        available = status.coverage != "unavailable"
        active_source = status.global_active_source if available else None
        started_at = (
            global_pause.started_at if global_pause else (global_schedule.started_at if global_schedule else None)
        )
        expires_at = (
            global_pause.expires_at if global_pause else (global_schedule.expires_at if global_schedule else None)
        )
        return {
            "active": None if not available else (global_pause is not None or global_schedule is not None),
            "protection_coverage": status.coverage,
            "viewing_held": status.viewing_held,
            "scope": "global",
            "started_at": self._iso_timestamp(started_at),
            "expires_at": self._iso_timestamp(expires_at),
            "indefinite": bool(global_pause and global_pause.expires_at is None),
            "active_source": active_source,
            "active_schedule_name": global_schedule.name if (available and global_schedule) else None,
            "active_rule_count": status.active_rule_count if available else 0,
        }

    def enable(self, payload: IncognitoPauseRequest, request: Request) -> dict[str, Any]:
        self._require_admin(request)
        duration_seconds = payload.duration_minutes * 60 if payload.duration_minutes is not None else None
        with _protection_store_access():
            pause = self.incognito_mgr.activate_pause("global", duration_seconds=duration_seconds)
        duration_label = f"{payload.duration_minutes}m" if payload.duration_minutes is not None else "indefinite"
        self._record_change(request, "incognito_global_pause_enabled", duration_label)
        self._notify_state_change("global")
        return {
            "status": "paused",
            "scope": "global",
            "started_at": self._iso_timestamp(pause.started_at),
            "expires_at": self._iso_timestamp(pause.expires_at),
            "indefinite": pause.expires_at is None,
        }

    def disable(self, request: Request) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            resumed = self.incognito_mgr.resume_pause("global")
        self._record_change(request, "incognito_global_pause_resumed", "global")
        self._notify_state_change("global")
        status = self.incognito_mgr.global_status()
        return {
            "status": "held" if status.viewing_held else "active",
            "scope": "global",
            "resumed": resumed,
            "protection_coverage": status.coverage,
            "viewing_held": status.viewing_held,
        }

    def personal_status(self, request: Request) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        if self.refresh_expired_diary_snapshot is not None:
            self.refresh_expired_diary_snapshot()
        status = self.incognito_mgr.personal_status(principal.privacy_owner_id)
        personal = status.personal_pause
        personal_schedule = status.personal_schedule
        bindings = self.dashboard_auth_mgr.get_media_bindings(principal.username)
        available = status.coverage != "unavailable"
        active_source = status.personal_active_source if available else None
        started_at = personal.started_at if personal else (personal_schedule.started_at if personal_schedule else None)
        expires_at = personal.expires_at if personal else (personal_schedule.expires_at if personal_schedule else None)
        return {
            "scope": "personal",
            "active": (personal is not None or personal_schedule is not None) if available else None,
            "global_active": (status.pause is not None or status.active_schedule is not None) if available else None,
            "protection_coverage": status.coverage,
            "viewing_held": status.viewing_held,
            "binding_required": not bool(bindings),
            "started_at": self._iso_timestamp(started_at),
            "expires_at": self._iso_timestamp(expires_at),
            "indefinite": bool(personal and personal.expires_at is None),
            "active_source": active_source,
            "active_schedule_name": personal_schedule.name if (available and personal_schedule) else None,
            "active_rule_count": status.active_rule_count if available else 0,
        }

    def enable_personal(self, payload: IncognitoPauseRequest, request: Request) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        if not self.dashboard_auth_mgr.get_media_bindings(principal.username):
            raise HTTPException(status_code=409, detail="Link a verified media-server profile before pausing tracking.")
        duration_seconds = payload.duration_minutes * 60 if payload.duration_minutes is not None else None
        with _protection_store_access():
            pause = self.incognito_mgr.activate_pause(
                "personal", principal.privacy_owner_id, duration_seconds=duration_seconds
            )
        duration_label = f"{payload.duration_minutes}m" if payload.duration_minutes is not None else "indefinite"
        self._record_change(request, "incognito_personal_pause_enabled", duration_label)
        self._notify_state_change("personal", principal.username, principal.privacy_owner_id)
        return {
            "status": "paused",
            "scope": "personal",
            "started_at": self._iso_timestamp(pause.started_at),
            "expires_at": self._iso_timestamp(pause.expires_at),
            "indefinite": pause.expires_at is None,
        }

    def disable_personal(self, request: Request) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        with _protection_store_access():
            resumed = self.incognito_mgr.resume_pause("personal", principal.privacy_owner_id)
        self._record_change(request, "incognito_personal_pause_resumed", principal.username)
        self._notify_state_change("personal", principal.username, principal.privacy_owner_id)
        status = self.incognito_mgr.personal_status(principal.privacy_owner_id)
        return {
            "status": "held" if status.viewing_held else "active",
            "scope": "personal",
            "resumed": resumed,
            "protection_coverage": status.coverage,
            "viewing_held": status.viewing_held,
        }

    def _active_candidates(self, owner_id: str | None = None) -> dict[str, dict[str, Any]]:
        status = self.incognito_mgr.global_status()
        if status.coverage == "unavailable":
            raise IncognitoStoreError("Incognito protection is unavailable.")
        if status.coverage == "incomplete" or status.pause is not None:
            return {}
        candidates = {}
        # Use the live snapshot for targeting. The public playback projection
        # deliberately strips the upstream identity used to prove the match.
        for visible in self.playback_mgr.get_active_sessions():
            session = self.playback_mgr.sessions.get(visible["key"])
            if session is None:
                continue
            media = session.get("parsed_media")
            if not isinstance(media, ParsedMedia) or media.server_type not in {"jellyfin", "emby", "plex"}:
                continue
            facts = source_facts_from_media(media)
            if owner_id is not None and (
                self.dashboard_auth_mgr.resolve_media_owner(media.server_type, facts["instance"], facts["account"])
                != owner_id
            ):
                continue
            identity = PlaybackSessionIdentity(
                media.server_type,
                facts["instance"],
                facts["account"],
                facts["session_id"],
                player_id=facts["player_id"],
                native_item_id=media.rating_key,
            )
            _, confidence = identity.key_and_confidence()
            possible_plex_match = (
                media.server_type == "plex"
                and confidence == "possible"
                and identity.fields()["player_id"] is not None
                and identity.fields()["native_item_id"] is not None
            )
            if confidence != "confirmed" and not possible_plex_match:
                continue
            decision = self.incognito_mgr.get_decision(identity)
            native_item = identity.fields()["native_item_id"]
            if (
                decision
                and decision.decision == "allowed"
                and (owner_id is None or decision.owner_id == owner_id)
                and decision.identity_confidence == confidence
                and decision.ended_at is None
                and native_item
                and decision.identity.native_item_id == native_item
            ):
                candidates[decision.decision_id] = {
                    "key": visible["key"],
                    "title": session["title"],
                    "player": session["player"],
                    "_incognito_confidence": confidence,
                    "_playback_snapshot": session,
                }
        return candidates

    def sessions(self, request: Request) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            candidates = self._active_candidates()
        return {
            "sessions": [
                {
                    "session_id": token,
                    "title": session["title"],
                    "player": session["player"],
                    "match_confidence": session["_incognito_confidence"],
                }
                for token, session in candidates.items()
            ]
        }

    def _skip_playback(self, session_id: str, owner_id: str | None = None) -> dict[str, Any]:
        with _protection_store_access():
            session = self._active_candidates(owner_id=owner_id).get(session_id)
            if session is None or not self.incognito_mgr.skip_session(
                session_id,
                allow_possible_plex_match=session.get("_incognito_confidence") == "possible",
            ):
                raise HTTPException(status_code=409, detail="This playback can no longer be skipped.")
            return session

    def _remove_selected_snapshot(self, session: dict[str, Any]) -> None:
        # A webhook can replace this snapshot while the worker persists the skip.
        key = session["key"]
        if self.playback_mgr.sessions.get(key) is session["_playback_snapshot"]:
            self.playback_mgr.sessions.pop(key, None)

    async def skip(self, payload: IncognitoSkipRequest, request: Request) -> dict[str, str]:
        self._require_admin(request)
        session = await run_in_threadpool(self._skip_playback, payload.session_id)
        self._remove_selected_snapshot(session)
        await run_in_threadpool(self._record_change, request, "incognito_session_skipped", "playback")
        self._notify_state_change("global", session_skipped=True)
        return {"status": "private"}

    def personal_sessions(self, request: Request) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        if not self.dashboard_auth_mgr.get_media_bindings(principal.username):
            return {"sessions": []}
        with _protection_store_access():
            candidates = self._active_candidates(owner_id=principal.privacy_owner_id)
        return {
            "sessions": [
                {
                    "session_id": token,
                    "title": session["title"],
                    "player": session["player"],
                    "match_confidence": session["_incognito_confidence"],
                }
                for token, session in candidates.items()
            ]
        }

    async def skip_personal(self, payload: IncognitoSkipRequest, request: Request) -> dict[str, str]:
        principal = self._require_personal_account(request)
        session = await run_in_threadpool(self._skip_playback, payload.session_id, principal.privacy_owner_id)
        self._remove_selected_snapshot(session)
        await run_in_threadpool(self._record_change, request, "incognito_personal_session_skipped", "playback")
        self._notify_state_change("personal", principal.username, principal.privacy_owner_id, session_skipped=True)
        return {"status": "private"}


_ROUTES = (
    ("/api/incognito/status", "status", ["GET"]),
    ("/api/incognito/enable", "enable", ["POST"]),
    ("/api/incognito/disable", "disable", ["POST"]),
    ("/api/incognito/sessions", "sessions", ["GET"]),
    ("/api/incognito/skip-session", "skip", ["POST"]),
    ("/api/incognito/personal/status", "personal_status", ["GET"]),
    ("/api/incognito/personal/enable", "enable_personal", ["POST"]),
    ("/api/incognito/personal/disable", "disable_personal", ["POST"]),
    ("/api/incognito/personal/sessions", "personal_sessions", ["GET"]),
    ("/api/incognito/personal/skip-session", "skip_personal", ["POST"]),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    required = {name for _, name, _ in _ROUTES}
    missing = sorted(required - handlers.keys())
    if missing:
        raise ValueError(f"Missing Incognito route handlers: {', '.join(missing)}")
    router = APIRouter(tags=["Incognito"])
    for path, name, methods in _ROUTES:
        router.add_api_route(path, handlers[name], methods=methods, name=name, response_model=None)
    return router

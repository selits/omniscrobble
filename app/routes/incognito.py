"""Global and personal Incognito pause status and controls."""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from app.plex_parser import ParsedMedia
from app.services.incognito_manager import (
    MAX_PAUSE_DURATION_MINUTES,
    MIN_PAUSE_DURATION_MINUTES,
    IncognitoManager,
    PlaybackSessionIdentity,
)
from app.services.incognito_store import (
    MAX_EXCLUSION_LABEL_LENGTH,
    IncognitoStoreError,
    normalize_canonical_ids,
    validate_timezone,
)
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


def _require_strict_bool(value: Any, field_name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a boolean.")
    return value


def _require_strict_int(value: Any, field_name: str, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{field_name} must be an integer.")
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is not None:
            raise ValueError(f"{field_name} must be between {minimum} and {maximum}.")
        raise ValueError(f"{field_name} must be at least {minimum}.")
    return value


class IncognitoExclusionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    media_kind: Literal["movie", "series", "episode"]
    canonical_ids: dict[str, str | int]
    season: int | None = None
    episode: int | None = None
    label: str = ""

    @field_validator("canonical_ids", mode="before")
    @classmethod
    def _validate_canonical_ids(cls, value: Any) -> dict[str, str]:
        return normalize_canonical_ids(value)

    @field_validator("season", mode="before")
    @classmethod
    def _validate_season(cls, value: Any) -> int | None:
        if value is None:
            return None
        return _require_strict_int(value, "season", 0)

    @field_validator("episode", mode="before")
    @classmethod
    def _validate_episode(cls, value: Any) -> int | None:
        if value is None:
            return None
        return _require_strict_int(value, "episode", 0)

    @field_validator("label", mode="before")
    @classmethod
    def _validate_label(cls, value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("label must be a string.")
        cleaned = value.strip()
        if len(cleaned) > MAX_EXCLUSION_LABEL_LENGTH:
            raise ValueError(f"label must be {MAX_EXCLUSION_LABEL_LENGTH} characters or fewer.")
        return cleaned

    @model_validator(mode="after")
    def _validate_coordinates(self) -> IncognitoExclusionCreateRequest:
        if self.media_kind == "episode":
            if self.season is None or self.episode is None:
                raise ValueError("Episode exclusion rules require both season and episode.")
        elif self.season is not None or self.episode is not None:
            raise ValueError("Only episode exclusion rules may specify season or episode.")
        return self


class IncognitoExclusionPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: bool

    @field_validator("active", mode="before")
    @classmethod
    def _validate_active(cls, value: Any) -> bool:
        return _require_strict_bool(value, "active")


class IncognitoScheduleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    days_mask: int
    start_minute: int
    end_minute: int
    timezone: str
    active: bool = True

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("name is required.")
        cleaned = value.strip()
        if len(cleaned) > 64:
            raise ValueError("name must be 64 characters or fewer.")
        return cleaned

    @field_validator("days_mask", mode="before")
    @classmethod
    def _validate_days_mask(cls, value: Any) -> int:
        return _require_strict_int(value, "days_mask", 1, 127)

    @field_validator("start_minute", mode="before")
    @classmethod
    def _validate_start_minute(cls, value: Any) -> int:
        return _require_strict_int(value, "start_minute", 0, 1439)

    @field_validator("end_minute", mode="before")
    @classmethod
    def _validate_end_minute(cls, value: Any) -> int:
        return _require_strict_int(value, "end_minute", 0, 1439)

    @field_validator("timezone", mode="before")
    @classmethod
    def _validate_tz(cls, value: Any) -> str:
        return validate_timezone(value)

    @field_validator("active", mode="before")
    @classmethod
    def _validate_active(cls, value: Any) -> bool:
        return _require_strict_bool(value, "active")

    @model_validator(mode="after")
    def _validate_window(self) -> IncognitoScheduleCreateRequest:
        if self.start_minute == self.end_minute:
            raise ValueError("start_minute and end_minute must differ.")
        return self


class IncognitoSchedulePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    days_mask: int | None = None
    start_minute: int | None = None
    end_minute: int | None = None
    timezone: str | None = None
    active: bool | None = None

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError("name must be a non-empty string.")
        cleaned = value.strip()
        if len(cleaned) > 64:
            raise ValueError("name must be 64 characters or fewer.")
        return cleaned

    @field_validator("days_mask", mode="before")
    @classmethod
    def _validate_days_mask(cls, value: Any) -> int | None:
        if value is None:
            return None
        return _require_strict_int(value, "days_mask", 1, 127)

    @field_validator("start_minute", mode="before")
    @classmethod
    def _validate_start_minute(cls, value: Any) -> int | None:
        if value is None:
            return None
        return _require_strict_int(value, "start_minute", 0, 1439)

    @field_validator("end_minute", mode="before")
    @classmethod
    def _validate_end_minute(cls, value: Any) -> int | None:
        if value is None:
            return None
        return _require_strict_int(value, "end_minute", 0, 1439)

    @field_validator("timezone", mode="before")
    @classmethod
    def _validate_tz(cls, value: Any) -> str | None:
        if value is None:
            return None
        return validate_timezone(value)

    @field_validator("active", mode="before")
    @classmethod
    def _validate_active(cls, value: Any) -> bool | None:
        if value is None:
            return None
        return _require_strict_bool(value, "active")

    @model_validator(mode="after")
    def _validate_patch(self) -> IncognitoSchedulePatchRequest:
        if all(
            value is None
            for value in (self.name, self.days_mask, self.start_minute, self.end_minute, self.timezone, self.active)
        ):
            raise ValueError("At least one schedule field must be provided.")
        if self.start_minute is not None and self.end_minute is not None and self.start_minute == self.end_minute:
            raise ValueError("start_minute and end_minute must differ.")
        return self


_ALLOWED_SEARCH_TYPES = frozenset({"all", "movie", "show", "series", "anime"})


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
        search_media: Callable[[str, str | None], Awaitable[list[dict[str, Any]]]] | None = None,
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
        self.search_media = search_media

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

    def _require_any_authenticated_user(self, request: Request) -> None:
        if self.is_admin_request(request):
            return
        principal = self.require_dashboard_permission(request, "view_activity")
        if not principal or principal.source != "local_account":
            raise HTTPException(status_code=401, detail="Authentication required.")

    @staticmethod
    def _owner_key(principal: Any) -> str:
        return str(principal.privacy_owner_id).strip().lower()

    def _now_utc(self) -> float:
        return float(self.incognito_mgr._clock())

    @classmethod
    def _serialize_rule(cls, rule: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "rule_id": str(rule["rule_id"]),
            "scope": str(rule["scope"]),
            "media_kind": str(rule["media_kind"]),
            "canonical_ids": dict(rule["canonical_ids"]),
            "season": rule["season"],
            "episode": rule["episode"],
            "label": str(rule.get("label") or ""),
            "active": bool(rule["active"]),
            "created_at": cls._iso_timestamp(float(rule["created_at"])),
            "deactivated_at": (
                cls._iso_timestamp(float(rule["deactivated_at"])) if rule.get("deactivated_at") is not None else None
            ),
        }

    @classmethod
    def _serialize_schedule(cls, schedule: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "schedule_id": str(schedule["schedule_id"]),
            "scope": str(schedule["scope"]),
            "name": str(schedule["name"]),
            "days_mask": int(schedule["days_mask"]),
            "start_minute": int(schedule["start_minute"]),
            "end_minute": int(schedule["end_minute"]),
            "timezone": str(schedule["timezone"]),
            "active": bool(schedule["active"]),
            "created_at": cls._iso_timestamp(float(schedule["created_at"])),
            "updated_at": cls._iso_timestamp(float(schedule["updated_at"])),
        }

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
            if not isinstance(media, ParsedMedia) or media.server_type not in {"jellyfin", "emby", "plex", "tautulli"}:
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

    def list_exclusions(self, request: Request, include_inactive: bool = False) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            rules = self.incognito_mgr.store.list_exclusion_rules(
                scope="global", owner_username=None, include_inactive=include_inactive
            )
        return {"rules": [self._serialize_rule(rule) for rule in rules]}

    def create_exclusion(self, payload: IncognitoExclusionCreateRequest, request: Request) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            try:
                rule = self.incognito_mgr.store.create_exclusion_rule(
                    "global",
                    None,
                    payload.media_kind,
                    payload.canonical_ids,
                    season=payload.season,
                    episode=payload.episode,
                    label=payload.label,
                    now=self._now_utc(),
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        self._record_change(request, "incognito_rule_created", "global")
        self._notify_state_change("global")
        return {"rule": self._serialize_rule(rule)}

    def update_exclusion(
        self, rule_id: str, payload: IncognitoExclusionPatchRequest, request: Request
    ) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            existing = self.incognito_mgr.store.get_exclusion_rule(rule_id)
            if existing is None or existing["scope"] != "global":
                raise HTTPException(status_code=404, detail="Exclusion rule not found.")
            updated = self.incognito_mgr.store.set_exclusion_rule_active(
                rule_id, active=payload.active, now=self._now_utc()
            )
            if updated is None:
                raise HTTPException(status_code=404, detail="Exclusion rule not found.")
        action = "incognito_rule_activated" if payload.active else "incognito_rule_deactivated"
        self._record_change(request, action, "global")
        self._notify_state_change("global")
        return {"rule": self._serialize_rule(updated)}

    def delete_exclusion(self, rule_id: str, request: Request) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            existing = self.incognito_mgr.store.get_exclusion_rule(rule_id)
            if existing is None or existing["scope"] != "global":
                raise HTTPException(status_code=404, detail="Exclusion rule not found.")
            deleted = self.incognito_mgr.store.delete_exclusion_rule(rule_id)
            if not deleted:
                raise HTTPException(status_code=404, detail="Exclusion rule not found.")
        self._record_change(request, "incognito_rule_deleted", "global")
        self._notify_state_change("global")
        return {"deleted": True, "rule_id": rule_id}

    def list_personal_exclusions(self, request: Request, include_inactive: bool = False) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        owner = self._owner_key(principal)
        with _protection_store_access():
            rules = self.incognito_mgr.store.list_exclusion_rules(
                scope="personal", owner_username=owner, include_inactive=include_inactive
            )
        return {"rules": [self._serialize_rule(rule) for rule in rules]}

    def create_personal_exclusion(self, payload: IncognitoExclusionCreateRequest, request: Request) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        if not self.dashboard_auth_mgr.get_media_bindings(principal.username):
            raise HTTPException(
                status_code=409, detail="Link a verified media-server profile before creating exclusion rules."
            )
        owner = self._owner_key(principal)
        with _protection_store_access():
            try:
                rule = self.incognito_mgr.store.create_exclusion_rule(
                    "personal",
                    owner,
                    payload.media_kind,
                    payload.canonical_ids,
                    season=payload.season,
                    episode=payload.episode,
                    label=payload.label,
                    now=self._now_utc(),
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        self._record_change(request, "incognito_rule_created", "personal")
        self._notify_state_change("personal", principal.username, principal.privacy_owner_id)
        return {"rule": self._serialize_rule(rule)}

    def update_personal_exclusion(
        self, rule_id: str, payload: IncognitoExclusionPatchRequest, request: Request
    ) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        owner = self._owner_key(principal)
        with _protection_store_access():
            existing = self.incognito_mgr.store.get_exclusion_rule(rule_id)
            if existing is None or existing["scope"] != "personal" or existing["owner_username"] != owner:
                raise HTTPException(status_code=404, detail="Exclusion rule not found.")
            if payload.active and not self.dashboard_auth_mgr.get_media_bindings(principal.username):
                raise HTTPException(
                    status_code=409, detail="Link a verified media-server profile before enabling exclusion rules."
                )
            updated = self.incognito_mgr.store.set_exclusion_rule_active(
                rule_id, active=payload.active, now=self._now_utc()
            )
            if updated is None:
                raise HTTPException(status_code=404, detail="Exclusion rule not found.")
        action = "incognito_rule_activated" if payload.active else "incognito_rule_deactivated"
        self._record_change(request, action, "personal")
        self._notify_state_change("personal", principal.username, principal.privacy_owner_id)
        return {"rule": self._serialize_rule(updated)}

    def delete_personal_exclusion(self, rule_id: str, request: Request) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        owner = self._owner_key(principal)
        with _protection_store_access():
            existing = self.incognito_mgr.store.get_exclusion_rule(rule_id)
            if existing is None or existing["scope"] != "personal" or existing["owner_username"] != owner:
                raise HTTPException(status_code=404, detail="Exclusion rule not found.")
            deleted = self.incognito_mgr.store.delete_exclusion_rule(rule_id)
            if not deleted:
                raise HTTPException(status_code=404, detail="Exclusion rule not found.")
        self._record_change(request, "incognito_rule_deleted", "personal")
        self._notify_state_change("personal", principal.username, principal.privacy_owner_id)
        return {"deleted": True, "rule_id": rule_id}

    def list_schedules(self, request: Request) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            schedules = self.incognito_mgr.store.list_pause_schedules(
                scope="global", owner_username=None, include_inactive=True
            )
        return {"schedules": [self._serialize_schedule(schedule) for schedule in schedules]}

    def create_schedule(self, payload: IncognitoScheduleCreateRequest, request: Request) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            try:
                schedule = self.incognito_mgr.store.create_pause_schedule(
                    "global",
                    None,
                    payload.name,
                    payload.days_mask,
                    payload.start_minute,
                    payload.end_minute,
                    payload.timezone,
                    active=payload.active,
                    now=self._now_utc(),
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        self._record_change(request, "incognito_schedule_created", "global")
        self._notify_state_change("global")
        return {"schedule": self._serialize_schedule(schedule)}

    def update_schedule(
        self, schedule_id: str, payload: IncognitoSchedulePatchRequest, request: Request
    ) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            existing = self.incognito_mgr.store.get_pause_schedule(schedule_id)
            if existing is None or existing["scope"] != "global":
                raise HTTPException(status_code=404, detail="Pause schedule not found.")
            try:
                updated = self.incognito_mgr.store.update_pause_schedule(
                    schedule_id,
                    name=payload.name,
                    days_mask=payload.days_mask,
                    start_minute=payload.start_minute,
                    end_minute=payload.end_minute,
                    timezone_name=payload.timezone,
                    active=payload.active,
                    now=self._now_utc(),
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if updated is None:
                raise HTTPException(status_code=404, detail="Pause schedule not found.")
        self._record_change(request, "incognito_schedule_updated", "global")
        self._notify_state_change("global")
        return {"schedule": self._serialize_schedule(updated)}

    def delete_schedule(self, schedule_id: str, request: Request) -> dict[str, Any]:
        self._require_admin(request)
        with _protection_store_access():
            existing = self.incognito_mgr.store.get_pause_schedule(schedule_id)
            if existing is None or existing["scope"] != "global":
                raise HTTPException(status_code=404, detail="Pause schedule not found.")
            deleted = self.incognito_mgr.store.delete_pause_schedule(schedule_id)
            if not deleted:
                raise HTTPException(status_code=404, detail="Pause schedule not found.")
        self._record_change(request, "incognito_schedule_deleted", "global")
        self._notify_state_change("global")
        return {"deleted": True, "schedule_id": schedule_id}

    def list_personal_schedules(self, request: Request) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        owner = self._owner_key(principal)
        with _protection_store_access():
            schedules = self.incognito_mgr.store.list_pause_schedules(
                scope="personal", owner_username=owner, include_inactive=True
            )
        return {"schedules": [self._serialize_schedule(schedule) for schedule in schedules]}

    def create_personal_schedule(self, payload: IncognitoScheduleCreateRequest, request: Request) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        if not self.dashboard_auth_mgr.get_media_bindings(principal.username):
            raise HTTPException(
                status_code=409, detail="Link a verified media-server profile before creating pause schedules."
            )
        owner = self._owner_key(principal)
        with _protection_store_access():
            try:
                schedule = self.incognito_mgr.store.create_pause_schedule(
                    "personal",
                    owner,
                    payload.name,
                    payload.days_mask,
                    payload.start_minute,
                    payload.end_minute,
                    payload.timezone,
                    active=payload.active,
                    now=self._now_utc(),
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        self._record_change(request, "incognito_schedule_created", "personal")
        self._notify_state_change("personal", principal.username, principal.privacy_owner_id)
        return {"schedule": self._serialize_schedule(schedule)}

    def update_personal_schedule(
        self, schedule_id: str, payload: IncognitoSchedulePatchRequest, request: Request
    ) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        owner = self._owner_key(principal)
        with _protection_store_access():
            existing = self.incognito_mgr.store.get_pause_schedule(schedule_id)
            if existing is None or existing["scope"] != "personal" or existing["owner_username"] != owner:
                raise HTTPException(status_code=404, detail="Pause schedule not found.")
            if (
                payload.active is True
                and not existing["active"]
                and not self.dashboard_auth_mgr.get_media_bindings(principal.username)
            ):
                raise HTTPException(
                    status_code=409, detail="Link a verified media-server profile before enabling pause schedules."
                )
            try:
                updated = self.incognito_mgr.store.update_pause_schedule(
                    schedule_id,
                    name=payload.name,
                    days_mask=payload.days_mask,
                    start_minute=payload.start_minute,
                    end_minute=payload.end_minute,
                    timezone_name=payload.timezone,
                    active=payload.active,
                    now=self._now_utc(),
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if updated is None:
                raise HTTPException(status_code=404, detail="Pause schedule not found.")
        self._record_change(request, "incognito_schedule_updated", "personal")
        self._notify_state_change("personal", principal.username, principal.privacy_owner_id)
        return {"schedule": self._serialize_schedule(updated)}

    def delete_personal_schedule(self, schedule_id: str, request: Request) -> dict[str, Any]:
        principal = self._require_personal_account(request)
        owner = self._owner_key(principal)
        with _protection_store_access():
            existing = self.incognito_mgr.store.get_pause_schedule(schedule_id)
            if existing is None or existing["scope"] != "personal" or existing["owner_username"] != owner:
                raise HTTPException(status_code=404, detail="Pause schedule not found.")
            deleted = self.incognito_mgr.store.delete_pause_schedule(schedule_id)
            if not deleted:
                raise HTTPException(status_code=404, detail="Pause schedule not found.")
        self._record_change(request, "incognito_schedule_deleted", "personal")
        self._notify_state_change("personal", principal.username, principal.privacy_owner_id)
        return {"deleted": True, "schedule_id": schedule_id}

    async def media_search(self, request: Request, query: str = "", type: str | None = None) -> dict[str, Any]:
        self._require_any_authenticated_user(request)
        normalized_type = type.strip().lower() if isinstance(type, str) else ""
        if normalized_type and normalized_type not in _ALLOWED_SEARCH_TYPES:
            raise HTTPException(
                status_code=422,
                detail="type must be one of: all, movie, show, series, anime.",
            )
        cleaned_query = query.strip()
        if len(cleaned_query) > 200:
            raise HTTPException(
                status_code=422,
                detail="query must be 200 characters or fewer.",
            )
        if not cleaned_query or self.search_media is None:
            return {"results": []}
        lookup_type = None if normalized_type in {"", "all"} else normalized_type
        results = await self.search_media(cleaned_query, lookup_type)
        return {"results": results}


_ROUTES = (
    ("/api/incognito/status", "status", ["GET"]),
    ("/api/incognito/enable", "enable", ["POST"]),
    ("/api/incognito/disable", "disable", ["POST"]),
    ("/api/incognito/sessions", "sessions", ["GET"]),
    ("/api/incognito/skip-session", "skip", ["POST"]),
    ("/api/incognito/exclusions", "list_exclusions", ["GET"]),
    ("/api/incognito/exclusions", "create_exclusion", ["POST"]),
    ("/api/incognito/exclusions/{rule_id}", "update_exclusion", ["PATCH"]),
    ("/api/incognito/exclusions/{rule_id}", "delete_exclusion", ["DELETE"]),
    ("/api/incognito/schedules", "list_schedules", ["GET"]),
    ("/api/incognito/schedules", "create_schedule", ["POST"]),
    ("/api/incognito/schedules/{schedule_id}", "update_schedule", ["PATCH"]),
    ("/api/incognito/schedules/{schedule_id}", "delete_schedule", ["DELETE"]),
    ("/api/incognito/personal/status", "personal_status", ["GET"]),
    ("/api/incognito/personal/enable", "enable_personal", ["POST"]),
    ("/api/incognito/personal/disable", "disable_personal", ["POST"]),
    ("/api/incognito/personal/sessions", "personal_sessions", ["GET"]),
    ("/api/incognito/personal/skip-session", "skip_personal", ["POST"]),
    ("/api/incognito/personal/exclusions", "list_personal_exclusions", ["GET"]),
    ("/api/incognito/personal/exclusions", "create_personal_exclusion", ["POST"]),
    ("/api/incognito/personal/exclusions/{rule_id}", "update_personal_exclusion", ["PATCH"]),
    ("/api/incognito/personal/exclusions/{rule_id}", "delete_personal_exclusion", ["DELETE"]),
    ("/api/incognito/personal/schedules", "list_personal_schedules", ["GET"]),
    ("/api/incognito/personal/schedules", "create_personal_schedule", ["POST"]),
    ("/api/incognito/personal/schedules/{schedule_id}", "update_personal_schedule", ["PATCH"]),
    ("/api/incognito/personal/schedules/{schedule_id}", "delete_personal_schedule", ["DELETE"]),
    ("/api/incognito/media-search", "media_search", ["GET"]),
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

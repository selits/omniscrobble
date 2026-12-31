"""HTTP handlers and route registration for tracker integrations."""

import datetime
from collections.abc import Callable, Mapping
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.services.auth_templates import (
    render_anilist_auth_page,
    render_auth_locked_page,
    render_mal_auth_page,
    render_simkl_auth_page,
)
from app.services.tracker_capabilities import project_connection_status


def _personal_connection_summary(status: Mapping[str, Any]) -> dict[str, Any]:
    summary = project_connection_status(status)
    if summary.get("authenticated") and isinstance(status.get("user"), str):
        summary["user"] = status["user"]
    return summary


class DevicePollRequest(BaseModel):
    device_code: str
    user: Optional[str] = None


class SimklPollRequest(BaseModel):
    user_code: str
    device_code: Optional[str] = None
    user: Optional[str] = None


class TokenSubmitRequest(BaseModel):
    token: str
    user: Optional[str] = None


class TrackerAccountHandlers:
    """Personal tracker authorization and account status with explicit dependencies."""

    def __init__(
        self,
        *,
        config: Any,
        demo_mgr: Any,
        user_mgr: Any,
        simkl: Any,
        anilist: Any,
        mal: Any,
        profile_for_request: Callable[..., Any],
        require_dashboard_permission: Callable[..., Any],
        get_dashboard_principal: Callable[[Request], Any],
        is_admin_request: Callable[[Request], bool],
        get_cached_trakt_profile: Callable[..., Any],
        invalidate_trakt_profile: Callable[[], None],
        logger: Any,
        auth_locked_html: str,
    ) -> None:
        self.config = config
        self.demo_mgr = demo_mgr
        self.user_mgr = user_mgr
        self.simkl = simkl
        self.anilist = anilist
        self.mal = mal
        self.profile_for_request = profile_for_request
        self.require_dashboard_permission = require_dashboard_permission
        self.get_dashboard_principal = get_dashboard_principal
        self.is_admin_request = is_admin_request
        self.get_cached_trakt_profile = get_cached_trakt_profile
        self.invalidate_trakt_profile = invalidate_trakt_profile
        self.logger = logger
        self.auth_locked_html = auth_locked_html

    def _user(self, request: Request, explicit: Optional[str] = None) -> Optional[str]:
        query_raw = request.query_params.get("user")
        query_clean = query_raw.strip() if query_raw and query_raw.strip() else None
        explicit_clean = explicit.strip() if explicit and explicit.strip() else None
        if query_clean and explicit_clean and query_clean.lower() != explicit_clean.lower():
            raise HTTPException(status_code=400, detail="Conflicting user parameters in query and request body.")
        profile = self.profile_for_request(request, query_clean or explicit_clean)
        return str(profile) if profile is not None else None

    def _authorize(self, request: Request, user: Optional[str]) -> None:
        self.require_dashboard_permission(request, "manage_personal_trackers", user)

    def _trakt_client(self, user: Optional[str]) -> Any:
        if user is None:
            return self.user_mgr.get_client(None)
        return self.user_mgr.get_client(user)

    def _client(self, user: Optional[str], tracker: str) -> Any:
        if user is None:
            return {"simkl": self.simkl, "anilist": self.anilist, "mal": self.mal}[tracker]
        return self.user_mgr.get_tracker_client(user, tracker)

    async def auth_start(self, request: Request, user: Optional[str] = None) -> Any:
        query_user = self._user(request, user)
        self._authorize(request, query_user)
        try:
            return await self._trakt_client(query_user).generate_device_code()
        except Exception as exc:
            self.logger.error("Failed to generate device code: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))

    async def auth_poll(self, payload: DevicePollRequest, request: Request) -> Any:
        target_user = self._user(request, payload.user)
        self._authorize(request, target_user)
        if not payload.device_code or not str(payload.device_code).strip() or payload.device_code == "undefined":
            return {"status": "error", "message": "Missing device_code"}
        try:
            result = await self._trakt_client(target_user).poll_for_token(payload.device_code)
            if "access_token" in result:
                if target_user is None:
                    self.invalidate_trakt_profile()
                return {"status": "success", "user": target_user or "default"}
            if result.get("status") in ("pending", "slow_down"):
                return result
            return {"status": "pending"}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    async def get_trakt_status(self, request: Request, user: Optional[str] = None) -> Any:
        if request.query_params.get("demo") == "true":
            return {"enabled": True, "configured": True, "authenticated": True, "user": "demo_viewer"}
        query_user = self._user(request, user)
        if not self.get_dashboard_principal(request) and not query_user:
            client = self.user_mgr.get_client(None)
            return {
                "enabled": client.is_enabled(),
                "configured": bool(client.effective_client_id),
                "authenticated": client.is_authenticated(),
            }
        self._authorize(request, query_user)
        client = self._trakt_client(query_user)
        authenticated = client.is_authenticated()
        username = None
        if authenticated:
            if query_user is None:
                profile = await self.get_cached_trakt_profile()
                username = profile.get("username") if profile else None
            else:
                username = query_user
        return {
            "enabled": client.is_enabled(),
            "configured": bool(client.effective_client_id),
            "authenticated": authenticated,
            "user": username,
            "token_info": client.get_token_info(),
        }

    async def disconnect_trakt(self, request: Request, user: Optional[str] = None) -> Any:
        query_user = self._user(request, user)
        self._authorize(request, query_user)
        if query_user is None:
            self.user_mgr.get_client(None).delete_tokens()
            self.invalidate_trakt_profile()
        else:
            self.user_mgr.disconnect_user_tracker(query_user, "trakt")
        return {"status": "ok", "message": "Trakt disconnected"}

    async def get_simkl_status(self, request: Request) -> Any:
        if request.query_params.get("demo") == "true":
            return {
                "enabled": True,
                "configured": True,
                "authenticated": True,
                "user": "demo_viewer",
                "account_id": 123456,
                "timezone": "America/New_York",
            }
        user = self._user(request)
        if not self.get_dashboard_principal(request) and not user:
            return {
                "enabled": self.simkl.is_enabled(),
                "configured": bool(self.simkl.effective_client_id),
                "authenticated": self.simkl.is_authenticated(),
            }
        self._authorize(request, user)
        client = self._client(user, "simkl")
        status = await client.check_connection()
        status["enabled"] = client.is_enabled()
        status["configured"] = bool(client.effective_client_id)
        return status if self.is_admin_request(request) else _personal_connection_summary(status)

    async def get_simkl_pin(self, request: Request) -> Any:
        user = self._user(request)
        self._authorize(request, user)
        try:
            data = await self._client(user, "simkl").get_device_pin()
            if isinstance(data, dict) and "error" in data:
                message = data.get("error", "Failed to obtain Simkl PIN")
                if data.get("detail"):
                    message = f"{message}: {data['detail']}"
                raise HTTPException(status_code=400, detail=message)
            return data
        except HTTPException:
            raise
        except Exception as exc:
            self.logger.error("Failed to generate Simkl device PIN: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))

    async def poll_simkl_pin(self, payload: SimklPollRequest, request: Request) -> Any:
        user = self._user(request, payload.user)
        self._authorize(request, user)
        if not payload.user_code or not str(payload.user_code).strip() or payload.user_code == "undefined":
            return {"status": "error", "result": "error", "message": "Missing user_code"}
        try:
            client = self._client(user, "simkl")
            result = await client.poll_device_pin(payload.user_code, device_code=payload.device_code)
        except Exception:
            self.logger.exception("Simkl authorization polling failed")
            return {"status": "error", "result": "error", "message": "Simkl authorization failed."}
        if result.get("status") == "success" or result.get("result") == "OK":
            profile = result.get("user_name")
            return {"status": "success", "result": "OK", "user_name": profile if isinstance(profile, str) else None}
        if result.get("status") == "pending":
            message = "slow_down" if result.get("message") == "slow_down" else "authorization_pending"
            return {"status": "pending", "message": message}
        message = (
            "The PIN has expired. Please generate a new code."
            if result.get("error") == "Activation code expired"
            else "Simkl authorization failed."
        )
        return {"status": "error", "result": "error", "message": message}

    async def disconnect_simkl(self, request: Request) -> Any:
        user = self._user(request)
        self._authorize(request, user)
        if user is not None:
            self.user_mgr.disconnect_user_tracker(user, "simkl")
            return {"status": "ok", "message": f"Simkl disconnected for {user}"}
        self.simkl.delete_tokens()
        return {"status": "ok", "message": "Simkl disconnected"}

    async def auth_simkl_page(self, request: Request) -> Any:
        root_path = str(request.scope.get("root_path") or "").rstrip("/")
        if not self.is_admin_request(request):
            return HTMLResponse(
                content=render_auth_locked_page(self.auth_locked_html, root_path=root_path), status_code=401
            )
        user = self._user(request)
        self._authorize(request, user)
        client = self._client(user, "simkl")
        return HTMLResponse(
            content=render_simkl_auth_page(
                already_connected=bool(client.is_authenticated()),
                user_name=getattr(client, "user_name", None),
                target_uname=user,
                root_path=root_path,
            )
        )

    async def get_anilist_status(self, request: Request) -> Any:
        if request.query_params.get("demo") == "true":
            return self.demo_mgr.get_demo_anilist_status()
        user = self._user(request)
        if not self.get_dashboard_principal(request) and not user:
            return {
                "enabled": self.anilist.is_enabled(),
                "configured": bool(getattr(self.config, "ANILIST_CLIENT_ID", "") or self.anilist.is_authenticated()),
                "authenticated": self.anilist.is_authenticated(),
            }
        self._authorize(request, user)
        client = self._client(user, "anilist")
        status = await client.check_connection()
        status["enabled"] = client.is_enabled()
        status["configured"] = bool(getattr(self.config, "ANILIST_CLIENT_ID", "") or client.is_authenticated())
        return status if self.is_admin_request(request) else _personal_connection_summary(status)

    async def save_anilist_token(self, payload: TokenSubmitRequest, request: Request) -> Any:
        return await self._save_token(payload, request, "anilist", "AniList")

    async def _save_token(self, payload: TokenSubmitRequest, request: Request, tracker: str, display_name: str) -> Any:
        user = self._user(request, payload.user)
        self._authorize(request, user)
        token = payload.token.strip()
        if not token:
            raise HTTPException(status_code=400, detail="Token cannot be empty")
        client = self._client(user, tracker)
        client.access_token = token
        connection = await client.check_connection()
        if connection.get("status") == "connected":
            client.save_tokens(
                {
                    "access_token": token,
                    "user_name": connection.get("user"),
                    "user_avatar": connection.get("avatar"),
                    "user_id": connection.get("id"),
                }
            )
            return {"status": "success", "user": connection.get("user"), "id": connection.get("id")}
        client.load_tokens()
        fallback = f"Failed to connect with provided {display_name} token"
        raise HTTPException(status_code=400, detail=connection.get("error", fallback))

    async def disconnect_anilist(self, request: Request) -> Any:
        user = self._user(request)
        self._authorize(request, user)
        if user is not None:
            self.user_mgr.disconnect_user_tracker(user, "anilist")
            return {"status": "ok", "message": f"AniList disconnected for {user}"}
        self.anilist.delete_tokens()
        return {"status": "ok", "message": "AniList disconnected"}

    async def auth_anilist_page(self, request: Request) -> Any:
        root_path = str(request.scope.get("root_path") or "").rstrip("/")
        if not self.is_admin_request(request):
            return HTMLResponse(
                content=render_auth_locked_page(self.auth_locked_html, root_path=root_path), status_code=401
            )
        return HTMLResponse(
            content=render_anilist_auth_page(
                already_connected=bool(self.anilist.is_authenticated()),
                user_name=getattr(self.anilist, "user_name", None),
                root_path=root_path,
            )
        )

    async def get_mal_status(self, request: Request) -> Any:
        if request.query_params.get("demo") == "true":
            return self.demo_mgr.get_demo_mal_status()
        user = self._user(request)
        if not self.get_dashboard_principal(request) and not user:
            return {
                "enabled": self.mal.is_enabled(),
                "configured": bool(self.mal.effective_client_id or self.mal.is_authenticated()),
                "authenticated": self.mal.is_authenticated(),
            }
        self._authorize(request, user)
        client = self._client(user, "mal")
        status = await client.check_connection()
        status["enabled"] = client.is_enabled()
        status["configured"] = bool(client.effective_client_id or client.is_authenticated())
        return status if self.is_admin_request(request) else _personal_connection_summary(status)

    async def save_mal_token(self, payload: TokenSubmitRequest, request: Request) -> Any:
        return await self._save_token(payload, request, "mal", "MyAnimeList")

    async def disconnect_mal(self, request: Request) -> Any:
        user = self._user(request)
        self._authorize(request, user)
        if user is not None:
            self.user_mgr.disconnect_user_tracker(user, "mal")
            return {"status": "ok", "message": f"MyAnimeList disconnected for {user}"}
        self.mal.delete_tokens()
        return {"status": "ok", "message": "MyAnimeList disconnected"}

    async def auth_mal_page(self, request: Request) -> Any:
        root_path = str(request.scope.get("root_path") or "").rstrip("/")
        if not self.is_admin_request(request):
            return HTMLResponse(
                content=render_auth_locked_page(self.auth_locked_html, root_path=root_path), status_code=401
            )
        return HTMLResponse(
            content=render_mal_auth_page(
                already_connected=bool(self.mal.is_authenticated()),
                user_name=getattr(self.mal, "user_name", None),
                root_path=root_path,
            )
        )


class LetterboxdCsvImportRequest(BaseModel):
    csv_content: str = Field(..., min_length=1, max_length=5_242_880)


class TrackerDiagnosticsHandlers:
    """Status, metadata resolution, and export handlers for cloud trackers."""

    def __init__(
        self,
        *,
        demo_mgr: Any,
        multi_tracker: Any,
        settings_mgr: Any,
        is_admin_request: Callable[[Request], bool],
        mask_username: Callable[[str], str],
        anime_resolver: Any,
        parsed_media_type: Any,
        tmdb: Any,
        letterboxd: Any,
        refresh_expired_diary_snapshot: Optional[Callable[[], None]] = None,
        on_diary_mutated: Optional[Callable[[], None]] = None,
    ) -> None:
        self.demo_mgr = demo_mgr
        self.multi_tracker = multi_tracker
        self.settings_mgr = settings_mgr
        self.is_admin_request = is_admin_request
        self.mask_username = mask_username
        self.anime_resolver = anime_resolver
        self.parsed_media_type = parsed_media_type
        self.tmdb = tmdb
        self.letterboxd = letterboxd
        self.refresh_expired_diary_snapshot = refresh_expired_diary_snapshot
        self.on_diary_mutated = on_diary_mutated

    async def resolve_anime_api(self, request: Request, title: str, year: Optional[int] = None) -> Any:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        media = self.parsed_media_type(
            raw_payload={},
            event="media.play",
            media_type="episode",
            title=title,
            show_title=title,
            year=year,
            show_year=year,
            username="admin",
            progress=0.0,
        )
        resolved = await self.anime_resolver.resolve(media)
        return {
            "title": title,
            "year": year,
            "is_anime": bool(resolved and resolved.get("is_anime")),
            "resolved": resolved,
        }

    async def get_multi_trackers_status(self, request: Request) -> Any:
        if request.query_params.get("demo") == "true":
            return self.demo_mgr.get_demo_trackers_status()
        if not self.is_admin_request(request):
            return self.multi_tracker.get_public_status()
        return await self.multi_tracker.get_status()

    async def get_tmdb_status(self, request: Request) -> Any:
        if request.query_params.get("demo") == "true":
            return self.demo_mgr.get_demo_tmdb_status()
        if not self.is_admin_request(request):
            return project_connection_status(self.multi_tracker.get_public_status()["tmdb"])
        status = await self.tmdb.check_connection()
        status["state"] = self.multi_tracker.tracker_states()["tmdb"]
        status["enabled"] = status["state"] == "active"
        return status

    async def get_letterboxd_status(self, request: Request) -> Any:
        if request.query_params.get("demo") == "true":
            return self.demo_mgr.get_demo_letterboxd_status()
        if not self.is_admin_request(request):
            return project_connection_status(self.multi_tracker.get_public_status()["letterboxd"])
        if self.refresh_expired_diary_snapshot is not None:
            self.refresh_expired_diary_snapshot()
        status = await self.letterboxd.check_connection()
        status["state"] = self.multi_tracker.tracker_states()["letterboxd"]
        return status

    async def export_letterboxd_csv(self, request: Request) -> Any:
        if not self.is_admin_request(request):
            raise HTTPException(
                status_code=401, detail="Unauthorized: Admin access required to export Letterboxd diary"
            )
        if self.refresh_expired_diary_snapshot is not None:
            self.refresh_expired_diary_snapshot()
        content = self.letterboxd.generate_csv_export()
        filename = f"letterboxd_diary_{datetime.datetime.now().strftime('%Y%m%d')}.csv"
        return Response(
            content=content, media_type="text/csv", headers={"Content-Disposition": f"attachment; filename={filename}"}
        )

    async def get_letterboxd_diary(self, request: Request) -> Any:
        if request.query_params.get("demo") == "true":
            return [
                {
                    "title": "Dune: Part Two",
                    "year": 2024,
                    "rating": 9,
                    "watched_date": "2026-10-01",
                    "imdb_id": "tt15239678",
                },
                {
                    "title": "Oppenheimer",
                    "year": 2023,
                    "rating": 10,
                    "watched_date": "2026-09-28",
                    "imdb_id": "tt15398776",
                },
            ]
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required to view Letterboxd diary")
        if self.refresh_expired_diary_snapshot is not None:
            self.refresh_expired_diary_snapshot()
        return self.letterboxd.get_diary_entries()

    async def preview_letterboxd_csv_import(
        self,
        payload: LetterboxdCsvImportRequest,
        request: Request,
    ) -> Any:
        """Preview a Letterboxd CSV import without writing to the local diary (admin-only)."""
        if request.query_params.get("demo") == "true":
            return {"parsed": 2, "to_import": 2, "duplicates": 0, "excluded_privacy": 0, "sample": []}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        try:
            return self.letterboxd.preview_csv_import(payload.csv_content)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def import_letterboxd_csv(
        self,
        payload: LetterboxdCsvImportRequest,
        request: Request,
    ) -> Any:
        """Import eligible, non-duplicate Letterboxd CSV entries into the local diary (admin-only)."""
        if request.query_params.get("demo") == "true":
            return {
                "status": "ok",
                "parsed": 2,
                "imported": 2,
                "duplicates": 0,
                "excluded_privacy": 0,
                "diary_count": 2,
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        try:
            result = self.letterboxd.import_csv_entries(payload.csv_content)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if result.get("imported", 0) > 0 and self.on_diary_mutated is not None:
            self.on_diary_mutated()
        return result


_ROUTES = (
    ("/api/auth/start", "auth_start", ["POST"]),
    ("/api/auth/poll", "auth_poll", ["POST"]),
    ("/api/trakt/status", "get_trakt_status", ["GET"]),
    ("/api/trakt/disconnect", "disconnect_trakt", ["POST"]),
    ("/api/simkl/status", "get_simkl_status", ["GET"]),
    ("/api/simkl/pin", "get_simkl_pin", ["POST"]),
    ("/api/simkl/poll", "poll_simkl_pin", ["POST"]),
    ("/api/simkl/disconnect", "disconnect_simkl", ["POST"]),
    ("/auth/simkl", "auth_simkl_page", ["GET"]),
    ("/api/anilist/status", "get_anilist_status", ["GET"]),
    ("/api/anilist/token", "save_anilist_token", ["POST"]),
    ("/api/anilist/disconnect", "disconnect_anilist", ["POST"]),
    ("/auth/anilist", "auth_anilist_page", ["GET"]),
    ("/api/mal/status", "get_mal_status", ["GET"]),
    ("/api/mal/token", "save_mal_token", ["POST"]),
    ("/api/mal/disconnect", "disconnect_mal", ["POST"]),
    ("/auth/mal", "auth_mal_page", ["GET"]),
    ("/api/anime/resolve", "resolve_anime_api", ["GET"]),
    ("/api/trackers/status", "get_multi_trackers_status", ["GET"]),
    ("/api/tmdb/status", "get_tmdb_status", ["GET"]),
    ("/api/letterboxd/status", "get_letterboxd_status", ["GET"]),
    ("/api/letterboxd/export", "export_letterboxd_csv", ["GET"]),
    ("/api/letterboxd/diary", "get_letterboxd_diary", ["GET"]),
    ("/api/letterboxd/import-preview", "preview_letterboxd_csv_import", ["POST"]),
    ("/api/letterboxd/import", "import_letterboxd_csv", ["POST"]),
)


def create_router(handlers: Mapping[str, Any]) -> APIRouter:
    """Register integration handlers supplied explicitly by the application."""
    router = APIRouter(tags=["Integrations"])
    required = {handler_name for _, handler_name, _ in _ROUTES}
    missing = sorted(required - handlers.keys())
    if missing:
        raise ValueError(f"Missing integration route handlers: {', '.join(missing)}")
    for path, handler_name, methods in _ROUTES:
        router.add_api_route(path, handlers[handler_name], methods=methods, name=handler_name)
    return router

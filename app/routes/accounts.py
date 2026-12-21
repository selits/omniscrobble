"""Dashboard account HTTP handlers and route registration."""

import math
import secrets
from collections.abc import Callable
from typing import Any, Literal, Optional
from urllib.parse import quote, urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.clocks import Clock, resolve_clock

_MEDIA_LINK_ATTEMPTS = 10
_MEDIA_LINK_WINDOW_SECONDS = 60
_PLEX_PIN_TTL_SECONDS = 900


class DashboardAccountLoginRequest(BaseModel):
    username: str
    password: str


class DashboardAccountCreateRequest(BaseModel):
    username: str
    password: str
    role: str = "member"


class DashboardAccountUpdateRequest(BaseModel):
    role: Optional[str] = None
    password: Optional[str] = None
    enabled: Optional[bool] = None
    new_username: Optional[str] = None


class LegacyTokenReassignRequest(BaseModel):
    filename: str
    target_user: str
    overwrite: bool = False
    tracker: Optional[str] = None


class MediaBindingRequest(BaseModel):
    server: Literal["jellyfin", "emby"]
    username: str
    password: str


class DashboardAccountHandlers:
    """Account endpoint behavior with application policies supplied explicitly."""

    def __init__(
        self,
        *,
        config: Any,
        get_auth_manager: Callable[[], Any],
        is_admin_request: Callable[[Request], bool],
        is_https_request: Callable[[Request], bool],
        require_dashboard_permission: Callable[..., Any],
        get_dashboard_principal: Callable[[Request], Any],
        get_settings_manager: Callable[[], Any] | None = None,
        get_user_manager: Callable[[], Any] | None = None,
        get_household_manager: Callable[[], Any] | None = None,
        transport_factory: Any = None,
        clock: Clock | None = None,
        on_account_deleted: Callable[[str], None] | None = None,
        on_account_renamed: Callable[[str, str], None] | None = None,
        logger: Any,
    ) -> None:
        self.config = config
        self.get_auth_manager = get_auth_manager
        self.is_admin_request = is_admin_request
        self.is_https_request = is_https_request
        self.require_dashboard_permission = require_dashboard_permission
        self.get_dashboard_principal = get_dashboard_principal
        self.get_settings_manager = get_settings_manager
        self.get_user_manager = get_user_manager
        self.get_household_manager = get_household_manager
        self.transport_factory = transport_factory
        self._clock = resolve_clock(clock)
        self._on_account_deleted = on_account_deleted
        self._on_account_renamed = on_account_renamed
        self._media_link_attempts: dict[str, list[float]] = {}
        self._plex_client_id = f"omniscrobble-{secrets.token_hex(16)}"
        self._plex_pending: dict[str, dict[str, Any]] = {}
        self.logger = logger

    def _require_local_account_admin(self, request: Request) -> None:
        if not self.config.WEBHOOK_SECRET:
            raise HTTPException(status_code=403, detail="Local accounts require WEBHOOK_SECRET to be configured.")
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to manage dashboard accounts.")

    async def login(
        self, payload: DashboardAccountLoginRequest, request: Request, response: Response
    ) -> dict[str, str]:
        if not self.config.WEBHOOK_SECRET:
            raise HTTPException(status_code=403, detail="Local accounts require WEBHOOK_SECRET to be configured.")
        auth_manager = self.get_auth_manager()
        client_key = request.client.host if request.client else "unknown"
        session = await run_in_threadpool(
            auth_manager.authenticate, payload.username, payload.password, client_key=client_key
        )
        if not session:
            raise HTTPException(status_code=401, detail="Invalid username or password.")
        same_site_values: dict[str, Literal["lax", "strict", "none"]] = {
            "lax": "lax",
            "strict": "strict",
            "none": "none",
        }
        same_site = same_site_values.get(str(getattr(self.config, "COOKIE_SAMESITE", "lax")).lower(), "lax")
        cookie_path = getattr(self.config, "ROOT_PATH", "") or "/"
        auth_manager.revoke_session(request.cookies.get("dashboard_session", ""))
        response.delete_cookie("admin_token", path=cookie_path)
        response.set_cookie(
            "dashboard_session",
            session.session_token,
            httponly=True,
            secure=self.is_https_request(request),
            samesite=same_site,
            path=cookie_path,
            max_age=auth_manager.session_lifetime_seconds,
        )
        response.set_cookie(
            "csrf_token",
            session.csrf_token,
            httponly=False,
            secure=self.is_https_request(request),
            samesite=same_site,
            path=cookie_path,
            max_age=auth_manager.session_lifetime_seconds,
        )
        return {
            "status": "ok",
            "username": session.principal.username,
            "role": session.principal.role,
            "csrf_token": session.csrf_token,
        }

    def logout(self, request: Request, response: Response) -> dict[str, str]:
        auth_manager = self.get_auth_manager()
        session_token = request.cookies.get("dashboard_session", "")
        principal = self.require_dashboard_permission(request, "view_activity")
        if principal.source == "local_account":
            auth_manager.record_audit(principal.username, "logout", principal.username)
        auth_manager.revoke_session(session_token)
        cookie_path = getattr(self.config, "ROOT_PATH", "") or "/"
        response.delete_cookie("dashboard_session", path=cookie_path)
        response.delete_cookie("admin_token", path=cookie_path)
        response.delete_cookie("csrf_token", path=cookie_path)
        return {"status": "ok"}

    def me(self, request: Request) -> dict[str, str]:
        principal = self.get_dashboard_principal(request)
        if not principal:
            raise HTTPException(status_code=401, detail="Authentication is required.")
        return {"username": principal.username, "role": principal.role, "source": principal.source}

    def media_bindings(self, request: Request) -> dict[str, Any]:
        principal = self.get_dashboard_principal(request)
        if not principal or principal.source != "local_account":
            raise HTTPException(status_code=401, detail="Sign in with a dashboard account to manage media bindings.")
        return {"bindings": self.get_auth_manager().get_media_bindings(principal.username)}

    async def bind_media_account(self, payload: MediaBindingRequest, request: Request) -> dict[str, Any]:
        principal = self.get_dashboard_principal(request)
        if not principal or principal.source != "local_account":
            raise HTTPException(status_code=401, detail="Sign in with a dashboard account to link a media account.")
        self.require_dashboard_permission(request, "view_activity")
        if not self.get_settings_manager:
            raise HTTPException(status_code=503, detail="Media-server account linking is unavailable.")
        recon = self.get_settings_manager().get_reconciliation_settings(mask_token=False)
        base_url = str(recon.get(f"{payload.server}_url", "") or "").rstrip("/")
        if not base_url:
            raise HTTPException(
                status_code=400,
                detail=f"{payload.server.title()} is not configured by the administrator.",
            )
        if len(payload.username) > 256 or len(payload.password) > 1024:
            raise HTTPException(status_code=400, detail="Enter a valid media-server login.")
        now = self._clock()
        self._media_link_attempts = {
            name: fresh
            for name, stamps in self._media_link_attempts.items()
            if (fresh := [stamp for stamp in stamps if now - stamp < _MEDIA_LINK_WINDOW_SECONDS])
        }
        attempts = self._media_link_attempts.setdefault(principal.username, [])
        if len(attempts) >= _MEDIA_LINK_ATTEMPTS:
            retry_after = max(1, math.ceil(attempts[0] + _MEDIA_LINK_WINDOW_SECONDS - now))
            raise HTTPException(
                status_code=429,
                detail="Too many media-server login attempts. Try again shortly.",
                headers={"Retry-After": str(retry_after)},
            )
        attempts.append(now)
        scheme = "MediaBrowser" if payload.server == "jellyfin" else "Emby"
        authorization = (
            f'{scheme} Client="Omniscrobble", Device="Account linking", '
            f'DeviceId="omniscrobble-binding-{secrets.token_hex(16)}", Version="1.0"'
        )
        transport = self.transport_factory() if self.transport_factory else None
        try:
            async with httpx.AsyncClient(timeout=15, transport=transport) as client:
                auth = await client.post(
                    f"{base_url}/Users/AuthenticateByName",
                    json={"Username": payload.username, "Pw": payload.password},
                    headers={"Accept": "application/json", "Authorization": authorization},
                )
                if auth.status_code in (401, 403):
                    raise HTTPException(status_code=401, detail="Media-server username or password was not accepted.")
                if not auth.is_success:
                    raise HTTPException(
                        status_code=502,
                        detail="The configured media server could not verify this login.",
                    )
                auth_data = auth.json()
                user = auth_data.get("User") if isinstance(auth_data, dict) else None
                upstream_id = user.get("Id") if isinstance(user, dict) else None
                server_id = auth_data.get("ServerId") if isinstance(auth_data, dict) else None
                access_token = auth_data.get("AccessToken") if isinstance(auth_data, dict) else None
                if not isinstance(access_token, str) or not access_token.strip():
                    raise HTTPException(
                        status_code=502,
                        detail="The media server did not return a verified user identity.",
                    )
                try:
                    if not upstream_id:
                        raise HTTPException(
                            status_code=502,
                            detail="The media server did not return a verified user identity.",
                        )
                    if not server_id:
                        info = await client.get(
                            f"{base_url}/System/Info/Public", headers={"Accept": "application/json"}
                        )
                        info_data = info.json() if info.is_success else None
                        server_id = info_data.get("Id") if isinstance(info_data, dict) else None
                    if not server_id:
                        raise HTTPException(
                            status_code=502, detail="The media server did not return its server identity."
                        )
                finally:
                    try:
                        logout_headers = {"Authorization": authorization}
                        if payload.server == "jellyfin":
                            logout_headers["Authorization"] += f', Token="{quote(access_token, safe="")}"'
                        else:
                            logout_headers["X-Emby-Token"] = access_token
                        logout = await client.post(
                            f"{base_url}/Sessions/Logout",
                            headers=logout_headers,
                            timeout=5,
                        )
                        logout.raise_for_status()
                    except (httpx.HTTPError, ValueError) as exc:
                        raise HTTPException(
                            status_code=502, detail="The media server could not close the temporary linking session."
                        ) from exc
        except HTTPException:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(
                status_code=502,
                detail="The configured media server could not verify this login.",
            ) from exc
        try:
            binding = await run_in_threadpool(
                self.get_auth_manager().bind_media_account, principal.username, payload.server, server_id, upstream_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await run_in_threadpool(
            self.get_auth_manager().record_audit, principal.username, "media_account_bound", payload.server
        )
        return {"status": "bound", "binding": binding}

    def unbind_media_account(self, server: str, request: Request) -> dict[str, str]:
        principal = self.get_dashboard_principal(request)
        if not principal or principal.source != "local_account":
            raise HTTPException(status_code=401, detail="Sign in with a dashboard account to manage media bindings.")
        self.require_dashboard_permission(request, "view_activity")
        try:
            removed = self.get_auth_manager().unbind_media_account(principal.username, server)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if removed:
            self.get_auth_manager().record_audit(principal.username, "media_account_unbound", server)
        return {"status": "unbound" if removed else "not_bound"}

    async def start_plex_binding(self, request: Request) -> dict[str, str]:
        principal = self.get_dashboard_principal(request)
        if not principal or principal.source != "local_account":
            raise HTTPException(status_code=401, detail="Sign in with a dashboard account to link Plex.")
        self.require_dashboard_permission(request, "view_activity")
        self._expire_plex_pins()
        if self.get_settings_manager is None:
            raise HTTPException(status_code=400, detail="Plex is not configured by the administrator.")
        recon = self.get_settings_manager().get_reconciliation_settings(mask_token=False)
        base_url = str(recon.get("plex_url", "") or "").rstrip("/")
        admin_token = str(recon.get("plex_token", "") or "")
        if not base_url or not admin_token:
            raise HTTPException(status_code=400, detail="Plex is not configured by the administrator.")
        transport = self.transport_factory() if self.transport_factory else None
        headers = {
            "Accept": "application/json",
            "X-Plex-Product": "Omniscrobble",
            "X-Plex-Client-Identifier": self._plex_client_id,
        }
        try:
            async with httpx.AsyncClient(timeout=15, transport=transport) as client:
                identity = await client.get(f"{base_url}/identity", headers={**headers, "X-Plex-Token": admin_token})
                identity_data = identity.json() if identity.is_success else {}
                container = identity_data.get("MediaContainer", {}) if isinstance(identity_data, dict) else {}
                machine_id = container.get("machineIdentifier") if isinstance(container, dict) else None
                if not machine_id:
                    raise HTTPException(
                        status_code=502,
                        detail="The configured Plex server identity could not be verified.",
                    )
                pin_response = await client.post("https://plex.tv/api/v2/pins?strong=true", headers=headers)
                if not pin_response.is_success:
                    raise HTTPException(status_code=502, detail="Plex could not start account authorization.")
                pin = pin_response.json()
                if not isinstance(pin, dict) or not pin.get("id") or not pin.get("code"):
                    raise HTTPException(status_code=502, detail="Plex returned an invalid authorization request.")
        except HTTPException:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(status_code=502, detail="Plex account authorization could not be started.") from exc
        expires_in = pin.get("expiresIn")
        ttl = min(expires_in, _PLEX_PIN_TTL_SECONDS) if type(expires_in) is int else _PLEX_PIN_TTL_SECONDS
        if ttl <= 0:
            raise HTTPException(status_code=502, detail="Plex returned an expired authorization request.")
        self._plex_pending[principal.username] = {
            "pin_id": str(pin["id"]),
            "code": str(pin["code"]),
            "machine_id": str(machine_id),
            "expires_at": self._clock() + ttl,
        }

        fragment = urlencode(
            {
                "clientID": self._plex_client_id,
                "code": pin["code"],
                "context[device][product]": "Omniscrobble",
            }
        )
        return {"authorization_url": f"https://app.plex.tv/auth#?{fragment}"}

    def _expire_plex_pins(self) -> None:
        now = self._clock()
        for username, pending in tuple(self._plex_pending.items()):
            if pending["expires_at"] <= now:
                self._plex_pending.pop(username)

    async def complete_plex_binding(self, request: Request) -> dict[str, Any]:
        principal = self.get_dashboard_principal(request)
        if not principal or principal.source != "local_account":
            raise HTTPException(status_code=401, detail="Sign in with a dashboard account to link Plex.")
        self.require_dashboard_permission(request, "view_activity")
        had_pending = principal.username in self._plex_pending
        self._expire_plex_pins()
        pending = self._plex_pending.get(principal.username)
        if not pending:
            if had_pending:
                raise HTTPException(status_code=410, detail="Plex authorization expired. Start a new authorization.")
            raise HTTPException(status_code=400, detail="Start Plex authorization before completing the link.")
        headers = {
            "Accept": "application/json",
            "X-Plex-Product": "Omniscrobble",
            "X-Plex-Client-Identifier": self._plex_client_id,
        }
        transport = self.transport_factory() if self.transport_factory else None
        try:
            async with httpx.AsyncClient(timeout=15, transport=transport) as client:
                pin_response = await client.get(
                    f"https://plex.tv/api/v2/pins/{pending['pin_id']}",
                    params={"code": pending["code"]},
                    headers=headers,
                )
                if pin_response.status_code in (404, 410):
                    if self._plex_pending.get(principal.username) is pending:
                        self._plex_pending.pop(principal.username)
                    raise HTTPException(
                        status_code=410, detail="Plex authorization expired. Start a new authorization."
                    )
                if not pin_response.is_success:
                    raise HTTPException(status_code=502, detail="Plex could not check the authorization request.")
                pin = pin_response.json()
                if not isinstance(pin, dict) or "authToken" not in pin:
                    raise HTTPException(status_code=502, detail="Plex returned an invalid authorization response.")
                token = pin["authToken"]
                if token is None or token == "":
                    return {"status": "pending"}
                if not isinstance(token, str):
                    raise HTTPException(status_code=502, detail="Plex returned an invalid authorization response.")
                user_response = await client.get(
                    "https://plex.tv/api/v2/user", headers={**headers, "X-Plex-Token": str(token)}
                )
                resources_response = await client.get(
                    "https://clients.plex.tv/api/v2/resources",
                    params={"includeHttps": 1, "includeRelay": 1, "includeIPv6": 1},
                    headers={**headers, "X-Plex-Token": str(token)},
                )
                if not user_response.is_success or not resources_response.is_success:
                    raise HTTPException(status_code=502, detail="Plex could not verify the linked account.")
                user_data = user_response.json()
                account_id = user_data.get("id") if isinstance(user_data, dict) else None
                valid_account_id = (
                    isinstance(account_id, (int, str))
                    and not isinstance(account_id, bool)
                    and bool(str(account_id).strip())
                )
                resources = resources_response.json()
                matched = isinstance(resources, list) and any(
                    isinstance(resource, dict) and resource.get("clientIdentifier") == pending["machine_id"]
                    for resource in resources
                )
                if not valid_account_id or not matched:
                    raise HTTPException(
                        status_code=403,
                        detail="This Plex account does not have access to the configured Plex server.",
                    )
        except HTTPException:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(status_code=502, detail="Plex account authorization could not be completed.") from exc
        self._expire_plex_pins()
        if self._plex_pending.get(principal.username) is not pending:
            raise HTTPException(status_code=409, detail="Plex authorization changed. Use the current authorization.")
        self._plex_pending.pop(principal.username)
        try:
            binding = await run_in_threadpool(
                self.get_auth_manager().bind_media_account,
                principal.username,
                "plex",
                pending["machine_id"],
                str(account_id),
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await run_in_threadpool(self.get_auth_manager().record_audit, principal.username, "media_account_bound", "plex")
        return {"status": "bound", "binding": binding}

    def list_accounts(self, request: Request) -> dict[str, Any]:
        self._require_local_account_admin(request)
        return {"accounts": self.get_auth_manager().list_accounts()}

    def create_account(self, payload: DashboardAccountCreateRequest, request: Request) -> dict[str, Any]:
        self._require_local_account_admin(request)
        actor = self.get_dashboard_principal(request)
        auth_manager = self.get_auth_manager()
        try:
            account = auth_manager.create_account(payload.username, payload.password, payload.role)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        auth_manager.record_audit(actor.username if actor else "admin", "account_created", account["username"])
        self.logger.info("Dashboard account created: %s (role=%s)", account["username"], account["role"])
        return {"status": "created", "account": account}

    def update_account(self, username: str, payload: DashboardAccountUpdateRequest, request: Request) -> dict[str, Any]:
        self._require_local_account_admin(request)
        actor = self.get_dashboard_principal(request)
        auth_manager = self.get_auth_manager()
        old_normalized = username.strip().lower()
        try:
            account = auth_manager.update_account(
                username,
                role=payload.role,
                password=payload.password,
                enabled=payload.enabled,
                new_username=payload.new_username,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not account:
            raise HTTPException(status_code=404, detail="Dashboard account not found.")
        renamed = account["username"] != old_normalized
        if renamed:
            self._plex_pending.pop(old_normalized, None)
            if self._on_account_renamed is not None:
                self._on_account_renamed(old_normalized, account["username"])
            auth_manager.record_audit(
                actor.username if actor else "admin",
                "account_renamed",
                f"{old_normalized}->{account['username']}",
            )
        else:
            auth_manager.record_audit(actor.username if actor else "admin", "account_updated", account["username"])
        self.logger.info(
            "Dashboard account updated: %s (role=%s, enabled=%s)",
            account["username"],
            account["role"],
            account["enabled"],
        )
        return {"status": "updated", "account": account}

    def _known_usernames(self) -> list[str]:
        names: list[str] = []
        if getattr(self.config, "CO_WATCH_USER", ""):
            names.append(str(self.config.CO_WATCH_USER))
        auth_manager = self.get_auth_manager()
        for account in auth_manager.list_accounts():
            if isinstance(account, dict) and account.get("username"):
                names.append(str(account["username"]))
        if self.get_household_manager is not None:
            for rule in self.get_household_manager().get_rules():
                if isinstance(rule, dict):
                    names.extend(str(target) for target in rule.get("targets", []) if target)
        return names

    def list_legacy_tokens(self, request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to inspect legacy token files.")
        if self.get_user_manager is None:
            raise HTTPException(status_code=503, detail="User token manager is unavailable.")
        user_mgr = self.get_user_manager()
        return {
            "inventory": user_mgr.inventory_legacy_token_files(self._known_usernames()),
            "last_migration": user_mgr.get_legacy_token_report(),
        }

    def reassign_legacy_token(self, payload: LegacyTokenReassignRequest, request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to reassign legacy token files.")
        if self.get_user_manager is None:
            raise HTTPException(status_code=503, detail="User token manager is unavailable.")
        actor = self.get_dashboard_principal(request)
        user_mgr = self.get_user_manager()
        try:
            result: dict[str, Any] = dict(
                user_mgr.reassign_legacy_token_file(
                    payload.filename, payload.target_user, overwrite=payload.overwrite, tracker=payload.tracker
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        self.get_auth_manager().record_audit(
            actor.username if actor else "admin",
            "legacy_token_reassigned",
            f"{result['source_filename']}->{result['target_filename']}",
        )
        return result

    def delete_account(self, username: str, request: Request) -> dict[str, str]:
        self._require_local_account_admin(request)
        actor = self.get_dashboard_principal(request)
        auth_manager = self.get_auth_manager()
        normalized = username.strip().lower()
        privacy_owner = auth_manager.delete_account_and_get_owner(username)
        if privacy_owner is None:
            raise HTTPException(status_code=404, detail="Dashboard account not found.")
        self._plex_pending.pop(normalized, None)
        if self._on_account_deleted is not None:
            self._on_account_deleted(privacy_owner)
        auth_manager.record_audit(actor.username if actor else "admin", "account_deleted", normalized)
        self.logger.info("Dashboard account deleted: %s", normalized)
        return {"status": "deleted"}


_ROUTES: tuple[tuple[str, str, list[str]], ...] = (
    ("/api/account/login", "dashboard_account_login", ["POST"]),
    ("/api/account/logout", "dashboard_account_logout", ["POST"]),
    ("/api/account/me", "dashboard_account_me", ["GET"]),
    ("/api/account/media-bindings", "dashboard_media_bindings", ["GET"]),
    ("/api/account/media-bindings", "bind_dashboard_media_account", ["POST"]),
    ("/api/account/media-bindings/{server}", "unbind_dashboard_media_account", ["DELETE"]),
    ("/api/account/media-bindings/plex/pin", "start_dashboard_plex_binding", ["POST"]),
    ("/api/account/media-bindings/plex/complete", "complete_dashboard_plex_binding", ["POST"]),
    ("/api/admin/accounts", "list_dashboard_accounts", ["GET"]),
    ("/api/admin/accounts", "create_dashboard_account", ["POST"]),
    ("/api/admin/accounts/{username}", "update_dashboard_account", ["PATCH"]),
    ("/api/admin/accounts/{username}", "delete_dashboard_account", ["DELETE"]),
    ("/api/admin/unlock", "admin_unlock", ["POST"]),
    ("/api/admin/lock", "admin_lock", ["POST"]),
)

_OPTIONAL_ROUTES: tuple[tuple[str, str, list[str]], ...] = (
    ("/api/admin/tokens/legacy", "list_legacy_tokens", ["GET"]),
    ("/api/admin/tokens/legacy/reassign", "reassign_legacy_token", ["POST"]),
)


def create_router(handlers: dict[str, Any]) -> APIRouter:
    """Register the existing typed account handlers on a focused router."""
    router = APIRouter(tags=["Dashboard Accounts"])
    for path, handler_name, methods in _ROUTES:
        router.add_api_route(path, handlers[handler_name], methods=methods, name=handler_name, response_model=None)
    for path, handler_name, methods in _OPTIONAL_ROUTES:
        if handler_name in handlers:
            router.add_api_route(path, handlers[handler_name], methods=methods, name=handler_name, response_model=None)
    return router

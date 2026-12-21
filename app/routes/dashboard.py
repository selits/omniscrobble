"""Dashboard request scope, HTML response and cookie handling."""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Optional, cast

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application import is_https_request
from app.routes.route_binding import RouteSpec, create_bound_router
from app.services.auth_templates import (
    AUTH_LOCKED_HTML,
    render_auth_locked_page,
    render_dashboard_login_page,
    render_trakt_auth_page,
)
from app.services.dashboard_view import DashboardScope, DashboardViewBuilder

if TYPE_CHECKING:
    from app.services.dashboard_auth_manager import DashboardPrincipal
    from app.services.user_manager import UserClientManager


_ROUTES: tuple[RouteSpec, ...] = (
    ("/auth", "auth_page", ("GET",), {"response_class": HTMLResponse}),
    ("/login", "dashboard_login_page", ("GET",), {"response_class": HTMLResponse}),
    ("/demo", "demo_dashboard", ("GET",), {"response_class": HTMLResponse}),
    ("/", "dashboard", ("GET",), {"response_class": HTMLResponse}),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    """Bind the four HTML dashboard pages to one focused router."""
    return create_bound_router(handlers, _ROUTES, "dashboard")


@dataclass(kw_only=True)
class DashboardHandlers:
    builder: DashboardViewBuilder
    template: str
    get_dashboard_principal: Callable[[Request], DashboardPrincipal | None]
    is_admin_request: Callable[[Request], bool]

    async def render_dashboard_response(
        self, request: Request, response: Response, is_demo: bool = False
    ) -> HTMLResponse:
        principal = None if is_demo else self.get_dashboard_principal(request)
        is_admin = True if is_demo else self.is_admin_request(request)
        scope = DashboardScope(
            is_demo=is_demo,
            is_admin=is_admin,
            principal=principal,
            base_url=str(request.base_url),
            scheme=request.base_url.scheme or "http",
            port=request.base_url.port,
            is_https=is_https_request(request),
        )
        view = await self.builder.gather(scope)
        rendered = self.builder.dashboard_renderer.render_template(self.template, view.replacements)
        rendered = rendered.replace("{{ROOT_PATH}}", view.replacements.get("{{ROOT_PATH}}", ""))
        result = HTMLResponse(
            content=rendered,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )
        config = self.builder.config
        cookie_path = getattr(config, "ROOT_PATH", "") or "/"
        query_token = request.query_params.get("token")
        if (
            not is_demo
            and getattr(config, "ALLOW_QUERY_ADMIN_TOKEN", False)
            and query_token
            and config.WEBHOOK_SECRET
            and secrets.compare_digest(query_token, config.WEBHOOK_SECRET)
        ):
            # Set the cookie on the response that is actually returned.
            result.set_cookie(
                key="admin_token",
                value=config.WEBHOOK_SECRET,
                httponly=True,
                secure=scope.is_https,
                samesite="lax",
                path=cookie_path,
                max_age=86400 * 30,
            )
        if (
            view.is_admin
            and (principal is None or principal.source != "local_account")
            and not request.cookies.get("csrf_token")
            and config.WEBHOOK_SECRET
        ):
            result.set_cookie(
                key="csrf_token",
                value=secrets.token_hex(16),
                httponly=False,
                secure=scope.is_https,
                samesite=cast(Literal["lax", "strict", "none"], config.COOKIE_SAMESITE or "lax"),
                path=cookie_path,
                max_age=86400 * 30,
            )
        return result


@dataclass(kw_only=True)
class AuthPageHandlers:
    """Standalone Trakt authorization and local-account login page handlers."""

    user_mgr: UserClientManager
    get_dashboard_principal: Callable[[Request], DashboardPrincipal | None]
    profile_for_request: Callable[[Request, Optional[str]], Optional[str]]
    get_cached_trakt_profile: Callable[[], Awaitable[Optional[dict[str, Any]]]]
    auth_locked_html: str = AUTH_LOCKED_HTML

    async def auth_page(self, request: Request, user: Optional[str] = None) -> HTMLResponse:
        root_path = str(request.scope.get("root_path") or "").rstrip("/")
        principal = self.get_dashboard_principal(request)
        if not principal:
            return HTMLResponse(
                content=render_auth_locked_page(self.auth_locked_html, root_path=root_path), status_code=401
            )
        try:
            target_uname = self.profile_for_request(request, user)
        except HTTPException as exc:
            return HTMLResponse(
                content=render_auth_locked_page(self.auth_locked_html, root_path=root_path),
                status_code=exc.status_code,
            )
        target_client = self.user_mgr.get_client(target_uname)
        already_connected = bool(target_client.is_authenticated())
        default_username = ""
        if not target_uname:
            profile = await self.get_cached_trakt_profile()
            default_username = str(profile.get("username") or "") if profile else ""
        rendered = render_trakt_auth_page(
            target_uname=target_uname,
            already_connected=already_connected,
            default_username=default_username,
            root_path=root_path,
        )
        return HTMLResponse(content=rendered)

    async def dashboard_login_page(self, request: Request) -> Response:
        root_path = str(request.scope.get("root_path") or "").rstrip("/")
        principal = self.get_dashboard_principal(request)
        if principal:
            return RedirectResponse(url=f"{root_path}/", status_code=303)
        return HTMLResponse(content=render_dashboard_login_page(root_path=root_path))

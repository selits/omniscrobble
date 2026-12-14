"""Health, metrics, and static application route bindings."""

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter

from app.routes.route_binding import RouteSpec, create_bound_router

_ROUTES: tuple[RouteSpec, ...] = (
    ("/health", "health_check", ("GET",), {}),
    ("/api/health/details", "get_health_details", ("GET",), {}),
    ("/api/health/tokens", "get_token_health", ("GET",), {}),
    ("/manifest.json", "pwa_manifest", ("GET",), {}),
    ("/sw.js", "service_worker", ("GET",), {}),
    ("/static/icons/icon-512.svg", "pwa_icon", ("GET",), {}),
    ("/static/icons/icon-192.svg", "pwa_icon", ("GET",), {}),
    ("/static/dashboard.css", "dashboard_stylesheet", ("GET",), {}),
    ("/static/dashboard-theme.css", "dashboard_theme_stylesheet", ("GET",), {}),
    ("/static/dashboard.js", "dashboard_script", ("GET",), {}),
    ("/metrics", "get_metrics", ("GET",), {}),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    return create_bound_router(handlers, _ROUTES, "system")

"""Analytics and annual report route bindings."""

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter

from app.routes.route_binding import RouteSpec, create_bound_router

_ROUTES: tuple[RouteSpec, ...] = (
    ("/api/analytics/summary", "get_analytics_summary", ("GET",), {}),
    ("/api/analytics/wrapped", "get_analytics_wrapped", ("GET",), {}),
    ("/api/analytics/export", "export_analytics", ("GET",), {}),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    return create_bound_router(handlers, _ROUTES, "analytics")

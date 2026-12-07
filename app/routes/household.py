"""Co-watch and household rule route bindings."""

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter

from app.routes.route_binding import RouteSpec, create_bound_router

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


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    return create_bound_router(handlers, _ROUTES, "household")

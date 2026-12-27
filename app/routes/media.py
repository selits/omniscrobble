"""Search and manual media operation route bindings."""

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter

from app.routes.route_binding import RouteSpec, create_bound_router

_ROUTES: tuple[RouteSpec, ...] = (
    ("/api/search", "search_media_endpoint", ("GET",), {}),
    ("/api/scrobble/manual", "manual_scrobble", ("POST",), {}),
    ("/api/scrobble/manual/pause", "pause_manual_playback", ("POST",), {}),
    ("/api/scrobble/manual/resume", "resume_manual_playback", ("POST",), {}),
    ("/api/scrobble/manual/cancel", "cancel_manual_playback", ("POST",), {}),
    ("/api/scrobble/manual/finish", "finish_manual_playback", ("POST",), {}),
    ("/api/history/remove", "remove_history_endpoint", ("POST",), {}),
    ("/api/watchlist", "add_to_watchlist", ("POST",), {}),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    return create_bound_router(handlers, _ROUTES, "media")

"""Backup and restore route bindings."""

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter

from app.routes.route_binding import RouteSpec, create_bound_router

_ROUTES: tuple[RouteSpec, ...] = (
    ("/api/backup", "export_backup", ("GET",), {}),
    ("/api/backup/snapshots", "list_backup_snapshots", ("GET",), {}),
    ("/api/backup/snapshots", "create_backup_snapshot", ("POST",), {}),
    ("/api/restore/preview", "preview_backup_restore", ("POST",), {}),
    ("/api/restore", "import_backup", ("POST",), {}),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    return create_bound_router(handlers, _ROUTES, "backup")

"""Small helper for binding runtime-owned handlers to focused route modules."""

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter

RouteSpec = tuple[str, str, tuple[str, ...], dict[str, Any]]


def create_bound_router(
    handlers: Mapping[str, Callable[..., Any]], routes: tuple[RouteSpec, ...], family: str
) -> APIRouter:
    """Build a router from explicit handler bindings and ordered route specs."""
    required = {handler_name for _, handler_name, _, _ in routes}
    missing = sorted(required - handlers.keys())
    if missing:
        raise ValueError(f"Missing {family} route handlers: {', '.join(missing)}")

    router = APIRouter()
    for path, handler_name, methods, options in routes:
        router.add_api_route(path, handlers[handler_name], methods=list(methods), name=handler_name, **options)
    return router

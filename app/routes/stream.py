"""Real-time Server-Sent Events (SSE) endpoint and router binding."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.routes.route_binding import RouteSpec, create_bound_router
from app.services.event_bus import EventBus, StreamCapacityError, StreamScope, format_sse

if TYPE_CHECKING:
    from app.services.dashboard_auth_manager import DashboardPrincipal

_ROUTES: tuple[RouteSpec, ...] = (("/api/stream", "stream_events", ("GET",), {}),)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    """Bind the SSE streaming endpoint to a focused router."""
    return create_bound_router(handlers, _ROUTES, "stream")


@dataclass(kw_only=True)
class StreamHandlers:
    """Scoped Server-Sent Events stream handlers."""

    event_bus: EventBus
    get_dashboard_principal: Callable[[Request], DashboardPrincipal | None]
    is_admin_request: Callable[[Request], bool]
    keepalive_seconds: float = 25.0

    def _resolve_scope(self, request: Request) -> StreamScope:
        if self.is_admin_request(request):
            return StreamScope(role="admin")
        principal = self.get_dashboard_principal(request)
        if principal is not None and principal.role == "member":
            username = principal.username.strip().lower() if principal.username else None
            return StreamScope(
                role="member",
                username=username,
                privacy_owner_id=principal.privacy_owner_id,
            )
        return StreamScope(role="public")

    async def stream_events(self, request: Request) -> StreamingResponse:
        """Open a scoped SSE stream for real-time dashboard updates."""
        headers = {
            "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        }
        if request.query_params.get("demo") == "true":

            async def _demo_stream() -> AsyncIterator[str]:
                yield 'event: connected\ndata: {"scope":"demo","demo":true}\n\n'

            return StreamingResponse(_demo_stream(), media_type="text/event-stream", headers=headers)

        scope = self._resolve_scope(request)
        try:
            subscriber = self.event_bus.subscribe(scope)
        except StreamCapacityError as exc:
            raise HTTPException(
                status_code=503,
                detail="Too many active event streams",
                headers={"Retry-After": "10"},
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Event stream is unavailable") from exc

        async def _generate() -> AsyncIterator[str]:
            try:
                connected_payload = json.dumps({"scope": scope.role}, separators=(",", ":"))
                yield f"retry: 3000\nevent: connected\ndata: {connected_payload}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(subscriber.queue.get(), timeout=self.keepalive_seconds)
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            break
                        yield ": keepalive\n\n"
                        continue
                    if item is None:
                        break
                    yield format_sse(item)
            except asyncio.CancelledError:
                return
            finally:
                self.event_bus.unsubscribe(subscriber)

        return StreamingResponse(_generate(), media_type="text/event-stream", headers=headers)

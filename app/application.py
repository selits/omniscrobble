"""HTTP application construction with explicit configuration, services and routers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from copy import deepcopy
from typing import TYPE_CHECKING, cast

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.clocks import Sleep
from app.dependencies import ApplicationServices
from app.services.connection_target import ConnectionTargetError
from app.transports import TransportFactory

if TYPE_CHECKING:
    from app.composition import ProductionServices
    from app.config import Config

Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]

WEBHOOK_BODY_LIMIT_BYTES = 1024 * 1024
WEBHOOK_METRIC_ENDPOINTS = {
    "/webhook": "webhook",
    "/jellyfin": "webhook_jellyfin",
    "/webhook/jellyfin": "webhook_jellyfin",
    "/emby": "webhook_emby",
    "/webhook/emby": "webhook_emby",
    "/tautulli": "webhook_tautulli",
    "/webhook/tautulli": "webhook_tautulli",
    "/api/scrobble": "api_scrobble",
    "/sonarr": "sonarr",
    "/radarr": "radarr",
    "/api/test/webhook": "test_webhook",
    "/api/debug/replay": "debug_replay",
}
WEBHOOK_LISTENER_ENDPOINTS = {
    "/webhook": ("plex", "/webhook"),
    "/jellyfin": ("jellyfin", "/webhook/jellyfin"),
    "/webhook/jellyfin": ("jellyfin", "/webhook/jellyfin"),
    "/emby": ("emby", "/webhook/emby"),
    "/webhook/emby": ("emby", "/webhook/emby"),
    "/tautulli": ("tautulli", "/webhook/tautulli"),
    "/webhook/tautulli": ("tautulli", "/webhook/tautulli"),
}


def _request_route_path(scope: Scope) -> str:
    path = cast(str, scope["path"])
    root_path = scope.get("root_path", "").rstrip("/")
    if root_path and path.startswith(root_path + "/"):
        return path[len(root_path) :]
    return path


async def _handle_request_validation_error(request: Request, exc: Exception) -> Response:
    validation_error = cast(RequestValidationError, exc)
    try:
        return await request_validation_exception_handler(request, validation_error)
    except RecursionError:
        if request.method != "POST" or _request_route_path(request.scope) not in WEBHOOK_METRIC_ENDPOINTS:
            raise
        return JSONResponse(status_code=400, content={"detail": "Webhook JSON body is too deeply nested."})


class WebhookBodyTooLarge(HTTPException):
    def __init__(self, limit: int) -> None:
        super().__init__(
            status_code=413,
            detail=f"Webhook request body exceeds the {limit}-byte limit.",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )


class WebhookBodyLimitMiddleware:
    """Count webhook body bytes as downstream handlers read them."""

    def __init__(self, app: ASGIApp, max_body_bytes: int = WEBHOOK_BODY_LIMIT_BYTES) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return

        path = _request_route_path(scope)
        endpoint = WEBHOOK_METRIC_ENDPOINTS.get(path)
        if endpoint is None:
            await self.app(scope, receive, send)
            return

        content_length = next((value for name, value in scope["headers"] if name == b"content-length"), b"0")
        try:
            declared_size = int(content_length)
        except ValueError:
            declared_size = 0
        body_size = 0

        async def limited_receive() -> Message:
            nonlocal body_size
            if declared_size <= self.max_body_bytes:
                message = await receive()
                if message["type"] != "http.request":
                    return message
                body_size += len(message.get("body", b""))
                if body_size <= self.max_body_bytes:
                    return message

            runtime = getattr(scope["app"].state, "runtime", None)
            if runtime is not None:
                runtime.metrics_registry.record_request(endpoint, 413)
                listener = WEBHOOK_LISTENER_ENDPOINTS.get(path)
                if listener is not None:
                    runtime.webhook_debugger.record_listener_attempt(*listener, 413, "payload_too_large")
            raise WebhookBodyTooLarge(self.max_body_bytes)

        await self.app(scope, limited_receive, send)


def is_https_request(request: Request) -> bool:
    # ProxyHeadersMiddleware applies forwarded scheme only for configured proxies.
    return request.url.scheme == "https"


async def security_and_cache_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if is_https_request(request):
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    path = _request_route_path(request.scope)
    if path in {"/", "/demo", "/sw.js"} or path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


@asynccontextmanager
async def _empty_lifespan(application: FastAPI) -> AsyncIterator[None]:
    yield


async def connection_target_error(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


def create_app(
    config: type[Config],
    services: ApplicationServices,
    *,
    version: str,
    routers: Sequence[APIRouter] = (),
    lifespan: Lifespan = _empty_lifespan,
) -> FastAPI:
    """Construct HTTP infrastructure; callers explicitly assemble feature routes.

    This function never imports the legacy production assembly or constructs
    storage/clients. app.main still assembles legacy routes after calling it.
    """
    root_path = getattr(config, "ROOT_PATH", "") or ""
    application = FastAPI(title="Omniscrobble", version=version, lifespan=lifespan, root_path=root_path)
    application.add_exception_handler(ConnectionTargetError, connection_target_error)
    application.add_exception_handler(RequestValidationError, _handle_request_validation_error)
    application.state.config = config
    application.state.services = services
    trusted_proxies = getattr(config, "FORWARDED_ALLOW_IPS", "127.0.0.1,::1") or "127.0.0.1,::1"
    application.add_middleware(WebhookBodyLimitMiddleware)
    application.add_middleware(ProxyHeadersMiddleware, trusted_hosts=trusted_proxies)
    application.middleware("http")(security_and_cache_middleware)
    for router in routers:
        application.include_router(router)
    return application


def create_production_app(
    config: type[Config],
    services: ProductionServices | None = None,
    *,
    version: str,
    clock: Callable[[], float] | None = None,
    monotonic: Callable[[], float] | None = None,
    transport_factory: TransportFactory | None = None,
    sleep: Sleep | None = None,
) -> FastAPI:
    """Assemble every production route with one application's owned runtime."""
    from app.runtime import create_production_app as assemble

    if services is None:
        values = {
            name: deepcopy(value)
            for cls in reversed(config.__mro__)
            for name, value in vars(cls).items()
            if name.isupper()
        }
        config = cast("type[Config]", type(config.__name__ + "Runtime", (config,), values))
    return assemble(
        config,
        services,
        version=version,
        clock=clock,
        monotonic=monotonic,
        transport_factory=transport_factory,
        sleep=sleep,
    )

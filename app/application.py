"""HTTP application construction with explicit configuration, services and routers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from copy import deepcopy
from typing import TYPE_CHECKING, cast

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.clocks import Sleep
from app.dependencies import ApplicationServices
from app.services.connection_target import ConnectionTargetError
from app.transports import TransportFactory

if TYPE_CHECKING:
    from app.composition import ProductionServices
    from app.config import Config

Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]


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
    path = request.url.path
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
    application = FastAPI(title="Omniscrobble", version=version, lifespan=lifespan)
    application.add_exception_handler(ConnectionTargetError, connection_target_error)
    application.state.config = config
    application.state.services = services
    trusted_proxies = getattr(config, "FORWARDED_ALLOW_IPS", "127.0.0.1,::1") or "127.0.0.1,::1"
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

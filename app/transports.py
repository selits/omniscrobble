"""Lazy HTTP-session construction with application-owned transport factories."""

from collections.abc import Callable

import httpx

TransportFactory = Callable[[], httpx.AsyncBaseTransport]


def create_http_client(
    *,
    timeout: float,
    transport_factory: TransportFactory | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Create a session on first use; its owner must await session cleanup.

    Factories return a fresh transport for each session. A directly supplied
    transport takes precedence over a factory and belongs to that session.
    """
    if transport is not None:
        return httpx.AsyncClient(timeout=timeout, transport=transport)
    if transport_factory is not None:
        return httpx.AsyncClient(timeout=timeout, transport=transport_factory())
    return httpx.AsyncClient(timeout=timeout)

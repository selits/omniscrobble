"""Shared setup for legacy integration tests split into focused modules."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from fastapi import FastAPI

if TYPE_CHECKING:
    from app.runtime import ProductionRuntime
    from app.services.settings_manager import SettingsManager


def make_async_test_client(app: FastAPI, **kwargs: Any) -> AsyncASGITestClient:
    """Build an HTTPX async client for API tests."""
    raise_server_exceptions = kwargs.pop("raise_server_exceptions", True)
    transport = httpx.ASGITransport(
        app=app,
        raise_app_exceptions=raise_server_exceptions,
        client=("testclient", 50000),
    )
    return AsyncASGITestClient(transport=transport, base_url="http://testserver", **kwargs)


async def drain_runtime_tasks(runtime: ProductionRuntime) -> None:
    """Wait for owned dispatch chains rather than guessing their duration."""
    while runtime.pending_tasks:
        await asyncio.gather(*tuple(runtime.pending_tasks), return_exceptions=True)
        # Gathering already-finished tasks can return before their done callbacks run.
        await asyncio.sleep(0)


async def dashboard_asset_text(client: httpx.AsyncClient) -> str:
    """Return the separately served dashboard assets for source assertions."""
    css = await client.get("/static/dashboard.css")
    themes = await client.get("/static/dashboard-theme.css")
    script = await client.get("/static/dashboard.js")
    assert css.status_code == themes.status_code == script.status_code == 200
    return themes.text + css.text + script.text


class AsyncASGITestClient(httpx.AsyncClient):
    """Keep test requests separate from mocks of outbound HTTPX methods."""

    async def request(self, method: str, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        # Model the dashboard browser's normal double-submit behavior for tests
        # that install a legacy shared-secret cookie directly.
        if method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            admin_token = self.cookies.get("admin_token")
            csrf_cookie = self.cookies.get("csrf_token")
            if admin_token:
                if not csrf_cookie:
                    csrf_cookie = admin_token
                    self.cookies.set("csrf_token", csrf_cookie)
                headers = dict(kwargs.get("headers") or {})
                headers.setdefault("x-csrf-token", csrf_cookie)
                kwargs["headers"] = headers
        return await super().request(method, url, **kwargs)

    async def get(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("POST", url, **kwargs)

    async def put(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("PUT", url, **kwargs)

    async def delete(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("DELETE", url, **kwargs)

    async def patch(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("PATCH", url, **kwargs)


@pytest.fixture
def _ensure_servers_enabled_for_tests(isolated_settings: SettingsManager, runtime: ProductionRuntime) -> Iterator[None]:
    """Isolate settings and enable media server ingestion for webhook tests."""
    runtime.playback_mgr.clear()
    isolated_settings.set_server_enabled("plex", True)
    isolated_settings.set_server_enabled("jellyfin", True)
    isolated_settings.set_server_enabled("emby", True)
    orig_recon = isolated_settings.get_reconciliation_settings(mask_token=False)
    runtime.reverse_sync_mgr.update_config(
        plex_url=orig_recon.get("plex_url", ""),
        plex_token=orig_recon.get("plex_token", ""),
        jellyfin_url=orig_recon.get("jellyfin_url", ""),
        jellyfin_token=orig_recon.get("jellyfin_token", ""),
        emby_url=orig_recon.get("emby_url", ""),
        emby_token=orig_recon.get("emby_token", ""),
    )
    yield
    runtime.playback_mgr.clear()

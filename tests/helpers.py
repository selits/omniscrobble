"""Shared setup for legacy integration tests split into focused modules."""

import asyncio

import httpx
import pytest


def make_async_test_client(app, **kwargs):
    """Build an HTTPX async client for API tests."""
    raise_server_exceptions = kwargs.pop("raise_server_exceptions", True)
    transport = httpx.ASGITransport(
        app=app,
        raise_app_exceptions=raise_server_exceptions,
        client=("testclient", 50000),
    )
    return AsyncASGITestClient(transport=transport, base_url="http://testserver", **kwargs)


async def drain_runtime_tasks(runtime):
    """Wait for owned dispatch chains rather than guessing their duration."""
    while runtime.pending_tasks:
        await asyncio.gather(*tuple(runtime.pending_tasks), return_exceptions=True)


async def dashboard_asset_text(client):
    """Return the separately served dashboard assets for source assertions."""
    css = await client.get("/static/dashboard.css")
    themes = await client.get("/static/dashboard-theme.css")
    script = await client.get("/static/dashboard.js")
    assert css.status_code == themes.status_code == script.status_code == 200
    return themes.text + css.text + script.text


class AsyncASGITestClient(httpx.AsyncClient):
    """Keep test requests separate from mocks of outbound HTTPX methods."""

    async def request(self, method, url, **kwargs):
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

    async def get(self, url, **kwargs):
        return await self.request("GET", url, **kwargs)

    async def post(self, url, **kwargs):
        return await self.request("POST", url, **kwargs)

    async def put(self, url, **kwargs):
        return await self.request("PUT", url, **kwargs)

    async def delete(self, url, **kwargs):
        return await self.request("DELETE", url, **kwargs)

    async def patch(self, url, **kwargs):
        return await self.request("PATCH", url, **kwargs)


@pytest.fixture
def _ensure_servers_enabled_for_tests(isolated_settings, runtime):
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

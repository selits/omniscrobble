"""Independent HTTP construction and injected service/lifecycle contracts."""

import asyncio
import logging
import subprocess
import sys
import threading
from contextlib import asynccontextmanager, nullcontext, suppress
from dataclasses import MISSING, fields
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel

from app.application import create_app, is_https_request
from app.dependencies import ApplicationServices, get_services, services_from_app
from app.routes.accounts import DashboardAccountHandlers, create_router
from app.services.dashboard_auth_manager import DashboardAuthManager


class LocalConfig:
    WEBHOOK_SECRET = "factory-test-secret"
    COOKIE_SAMESITE = "lax"
    FORWARDED_ALLOW_IPS = "127.0.0.1"


def make_services(**overrides):
    """Build independent fake integrations; tests replace the service under test."""
    dependencies = {
        item.name: Mock(name=item.name)
        for item in fields(ApplicationServices)
        if item.default is MISSING and item.default_factory is MISSING
    }
    dependencies.update(overrides)
    return ApplicationServices(**dependencies)


def test_factory_import_does_not_load_production_configuration_or_state():
    program = """
import sys
from pathlib import Path
root = Path.cwd()
def audit(event, args):
    if event == 'open' and isinstance(args[0], str):
        path = Path(args[0]).absolute()
        if path in {root / '.env', root / 'trakt_tokens.json'} or path.is_relative_to(root / 'data'):
            raise AssertionError('Production state accessed while importing factory')
sys.addaudithook(audit)
from app.application import create_app
from app.composition import build_services
assert 'app.main' not in sys.modules
assert 'app.config' not in sys.modules
assert 'app.services.settings_manager' not in sys.modules
"""
    subprocess.run([sys.executable, "-c", program], cwd=Path(__file__).resolve().parents[1], check=True)


@pytest.mark.asyncio
async def test_forwarded_headers_are_accepted_only_from_trusted_proxy():
    router = APIRouter()

    @router.get("/probe")
    async def probe(request: Request):
        return {"client": request.client.host, "scheme": request.url.scheme}

    services = make_services()
    app = create_app(LocalConfig, services, version="test", routers=[router])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("203.0.113.10", 1234)),
        base_url="http://testserver",
    ) as client:
        forged = await client.get("/probe", headers={"x-forwarded-for": "198.51.100.7", "x-forwarded-proto": "https"})
    assert forged.json() == {"client": "203.0.113.10", "scheme": "http"}

    class TrustedProxyConfig(LocalConfig):
        FORWARDED_ALLOW_IPS = "203.0.113.0/24"

    trusted_app = create_app(TrustedProxyConfig, services, version="test", routers=[router])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=trusted_app, client=("203.0.113.10", 1234)),
        base_url="http://testserver",
    ) as client:
        forwarded = await client.get(
            "/probe", headers={"x-forwarded-for": "198.51.100.7", "x-forwarded-proto": "https"}
        )
    assert forwarded.json() == {"client": "198.51.100.7", "scheme": "https"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/webhook",
        "/jellyfin",
        "/webhook/jellyfin",
        "/emby",
        "/webhook/emby",
        "/sonarr",
        "/radarr",
        "/api/scrobble",
        "/api/test/webhook",
        "/api/debug/replay",
    ],
)
async def test_webhook_body_limit_rejects_oversized_declared_bodies(path):
    router = APIRouter()

    @router.post(path)
    async def echo_body(request: Request):
        return {"size": len(await request.body())}

    app = create_app(LocalConfig, make_services(), version="test", routers=[router])
    content = b"x" * (1024 * 1024 + 1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post(path, content=content, headers={"content-type": "application/json"})

    assert response.status_code == 413
    assert "1048576-byte" in response.text


@pytest.mark.asyncio
async def test_webhook_body_limit_counts_chunked_uploads():
    router = APIRouter()

    @router.post("/webhook")
    async def echo_body(request: Request):
        return {"size": len(await request.body())}

    app = create_app(LocalConfig, make_services(), version="test", routers=[router])

    async def chunks():
        yield b"a" * (1024 * 1024)
        yield b"b"
        pytest.fail("Oversized webhook body was fully consumed")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post("/webhook", content=chunks(), headers={"content-type": "application/json"})

    assert response.status_code == 413


@pytest.mark.asyncio
async def test_webhook_body_limit_accepts_exact_limit_across_chunks():
    router = APIRouter()

    @router.post("/webhook")
    async def echo_body(request: Request):
        return {"size": len(await request.body())}

    app = create_app(LocalConfig, make_services(), version="test", routers=[router])

    async def chunks():
        yield b"a" * (1024 * 1024 // 2)
        yield b"b" * (1024 * 1024 // 2)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post("/webhook", content=chunks(), headers={"content-type": "application/json"})

    assert response.status_code == 200
    assert response.json() == {"size": 1024 * 1024}


@pytest.mark.asyncio
async def test_webhook_body_limit_rejection_keeps_https_security_headers():
    router = APIRouter()

    @router.post("/webhook")
    async def echo_body(request: Request):
        return {"size": len(await request.body())}

    app = create_app(LocalConfig, make_services(), version="test", routers=[router])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post(
            "/webhook",
            content=b"x" * (1024 * 1024 + 1),
            headers={"content-type": "application/json", "x-forwarded-proto": "https"},
        )

    assert response.status_code == 413
    assert response.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
    assert response.headers["x-frame-options"] == "SAMEORIGIN"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/scrobble", "/api/test/webhook", "/api/debug/replay"])
async def test_webhook_body_limit_returns_400_for_deeply_nested_json(path):
    router = APIRouter()

    class Payload(BaseModel):
        payload: dict

    @router.post(path)
    async def accept_payload(body: Payload):
        return {"accepted": True}

    app = create_app(LocalConfig, make_services(), version="test", routers=[router])
    nested = b"[" * 2000 + b"0" + b"]" * 2000
    content = b'{"payload":' + nested + b"}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post(path, content=content, headers={"content-type": "application/json"})

    assert response.status_code == 400
    assert response.json()["detail"] in {
        "There was an error parsing the body",
        "Webhook JSON body is too deeply nested.",
    }


@pytest.mark.asyncio
async def test_account_apps_keep_sessions_passwords_and_files_separate(tmp_path):
    def build(directory, password):
        auth = DashboardAuthManager(directory / "accounts.json")
        auth.create_account("casey", password)

        def unavailable(request: Request):
            raise HTTPException(403, "Global administration is unavailable in this account-only fixture")

        handlers = DashboardAccountHandlers(
            config=LocalConfig,
            get_auth_manager=lambda: auth,
            is_admin_request=lambda request: False,
            is_https_request=is_https_request,
            require_dashboard_permission=unavailable,
            get_dashboard_principal=lambda request: auth.resolve_session(request.cookies.get("dashboard_session", "")),
            logger=logging.getLogger(__name__),
        )
        router = create_router(
            {
                "dashboard_account_login": handlers.login,
                "dashboard_account_logout": handlers.logout,
                "dashboard_account_me": handlers.me,
                "dashboard_media_bindings": handlers.media_bindings,
                "bind_dashboard_media_account": handlers.bind_media_account,
                "unbind_dashboard_media_account": handlers.unbind_media_account,
                "start_dashboard_plex_binding": handlers.start_plex_binding,
                "complete_dashboard_plex_binding": handlers.complete_plex_binding,
                "list_dashboard_accounts": handlers.list_accounts,
                "create_dashboard_account": handlers.create_account,
                "update_dashboard_account": handlers.update_account,
                "delete_dashboard_account": handlers.delete_account,
                "admin_unlock": unavailable,
                "admin_lock": unavailable,
            }
        )
        services = make_services(auth=auth)
        return create_app(LocalConfig, services, version="test", routers=[router]), services

    first, first_services = build(tmp_path / "first", "first password")
    second, second_services = build(tmp_path / "second", "second password")
    assert first_services.worker_tasks is not second_services.worker_tasks
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=first), base_url="http://testserver") as one,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=second), base_url="http://testserver") as two,
    ):
        assert (
            await one.post("/api/account/login", json={"username": "casey", "password": "first password"})
        ).status_code == 200
        assert (
            await two.post("/api/account/login", json={"username": "casey", "password": "first password"})
        ).status_code == 401
        assert (
            await two.post("/api/account/login", json={"username": "casey", "password": "second password"})
        ).status_code == 200
        foreign = await two.get(
            "/api/account/me", headers={"cookie": f"dashboard_session={one.cookies['dashboard_session']}"}
        )
        assert foreign.status_code == 401
        assert (await one.get("/api/account/me")).json()["username"] == "casey"
        assert (await two.get("/api/account/me")).json()["username"] == "casey"
        first_services.auth.revoke_session(one.cookies["dashboard_session"])
        assert (await one.get("/api/account/me")).status_code == 401
        assert (await two.get("/api/account/me")).status_code == 200
    assert first_services.auth.accounts_file != second_services.auth.accounts_file


@pytest.mark.asyncio
async def test_account_login_runs_password_verification_off_event_loop(tmp_path, monkeypatch):
    auth = DashboardAuthManager(tmp_path / "accounts.json")
    auth.create_account("casey", "correct horse battery staple")
    event_loop_thread = threading.get_ident()
    original_authenticate = auth.authenticate

    def verify_off_loop(*args, **kwargs):
        assert threading.get_ident() != event_loop_thread
        return original_authenticate(*args, **kwargs)

    monkeypatch.setattr(auth, "authenticate", verify_off_loop)

    def unavailable(request: Request):
        raise HTTPException(403, "Global administration is unavailable in this account-only fixture")

    handlers = DashboardAccountHandlers(
        config=LocalConfig,
        get_auth_manager=lambda: auth,
        is_admin_request=lambda request: False,
        is_https_request=is_https_request,
        require_dashboard_permission=unavailable,
        get_dashboard_principal=lambda request: auth.resolve_session(request.cookies.get("dashboard_session", "")),
        logger=logging.getLogger(__name__),
    )
    router = create_router(
        {
            "dashboard_account_login": handlers.login,
            "dashboard_account_logout": handlers.logout,
            "dashboard_account_me": handlers.me,
            "dashboard_media_bindings": handlers.media_bindings,
            "bind_dashboard_media_account": handlers.bind_media_account,
            "unbind_dashboard_media_account": handlers.unbind_media_account,
            "start_dashboard_plex_binding": handlers.start_plex_binding,
            "complete_dashboard_plex_binding": handlers.complete_plex_binding,
            "list_dashboard_accounts": handlers.list_accounts,
            "create_dashboard_account": handlers.create_account,
            "update_dashboard_account": handlers.update_account,
            "delete_dashboard_account": handlers.delete_account,
            "admin_unlock": unavailable,
            "admin_lock": unavailable,
        }
    )
    app = create_app(LocalConfig, make_services(auth=auth), version="test", routers=[router])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post(
            "/api/account/login", json={"username": "casey", "password": "correct horse battery staple"}
        )
    assert response.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("path,cache", [("/api/probe", "no-cache"), ("/static/probe", "public")])
async def test_factory_preserves_security_and_cache_headers(path, cache):
    router = APIRouter()

    @router.get(path)
    async def probe(request: Request):
        assert get_services(request) is services
        return Response("ok", headers={"Cache-Control": "public, max-age=3600"})

    services = make_services()
    application = create_app(LocalConfig, services, version="test", routers=[router])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://testserver"
    ) as client:
        response = await client.get(path, headers={"x-forwarded-proto": "https"})
        assert response.status_code == 200
        assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert response.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"
        assert response.headers["Cache-Control"].startswith(cache)


@pytest.mark.asyncio
async def test_injected_lifespans_clean_up_only_their_own_resources_on_error():
    resources = {}

    @asynccontextmanager
    async def lifecycle(application):
        services = services_from_app(application)
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
        task = asyncio.create_task(asyncio.Event().wait())
        services.worker_tasks["test"] = task
        resources[id(application)] = client, task
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await client.aclose()
            services.worker_tasks.clear()

    first = create_app(LocalConfig, make_services(), version="test", lifespan=lifecycle)
    second = create_app(LocalConfig, make_services(), version="test", lifespan=lifecycle)
    async with first.router.lifespan_context(first):
        with pytest.raises(RuntimeError, match="request failed"):
            async with second.router.lifespan_context(second):
                raise RuntimeError("request failed")
        assert resources[id(second)][0].is_closed
        assert resources[id(second)][1].cancelled()
        assert not resources[id(first)][0].is_closed
        assert not resources[id(first)][1].done()
    assert resources[id(first)][0].is_closed
    assert services_from_app(first).worker_tasks == services_from_app(second).worker_tasks == {}


def test_services_must_be_explicitly_bound():
    with pytest.raises(RuntimeError, match="not been bound"):
        services_from_app(FastAPI())


@pytest.mark.asyncio
async def test_default_factory_lifespan_does_not_start_production_workers():
    services = make_services()
    application = create_app(LocalConfig, services, version="test")
    async with application.router.lifespan_context(application):
        assert services.worker_tasks == {}
        services.trackers.trakt.assert_not_called()
    assert services.worker_tasks == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["normal", "body", "startup", "startup_sync", "close", "worker"])
async def test_legacy_composition_tracks_workers_and_cleans_up_on_exit(monkeypatch, failure, runtime):

    with monkeypatch.context() as scoped_patch:

        async def wait():
            await asyncio.Event().wait()

        for name in (
            "queue_worker_loop",
            "reverse_sync_worker_loop",
            "scrobble_heartbeat_worker_loop",
            "weekly_digest_worker_loop",
            "partner_token_refresh_loop",
            "token_monitor_worker_loop",
            "background_cloud_sync_worker_loop",
            "arr_watchlist_worker_loop",
        ):
            scoped_patch.setattr(runtime, name, wait)
        scoped_patch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: False)
        targets = [
            runtime.reverse_sync_mgr.plex,
            runtime.reverse_sync_mgr.jellyfin,
            runtime.reverse_sync_mgr.emby,
            runtime.sonarr,
            runtime.radarr,
            runtime.arr_bridge.sonarr,
            runtime.arr_bridge.radarr,
            runtime.arr_bridge.overseerr,
            runtime.simkl,
            runtime.anilist,
            runtime.mal,
            runtime.tmdb,
            runtime.letterboxd,
            runtime.trakt,
            runtime.notifier,
        ]
        closers = []
        for target in targets:
            close = AsyncMock()
            scoped_patch.setattr(target, "close", close)
            closers.append(close)
        close_users = AsyncMock()
        scoped_patch.setattr(runtime.user_mgr, "close_all", close_users)
        tasks = []

        def fail_startup():
            tasks.extend(runtime.application_services.worker_tasks.values())
            raise RuntimeError("lifespan interrupted")

        if failure == "startup":
            scoped_patch.setattr(runtime.trakt, "get_token_info", fail_startup)
        elif failure == "startup_sync":
            scoped_patch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: True)
            scoped_patch.setattr(
                runtime.settings_mgr, "get_reconciliation_settings", lambda **kwargs: {"sync_on_startup": True}
            )
            scoped_patch.setattr(runtime.reverse_sync_mgr, "run_startup_sync", wait)
            scoped_patch.setattr(runtime.multi_tracker, "tracker_states", fail_startup)
        elif failure == "close":
            closers[0].side_effect = RuntimeError("lifespan interrupted")
        elif failure == "worker":

            async def broken_worker():
                raise RuntimeError("lifespan interrupted")

            scoped_patch.setattr(runtime, "queue_worker_loop", broken_worker)
        context = pytest.raises(RuntimeError, match="lifespan interrupted") if failure != "normal" else nullcontext()
        with context:
            async with runtime.lifespan(runtime.app):
                tasks.extend(runtime.application_services.worker_tasks.values())
                assert runtime.queue_worker_task in tasks
                if failure == "body":
                    raise RuntimeError("lifespan interrupted")
                if failure == "worker":
                    await asyncio.sleep(0)
        assert tasks
        assert all(task.done() for task in tasks)
        assert all(task.cancelled() for task in tasks if failure != "worker" or task is not tasks[0])
        if failure == "startup_sync":
            assert len(tasks) >= 8  # Includes the formerly detached startup reconciliation.
        assert runtime.application_services.worker_tasks == {}
        assert runtime.queue_worker_task is None
        for close in [*closers, close_users]:
            close.assert_awaited_once()

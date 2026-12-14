"""Typed dashboard presentation and HTTP contracts without production assembly."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, Request, Response

from app.routes.dashboard import DashboardHandlers
from app.services.dashboard_auth_manager import DashboardPrincipal
from app.services.dashboard_renderer import DashboardRenderer
from app.services.dashboard_view import (
    DashboardActivityView,
    DashboardCards,
    DashboardScope,
    DashboardStats,
    DashboardViewBuilder,
)
from app.services.demo_manager import DemoManager
from tests.test_media_events import events as events


@pytest.fixture
def dashboard(events, monkeypatch):
    p, services = events.processor, events.services
    p.config.WEBHOOK_SECRET = "dashboard-test-secret"
    p.config.ALLOW_QUERY_ADMIN_TOKEN = True
    p.config.CO_WATCH_USER = "partner-private"
    p.config.PLEX_ALLOWED_USERS = ["owner-private"]
    p.config.EXTERNAL_URL = "https://private.invalid:8443"
    p.config.COOKIE_SAMESITE = "strict"
    for target, name, value in [
        (services.reconciliation, "get_status", AsyncMock(return_value={})),
        (services.cloud_sync, "get_status", Mock(return_value={})),
        (services.acquisition, "get_ecosystem_status", AsyncMock(return_value={})),
        (services.acquisition, "get_status", AsyncMock(return_value={})),
        (services.multi_tracker, "get_status", AsyncMock(return_value={"trackers": {}})),
        (
            services.analytics,
            "get_summary",
            Mock(
                return_value={"total_scrobbles": 1, "movies_watched": 1, "episodes_watched": 0, "ratings_submitted": 0}
            ),
        ),
        (services.playback, "get_active_sessions", Mock(return_value=[])),
        (services.playback, "get_recently_finished", Mock(return_value=None)),
        (services.users, "is_user_authenticated", Mock(return_value=True)),
    ]:
        monkeypatch.setattr(target, name, value)
    records = [
        {
            "event_id": f"event-{user}",
            "timestamp": "2023-11-14 22:13:20",
            "user": user,
            "event": "media.scrobble",
            "action": "mark_watched",
            "title": f"{user} film",
            "type": "movie",
            "progress": "100.0%",
            "result_status": "ok",
        }
        for user in ("casey", "jordan")
    ]
    builder = DashboardViewBuilder(
        config=p.config,
        trackers=services.trackers,
        sonarr=services.sonarr,
        settings_mgr=services.settings,
        user_mgr=services.users,
        queue_mgr=services.queue,
        notifier=services.notifications,
        playback_mgr=services.playback,
        cowatch_mgr=services.household,
        household_mgr=services.household,
        reverse_sync_mgr=services.reconciliation,
        cloud_sync_mgr=services.cloud_sync,
        analytics_mgr=services.analytics,
        arr_bridge=services.acquisition,
        multi_tracker=services.multi_tracker,
        dashboard_renderer=DashboardRenderer(p.config, settings=services.settings),
        demo_mgr=DemoManager(analytics=services.analytics, clock=lambda: 1_700_000_000.0),
        recent_events=records,
        scrobble_stats={"total": 3, "movies": 2, "episodes": 1, "ratings": 4, "collections": 5},
        get_cached_trakt_profile=AsyncMock(return_value={"username": "owner-private"}),
        get_uptime_str=lambda: "1m",
        mask_username=Mock(side_effect=lambda user: "MASKED" if user else ""),
        APP_VERSION="3.5.0",
        repo_url="https://github.com/selits/omniscrobble",
    )
    template = "\n".join(
        [
            "{{ACCOUNT_DISPLAY}}",
            "{{ALLOWED_USERS_DISPLAY}}",
            "{{STATUS_BADGE}}",
            "{{WEBHOOK_CARD}}",
            "{{COWATCH_CARD}}",
            "{{EVENT_ROWS}}",
            "{{STAT_TOTAL}}",
            "{{BACKUP_CARD}}",
            "{{RECONCILIATION_CARD}}",
            "{{SIMKL_CARD}}",
            "{{ADMIN_BTN}}",
            "{{INCOGNITO_BTN}}",
            "{{IS_ADMIN_JS}}",
            "{{IS_DEMO_JS}}",
            "{{IS_MEMBER_JS}}",
            "{{ACCOUNT_USERNAME_JS}}",
            "{{APP_VERSION}}",
            "{{REPO_URL}}",
        ]
    )
    handlers = DashboardHandlers(
        builder=builder,
        template=template,
        get_dashboard_principal=Mock(return_value=None),
        is_admin_request=Mock(return_value=False),
    )
    return SimpleNamespace(builder=builder, handlers=handlers, events=events, template=template)


def scope(role="public", **kwargs):
    principal = DashboardPrincipal("casey", role, "local_account") if role in {"member", "admin"} else None
    values = dict(
        is_demo=role == "demo",
        is_admin=role in {"admin", "demo"},
        principal=principal,
        base_url="http://testserver:8000/",
        scheme="http",
        port=8000,
        is_https=False,
    )
    values.update(kwargs)
    return DashboardScope(**values)


@pytest.mark.parametrize("role", ["public", "admin", "member", "demo"])
@pytest.mark.asyncio
async def test_typed_view_matches_scope_and_keeps_replacement_values_strings(dashboard, role):
    h = dashboard
    view = await h.builder.gather(scope(role))
    assert isinstance(view.stats, DashboardStats) and isinstance(view.cards, DashboardCards)
    assert isinstance(view.activity, DashboardActivityView)
    assert (view.is_admin, view.is_demo) == (role in {"admin", "demo"}, role == "demo")
    assert view.member_profile == ("casey" if role == "member" else None)
    assert all(isinstance(key, str) and isinstance(value, str) for key, value in view.replacements.items())
    assert view.replacements["{{APP_VERSION}}"] == "3.5.0"
    assert view.replacements["{{REPO_URL}}"] == "https://github.com/selits/omniscrobble"
    assert bool(view.replacements["{{INCOGNITO_BTN}}"]) is (role in {"admin", "member"})
    if role == "member":
        assert view.stats.total == 1 and view.stats.collections == 0
    elif role != "demo":
        assert view.stats.total == 3 and view.stats.ratings == 4


@pytest.mark.asyncio
async def test_public_view_masks_account_partner_host_port_and_secret(dashboard):
    h = dashboard
    view = await h.builder.gather(scope())
    html = h.builder.dashboard_renderer.render_template(h.template, view.replacements)
    for value in ["owner-private", "partner-private", "private.invalid", "8443", "dashboard-test-secret"]:
        assert value not in html
    assert "MASKED" in html and "●●●●●●●●" in html
    assert "lockAdmin()" not in view.replacements["{{ADMIN_BTN}}"]
    h.builder.mask_username.assert_any_call("owner-private")


@pytest.mark.asyncio
async def test_admin_view_retains_real_configuration_and_controls(dashboard):
    h = dashboard
    view = await h.builder.gather(scope("admin"))
    html = h.builder.dashboard_renderer.render_template(h.template, view.replacements)
    assert "owner-private" in html and "private.invalid:8443" in html and "dashboard-test-secret" in html
    assert "lockAdmin()" in html and "clearHistory()" in view.replacements["{{CLEAR_BUTTON}}"]
    assert view.replacements["{{ACCOUNT_USERNAME_JS}}"] == '"casey"'


@pytest.mark.parametrize("role", ["public", "admin"])
@pytest.mark.parametrize("connected,enabled", [(False, True), (True, True), (True, False)])
@pytest.mark.asyncio
async def test_tracker_connection_and_pause_status_keep_controls_and_health(
    dashboard, monkeypatch, role, connected, enabled
):
    h = dashboard
    monkeypatch.setattr(h.builder.trackers.trakt, "is_authenticated", lambda: connected)
    monkeypatch.setattr(h.builder.trackers.trakt, "get_token_info", lambda: {"healthy": True, "days_remaining": 84})
    monkeypatch.setattr(h.builder.settings_mgr, "is_tracker_enabled", lambda tracker: enabled)
    view = await h.builder.gather(scope(role))
    badge = view.replacements["{{STATUS_BADGE}}"]
    assert ("openUnlockModal()" in badge) is (role == "public")
    if role == "admin":
        assert ("openSettingsModal(" in badge) is connected
        assert ('href="/auth"' in badge) is (not connected)
    assert ("Paused" in badge or "⏸️" in badge) is (connected and not enabled)
    assert view.replacements["{{TOKEN_HEALTH_CLASS}}"] == ("healthy" if connected else "unlinked")
    assert view.replacements["{{SCROBBLE_CHECKED_TRAKT_JS}}"] == ("true" if connected and enabled else "false")


@pytest.mark.asyncio
async def test_member_activity_analytics_playback_and_admin_cards_remain_scoped(dashboard):
    h = dashboard
    view = await h.builder.gather(scope("member"))
    assert "casey film" in view.activity.rows and "jordan film" not in view.activity.rows
    assert view.pending_queue == 0
    assert not any(
        [
            view.cards.household,
            view.cards.reconciliation,
            view.cards.backup,
            view.cards.ecosystem,
            view.cards.acquisition,
        ]
    )
    assert "My trackers" in view.cards.trackers
    assert h.builder.analytics_mgr.get_summary.call_args.kwargs["profile_username"] == "casey"
    assert h.builder.playback_mgr.get_active_sessions.call_args.kwargs["profile_username"] == "casey"
    assert h.builder.playback_mgr.get_recently_finished.call_args.kwargs["profile_username"] == "casey"
    h.builder.get_cached_trakt_profile.assert_not_awaited()


@pytest.mark.asyncio
async def test_demo_uses_synthetic_data_and_ignores_member_identity(dashboard):
    h = dashboard
    view = await h.builder.gather(scope("demo", principal=DashboardPrincipal("casey", "member", "local_account")))
    assert view.is_demo and view.is_admin and view.member_profile is None
    assert "demo_viewer" in view.replacements["{{ACCOUNT_DISPLAY}}"]
    assert "dashboard-test-secret" not in view.cards.webhooks
    assert "private.invalid" not in view.cards.webhooks
    h.builder.get_cached_trakt_profile.assert_not_awaited()
    h.builder.multi_tracker.get_status.assert_not_awaited()
    assert h.builder.arr_bridge.get_ecosystem_status.call_args.kwargs["demo"] is True


@pytest.mark.parametrize("future", [False, True])
@pytest.mark.asyncio
async def test_queue_presentation_retains_future_schema_bypass(dashboard, monkeypatch, future):
    h = dashboard
    monkeypatch.setattr(h.builder.queue_mgr, "_future_schema_version", 999 if future else None)
    pending = Mock(return_value=7)
    monkeypatch.setattr(h.builder.queue_mgr, "get_pending_count", pending)
    view = await h.builder.gather(scope("admin"))
    assert view.pending_queue == (0 if future else 7)
    assert view.replacements["{{QUEUE_CLASS}}"] == ("clear" if future else "pending")
    assert bool(view.replacements["{{RETRY_QUEUE_BTN}}"]) is (not future)
    if future:
        pending.assert_not_called()


@pytest.mark.parametrize("external,https", [("", False), ("", True), ("https://override.invalid", True)])
@pytest.mark.asyncio
async def test_admin_webhook_urls_require_configured_external_address(dashboard, external, https):
    h = dashboard
    h.builder.config.EXTERNAL_URL = external
    view = await h.builder.gather(scope("admin", is_https=https))
    if external:
        assert external + "/webhook?token=dashboard-test-secret" in view.cards.webhooks
    else:
        assert "Settings Hub → General" in view.cards.webhooks
        assert "testserver" not in view.cards.webhooks


@pytest.mark.asyncio
async def test_dashboard_webhook_secret_is_encoded_as_query_data(dashboard):
    dashboard.builder.config.EXTERNAL_URL = "https://watch.example.test/plex"
    dashboard.builder.config.WEBHOOK_SECRET = "secret&value#fragment+space"

    view = await dashboard.builder.gather(scope("admin"))

    assert "https://watch.example.test/plex/webhook?token=secret%26value%23fragment%2Bspace" in view.cards.webhooks


@pytest.mark.asyncio
async def test_only_admin_gather_checks_live_acquisition_services(dashboard):
    h = dashboard
    original = RuntimeError("status unavailable")
    h.builder.arr_bridge.get_ecosystem_status.side_effect = original
    await h.builder.gather(scope())
    h.builder.arr_bridge.get_ecosystem_status.assert_not_awaited()
    h.builder.arr_bridge.get_status.assert_not_awaited()
    with pytest.raises(RuntimeError) as caught:
        await h.builder.gather(scope("admin"))
    assert caught.value is original


def app_for(h):
    app = FastAPI()

    @app.get("/")
    async def dashboard(request: Request, response: Response):
        return await h.handlers.render_dashboard_response(request, response, request.query_params.get("demo") == "true")

    return app


@pytest.mark.parametrize("https", [False, True])
@pytest.mark.asyncio
async def test_query_login_cookie_is_preserved_on_returned_response(dashboard, https):
    h = dashboard
    h.handlers.is_admin_request.return_value = True
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_for(h)), base_url="https://testserver" if https else "http://testserver"
    ) as client:
        response = await client.get("/?token=dashboard-test-secret")
    assert response.cookies["admin_token"] == "dashboard-test-secret"
    cookie = next(value for value in response.headers.get_list("set-cookie") if value.startswith("admin_token="))
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Max-Age=2592000" in cookie
    assert ("Secure" in cookie) is https
    assert response.headers["cache-control"] == "no-cache, no-store, must-revalidate, max-age=0"


@pytest.mark.parametrize("path", ["/?token=wrong", "/?demo=true&token=dashboard-test-secret", "/"])
@pytest.mark.asyncio
async def test_non_login_responses_do_not_create_admin_cookie(dashboard, path):
    h = dashboard
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(h)), base_url="http://testserver") as client:
        response = await client.get(path)
    assert "admin_token" not in response.cookies
    if "demo=true" in path:
        h.handlers.get_dashboard_principal.assert_not_called()
        h.handlers.is_admin_request.assert_not_called()


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.asyncio
async def test_admin_csrf_cookie_policy_and_existing_cookie_preserved(dashboard, existing):
    h = dashboard
    h.handlers.is_admin_request.return_value = True
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(h)), base_url="http://testserver") as client:
        if existing:
            client.cookies.set("csrf_token", "existing-fixture")
        response = await client.get("/")
    if existing:
        assert "csrf_token" not in response.cookies
    else:
        assert len(response.cookies["csrf_token"]) == 32
        cookie = next(value for value in response.headers.get_list("set-cookie") if value.startswith("csrf_token="))
        assert "SameSite=strict" in cookie and "HttpOnly" not in cookie


@pytest.mark.asyncio
async def test_untrusted_forwarded_https_does_not_secure_login_cookies(dashboard):
    h = dashboard
    h.handlers.is_admin_request.return_value = True
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(h)), base_url="http://testserver") as client:
        response = await client.get("/?token=dashboard-test-secret", headers={"x-forwarded-proto": "https"})
    cookies = response.headers.get_list("set-cookie")
    assert len(cookies) == 2 and all("Secure" not in cookie for cookie in cookies)


@pytest.mark.asyncio
async def test_open_mode_creates_no_authentication_cookies(dashboard):
    h = dashboard
    h.builder.config.WEBHOOK_SECRET = ""
    h.handlers.is_admin_request.return_value = False
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(h)), base_url="http://testserver") as client:
        response = await client.get("/?token=anything")
    assert response.status_code == 200 and not response.headers.get_list("set-cookie")


@pytest.mark.asyncio
async def test_production_query_login_persists_access_and_enforces_csrf(runtime, monkeypatch):
    runtime.config.WEBHOOK_SECRET = "dashboard-test-secret"
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="https://testserver"
    ) as client:
        login = await client.get("/?token=dashboard-test-secret")
        assert login.status_code == 200 and "lockAdmin()" in login.text
        assert client.cookies["admin_token"] == "dashboard-test-secret"
        followup = await client.get("/")
        assert followup.status_code == 200 and "lockAdmin()" in followup.text
        denied = await client.post("/api/queue/clear")
        assert denied.status_code == 401
        accepted = await client.post("/api/queue/clear", headers={"x-csrf-token": client.cookies["csrf_token"]})
        assert accepted.status_code == 200


def test_runtime_binds_current_tracker_references(runtime, monkeypatch):
    replacement = Mock()
    monkeypatch.setattr(runtime, "trakt", replacement)
    assert runtime._dashboard_handlers().builder.trackers.trakt is replacement

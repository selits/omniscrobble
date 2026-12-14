"""HTTP regression coverage for the public, member, and admin disclosure boundaries."""

from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app.plex_parser import ParsedMedia


@pytest.mark.asyncio
async def test_public_and_member_responses_project_the_same_private_fixtures(monkeypatch, runtime):
    private_profile = "fixture_partner"
    private_host = "private-service.example.test"
    private_file = "fixture_partner_tokens.json"
    dashboard_member = "member_fixture"
    admin_headers = {"x-webhook-secret": "fixture-admin-key"}
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", admin_headers["x-webhook-secret"])
    monkeypatch.setattr(runtime.Config, "CO_WATCH_USER", private_profile)
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", [private_profile])
    runtime.dashboard_auth_mgr.create_account(dashboard_member, "fixture-password")

    tracker = {
        "configured": True,
        "authenticated": True,
        "user": private_profile,
        "message": f"Connected at {private_host}",
        "nested": {"tokens_file": private_file},
    }
    monkeypatch.setattr(
        runtime.multi_tracker,
        "get_status",
        AsyncMock(
            return_value={
                "trackers": {"simkl": tracker},
                "simkl": tracker,
                "active_trackers": ["simkl"],
                "categories": {"universal": ["simkl"]},
            }
        ),
    )
    monkeypatch.setattr(runtime.tmdb, "check_connection", AsyncMock(return_value=dict(tracker)))
    monkeypatch.setattr(runtime.letterboxd, "check_connection", AsyncMock(return_value=dict(tracker)))
    monkeypatch.setattr(
        runtime.arr_bridge,
        "get_ecosystem_status",
        AsyncMock(
            return_value={
                "servers": [
                    {
                        "id": "plex",
                        "name": private_host,
                        "details": private_file,
                        "status": "connected",
                        "badge": "Online",
                        "enabled": True,
                        "version": "fixture-version",
                    }
                ],
                "healthy_count": 1,
                "total_count": 1,
            }
        ),
    )
    monkeypatch.setattr(
        runtime.arr_bridge,
        "get_status",
        AsyncMock(
            return_value={
                "configured": True,
                "sonarr_connected": True,
                "last_result": {"title": private_host},
            }
        ),
    )
    monkeypatch.setattr(
        runtime.user_mgr,
        "list_configured_users",
        Mock(
            return_value=[
                {
                    "username": private_profile,
                    "authenticated": True,
                    "tokens_file": private_file,
                }
            ]
        ),
    )
    monkeypatch.setattr(
        runtime.household_mgr,
        "get_rules",
        Mock(
            return_value=[
                {
                    "id": "fixture-rule",
                    "name": private_host,
                    "enabled": True,
                    "targets": [private_profile],
                    "shows": ["Fixture private show"],
                    "devices": [private_file],
                }
            ]
        ),
    )

    event = runtime.log_event(
        ParsedMedia(
            event="media.scrobble",
            media_type="movie",
            title="Fixture film",
            username=dashboard_member,
            server_type="plex",
            progress=100,
        ),
        "mark_watched",
        {"status": "ok"},
        decision_trace=[{"gate": "threshold", "status": "pass", "detail": private_host}],
    )
    assert event
    runtime.recent_events[0].update(
        cowatch_status={"synced": True, "target": private_profile, "reason": private_host},
        tracker_delivery={"simkl": "success", "household": "failed"},
        tracker_delivery_details={"simkl": {"reason": private_file}},
        rule_evaluation={"decision": "route", "matched_rule": {"name": private_host}, "reason": private_file},
    )

    transport = httpx.ASGITransport(app=runtime.app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as public,
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as member,
        httpx.AsyncClient(transport=transport, base_url="http://testserver", headers=admin_headers) as admin,
    ):
        login = await member.post(
            "/api/account/login",
            json={
                "username": dashboard_member,
                "password": "fixture-password",
            },
        )
        assert login.status_code == 200
        # A legacy admin cookie must not elevate the signed-in member.
        member.cookies.set("admin_token", admin_headers["x-webhook-secret"])
        for path, private_value in (
            ("/api/cowatch", private_file),
            ("/api/household/rules", private_profile),
            ("/api/events", private_profile),
            ("/api/trackers/status", private_file),
            ("/api/tmdb/status", private_host),
            ("/api/letterboxd/status", private_host),
            ("/api/arr/status", private_host),
            ("/api/ecosystem", private_host),
            ("/", private_host),
        ):
            for client in (public, member):
                response = await client.get(path)
                assert response.status_code == 200, path
                assert all(value not in response.text for value in (private_profile, private_host, private_file)), path
            response = await admin.get(path)
            assert response.status_code == 200, path
            assert private_value in response.text, path

        for client in (public, member, admin):
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "healthy"}
        assert (await public.get("/api/health/details")).status_code == 401
        assert (await member.get("/api/health/details")).status_code == 401
        assert (await admin.get("/api/health/details")).json()["allowed_users"] == [private_profile]

        member_event = (await member.get("/api/events")).json()["events"][0]
        assert member_event["user"] == dashboard_member
        assert member_event["tracker_delivery"] == {"simkl": "success"}
        assert member_event["rule_evaluation"] == {"decision": "route"}
        assert member_event["decision_trace"] == [
            {"gate": "threshold", "status": "pass"},
            {"gate": "delivery", "status": "pass", "detail": "simkl: ok"},
        ]
        admin_events = (await admin.get("/api/events")).json()["events"]
        assert admin_events[0]["tracker_delivery_details"]["simkl"]["reason"] == private_file


@pytest.mark.asyncio
async def test_demo_replay_does_not_read_live_filters_or_echo_raw_payload(monkeypatch, runtime):
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-admin-key")
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", ["private-allowed-user"])
    excluded_libraries = Mock(side_effect=AssertionError("Demo read live library settings"))
    dispatch = AsyncMock(side_effect=AssertionError("Demo dispatched a live event"))
    monkeypatch.setattr(runtime, "get_effective_excluded_libraries", excluded_libraries)
    monkeypatch.setattr(runtime, "process_media_event", dispatch)
    body = {"source": "plex", "payload": {"Account": {"title": "private-input-user"}}}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        response = await client.post("/api/debug/replay?demo=true", json=body)
        assert response.json()["status"] == "simulated"
        assert response.json()["parsed"]["user"] == "demo_viewer"
        assert "private-input-user" not in response.text
        denied = await client.post(
            "/api/debug/replay?demo=true",
            json={**body, "dispatch": True},
            headers={"x-webhook-secret": "fixture-admin-key"},
        )
        assert denied.status_code == 403
    excluded_libraries.assert_not_called()
    dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_backup_passphrase_in_url_is_rejected_without_echo(monkeypatch, runtime):
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-admin-key")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        response = await client.get(
            "/api/backup",
            params={"passphrase": "fictional-archive-secret"},
            headers={"x-webhook-secret": "fixture-admin-key"},
        )
    assert response.status_code == 400
    assert "X-Backup-Passphrase" in response.json()["detail"]
    assert "fictional-archive-secret" not in response.text


@pytest.mark.asyncio
async def test_public_sync_progress_and_status_keep_provider_messages_private(monkeypatch, runtime):
    secret = "fixture-admin-key"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    private_message = "Connection failed at provider.private.example.test"
    runtime.cross_tracker_sync._sync_progress.update(status="error", total=3, message=private_message)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        for endpoint, wrapper in (("/api/cross-sync/progress", None), ("/api/cross-sync/status", "sync_progress")):
            public = (await client.get(endpoint)).json()
            admin = (await client.get(endpoint, headers={"x-webhook-secret": secret})).json()
            demo = (await client.get(endpoint, params={"demo": "true"})).json()
            if wrapper:
                public, admin, demo = public[wrapper], admin[wrapper], demo[wrapper]
            assert public["status"] == "error"
            assert public["total"] == 3
            assert "message" not in public
            assert admin["message"] == private_message
            assert demo["status"] == "idle"


@pytest.mark.asyncio
async def test_public_acquisition_routes_serve_cached_projections_without_live_checks(monkeypatch, runtime):
    secret = "fixture-admin-key"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    bridge = runtime.arr_bridge
    private_host = "provider.private.example.test"
    bridge._public_arr_snapshot = (bridge._clock(), {"sonarr_connected": True})
    bridge._public_ecosystem_snapshot = (
        bridge._clock(),
        {"servers": [{"id": "plex", "status": "connected", "name": private_host}]},
    )
    get_status = AsyncMock(return_value={"version": private_host})
    get_ecosystem = AsyncMock(return_value={"servers": [{"name": private_host}]})
    monkeypatch.setattr(bridge, "get_status", get_status)
    monkeypatch.setattr(bridge, "get_ecosystem_status", get_ecosystem)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        assert (await client.get("/api/arr/status")).json()["sonarr_connected"] is True
        assert (await client.get("/api/ecosystem")).json()["servers"][0]["name"] == "Plex"
        get_status.assert_not_awaited()
        get_ecosystem.assert_not_awaited()
        for endpoint in ("/api/arr/status", "/api/ecosystem"):
            response = await client.get(endpoint, headers={"x-webhook-secret": secret})
            assert private_host in response.text
        get_status.assert_awaited_once_with(demo=False)
        get_ecosystem.assert_awaited_once()


@pytest.mark.asyncio
async def test_public_dashboard_and_status_routes_skip_live_connection_checks(monkeypatch, runtime):
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-admin-key")
    live_checks = (
        (runtime.reverse_sync_mgr, "get_status"),
        (runtime.multi_tracker, "get_status"),
        (runtime.tmdb, "check_connection"),
        (runtime.letterboxd, "check_connection"),
    )
    mocks = []
    for owner, method in live_checks:
        check = AsyncMock(side_effect=AssertionError("Public reads must not probe providers"))
        monkeypatch.setattr(owner, method, check)
        mocks.append(check)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        for path in ("/", "/api/sync/status", "/api/trackers/status", "/api/tmdb/status", "/api/letterboxd/status"):
            assert (await client.get(path)).status_code == 200
        status = (await client.get("/api/sync/status")).json()
        assert status["status_checked"] is False
        assert status["active_server_connected"] is None
    for check in mocks:
        check.assert_not_awaited()


def test_public_acquisition_snapshots_expire_and_clear_on_reconfiguration(monkeypatch, runtime):
    bridge = runtime.arr_bridge
    now = 1000
    monkeypatch.setattr(bridge, "_clock", lambda: now)
    bridge._public_arr_snapshot = (now, {"sonarr_connected": True})
    bridge._public_ecosystem_snapshot = (now, {"servers": [{"id": "plex", "status": "connected"}]})
    assert bridge.get_public_arr_status()["status_checked"] is True
    assert bridge.get_public_ecosystem_status()["status_checked"] is True

    now += 300
    assert bridge.get_public_arr_status()["status_checked"] is False
    assert bridge.get_public_arr_status()["sonarr_connected"] is None
    assert bridge.get_public_ecosystem_status()["status_checked"] is False

    bridge._public_arr_snapshot = (now, {"sonarr_connected": True})
    bridge._public_ecosystem_snapshot = (now, {"servers": [{"id": "plex", "status": "connected"}]})
    bridge.update_config(sonarr_url="")
    assert bridge.get_public_arr_status()["status_checked"] is False
    assert bridge.get_public_ecosystem_status()["status_checked"] is False

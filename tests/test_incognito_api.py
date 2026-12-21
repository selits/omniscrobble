"""Admin-authorized Incognito pause API contracts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from anyio import from_thread

from app.plex_parser import ParsedMedia
from app.services.incognito_manager import IncognitoManager, IncognitoSessionDecision, PlaybackSessionIdentity
from app.services.incognito_store import IncognitoStore
from app.services.operation_conversion import saved_observation_context, source_facts_from_media
from tests.helpers import make_async_test_client

if TYPE_CHECKING:
    from app.runtime import ProductionRuntime


@pytest.mark.asyncio
@pytest.mark.parametrize(("server", "scheme"), [("jellyfin", "MediaBrowser"), ("emby", "Emby")])
async def test_media_link_verifies_server_login_before_saving_identity(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch, server: str, scheme: str
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-media-link-secret")
    auth = runtime.dashboard_auth_mgr
    auth.create_account("link-member", "synthetic-password")
    session = auth.authenticate("link-member", "synthetic-password")
    assert session is not None
    monkeypatch.setattr(
        runtime.settings_mgr,
        "get_reconciliation_settings",
        lambda **kwargs: {f"{server}_url": "https://media.example.test/prefix"},
    )
    login_attempts: list[httpx.Request] = []
    logouts = []

    def verify(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "media.example.test"
        if request.url.path == "/prefix/Sessions/Logout":
            assert request.method == "POST"
            login_header = login_attempts[-1].headers["authorization"]
            if server == "jellyfin":
                assert request.headers["authorization"] == f'{login_header}, Token="fixture-media-login-token"'
                assert "x-emby-token" not in request.headers
            else:
                assert request.headers["authorization"] == login_header
                assert request.headers["x-emby-token"] == "fixture-media-login-token"
            logouts.append(request)
            return httpx.Response(503 if len(login_attempts) == 3 else 204)
        assert request.url.path == "/prefix/Users/AuthenticateByName"
        assert request.headers["authorization"].startswith(f'{scheme} Client="Omniscrobble",')
        assert 'DeviceId="omniscrobble-binding-' in request.headers["authorization"]
        assert "x-emby-token" not in request.headers
        assert json.loads(request.content) == {"Username": "upstream-viewer", "Pw": "fixture-media-password"}
        login_attempts.append(request)
        identity = {"User": {"Id": "fixture-user"}, "ServerId": "fixture-server"}
        if len(login_attempts) == 1:
            return httpx.Response(200, json=identity)
        if len(login_attempts) == 2:
            return httpx.Response(200, json={"AccessToken": "fixture-media-login-token"})
        return httpx.Response(200, json={**identity, "AccessToken": "fixture-media-login-token"})

    monkeypatch.setattr(runtime.dashboard_account_handlers, "transport_factory", lambda: httpx.MockTransport(verify))
    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("dashboard_session", session.session_token)
        client.cookies.set("csrf_token", session.csrf_token)
        path = "/api/account/media-bindings"
        body = {"server": server, "username": "upstream-viewer", "password": "fixture-media-password"}
        assert (await client.post(path, json=body)).status_code == 403
        assert not login_attempts
        headers = {"x-csrf-token": session.csrf_token}
        assert (await client.post(path, json=body, headers=headers)).status_code == 502
        assert not logouts
        assert (await client.post(path, json=body, headers=headers)).status_code == 502
        assert len(logouts) == 1
        cleanup_failed = await client.post(path, json=body, headers=headers)
        assert cleanup_failed.status_code == 502
        assert "temporary linking session" in cleanup_failed.json()["detail"]
        assert not auth.get_media_bindings("link-member")
        linked = await client.post(path, json=body, headers=headers)

    assert linked.status_code == 200
    assert len(logouts) == 3
    assert len({item.headers["authorization"] for item in login_attempts}) == 4
    assert set(linked.json()["binding"]) == {"server", "verified_at"}
    assert auth.resolve_media_owner(server, "fixture-server", "fixture-user") == "link-member"
    persisted = auth.accounts_file.read_text()
    assert "fixture-media-password" not in persisted
    assert "fixture-media-login-token" not in persisted


@pytest.mark.asyncio
async def test_media_link_shares_attempt_limit_across_servers(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-media-link-secret")
    auth = runtime.dashboard_auth_mgr
    auth.create_account("link-member", "synthetic-password")
    session = auth.authenticate("link-member", "synthetic-password")
    assert session is not None
    monkeypatch.setattr(
        runtime.settings_mgr,
        "get_reconciliation_settings",
        lambda **kwargs: {"jellyfin_url": "https://media.example.test", "emby_url": "https://other.example.test"},
    )
    handlers = runtime.dashboard_account_handlers
    now = 1000
    monkeypatch.setattr(handlers, "_clock", lambda: now)
    upstream_calls = []

    def reject(request: httpx.Request) -> httpx.Response:
        upstream_calls.append(request)
        return httpx.Response(401)

    monkeypatch.setattr(handlers, "transport_factory", lambda: httpx.MockTransport(reject))
    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("dashboard_session", session.session_token)
        client.cookies.set("csrf_token", session.csrf_token)
        headers = {"x-csrf-token": session.csrf_token}
        path = "/api/account/media-bindings"
        credentials = {"username": "viewer", "password": "incorrect"}
        for _ in range(10):
            assert (
                await client.post(path, json={**credentials, "server": "jellyfin"}, headers=headers)
            ).status_code == 401
        body = {**credentials, "server": "emby"}
        limited = await client.post(path, json=body, headers=headers)
        assert limited.status_code == 429
        assert limited.headers["retry-after"] == "60"
        assert len(upstream_calls) == 10
        now += 60
        assert (await client.post(path, json=body, headers=headers)).status_code == 401
        assert len(upstream_calls) == 11


@pytest.mark.asyncio
async def test_plex_link_requires_pin_authorization_and_access_to_configured_server(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-plex-link-secret")
    auth = runtime.dashboard_auth_mgr
    auth.create_account("plex-member", "synthetic-password")
    session = auth.authenticate("plex-member", "synthetic-password")
    assert session is not None
    monkeypatch.setattr(
        runtime.settings_mgr,
        "get_reconciliation_settings",
        lambda **kwargs: {"plex_url": "https://media.example.test", "plex_token": "fixture-server-token"},
    )
    authorized = False
    granted_server = "other-server"
    pin_status = 200
    poll_count = 0
    now = 1000
    monkeypatch.setattr(runtime.dashboard_account_handlers, "_clock", lambda: now)

    def verify(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        endpoint = (request.method, request.url.host, request.url.path)
        if endpoint == ("GET", "media.example.test", "/identity"):
            assert request.headers["x-plex-token"] == "fixture-server-token"
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "fixture-server"}})
        if endpoint == ("POST", "plex.tv", "/api/v2/pins"):
            assert request.url.params["strong"] == "true"
            assert "x-plex-token" not in request.headers
            return httpx.Response(201, json={"id": 123, "code": "fixture-pin", "expiresIn": 30})
        if endpoint == ("GET", "plex.tv", "/api/v2/pins/123"):
            poll_count += 1
            assert request.url.params["code"] == "fixture-pin"
            assert "x-plex-token" not in request.headers
            return httpx.Response(pin_status, json={"authToken": "fixture-member-token" if authorized else None})
        assert request.headers["x-plex-token"] == "fixture-member-token"
        if endpoint == ("GET", "plex.tv", "/api/v2/user"):
            return httpx.Response(200, json={"id": 456})
        assert endpoint == ("GET", "clients.plex.tv", "/api/v2/resources")
        return httpx.Response(200, json=[{"clientIdentifier": granted_server}])

    monkeypatch.setattr(runtime.dashboard_account_handlers, "transport_factory", lambda: httpx.MockTransport(verify))
    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("dashboard_session", session.session_token)
        client.cookies.set("csrf_token", session.csrf_token)
        headers = {"x-csrf-token": session.csrf_token}
        path = "/api/account/media-bindings/plex"
        assert (await client.post(f"{path}/pin")).status_code == 403
        started = await client.post(f"{path}/pin", headers=headers)
        assert started.status_code == 200
        url = urlsplit(started.json()["authorization_url"])
        assert (url.scheme, url.hostname, url.path) == ("https", "app.plex.tv", "/auth")
        assert parse_qs(url.fragment.removeprefix("?"))["code"] == ["fixture-pin"]
        pin_status = 503
        assert (await client.post(f"{path}/complete", headers=headers)).status_code == 502
        pin_status = 200
        assert (await client.post(f"{path}/complete", headers=headers)).json() == {"status": "pending"}
        pin_status = 404
        assert (await client.post(f"{path}/complete", headers=headers)).status_code == 410
        assert (await client.post(f"{path}/complete", headers=headers)).status_code == 400
        pin_status = 200
        assert (await client.post(f"{path}/pin", headers=headers)).status_code == 200
        now += 30
        assert (await client.post(f"{path}/complete", headers=headers)).status_code == 410
        assert poll_count == 3
        assert (await client.post(f"{path}/pin", headers=headers)).status_code == 200

        authorized = True
        assert (await client.post(f"{path}/complete", headers=headers)).status_code == 403
        assert auth.get_media_bindings("plex-member") == []

        granted_server = "fixture-server"
        linked = await client.post(f"{path}/complete", headers=headers)
        assert linked.status_code == 200
        assert linked.json()["status"] == "bound"
        assert set(linked.json()["binding"]) == {"server", "verified_at"}

    assert auth.resolve_media_owner("plex", "fixture-server", "456") == "plex-member"
    persisted = auth.accounts_file.read_text()
    assert "fixture-member-token" not in persisted
    assert "fixture-pin" not in persisted


@pytest.mark.asyncio
async def test_incognito_pause_api_requires_admin_and_csrf_protected_session(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "incognito-api-admin-secret"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    manager = runtime.dashboard_auth_mgr
    manager.create_account("incognito-member", "synthetic-password", role="member")
    member_session = manager.authenticate("incognito-member", "synthetic-password")
    assert member_session is not None

    async with make_async_test_client(runtime.app) as client:
        denied = await client.post("/api/incognito/enable", json={"duration_minutes": 60})
        client.cookies.set("dashboard_session", member_session.session_token)
        client.cookies.set("csrf_token", member_session.csrf_token)
        member_denied = await client.post(
            "/api/incognito/enable",
            json={"duration_minutes": 60},
            headers={"x-csrf-token": member_session.csrf_token},
        )
        assert denied.status_code == 401
        assert member_denied.status_code == 401

        client.cookies.clear()
        headers = {"x-webhook-secret": secret}
        inactive = await client.get("/api/incognito/status", headers=headers)
        enabled = await client.post("/api/incognito/enable", json={"duration_minutes": 30}, headers=headers)
        active = await client.get("/api/incognito/status", headers=headers)
        custom = await client.post("/api/incognito/enable", json={"duration_minutes": 45}, headers=headers)
        assert custom.status_code == 200
        invalid = await client.post("/api/incognito/enable", json={"duration_minutes": 4}, headers=headers)
        forged_scope = await client.post(
            "/api/incognito/enable", json={"duration_minutes": 60, "scope": "personal"}, headers=headers
        )
        resumed = await client.post("/api/incognito/disable", headers=headers)
        inactive_after = await client.get("/api/incognito/status", headers=headers)

    assert inactive.status_code == 200 and inactive.json()["active"] is False
    assert inactive.json()["protection_coverage"] == "complete"
    assert inactive.json()["viewing_held"] is False
    assert enabled.status_code == 200
    assert enabled.json()["scope"] == "global" and enabled.json()["expires_at"] is not None
    assert active.json()["active"] is True
    assert active.json()["viewing_held"] is True
    assert invalid.status_code == 422
    assert forged_scope.status_code == 422
    assert resumed.status_code == 200 and resumed.json()["resumed"] is True
    assert inactive_after.status_code == 200 and inactive_after.json()["active"] is False

    audit_entries = json.loads(manager.audit_file.read_text(encoding="utf-8"))
    assert any(item["action"] == "incognito_global_pause_enabled" for item in audit_entries)
    assert any(item["action"] == "incognito_global_pause_resumed" for item in audit_entries)


@pytest.mark.asyncio
async def test_personal_incognito_pause_is_bound_to_local_account_and_verified_profile(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-personal-incognito-secret")
    auth = runtime.dashboard_auth_mgr
    for username, media_user in (("personal-one", "upstream-one"), ("personal-two", "upstream-two")):
        auth.create_account(username, "synthetic-password")
        auth.bind_media_account(username, "jellyfin", "server-fixture", media_user)
    auth.create_account("personal-unbound", "synthetic-password")
    first = auth.authenticate("personal-one", "synthetic-password")
    second = auth.authenticate("personal-two", "synthetic-password")
    unbound = auth.authenticate("personal-unbound", "synthetic-password")
    assert first and second and unbound

    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("dashboard_session", first.session_token)
        client.cookies.set("csrf_token", first.csrf_token)
        personal_pause = await client.post(
            "/api/incognito/personal/enable",
            json={"duration_minutes": 60},
            headers={"x-csrf-token": first.csrf_token},
        )
        own_status = await client.get("/api/incognito/personal/status")
        global_denied = await client.post(
            "/api/incognito/enable", json={"duration_minutes": 60}, headers={"x-csrf-token": first.csrf_token}
        )

        client.cookies.set("dashboard_session", second.session_token)
        client.cookies.set("csrf_token", second.csrf_token)
        other_status = await client.get("/api/incognito/personal/status")
        client.cookies.set("dashboard_session", unbound.session_token)
        client.cookies.set("csrf_token", unbound.csrf_token)
        unbound_status = await client.get("/api/incognito/personal/status")
        unbound_enable = await client.post(
            "/api/incognito/personal/enable",
            json={"duration_minutes": 60},
            headers={"x-csrf-token": unbound.csrf_token},
        )
        client.cookies.set("dashboard_session", first.session_token)
        client.cookies.set("csrf_token", first.csrf_token)
        first_headers = {"x-csrf-token": first.csrf_token}
        unlinked = await client.delete("/api/account/media-bindings/jellyfin", headers=first_headers)
        after_unlink = await client.get("/api/incognito/personal/status")
        resumed = await client.post("/api/incognito/personal/disable", headers=first_headers)

    assert personal_pause.status_code == 200
    assert personal_pause.json()["scope"] == "personal"
    assert own_status.json()["active"] is True
    assert own_status.json()["global_active"] is False
    assert global_denied.status_code == 401
    assert other_status.status_code == 200
    assert other_status.json()["active"] is False
    assert other_status.json()["binding_required"] is False
    assert unbound_status.json()["binding_required"] is True
    assert unbound_enable.status_code == 409
    assert unlinked.status_code == 200
    assert after_unlink.json()["active"] is True
    assert after_unlink.json()["binding_required"] is True
    assert resumed.status_code == 200
    assert resumed.json()["resumed"] is True
    audit = json.loads(auth.audit_file.read_text(encoding="utf-8"))
    personal_audit = [entry for entry in audit if entry["action"] == "incognito_personal_pause_enabled"]
    assert len(personal_audit) == 1
    assert personal_audit[0]["actor"] == "personal-one"
    assert "upstream-one" not in json.dumps(audit)


@pytest.mark.asyncio
async def test_resume_reports_incomplete_protection_without_clearing_hold(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "incognito-recovery-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    manager = runtime.incognito_mgr
    manager.activate_pause("global")
    manager.mark_restore_incomplete()
    headers = {"x-webhook-secret": secret}

    async with make_async_test_client(runtime.app) as client:
        before = await client.get("/api/incognito/status", headers=headers)
        resumed = await client.post("/api/incognito/disable", headers=headers)
        after = await client.get("/api/incognito/status", headers=headers)
        recovery = await client.get("/api/health/recovery", headers=headers)

    assert before.json()["active"] is True
    assert resumed.json() == {
        "status": "held",
        "scope": "global",
        "resumed": True,
        "protection_coverage": "incomplete",
        "viewing_held": True,
    }
    assert after.json()["active"] is False
    assert after.json()["protection_coverage"] == "incomplete"
    assert after.json()["viewing_held"] is True
    check = next(row for row in recovery.json()["checks"] if row["id"] == "incognito")
    assert (check["status"], check["protection_coverage"], check["viewing_held"]) == (
        "action_required",
        "incomplete",
        True,
    )
    assert not manager.coverage_complete


@pytest.mark.asyncio
async def test_missing_incognito_store_fails_closed_without_recreating_it(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = "incognito-unavailable-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    auth = runtime.dashboard_auth_mgr
    auth.create_account("held-member", "synthetic-password")
    auth.bind_media_account("held-member", "jellyfin", "fixture-server", "fixture-user")
    member = auth.authenticate("held-member", "synthetic-password")
    assert member is not None
    manager = runtime.incognito_mgr
    manager.activate_pause("global")
    path = manager.store.db_path
    path.rename(tmp_path / "retained-protection.db")
    headers = {"x-webhook-secret": secret}

    async with make_async_test_client(runtime.app) as client:
        anonymous = await client.get("/api/incognito/status")
        status = await client.get("/api/incognito/status", headers=headers)
        recovery = await client.get("/api/health/recovery", headers=headers)
        sessions = await client.get("/api/incognito/sessions", headers=headers)
        resume = await client.post("/api/incognito/disable", headers=headers)
        enable = await client.post("/api/incognito/enable", headers=headers, json={"duration_minutes": 30})
        backup = await client.get("/api/backup", headers=headers)
        client.cookies.set("dashboard_session", member.session_token)
        client.cookies.set("csrf_token", member.csrf_token)
        personal = await client.get("/api/incognito/personal/status")
        personal_resume = await client.post(
            "/api/incognito/personal/disable", headers={"x-csrf-token": member.csrf_token}
        )

    assert anonymous.status_code == 401
    assert status.status_code == 200
    assert status.json()["active"] is None
    assert status.json()["protection_coverage"] == "unavailable"
    assert status.json()["viewing_held"] is True
    assert personal.status_code == 200
    assert personal.json() == {
        "scope": "personal",
        "active": None,
        "global_active": None,
        "protection_coverage": "unavailable",
        "viewing_held": True,
        "binding_required": False,
        "started_at": None,
        "expires_at": None,
        "indefinite": False,
        "active_source": None,
        "active_schedule_name": None,
        "active_rule_count": 0,
    }
    assert personal_resume.status_code == 503
    check = next(row for row in recovery.json()["checks"] if row["id"] == "incognito")
    assert check["status"] == "action_required"
    assert check["protection_coverage"] == "unavailable"
    assert all(response.status_code == 503 for response in (sessions, resume, enable, backup))
    for response in (status, recovery, sessions, resume, enable, backup):
        assert str(path) not in response.text
    assert not path.exists()


@pytest.mark.asyncio
async def test_playback_api_hides_retained_finished_item_when_incognito_store_goes_missing(
    runtime: ProductionRuntime, tmp_path: Path
) -> None:
    media = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Hidden when protection is unavailable",
        server_type="jellyfin",
        rating_key="item-42",
        raw_payload={"ServerId": "instance", "UserId": "upstream-user", "PlaySessionId": "session"},
    )
    runtime.playback_mgr.update_playback(media)
    runtime.playback_mgr.stop_playback(media.model_copy(update={"event": "media.stop"}))
    assert runtime.playback_mgr.get_recently_finished() is not None

    path = runtime.incognito_mgr.store.db_path
    path.rename(tmp_path / "retained-protection.db")
    async with make_async_test_client(runtime.app) as client:
        response = await client.get("/api/playback")

    assert response.status_code == 200
    assert response.json()["recently_finished"] is None
    assert not path.exists()


@pytest.mark.asyncio
async def test_incognito_api_supports_indefinite_global_pause(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "incognito-indefinite-secret"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    async with make_async_test_client(runtime.app) as client:
        response = await client.post(
            "/api/incognito/enable",
            json={"duration_minutes": None},
            headers={"x-webhook-secret": secret},
        )

    assert response.status_code == 200
    assert response.json()["indefinite"] is True
    assert response.json()["expires_at"] is None


@pytest.mark.asyncio
async def test_global_status_reports_unattributed_personal_pause_without_disclosing_it(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "incognito-personal-status-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    runtime.incognito_mgr.activate_pause("personal", "local-owner-private")

    async with make_async_test_client(runtime.app) as client:
        response = await client.get("/api/incognito/status", headers={"x-webhook-secret": secret})

    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "global"
    assert body["active"] is False
    assert body["viewing_held"] is True
    assert body["started_at"] is None and body["expires_at"] is None
    assert "local-owner-private" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("server_type", ["jellyfin", "emby"])
async def test_skip_requires_admin_csrf_and_current_confirmed_playback(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch, server_type: str
) -> None:
    secret = "fixture-incognito-skip"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    media = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Catalog film",
        server_type=server_type,
        rating_key="item-42",
        ids={"tmdb": 42},
        raw_payload={"ServerId": "instance", "UserId": "upstream-user", "PlaySessionId": "session"},
    )
    context = saved_observation_context(media, source_facts_from_media(media))
    manager = runtime.incognito_mgr
    assert manager.allows_operation(context)
    runtime.playback_mgr.update_playback(media)
    ambiguous = media.model_copy(update={"raw_payload": {"ServerId": "instance", "UserId": "another-user"}})
    runtime.playback_mgr.update_playback(ambiguous)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url="http://test") as client:
        assert (await client.get("/api/incognito/sessions")).status_code == 401
        client.cookies.set("admin_token", secret)
        client.cookies.set("csrf_token", "csrf-fixture")
        sessions = (await client.get("/api/incognito/sessions")).json()["sessions"]
        assert len(sessions) == 1
        assert set(sessions[0]) == {"session_id", "title", "player", "match_confidence"}
        assert sessions[0]["match_confidence"] == "confirmed"
        selection = {"session_id": sessions[0]["session_id"]}
        path = "/api/incognito/skip-session"
        assert (await client.post(path, json=selection)).status_code == 401
        headers = {"x-csrf-token": "csrf-fixture"}
        replacement = media.model_copy(update={"rating_key": "item-43"})
        runtime.playback_mgr.update_playback(replacement)
        assert (await client.post(path, json=selection, headers=headers)).status_code == 409
        runtime.playback_mgr.update_playback(media)
        skip_session = manager.skip_session

        def skip_with_replacement(decision_id: str, *, allow_possible_plex_match: bool = False) -> bool:
            skipped = skip_session(decision_id, allow_possible_plex_match=allow_possible_plex_match)
            if skipped:
                from_thread.run_sync(runtime.playback_mgr.update_playback, replacement)
            return skipped

        monkeypatch.setattr(manager, "skip_session", skip_with_replacement)
        assert (await client.post(path, json=selection, headers=headers)).json() == {"status": "private"}
        assert (await client.post(path, json=selection, headers=headers)).status_code == 409

    active = runtime.playback_mgr.get_active_sessions()
    assert len(active) == 2
    assert any(runtime.playback_mgr.sessions[entry["key"]]["parsed_media"] is replacement for entry in active)
    reopened = IncognitoManager(IncognitoStore(manager.store.db_path))
    assert not reopened.allows_operation(context)


@pytest.mark.asyncio
@pytest.mark.parametrize("reopen_during_skip", [False, True])
async def test_skip_rejects_a_previous_occurrence_of_the_same_session_and_item(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch, reopen_during_skip: bool
) -> None:
    manager = runtime.incognito_mgr
    now = runtime.clock()
    monkeypatch.setattr(manager, "_clock", lambda: now)
    media = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Catalog film",
        server_type="jellyfin",
        rating_key="item-42",
        ids={"tmdb": 42},
        raw_payload={"ServerId": "instance", "UserId": "upstream-user", "PlaySessionId": "session"},
    )
    identity = PlaybackSessionIdentity("jellyfin", "instance", "upstream-user", "session", native_item_id="item-42")
    manager.decide_viewing(identity, owner_id=None, started_at=now)
    runtime.playback_mgr.update_playback(media)

    def reopen() -> None:
        nonlocal now
        now += 1
        assert manager.close_viewing(identity, ended_at=now)
        now += 1
        manager.decide_viewing(identity, owner_id=None, started_at=now)

    async with make_async_test_client(runtime.app) as client:
        listed = await client.get("/api/incognito/sessions")
        old_token = listed.json()["sessions"][0]["session_id"]
        path = "/api/incognito/skip-session"
        if reopen_during_skip:
            skip_session = manager.skip_session

            def skip_after_reopening(decision_id: str, *, allow_possible_plex_match: bool = False) -> bool:
                reopen()
                return skip_session(decision_id, allow_possible_plex_match=allow_possible_plex_match)

            with monkeypatch.context() as patch:
                patch.setattr(manager, "skip_session", skip_after_reopening)
                rejected = await client.post(path, json={"session_id": old_token})
        else:
            reopen()
            rejected = await client.post(path, json={"session_id": old_token})

        assert rejected.status_code == 409
        listed = await client.get("/api/incognito/sessions")
        new_token = listed.json()["sessions"][0]["session_id"]
        assert new_token != old_token
        assert (await client.post(path, json={"session_id": new_token})).json() == {"status": "private"}


@pytest.mark.asyncio
@pytest.mark.parametrize("transfer_binding", [False, True])
async def test_personal_plex_skip_marks_only_current_possible_player_item_match_private(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch, transfer_binding: bool
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-plex-private-skip")
    auth = runtime.dashboard_auth_mgr
    auth.create_account("plex-member", "synthetic-password")
    auth.bind_media_account("plex-member", "plex", "plex-server", "plex-account")
    session = auth.authenticate("plex-member", "synthetic-password")
    assert session
    media = ParsedMedia(
        event="media.play",
        username="plex-member",
        media_type="movie",
        title="Possible Plex session",
        server_type="plex",
        rating_key="plex-item-7",
        player="Living Room",
        raw_payload={
            "Server": {"uuid": "plex-server"},
            "Account": {"id": "plex-account"},
            "Player": {"uuid": "plex-player"},
        },
    )
    context = saved_observation_context(media, source_facts_from_media(media))
    assert runtime.incognito_mgr.allows_operation(context)
    runtime.playback_mgr.update_playback(media)

    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("dashboard_session", session.session_token)
        client.cookies.set("csrf_token", session.csrf_token)
        sessions = await client.get("/api/incognito/personal/sessions")
        assert sessions.status_code == 200
        assert len(sessions.json()["sessions"]) == 1
        selected = sessions.json()["sessions"][0]
        assert selected["match_confidence"] == "possible"
        if transfer_binding:
            # A remaining binding must not expose playback from the transferred profile.
            auth.bind_media_account("plex-member", "emby", "other-server", "other-account")
            auth.create_account("new-member", "synthetic-password")
            assert auth.unbind_media_account("plex-member", "plex")
            auth.bind_media_account("new-member", "plex", "plex-server", "plex-account")
            listed = await client.get("/api/incognito/personal/sessions")
            assert listed.json() == {"sessions": []}
        skipped = await client.post(
            "/api/incognito/personal/skip-session",
            json={"session_id": selected["session_id"]},
            headers={"x-csrf-token": session.csrf_token},
        )

    identity = PlaybackSessionIdentity(
        "plex", "plex-server", "plex-account", player_id="plex-player", native_item_id="plex-item-7"
    )
    decision = runtime.incognito_mgr.get_decision(identity)
    assert skipped.status_code == (409 if transfer_binding else 200)
    assert decision is not None and decision.identity_confidence == "possible"
    assert decision.decision == ("allowed" if transfer_binding else "private")


@pytest.mark.asyncio
async def test_playback_api_rechecks_recently_finished_after_incognito_activates(runtime: ProductionRuntime) -> None:
    media = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Finished before pause",
        server_type="jellyfin",
        rating_key="item-42",
        ids={"tmdb": 42},
        raw_payload={"ServerId": "instance", "UserId": "upstream-user", "PlaySessionId": "session"},
    )
    runtime.playback_mgr.update_playback(media)
    runtime.playback_mgr.stop_playback(media.model_copy(update={"event": "media.stop"}))

    async with make_async_test_client(runtime.app) as client:
        before = await client.get("/api/playback")
        assert before.status_code == 200
        assert before.json()["recently_finished"]["title"] == "Finished before pause"

        runtime.incognito_mgr.activate_pause("global")
        after = await client.get("/api/playback")

    assert after.status_code == 200
    assert after.json()["recently_finished"] is None
    assert runtime.playback_mgr.recently_finished is not None


def test_recently_finished_retains_confirmed_identity_when_stop_omits_session_id(runtime: ProductionRuntime) -> None:
    media = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Session identity fixture",
        server_type="jellyfin",
        rating_key="item-42",
        ids={"tmdb": 42},
        raw_payload={"ServerId": "instance", "UserId": "upstream-user", "PlaySessionId": "session"},
    )
    decision = runtime.incognito_mgr.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "instance", "upstream-user", "session"),
        owner_id=None,
        started_at=runtime.incognito_mgr._clock(),
        ended_at=None,
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    runtime.playback_mgr.update_playback(media)
    runtime.playback_mgr.stop_playback(
        media.model_copy(
            update={"event": "media.stop", "raw_payload": {"ServerId": "instance", "UserId": "upstream-user"}}
        )
    )

    assert runtime.playback_mgr.get_recently_finished() is not None
    assert runtime.incognito_mgr.skip_session(decision.decision_id)
    assert runtime.playback_mgr.get_recently_finished() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "server,event_key,start,stop,completion",
    [
        ("jellyfin", "NotificationType", "PlaybackStart", "PlaybackStop", "UserDataSaved"),
        ("emby", "Event", "playback.start", "playback.stop", "playback.scrobble"),
    ],
)
async def test_confirmed_webhook_stop_closes_only_matching_session(
    runtime: ProductionRuntime,
    monkeypatch: pytest.MonkeyPatch,
    server: str,
    event_key: str,
    start: str,
    stop: str,
    completion: str,
) -> None:
    secret = "incognito-closure-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", [])
    runtime.settings_mgr.set_server_enabled(server, True)
    process = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime, "process_media_event", process)
    manager = runtime.incognito_mgr
    now = 1_800_000_000.0
    monkeypatch.setattr(manager, "_clock", lambda: now)

    def stored_decision(identity: PlaybackSessionIdentity) -> IncognitoSessionDecision:
        decision = manager.get_decision(identity)
        assert decision is not None
        return decision

    async with make_async_test_client(runtime.app) as client:

        async def report(event: str, session: str, item: str = "fixture-item") -> str:
            response = await client.post(
                f"/webhook/{server}",
                headers={"x-webhook-secret": secret},
                json={
                    event_key: event,
                    "ServerId": "fixture-server",
                    "UserId": "fixture-account",
                    "User": {"Name": "viewer"},
                    "PlaySessionId": session,
                    "Item": {"Id": item, "Type": "Movie", "Name": "Fixture film"},
                    "PlayedToCompletion": event in {stop, completion},
                },
            )
            assert response.status_code == 200
            status = response.json()["status"]
            assert isinstance(status, str)
            return status

        finished = PlaybackSessionIdentity(server, "fixture-server", "fixture-account", "finished")
        assert await report(start, "finished") == "success"
        now += 1
        assert await report(stop, "finished", item="different-item") == "success"
        assert stored_decision(finished).ended_at is None
        now += 1
        assert await report(stop, "finished") == "success"
        assert process.await_args is not None
        assert process.await_args.args[0].event == ("media.scrobble" if server == "jellyfin" else "media.stop")
        ended = now
        now += 1
        assert await report(stop, "finished") == "success"
        assert stored_decision(finished).ended_at == ended

        ongoing = PlaybackSessionIdentity(server, "fixture-server", "fixture-account", "ongoing")
        assert await report(start, "ongoing") == "success"
        now += 1
        assert await report(completion, "ongoing") == "success"
        assert stored_decision(ongoing).ended_at is None

        now += 1
        just_finished = PlaybackSessionIdentity(server, "fixture-server", "fixture-account", "just-finished")
        assert await report(start, "just-finished") == "success"
        assert await report(stop, "just-finished") == "success"
        manager.activate_pause("global")
        assert stored_decision(finished).decision == "allowed"
        assert stored_decision(just_finished).decision == "allowed"
        assert stored_decision(ongoing).decision != "allowed"
        assert await report(stop, "finished", item="new-item-during-pause") == "ignored"
        conflicting_item = PlaybackSessionIdentity(
            server, "fixture-server", "fixture-account", "finished", native_item_id="new-item-during-pause"
        )
        assert stored_decision(conflicting_item).decision != "allowed"
        assert stored_decision(finished).decision == "allowed"
        now += 1
        process.reset_mock()
        assert await report(stop, "ongoing") == "ignored"
        process.assert_not_awaited()
        assert stored_decision(ongoing).ended_at == now
        assert manager.resume_pause("global")
        assert await report(stop, "ongoing") == "ignored"

        manager.activate_pause("global", duration_seconds=30)
        active_start = datetime.fromtimestamp(now + 15, timezone.utc).isoformat()
        now += 30
        timestamp_key = "UtcTimestamp" if server == "jellyfin" else "Date"
        session_payload = (
            {"PlaySessionId": "new-session"}
            if server == "jellyfin"
            else {"PlaybackInfo": {"PlaySessionId": "new-session"}}
        )
        for session_fields, start_time, expected in (
            ({"PlaySessionId": "delayed-start"}, active_start, "ignored"),
            (
                {"PlaySessionId": "uncertain-boundary"},
                datetime.fromtimestamp(now + 0.1, timezone.utc).isoformat(),
                "ignored",
            ),
            (session_payload, datetime.fromtimestamp(now, timezone.utc).isoformat(), "success"),
        ):
            response = await client.post(
                f"/webhook/{server}",
                headers={"x-webhook-secret": secret},
                json={
                    event_key: start,
                    timestamp_key: start_time,
                    "ServerId": "fixture-server",
                    "UserId": "fixture-account",
                    "Item": {"Id": "fixture-item", "Type": "Movie", "Name": "Fixture film"},
                    **session_fields,
                },
            )
            assert response.json()["status"] == expected
        assert await report(stop, "new-session") == "success"


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["plex", "jellyfin", "emby"])
async def test_fresh_untimestamped_native_start_can_track_after_pause(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch, server: str
) -> None:
    manager = runtime.incognito_mgr
    now = 1_800_000_000.0
    monkeypatch.setattr(manager, "_clock", lambda: now)
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", [])
    runtime.settings_mgr.set_server_enabled(server, True)
    dispatch = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime, "process_media_event", dispatch)

    async with make_async_test_client(runtime.app) as client:

        async def report(item: str, *, start: bool) -> str:
            if server == "plex":
                response = await client.post(
                    "/webhook",
                    json={
                        "event": "media.play" if start else "media.scrobble",
                        "user": True,
                        "Server": {"uuid": "fixture-server"},
                        "Account": {"id": "fixture-account", "title": "viewer"},
                        "Player": {"uuid": "fixture-player"},
                        "Metadata": {"ratingKey": item, "type": "movie", "title": "Fixture film"},
                    },
                )
            else:
                raw_event = {
                    "jellyfin": {"NotificationType": "PlaybackStart" if start else "PlaybackStop"},
                    "emby": {"Event": "playback.start" if start else "playback.stop"},
                }
                response = await client.post(
                    f"/webhook/{server}",
                    json={
                        **raw_event[server],
                        "PlayedToCompletion": not start,
                        "ServerId": "fixture-server",
                        "UserId": "fixture-account",
                        "PlaySessionId": f"session-{item}",
                        "Item": {"Id": item, "Type": "Movie", "Name": "Fixture film"},
                    },
                )
            assert response.status_code == 200, response.text
            status = response.json()["status"]
            assert isinstance(status, str)
            return status

        manager.activate_pause("personal", "unlinked-viewer", duration_seconds=60)
        assert await report("held", start=True) == "ignored"
        now += 120
        assert await report("held", start=True) == "ignored"
        assert await report("completion-only", start=False) == "ignored"
        assert await report("fresh", start=True) == "success"
        assert await report("fresh", start=False) == "success"

    assert dispatch.await_count == 2
    fresh = next(row for row in manager.store.rows("session_decisions") if row["native_item_id"] == "fresh")
    assert fresh["reason_code"] == "observed_live_start"
    assert fresh["started_at"] is None


@pytest.mark.asyncio
async def test_global_pause_hides_active_playback_after_resume(runtime: ProductionRuntime) -> None:
    playback = runtime.playback_mgr
    media = ParsedMedia(
        event="media.play", username="viewer", media_type="movie", title="Private catalog film", ids={"tmdb": 42}
    )
    snapshot = playback.update_playback(media)
    # Include a legacy snapshot with no confirmed upstream session.
    snapshot["_first_observed_at"] -= 1
    assert playback.heartbeat_is_current(snapshot, interval_seconds=0)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url="http://test") as client:
        assert "Private catalog film" in (await client.get("/api/playback")).text
        runtime.incognito_mgr.activate_pause("global")
        assert (await client.get("/api/playback")).json()["active_sessions"] == []
        assert not playback.heartbeat_is_current(snapshot, interval_seconds=0)
        stop = media.model_copy(update={"event": "media.stop"})
        assert not runtime.multi_tracker.eligibility.admits_observation(stop, "webhook_plex")

        runtime.incognito_mgr.resume_pause("global")
        assert (await client.get("/api/playback")).json()["active_sessions"] == []
        assert not playback.heartbeat_is_current(snapshot, interval_seconds=0)
        assert not runtime.multi_tracker.eligibility.admits_observation(stop, "webhook_plex")

        playback.update_playback(media.model_copy(update={"title": "New catalog film", "player": "another player"}))
        response = await client.get("/api/playback")
        assert "New catalog film" in response.text
        assert "Private catalog film" not in response.text
        assert "_first_observed_at" not in response.text


@pytest.mark.asyncio
async def test_plex_link_rejects_boolean_account_id(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "incognito-plex-bool-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    runtime.settings_mgr.update_reconciliation_settings(
        {"plex_url": "http://plex.example.test:32400", "plex_token": "configured-plex-token"}
    )
    runtime.dashboard_auth_mgr.create_account("member", "member-password", role="member")

    def plex_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-machine-1"}})
        if request.url.path == "/api/v2/pins":
            return httpx.Response(201, json={"id": 55, "code": "PIN55", "expiresIn": 600})
        if request.url.path == "/api/v2/pins/55":
            return httpx.Response(200, json={"id": 55, "code": "PIN55", "authToken": "plex-user-token"})
        if request.url.path == "/api/v2/user":
            return httpx.Response(200, json={"id": True})
        if request.url.path == "/api/v2/resources":
            return httpx.Response(200, json=[{"clientIdentifier": "plex-machine-1"}])
        raise AssertionError(f"Unexpected request: {request.url}")

    runtime.dashboard_account_handlers.transport_factory = lambda: httpx.MockTransport(plex_handler)
    async with make_async_test_client(runtime.app) as client:
        login = await client.post("/api/account/login", json={"username": "member", "password": "member-password"})
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        assert (await client.post("/api/account/media-bindings/plex/pin", headers=headers)).status_code == 200
        complete = await client.post("/api/account/media-bindings/plex/complete", headers=headers)
        assert complete.status_code == 403
        assert runtime.dashboard_auth_mgr.get_media_bindings("member") == []


@pytest.mark.asyncio
async def test_letterboxd_connection_count_excludes_incognito_held_entries(runtime: ProductionRuntime) -> None:
    runtime.settings_mgr.update_all_settings({"letterboxd_local_diary": True})
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)
    private_id = PlaybackSessionIdentity("jellyfin", "srv", "acct", "private-lb", native_item_id="item-42")
    private_dec = runtime.incognito_mgr.decide_viewing(
        private_id,
        owner_id=None,
        started_at=runtime.incognito_mgr._clock(),
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    assert runtime.incognito_mgr.skip_session(private_dec.decision_id)

    public_media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Public Film",
        server_type="jellyfin",
        ids={"tmdb": 99},
        duration_ms=5_400_000,
        raw_payload={"ServerId": "srv", "UserId": "acct", "PlaySessionId": "public-lb"},
    )
    private_media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Private Film",
        server_type="jellyfin",
        ids={"tmdb": 42},
        duration_ms=5_400_000,
        raw_payload={"ServerId": "srv", "UserId": "acct", "PlaySessionId": "private-lb"},
    )
    await runtime.letterboxd.log_movie_entry(
        "Private Film", tmdb_id=42, watched_date="2026-12-06", eligibility_media=private_media
    )
    await runtime.letterboxd.log_movie_entry(
        "Public Film", tmdb_id=99, watched_date="2026-12-06", eligibility_media=public_media
    )

    status = await runtime.letterboxd.check_connection()
    assert status["diary_count"] == 1


@pytest.mark.asyncio
async def test_letterboxd_disclosure_endpoints_do_not_open_write_transactions(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime.settings_mgr.update_all_settings({"letterboxd_local_diary": True})
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)
    unseen_media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Restored Film",
        server_type="jellyfin",
        ids={"tmdb": 101},
        duration_ms=5_400_000,
        raw_payload={"ServerId": "srv", "UserId": "acct", "PlaySessionId": "unseen-session"},
    )
    await runtime.letterboxd.log_movie_entry(
        "Restored Film", tmdb_id=101, watched_date="2026-12-06", eligibility_media=unseen_media
    )

    def reject_write() -> None:
        pytest.fail("Read-only Letterboxd disclosure attempted a write transaction")

    monkeypatch.setattr(runtime.incognito_mgr.store, "transaction", reject_write)
    assert (await runtime.letterboxd.check_connection())["diary_count"] == 1
    assert len(runtime.letterboxd.get_entries()) == 1
    assert "Restored Film" in runtime.letterboxd.generate_csv()
    assert runtime.incognito_mgr.store.rows("session_decisions") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("server", "event_key", "start", "stop"),
    [
        ("jellyfin", "NotificationType", "PlaybackStart", "PlaybackStop"),
        ("emby", "Event", "playback.start", "playback.stop"),
    ],
)
async def test_reused_closed_session_and_item_during_pause_is_blocked(
    runtime: ProductionRuntime,
    monkeypatch: pytest.MonkeyPatch,
    server: str,
    event_key: str,
    start: str,
    stop: str,
) -> None:
    secret = "reused-closed-session-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", [])
    runtime.settings_mgr.set_server_enabled(server, True)
    process = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime, "process_media_event", process)
    manager = runtime.incognito_mgr
    now = 1_800_000_000.0
    monkeypatch.setattr(manager, "_clock", lambda: now)

    def iso(ts: float) -> str:
        return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")

    async with make_async_test_client(runtime.app) as client:

        async def send(event: str, session: str, ts: float, *, item: str = "same-item") -> str:
            ts_key = "UtcTimestamp" if server == "jellyfin" else "Date"
            response = await client.post(
                f"/webhook/{server}",
                headers={"x-webhook-secret": secret},
                json={
                    event_key: event,
                    ts_key: iso(ts),
                    "ServerId": "fixture-server",
                    "UserId": "fixture-account",
                    "User": {"Name": "viewer"},
                    "PlaySessionId": session,
                    "Item": {"Id": item, "Type": "Movie", "Name": "Fixture film"},
                    "PlayedToCompletion": event == stop,
                },
            )
            assert response.status_code == 200
            return str(response.json()["status"])

        # First watch starts and closes cleanly before Incognito is enabled.
        assert await send(start, "reused-session", now) == "success"
        now += 600
        assert await send(stop, "reused-session", now) == "success"
        closed_id = PlaybackSessionIdentity(
            server, "fixture-server", "fixture-account", "reused-session", native_item_id="same-item"
        )
        decision = manager.get_decision(closed_id)
        assert decision is not None and decision.decision == "allowed" and decision.ended_at == now

        # Also close a second session to verify stop-only reuse across a pause.
        assert await send(start, "reused-stop-only", now + 1) == "success"
        assert await send(stop, "reused-stop-only", now + 2) == "success"
        now += 60

        # Enable Incognito, clear debugger and dispatch counts, then reuse the same session & item IDs.
        assert (
            await client.post(
                "/api/incognito/enable", headers={"x-webhook-secret": secret}, json={"duration_minutes": 60}
            )
        ).status_code == 200
        runtime.webhook_debugger.clear()
        process.reset_mock()

        now += 60
        assert await send(start, "reused-session", now) == "ignored"
        now += 600
        assert await send(stop, "reused-session", now) == "ignored"
        assert await send(stop, "reused-stop-only", now) == "ignored"

        assert process.await_count == 0
        assert runtime.webhook_debugger.get_history() == []
        updated = manager.get_decision(closed_id)
        assert updated is not None and updated.decision == "private"


@pytest.mark.asyncio
async def test_deleting_account_closes_indefinite_personal_pause_and_preserves_exclusions(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "account-delete-fixture-secret")
    auth = runtime.dashboard_auth_mgr
    auth.create_account("admin-owner", "synthetic-admin-pass", role="admin")
    auth.create_account("member-del", "synthetic-member-pass", role="member")
    auth.bind_media_account("member-del", "jellyfin", "srv-1", "jf-member-del")
    manager = runtime.incognito_mgr
    now = 1_800_000_000.0
    monkeypatch.setattr(manager, "_clock", lambda: now)

    # Activate an indefinite personal pause as member-del and record a private viewing during it.
    manager.activate_pause("personal", "member-del", duration_seconds=None)
    now += 60
    private_id = PlaybackSessionIdentity("jellyfin", "srv-1", "jf-member-del", "priv-sess", native_item_id="item-priv")
    priv_decision = manager.decide_viewing(
        private_id,
        owner_id="member-del",
        started_at=now,
        ended_at=now + 600,
        media_type="movie",
        canonical_ids={"tmdb": 321},
    )
    assert priv_decision.decision == "private"
    assert manager.global_status().viewing_held is True

    now += 120
    async with make_async_test_client(runtime.app) as client:
        login = await client.post(
            "/api/account/login", json={"username": "admin-owner", "password": "synthetic-admin-pass"}
        )
        assert login.status_code == 200
        csrf = login.json()["csrf_token"]
        deleted = await client.delete("/api/admin/accounts/member-del", headers={"X-CSRF-Token": csrf})
        assert deleted.status_code == 200

    assert manager.active_pauses("member-del") == ()
    assert manager.global_status().viewing_held is False
    # Unrelated saved history is no longer held by the deleted account's orphaned pause.
    assert manager.allows_saved_media(
        ParsedMedia(event="media.scrobble", username="other", media_type="movie", title="Other", ids={"tmdb": 999})
    )
    # Prior private decision for the deleted owner remains protected.
    assert not manager.allows_saved_media(
        ParsedMedia(event="media.scrobble", username="other", media_type="movie", title="Private", ids={"tmdb": 321})
    )


@pytest.mark.asyncio
async def test_later_pause_keeps_confirmed_recently_finished_watch_visible(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "finished-card-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", [])
    runtime.settings_mgr.set_server_enabled("jellyfin", True)
    runtime.dashboard_auth_mgr.create_account("viewer-owner", "synthetic-viewer-pass", role="member")
    runtime.dashboard_auth_mgr.bind_media_account("viewer-owner", "jellyfin", "jf-server", "jf-user")
    manager = runtime.incognito_mgr
    now = 1_800_000_000.0
    monkeypatch.setattr(manager, "_clock", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", AsyncMock(return_value={"action": "scrobble"}))
    monkeypatch.setattr(runtime.trakt, "sync_history", AsyncMock(return_value={"added": {"movies": 1}}))

    def iso(ts: float) -> str:
        return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")

    async with make_async_test_client(runtime.app) as client:
        start_res = await client.post(
            "/webhook/jellyfin",
            headers={"x-webhook-secret": secret},
            json={
                "NotificationType": "PlaybackStart",
                "ServerId": "jf-server",
                "UserId": "jf-user",
                "User": {"Name": "viewer"},
                "PlaySessionId": "finished-before-pause",
                "RunTimeTicks": 4000000000,
                "PlaybackPositionTicks": 0,
                "Item": {"Id": "item-finished", "Type": "Movie", "Name": "Pre-Pause Film"},
            },
        )
        assert start_res.status_code == 200 and start_res.json()["status"] == "success", start_res.json()
        now += 1800
        stop_res = await client.post(
            "/webhook/jellyfin",
            headers={"x-webhook-secret": secret},
            json={
                "NotificationType": "PlaybackStop",
                "UtcTimestamp": iso(now),
                "ServerId": "jf-server",
                "UserId": "jf-user",
                "User": {"Name": "viewer"},
                "PlaySessionId": "finished-before-pause",
                "RunTimeTicks": 4000000000,
                "PlaybackPositionTicks": 3800000000,
                "Item": {"Id": "item-finished", "Type": "Movie", "Name": "Pre-Pause Film"},
                "PlayedToCompletion": True,
            },
        )
        assert stop_res.status_code == 200 and stop_res.json()["status"] == "success"

    before = runtime.playback_mgr.get_recently_finished()
    assert before is not None and before["title"] == "Pre-Pause Film"

    now += 600
    manager.activate_pause("global")
    during = runtime.playback_mgr.get_recently_finished()
    assert during is not None and during["title"] == "Pre-Pause Film"

    now += 600
    manager.resume_pause("global")
    after = runtime.playback_mgr.get_recently_finished()
    assert after is not None and after["title"] == "Pre-Pause Film"


@pytest.mark.asyncio
async def test_later_pause_keeps_closed_plex_recently_finished_watch_visible_until_replayed(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "plex-finished-card-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", [])
    runtime.settings_mgr.set_server_enabled("plex", True)
    manager = runtime.incognito_mgr
    now = 1_800_000_000.0
    monkeypatch.setattr(manager, "_clock", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", AsyncMock(return_value={"action": "scrobble"}))
    monkeypatch.setattr(runtime.trakt, "sync_history", AsyncMock(return_value={"added": {"movies": 1}}))

    def plex_payload(event: str, *, offset: int = 0) -> dict[str, str]:
        return {
            "payload": json.dumps(
                {
                    "event": event,
                    "Account": {"id": 7, "title": "viewer"},
                    "Server": {"uuid": "plex-srv-1", "title": "Home Plex"},
                    "Player": {"uuid": "plex-player-1", "title": "Living Room TV"},
                    "Metadata": {
                        "type": "movie",
                        "title": "Pre-Pause Plex Film",
                        "year": 2024,
                        "ratingKey": "rk-plex-1",
                        "duration": 5_400_000,
                        "viewOffset": offset,
                        "Guid": [{"id": "tmdb://4242"}],
                    },
                }
            )
        }

    async with make_async_test_client(runtime.app) as client:
        start_res = await client.post(
            "/webhook", headers={"x-webhook-secret": secret}, data=plex_payload("media.play", offset=0)
        )
        assert start_res.status_code == 200 and start_res.json()["status"] == "success"
        now += 1800
        stop_res = await client.post(
            "/webhook", headers={"x-webhook-secret": secret}, data=plex_payload("media.stop", offset=5_200_000)
        )
        assert stop_res.status_code == 200 and stop_res.json()["status"] == "success"

        before = runtime.playback_mgr.get_recently_finished()
        assert before is not None and before["title"] == "Pre-Pause Plex Film (2024)"

        now += 600
        manager.activate_pause("global")
        during = runtime.playback_mgr.get_recently_finished()
        assert during is not None and during["title"] == "Pre-Pause Plex Film (2024)"

        now += 600
        manager.resume_pause("global")
        after = runtime.playback_mgr.get_recently_finished()
        assert after is not None and after["title"] == "Pre-Pause Plex Film (2024)"

        # Replaying the same Plex item on the same player during a new pause immediately hides the card.
        now += 600
        manager.activate_pause("global")
        replay_res = await client.post(
            "/webhook", headers={"x-webhook-secret": secret}, data=plex_payload("media.play", offset=0)
        )
        assert replay_res.status_code == 200 and replay_res.json()["status"] == "ignored"
        assert runtime.playback_mgr.get_recently_finished() is None


@pytest.mark.asyncio
async def test_standalone_completion_without_session_or_timestamp_stays_held_after_resume(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "standalone-ambiguous-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", [])
    manager = runtime.incognito_mgr
    now = 1_800_000_000.0
    monkeypatch.setattr(manager, "_clock", lambda: now)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    scrobble_stop = AsyncMock(return_value={"action": "scrobble"})
    sync_history = AsyncMock(return_value={"added": {"movies": 1}})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", scrobble_stop)
    monkeypatch.setattr(runtime.trakt, "sync_history", sync_history)

    manager.activate_pause("global")
    now += 1800
    manager.resume_pause("global")
    now += 300

    async with make_async_test_client(runtime.app) as client:
        response = await client.post(
            "/api/scrobble",
            headers={"x-webhook-secret": secret},
            json={
                "action": "scrobble",
                "title": "Ambiguous Standalone Film",
                "media_type": "movie",
                "year": 2024,
                "tmdb_id": 7701,
                "username": "viewer",
                "player": "Infuse",
            },
        )

    assert response.status_code == 200
    assert response.json()["status"] == "ignored"
    assert scrobble_stop.await_count == 0
    assert sync_history.await_count == 0
    assert runtime.webhook_debugger.get_history() == []
    assert list(runtime.recent_events) == []

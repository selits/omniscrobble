from unittest.mock import AsyncMock

import httpx
import pytest

from app.services.dashboard_auth_manager import DashboardAuthManager


@pytest.mark.asyncio
async def test_reenable_rejects_a_binding_claimed_by_an_enabled_account(runtime, monkeypatch, tmp_path):
    auth = DashboardAuthManager(tmp_path / "accounts.json")
    monkeypatch.setattr(runtime, "dashboard_auth_mgr", auth)
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "admin-bootstrap-secret")
    binding = ("jellyfin", "server-id", "media-user")
    auth.create_account("former-owner", "synthetic-password")
    auth.create_account("current-owner", "synthetic-password")
    auth.bind_media_account("former-owner", *binding)
    auth.update_account("former-owner", enabled=False)
    auth.bind_media_account("current-owner", *binding)
    saved = auth.accounts_file.read_bytes()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        response = await client.patch(
            "/api/admin/accounts/former-owner",
            headers={"x-webhook-secret": "admin-bootstrap-secret"},
            json={"enabled": True, "role": "admin"},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "This media-server account is already linked to another dashboard account."

    assert auth.accounts_file.read_bytes() == saved
    assert auth.get_account("former-owner")["role"] == "member"
    assert auth.get_account("former-owner")["enabled"] is False
    assert auth.resolve_media_owner(*binding) == "current-owner"
    auth.unbind_media_account("current-owner", "jellyfin")
    assert auth.update_account("former-owner", enabled=True)["enabled"] is True
    assert auth.resolve_media_owner(*binding) == "former-owner"


def test_account_storage_and_password_authentication(tmp_path):
    manager = DashboardAuthManager(tmp_path / "accounts.json")
    account = manager.create_account("Casey", "correct horse battery staple", "member")

    assert account["username"] == "casey"
    assert account["role"] == "member"
    assert "password_hash" not in account
    assert manager.authenticate("CASEY", "wrong password") is None

    session = manager.authenticate("casey", "correct horse battery staple")
    assert session is not None
    assert session.principal.username == "casey"
    assert manager.resolve_session(session.session_token) == session.principal
    assert manager.session_has_csrf(session.session_token, session.csrf_token)
    assert not manager.session_has_csrf(session.session_token, "wrong csrf")


def test_unknown_user_still_checks_password_hash(tmp_path, monkeypatch):
    manager = DashboardAuthManager(tmp_path / "accounts.json")
    checked = []

    def verify(password, record):
        checked.append(record)
        return False

    monkeypatch.setattr(manager, "_verify_password", verify)
    assert manager.authenticate("missing-user", "incorrect password") is None
    assert checked and checked[0].startswith("pbkdf2_sha256$")


def test_failed_login_is_audited_once_per_client_cooldown(tmp_path, monkeypatch):
    import json

    manager = DashboardAuthManager(tmp_path / "accounts.json")
    manager.create_account("casey", "correct horse battery staple")
    monkeypatch.setattr(manager, "_verify_password", lambda *_args: False)

    assert manager.authenticate("casey", "wrong password", client_key="192.0.2.10") is None
    assert manager.authenticate("casey", "another wrong password", client_key="192.0.2.10") is None
    entries = json.loads(manager.audit_file.read_text(encoding="utf-8"))
    assert len(entries) == 1
    assert entries[0]["actor"] == "anonymous"
    assert entries[0]["action"] == "login_failed"
    assert entries[0]["subject"] == "casey"

    manager.authenticate("missing-user", "wrong password", client_key="192.0.2.11")
    entries = json.loads(manager.audit_file.read_text(encoding="utf-8"))
    assert [entry["action"] for entry in entries] == ["login_failed", "login_failed"]
    assert entries[1]["subject"] == "missing-user"


def test_failed_login_audit_writes_are_rate_limited(tmp_path, monkeypatch):
    import json

    manager = DashboardAuthManager(tmp_path / "accounts.json")
    monkeypatch.setattr(manager, "_verify_password", lambda *_args: False)

    for index in range(100):
        manager.authenticate("missing-user", "wrong password", client_key=f"client-{index}")

    entries = json.loads(manager.audit_file.read_text(encoding="utf-8"))
    assert len(entries) == 20


def test_failed_login_bucket_count_is_bounded(tmp_path, monkeypatch):
    manager = DashboardAuthManager(tmp_path / "accounts.json")
    monkeypatch.setattr(manager, "_verify_password", lambda *_args: False)

    for index in range(1100):
        manager.authenticate("missing-user", "incorrect password", client_key=f"client-{index}")

    assert len(manager._failed_logins) <= 1024


def test_account_password_minimum_is_eight_characters(tmp_path):
    manager = DashboardAuthManager(tmp_path / "accounts.json")
    account = manager.create_account("EightChars", "12345678", "member")

    assert account["username"] == "eightchars"
    with pytest.raises(ValueError, match="at least 8 characters"):
        manager.create_account("TooShort", "1234567", "member")

    with pytest.raises(ValueError, match="at least 8 characters"):
        manager.update_account("eightchars", password="1234567")
    manager.update_account("eightchars", password="abcdefgh")
    assert manager.authenticate("eightchars", "abcdefgh") is not None


def test_failed_account_persistence_rolls_back_in_memory_mutation(tmp_path, monkeypatch):
    import app.services.dashboard_auth_manager as auth_module

    manager = DashboardAuthManager(tmp_path / "accounts.json")

    def fail_write(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(auth_module, "atomic_write_json", fail_write)

    with pytest.raises(OSError, match="disk full"):
        manager.create_account("casey", "correct horse battery staple", "member")

    assert manager.list_accounts() == []


def test_account_password_change_and_disable_revoke_sessions(tmp_path):
    manager = DashboardAuthManager(tmp_path / "accounts.json")
    manager.create_account("jordan", "old password phrase", "member")
    session = manager.authenticate("jordan", "old password phrase")
    assert session is not None

    manager.update_account("jordan", password="new password phrase")
    assert manager.resolve_session(session.session_token) is None
    assert manager.authenticate("jordan", "old password phrase") is None
    assert manager.authenticate("jordan", "new password phrase") is not None

    manager.update_account("jordan", enabled=False)
    assert manager.authenticate("jordan", "new password phrase") is None


def test_role_permissions_keep_global_actions_admin_only():
    assert DashboardAuthManager.has_permission("admin", "edit_household_rules")
    assert DashboardAuthManager.has_permission("member", "view_activity")
    assert DashboardAuthManager.has_permission("member", "manage_personal_trackers")
    assert not DashboardAuthManager.has_permission("member", "edit_household_rules")
    assert not DashboardAuthManager.has_permission("member", "reconcile")
    assert not DashboardAuthManager.has_permission("unknown", "view_activity")


@pytest.mark.asyncio
async def test_local_account_api_session_and_profile_scoping(tmp_path, monkeypatch, runtime):

    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "admin-bootstrap-secret")
    monkeypatch.setattr(runtime, "dashboard_auth_mgr", DashboardAuthManager(tmp_path / "api-accounts.json"))
    original_events = list(runtime.recent_events)
    runtime.recent_events.clear()
    runtime.recent_events.extend(
        [
            {
                "event_id": "member-event",
                "user": "casey",
                "title": "Casey Film",
                "tracker_delivery": {"trakt": "success"},
                "raw_result": {"private": "upstream payload"},
                "rule_evaluation": {"decision": "route", "profiles": ["secret-sibling"], "trackers": ["trakt"]},
            },
            {
                "event_id": "other-event",
                "user": "jordan",
                "title": "Jordan Film",
                "tracker_delivery": {"trakt": "success"},
            },
        ]
    )
    transport = httpx.ASGITransport(app=runtime.app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            login_page = await client.get("/login")
            assert login_page.status_code == 200
            assert "household account" in login_page.text.lower()
            created = await client.post(
                "/api/admin/accounts",
                headers={"x-webhook-secret": "admin-bootstrap-secret"},
                json={"username": "casey", "password": "correct horse battery staple", "role": "member"},
            )
            assert created.status_code == 200
            assert "password_hash" not in created.json()["account"]

            login = await client.post(
                "/api/account/login", json={"username": "casey", "password": "correct horse battery staple"}
            )
            assert login.status_code == 200
            assert login.json()["role"] == "member"
            assert client.cookies.get("dashboard_session")

            identity = await client.get("/api/account/me")
            assert identity.json()["username"] == "casey"
            login_redirect = await client.get("/login", follow_redirects=False)
            assert login_redirect.status_code == 303
            assert login_redirect.headers["location"] == "/"
            events = await client.get("/api/events")
            assert events.json()["total"] == 1
            assert events.json()["events"][0]["title"] == "Casey Film"
            assert "raw_result" not in events.json()["events"][0]
            assert "profiles" not in events.json()["events"][0]["rule_evaluation"]
            assert "secret-sibling" not in str(events.json())

            # Keep the member's initial server-rendered page on the same profile
            # scope as the activity API, without contacting upstream services.
            monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: False)
            monkeypatch.setattr(runtime.reverse_sync_mgr, "get_status", AsyncMock(return_value={}))
            monkeypatch.setattr(runtime.cloud_sync_mgr, "get_status", lambda: {})
            monkeypatch.setattr(runtime.arr_bridge, "get_ecosystem_status", AsyncMock(return_value={}))
            monkeypatch.setattr(runtime.arr_bridge, "get_status", AsyncMock(return_value={}))
            monkeypatch.setattr(runtime.multi_tracker, "get_status", AsyncMock(return_value={"trackers": {}}))
            dashboard = await client.get("/")
            assert dashboard.status_code == 200
            assert "Casey Film" in dashboard.text
            assert "Jordan Film" not in dashboard.text
            assert "My account" in dashboard.text
            assert "logoutDashboardAccount" in dashboard.text

            own_tracker_status = await client.get("/api/trakt/status")
            assert own_tracker_status.status_code == 200

            cross_profile = await client.get("/api/trakt/status?user=jordan")
            assert cross_profile.status_code == 403
            admin_only = await client.get("/api/health/recovery")
            assert admin_only.status_code == 401
            member_mutation_without_csrf = await client.post("/api/trakt/disconnect")
            assert member_mutation_without_csrf.status_code == 403

            csrf_token = client.cookies.get("csrf_token")
            logout = await client.post("/api/account/logout", headers={"x-csrf-token": csrf_token})
            assert logout.status_code == 200
            assert (await client.get("/api/account/me")).status_code == 401
    finally:
        runtime.recent_events.clear()
        runtime.recent_events.extend(original_events)

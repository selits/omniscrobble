"""Phase 1A regression tests for tracker profile isolation, legacy migration, and dashboard session alignment."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.clients.trakt_client import TraktClient
from app.composition import build_services
from app.config import Config
from app.plex_parser import ParsedMedia
from app.services.dashboard_auth_manager import DashboardAuthManager
from app.services.queue_manager import QueueManager, process_queue
from app.services.user_manager import PRIMARY_PROFILE_KEY, UserClientManager


def _make_isolated_config(base_dir):
    class IsolatedConfig(Config):
        pass

    IsolatedConfig.BASE_DIR = base_dir
    IsolatedConfig.TRAKT_TOKENS_FILE = base_dir / "data" / "trakt_tokens.json"
    IsolatedConfig.SIMKL_TOKENS_FILE = base_dir / "data" / "simkl_tokens.json"
    IsolatedConfig.ANILIST_TOKENS_FILE = base_dir / "data" / "anilist_token.json"
    IsolatedConfig.MAL_TOKENS_FILE = base_dir / "data" / "mal_tokens.json"
    IsolatedConfig.QUEUE_DB_FILE = base_dir / "data" / "queue.db"
    IsolatedConfig.SETTINGS_DATA_FILE = base_dir / "data" / "settings.json"
    IsolatedConfig.LETTERBOXD_DIARY_FILE = base_dir / "data" / "letterboxd_diary.csv"
    IsolatedConfig.HOUSEHOLD_RULES_DATA_FILE = base_dir / "data" / "household_rules.json"
    IsolatedConfig.WEBHOOK_SECRET = "phase1a-test-secret"
    IsolatedConfig.ALLOW_OPEN_ADMIN = False
    IsolatedConfig.CO_WATCH_USER = ""
    return IsolatedConfig


def test_distinct_dotted_and_undotted_profiles_keep_separate_token_files(tmp_path):
    cfg = _make_isolated_config(tmp_path)
    (tmp_path / "data" / "tokens").mkdir(parents=True, exist_ok=True)
    primary = TraktClient(config=cfg, tokens_file=cfg.TRAKT_TOKENS_FILE)
    mgr = UserClientManager(config=cfg, default_client=primary, tokens_dir=tmp_path / "data" / "tokens")

    for tracker in ("trakt", "simkl", "anilist", "mal"):
        dotted_path = mgr.get_tokens_file("john.doe", tracker, allow_primary=False)
        plain_path = mgr.get_tokens_file("johndoe", tracker, allow_primary=False)
        assert dotted_path != plain_path
        assert dotted_path.name.endswith("john.doe_tokens.json")
        assert plain_path.name.endswith("johndoe_tokens.json")

    # Create tokens for johndoe only; john.doe must NOT fall back to johndoe's files.
    for tracker, payload in (
        ("trakt", {"access_token": "plain-trakt"}),
        ("simkl", {"access_token": "plain-simkl", "user": "johndoe"}),
        ("anilist", {"access_token": "plain-ani", "user_name": "johndoe"}),
        ("mal", {"access_token": "plain-mal", "user_name": "johndoe"}),
    ):
        mgr.get_tokens_file("johndoe", tracker, allow_primary=False).write_text(json.dumps(payload), encoding="utf-8")

    for tracker in ("trakt", "simkl", "anilist", "mal"):
        assert mgr.is_tracker_authenticated("johndoe", tracker, allow_primary=False) is True
        assert mgr.is_tracker_authenticated("john.doe", tracker, allow_primary=False) is False

    # Disconnecting john.doe must leave johndoe's tokens untouched.
    for tracker in ("trakt", "simkl", "anilist", "mal"):
        assert mgr.disconnect_user_tracker("john.doe", tracker, allow_primary=False) is False
        assert mgr.get_tokens_file("johndoe", tracker, allow_primary=False).exists()


def test_primary_namespace_is_reserved_and_invalid_profiles_are_rejected(tmp_path):
    cfg = _make_isolated_config(tmp_path)
    (tmp_path / "data" / "tokens").mkdir(parents=True, exist_ok=True)
    primary = TraktClient(config=cfg, tokens_file=cfg.TRAKT_TOKENS_FILE)
    primary.save_tokens({"access_token": "primary-trakt-token"})
    mgr = UserClientManager(config=cfg, default_client=primary, tokens_dir=tmp_path / "data" / "tokens")

    assert mgr.get_client(None) is primary
    assert mgr.get_client("default") is primary
    assert mgr.get_client(PRIMARY_PROFILE_KEY) is primary

    for reserved_or_bad in ("default", "Default", "..", "...", "../escape", "alice/bob", ""):
        with pytest.raises(ValueError):
            mgr.get_tokens_file(reserved_or_bad, "trakt", allow_primary=False)
        with pytest.raises(ValueError):
            mgr.get_client(reserved_or_bad, allow_primary=False)

    for bad_runtime in ("..", "...", "../escape", "a!lice", "alice bob"):
        with pytest.raises(ValueError):
            mgr.get_tokens_file(bad_runtime, "trakt")

    with pytest.raises(ValueError):
        mgr.get_tokens_file("alice", "letterboxd")


def test_startup_preserves_credentials_with_unverified_legacy_owners(tmp_path):
    cfg = _make_isolated_config(tmp_path)
    tokens_dir = tmp_path / "data" / "tokens"
    tokens_dir.mkdir(parents=True)
    auth = DashboardAuthManager(tmp_path / "data" / "dashboard_accounts.json")
    auth.create_account("bon.vivant", "synthetic-password")
    auth.create_account("john-doe", "synthetic-password")
    auth.create_account("jane_doe", "synthetic-password")

    filenames = (
        "bonvivant_tokens.json",
        "bonvivant_simkl_tokens.json",
        "johndoe_tokens.json",
        "janedoe_tokens.json",
        "mediaonly_mal_tokens.json",
    )
    for filename in filenames:
        (tokens_dir / filename).write_text(json.dumps({"access_token": filename}), encoding="utf-8")

    services = build_services(cfg)
    try:
        report = services.users.get_legacy_token_report()
        assert report["migrated"] == []
        assert {path.name for path in tokens_dir.glob("*.json")} == set(filenames)
        ambiguous = {entry["filename"]: entry for entry in report["ambiguous"]}
        assert ambiguous["bonvivant_tokens.json"]["candidates"] == ["bon.vivant", "bonvivant"]
        assert ambiguous["bonvivant_simkl_tokens.json"]["reason"] == "tracker_suffix_collision"
        assert ambiguous["mediaonly_mal_tokens.json"]["candidate_trackers"] == ["mal", "trakt"]
        assert {item["filename"] for item in report["canonical"]} == {"johndoe_tokens.json", "janedoe_tokens.json"}
        assert not services.users.get_client("bon.vivant").tokens_file.exists()
        assert not services.users.get_client("bonvivant").tokens_file.exists()
        assert services.users.get_client("johndoe").tokens_file == tokens_dir / "johndoe_tokens.json"
    finally:
        services.logs.close()


@pytest.mark.parametrize("tracker", ["simkl", "anilist", "mal"])
def test_tracker_suffix_in_username_cannot_share_another_profiles_credentials(tmp_path, tracker):
    cfg = _make_isolated_config(tmp_path)
    mgr = UserClientManager(config=cfg)
    owner = f"alice_{tracker}"
    legacy_file = mgr.tokens_dir / f"{owner}_tokens.json"
    legacy_file.write_text(json.dumps({"access_token": "legacy-fixture"}), encoding="utf-8")

    report = mgr.migrate_legacy_token_files(["alice", owner])
    assert report["ambiguous"][0]["reason"] == "tracker_suffix_collision"
    assert legacy_file.exists()
    assert not mgr.is_tracker_authenticated("alice", tracker)
    assert not mgr.is_tracker_authenticated(owner, "trakt")

    result = mgr.reassign_legacy_token_file(legacy_file.name, owner, tracker="trakt")
    assert result["status"] == "reassigned"
    assert mgr.is_tracker_authenticated(owner, "trakt")
    assert not mgr.is_tracker_authenticated("alice", tracker)


def test_ambiguous_legacy_trakt_file_is_held_even_when_exact_owner_exists(tmp_path):
    cfg = _make_isolated_config(tmp_path)
    mgr = UserClientManager(config=cfg)
    legacy_file = mgr.tokens_dir / "johndoe_tokens.json"
    legacy_file.write_text(json.dumps({"access_token": "legacy-fixture"}), encoding="utf-8")

    report = mgr.migrate_legacy_token_files(["john.doe", "johndoe"])
    assert report["ambiguous"][0]["candidates"] == ["john.doe", "johndoe"]
    assert legacy_file.exists()
    assert not mgr.is_tracker_authenticated("johndoe", "trakt")
    assert not mgr.is_tracker_authenticated("john.doe", "trakt")

    mgr.reassign_legacy_token_file(legacy_file.name, "johndoe")
    restarted = UserClientManager(config=cfg)
    restarted.migrate_legacy_token_files(["john.doe", "johndoe"])
    assert restarted.is_tracker_authenticated("johndoe", "trakt")
    assert not restarted.is_tracker_authenticated("john.doe", "trakt")


@pytest.mark.asyncio
async def test_member_isolation_and_admin_legacy_token_reassignment_api(tmp_path, monkeypatch, runtime):
    auth = DashboardAuthManager(tmp_path / "accounts.json")
    auth.create_account("john.doe", "synthetic-password", role="member")
    auth.create_account("johndoe", "synthetic-password", role="member")
    monkeypatch.setattr(runtime, "dashboard_auth_mgr", auth)
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "phase1a-admin-secret")
    monkeypatch.setattr(runtime.user_mgr, "tokens_dir", tmp_path / "tokens")
    (tmp_path / "tokens").mkdir(parents=True, exist_ok=True)

    # Give primary and johndoe separate credentials across trackers.
    monkeypatch.setattr(runtime.trakt, "tokens_file", tmp_path / "primary_trakt.json")
    runtime.trakt.save_tokens({"access_token": "primary-trakt"})
    runtime.simkl.tokens_file = tmp_path / "primary_simkl.json"
    runtime.simkl.access_token = "primary-simkl"
    runtime.user_mgr.get_tokens_file("johndoe", "trakt").write_text(
        json.dumps({"access_token": "plain-trakt"}), encoding="utf-8"
    )
    runtime.user_mgr.get_tokens_file("johndoe", "simkl").write_text(
        json.dumps({"access_token": "plain-simkl", "user": "johndoe"}), encoding="utf-8"
    )
    runtime.user_mgr.get_tokens_file("johndoe", "anilist").write_text(
        json.dumps({"access_token": "plain-ani", "user_name": "johndoe"}), encoding="utf-8"
    )
    runtime.user_mgr.get_tokens_file("johndoe", "mal").write_text(
        json.dumps({"access_token": "plain-mal", "user_name": "johndoe"}), encoding="utf-8"
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        login = await client.post("/api/account/login", json={"username": "john.doe", "password": "synthetic-password"})
        assert login.status_code == 200
        csrf = {"x-csrf-token": client.cookies.get("csrf_token")}

        # john.doe sees disconnected status for all own trackers and cannot query johndoe or default
        assert (await client.get("/api/trakt/status")).json()["authenticated"] is False
        assert (await client.get("/api/simkl/status")).json()["authenticated"] is False
        assert (await client.get("/api/anilist/status")).json()["authenticated"] is False
        assert (await client.get("/api/mal/status")).json()["authenticated"] is False

        for target in ("johndoe", "default", ".."):
            assert (await client.get(f"/api/trakt/status?user={target}")).status_code == 403
            assert (await client.post(f"/api/trakt/disconnect?user={target}", headers=csrf)).status_code == 403
            simkl_poll = await client.post("/api/simkl/poll", json={"user_code": "CODE", "user": target}, headers=csrf)
            assert simkl_poll.status_code == 403

        # Conflicting query & body user rejected with 400
        assert (
            await client.post(
                "/api/anilist/token?user=john.doe",
                json={"token": "tok", "user": "johndoe"},
                headers=csrf,
            )
        ).status_code == 400

        # Disconnecting john.doe leaves johndoe's and primary's credentials untouched
        assert (await client.post("/api/trakt/disconnect", headers=csrf)).status_code == 200
        assert (await client.post("/api/simkl/disconnect", headers=csrf)).status_code == 200
        assert (await client.post("/api/anilist/disconnect", headers=csrf)).status_code == 200
        assert (await client.post("/api/mal/disconnect", headers=csrf)).status_code == 200
        assert runtime.user_mgr.get_tokens_file("johndoe", "trakt").exists()
        assert runtime.user_mgr.get_tokens_file("johndoe", "simkl").exists()
        assert runtime.trakt.is_authenticated()

        # Ambiguous legacy token inventory & explicit admin reassignment
        auth.create_account("john-doe", "synthetic-password", role="member")
        # Remove johndoe account only from auth list via a second conflict (alice.smith vs alice-smith)
        auth.create_account("alice.smith", "synthetic-password", role="member")
        auth.create_account("alice-smith", "synthetic-password", role="member")
        ambiguous_file = tmp_path / "tokens" / "alicesmith_tokens.json"
        ambiguous_file.write_text(json.dumps({"access_token": "alice-trakt"}), encoding="utf-8")

        admin_headers = {"x-webhook-secret": "phase1a-admin-secret"}
        assert (await client.get("/api/admin/tokens/legacy")).status_code == 401
        inv = await client.get("/api/admin/tokens/legacy", headers=admin_headers)
        assert inv.status_code == 200
        assert any(item["filename"] == "alicesmith_tokens.json" for item in inv.json()["inventory"]["ambiguous"])

        bad_target = await client.post(
            "/api/admin/tokens/legacy/reassign",
            json={"filename": "alicesmith_tokens.json", "target_user": "default"},
            headers=admin_headers,
        )
        assert bad_target.status_code == 400
        assert ambiguous_file.exists()

        reassigned = await client.post(
            "/api/admin/tokens/legacy/reassign",
            json={"filename": "alicesmith_tokens.json", "target_user": "alice.smith"},
            headers=admin_headers,
        )
        assert reassigned.status_code == 200
        assert reassigned.json()["target_filename"] == "alice.smith_tokens.json"
        assert not ambiguous_file.exists()
        assert (tmp_path / "tokens" / "alice.smith_tokens.json").exists()


@pytest.mark.asyncio
async def test_default_username_is_reserved_and_legacy_default_account_can_recover(tmp_path, monkeypatch, runtime):
    accounts_file = tmp_path / "legacy_accounts.json"
    legacy_mgr = DashboardAuthManager(accounts_file)
    # Create an ordinary account first, then rewrite its stored username to legacy 'default'
    legacy_mgr.create_account("placeholder", "synthetic-password", role="member")
    payload = json.loads(accounts_file.read_text(encoding="utf-8"))
    payload["accounts"][0]["username"] = "default"
    accounts_file.write_text(json.dumps(payload), encoding="utf-8")

    auth = DashboardAuthManager(accounts_file)
    assert auth.get_account("default")["requires_rename"] is True
    with pytest.raises(ValueError, match="reserved"):
        auth.create_account("default", "synthetic-password", role="member")

    monkeypatch.setattr(runtime, "dashboard_auth_mgr", auth)
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "phase1a-admin-secret")
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.reverse_sync_mgr, "get_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.cloud_sync_mgr, "get_status", lambda: {})
    monkeypatch.setattr(runtime.arr_bridge, "get_ecosystem_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.arr_bridge, "get_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.multi_tracker, "get_status", AsyncMock(return_value={"trackers": {}}))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        # Admin cannot create a new 'default' account
        denied_create = await client.post(
            "/api/admin/accounts",
            headers={"x-webhook-secret": "phase1a-admin-secret"},
            json={"username": "default", "password": "synthetic-password", "role": "member"},
        )
        assert denied_create.status_code == 400

        # Pre-existing legacy 'default' member cannot access primary trackers or /auth
        login = await client.post("/api/account/login", json={"username": "default", "password": "synthetic-password"})
        assert login.status_code == 200
        csrf = {"x-csrf-token": client.cookies.get("csrf_token")}
        assert (await client.get("/api/trakt/status")).status_code == 403
        assert (await client.get("/api/simkl/status")).status_code == 403
        assert (await client.post("/api/trakt/disconnect", headers=csrf)).status_code == 403
        assert (await client.get("/auth")).status_code == 403
        dashboard = await client.get("/")
        assert dashboard.status_code == 200
        # Primary trackers remain hidden/unlinked for legacy 'default' member
        assert "Not Linked" in dashboard.text
        # Legacy 'default' member can still log out
        assert (await client.post("/api/account/logout", headers=csrf)).status_code == 200

        # Admin renames legacy 'default' account to 'alex'
        old_session = auth.authenticate("default", "synthetic-password")
        assert old_session is not None
        renamed = await client.patch(
            "/api/admin/accounts/default",
            headers={"x-webhook-secret": "phase1a-admin-secret"},
            json={"new_username": "alex"},
        )
        assert renamed.status_code == 200
        assert renamed.json()["account"]["username"] == "alex"
        assert "requires_rename" not in renamed.json()["account"]
        assert auth.resolve_session(old_session.session_token) is None

        # Recovered 'alex' account logs in and accesses its own isolated tracker profile
        alex_login = await client.post(
            "/api/account/login", json={"username": "alex", "password": "synthetic-password"}
        )
        assert alex_login.status_code == 200
        alex_status = await client.get("/api/trakt/status")
        assert alex_status.status_code == 200
        assert alex_status.json()["authenticated"] is False


@pytest.mark.asyncio
async def test_member_login_and_logout_clear_legacy_admin_and_align_csrf(tmp_path, monkeypatch, runtime):
    auth = DashboardAuthManager(tmp_path / "accounts.json")
    auth.create_account("casey", "synthetic-password", role="member")
    auth.create_account("adminuser", "synthetic-password", role="admin")
    monkeypatch.setattr(runtime, "dashboard_auth_mgr", auth)
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "phase1a-admin-secret")
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    runtime._failed_unlock_attempts.clear()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        # 1. Unlock legacy admin first
        unlock = await client.post("/api/admin/unlock", json={"token": "phase1a-admin-secret"})
        assert unlock.status_code == 200
        assert client.cookies.get("admin_token") == "phase1a-admin-secret"

        # 2. Log in as a member in the same browser/client: admin_token must be cleared
        login = await client.post("/api/account/login", json={"username": "casey", "password": "synthetic-password"})
        assert login.status_code == 200
        assert "admin_token=" in login.headers.get("set-cookie", "")
        assert (await client.get("/api/account/me")).json() == {
            "username": "casey",
            "role": "member",
            "source": "local_account",
        }
        assert (await client.get("/api/health/recovery")).status_code == 401

        # 3. Even if a stale admin_token cookie is resent alongside member dashboard_session,
        #    principal and admin checks resolve strictly to member.
        dual_cookie_header = {
            "cookie": (
                f"admin_token=phase1a-admin-secret; "
                f"dashboard_session={client.cookies.get('dashboard_session')}; "
                f"csrf_token={client.cookies.get('csrf_token')}"
            )
        }
        assert (await client.get("/api/account/me", headers=dual_cookie_header)).json()["role"] == "member"
        assert (await client.get("/api/health/recovery", headers=dual_cookie_header)).status_code == 401

        # 4. Logout requires CSRF and deletes dashboard_session, admin_token, and csrf_token
        assert (await client.post("/api/account/logout")).status_code == 403
        csrf_header = {"x-csrf-token": client.cookies.get("csrf_token")}
        logout = await client.post("/api/account/logout", headers=csrf_header)
        assert logout.status_code == 200
        set_cookies = ",".join(logout.headers.get_list("set-cookie"))
        assert "dashboard_session=" in set_cookies
        assert "admin_token=" in set_cookies
        assert "csrf_token=" in set_cookies
        assert (await client.get("/api/account/me")).status_code == 401
        assert (await client.get("/api/health/recovery")).status_code == 401

        # 5. Local admin session also gets 403 on missing CSRF across require_dashboard_permission
        admin_login = await client.post(
            "/api/account/login", json={"username": "adminuser", "password": "synthetic-password"}
        )
        assert admin_login.status_code == 200
        assert (await client.post("/api/trakt/disconnect")).status_code == 403

        # 6. When WEBHOOK_SECRET is unset and ALLOW_OPEN_ADMIN is False, both helpers deny access
        with patch.object(runtime.Config, "WEBHOOK_SECRET", ""):
            assert (await client.get("/api/account/me")).status_code == 401
            assert (await client.get("/api/health/recovery")).status_code == 401


@pytest.mark.asyncio
async def test_queue_delivery_rejects_reserved_or_traversal_household_targets_and_isolates_dots(tmp_path):
    cfg = _make_isolated_config(tmp_path)
    (tmp_path / "data" / "tokens").mkdir(parents=True, exist_ok=True)
    primary_trakt = TraktClient(config=cfg, tokens_file=cfg.TRAKT_TOKENS_FILE)
    primary_trakt.save_tokens({"access_token": "primary-trakt"})
    primary_simkl = MagicMock()
    primary_simkl.tokens_file = cfg.SIMKL_TOKENS_FILE
    primary_simkl.is_enabled.return_value = True
    primary_simkl.is_authenticated.return_value = True
    primary_simkl.sync_history = AsyncMock(return_value={"status": "success"})

    mgr = UserClientManager(config=cfg, default_client=primary_trakt, tokens_dir=tmp_path / "data" / "tokens")
    mgr.get_tokens_file("johndoe", "trakt").write_text(json.dumps({"access_token": "plain-tok"}), encoding="utf-8")

    queue = QueueManager(tmp_path / "data" / "queue.db")
    media = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="Sample Film", progress=95)
    bad_trakt = queue.enqueue(
        "sync_history",
        {"movies": [{"title": "Sample Film"}]},
        username="default",
        eligibility_media=media,
        household=True,
    )
    bad_simkl = queue.enqueue(
        "simkl_sync_history",
        {"media": media.model_dump(mode="json"), "watched_at": "2026-12-13T00:00:00+00:00"},
        username="default",
        eligibility_media=media,
        household=True,
    )
    bad_traversal = queue.enqueue(
        "sync_history",
        {"movies": [{"title": "Sample Film"}]},
        username="..",
        eligibility_media=media,
        household=True,
    )
    dotted_id = queue.enqueue(
        "sync_history",
        {"movies": [{"title": "Sample Film"}]},
        username="john.doe",
        eligibility_media=media,
        household=True,
    )

    with patch.object(primary_trakt, "sync_history", new_callable=AsyncMock) as primary_send:
        result = await process_queue(primary_trakt, queue, user_mgr=mgr, simkl_client=primary_simkl)

    assert result == {"processed": 0, "succeeded": 0, "failed": 3}
    primary_send.assert_not_awaited()
    primary_simkl.sync_history.assert_not_awaited()
    assert queue.get_item(bad_trakt)["status"] == "failed"
    assert queue.get_item(bad_simkl)["status"] == "failed"
    assert queue.get_item(bad_traversal)["status"] == "failed"
    # john.doe remains pending waiting for its own credentials; never reads johndoe_tokens.json
    assert queue.get_item(dotted_id)["status"] == "pending"


@pytest.mark.asyncio
async def test_account_rename_preserves_bound_incognito_pause(runtime, monkeypatch):
    secret = "fixture-admin-key"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    auth = runtime.dashboard_auth_mgr
    auth.create_account("original-viewer", "synthetic-password")
    source = ("jellyfin", "fixture-instance", "fixture-account")
    auth.bind_media_account("original-viewer", *source)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        credentials = {"username": "original-viewer", "password": "synthetic-password"}
        login = await client.post("/api/account/login", json=credentials)
        paused = await client.post(
            "/api/incognito/personal/enable", json={}, headers={"x-csrf-token": login.json()["csrf_token"]}
        )
        assert paused.status_code == 200
        renamed = await client.patch(
            "/api/admin/accounts/original-viewer",
            json={"new_username": "renamed-viewer"},
            headers={"x-webhook-secret": secret},
        )
        assert renamed.status_code == 200
        assert auth.resolve_media_owner(*source) == "original-viewer"
        auth.reload_accounts()
        assert auth.resolve_media_owner(*source) == "original-viewer"

        login = await client.post("/api/account/login", json={**credentials, "username": "renamed-viewer"})
        personal = await client.get("/api/incognito/personal/status")
        assert personal.json()["active"] is True

        with pytest.raises(ValueError, match="retired"):
            auth.create_account("original-viewer", "new-password")
        auth.create_account("replacement-viewer", "new-password")
        with pytest.raises(ValueError, match="retired"):
            auth.update_account("replacement-viewer", new_username="original-viewer")
        resumed = await client.post(
            "/api/incognito/personal/disable", headers={"x-csrf-token": login.json()["csrf_token"]}
        )
        assert resumed.status_code == 200
        assert runtime.incognito_mgr.personal_status("original-viewer").personal_pause is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tracker", ["trakt", "simkl"])
async def test_queue_token_lookup_error_does_not_abort_other_deliveries(tmp_path, tracker):
    cfg = _make_isolated_config(tmp_path)
    queue = QueueManager(tmp_path / "queue.db")
    primary = MagicMock()
    primary.is_authenticated.return_value = True
    primary.sync_history = AsyncMock(return_value={"added": {"movies": 1}})
    mgr = UserClientManager(config=cfg, tokens_dir=tmp_path / "tokens")
    mgr.get_tokens_file("partner", tracker).symlink_to(tmp_path / "missing-local-token")
    media = ParsedMedia(
        event="media.scrobble", username="viewer", media_type="movie", title="Fixture film", progress=95
    )
    if tracker == "simkl":
        bad = queue.enqueue(
            "simkl_sync_history",
            {"media": media.model_dump(mode="json")},
            username="partner",
            eligibility_media=media,
            household=True,
        )
    else:
        bad = queue.enqueue(
            "sync_history",
            {"movies": [{"title": "Fixture film"}]},
            username="partner",
            eligibility_media=media,
            household=True,
        )
    queue.enqueue("sync_history", {"movies": [{"title": "Another fixture film"}]})
    summary = await process_queue(primary, queue, user_mgr=mgr)
    assert summary["failed"] == 1
    assert summary["succeeded"] == 1
    assert queue.get_item(bad)["status"] == "failed"


def test_retired_username_stays_reserved_after_account_deletion_and_reload(tmp_path):
    path = tmp_path / "accounts.json"
    auth = DashboardAuthManager(path)
    auth.create_account("original-viewer", "synthetic-password")
    auth.update_account("original-viewer", new_username="renamed-viewer")
    assert auth.delete_account("renamed-viewer")
    auth = DashboardAuthManager(path)
    for username in ("original-viewer", "renamed-viewer"):
        with pytest.raises(ValueError, match="retired"):
            auth.create_account(username, "synthetic-password")

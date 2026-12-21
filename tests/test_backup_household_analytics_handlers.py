"""Direct unit tests for extracted backup, household, analytics, and auth handlers."""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import re
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException, Request

from app.routes import analytics, backups, dashboard, household
from app.routes.analytics import AnalyticsHandlers
from app.routes.backups import BackupHandlers
from app.routes.dashboard import AuthPageHandlers
from app.routes.household import (
    AddDeviceRequest,
    AddShowRequest,
    CowatchSessionOverrideRequest,
    CowatchSettingsRequest,
    CowatchSyncRequest,
    HouseholdHandlers,
    HouseholdRuleRequest,
)
from app.services.auth_templates import (
    AUTH_LOCKED_HTML,
    TEMPLATES_DIR,
    render_anilist_auth_page,
    render_dashboard_login_page,
    render_mal_auth_page,
    render_simkl_auth_page,
    render_trakt_auth_page,
)
from app.services.backup_manager import (
    BACKUP_FORMAT_VERSION,
    MAX_BACKUP_ARCHIVE_BYTES,
    MAX_BACKUP_ENTRIES,
    MAX_BACKUP_UNCOMPRESSED_BYTES,
    BackupManager,
)
from app.services.dashboard_auth_manager import DashboardPrincipal
from tests.test_composition import owned_config
from tests.test_media_events import events as events  # noqa: F401


def _make_request(*, demo: bool = False) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "query_string": b"demo=true" if demo else b"",
            "headers": [],
        }
    )


def _make_backup_manager(events, tmp_path, **overrides) -> BackupManager:  # noqa: F811
    services, processor = events.services, events.processor
    config = owned_config(tmp_path)
    config.BACKUP_RETENTION_COUNT = 2
    values: dict[str, object] = {
        "config": config,
        "settings_mgr": services.settings,
        "incognito_mgr": services.incognito,
        "queue_mgr": services.queue,
        "cowatch_mgr": services.household,
        "household_mgr": services.household,
        "watch_list_mgr": services.watch_lists,
        "automation_rules_mgr": services.automation_rules,
        "dashboard_auth_mgr": services.auth,
        "user_mgr": services.users,
        "letterboxd": services.trackers.letterboxd,
        "cross_tracker_sync": services.cross_sync,
        "reverse_sync_mgr": services.reconciliation,
        "reverse_sync_config_updated": asyncio.Event(),
        "arr_bridge": services.acquisition,
        "cloud_sync_mgr": services.cloud_sync,
        "log_mgr": services.logs,
        "trakt": services.trackers.trakt,
        "simkl": services.trackers.simkl,
        "anilist": services.trackers.anilist,
        "mal": services.trackers.mal,
        "tmdb": services.trackers.tmdb,
        "scrobble_stats": {"total": 1},
        "events_file": tmp_path / "events.json",
        "stats_file": tmp_path / "stats.json",
        "app_version": "4.0.0",
        "logger": processor.logger,
        "now": lambda tz=None: datetime.datetime.fromtimestamp(1_700_000_000, tz=tz),
        "load_scrobble_stats": lambda: {"total": 0},
        "reload_recent_events_in_place": Mock(),
        "invalidate_arr_acquisition_config_cache": Mock(),
        "set_diary_snapshot_expiry": Mock(),
        "refresh_diary_snapshot": Mock(),
    }
    values.update(overrides)
    return BackupManager(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize("module,match", [(backups, "backup"), (household, "household"), (analytics, "analytics")])
def test_extracted_routers_require_all_bindings(module, match):
    with pytest.raises(ValueError, match=f"Missing {match} route handlers"):
        module.create_router({})


def test_backup_manager_non_http_snapshot_build_and_retention(events, tmp_path):  # noqa: F811
    tick = [1_700_000_000]

    def advancing_now(tz=None):
        tick[0] += 1
        return datetime.datetime.fromtimestamp(tick[0], tz=tz)

    mgr = _make_backup_manager(events, tmp_path, now=advancing_now)
    zip_bytes, media_type, filename = mgr.build_backup_bytes()
    assert media_type == "application/zip"
    assert filename == "omniscrobble-backup-2023-11-14.zip"
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        assert "manifest.json" in zf.namelist()
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["format_version"] == BACKUP_FORMAT_VERSION

    first = mgr.create_snapshot()
    second = mgr.create_snapshot()
    third = mgr.create_snapshot()
    assert first["retention_count"] == 2
    assert second["retained"] == 2
    assert third["retained"] == 2
    listing = mgr.list_snapshots()
    assert listing["retention_count"] == 2
    assert len(listing["snapshots"]) == 2
    assert third["created"] in {snap["filename"] for snap in listing["snapshots"]}


@pytest.mark.asyncio
async def test_backup_handlers_enforce_admin_and_header_passphrase(events, tmp_path):  # noqa: F811
    mgr = _make_backup_manager(events, tmp_path)
    is_admin = Mock(return_value=False)
    handler = BackupHandlers(backup_mgr=mgr, is_admin_request=is_admin)

    for call in (
        lambda: handler.export_backup(_make_request()),
        lambda: handler.list_backup_snapshots(_make_request()),
        lambda: handler.create_backup_snapshot(_make_request()),
        lambda: handler.preview_backup_restore(_make_request()),
        lambda: handler.import_backup(_make_request()),
    ):
        with pytest.raises(HTTPException) as exc:
            await call()
        assert exc.value.status_code == 401

    is_admin.return_value = True
    req_with_query = Request(
        {"type": "http", "method": "GET", "path": "/api/backup", "query_string": b"passphrase=bad", "headers": []}
    )
    with pytest.raises(HTTPException) as exc:
        await handler.export_backup(req_with_query)
    assert exc.value.status_code == 400
    assert "X-Backup-Passphrase" in exc.value.detail

    snapshot_with_query = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/backup/snapshots",
            "query_string": b"passphrase=bad",
            "headers": [],
        }
    )
    with pytest.raises(HTTPException) as exc:
        await handler.create_backup_snapshot(snapshot_with_query)
    assert exc.value.status_code == 400
    assert "X-Backup-Passphrase" in exc.value.detail

    snapshot = await handler.create_backup_snapshot(_make_request())
    assert snapshot["created"].startswith("omniscrobble-backup-")


def test_household_handlers_isolate_public_and_validate_rules():
    cowatch_mgr = Mock()
    cowatch_mgr.get_status.return_value = {
        "co_watch_user": "secret_partner",
        "enabled": True,
        "shows": ["Show A"],
        "co_watch_players": ["Living Room"],
    }
    household_mgr = Mock()
    household_mgr.get_rules.return_value = [{"id": "r1", "enabled": True, "targets": ["secret_partner"]}]
    household_mgr.add_rule.return_value = {"id": "r1", "name": "Rule", "targets": ["alice"]}
    user_mgr = Mock()
    user_mgr.list_configured_users.return_value = ["secret_partner"]
    is_admin = Mock(return_value=False)

    h = HouseholdHandlers(
        config=SimpleNamespace(CO_WATCH_USER="secret_partner"),  # type: ignore[arg-type]
        cowatch_mgr=cowatch_mgr,
        household_mgr=household_mgr,
        user_mgr=user_mgr,
        demo_mgr=Mock(),
        sonarr=Mock(is_configured=False),
        playback_mgr=Mock(),
        queue_mgr=Mock(),
        multi_tracker=Mock(),
        is_admin_request=is_admin,
        mask_username=Mock(return_value="s***"),
        is_temporary_error=Mock(return_value=False),
    )

    public_details = h.get_cowatch_details(_make_request())
    assert public_details["status"]["co_watch_user"] == "●●●●●●●●"
    assert public_details["configured_users"] == []
    assert h.get_household_rules(_make_request()) == {"status": "ok", "rules": [{"enabled": True, "targets": []}]}

    with pytest.raises(HTTPException) as exc:
        h.add_cowatch_show(AddShowRequest(show="Show B"), _make_request())
    assert exc.value.status_code == 401

    is_admin.return_value = True
    with pytest.raises(HTTPException) as exc:
        h.save_household_rule(HouseholdRuleRequest(name="Bad", targets=["   "]), _make_request())
    assert exc.value.status_code == 400
    saved = h.save_household_rule(HouseholdRuleRequest(name="Rule", targets=[" Alice "]), _make_request())
    assert saved["rule"]["targets"] == ["alice"]


@pytest.mark.asyncio
async def test_analytics_handlers_enforce_dates_and_csv_neutralization():
    analytics_mgr = Mock()
    analytics_mgr.get_summary.return_value = {"total": 3, "formula": "=1+1"}
    analytics_mgr.get_activity_export_rows.return_value = [
        {"operation_id": "op1", "title": "=CMD()", "media_type": "movie"}
    ]
    is_admin = Mock(return_value=False)
    principal = Mock(return_value=DashboardPrincipal("member1", "member", "local_account"))
    h = AnalyticsHandlers(
        config=SimpleNamespace(PLEX_ALLOWED_USERS=["member1"]),  # type: ignore[arg-type]
        analytics_mgr=analytics_mgr,
        get_dashboard_principal=principal,
        is_admin_request=is_admin,
        now=lambda tz=None: datetime.datetime(2026, 12, 16, tzinfo=tz),
    )

    summary = await h.get_analytics_summary(_make_request(), period="month")
    assert summary["total"] == 3
    assert analytics_mgr.get_summary.call_args.kwargs["profile_username"] == "member1"

    with pytest.raises(HTTPException) as exc:
        await h.get_analytics_summary(_make_request(), start_date="2026-12-20", end_date="2026-12-01")
    assert exc.value.status_code == 400

    with pytest.raises(HTTPException) as exc:
        await h.export_analytics(_make_request())
    assert exc.value.status_code == 401

    is_admin.return_value = True
    csv_resp = await h.export_analytics(_make_request(), format="csv", kind="activity")
    assert "',=CMD()" not in csv_resp.body.decode("utf-8")
    assert "'=CMD()" in csv_resp.body.decode("utf-8")


@pytest.mark.asyncio
async def test_consolidated_auth_templates_and_handlers_share_csrf_and_xss_controls():
    assert (TEMPLATES_DIR / "auth_base.html").is_file()
    assert (TEMPLATES_DIR / "auth.html").is_file()
    assert (TEMPLATES_DIR / "auth_locked.html").is_file()
    for removed in ("auth_simkl.html", "auth_anilist.html", "auth_mal.html"):
        assert not (TEMPLATES_DIR / removed).exists()

    xss = '<script>alert("x")</script>'
    pages = [
        render_trakt_auth_page(target_uname=None, already_connected=True, default_username=xss),
        render_simkl_auth_page(already_connected=True, user_name=xss),
        render_anilist_auth_page(already_connected=True, user_name=xss),
        render_mal_auth_page(already_connected=True, user_name=xss),
    ]
    for page in pages:
        assert "{{" not in page
        assert xss not in page
        assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in page
        assert "x-csrf-token" in page
        assert "escapeHtml" in page
        scripts = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
        assert len(scripts) == 1
        assert scripts[0].count("{") == scripts[0].count("}")

    simkl_partner = render_simkl_auth_page(already_connected=True, user_name=xss, target_uname="partner")
    assert 'const targetUser = "partner";' in simkl_partner
    assert "window.location.search" not in simkl_partner
    assert "Authorization for @partner" in simkl_partner

    # Single-pass placeholder substitution must not re-expand {{...}} inside usernames
    token_user = render_trakt_auth_page(target_uname=None, already_connected=True, default_username="{{P_DESC}}")
    assert "Currently linked to <strong>@{{P_DESC}}</strong>" in token_user

    login_html = render_dashboard_login_page()
    assert 'action="' not in login_html
    assert "/api/account/login" in login_html

    auth_handlers = AuthPageHandlers(
        user_mgr=Mock(),
        get_dashboard_principal=Mock(return_value=None),
        profile_for_request=Mock(return_value=None),
        get_cached_trakt_profile=AsyncMock(return_value=None),
        auth_locked_html=AUTH_LOCKED_HTML,
    )
    locked = await auth_handlers.auth_page(_make_request())
    assert locked.status_code == 401
    assert AUTH_LOCKED_HTML.replace("{{ROOT_PATH}}", "") in locked.body.decode("utf-8")


def test_runtime_preserves_extracted_compatibility_exports():
    import app.runtime as implementation

    assert implementation.BACKUP_FORMAT_VERSION == BACKUP_FORMAT_VERSION
    assert implementation.MAX_BACKUP_ENTRIES == MAX_BACKUP_ENTRIES
    assert implementation.MAX_BACKUP_ARCHIVE_BYTES == MAX_BACKUP_ARCHIVE_BYTES
    assert implementation.MAX_BACKUP_UNCOMPRESSED_BYTES == MAX_BACKUP_UNCOMPRESSED_BYTES
    assert implementation.AUTH_LOCKED_HTML == AUTH_LOCKED_HTML
    assert implementation.DashboardHandlers is dashboard.DashboardHandlers
    for cls in (
        AddShowRequest,
        CowatchSyncRequest,
        AddDeviceRequest,
        CowatchSettingsRequest,
        CowatchSessionOverrideRequest,
        HouseholdRuleRequest,
    ):
        assert getattr(implementation, cls.__name__) is cls

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.application import create_production_app
from app.services.keep_safe_sync import KeepSafeSyncManager
from app.services.settings_manager import SettingsManager
from tests.test_composition import owned_config


def test_settings_manager_persists_queue_safety_and_keep_safe_with_env_fallback(tmp_path):
    cfg = owned_config(tmp_path)
    cfg.QUEUE_STALLED_PENDING_MINUTES = 180
    cfg.QUEUE_SAFETY_CHECK_TIME = "02:30"
    cfg.QUEUE_SAFETY_CHECK_TIMEZONE = "America/Los_Angeles"
    cfg.KEEP_SAFE_ENABLED = False
    cfg.KEEP_SAFE_LABEL = "keep"
    cfg.KEEP_SAFE_SOURCE_TYPE = "trakt_list"
    cfg.KEEP_SAFE_LIST_SLUG = "env-keep"

    sm = SettingsManager(config=cfg)
    notifs = sm.get_notifications(mask=False)
    assert notifs["queue_stalled_pending_minutes"] == 180
    assert notifs["queue_safety_check_time"] == "02:30"
    assert notifs["queue_safety_check_timezone"] == "America/Los_Angeles"

    ks = sm.get_keep_safe_settings()
    assert ks["enabled"] is False
    assert ks["list_slug"] == "env-keep"

    sm.update_notifications(
        {
            "queue_stalled_pending_minutes": 90,
            "queue_safety_check_time": "3:15",
            "queue_safety_check_timezone": "UTC",
        }
    )
    updated_notifs = sm.get_notifications(mask=False)
    assert updated_notifs["queue_stalled_pending_minutes"] == 90
    assert updated_notifs["queue_safety_check_time"] == "03:15"

    sm.update_keep_safe_settings(
        {
            "enabled": True,
            "label": "pinned",
            "source_type": "simkl_watchlist",
            "sync_time": "2:45",
            "sync_timezone": "America/Los_Angeles",
        }
    )
    reloaded = SettingsManager(config=cfg)
    assert reloaded.get_keep_safe_settings()["enabled"] is True
    assert reloaded.get_keep_safe_settings()["label"] == "pinned"
    assert reloaded.get_keep_safe_settings()["source_type"] == "simkl_watchlist"
    assert reloaded.get_keep_safe_settings()["sync_time"] == "02:45"

    with pytest.raises(ValueError, match="HH:MM"):
        sm.update_notifications({"queue_safety_check_time": "25:99"})
    with pytest.raises(ValueError, match="Invalid IANA timezone"):
        sm.update_notifications({"queue_safety_check_timezone": "Mars/Phobos"})
    with pytest.raises(ValueError, match="https://"):
        sm.update_keep_safe_settings({"mdblist_url": "http://example.com/list.json"})
    with pytest.raises(ValueError, match="Invalid IANA timezone"):
        sm.update_keep_safe_settings({"sync_timezone": "Mars/Phobos"})


@pytest.mark.asyncio
async def test_keep_safe_sync_manager_prefers_settings_manager_overrides(tmp_path):
    cfg = owned_config(tmp_path)
    cfg.KEEP_SAFE_ENABLED = False
    cfg.KEEP_SAFE_LABEL = "keep"
    sm = SettingsManager(config=cfg)
    sm.update_keep_safe_settings(
        {
            "enabled": True,
            "label": "protect",
            "source_type": "trakt_list",
            "list_slug": "my-list",
        }
    )
    plex = AsyncMock()
    plex.is_configured = MagicMock(return_value=True)
    plex.get_library_sections.return_value = [{"key": "1", "type": "show"}]
    plex.get_shows.return_value = [
        {"rating_key": "5", "title": "Show", "year": 2024, "ids": {"tvdb": "1"}, "labels": []}
    ]
    plex.update_show_labels.return_value = True
    trakt = AsyncMock()
    trakt.get_list_items.return_value = [{"show": {"title": "Show", "year": 2024, "ids": {"tvdb": 1}}}]

    mgr = KeepSafeSyncManager(cfg, plex_client=plex, trakt_client=trakt, settings_mgr=sm)
    assert mgr.is_enabled() is True
    res = await mgr.run_sync()
    assert res["status"] == "ok"
    assert res["label"] == "protect"
    assert res["added"] == 1
    plex.update_show_labels.assert_awaited_once_with("1", "5", ["protect"])


@pytest.mark.asyncio
async def test_keep_safe_sync_endpoint_and_dynamic_health_details(tmp_path):
    cfg = owned_config(tmp_path)
    cfg.WEBHOOK_SECRET = "admin-secret"
    cfg.QUEUE_STALLED_PENDING_MINUTES = 120
    now = [1_700_000_000.0]
    app = create_production_app(cfg, version="4.5.0", clock=lambda: now[0])
    runtime = app.state.runtime
    runtime.settings_mgr.update_notifications({"queue_stalled_pending_minutes": 30})
    now[0] = 1_700_000_000.0 - 2400  # 40 min old -> stale under 30m override, not under 120m env
    runtime.queue_mgr.enqueue("sync_ratings", {"title": "Aged"}, status="pending")
    now[0] = 1_700_000_000.0

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.post("/api/keep-safe/sync")).status_code == 401
            demo = await client.post("/api/keep-safe/sync?demo=true")
            assert demo.status_code == 200
            assert demo.json()["status"] == "ok"

            headers = {"x-webhook-secret": "admin-secret"}
            sync_res = await client.post("/api/keep-safe/sync", headers=headers)
            assert sync_res.status_code == 200

            health = await client.get("/api/health/details", headers=headers)
            assert health.status_code == 200
            assert health.json()["queue"]["stale_pending_count"] == 1
    finally:
        await runtime.aclose()

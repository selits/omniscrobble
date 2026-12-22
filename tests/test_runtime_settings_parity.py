"""Unit and integration tests for Plan 03: Dashboard Runtime Settings Parity."""

from __future__ import annotations

import pytest

from tests.helpers import make_async_test_client


@pytest.mark.asyncio
async def test_runtime_settings_overrides_and_env_reset(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "rt-settings-secret")
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    monkeypatch.setattr(runtime.Config, "SCROBBLE_MODE", "scrobble")
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", ["alice"])
    monkeypatch.setattr(runtime.Config, "ALLOWED_LIBRARIES", ["Movies"])
    monkeypatch.setattr(runtime.Config, "ANIME_AUTO_DETECT", True)
    monkeypatch.setattr(runtime.Config, "BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS", 24)
    monkeypatch.setattr(runtime.Config, "ARR_WATCHLIST_INTERVAL", 0)
    monkeypatch.setattr(runtime.Config, "BACKUP_RETENTION_COUNT", 5)
    monkeypatch.setattr(runtime.Config, "MAX_EVENT_HISTORY", 100)

    admin_headers = {"x-webhook-secret": "rt-settings-secret"}

    async with make_async_test_client(runtime.app) as client:
        # Non-admin GET /api/settings must not leak allowed_users, allowed_libraries, or rules.
        pub = await client.get("/api/settings")
        assert pub.status_code == 200
        pub_settings = pub.json()["settings"]
        assert set(pub_settings.keys()) == {"servers", "trackers", "multi_server_mirroring"}

        # Admin reads defaults from .env/Config.
        res = await client.get("/api/settings", headers=admin_headers)
        assert res.status_code == 200
        s = res.json()["settings"]
        assert s["rules"]["scrobble_mode"] == "scrobble"
        assert s["rules"]["allowed_users"] == ["alice"]
        assert s["rules"]["allowed_libraries"] == ["Movies"]
        assert s["anime_auto_detect"] is True
        assert s["background_cloud_sync_interval_hours"] == 24
        assert s["arr"]["watchlist_interval_seconds"] == 0
        assert s["backup_retention_count"] == 5
        assert s["max_event_history"] == 100

        # Invalid scrobble_mode returns HTTP 422.
        bad = await client.post(
            "/api/settings",
            headers=admin_headers,
            json={"rules": {"scrobble_mode": "invalid_mode"}},
        )
        assert bad.status_code == 422

        # Live dashboard overrides apply immediately and clamp bounds.
        upd = await client.post(
            "/api/settings",
            headers=admin_headers,
            json={
                "rules": {
                    "scrobble_mode": "watched_only",
                    "allowed_users": ["bob", "carol"],
                    "allowed_libraries": ["TV Shows", "Anime"],
                },
                "anime_auto_detect": False,
                "background_cloud_sync_interval_hours": 12,
                "arr": {"watchlist_interval_seconds": 1800},
                "backup_retention_count": 999,  # clamped to 50
                "max_event_history": 25,
            },
        )
        assert upd.status_code == 200
        us = upd.json()["settings"]
        assert us["rules"]["scrobble_mode"] == "watched_only"
        assert us["rules"]["allowed_users"] == ["bob", "carol"]
        assert us["rules"]["allowed_libraries"] == ["TV Shows", "Anime"]
        assert us["anime_auto_detect"] is False
        assert us["background_cloud_sync_interval_hours"] == 12
        assert us["arr"]["watchlist_interval_seconds"] == 1800
        assert us["backup_retention_count"] == 50
        assert us["max_event_history"] == 25

        # Runtime getters & resized deque reflect new values without restart.
        assert runtime.settings_mgr.get_scrobble_mode() == "watched_only"
        assert runtime.settings_mgr.get_allowed_users() == ["bob", "carol"]
        assert runtime.settings_mgr.get_allowed_libraries() == ["TV Shows", "Anime"]
        assert runtime.settings_mgr.get_anime_auto_detect() is False
        assert runtime.settings_mgr.get_background_cloud_sync_interval_hours() == 12
        assert runtime.settings_mgr.get_arr_watchlist_interval() == 1800
        assert runtime.settings_mgr.get_backup_retention_count() == 50
        assert runtime.MAX_HISTORY == 25
        assert runtime.recent_events.maxlen == 25
        assert runtime.activity_delivery_mgr.events is runtime.recent_events
        assert runtime.get_backup_schedule_status()["retention_count"] == 50

        # Clearing overrides with null reverts cleanly to .env/Config defaults.
        reset = await client.post(
            "/api/settings",
            headers=admin_headers,
            json={
                "rules": {
                    "scrobble_mode": None,
                    "allowed_users": None,
                    "allowed_libraries": None,
                },
                "anime_auto_detect": None,
                "background_cloud_sync_interval_hours": None,
                "backup_retention_count": None,
                "max_event_history": None,
            },
        )
        assert reset.status_code == 200
        rs = reset.json()["settings"]
        assert rs["rules"]["scrobble_mode"] == "scrobble"
        assert rs["rules"]["allowed_users"] == ["alice"]
        assert rs["rules"]["allowed_libraries"] == ["Movies"]
        assert rs["anime_auto_detect"] is True
        assert rs["background_cloud_sync_interval_hours"] == 24
        assert rs["backup_retention_count"] == 5
        assert rs["max_event_history"] == 100
        assert runtime.MAX_HISTORY == 100
        assert runtime.recent_events.maxlen == 100

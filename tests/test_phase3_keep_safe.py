from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.config import Config
from app.services.keep_safe_sync import KeepSafeSyncManager


class _FakePlex:
    def __init__(self, shows):
        self.shows = shows
        self.updates: list[tuple[str, str, list[str]]] = []
        self.removed: list[list[str]] = []

    def is_configured(self) -> bool:
        return True

    async def get_library_sections(self):
        return [{"key": "2", "type": "show", "title": "TV Shows"}]

    async def get_shows(self, section_key: str):
        return list(self.shows)

    async def update_show_labels(
        self, section_key: str, rating_key: str, labels: list[str], *, removed_labels=None
    ) -> bool:
        self.updates.append((section_key, rating_key, list(labels)))
        self.removed.append(list(removed_labels) if removed_labels else [])
        return True


def _make_cfg(**overrides):
    class _Cfg(Config):
        KEEP_SAFE_ENABLED = True
        KEEP_SAFE_LABEL = "keep"
        KEEP_SAFE_SOURCE_TYPE = "trakt_list"
        KEEP_SAFE_LIST_SLUG = "keep-shows"
        KEEP_SAFE_LIST_USERNAME = "me"
        KEEP_SAFE_MDBLIST_URL = ""

    for k, v in overrides.items():
        setattr(_Cfg, k, v)
    return _Cfg


@pytest.mark.asyncio
async def test_keep_safe_sync_preserves_existing_labels_and_removes_stale():
    plex = _FakePlex(
        [
            {
                "rating_key": "10",
                "title": "Keep Me",
                "year": 2022,
                "ids": {"tvdb": "12345"},
                "labels": ["favorite"],
            },
            {
                "rating_key": "20",
                "title": "Old Show",
                "year": 2019,
                "ids": {"tvdb": "99999"},
                "labels": ["archive", "keep"],
            },
        ]
    )
    trakt = AsyncMock()
    trakt.get_list_items.return_value = [{"show": {"title": "Keep Me", "year": 2022, "ids": {"tvdb": 12345}}}]
    mgr = KeepSafeSyncManager(_make_cfg(), plex_client=plex, trakt_client=trakt)

    result = await mgr.run_sync()
    assert result["status"] == "ok"
    assert result["added"] == 1
    assert result["removed"] == 1
    assert ("2", "10", ["favorite", "keep"]) in plex.updates
    assert ("2", "20", ["archive"]) in plex.updates


@pytest.mark.asyncio
async def test_keep_safe_sync_aborts_on_error_and_empty_list():
    plex = _FakePlex(
        [{"rating_key": "20", "title": "Protected", "year": 2020, "ids": {"tvdb": "111"}, "labels": ["keep"]}]
    )
    trakt = AsyncMock()
    trakt.get_list_items.side_effect = RuntimeError("Upstream 503")
    mgr = KeepSafeSyncManager(_make_cfg(), plex_client=plex, trakt_client=trakt)

    err_res = await mgr.run_sync()
    assert err_res["status"] == "aborted"
    assert plex.updates == []

    trakt.get_list_items.side_effect = None
    trakt.get_list_items.return_value = []
    empty_res = await mgr.run_sync()
    assert empty_res["status"] == "aborted"
    assert plex.updates == []


@pytest.mark.asyncio
async def test_keep_safe_sync_supports_simkl_watchlist():
    plex = _FakePlex([{"rating_key": "30", "title": "Simkl Show", "year": 2024, "ids": {"tmdb": "555"}, "labels": []}])
    simkl = AsyncMock()
    simkl.get_watchlist.return_value = [{"show": {"title": "Simkl Show", "year": 2024, "ids": {"tmdb": "555"}}}]
    mgr = KeepSafeSyncManager(_make_cfg(KEEP_SAFE_SOURCE_TYPE="simkl_watchlist"), plex_client=plex, simkl_client=simkl)

    res = await mgr.run_sync()
    assert res["status"] == "ok"
    assert res["added"] == 1
    assert plex.updates == [("2", "30", ["keep"])]


@pytest.mark.asyncio
async def test_keep_safe_sync_passes_removed_labels_when_clearing_last_label():
    plex = _FakePlex(
        [
            {"rating_key": "10", "title": "Still Kept", "year": 2022, "ids": {"tvdb": "111"}, "labels": []},
            {"rating_key": "20", "title": "Only Keep", "year": 2020, "ids": {"tvdb": "222"}, "labels": ["keep"]},
        ]
    )
    trakt = AsyncMock()
    trakt.get_list_items.return_value = [{"show": {"title": "Still Kept", "year": 2022, "ids": {"tvdb": 111}}}]
    mgr = KeepSafeSyncManager(_make_cfg(), plex_client=plex, trakt_client=trakt)

    res = await mgr.run_sync()
    assert res["status"] == "ok"
    assert res["added"] == 1
    assert res["removed"] == 1
    assert plex.removed == [[], ["keep"]]


@pytest.mark.asyncio
async def test_keep_safe_sync_sanitizes_fetch_error_reason():
    plex = _FakePlex([])
    trakt = AsyncMock()
    trakt.get_list_items.side_effect = RuntimeError("GET https://example.test/list?token=supersecret failed")
    mgr = KeepSafeSyncManager(_make_cfg(), plex_client=plex, trakt_client=trakt)

    res = await mgr.run_sync()
    assert res["status"] == "aborted"
    assert "supersecret" not in res["reason"]

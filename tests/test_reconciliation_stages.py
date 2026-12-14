"""Contracts for preview eligibility and reconciliation execution."""

from unittest.mock import AsyncMock

import pytest

from app.services.server_reconciliation import TraktLibrary
from app.services.tracker_reconciliation import conflict_group, resolve_rating_conflicts
from tests.helpers import make_async_test_client


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidation", [None, "failed_refresh", "settings_change"])
async def test_preview_excludes_blocked_rows_and_keeps_its_own_snapshot(runtime, monkeypatch, invalidation):
    runtime.settings_mgr.set_server_enabled("plex", True)
    runtime.settings_mgr.set_tracker_enabled("trakt", False)
    eligible = {
        "id": "eligible",
        "server": "plex",
        "type": "movie",
        "title": "Eligible",
        "rating_key": "one",
        "ids": {"tmdb": 42},
        "duration_ms": 5_400_000,
        "action_recommended": "mark_plex_watched",
    }
    private = {**eligible, "id": "private", "duration_ms": 90_000}
    paused = {**eligible, "id": "paused", "action_recommended": "sync_to_trakt"}
    manager = runtime.reverse_sync_mgr
    monkeypatch.setattr(manager, "scan_discrepancies", AsyncMock(return_value=[eligible, private, paused]))
    write = AsyncMock(return_value=True)
    monkeypatch.setattr(manager.plex, "mark_as_watched", write)

    async with make_async_test_client(runtime.app) as client:
        preview = await client.post("/api/sync/reconcile/preview", json={"direction": "all"})
        assert preview.status_code == 200
        result = preview.json()
        assert [item["id"] for item in result["items"]] == ["eligible"]
        assert result["unresolved"][0] == {"reason": "Viewing held by the current media or occurrence policy."}
        assert result["unresolved"][1]["id"] == "paused"
        assert "match_confidence" not in eligible
        eligible["ids"]["tmdb"] = 123
        eligible["rating_key"] = "changed"
        write.assert_not_awaited()
        if invalidation == "failed_refresh":
            monkeypatch.undo()
            monkeypatch.setattr(manager.plex, "mark_as_watched", write)
            monkeypatch.setattr(manager.plex, "is_configured", lambda: True)
            monkeypatch.setattr(manager.get_trakt(), "is_authenticated", lambda: True)
            monkeypatch.setattr(manager, "_load_trakt_library", AsyncMock(side_effect=RuntimeError("read failed")))
            failed = await client.post("/api/sync/reconcile/preview", json={"server": "plex"})
            assert failed.status_code == 502
        elif invalidation == "settings_change":
            manager.update_config(plex_url="https://replacement.example.invalid")
        applied = await client.post("/api/sync/reconcile", json={"preview_id": result["preview_id"]})
        if invalidation:
            assert applied.status_code == 409
            write.assert_not_awaited()
        else:
            assert applied.json()["reconciled"] == 1
            write.assert_awaited_once_with("one")


@pytest.mark.asyncio
async def test_demo_preview_and_execution_leave_live_reconciliation_untouched(runtime):
    reverse = runtime.reverse_sync_mgr
    cross = runtime.cross_tracker_sync
    reverse._last_diff = [{"id": "live-server"}]
    cross._last_diff = [{"id": "live-tracker"}]
    progress = reverse._sync_progress.copy(), cross._sync_progress.copy()

    async with make_async_test_client(runtime.app) as client:
        preview = await client.post("/api/sync/reconcile/preview?demo=true", json={})
        assert preview.json()["total"] > 0
        attempted = await client.post("/api/sync/reconcile", json={"preview_id": preview.json()["preview_id"]})
        assert attempted.status_code == 409
        server_demo = await client.post("/api/sync/reconcile?demo=true", json={})
        assert server_demo.json()["status"] == "success"
        tracker_demo = await client.post("/api/cross-sync/execute?demo=true", json={})
        assert tracker_demo.json()["status"] == "completed"
    assert reverse._last_diff == [{"id": "live-server"}]
    assert cross._last_diff == [{"id": "live-tracker"}]
    assert (reverse._sync_progress, cross._sync_progress) == progress


@pytest.mark.asyncio
async def test_tracker_preview_and_worker_share_policy_and_recheck_after_delay(runtime, monkeypatch):
    manager = runtime.cross_tracker_sync
    base_row = {"sync_type": "rating", "media_type": "movie", "title": "Example", "source_rating": 8.0}
    first = {**base_row, "id": "first", "direction": "trakt_to_tmdb", "ids": {"tmdb": "1"}}
    second = {**base_row, "id": "second", "direction": "trakt_to_tmdb", "ids": {"tmdb": "2"}}
    blocked = {**base_row, "id": "blocked", "direction": "trakt_to_simkl", "ids": {"tmdb": "3"}}
    runtime.settings_mgr.set_tracker_enabled("simkl", False)
    manager._last_diff = [first, second, blocked]
    manager.scan_id = "fixture-scan"
    monkeypatch.setattr(manager, "scan_discrepancies", AsyncMock(return_value=manager._last_diff))
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(manager, "_tmdb_ratings_ready", lambda: True)
    write = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(manager.tmdb, "sync_rating", write)

    async def pause_during_delay(seconds):
        assert seconds == 0.05
        runtime.settings_mgr.set_tracker_enabled("tmdb", False)

    monkeypatch.setattr(manager, "_sleep", pause_during_delay)
    tasks = []
    monkeypatch.setattr(manager, "task_factory", tasks.append)
    async with make_async_test_client(runtime.app) as client:
        preview = await client.post("/api/cross-sync/scan")
        assert [item["id"] for item in preview.json()["diff"]] == ["first", "second"]
        started = await client.post(
            "/api/cross-sync/execute",
            json={"item_ids": ["first", "second"], "scan_id": preview.json()["scan_id"]},
        )
        assert started.json()["status"] == "started"
    await tasks[0]
    write.assert_awaited_once_with(media_type="movie", tmdb_id="1", rating=8.0)
    assert manager._sync_progress["skipped"] == 1
    assert [item["id"] for item in manager._last_diff] == ["second", "blocked"]


def test_tmdb_identity_key_does_not_conflate_simkl_and_tmdb_conflicts():
    shared = {
        "rating_conflict_key": "movie:tmdb:550",
        "sync_type": "rating",
        "trakt_rated_at": "2026-03-01T00:00:00Z",
    }
    simkl = {**shared, "id": "simkl", "direction": "simkl_to_trakt", "simkl_rated_at": "2026-03-02T00:00:00Z"}
    trakt_simkl = {**simkl, "id": "trakt-simkl", "direction": "trakt_to_simkl"}
    tmdb = {**shared, "id": "tmdb", "direction": "tmdb_to_trakt", "tmdb_rated_at": "2026-02-28T00:00:00Z"}
    trakt_tmdb = {**tmdb, "id": "trakt-tmdb", "direction": "trakt_to_tmdb"}
    rows = [trakt_simkl, simkl, trakt_tmdb, tmdb]

    resolved, skipped, error = resolve_rating_conflicts(rows, rows, "newest", allow_manual_skip=False)
    assert error is None and skipped == 0
    assert [item["id"] for item in resolved] == ["simkl", "trakt-tmdb"]
    assert conflict_group(simkl) != conflict_group(tmdb)


def test_server_episode_matching_prefers_external_keys_and_prioritizes_watched_state():
    library = TraktLibrary()
    library.add_history(
        [],
        [
            {
                "show": {"ids": {"tvdb": 19}, "title": "Renamed series"},
                "seasons": [{"number": 1, "episodes": [{"number": 1, "plays": 1}, {"number": 2, "plays": 0}]}],
            },
            {
                "show": {"ids": {"tvdb": 20}, "title": "Series"},
                "seasons": [{"number": 1, "episodes": [{"number": 1, "plays": 0}, {"number": 2, "plays": 1}]}],
            },
        ],
    )
    library.add_episode_ratings(
        [{"show": {"ids": {"tvdb": 19}}, "episode": {"season": 1, "number": number}, "rating": 9} for number in (1, 2)]
    )
    base = {"series_title": "Series", "season": 1, "series_ids": {"tvdb": 19}, "user_rating": 6.0}
    rows = [
        {**base, "rating_key": "one", "episode": 1},
        {**base, "rating_key": "two", "episode": 2},
        {**base, "rating_key": "incomplete"},
    ]
    differences = library.compare("jellyfin", "episode", rows, ratings=True)

    assert [(item["rating_key"], item["action_recommended"], item["trakt_rating"]) for item in differences] == [
        ("one", "mark_jellyfin_watched", 9),
        ("two", "sync_rating_to_jellyfin", 9),
    ]

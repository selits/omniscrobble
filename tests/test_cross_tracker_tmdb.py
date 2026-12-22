import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.clients.tmdb_client import TMDbClient
from app.services.cross_tracker_sync import CrossTrackerSyncManager
from app.services.tracker_reconciliation import compare_trakt_tmdb


def test_tmdb_rating_without_id_invalidates_snapshot():
    trakt = [{"movie": {"ids": {"tmdb": 42}}, "rating": 9}]
    with pytest.raises(RuntimeError, match="invalid media ID"):
        compare_trakt_tmdb(trakt, [{"rating": 6}], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["scan", "connection"])
async def test_cross_tracker_execute_rejects_stale_scan_or_connection(change):
    trakt = MagicMock(access_token="fixture-trakt")
    simkl = MagicMock(access_token="fixture-simkl", account_generation=1)
    action = {"id": "rating", "direction": "trakt_to_simkl"}
    manager = CrossTrackerSyncManager(trakt_client=trakt, simkl_client=simkl)
    manager._scan_trakt_simkl = AsyncMock(return_value=[action])

    assert await manager.scan_discrepancies() == [action]
    reviewed = manager.scan_id
    assert reviewed
    if change == "scan":
        await manager.scan_discrepancies(force=True)
    else:
        simkl.account_generation += 1

    result = await manager.execute_sync(item_ids=["rating"], scan_id=reviewed)
    assert result["status"] == "error"
    assert "Scan again" in result["message"]
    simkl.bulk_sync_ratings.assert_not_called()


@pytest.mark.asyncio
async def test_tmdb_rejects_short_final_page_with_advertised_total():
    client = TMDbClient(
        api_key="test",
        session_id="session",
        account_id="42",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={
                    "page": 1,
                    "total_pages": 1,
                    "total_results": 2,
                    "results": [{"id": 1, "rating": 8}],
                },
            )
        ),
    )
    try:
        with pytest.raises(RuntimeError, match="all advertised items"):
            await client.get_rated_items("movie")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_tmdb_rated_items_follows_pages_sequentially():
    requested_pages = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        requested_pages.append(page)
        return httpx.Response(
            200,
            json={
                "page": page,
                "total_pages": 2,
                "results": [{"id": page, "rating": page * 2}],
            },
        )

    client = TMDbClient(api_key="test", session_id="session", account_id="42", transport=httpx.MockTransport(handler))
    try:
        items = await client.get_rated_items("movie")
    finally:
        await client.close()

    assert requested_pages == [1, 2]
    assert [item["id"] for item in items] == [1, 2]


@pytest.mark.asyncio
async def test_tmdb_rated_items_stops_on_rate_limit():
    client = TMDbClient(
        api_key="test",
        session_id="session",
        account_id="42",
        transport=httpx.MockTransport(lambda request: httpx.Response(429)),
    )
    try:
        with pytest.raises(RuntimeError, match="HTTP 429"):
            await client.get_rated_items("tv")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_tmdb_rated_items_rejects_malformed_or_incomplete_pages():
    client = TMDbClient(
        api_key="test",
        session_id="session",
        account_id="42",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"page": 1, "total_pages": 2})),
    )
    try:
        with pytest.raises(RuntimeError, match="invalid page"):
            await client.get_rated_items("movie")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_failed_scope_refresh_invalidates_only_its_cached_actions():
    trakt = MagicMock()
    trakt.is_authenticated.return_value = True
    simkl = MagicMock()
    simkl.is_authenticated.return_value = True
    tmdb = MagicMock()
    tmdb.is_authenticated.return_value = True
    manager = CrossTrackerSyncManager(trakt_client=trakt, simkl_client=simkl, tmdb_client=tmdb)
    simkl_action = {"id": "simkl-action", "direction": "trakt_to_simkl"}
    tmdb_action = {"id": "tmdb-action", "direction": "tmdb_to_trakt"}
    manager._scan_trakt_simkl = AsyncMock(return_value=[simkl_action])
    manager._scan_trakt_tmdb_ratings = AsyncMock(return_value=[tmdb_action])

    assert await manager.scan_discrepancies(force=True) == [simkl_action, tmdb_action]
    manager._scan_trakt_simkl.side_effect = RuntimeError("Simkl read failed")
    with pytest.raises(RuntimeError, match="snapshots could not be read"):
        await manager.scan_discrepancies(force=True, require_fresh=True)

    assert manager._last_diff == [tmdb_action]


@pytest.mark.asyncio
async def test_tracker_batch_does_not_count_partial_upstream_results():
    trakt = MagicMock()
    trakt.sync_history = AsyncMock(
        return_value={
            "status": 200,
            "added": {"movies": 1},
            "not_found": {"movies": [{"ids": {"tmdb": 2}}]},
        }
    )
    simkl = MagicMock()
    simkl.bulk_sync_history = AsyncMock(
        return_value={
            "status": "success",
            "data": {"added": {"movies": 1}, "not_found": {"movies": [{"ids": {"tmdb": 2}}]}},
        }
    )
    manager = CrossTrackerSyncManager(trakt_client=trakt, simkl_client=simkl)
    batch = [
        {"id": "movie-1", "media_type": "movie", "title": "One", "ids": {"tmdb": "1"}},
        {"id": "movie-2", "media_type": "movie", "title": "Two", "ids": {"tmdb": "2"}},
    ]

    assert await manager._send_tracker_batch("trakt_to_simkl", "watched", batch) == "failed"
    assert await manager._send_tracker_batch("simkl_to_trakt", "watched", batch) == "failed"

    manager._last_diff = [{**item, "direction": "simkl_to_trakt", "sync_type": "watched"} for item in batch]
    trakt.sync_history.reset_mock()
    result = await manager.execute_sync(wait_for_completion=True)
    assert (result["success"], result["failed"]) == (0, 2)
    assert "Scan again" in result["message"]
    assert manager.get_provenance() == []
    await manager.execute_sync(wait_for_completion=True)
    trakt.sync_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_trakt_tmdb_scan_requires_exact_tmdb_ids_and_applies_selected_rating():
    trakt = MagicMock()
    trakt.is_authenticated.return_value = True
    trakt.get_ratings = AsyncMock(
        side_effect=[
            [
                {"movie": {"title": "Dune", "year": 2021, "ids": {"tmdb": 438631}}, "rating": 9},
                {"movie": {"title": "No shared ID", "year": 2020, "ids": {"imdb": "tt123"}}, "rating": 8},
            ],
            [{"show": {"title": "Severance", "year": 2022, "ids": {"tmdb": 95396}}, "rating": 8}],
        ]
    )
    tmdb = MagicMock()
    tmdb.is_authenticated.return_value = True
    tmdb.get_rated_items = AsyncMock(
        side_effect=[
            [{"id": 438631, "rating": 7}],
            [{"id": 95396, "rating": 8}],
        ]
    )
    tmdb.sync_rating = AsyncMock(return_value={"status": "success"})
    manager = CrossTrackerSyncManager(trakt_client=trakt, tmdb_client=tmdb)

    diff = await manager.scan_discrepancies(force=True)
    trakt_action = next(item for item in diff if item["direction"] == "trakt_to_tmdb")
    tmdb_action = next(item for item in diff if item["direction"] == "tmdb_to_trakt")
    assert trakt_action["source_of_truth"] == "trakt"
    assert trakt_action["match_confidence"] == "exact_tmdb_id"
    assert trakt_action["target_rating"] == 7
    assert tmdb_action["source_rating"] == 7

    result = await manager.execute_sync(item_ids=[trakt_action["id"]])
    assert result["status"] == "started"
    await asyncio.sleep(0.01)
    tmdb.sync_rating.assert_awaited_once_with(media_type="movie", tmdb_id="438631", rating=9.0)
    assert manager._sync_progress["success"] == 1


@pytest.mark.asyncio
async def test_tmdb_only_rating_can_be_applied_to_trakt():
    trakt = MagicMock()
    trakt.is_authenticated.return_value = True
    trakt.get_ratings = AsyncMock(side_effect=[[], []])
    trakt.sync_ratings = AsyncMock(return_value={"added": {"movies": 1}})
    tmdb = MagicMock()
    tmdb.is_authenticated.return_value = True
    tmdb.get_rated_items = AsyncMock(side_effect=[[{"id": 550, "title": "Fight Club", "rating": 8.5}], []])
    manager = CrossTrackerSyncManager(trakt_client=trakt, tmdb_client=tmdb)

    diff = await manager.scan_discrepancies(force=True)
    assert len(diff) == 1
    assert diff[0]["direction"] == "tmdb_to_trakt"
    assert diff[0]["ids"] == {"tmdb": "550"}
    result = await manager.execute_sync(item_ids=[diff[0]["id"]])
    assert result["status"] == "started"
    await asyncio.sleep(0.01)
    trakt.sync_ratings.assert_awaited_once_with(
        {
            "movies": [
                {
                    "title": "Fight Club",
                    "rating": 9,
                    "ids": {"tmdb": "550"},
                }
            ]
        }
    )


def test_rating_conflict_policies_never_apply_both_sides_of_one_mismatch():
    manager = CrossTrackerSyncManager()
    trakt_action = {
        "id": "trakt-side",
        "direction": "trakt_to_simkl",
        "sync_type": "rating",
        "rating_conflict_key": "movie:imdb:tt1",
        "trakt_rated_at": "2026-09-20T00:00:00Z",
        "simkl_rated_at": "2026-09-21T00:00:00Z",
    }
    simkl_action = {
        "id": "simkl-side",
        "direction": "simkl_to_trakt",
        "sync_type": "rating",
        "rating_conflict_key": "movie:imdb:tt1",
        "trakt_rated_at": "2026-09-20T00:00:00Z",
        "simkl_rated_at": "2026-09-21T00:00:00Z",
    }
    manager._last_diff = [trakt_action, simkl_action]

    manual_all, skipped, error = manager._resolve_rating_conflicts(
        [trakt_action, simkl_action],
        "manual",
        allow_manual_skip=True,
    )
    assert manual_all == []
    assert skipped == 1
    assert error is None

    manual_selected, _, error = manager._resolve_rating_conflicts(
        [trakt_action, simkl_action],
        "manual",
        allow_manual_skip=False,
    )
    assert manual_selected == [trakt_action, simkl_action]
    assert "Both directions" in error

    newest, _, error = manager._resolve_rating_conflicts(
        [trakt_action, simkl_action],
        "newest",
        allow_manual_skip=False,
    )
    assert [item["id"] for item in newest] == ["simkl-side"]
    assert error is None

    trakt_preferred, _, error = manager._resolve_rating_conflicts(
        [simkl_action],
        "trakt",
        allow_manual_skip=False,
    )
    assert [item["id"] for item in trakt_preferred] == ["trakt-side"]
    assert error is None


def test_newest_rating_policy_requires_both_timestamps():
    manager = CrossTrackerSyncManager()
    left = {"id": "left", "direction": "trakt_to_simkl", "sync_type": "rating", "rating_conflict_key": "k"}
    right = {"id": "right", "direction": "simkl_to_trakt", "sync_type": "rating", "rating_conflict_key": "k"}
    manager._last_diff = [left, right]
    _, _, error = manager._resolve_rating_conflicts([left, right], "newest", allow_manual_skip=False)
    assert "rated_at timestamps" in error


def test_tmdb_conflict_policy_selects_one_direction_by_source_or_timestamp():
    manager = CrossTrackerSyncManager()
    trakt_action = {
        "id": "trakt",
        "direction": "trakt_to_tmdb",
        "sync_type": "rating",
        "rating_conflict_key": "movie:tmdb:550",
        "trakt_rated_at": "2026-09-20T00:00:00Z",
        "tmdb_rated_at": "2026-09-21T00:00:00Z",
    }
    tmdb_action = {
        **trakt_action,
        "id": "tmdb",
        "direction": "tmdb_to_trakt",
    }
    manager._last_diff = [trakt_action, tmdb_action]

    preferred, _, error = manager._resolve_rating_conflicts([trakt_action], "tmdb", allow_manual_skip=False)
    assert [item["id"] for item in preferred] == ["tmdb"]
    assert error is None
    newest, _, error = manager._resolve_rating_conflicts([trakt_action, tmdb_action], "newest", allow_manual_skip=False)
    assert [item["id"] for item in newest] == ["tmdb"]
    assert error is None


def test_applied_rating_conflict_provenance_is_bounded_and_persistent(tmp_path):
    path = tmp_path / "cross_sync_provenance.json"
    manager = CrossTrackerSyncManager(provenance_file=path)
    manager._record_provenance(
        [
            {
                "id": "action-1",
                "rating_conflict_key": "movie:tmdb:550",
                "media_type": "movie",
                "title": "Fight Club",
                "year": 1999,
                "direction": "tmdb_to_trakt",
                "resolution_policy": "tmdb",
                "source_rating": 8.5,
            }
        ]
    )

    record = manager.get_provenance()[0]
    assert record["source"] == "tmdb"
    assert record["policy"] == "tmdb"
    assert record["rating"] == 8.5
    assert record["applied_at"]
    reloaded = CrossTrackerSyncManager(provenance_file=path)
    assert reloaded.get_provenance() == [record]


def test_applied_watched_history_import_provenance_is_persistent(tmp_path):
    path = tmp_path / "cross_sync_provenance.json"
    manager = CrossTrackerSyncManager(provenance_file=path, clock=lambda: 1_700_000_000.0)
    manager._record_provenance(
        [
            {
                "id": "diff_movie_s2t_tt1234567",
                "sync_type": "watched",
                "media_type": "movie",
                "title": "Imported Film",
                "year": 2024,
                "ids": {"imdb": "tt1234567"},
                "direction": "simkl_to_trakt",
                "watched_at": "2026-12-09T11:40:16Z",
            }
        ]
    )

    record = manager.get_provenance()[0]
    assert record["sync_type"] == "watched"
    assert record["source"] == "simkl"
    assert record["destination"] == "trakt"
    assert record["source_watched_at"] == "2026-12-09T11:40:16Z"
    assert record["applied_at"] == "2023-11-14T22:13:20+00:00"
    assert CrossTrackerSyncManager(provenance_file=path).get_provenance() == [record]


@pytest.mark.asyncio
async def test_successful_simkl_history_import_is_attributed_to_primary_trakt(tmp_path):
    path = tmp_path / "cross_sync_provenance.json"
    trakt = MagicMock()
    trakt.is_authenticated.return_value = True
    trakt.sync_history = AsyncMock(return_value={"added": {"movies": 1}})
    simkl = MagicMock()
    simkl.is_authenticated.return_value = True
    manager = CrossTrackerSyncManager(
        trakt_client=trakt,
        simkl_client=simkl,
        provenance_file=path,
        clock=lambda: 1_700_000_000.0,
    )
    manager._last_diff = [
        {
            "id": "diff_movie_s2t_tt1234567",
            "sync_type": "watched",
            "media_type": "movie",
            "title": "Imported Film",
            "year": 2024,
            "ids": {"imdb": "tt1234567"},
            "direction": "simkl_to_trakt",
            "watched_at": "2026-12-09T11:40:16Z",
        }
    ]

    result = await manager.execute_sync(
        item_ids=["diff_movie_s2t_tt1234567"], direction="simkl_to_trakt", wait_for_completion=True
    )

    assert result["success"] == 1
    trakt.sync_history.assert_awaited_once()
    record = CrossTrackerSyncManager(provenance_file=path).get_provenance()[0]
    assert record["source"] == "simkl"
    assert record["destination"] == "trakt"
    assert record["item_id"] == "diff_movie_s2t_tt1234567"

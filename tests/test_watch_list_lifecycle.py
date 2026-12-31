"""Tests for Watch List lifecycle automation (auto-remove, *Arr webhooks, and library import)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.clients.sonarr_client import parse_radarr_webhook, parse_sonarr_webhook
from app.plex_parser import ParsedMedia
from app.services.watch_list_lifecycle import WatchListLifecycle
from app.services.watch_list_manager import WatchListError, WatchListManager
from tests.helpers import _ensure_servers_enabled_for_tests, make_async_test_client  # noqa: F401

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


def test_watch_list_manager_lifecycle_defaults_and_overrides(tmp_path):
    mgr = WatchListManager(tmp_path / "watch_lists.json")
    wl = mgr.create_list("Queue", owner="admin")
    assert wl["auto_remove_on_finish"] == "inherit"
    assert wl["auto_remove_on_arr_delete"] == "inherit"
    assert wl["auto_add_from_arr"] == "none"

    assert WatchListManager.effective_auto_remove_on_finish(wl, False) is False
    assert WatchListManager.effective_auto_remove_on_finish(wl, True) is True

    updated = mgr.set_automation(
        wl["id"],
        auto_remove_on_finish="off",
        auto_remove_on_arr_delete="on",
        auto_add_from_arr="both",
    )
    assert updated["auto_remove_on_finish"] == "off"
    assert updated["auto_remove_on_arr_delete"] == "on"
    assert updated["auto_add_from_arr"] == "both"
    assert WatchListManager.effective_auto_remove_on_finish(updated, True) is False
    assert WatchListManager.effective_auto_remove_on_arr_delete(updated, False) is True

    with pytest.raises(WatchListError):
        mgr.set_automation(wl["id"], auto_remove_on_finish="maybe")
    with pytest.raises(WatchListError):
        mgr.set_automation(wl["id"], auto_add_from_arr="invalid")

    imported = mgr.preview_import(mgr.get_all())
    assert imported["lists"][0]["auto_remove_on_finish"] == "inherit"
    assert imported["lists"][0]["auto_remove_on_arr_delete"] == "inherit"
    assert imported["lists"][0]["auto_add_from_arr"] == "none"


def test_watch_list_manager_matching_and_id_conflict_safety(tmp_path):
    mgr = WatchListManager(tmp_path / "watch_lists.json")
    wl = mgr.create_list("Watch", owner="admin")
    mgr.add_item(
        wl["id"],
        {"title": "Dune", "media_type": "movie", "year": 2021, "ids": {"tmdb": 438631, "imdb": "tt1160419"}},
    )
    mgr.add_item(
        wl["id"],
        {"title": "Dune", "media_type": "movie", "year": 1984, "ids": {"tmdb": 841, "imdb": "tt0087182"}},
    )

    removed = mgr.remove_matching_items(
        {"movie"},
        title="Dune",
        year=2021,
        ids={"tmdb": 438631},
    )
    assert len(removed) == 1
    remaining = mgr.get_all()["lists"][0]["items"]
    assert len(remaining) == 1
    assert remaining[0]["year"] == 1984
    assert remaining[0]["position"] == 0

    added = mgr.add_item_to_matching_lists(
        {"title": "Dune (1984)", "media_type": "movie", "year": 1984, "ids": {"tmdb": 841}},
        list_predicate=lambda entry: entry["id"] == wl["id"],
    )
    assert added == []


def test_parse_arr_add_and_delete_webhooks():
    et, payload, parsed = parse_sonarr_webhook(
        {
            "eventType": "SeriesDelete",
            "series": {"title": "Andor", "year": 2022, "tvdbId": 393189, "tmdbId": 83867, "imdbId": "tt9253284"},
        }
    )
    assert et == "series_delete"
    assert payload is None
    assert parsed is not None
    assert parsed.event == "sonarr.series_delete"
    assert parsed.show_title == "Andor"
    assert parsed.show_year == 2022
    assert parsed.ids == {"tvdb": 393189, "tmdb": 83867, "imdb": "tt9253284"}

    et, _, parsed = parse_sonarr_webhook(
        {
            "eventType": "SeriesAdd",
            "series": {"title": "Frieren", "year": 2023, "seriesType": "anime", "tvdbId": 424536},
        }
    )
    assert et == "series_add"
    assert parsed is not None and parsed.event == "sonarr.series_add"

    et, _, parsed = parse_radarr_webhook(
        {
            "eventType": "MovieDelete",
            "movie": {"title": "Arrival", "year": 2016, "tmdbId": 329865, "imdbId": "tt2543164"},
        }
    )
    assert et == "movie_delete"
    assert parsed is not None and parsed.ids == {"tmdb": 329865, "imdb": "tt2543164"}

    et, _, parsed = parse_radarr_webhook(
        {"eventType": "MovieAdded", "movie": {"title": "Inception", "year": 2010, "tmdbId": 27205}}
    )
    assert et == "movie_add"
    assert parsed is not None and parsed.title == "Inception"

    # Malformed payloads should fail cleanly without raising.
    assert parse_sonarr_webhook({"eventType": "SeriesDelete", "series": None}) == ("invalid", None, None)
    assert parse_radarr_webhook({"eventType": "MovieDelete", "movie": None}) == ("invalid", None, None)
    et, _, parsed = parse_sonarr_webhook(
        {"eventType": "SeriesDelete", "series": {"title": "BadId", "tvdbId": "not-a-number"}}
    )
    assert et == "series_delete"
    assert parsed is not None and parsed.ids == {}


@pytest.mark.asyncio
async def test_lifecycle_completed_movie_respects_global_and_override(runtime):
    wl_inherit = runtime.watch_list_mgr.create_list("Inherit List", owner="admin")
    wl_off = runtime.watch_list_mgr.create_list("Rewatch List", owner="admin")
    runtime.watch_list_mgr.set_automation(wl_off["id"], auto_remove_on_finish="off")
    runtime.watch_list_mgr.add_item(
        wl_inherit["id"], {"title": "Arrival", "media_type": "movie", "year": 2016, "ids": {"tmdb": 329865}}
    )
    runtime.watch_list_mgr.add_item(
        wl_off["id"], {"title": "Arrival", "media_type": "movie", "year": 2016, "ids": {"tmdb": 329865}}
    )

    runtime.settings_mgr.update_arr_settings({"watch_lists_auto_remove_on_finish": True})
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
    )
    parsed = ParsedMedia(
        event="media.scrobble",
        username="tester",
        media_type="movie",
        title="Arrival",
        year=2016,
        ids={"tmdb": 329865},
    )
    removed = await lifecycle.handle_completed_media(parsed)
    assert len(removed) == 1
    assert removed[0]["list_id"] == wl_inherit["id"]
    assert len(runtime.watch_list_mgr._find(wl_off["id"])["items"]) == 1


@pytest.mark.asyncio
async def test_lifecycle_completed_episode_only_removes_truly_ended_show(runtime):
    wl = runtime.watch_list_mgr.create_list("Shows", owner="admin")
    runtime.watch_list_mgr.set_automation(wl["id"], auto_remove_on_finish="on")
    runtime.watch_list_mgr.add_item(
        wl["id"], {"title": "Severance", "media_type": "tv", "year": 2022, "ids": {"tvdb": 371980}}
    )
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
    )
    parsed = ParsedMedia(
        event="media.scrobble",
        username="tester",
        media_type="episode",
        title="Finale",
        show_title="Severance",
        show_year=2022,
        season=1,
        episode=9,
        ids={"tvdb": 371980},
        ids_scope="show",
    )

    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.trakt,
            "lookup_by_external_id",
            new_callable=AsyncMock,
            return_value=[{"show": {"ids": {"trakt": 100}}}],
        ),
        patch.object(
            runtime.trakt,
            "get_show_details",
            new_callable=AsyncMock,
            return_value={"status": "returning series"},
        ),
        patch.object(
            runtime.trakt,
            "get_show_watched_progress",
            new_callable=AsyncMock,
            return_value={"aired": 9, "completed": 9, "seasons": []},
        ),
    ):
        assert await lifecycle.handle_completed_media(parsed) == []
        assert len(runtime.watch_list_mgr._find(wl["id"])["items"]) == 1

    # Ended, but still has an unwatched episode (2 remaining).
    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.trakt,
            "lookup_by_external_id",
            new_callable=AsyncMock,
            return_value=[{"show": {"ids": {"trakt": 100}}}],
        ),
        patch.object(
            runtime.trakt,
            "get_show_details",
            new_callable=AsyncMock,
            return_value={"status": "ended"},
        ),
        patch.object(
            runtime.trakt,
            "get_show_watched_progress",
            new_callable=AsyncMock,
            return_value={"aired": 9, "completed": 7, "seasons": []},
        ),
    ):
        assert await lifecycle.handle_completed_media(parsed) == []

    # Ended AND completed == aired - 1 where current episode is the final unwatched one.
    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.trakt,
            "lookup_by_external_id",
            new_callable=AsyncMock,
            return_value=[{"show": {"ids": {"trakt": 100}}}],
        ),
        patch.object(
            runtime.trakt,
            "get_show_details",
            new_callable=AsyncMock,
            return_value={"status": "ended"},
        ),
        patch.object(
            runtime.trakt,
            "get_show_watched_progress",
            new_callable=AsyncMock,
            return_value={
                "aired": 9,
                "completed": 8,
                "seasons": [{"number": 1, "episodes": [{"number": 9, "completed": False}]}],
            },
        ),
    ):
        removed = await lifecycle.handle_completed_media(parsed)
        assert len(removed) == 1
        assert runtime.watch_list_mgr._find(wl["id"])["items"] == []


@pytest.mark.asyncio
async def test_lifecycle_skips_trakt_calls_when_no_eligible_list_matches(runtime):
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
    )
    parsed = ParsedMedia(
        event="media.scrobble",
        username="tester",
        media_type="episode",
        title="Ep 1",
        show_title="Unknown Show",
        show_year=2024,
        season=1,
        episode=1,
        ids={"tvdb": 999999},
    )
    with patch.object(runtime.trakt, "lookup_by_external_id", new_callable=AsyncMock) as mock_lookup:
        assert await lifecycle.handle_completed_media(parsed) == []
        mock_lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_arr_webhooks_add_and_remove_watch_list_items_even_when_collection_disabled(runtime):
    client = make_async_test_client(runtime.app)
    wl = runtime.watch_list_mgr.create_list("Maintainerr Queue", owner="admin")
    runtime.watch_list_mgr.set_automation(
        wl["id"],
        action="acquire",
        auto_remove_on_arr_delete="on",
        auto_add_from_arr="both",
    )

    orig_secret = runtime.config.WEBHOOK_SECRET
    orig_open = runtime.config.ALLOW_OPEN_ADMIN
    try:
        # Fail-closed when WEBHOOK_SECRET is unset and ALLOW_OPEN_ADMIN is False.
        runtime.config.WEBHOOK_SECRET = ""
        runtime.config.ALLOW_OPEN_ADMIN = False
        unauth_add = await client.post(
            "/sonarr",
            json={
                "eventType": "SeriesAdd",
                "series": {"title": "Andor", "year": 2022, "tvdbId": 393189, "seriesType": "standard"},
            },
        )
        assert unauth_add.status_code == 401
        assert runtime.watch_list_mgr._find(wl["id"])["items"] == []

        unauth_radarr = await client.post(
            "/radarr",
            json={"eventType": "MovieAdded", "movie": {"title": "Arrival", "year": 2016, "tmdbId": 329865}},
        )
        assert unauth_radarr.status_code == 401
        assert runtime.watch_list_mgr._find(wl["id"])["items"] == []

        # Authorized requests mutate lists and return summary counts only (no list names / item IDs).
        runtime.config.WEBHOOK_SECRET = "arr-secret-test"
        with (
            patch.object(runtime.settings_mgr, "is_sync_collection_enabled", return_value=False),
            patch.object(runtime, "_run_watch_list_auto_action", new_callable=AsyncMock) as mock_auto_action,
        ):
            add_resp = await client.post(
                "/sonarr?token=arr-secret-test",
                json={
                    "eventType": "SeriesAdd",
                    "series": {"title": "Andor", "year": 2022, "tvdbId": 393189, "seriesType": "standard"},
                },
            )
            assert add_resp.status_code == 200
            body = add_resp.json()
            assert body["status"] == "success"
            assert body["action"] == "watch_list_add"
            assert body["updated_count"] == 1
            assert "affected_lists" not in body
            mock_auto_action.assert_not_awaited()
            assert len(runtime.watch_list_mgr._find(wl["id"])["items"]) == 1

            del_resp = await client.post(
                "/sonarr?token=arr-secret-test",
                json={
                    "eventType": "SeriesDelete",
                    "series": {"title": "Andor", "year": 2022, "tvdbId": 393189},
                },
            )
            assert del_resp.status_code == 200
            assert del_resp.json()["status"] == "success"
            assert del_resp.json()["action"] == "watch_list_remove"
            assert del_resp.json()["updated_count"] == 1
            assert "affected_lists" not in del_resp.json()
            assert runtime.watch_list_mgr._find(wl["id"])["items"] == []

            radarr_add = await client.post(
                "/radarr?token=arr-secret-test",
                json={"eventType": "MovieAdded", "movie": {"title": "Arrival", "year": 2016, "tmdbId": 329865}},
            )
            assert radarr_add.status_code == 200
            assert radarr_add.json()["action"] == "watch_list_add"
            assert radarr_add.json()["updated_count"] == 1
            assert "affected_lists" not in radarr_add.json()
            assert len(runtime.watch_list_mgr._find(wl["id"])["items"]) == 1

            radarr_del = await client.post(
                "/radarr?token=arr-secret-test",
                json={"eventType": "MovieDelete", "movie": {"title": "Arrival", "year": 2016, "tmdbId": 329865}},
            )
            assert radarr_del.status_code == 200
            assert radarr_del.json()["action"] == "watch_list_remove"
            assert radarr_del.json()["updated_count"] == 1
            assert runtime.watch_list_mgr._find(wl["id"])["items"] == []
    finally:
        runtime.config.WEBHOOK_SECRET = orig_secret
        runtime.config.ALLOW_OPEN_ADMIN = orig_open


@pytest.mark.asyncio
async def test_import_from_arr_endpoint_filters_by_tag_and_watched(runtime):
    client = make_async_test_client(runtime.app)
    wl = runtime.watch_list_mgr.create_list("Imported", owner="admin")
    runtime.arr_bridge.sonarr.base_url = "http://sonarr.example.test:8989"
    runtime.arr_bridge.sonarr.api_key = "sonarr-key"
    runtime.arr_bridge.radarr.base_url = "http://radarr.example.test:7878"
    runtime.arr_bridge.radarr.api_key = "radarr-key"

    with (
        patch.object(
            runtime.arr_bridge.sonarr,
            "get_series",
            new_callable=AsyncMock,
            return_value=[
                {
                    "title": "Ended Done Show",
                    "year": 2020,
                    "tvdbId": 1001,
                    "status": "ended",
                    "tags": [1],
                    "seriesType": "standard",
                    "statistics": {"episodeCount": 10},
                },
                {
                    "title": "Tagged Ongoing Show",
                    "year": 2023,
                    "tvdbId": 1002,
                    "status": "continuing",
                    "tags": [1],
                    "seriesType": "anime",
                    "statistics": {"episodeCount": 12},
                },
                {
                    "title": "Untagged Show",
                    "year": 2021,
                    "tvdbId": 1003,
                    "status": "ended",
                    "tags": [],
                    "seriesType": "standard",
                    "statistics": {"episodeCount": 8},
                },
            ],
        ),
        patch.object(
            runtime.arr_bridge.sonarr,
            "get_tags",
            new_callable=AsyncMock,
            return_value=[{"id": 1, "label": "Watchlist"}],
        ),
        patch.object(
            runtime.arr_bridge.radarr,
            "get_movies",
            new_callable=AsyncMock,
            return_value=[
                {"title": "Watched Movie", "year": 2016, "tmdbId": 2001, "tags": [2]},
                {"title": "Unwatched Movie", "year": 2024, "tmdbId": 2002, "tags": [2]},
            ],
        ),
        patch.object(
            runtime.arr_bridge.radarr,
            "get_tags",
            new_callable=AsyncMock,
            return_value=[{"id": 2, "label": "watchlist"}],
        ),
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.trakt,
            "get_watched_shows",
            new_callable=AsyncMock,
            return_value=[
                {
                    "show": {
                        "title": "Ended Done Show",
                        "year": 2020,
                        "ids": {"tvdb": 1001},
                        "status": "ended",
                        "aired_episodes": 10,
                    },
                    "seasons": [{"number": 1, "episodes": [{"number": i} for i in range(1, 11)]}],
                }
            ],
        ),
        patch.object(
            runtime.trakt,
            "get_watched_movies",
            new_callable=AsyncMock,
            return_value=[{"movie": {"title": "Watched Movie", "year": 2016, "ids": {"tmdb": 2001}}}],
        ),
    ):
        resp = await client.post(
            f"/api/watch-lists/{wl['id']}/import-arr",
            json={"source": "both", "tag": "watchlist", "skip_watched": True},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["added_count"] == 2
        assert body["skipped_watched"] == 2
        assert body["skipped_tag"] == 1
        assert body["watched_filter_applied"] is True
        titles = {item["title"] for item in runtime.watch_list_mgr._find(wl["id"])["items"]}
        assert titles == {"Tagged Ongoing Show", "Unwatched Movie"}


@pytest.mark.asyncio
async def test_arr_webhooks_sync_availability_status_on_separate_list(runtime):
    """Adding or downloading in Sonarr/Radarr updates availability on lists that don't auto-add."""
    client = make_async_test_client(runtime.app)
    someday_tv = runtime.watch_list_mgr.create_list("Someday TV", owner="admin")
    runtime.watch_list_mgr.set_automation(someday_tv["id"], auto_add_from_arr="none")
    runtime.watch_list_mgr.add_item(
        someday_tv["id"],
        {"title": "Andor", "media_type": "tv", "year": 2022, "ids": {"tvdb": 393189}},
    )
    runtime.watch_list_mgr.add_item(
        someday_tv["id"],
        {"title": "Arrival", "media_type": "movie", "year": 2016, "ids": {"tmdb": 329865}},
    )

    orig_secret = runtime.config.WEBHOOK_SECRET
    try:
        runtime.config.WEBHOOK_SECRET = "arr-secret-test"
        with patch.object(runtime.settings_mgr, "is_sync_collection_enabled", return_value=False):
            # Sonarr SeriesAdd flips existing item to in_library
            r1 = await client.post(
                "/sonarr?token=arr-secret-test",
                json={"eventType": "SeriesAdd", "series": {"title": "Andor", "year": 2022, "tvdbId": 393189}},
            )
            assert r1.status_code == 200
            assert r1.json()["status"] == "success"
            andor = next(i for i in runtime.watch_list_mgr._find(someday_tv["id"])["items"] if i["title"] == "Andor")
            assert andor["availability"]["status"] == "in_library"
            assert andor["availability"]["services"]["sonarr"] == "in_library"

            # Sonarr Download flips it to available (even with sync_collection disabled)
            r2 = await client.post(
                "/sonarr?token=arr-secret-test",
                json={
                    "eventType": "Download",
                    "series": {"title": "Andor", "year": 2022, "tvdbId": 393189},
                    "episodes": [{"seasonNumber": 1, "episodeNumber": 1, "title": "Kassa"}],
                },
            )
            assert r2.status_code == 200
            andor = next(i for i in runtime.watch_list_mgr._find(someday_tv["id"])["items"] if i["title"] == "Andor")
            assert andor["availability"]["status"] == "available"
            assert andor["availability"]["services"]["sonarr"] == "available"

            # Subsequent SeriesAdd does NOT downgrade available back to in_library
            r3 = await client.post(
                "/sonarr?token=arr-secret-test",
                json={"eventType": "SeriesAdd", "series": {"title": "Andor", "year": 2022, "tvdbId": 393189}},
            )
            assert r3.status_code == 200
            andor = next(i for i in runtime.watch_list_mgr._find(someday_tv["id"])["items"] if i["title"] == "Andor")
            assert andor["availability"]["status"] == "available"

            # Radarr MovieAdded -> in_library, Download -> available
            r4 = await client.post(
                "/radarr?token=arr-secret-test",
                json={"eventType": "MovieAdded", "movie": {"title": "Arrival", "year": 2016, "tmdbId": 329865}},
            )
            assert r4.status_code == 200
            assert r4.json()["status"] == "success"
            arrival = next(
                i for i in runtime.watch_list_mgr._find(someday_tv["id"])["items"] if i["title"] == "Arrival"
            )
            assert arrival["availability"]["status"] == "in_library"
            assert arrival["availability"]["services"]["radarr"] == "in_library"

            r5 = await client.post(
                "/radarr?token=arr-secret-test",
                json={"eventType": "Download", "movie": {"title": "Arrival", "year": 2016, "tmdbId": 329865}},
            )
            assert r5.status_code == 200
            arrival = next(
                i for i in runtime.watch_list_mgr._find(someday_tv["id"])["items"] if i["title"] == "Arrival"
            )
            assert arrival["availability"]["status"] == "available"
            assert arrival["availability"]["services"]["radarr"] == "available"
    finally:
        runtime.config.WEBHOOK_SECRET = orig_secret


@pytest.mark.asyncio
async def test_lifecycle_skips_removal_when_eligibility_rejects_viewing(runtime):
    from unittest.mock import MagicMock

    wl = runtime.watch_list_mgr.create_list("Queue", owner="admin")
    runtime.watch_list_mgr.set_automation(wl["id"], auto_remove_on_finish="on")
    runtime.watch_list_mgr.add_item(
        wl["id"], {"title": "Private Film", "media_type": "movie", "year": 2024, "ids": {"tmdb": 5555}}
    )
    fake_eligibility = MagicMock()
    fake_eligibility.live_viewing.return_value = MagicMock(eligible=False)
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
        eligibility=fake_eligibility,
    )
    parsed = ParsedMedia(
        event="media.scrobble",
        username="tester",
        media_type="movie",
        title="Private Film",
        year=2024,
        ids={"tmdb": 5555},
    )
    assert await lifecycle.handle_completed_media(parsed) == []
    assert len(runtime.watch_list_mgr._find(wl["id"])["items"]) == 1


@pytest.mark.asyncio
async def test_lifecycle_rejects_unverified_trakt_search_fallback_and_uses_show_ids(runtime):
    wl = runtime.watch_list_mgr.create_list("Shows", owner="admin")
    runtime.watch_list_mgr.set_automation(wl["id"], auto_remove_on_finish="on")
    runtime.watch_list_mgr.add_item(wl["id"], {"title": "Target Show", "media_type": "tv", "year": 2022})
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
    )
    parsed = ParsedMedia(
        event="media.scrobble",
        username="tester",
        media_type="episode",
        title="Ep 1",
        show_title="Target Show",
        show_year=2022,
        season=1,
        episode=1,
        ids={"tvdb": 999},  # episode-scoped
        ids_scope="episode",
        show_ids={},
    )
    # Unrelated show returned by search must NOT trigger removal.
    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.trakt,
            "search_show",
            new_callable=AsyncMock,
            return_value=[{"show": {"title": "Completely Different Show", "year": 2010, "ids": {"trakt": 42}}}],
        ),
        patch.object(
            runtime.trakt, "get_show_details", new_callable=AsyncMock, return_value={"status": "ended"}
        ) as mock_details,
    ):
        assert await lifecycle.handle_completed_media(parsed) == []
        mock_details.assert_not_awaited()
        assert len(runtime.watch_list_mgr._find(wl["id"])["items"]) == 1

    # Explicit show_ids takes precedence even when ids_scope == "episode".
    parsed_with_show_ids = parsed.model_copy(update={"show_ids": {"tvdb": 7777}})
    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.trakt,
            "lookup_by_external_id",
            new_callable=AsyncMock,
            return_value=[{"show": {"ids": {"trakt": 77}}}],
        ) as mock_lookup,
        patch.object(runtime.trakt, "get_show_details", new_callable=AsyncMock, return_value={"status": "ended"}),
        patch.object(
            runtime.trakt,
            "get_show_watched_progress",
            new_callable=AsyncMock,
            return_value={"aired": 5, "completed": 5, "seasons": []},
        ),
    ):
        removed = await lifecycle.handle_completed_media(parsed_with_show_ids)
        mock_lookup.assert_awaited_once_with("tvdb", 7777, media_type="show")
        assert len(removed) == 1


@pytest.mark.asyncio
async def test_lifecycle_uses_linked_user_trakt_client(runtime):
    from unittest.mock import MagicMock

    wl = runtime.watch_list_mgr.create_list("Member Shows", owner="member1")
    runtime.watch_list_mgr.set_automation(wl["id"], auto_remove_on_finish="on")
    runtime.watch_list_mgr.add_item(
        wl["id"], {"title": "Ended Show", "media_type": "tv", "year": 2020, "ids": {"tvdb": 4321}}
    )
    member_client = MagicMock()
    member_client.is_authenticated.return_value = True
    member_client.lookup_by_external_id = AsyncMock(return_value=[{"show": {"ids": {"trakt": 88}}}])
    member_client.get_show_details = AsyncMock(return_value={"status": "ended"})
    member_client.get_show_watched_progress = AsyncMock(return_value={"aired": 6, "completed": 6, "seasons": []})

    fake_user_mgr = MagicMock()
    fake_user_mgr.get_client.return_value = member_client
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
        user_mgr=fake_user_mgr,
    )
    parsed = ParsedMedia(
        event="media.scrobble",
        username="member1",
        media_type="episode",
        title="Finale",
        show_title="Ended Show",
        show_year=2020,
        season=1,
        episode=6,
        show_ids={"tvdb": 4321},
    )
    with patch.object(runtime.trakt, "lookup_by_external_id", new_callable=AsyncMock) as mock_default:
        removed = await lifecycle.handle_completed_media(parsed)
        assert len(removed) == 1
        fake_user_mgr.get_client.assert_called_once_with("member1")
        mock_default.assert_not_awaited()


@pytest.mark.asyncio
async def test_import_from_arr_reports_error_on_upstream_outage(runtime):
    wl = runtime.watch_list_mgr.create_list("Outage List", owner="admin")
    runtime.arr_bridge.sonarr.base_url = "http://sonarr.example.test:8989"
    runtime.arr_bridge.sonarr.api_key = "sonarr-key"
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
        sonarr=runtime.arr_bridge.sonarr,
    )
    with patch.object(
        runtime.arr_bridge.sonarr,
        "get_series",
        new_callable=AsyncMock,
        side_effect=RuntimeError("Sonarr returned HTTP 503."),
    ):
        result = await lifecycle.import_from_arr(wl["id"], source="sonarr")
        assert result["status"] == "error"
        assert result["added_count"] == 0
        assert any("503" in err for err in result["errors"])


@pytest.mark.asyncio
async def test_lifecycle_auto_ids_scope_does_not_promote_episode_ids_to_show_ids(runtime):
    wl = runtime.watch_list_mgr.create_list("Shows", owner="admin")
    runtime.watch_list_mgr.set_automation(wl["id"], auto_remove_on_finish="on")
    runtime.watch_list_mgr.add_item(
        wl["id"], {"title": "Frieren", "media_type": "anime", "year": 2023, "ids": {"tvdb": 424536}}
    )
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
    )
    parsed = ParsedMedia(
        event="media.scrobble",
        username="tester",
        media_type="episode",
        title="Ep 1",
        show_title="Frieren",
        show_year=2023,
        season=1,
        episode=1,
        ids={"tvdb": 9999999},  # episode-level ID with default ids_scope="auto"
        ids_scope="auto",
        show_ids={},
    )
    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.trakt,
            "lookup_by_external_id",
            new_callable=AsyncMock,
            return_value=[{"show": {"ids": {"trakt": 123}}}],
        ) as mock_lookup,
        patch.object(runtime.trakt, "get_show_details", new_callable=AsyncMock, return_value={"status": "ended"}),
        patch.object(
            runtime.trakt,
            "get_show_watched_progress",
            new_callable=AsyncMock,
            return_value={"aired": 28, "completed": 28, "seasons": []},
        ),
    ):
        removed = await lifecycle.handle_completed_media(parsed)
        # Should resolve using the watch-list item's show tvdb ID, NOT the episode's 9999999.
        mock_lookup.assert_awaited_once_with("tvdb", 424536, media_type="show")
        assert len(removed) == 1


@pytest.mark.asyncio
async def test_lifecycle_scopes_completion_removal_to_viewing_user(runtime):
    from unittest.mock import MagicMock

    admin_list = runtime.watch_list_mgr.create_list("Admin Private", owner="admin")
    member_list = runtime.watch_list_mgr.create_list("Member List", owner="member1")
    runtime.watch_list_mgr.set_automation(admin_list["id"], auto_remove_on_finish="on")
    runtime.watch_list_mgr.set_automation(member_list["id"], auto_remove_on_finish="on")
    movie_item = {"title": "Arrival", "media_type": "movie", "year": 2016, "ids": {"tmdb": 329865}}
    runtime.watch_list_mgr.add_item(admin_list["id"], movie_item)
    runtime.watch_list_mgr.add_item(member_list["id"], movie_item)

    fake_user_mgr = MagicMock()
    fake_user_mgr.get_client.side_effect = lambda u: MagicMock() if u == "member1" else runtime.trakt
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
        user_mgr=fake_user_mgr,
    )
    parsed = ParsedMedia(
        event="media.scrobble",
        username="member1",
        media_type="movie",
        title="Arrival",
        year=2016,
        ids={"tmdb": 329865},
    )
    removed = await lifecycle.handle_completed_media(parsed)
    assert [r["list_id"] for r in removed] == [member_list["id"]]
    assert len(runtime.watch_list_mgr._find(admin_list["id"])["items"]) == 1
    assert runtime.watch_list_mgr._find(member_list["id"])["items"] == []


@pytest.mark.asyncio
async def test_tv_and_anime_deduplicate_by_id_on_arr_add_and_import(runtime):
    wl = runtime.watch_list_mgr.create_list("Shows", owner="admin")
    runtime.watch_list_mgr.set_automation(wl["id"], auto_add_from_arr="sonarr")
    runtime.watch_list_mgr.add_item(
        wl["id"],
        {"title": "Frieren", "media_type": "tv", "year": 2023, "ids": {"tvdb": 424536}},
    )
    runtime.arr_bridge.sonarr.base_url = "http://sonarr.example.test:8989"
    runtime.arr_bridge.sonarr.api_key = "sonarr-key"
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
        sonarr=runtime.arr_bridge.sonarr,
    )
    # SeriesAdd with seriesType="anime" must not duplicate existing "tv" entry.
    parsed = ParsedMedia(
        event="sonarr.series_add",
        username="Sonarr",
        media_type="show",
        title="Frieren: Beyond Journey's End",
        show_title="Frieren: Beyond Journey's End",
        show_year=2023,
        ids={"tvdb": 424536},
        raw_payload={"series": {"seriesType": "anime"}},
    )
    added = lifecycle.handle_arr_add("sonarr", parsed)
    assert all(entry.get("change") == "availability" for entry in added)
    assert len(runtime.watch_list_mgr._find(wl["id"])["items"]) == 1

    # import_from_arr must also skip the duplicate across tv/anime.
    with patch.object(
        runtime.arr_bridge.sonarr,
        "get_series",
        new_callable=AsyncMock,
        return_value=[
            {
                "title": "Frieren: Beyond Journey's End",
                "year": 2023,
                "tvdbId": 424536,
                "status": "continuing",
                "tags": [],
                "seriesType": "anime",
                "statistics": {},
            }
        ],
    ):
        result = await lifecycle.import_from_arr(wl["id"], source="sonarr", skip_watched=False)
        assert result["added_count"] == 0
        assert result["skipped_duplicates"] == 1
        assert len(runtime.watch_list_mgr._find(wl["id"])["items"]) == 1


@pytest.mark.asyncio
async def test_lifecycle_primary_user_works_with_real_user_manager(runtime):
    """Primary Plex usernames (including spaces) without separate token files fall back to primary Trakt."""
    wl = runtime.watch_list_mgr.create_list("Admin Queue", owner="admin")
    runtime.watch_list_mgr.set_automation(wl["id"], auto_remove_on_finish="on")
    runtime.watch_list_mgr.add_item(
        wl["id"], {"title": "Arrival", "media_type": "movie", "year": 2016, "ids": {"tmdb": 329865}}
    )
    runtime.watch_list_mgr.add_item(
        wl["id"], {"title": "Dune", "media_type": "movie", "year": 2021, "ids": {"tmdb": 438631}}
    )
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
        user_mgr=runtime.user_mgr,
    )
    r1 = await lifecycle.handle_completed_media(
        ParsedMedia(
            event="media.scrobble",
            username="alice",
            media_type="movie",
            title="Arrival",
            year=2016,
            ids={"tmdb": 329865},
        )
    )
    assert len(r1) == 1

    r2 = await lifecycle.handle_completed_media(
        ParsedMedia(
            event="media.scrobble",
            username="Alice Smith",
            media_type="movie",
            title="Dune",
            year=2021,
            ids={"tmdb": 438631},
        )
    )
    assert len(r2) == 1
    assert runtime.watch_list_mgr._find(wl["id"])["items"] == []


@pytest.mark.asyncio
async def test_lifecycle_viewer_member_cannot_remove_from_owner_list(runtime):
    from unittest.mock import MagicMock

    wl = runtime.watch_list_mgr.create_list("Shared List", owner="owner1")
    runtime.watch_list_mgr.set_automation(wl["id"], auto_remove_on_finish="on")
    runtime.watch_list_mgr.set_members(wl["id"], {"viewer1": "viewer", "editor1": "editor"})
    runtime.watch_list_mgr.add_item(
        wl["id"], {"title": "Arrival", "media_type": "movie", "year": 2016, "ids": {"tmdb": 329865}}
    )
    fake_user_mgr = MagicMock()
    fake_user_mgr.get_client.side_effect = lambda u: MagicMock() if u in {"viewer1", "editor1"} else runtime.trakt
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
        user_mgr=fake_user_mgr,
    )
    movie = ParsedMedia(
        event="media.scrobble",
        username="viewer1",
        media_type="movie",
        title="Arrival",
        year=2016,
        ids={"tmdb": 329865},
    )
    assert await lifecycle.handle_completed_media(movie) == []
    assert len(runtime.watch_list_mgr._find(wl["id"])["items"]) == 1

    editor_movie = movie.model_copy(update={"username": "editor1"})
    removed = await lifecycle.handle_completed_media(editor_movie)
    assert len(removed) == 1
    assert runtime.watch_list_mgr._find(wl["id"])["items"] == []


@pytest.mark.asyncio
async def test_lifecycle_rejects_yearless_trakt_search_when_year_known(runtime):
    wl = runtime.watch_list_mgr.create_list("Shows", owner="admin")
    runtime.watch_list_mgr.set_automation(wl["id"], auto_remove_on_finish="on")
    runtime.watch_list_mgr.add_item(wl["id"], {"title": "Target Show", "media_type": "tv", "year": 2022})
    lifecycle = WatchListLifecycle(
        watch_list_mgr=runtime.watch_list_mgr,
        settings_mgr=runtime.settings_mgr,
        trakt=runtime.trakt,
    )
    parsed = ParsedMedia(
        event="media.scrobble",
        username="tester",
        media_type="episode",
        title="Ep 1",
        show_title="Target Show",
        show_year=2022,
        season=1,
        episode=1,
        ids_scope="auto",
        show_ids={},
    )
    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.trakt,
            "search_show",
            new_callable=AsyncMock,
            return_value=[{"show": {"title": "Target Show", "year": None, "ids": {"trakt": 42}}}],
        ),
        patch.object(
            runtime.trakt, "get_show_details", new_callable=AsyncMock, return_value={"status": "ended"}
        ) as mock_details,
    ):
        assert await lifecycle.handle_completed_media(parsed) == []
        mock_details.assert_not_awaited()
        assert len(runtime.watch_list_mgr._find(wl["id"])["items"]) == 1

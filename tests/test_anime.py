"""Focused tests migrated from the former test_scrobbler monolith."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.clients.anilist_client import AniListClient
from app.clients.mal_client import MyAnimeListClient
from app.plex_parser import ParsedMedia
from app.services.anime_resolver import AnimeResolver
from app.services.incognito_manager import PlaybackSessionIdentity
from app.services.multi_tracker import MultiTrackerManager
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    dashboard_asset_text,
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


@pytest.mark.parametrize("dispatch", ["live", "household", "selected"])
@pytest.mark.parametrize("change", ["filter_during_lookup", "pause_after_anilist"])
@pytest.mark.asyncio
async def test_anime_progress_rechecks_policy_after_lookup_and_between_writes(runtime, monkeypatch, dispatch, change):
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Example Episode",
        show_title="Example Show",
        season=1,
        episode=3,
        progress=100,
        library_section_title="Test Library",
    )
    runtime.settings_mgr.set_tracker_enabled("anilist", True)
    runtime.settings_mgr.set_tracker_enabled("mal", True)
    runtime.settings_mgr.set_tracker_enabled("simkl", False)
    trackers = {"anilist": runtime.anilist, "mal": runtime.mal}
    for client in trackers.values():
        monkeypatch.setattr(client, "is_enabled", lambda: True)
        monkeypatch.setattr(client, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_tracker_client", lambda _user, tracker: trackers.get(tracker))

    async def resolve(_media):
        if change == "filter_during_lookup":
            runtime.settings_mgr.update_rules_settings({"ignore_libraries": ["Test Library"]})
        return {"is_anime": True, "anilist_id": 11, "mal_id": 22, "episode_number": 3, "episodes": 12}

    async def update_anilist(*args, **kwargs):
        runtime.settings_mgr.set_tracker_enabled("mal", False)
        return {"status": "success"}

    resolve_mock = AsyncMock(side_effect=resolve)
    monkeypatch.setattr(runtime.anime_resolver, "resolve", resolve_mock)
    anilist_write = AsyncMock(side_effect=update_anilist)
    mal_write = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime.anilist, "update_progress", anilist_write)
    monkeypatch.setattr(runtime.mal, "update_progress", mal_write)

    if dispatch == "live":
        await runtime.execute_multi_tracker_dispatch(media, "mark_watched", media.event, media.progress)
    elif dispatch == "household":
        status = await runtime.execute_cowatch_sync(
            media, "mark_watched", targets=["partner"], selected_trackers=["anilist", "mal"]
        )
        assert status == ("skipped" if change == "filter_during_lookup" else "success")
    else:
        result = await runtime.multi_tracker.dispatch_manual_scrobble(
            media, runtime.trakt, selected_trackers=["anilist", "mal"]
        )
        assert result["synced_trackers"] == ([] if change == "filter_during_lookup" else ["anilist"])
    resolve_mock.assert_awaited_once_with(media)
    mal_write.assert_not_awaited()
    if change == "filter_during_lookup":
        anilist_write.assert_not_awaited()
    else:
        anilist_write.assert_awaited_once()


def protect_anime_episode(manager, catalog_ids):
    pause = manager.activate_pause("global")
    private = manager.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "server", "account", "protected-episode"),
        owner_id=None,
        started_at=pause.started_at + 1,
        ended_at=pause.started_at + 2,
        media_type="episode",
        canonical_ids=catalog_ids,
        season_number=1,
        episode_number=2,
    )
    assert private.decision == "private"
    assert manager.resume_pause("global")


@pytest.mark.asyncio
@pytest.mark.parametrize("dispatch", ["live", "household", "selected", "coordinator"])
@pytest.mark.parametrize(
    "private_catalog_id,episode,should_send",
    [(11, 3, False), (11, 1, True), (99, 3, True), (None, 3, False)],
)
async def test_anime_progress_does_not_imply_private_episode(
    runtime, monkeypatch, dispatch, private_catalog_id, episode, should_send
):
    private_ids = {"anilist": private_catalog_id} if private_catalog_id is not None else {"tvdb": 800}
    manager = runtime.incognito_mgr
    protect_anime_episode(manager, private_ids)
    current = PlaybackSessionIdentity("jellyfin", "server", "account", "later-episode", native_item_id="episode-item")
    assert manager.decide_viewing(current, owner_id=None, started_at=manager._clock()).decision == "allowed"
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Example Episode",
        show_title="Example Show",
        season=1,
        episode=episode,
        progress=100,
        server_type="jellyfin",
        rating_key="episode-item",
        raw_payload={"ServerId": "server", "UserId": "account", "PlaySessionId": "later-episode"},
    )
    clients = {"anilist": runtime.anilist, "mal": runtime.mal}
    writes = {tracker: AsyncMock(return_value={"status": "success"}) for tracker in clients}
    for tracker, client in clients.items():
        runtime.settings_mgr.set_tracker_enabled(tracker, True)
        monkeypatch.setattr(client, "is_enabled", lambda: True)
        monkeypatch.setattr(client, "is_authenticated", lambda: True)
        monkeypatch.setattr(client, "update_progress", writes[tracker])
    monkeypatch.setattr(runtime.user_mgr, "get_tracker_client", lambda _user, tracker: clients.get(tracker))
    monkeypatch.setattr(
        runtime.anime_resolver,
        "resolve",
        AsyncMock(
            return_value={"is_anime": True, "anilist_id": 11, "mal_id": 22, "episode_number": episode, "episodes": 12}
        ),
    )
    if dispatch == "live":
        await runtime.execute_multi_tracker_dispatch(media, "mark_watched", media.event, media.progress)
    elif dispatch == "household":
        result = await runtime.execute_cowatch_sync(
            media, "mark_watched", targets=["partner"], selected_trackers=["anilist", "mal"]
        )
        assert result == ("success" if should_send else "skipped")
    elif dispatch == "selected":
        result = await runtime.multi_tracker.dispatch_manual_scrobble(
            media, runtime.trakt, selected_trackers=list(clients)
        )
        assert bool(result["synced_trackers"]) == should_send
        assert result["status"] == ("success" if should_send else "skipped")
        if not should_send:
            assert set(result["skipped"]) == {"anilist", "myanimelist"}
    else:
        result = await runtime.multi_tracker.dispatch_scrobble(
            "scrobble", media, runtime.trakt, media.progress, selected_trackers=list(clients)
        )
        assert bool(result["trackers"]) == should_send

    for _tracker, write in writes.items():
        assert write.await_count == int(should_send)

    if dispatch == "live" and not should_send:
        rating = AsyncMock(return_value={"status": "success"})
        mal_rating = AsyncMock(return_value={"status": "success"})
        monkeypatch.setattr(runtime.anilist, "update_rating", rating)
        monkeypatch.setattr(runtime.mal, "update_rating", mal_rating)
        rated_media = media.model_copy(update={"event": "media.rate", "rating": 8})
        await runtime.execute_multi_tracker_dispatch(rated_media, "rate", rated_media.event, rated_media.progress)
        rating.assert_awaited_once_with(11, 8.0)
        mal_rating.assert_awaited_once_with(22, 8)
    assert runtime.multi_tracker.eligibility.execution(media, "trakt", "history").eligible


def test_anime_progress_distinguishes_series_by_canonical_series_ids(runtime):
    from types import SimpleNamespace

    manager = runtime.incognito_mgr
    protect_anime_episode(manager, {"tvdb": 349232, "series:tvdb": 81189})
    different_series = SimpleNamespace(
        media_type="episode",
        ids={"tvdb": 450005},
        series_ids={"tvdb": 267440},
        season=1,
        episode=5,
    )
    same_series = SimpleNamespace(
        media_type="episode",
        ids={"tvdb": 349236},
        series_ids={"tvdb": 81189},
        season=1,
        episode=5,
    )
    assert manager.allows_anime_progress(different_series, {"anilist_id": 16498, "episode_number": 5})
    assert not manager.allows_anime_progress(same_series, {"anilist_id": 16498, "episode_number": 5})

    # Series-scoped anime catalog IDs also distinguish unrelated anime entries.
    protect_anime_episode(manager, {"series:anilist": 99})
    media_plain = ParsedMedia(
        event="media.scrobble", username="viewer", media_type="episode", title="Ep 5", season=1, episode=5
    )
    assert manager.allows_anime_progress(different_series, {"anilist_id": 16498, "episode_number": 5})
    assert not manager.allows_anime_progress(media_plain, {"anilist_id": 99, "episode_number": 5})


@pytest.mark.asyncio
async def test_multi_tracker_manager_dispatch(offline_anime_resolution, runtime):
    """Verify MultiTrackerManager dual dispatch to Trakt and Simkl."""
    from unittest.mock import AsyncMock

    from app.clients.simkl_client import SimklClient
    from app.clients.trakt_client import TraktClient
    from app.plex_parser import ParsedMedia
    from app.services.multi_tracker import MultiTrackerManager

    mock_trakt = AsyncMock(spec=TraktClient)
    mock_trakt.is_authenticated.return_value = True
    mock_trakt.scrobble_stop.return_value = {"action": "scrobble", "trakt_id": 1234}
    mock_trakt.sync_ratings.return_value = {"added": {"movies": 1}}

    mock_simkl = AsyncMock(spec=SimklClient)
    mock_simkl.is_authenticated.return_value = True
    mock_simkl.is_enabled.return_value = True
    mock_simkl.check_connection.return_value = {"authenticated": True, "enabled": True}
    mock_simkl.scrobble_stop.return_value = {"result": "ok"}
    mock_simkl.sync_ratings.return_value = {"result": "ok"}

    mt_mgr = MultiTrackerManager(
        simkl_client=mock_simkl,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        notifier_service=runtime.notifier,
        trakt_client=mock_trakt,
    )

    status = await mt_mgr.get_status()
    assert "trakt" in status["active_trackers"]
    assert "simkl" in status["active_trackers"]

    media = ParsedMedia(
        raw_payload={},
        event="media.scrobble",
        media_type="movie",
        title="Severance",
        year=2022,
        username="test_user",
        progress=95.0,
    )

    # Scrobble dispatch
    res = await mt_mgr.dispatch_scrobble(action="stop", media=media, trakt_client=mock_trakt, progress=95.0)
    assert "trakt" in res
    assert "simkl" in res
    assert "simkl" in res["trackers"]
    mock_trakt.scrobble_stop.assert_awaited_once_with(media, progress=95.0)
    mock_simkl.scrobble_stop.assert_awaited_once_with(media, progress=95.0)

    # Rating dispatch
    rate_res = await mt_mgr.dispatch_rating(media=media, trakt_client=mock_trakt, rating=10)
    assert "trakt" in rate_res
    assert "simkl" in rate_res
    assert "simkl" in rate_res["trackers"]
    mock_trakt.sync_ratings.assert_awaited_once()
    mock_simkl.sync_ratings.assert_awaited_once_with(media, rating=10)


def test_anilist_client_auth_and_persistence(tmp_path, runtime):
    token_file = tmp_path / "anilist_tokens.json"
    client = AniListClient(
        tokens_file=token_file,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )

    assert not client.is_authenticated()
    client.save_tokens({"access_token": "ani_token_123", "user_name": "otaku_king", "user_id": 9999})
    assert client.is_authenticated()
    assert client.user_name == "otaku_king"
    assert client.user_id == 9999
    assert token_file.exists()

    # Re-instantiate from file
    client2 = AniListClient(
        tokens_file=token_file,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )
    assert client2.is_authenticated()
    assert client2.user_name == "otaku_king"

    client2.delete_tokens()
    assert not client2.is_authenticated()
    assert not token_file.exists()


@pytest.mark.asyncio
async def test_anilist_client_check_connection(runtime):
    client = AniListClient(
        access_token="test_token",
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )

    mock_resp_data = {
        "data": {
            "Viewer": {"id": 12345, "name": "SpikeSpiegel", "avatar": {"medium": "https://s4.anilist.co/avatar.png"}}
        }
    }

    with patch.object(client, "execute_query", new_callable=AsyncMock) as mock_query:
        mock_query.return_value = mock_resp_data
        status = await client.check_connection()
        assert status["status"] == "connected"
        assert status["authenticated"] is True
        assert status["user"] == "SpikeSpiegel"
        assert status["id"] == 12345


@pytest.mark.asyncio
async def test_anilist_client_search_anime(runtime):
    client = AniListClient(
        config=runtime.Config, settings=runtime.settings_mgr, crypto=runtime.application_services.settings.crypto
    )
    mock_data = {
        "data": {
            "Media": {
                "id": 16498,
                "idMal": 16498,
                "title": {
                    "romaji": "Shingeki no Kyojin",
                    "english": "Attack on Titan",
                    "native": "進撃の巨人",
                    "userPreferred": "Attack on Titan",
                },
                "format": "TV",
                "episodes": 25,
                "status": "FINISHED",
                "seasonYear": 2013,
                "coverImage": {"large": "https://s4.anilist.co/cover.png"},
            }
        }
    }

    with patch.object(client, "execute_query", new_callable=AsyncMock) as mock_query:
        mock_query.return_value = mock_data
        res = await client.search_anime("Attack on Titan", year=2013)
        assert res is not None
        assert res["id"] == 16498
        assert res["idMal"] == 16498
        assert res["title_preferred"] == "Attack on Titan"


@pytest.mark.asyncio
async def test_anilist_client_update_progress_and_rating(runtime):
    client = AniListClient(
        access_token="valid_token",
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )

    # 1. Update Progress
    mock_progress_data = {
        "data": {
            "SaveMediaListEntry": {
                "id": 8888,
                "mediaId": 16498,
                "status": "CURRENT",
                "progress": 5,
            }
        }
    }
    with patch.object(client, "execute_query", new_callable=AsyncMock) as mock_query:
        mock_query.return_value = mock_progress_data
        res = await client.update_progress(media_id=16498, episode=5)
        assert res["status"] == "success"
        assert res["data"]["progress"] == 5

        # 2. Update Rating (10-point scale)
        mock_rating_data = {"data": {"SaveMediaListEntry": {"id": 8888, "mediaId": 16498, "score": 9.0}}}
        mock_query.return_value = mock_rating_data
        res_r = await client.update_rating(media_id=16498, rating=9.0)
        assert res_r["status"] == "success"
        assert res_r["data"]["score"] == 9.0


def test_mal_client_auth_and_persistence(tmp_path, runtime):
    token_file = tmp_path / "mal_tokens.json"
    client = MyAnimeListClient(
        client_id="mal_cid",
        client_secret="mal_sec",
        tokens_file=token_file,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )

    assert not client.is_authenticated()
    client.save_tokens({"access_token": "mal_token_xyz", "user_name": "L_Lawliet", "user_id": 777})
    assert client.is_authenticated()
    assert client.user_name == "L_Lawliet"
    assert token_file.exists()

    # Re-instantiate
    client2 = MyAnimeListClient(
        tokens_file=token_file,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )
    assert client2.is_authenticated()
    assert client2.user_name == "L_Lawliet"

    client2.delete_tokens()
    assert not client2.is_authenticated()
    assert not token_file.exists()


@pytest.mark.asyncio
async def test_mal_client_check_connection_and_search(runtime):
    client = MyAnimeListClient(
        access_token="test_mal_tok",
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )

    # 1. Connection check
    mock_user_resp = MagicMock()
    mock_user_resp.status_code = 200
    mock_user_resp.json.return_value = {
        "id": 777,
        "name": "LightYagami",
        "picture": "https://myanimelist.net/avatar.jpg",
    }

    mock_search_resp = MagicMock()
    mock_search_resp.status_code = 200
    mock_search_resp.json.return_value = {
        "data": [
            {
                "node": {
                    "id": 16498,
                    "title": "Shingeki no Kyojin",
                    "num_episodes": 25,
                }
            }
        ]
    }

    mock_http = AsyncMock()
    mock_http.get.side_effect = [mock_user_resp, mock_search_resp]

    with patch.object(client, "get_client", return_value=mock_http):
        conn = await client.check_connection()
        assert conn["status"] == "connected"
        assert conn["user"] == "LightYagami"

        results = await client.search_anime("Attack on Titan")
        assert results is not None
        assert results["id"] == 16498
        assert results["title"] == "Shingeki no Kyojin"


@pytest.mark.asyncio
async def test_mal_client_update_progress_and_rating(runtime):
    client = MyAnimeListClient(
        access_token="valid_mal_tok",
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "status": "watching",
        "score": 9,
        "num_episodes_watched": 4,
    }

    mock_http = AsyncMock()
    mock_http.patch.return_value = mock_resp

    with patch.object(client, "get_client", return_value=mock_http):
        # Progress
        res = await client.update_progress(anime_id=16498, episode=4)
        assert res["status"] == "success"
        assert res["data"]["num_episodes_watched"] == 4

        # Rating
        res_r = await client.update_rating(anime_id=16498, rating=9)
        assert res_r["status"] == "success"
        assert res_r["data"]["score"] == 9


def test_anime_resolver_title_normalization(runtime):
    resolver = AnimeResolver(config=runtime.Config)

    # Brackets and parentheses cleaning
    clean1 = resolver.clean_title("[SubsPlease] Sousou no Frieren [1080p]")
    assert clean1 == "Sousou no Frieren"

    clean2 = resolver.clean_title("Attack on Titan (2024) (TV)")
    assert clean2 == "Attack on Titan"

    clean3 = resolver.clean_title("[Erai-raws] Jujutsu Kaisen [Dual Audio]")
    assert clean3 == "Jujutsu Kaisen"


@pytest.mark.asyncio
async def test_anime_resolver_direct_ids(tmp_path, runtime):
    mock_ani = MagicMock()
    mock_ani.get_media_by_id = AsyncMock(
        return_value={
            "id": 16498,
            "idMal": 16498,
            "title_preferred": "Attack on Titan",
            "format": "TV",
            "episodes": 25,
        }
    )
    resolver = AnimeResolver(anilist_client=mock_ani, cache_file=tmp_path / "direct_cache.json", config=runtime.Config)
    media = ParsedMedia(
        event="media.scrobble",
        username="selits",
        media_type="episode",
        title="To You, in 2000 Years",
        show_title="Shingeki no Kyojin",
        season=1,
        episode=1,
        progress=100.0,
        ids={"anilist": 16498, "mal": 16498},
    )

    info = await resolver.resolve(media)
    assert info is not None
    assert info["is_anime"] is True
    assert info["anilist_id"] == 16498
    assert info["mal_id"] == 16498
    assert info["source"] == "direct_id"


@pytest.mark.asyncio
async def test_anime_resolver_caching_and_negative_cache(tmp_path, runtime):
    cache_file = tmp_path / "anime_cache.json"
    mock_anilist = MagicMock()
    resolver = AnimeResolver(anilist_client=mock_anilist, cache_file=cache_file, config=runtime.Config)

    # 1. Non-anime show (negative caching)
    media_non_anime = ParsedMedia(
        event="media.scrobble",
        username="selits",
        media_type="episode",
        title="Ozymandias",
        show_title="Breaking Bad",
        season=5,
        episode=14,
        progress=100.0,
    )
    mock_anilist.search_anime = AsyncMock(return_value=None)

    info_non = await resolver.resolve(media_non_anime)
    assert info_non is None
    assert mock_anilist.search_anime.call_count == 1
    assert cache_file.exists()

    # Second check should hit negative disk cache without calling search_anime
    mock_anilist.search_anime.reset_mock()
    info_non_cached = await resolver.resolve(media_non_anime)
    assert info_non_cached is None
    assert mock_anilist.search_anime.call_count == 0

    # 2. Anime show (positive caching)
    media_anime = ParsedMedia(
        event="media.scrobble",
        username="selits",
        media_type="episode",
        title="The End of the Journey",
        show_title="Frieren: Beyond Journey's End",
        show_year=2023,
        season=1,
        episode=1,
        progress=100.0,
    )
    mock_anilist.search_anime = AsyncMock(
        return_value={
            "id": 154587,
            "year": 2023,
            "idMal": 52991,
            "title_preferred": "Frieren: Beyond Journey's End",
            "format": "TV",
            "episodes": 28,
        }
    )

    info_anime = await resolver.resolve(media_anime)
    assert info_anime is not None
    assert info_anime["is_anime"] is True
    assert info_anime["anilist_id"] == 154587
    assert info_anime["mal_id"] == 52991
    assert mock_anilist.search_anime.call_count == 1

    # Second check hits memory/disk cache
    mock_anilist.search_anime.reset_mock()
    info_anime_cached = await resolver.resolve(media_anime)
    assert info_anime_cached is not None
    assert info_anime_cached["is_anime"] is True
    assert info_anime_cached["anilist_id"] == 154587
    assert mock_anilist.search_anime.call_count == 0


@pytest.mark.asyncio
async def test_multi_tracker_4way_dispatch(runtime):
    mock_trakt = MagicMock()
    mock_trakt.is_authenticated.return_value = True
    mock_trakt.scrobble_start = AsyncMock(return_value={"action": "start"})
    mock_trakt.scrobble_stop = AsyncMock(return_value={"action": "scrobble"})
    mock_trakt.sync_ratings = AsyncMock(return_value={"added": {"episodes": 1}})

    mock_simkl = MagicMock()
    mock_simkl.is_enabled.return_value = True
    mock_simkl.is_authenticated.return_value = True
    mock_simkl.scrobble_start = AsyncMock(return_value={"result": "OK"})
    mock_simkl.scrobble_stop = AsyncMock(return_value={"result": "OK"})
    mock_simkl.sync_ratings = AsyncMock(return_value={"result": "OK"})

    mock_anilist = MagicMock()
    mock_anilist.is_enabled.return_value = True
    mock_anilist.is_authenticated.return_value = True
    mock_anilist.update_progress = AsyncMock(return_value={"status": "success"})
    mock_anilist.update_rating = AsyncMock(return_value={"status": "success"})

    mock_mal = MagicMock()
    mock_mal.is_enabled.return_value = True
    mock_mal.is_authenticated.return_value = True
    mock_mal.update_progress = AsyncMock(return_value={"status": "success"})
    mock_mal.update_rating = AsyncMock(return_value={"status": "success"})

    mock_resolver = MagicMock()
    mock_resolver.resolve = AsyncMock(
        return_value={
            "is_anime": True,
            "anilist_id": 16498,
            "mal_id": 16498,
            "episode_number": 1,
            "title": "Attack on Titan",
        }
    )

    manager = MultiTrackerManager(
        simkl_client=mock_simkl,
        anilist_client=mock_anilist,
        mal_client=mock_mal,
        anime_resolver=mock_resolver,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        notifier_service=runtime.notifier,
    )

    media = ParsedMedia(
        event="media.scrobble",
        username="selits",
        media_type="episode",
        title="To You, in 2000 Years",
        show_title="Attack on Titan",
        season=1,
        episode=1,
        progress=100.0,
    )

    # 1. 100% Scrobble dispatch (hits all 4 platforms)
    results = await manager.dispatch_scrobble(
        action="stop",
        media=media,
        trakt_client=mock_trakt,
        progress=100.0,
    )
    assert results["trakt"] is not None
    assert results["simkl"] is not None
    assert results["anilist"] is not None
    assert results["myanimelist"] is not None
    assert mock_trakt.scrobble_stop.called
    assert mock_simkl.scrobble_stop.called
    assert mock_anilist.update_progress.called
    assert mock_mal.update_progress.called

    # 2. Start playback dispatch: Trakt & Simkl get start, AniList & MAL are skipped (progress < threshold)
    mock_anilist.update_progress.reset_mock()
    mock_mal.update_progress.reset_mock()
    media_start = media.model_copy(update={"event": "media.play", "progress": 5.0})
    start_results = await manager.dispatch_scrobble(
        action="start",
        media=media_start,
        trakt_client=mock_trakt,
        progress=5.0,
    )
    assert mock_trakt.scrobble_start.called
    assert mock_simkl.scrobble_start.called
    assert start_results["anilist"] is None
    assert start_results["myanimelist"] is None
    assert not mock_anilist.update_progress.called
    assert not mock_mal.update_progress.called

    # 3. Rating dispatch (hits all 4 platforms)
    rating_results = await manager.dispatch_rating(
        media=media,
        rating=10,
        trakt_client=mock_trakt,
    )
    assert rating_results["trakt"] is not None
    assert rating_results["simkl"] is not None
    assert rating_results["anilist"] is not None
    assert rating_results["myanimelist"] is not None
    assert mock_anilist.update_rating.called
    assert mock_mal.update_rating.called


@pytest.mark.asyncio
async def test_multi_tracker_non_anime_skips_anime_trackers(runtime):
    mock_trakt = MagicMock()
    mock_trakt.is_authenticated.return_value = True
    mock_trakt.scrobble_stop = AsyncMock(return_value={"action": "scrobble"})

    mock_simkl = MagicMock()
    mock_simkl.is_enabled.return_value = True
    mock_simkl.is_authenticated.return_value = True
    mock_simkl.scrobble_stop = AsyncMock(return_value={"result": "OK"})

    mock_anilist = MagicMock()
    mock_anilist.is_enabled.return_value = True
    mock_anilist.is_authenticated.return_value = True
    mock_anilist.update_progress = AsyncMock()

    mock_mal = MagicMock()
    mock_mal.is_enabled.return_value = True
    mock_mal.is_authenticated.return_value = True
    mock_mal.update_progress = AsyncMock()

    mock_resolver = MagicMock()
    mock_resolver.resolve = AsyncMock(return_value=None)

    manager = MultiTrackerManager(
        simkl_client=mock_simkl,
        anilist_client=mock_anilist,
        mal_client=mock_mal,
        anime_resolver=mock_resolver,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        notifier_service=runtime.notifier,
    )

    media_movie = ParsedMedia(
        event="media.scrobble",
        username="selits",
        media_type="movie",
        title="Dune: Part Two",
        year=2024,
        progress=100.0,
    )

    results = await manager.dispatch_scrobble(
        action="stop",
        media=media_movie,
        trakt_client=mock_trakt,
        progress=100.0,
    )
    assert results["trakt"] is not None
    assert results["simkl"] is not None
    assert results["anilist"] is None
    assert results["myanimelist"] is None
    assert not mock_anilist.update_progress.called
    assert not mock_mal.update_progress.called


@pytest.mark.asyncio
async def test_anime_fastapi_endpoints(offline_anime_resolution, runtime):
    client = make_async_test_client(runtime.app)

    # 1. AniList Status Demo
    res_ani_demo = await client.get("/api/anilist/status?demo=true")
    assert res_ani_demo.status_code == 200
    assert res_ani_demo.json()["authenticated"] is True
    assert res_ani_demo.json()["user"] == "demo_otaku"

    # 2. MAL Status Demo
    res_mal_demo = await client.get("/api/mal/status?demo=true")
    assert res_mal_demo.status_code == 200
    assert res_mal_demo.json()["authenticated"] is True
    assert res_mal_demo.json()["user"] == "demo_otaku"

    # 3. /api/anime/resolve diagnostic endpoint
    res_resolve = await client.get("/api/anime/resolve?title=Sousou%20no%20Frieren&year=2023")
    assert res_resolve.status_code == 200
    data = res_resolve.json()
    offline_anime_resolution.assert_awaited_once()
    assert "is_anime" in data
    assert "title" in data
    assert "resolved" in data

    # 4. Token submission admin authentication
    orig_secret = runtime.Config.WEBHOOK_SECRET
    try:
        runtime.Config.WEBHOOK_SECRET = "admintoken123"

        # Unauthorized
        client.cookies.clear()
        res_unauth = await client.post("/api/anilist/token", json={"token": "some_token"})
        assert res_unauth.status_code == 401

        res_mal_unauth = await client.post("/api/mal/token", json={"token": "some_token"})
        assert res_mal_unauth.status_code == 401

        # Authorized with invalid token should fail connection
        client.cookies.set("admin_token", "admintoken123")
        with patch.object(runtime.anilist, "check_connection", new_callable=AsyncMock) as mock_conn:
            mock_conn.return_value = {"status": "error", "error": "Invalid token"}
            res_bad = await client.post("/api/anilist/token", json={"token": "invalid_tok"})
            assert res_bad.status_code == 400

        with patch.object(runtime.mal, "check_connection", new_callable=AsyncMock) as mock_conn:
            mock_conn.return_value = {"status": "error", "error": "Invalid token"}
            res_bad_mal = await client.post("/api/mal/token", json={"token": "invalid_tok"})
            assert res_bad_mal.status_code == 400

        # Authorized with valid token
        with (
            patch.object(runtime.anilist, "check_connection", new_callable=AsyncMock) as mock_conn,
            patch.object(runtime.anilist, "save_tokens") as mock_save,
        ):
            mock_conn.return_value = {"status": "connected", "user": "ShinjiIkari", "id": 1}
            res_good = await client.post("/api/anilist/token", json={"token": "good_token"})
            assert res_good.status_code == 200
            assert res_good.json()["user"] == "ShinjiIkari"
            assert mock_save.called

        # Disconnect endpoints
        with patch.object(runtime.anilist, "delete_tokens") as mock_del:
            res_disc = await client.post("/api/anilist/disconnect")
            assert res_disc.status_code == 200
            assert mock_del.called

        with patch.object(runtime.mal, "delete_tokens") as mock_del:
            res_disc_mal = await client.post("/api/mal/disconnect")
            assert res_disc_mal.status_code == 200
            assert mock_del.called

        # Auth portal pages
        client.cookies.clear()
        assert (await client.get("/auth/anilist")).status_code == 401
        assert (await client.get("/auth/mal")).status_code == 401

        client.cookies.set("admin_token", "admintoken123")
        res_page_ani = await client.get("/auth/anilist")
        assert res_page_ani.status_code == 200
        assert "AniList Anime Tracker" in res_page_ani.text

        res_page_mal = await client.get("/auth/mal")
        assert res_page_mal.status_code == 200
        assert "MyAnimeList (MAL) Integration" in res_page_mal.text

    finally:
        runtime.Config.WEBHOOK_SECRET = orig_secret
        runtime.anilist.access_token = None
        runtime.anilist.user_name = None
        runtime.anilist.user_id = None
        runtime.mal.access_token = None
        runtime.mal.user_name = None
        runtime.mal.user_id = None
        client.cookies.clear()


@pytest.mark.asyncio
async def test_dashboard_renders_anime_tracking_card_and_modals(runtime):
    """Verify that the dashboard template renders the Anime card, modal dialogs, and triggers."""
    client = make_async_test_client(runtime.app)
    resp = await client.get("/")
    assert resp.status_code == 200
    html = resp.text + await dashboard_asset_text(client)

    assert "Anime Tracking Engine" in html
    assert "anilist-modal" in html
    assert "mal-modal" in html
    assert "openAnilistModal" in html
    assert "openMalModal" in html
    assert "submitAnilistToken" in html
    assert "submitMalToken" in html


@pytest.mark.asyncio
async def test_anime_resolver_episode_does_not_use_episode_air_year(tmp_path, runtime):
    """Episode air year must not leak into AniList search year when show_year is absent."""
    mock_anilist = MagicMock()
    mock_anilist.search_anime = AsyncMock(
        return_value={
            "id": 154587,
            "idMal": 52991,
            "title_preferred": "Sousou no Frieren",
            "format": "TV",
            "episodes": 28,
        }
    )
    resolver = AnimeResolver(
        anilist_client=mock_anilist,
        cache_file=tmp_path / "episode_year_cache.json",
        config=runtime.Config,
    )

    ep_without_show_year = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="The End of the World",
        show_title="Frieren: Beyond Journey's End",
        season=1,
        episode=17,
        year=2024,
        progress=100.0,
    )
    await resolver.resolve(ep_without_show_year)
    mock_anilist.search_anime.assert_awaited_once_with("Frieren: Beyond Journey's End", year=None)

    mock_anilist.search_anime.reset_mock()
    ep_with_show_year = ep_without_show_year.model_copy(update={"show_year": 2023})
    await resolver.resolve(ep_with_show_year)
    mock_anilist.search_anime.assert_awaited_once_with("Frieren: Beyond Journey's End", year=2023)

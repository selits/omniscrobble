"""Tests for direct media-server-to-media-server reconciliation (Plex <-> Jellyfin / Emby)."""

from unittest.mock import AsyncMock

import pytest

from app.services.eligibility import require_media_send
from app.services.incognito_manager import PlaybackSessionIdentity
from app.services.server_reconciliation import compare_media_servers, normalize_server_pair
from tests.helpers import make_async_test_client


def _configure_pair(manager, *, source: str = "plex", target: str = "jellyfin", src_lib=None, tgt_lib=None) -> dict:
    src_lib = src_lib or {"movies": [], "episodes": []}
    tgt_lib = tgt_lib or {"movies": [], "episodes": []}
    clients = {}

    async def _send_watched(_rating_key: str) -> bool:
        require_media_send()
        return True

    async def _send_rating(_rating_key: str, _rating: float) -> bool:
        require_media_send()
        return True

    for srv, lib in ((source, src_lib), (target, tgt_lib)):
        manager.settings.set_server_enabled(srv, True)
        cli = manager.get_server_client(srv)
        if srv == "plex":
            cli.base_url = "http://plex.example.invalid:32400"
            cli.token = "plex-fixture-token"
        elif srv == "jellyfin":
            cli.base_url = "http://jellyfin.example.invalid:8096"
            cli.token = "jf-fixture-token"
            cli.user_id = "jf-user-1"
        else:
            cli.base_url = "http://emby.example.invalid:8096"
            cli.token = "emby-fixture-token"
            cli.user_id = "emby-user-1"
        cli.get_library_sections = AsyncMock(
            return_value=[
                {"key": f"{srv}-mov", "title": "Movies", "type": "movie"},
                {"key": f"{srv}-tv", "title": "TV Shows", "type": "show"},
            ]
        )
        cli.get_movies = AsyncMock(return_value=lib["movies"])
        cli.get_episodes = AsyncMock(return_value=lib["episodes"])
        cli.mark_as_watched = AsyncMock(side_effect=_send_watched)
        cli.mark_as_unwatched = AsyncMock(return_value=True)
        cli.set_user_rating = AsyncMock(side_effect=_send_rating)
        clients[srv] = cli
    return clients


def test_normalize_server_pair_validates_supported_distinct_servers():
    assert normalize_server_pair(" Plex ", "JELLYFIN") == ("plex", "jellyfin")
    assert normalize_server_pair("jellyfin", "emby") == ("jellyfin", "emby")
    for pair in (("plex", "plex"), ("trakt", "plex"), ("plex", "kodi"), ("", "jellyfin")):
        with pytest.raises(ValueError):
            normalize_server_pair(*pair)


def test_compare_media_servers_matches_strictly_by_canonical_guids():
    src_movies = [
        {"rating_key": "p-1", "title": "By IMDb", "year": 2021, "ids": {"imdb": "TT1160419"}, "is_watched": True},
        {"rating_key": "p-2", "title": "By TMDB", "year": 2024, "ids": {"tmdb": "693134"}, "is_watched": False},
        {
            "rating_key": "p-3",
            "title": "By TVDB",
            "year": 2019,
            "ids": {"tvdb": "888"},
            "is_watched": False,
            "user_rating": 9.0,
        },
        {"rating_key": "p-title", "title": "Title Only Same Name", "year": 2020, "ids": {}, "is_watched": True},
        {
            "rating_key": "p-conflict",
            "title": "Conflicting IDs",
            "year": 2022,
            "ids": {"imdb": "tt9000001", "tmdb": "111"},
            "is_watched": True,
        },
        {
            "rating_key": "p-dup",
            "title": "Duplicate Target Copy",
            "year": 2023,
            "ids": {"tmdb": "777"},
            "is_watched": True,
        },
        {"rating_key": "p-src-dup-a", "title": "Dup Source", "year": 2023, "ids": {"tmdb": "778"}, "is_watched": True},
        {"rating_key": "p-src-dup-b", "title": "Dup Source", "year": 2023, "ids": {"tmdb": "778"}, "is_watched": False},
        {
            "rating_key": "p-both",
            "title": "Watched Beats Rating",
            "year": 2018,
            "ids": {"tmdb": "555"},
            "is_watched": True,
            "user_rating": 8.0,
        },
    ]
    tgt_movies = [
        {"rating_key": "j-1", "title": "Renamed Copy", "year": 2021, "ids": {"imdb": "tt1160419"}, "is_watched": False},
        {"rating_key": "j-2", "title": "By TMDB", "year": 2024, "ids": {"tmdb": 693134}, "is_watched": True},
        {
            "rating_key": "j-3",
            "title": "By TVDB",
            "year": 2019,
            "ids": {"tvdb": 888},
            "is_watched": False,
            "user_rating": None,
        },
        {"rating_key": "j-title", "title": "Title Only Same Name", "year": 2020, "ids": {}, "is_watched": False},
        {
            "rating_key": "j-conflict",
            "title": "Conflicting IDs",
            "year": 2022,
            "ids": {"imdb": "tt9000001", "tmdb": "222"},
            "is_watched": False,
        },
        {
            "rating_key": "j-dup-a",
            "title": "Duplicate Target Copy",
            "year": 2023,
            "ids": {"tmdb": "777"},
            "is_watched": False,
        },
        {
            "rating_key": "j-dup-b",
            "title": "Duplicate Target Copy",
            "year": 2023,
            "ids": {"tmdb": "777"},
            "is_watched": False,
        },
        {"rating_key": "j-src-dup", "title": "Dup Source", "year": 2023, "ids": {"tmdb": "778"}, "is_watched": False},
        {
            "rating_key": "j-both",
            "title": "Watched Beats Rating",
            "year": 2018,
            "ids": {"tmdb": "555"},
            "is_watched": False,
            "user_rating": 5.0,
        },
    ]
    src_episodes = [
        {
            "rating_key": "pe-1",
            "series_title": "Severance",
            "series_ids": {"tvdb": "371980"},
            "season": 1,
            "episode": 2,
            "title": "Half Loop",
            "ids": {},
            "is_watched": True,
        },
        {
            "rating_key": "pe-2",
            "series_title": "Show",
            "series_ids": {},
            "season": 1,
            "episode": 1,
            "title": "Episode ID Match",
            "ids": {"imdb": "tt1234567"},
            "is_watched": True,
            "user_rating": None,
        },
        {
            "rating_key": "pe-no-id",
            "series_title": "No ID Show",
            "series_ids": {},
            "season": 1,
            "episode": 1,
            "title": "Pilot",
            "ids": {},
            "is_watched": True,
        },
    ]
    tgt_episodes = [
        {
            "rating_key": "je-1",
            "series_title": "Severance Renamed",
            "series_ids": {"tvdb": 371980},
            "season": 1,
            "episode": 2,
            "title": "Half Loop",
            "ids": {},
            "is_watched": False,
        },
        {
            "rating_key": "je-2",
            "series_title": "Show",
            "series_ids": {},
            "season": 1,
            "episode": 1,
            "title": "Episode ID Match",
            "ids": {"imdb": "tt1234567"},
            "is_watched": True,
            "user_rating": 7.0,
        },
        {
            "rating_key": "je-no-id",
            "series_title": "No ID Show",
            "series_ids": {},
            "season": 1,
            "episode": 1,
            "title": "Pilot",
            "ids": {},
            "is_watched": False,
        },
    ]

    diff = compare_media_servers("plex", "jellyfin", src_movies, tgt_movies, src_episodes, tgt_episodes, ratings=True)
    by_action = [(d["type"], d["title"], d["action_recommended"], d["rating_key"], d["status"]) for d in diff]
    assert by_action == [
        ("movie", "By IMDb", "mark_jellyfin_watched", "j-1", "source_only"),
        ("movie", "By TMDB", "mark_plex_watched", "p-2", "target_only"),
        ("movie", "By TVDB", "sync_rating_to_jellyfin", "j-3", "rating_mismatch"),
        ("movie", "Watched Beats Rating", "mark_jellyfin_watched", "j-both", "source_only"),
        ("episode", "Half Loop", "mark_jellyfin_watched", "je-1", "source_only"),
        ("episode", "Episode ID Match", "sync_rating_to_plex", "pe-2", "rating_mismatch"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("source", "target"), [("plex", "jellyfin"), ("plex", "emby"), ("jellyfin", "emby")])
async def test_direct_server_to_server_sync_works_without_trakt_across_all_pairs(runtime, source, target):
    runtime.settings_mgr.set_tracker_enabled("trakt", False)
    runtime.trakt.is_authenticated = lambda: False

    manager = runtime.reverse_sync_mgr
    clients = _configure_pair(
        manager,
        source=source,
        target=target,
        src_lib={
            "movies": [
                {
                    "rating_key": "src-mov-1",
                    "title": "Dune",
                    "year": 2021,
                    "ids": {"imdb": "tt1160419"},
                    "is_watched": True,
                    "duration_ms": 9_300_000,
                },
                {
                    "rating_key": "src-mov-2",
                    "title": "Arrival",
                    "year": 2016,
                    "ids": {"tmdb": "329865"},
                    "is_watched": False,
                    "user_rating": 9.0,
                    "duration_ms": 6_960_000,
                },
            ],
            "episodes": [],
        },
        tgt_lib={
            "movies": [
                {
                    "rating_key": "tgt-mov-1",
                    "title": "Dune",
                    "year": 2021,
                    "ids": {"imdb": "tt1160419"},
                    "is_watched": False,
                },
                {
                    "rating_key": "tgt-mov-2",
                    "title": "Arrival",
                    "year": 2016,
                    "ids": {"tmdb": "329865"},
                    "is_watched": False,
                    "user_rating": None,
                },
            ],
            "episodes": [],
        },
    )

    assert manager.is_server_to_server_configured(source, target)
    assert manager.get_public_status()["server_to_server_ready"] is True

    async with make_async_test_client(runtime.app) as client:
        diff_res = await client.get(
            f"/api/sync/diff?mode=server_to_server&source_server={source}&target_server={target}"
        )
        assert diff_res.status_code == 200
        assert diff_res.json()["count"] == 2

        preview_res = await client.post(
            "/api/sync/reconcile/preview",
            json={"mode": "server_to_server", "source_server": source, "target_server": target},
        )
        assert preview_res.status_code == 200
        preview = preview_res.json()
        assert preview["mode"] == "server_to_server"
        assert preview["source_server"] == source
        assert preview["target_server"] == target
        assert preview["total"] == 2
        assert preview["warnings"] == []

        apply_res = await client.post(
            "/api/sync/reconcile",
            json={
                "preview_id": preview["preview_id"],
                "mode": "server_to_server",
                "source_server": source,
                "target_server": target,
            },
        )
        assert apply_res.status_code == 200
        applied = apply_res.json()
        assert applied["reconciled"] == 2
        assert applied["failed"] == 0

    clients[target].mark_as_watched.assert_awaited_once_with("tgt-mov-1")
    clients[target].set_user_rating.assert_awaited_once_with("tgt-mov-2", 9.0)
    clients[source].mark_as_unwatched.assert_not_awaited()
    clients[target].mark_as_unwatched.assert_not_awaited()
    assert manager.loop_prevention.is_ignored(f"{target}:native:tgt-mov-1")
    assert manager.loop_prevention.is_ignored(f"{target}:imdb:tt1160419")
    assert manager.loop_prevention.is_ignored(f"{target}:native:tgt-mov-2")
    assert manager.loop_prevention.is_ignored(f"{target}:tmdb:329865")


@pytest.mark.asyncio
async def test_server_to_server_validates_pairs_unconfigured_and_direction_and_stale_preview(runtime):
    manager = runtime.reverse_sync_mgr
    async with make_async_test_client(runtime.app) as client:
        for url in (
            "/api/sync/diff?mode=server_to_server&source_server=plex&target_server=plex",
            "/api/sync/diff?mode=server_to_server&source_server=plex&target_server=kodi",
        ):
            bad = await client.get(url)
            assert bad.status_code == 400

        bad_prev = await client.post(
            "/api/sync/reconcile/preview",
            json={"mode": "server_to_server", "source_server": "emby", "target_server": "emby"},
        )
        assert bad_prev.status_code == 400

        bad_exec = await client.post(
            "/api/sync/reconcile",
            json={"mode": "server_to_server", "source_server": "plex", "target_server": "invalid"},
        )
        assert bad_exec.status_code == 400

        unconf_diff = await client.get("/api/sync/diff?mode=server_to_server&source_server=plex&target_server=jellyfin")
        assert unconf_diff.status_code == 200
        assert unconf_diff.json()["diff"] == []
        assert set(unconf_diff.json()["scan_warnings"]) == {"plex_unconfigured", "jellyfin_unconfigured"}

        unconf_prev = await client.post(
            "/api/sync/reconcile/preview",
            json={"mode": "server_to_server", "source_server": "plex", "target_server": "jellyfin"},
        )
        assert unconf_prev.status_code == 502

    clients = _configure_pair(
        manager,
        source="plex",
        target="jellyfin",
        src_lib={
            "movies": [
                {
                    "rating_key": "p1",
                    "title": "Source Film",
                    "ids": {"tmdb": "101"},
                    "is_watched": True,
                    "duration_ms": 6_000_000,
                },
                {"rating_key": "p2", "title": "Target Film", "ids": {"tmdb": "102"}, "is_watched": False},
            ],
            "episodes": [],
        },
        tgt_lib={
            "movies": [
                {"rating_key": "j1", "title": "Source Film", "ids": {"tmdb": "101"}, "is_watched": False},
                {
                    "rating_key": "j2",
                    "title": "Target Film",
                    "ids": {"tmdb": "102"},
                    "is_watched": True,
                    "duration_ms": 6_000_000,
                },
            ],
            "episodes": [],
        },
    )

    async with make_async_test_client(runtime.app) as client:
        one_way = await client.post(
            "/api/sync/reconcile/preview",
            json={
                "mode": "server_to_server",
                "source_server": "plex",
                "target_server": "jellyfin",
                "direction": "source_to_target",
            },
        )
        assert one_way.status_code == 200
        preview_one = one_way.json()
        assert [row["title"] for row in preview_one["items"]] == ["Source Film"]

        # Mismatched target_server in apply rejects with 409 without consuming/mutating
        mismatch = await client.post(
            "/api/sync/reconcile",
            json={
                "preview_id": preview_one["preview_id"],
                "mode": "server_to_server",
                "source_server": "plex",
                "target_server": "emby",
            },
        )
        assert mismatch.status_code == 409

        # Settings change invalidates subsequent preview
        two_way = await client.post(
            "/api/sync/reconcile/preview",
            json={"mode": "server_to_server", "source_server": "plex", "target_server": "jellyfin"},
        )
        pid = two_way.json()["preview_id"]
        manager.update_config(jellyfin_url="http://replacement.example.invalid:8096")
        stale = await client.post("/api/sync/reconcile", json={"preview_id": pid})
        assert stale.status_code == 409
        clients["jellyfin"].mark_as_watched.assert_not_awaited()
        clients["plex"].mark_as_watched.assert_not_awaited()


@pytest.mark.asyncio
async def test_server_to_server_honors_incognito_pauses_exclusions_filters_and_disabled_dest(runtime):
    manager = runtime.reverse_sync_mgr
    incognito = runtime.incognito_mgr
    now = runtime.clock()
    incognito.activate_pause("global", None, duration_seconds=600)
    ep_decision = incognito.decide_viewing(
        PlaybackSessionIdentity(
            source_service="plex",
            server_instance_id="plex-srv-1",
            upstream_account_id="owner",
            playback_session_id="sess-ep-1",
            player_id="Player",
        ),
        owner_id="owner",
        started_at=now - 1.0,
        ended_at=now + 10.0,
        media_type="episode",
        canonical_ids={"series:tvdb": "999111"},
        season_number=1,
        episode_number=1,
    )
    mov_decision = incognito.decide_viewing(
        PlaybackSessionIdentity(
            source_service="plex",
            server_instance_id="plex-srv-1",
            upstream_account_id="owner",
            playback_session_id="sess-mov-1",
            player_id="Player",
        ),
        owner_id="owner",
        started_at=now - 1.0,
        ended_at=now + 10.0,
        media_type="movie",
        canonical_ids={"tmdb": "999222"},
    )
    assert ep_decision.decision == "private"
    assert mov_decision.decision == "private"
    incognito.resume_pause("global", None)

    clients = _configure_pair(
        manager,
        source="plex",
        target="jellyfin",
        src_lib={
            "movies": [
                {
                    "rating_key": "p-public",
                    "title": "Public Film",
                    "year": 2022,
                    "ids": {"tmdb": "401"},
                    "is_watched": True,
                    "last_viewed_at": int(now) + 120,
                    "duration_ms": 5_400_000,
                },
                {
                    "rating_key": "p-secret-mov",
                    "title": "Secret Movie",
                    "year": 2022,
                    "ids": {"tmdb": "999222"},
                    "is_watched": True,
                    "last_viewed_at": int(now) + 5,
                    "duration_ms": 5_400_000,
                },
                {
                    "rating_key": "p-short",
                    "title": "Short Clip",
                    "year": 2022,
                    "ids": {"tmdb": "402"},
                    "is_watched": True,
                    "last_viewed_at": int(now) + 120,
                    "duration_ms": 90_000,
                },
            ],
            "episodes": [
                {
                    "rating_key": "p-public-ep",
                    "series_title": "Public Series",
                    "series_ids": {"tvdb": "888222"},
                    "season": 1,
                    "episode": 1,
                    "title": "Public Pilot",
                    "ids": {},
                    "is_watched": True,
                    "last_viewed_at": int(now) + 120,
                    "duration_ms": 2_700_000,
                },
                {
                    "rating_key": "p-secret-ep",
                    "series_title": "Hidden Series",
                    "series_ids": {"tvdb": "999111"},
                    "season": 1,
                    "episode": 1,
                    "title": "Secret Pilot",
                    "ids": {},
                    "is_watched": True,
                    "last_viewed_at": int(now) + 5,
                    "duration_ms": 2_700_000,
                },
            ],
        },
        tgt_lib={
            "movies": [
                {
                    "rating_key": "j-public",
                    "title": "Public Film",
                    "year": 2022,
                    "ids": {"tmdb": "401"},
                    "is_watched": False,
                },
                {
                    "rating_key": "j-secret-mov",
                    "title": "Secret Movie",
                    "year": 2022,
                    "ids": {"tmdb": "999222"},
                    "is_watched": False,
                },
                {
                    "rating_key": "j-short",
                    "title": "Short Clip",
                    "year": 2022,
                    "ids": {"tmdb": "402"},
                    "is_watched": False,
                },
            ],
            "episodes": [
                {
                    "rating_key": "j-public-ep",
                    "series_title": "Public Series",
                    "series_ids": {"tvdb": "888222"},
                    "season": 1,
                    "episode": 1,
                    "title": "Public Pilot",
                    "ids": {},
                    "is_watched": False,
                },
                {
                    "rating_key": "j-secret-ep",
                    "series_title": "Hidden Series",
                    "series_ids": {"tvdb": "999111"},
                    "season": 1,
                    "episode": 1,
                    "title": "Secret Pilot",
                    "ids": {},
                    "is_watched": False,
                },
            ],
        },
    )

    async with make_async_test_client(runtime.app) as client:
        # Sticky exclusions and short-clip filter omit private items without exposing titles
        diff_res = await client.get("/api/sync/diff?mode=server_to_server&source_server=plex&target_server=jellyfin")
        assert diff_res.status_code == 200
        assert [row["title"] for row in diff_res.json()["diff"]] == ["Public Film", "Public Pilot"]

        prev = await client.post(
            "/api/sync/reconcile/preview",
            json={"mode": "server_to_server", "source_server": "plex", "target_server": "jellyfin"},
        )
        assert prev.status_code == 200
        body = prev.json()
        assert [row["title"] for row in body["items"]] == ["Public Film", "Public Pilot"]
        assert "Secret Pilot" not in str(body["unresolved"])
        assert "Secret Movie" not in str(body["unresolved"])
        assert "Short Clip" not in str(body["unresolved"])
        assert all(
            entry == {"reason": "Viewing held by the current media or occurrence policy."}
            for entry in body["unresolved"]
        )

        # Activating global Incognito pause between preview and apply holds the write at the send boundary
        incognito.activate_pause("global", None, duration_seconds=600)
        held_apply = await client.post("/api/sync/reconcile", json={"preview_id": body["preview_id"]})
        assert held_apply.status_code == 200
        assert held_apply.json()["skipped"] == 2
        assert held_apply.json()["reconciled"] == 0
        clients["jellyfin"].mark_as_watched.assert_not_awaited()
        assert not manager.loop_prevention.is_ignored("jellyfin:native:j-public")
        assert not manager.loop_prevention.is_ignored("jellyfin:native:j-public-ep")

        # Resuming allows public items after rescan unless destination server is disabled
        incognito.resume_pause("global", None)
        prev2 = await client.post(
            "/api/sync/reconcile/preview",
            json={"mode": "server_to_server", "source_server": "plex", "target_server": "jellyfin"},
        )
        runtime.settings_mgr.set_server_enabled("jellyfin", False)
        disabled_apply = await client.post("/api/sync/reconcile", json={"preview_id": prev2.json()["preview_id"]})
        assert disabled_apply.json()["skipped"] == 2
        clients["jellyfin"].mark_as_watched.assert_not_awaited()


@pytest.mark.asyncio
async def test_server_to_server_demo_mode_leaves_live_state_untouched(runtime):
    manager = runtime.reverse_sync_mgr
    manager._last_diff = [{"id": "live-sentinel"}]
    snapshot = manager._sync_progress.copy()

    async with make_async_test_client(runtime.app) as client:
        diff_res = await client.get(
            "/api/sync/diff?demo=true&mode=server_to_server&source_server=plex&target_server=emby"
        )
        assert diff_res.status_code == 200
        rows = diff_res.json()["diff"]
        assert len(rows) >= 3
        assert all(row["mode"] == "server_to_server" for row in rows)

        prev_res = await client.post(
            "/api/sync/reconcile/preview?demo=true",
            json={"mode": "server_to_server", "source_server": "plex", "target_server": "emby"},
        )
        assert prev_res.status_code == 200
        assert prev_res.json()["total"] == len(rows)

        exec_res = await client.post(
            "/api/sync/reconcile?demo=true",
            json={
                "preview_id": prev_res.json()["preview_id"],
                "mode": "server_to_server",
                "source_server": "plex",
                "target_server": "emby",
            },
        )
        assert exec_res.status_code == 200
        assert exec_res.json()["status"] == "success"
        assert exec_res.json()["reconciled"] == len(rows)

    assert manager._last_diff == [{"id": "live-sentinel"}]
    assert manager._sync_progress == snapshot


def test_compare_media_servers_ignores_malformed_ratings():
    src_movies = [
        {"rating_key": "p1", "title": "Bad Rating", "ids": {"tmdb": "1"}, "is_watched": True, "user_rating": "bad"},
        {
            "rating_key": "p2",
            "title": "NaN Rating",
            "ids": {"tmdb": "2"},
            "is_watched": True,
            "user_rating": float("nan"),
        },
        {"rating_key": "p3", "title": "Bool Rating", "ids": {"tmdb": "3"}, "is_watched": True, "user_rating": True},
        {"rating_key": "p4", "title": "Blank Rating", "ids": {"tmdb": "4"}, "is_watched": True, "user_rating": "  "},
    ]
    tgt_movies = [
        {"rating_key": "j1", "title": "Bad Rating", "ids": {"tmdb": "1"}, "is_watched": True, "user_rating": 8.0},
        {"rating_key": "j2", "title": "NaN Rating", "ids": {"tmdb": "2"}, "is_watched": True, "user_rating": None},
        {"rating_key": "j3", "title": "Bool Rating", "ids": {"tmdb": "3"}, "is_watched": True, "user_rating": None},
        {"rating_key": "j4", "title": "Blank Rating", "ids": {"tmdb": "4"}, "is_watched": True, "user_rating": None},
    ]
    diff = compare_media_servers("plex", "jellyfin", src_movies, tgt_movies, [], [], ratings=True)
    assert [(row["title"], row["action_recommended"], row["rating_to_apply"]) for row in diff] == [
        ("Bad Rating", "sync_rating_to_plex", 8.0)
    ]


@pytest.mark.asyncio
async def test_server_to_server_direction_mismatch_and_scan_failure_warnings(runtime):
    manager = runtime.reverse_sync_mgr
    clients = _configure_pair(
        manager,
        source="plex",
        target="jellyfin",
        src_lib={
            "movies": [
                {
                    "rating_key": "p1",
                    "title": "Source Film",
                    "ids": {"tmdb": "101"},
                    "is_watched": True,
                    "duration_ms": 6_000_000,
                }
            ],
            "episodes": [],
        },
        tgt_lib={
            "movies": [{"rating_key": "j1", "title": "Source Film", "ids": {"tmdb": "101"}, "is_watched": False}],
            "episodes": [],
        },
    )

    async with make_async_test_client(runtime.app) as client:
        prev = await client.post(
            "/api/sync/reconcile/preview",
            json={
                "mode": "server_to_server",
                "source_server": "plex",
                "target_server": "jellyfin",
                "direction": "source_to_target",
            },
        )
        assert prev.status_code == 200
        mismatch = await client.post(
            "/api/sync/reconcile",
            json={"preview_id": prev.json()["preview_id"], "direction": "target_to_source"},
        )
        assert mismatch.status_code == 409
        clients["jellyfin"].mark_as_watched.assert_not_awaited()

        clients["jellyfin"].get_library_sections = AsyncMock(side_effect=RuntimeError("boom"))
        failed_diff = await client.get("/api/sync/diff?mode=server_to_server&source_server=plex&target_server=jellyfin")
        assert failed_diff.status_code == 200
        assert failed_diff.json()["diff"] == []
        assert failed_diff.json()["scan_warnings"] == ["scan_failed:RuntimeError"]


@pytest.mark.asyncio
async def test_episode_echo_suppression_with_native_key_only(runtime):
    manager = runtime.reverse_sync_mgr
    clients = _configure_pair(
        manager,
        source="plex",
        target="jellyfin",
        src_lib={
            "movies": [],
            "episodes": [
                {
                    "rating_key": "plex-ep-99",
                    "series_title": "Severance",
                    "series_ids": {"tvdb": "371980"},
                    "season": 1,
                    "episode": 3,
                    "title": "In Perpetuity",
                    "ids": {},
                    "is_watched": True,
                    "duration_ms": 2_700_000,
                }
            ],
        },
        tgt_lib={
            "movies": [],
            "episodes": [
                {
                    "rating_key": "jf-ep-99",
                    "series_title": "Severance",
                    "series_ids": {"tvdb": "371980"},
                    "season": 1,
                    "episode": 3,
                    "title": "In Perpetuity",
                    "ids": {},
                    "is_watched": False,
                }
            ],
        },
    )

    diff = await manager.scan_discrepancies(mode="server_to_server", source_server="plex", target_server="jellyfin")
    assert len(diff) == 1
    result = await manager.execute_reconciliation(
        preview_items=diff, mode="server_to_server", source_server="plex", target_server="jellyfin"
    )
    assert result["reconciled"] == 1
    clients["jellyfin"].mark_as_watched.assert_awaited_once_with("jf-ep-99")

    async with make_async_test_client(runtime.app) as client:
        webhook = await client.post(
            "/webhook/jellyfin",
            json={
                "NotificationType": "UserDataSaved",
                "NotificationUsername": "owner",
                "UserId": "jf-user-1",
                "ServerId": "jf-srv-1",
                "ItemId": "jf-ep-99",
                "ItemType": "Episode",
                "Name": "In Perpetuity",
                "SeriesName": "Severance",
                "SeasonNumber": 1,
                "EpisodeNumber": 3,
                "RunTimeTicks": 27_000_000_000,
                "UserData": {"Played": True},
            },
        )
    assert webhook.status_code == 200
    assert webhook.json()["status"] == "ignored"
    assert webhook.json()["reason"] == "loop_prevention"
    assert webhook.json()["key"] == "jf-ep-99"


@pytest.mark.asyncio
async def test_mediabrowser_set_user_rating_rejects_silent_noop():
    import httpx

    from app.clients.jellyfin_api_client import JellyfinApiClient

    responses: list[httpx.Response] = [
        httpx.Response(200, json={"Rating": 9.0}),
        httpx.Response(204),
        httpx.Response(200, json={"Played": True, "IsFavorite": False, "Likes": None}),
        httpx.Response(200, json={"Rating": 4.0}),
        httpx.Response(400, text="Bad Request"),
    ]
    calls: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return responses.pop(0)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        jf = JellyfinApiClient(base_url="http://mock-jf:8096", token="tok", user_id="u1", client=http)
        assert await jf.set_user_rating("m1", 9.0) is True
        assert await jf.set_user_rating("m2", 9.0) is True
        assert await jf.set_user_rating("m3", 9.0) is False
        assert await jf.set_user_rating("m4", 9.0) is False
        assert await jf.set_user_rating("m5", 9.0) is False

    assert len(calls) == 5
    assert all("likes=" not in str(req.url) for req in calls)


@pytest.mark.asyncio
async def test_server_to_server_respects_runtime_sync_ratings_setting(runtime):
    manager = runtime.reverse_sync_mgr
    _configure_pair(
        manager,
        source="plex",
        target="jellyfin",
        src_lib={
            "movies": [
                {
                    "rating_key": "p-watch",
                    "title": "Watched Diff",
                    "ids": {"tmdb": "501"},
                    "is_watched": True,
                    "duration_ms": 5_400_000,
                },
                {
                    "rating_key": "p-rate",
                    "title": "Rating Diff",
                    "ids": {"tmdb": "502"},
                    "is_watched": True,
                    "user_rating": 9.0,
                    "duration_ms": 5_400_000,
                },
            ],
            "episodes": [],
        },
        tgt_lib={
            "movies": [
                {"rating_key": "j-watch", "title": "Watched Diff", "ids": {"tmdb": "501"}, "is_watched": False},
                {
                    "rating_key": "j-rate",
                    "title": "Rating Diff",
                    "ids": {"tmdb": "502"},
                    "is_watched": True,
                    "user_rating": 5.0,
                },
            ],
            "episodes": [],
        },
    )

    runtime.settings_mgr.update_reconciliation_settings({"sync_ratings": False})
    diff = await manager.scan_discrepancies(mode="server_to_server", source_server="plex", target_server="jellyfin")
    assert [(row["title"], row["status"]) for row in diff] == [("Watched Diff", "source_only")]

    runtime.settings_mgr.update_reconciliation_settings({"sync_ratings": True})
    diff_with_ratings = await manager.scan_discrepancies(
        mode="server_to_server", source_server="plex", target_server="jellyfin"
    )
    assert [(row["title"], row["status"]) for row in diff_with_ratings] == [
        ("Watched Diff", "source_only"),
        ("Rating Diff", "rating_mismatch"),
    ]


@pytest.mark.asyncio
async def test_preview_direction_preserved_in_apply_summary_log(runtime, caplog):
    manager = runtime.reverse_sync_mgr
    _configure_pair(
        manager,
        source="plex",
        target="jellyfin",
        src_lib={
            "movies": [
                {
                    "rating_key": "p-dir",
                    "title": "Direction Film",
                    "ids": {"tmdb": "601"},
                    "is_watched": True,
                    "duration_ms": 5_400_000,
                }
            ],
            "episodes": [],
        },
        tgt_lib={
            "movies": [{"rating_key": "j-dir", "title": "Direction Film", "ids": {"tmdb": "601"}, "is_watched": False}],
            "episodes": [],
        },
    )

    with caplog.at_level("INFO", logger="omniscrobble.reverse_sync"):
        async with make_async_test_client(runtime.app) as client:
            prev = await client.post(
                "/api/sync/reconcile/preview",
                json={
                    "mode": "server_to_server",
                    "source_server": "plex",
                    "target_server": "jellyfin",
                    "direction": "source_to_target",
                },
            )
            assert prev.status_code == 200
            applied = await client.post("/api/sync/reconcile", json={"preview_id": prev.json()["preview_id"]})
            assert applied.status_code == 200
            assert applied.json()["reconciled"] == 1

    assert "direction=source_to_target" in caplog.text
    assert "mode=server_to_server" in caplog.text


@pytest.mark.asyncio
async def test_server_to_server_scan_preserves_trakt_last_diff_and_status(runtime):
    manager = runtime.reverse_sync_mgr
    clients = _configure_pair(
        manager,
        source="plex",
        target="jellyfin",
        src_lib={
            "movies": [
                {
                    "rating_key": "p-s2s",
                    "title": "Direct Only",
                    "ids": {"tmdb": "701"},
                    "is_watched": True,
                    "duration_ms": 5_400_000,
                }
            ],
            "episodes": [],
        },
        tgt_lib={
            "movies": [{"rating_key": "j-s2s", "title": "Direct Only", "ids": {"tmdb": "701"}, "is_watched": False}],
            "episodes": [],
        },
    )
    trakt_row = {
        "id": "movie:999",
        "server": "plex",
        "type": "movie",
        "title": "Trakt Cached Movie",
        "rating_key": "p-trakt",
        "ids": {"tmdb": "999"},
        "duration_ms": 5_400_000,
        "status": "trakt_only",
        "trakt_watched": True,
        "server_watched": False,
        "action_recommended": "mark_plex_watched",
    }
    manager._last_diff = [trakt_row]

    s2s_diff = await manager.scan_discrepancies(mode="server_to_server", source_server="plex", target_server="jellyfin")
    assert len(s2s_diff) == 1
    assert manager._last_diff == [trakt_row]
    assert len(manager._last_s2s_diff) == 1

    status = manager.get_public_status()
    assert status["diff_count"] == 1

    result = await manager.execute_reconciliation(direction="trakt_to_server", server="plex")
    assert result["reconciled"] == 1
    clients["plex"].mark_as_watched.assert_awaited_once_with("p-trakt")
    assert manager._last_diff == []
    assert len(manager._last_s2s_diff) == 1


@pytest.mark.asyncio
async def test_live_demo_server_to_server_sync_selected_reconciles_subset(runtime):
    async with make_async_test_client(runtime.app) as client:
        diff_res = await client.get(
            "/api/sync/diff?demo=true&mode=server_to_server&source_server=plex&target_server=emby"
        )
        assert diff_res.status_code == 200
        rows = diff_res.json()["diff"]
        assert len(rows) >= 2
        chosen = rows[0]["id"]

        exec_res = await client.post(
            "/api/sync/reconcile?demo=true",
            json={
                "mode": "server_to_server",
                "source_server": "plex",
                "target_server": "emby",
                "item_ids": [chosen],
            },
        )
        assert exec_res.status_code == 200
        body = exec_res.json()
        assert body["status"] == "success"
        assert body["total"] == 1
        assert body["reconciled"] == 1
        assert [item["id"] for item in body["items"]] == [chosen]

"""Unit and integration tests for Plan 06: Up Next & Upcoming Releases dashboard card."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.clients.jellyfin_api_client import JellyfinApiClient
from app.clients.plex_api_client import PlexApiClient
from app.clients.radarr_client import RadarrClient
from app.clients.sonarr_client import SonarrClient
from app.services.up_next_manager import UpNextManager
from tests.helpers import make_async_test_client


def _mock_response(status_code: int, payload):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = payload
    return resp


@pytest.mark.asyncio
async def test_sonarr_and_radarr_calendar_caching_and_fallbacks() -> None:
    now = [1_000.0]

    # Unconfigured clients return empty lists without hitting HTTP.
    unconf_sonarr = SonarrClient(base_url="", api_key="")
    unconf_radarr = RadarrClient(base_url="", api_key="")
    assert await unconf_sonarr.get_calendar("2026-12-22", "2026-12-29") == []
    assert await unconf_radarr.get_calendar("2026-12-22", "2026-12-29") == []

    # Sonarr caching & error fallback.
    sonarr_http = AsyncMock(spec=httpx.AsyncClient)
    sonarr_http.get = AsyncMock(
        return_value=_mock_response(
            200,
            [
                {
                    "title": "Goodbye, Mrs. Selvig",
                    "seasonNumber": 2,
                    "episodeNumber": 2,
                    "airDateUtc": "2026-12-24T05:00:00Z",
                    "hasFile": False,
                    "monitored": True,
                    "series": {"title": "Severance", "tvdbId": 371980, "imdbId": "tt11280740"},
                }
            ],
        )
    )
    sonarr = SonarrClient(
        base_url="http://sonarr.example.test:8989",
        api_key="test-key",
        client=sonarr_http,
        clock=lambda: now[0],
    )
    first = await sonarr.get_calendar("2026-12-22", "2026-12-29")
    second = await sonarr.get_calendar("2026-12-22", "2026-12-29")
    assert len(first) == 1
    assert first[0]["series_title"] == "Severance"
    assert second == first
    assert sonarr_http.get.await_count == 1

    # Expired cache + error returns empty list cleanly.
    now[0] += 301.0
    sonarr_http.get = AsyncMock(side_effect=httpx.ConnectError("offline"))
    assert await sonarr.get_calendar("2026-12-22", "2026-12-29") == []

    # Radarr caching.
    radarr_http = AsyncMock(spec=httpx.AsyncClient)
    radarr_http.get = AsyncMock(
        return_value=_mock_response(
            200,
            [
                {
                    "title": "Dune: Part Two",
                    "year": 2024,
                    "digitalRelease": "2026-12-26T00:00:00Z",
                    "hasFile": True,
                    "monitored": True,
                    "tmdbId": 693134,
                    "imdbId": "tt15239678",
                }
            ],
        )
    )
    radarr = RadarrClient(
        base_url="http://radarr.example.test:7878",
        api_key="test-key",
        client=radarr_http,
        clock=lambda: now[0],
    )
    movies = await radarr.get_calendar("2026-12-22", "2026-12-29")
    movies_cached = await radarr.get_calendar("2026-12-22", "2026-12-29")
    assert len(movies) == 1
    assert movies[0]["title"] == "Dune: Part Two"
    assert movies_cached == movies
    assert radarr_http.get.await_count == 1


@pytest.mark.asyncio
async def test_up_next_manager_progression_incognito_and_masking() -> None:
    watch_list_mgr = MagicMock()
    watch_list_mgr.list_watch_lists.return_value = [
        {"name": "Friday Night", "owner": None, "items": [{"title": "Severance"}, {"title": "Dune: Part Two"}]},
        {"name": "Alice Secret", "owner": "alice", "members": {}, "items": [{"title": "Severance"}]},
        {"name": "Shared Bob", "owner": "alice", "members": {"bob": "viewer"}, "items": [{"title": "Dune: Part Two"}]},
    ]
    sonarr = MagicMock()
    sonarr.is_configured = True
    sonarr.get_series = AsyncMock(return_value=[])
    sonarr.get_calendar = AsyncMock(
        return_value=[
            {
                "series_title": "Severance",
                "episode_title": "Ep 2",
                "season": 2,
                "episode": 2,
                "air_date": "2026-12-24T05:00:00Z",
                "has_file": False,
                "source": "sonarr",
                "media_type": "episode",
            }
        ]
    )
    radarr = MagicMock()
    radarr.is_configured = True
    radarr.get_calendar = AsyncMock(
        return_value=[
            {
                "title": "Dune: Part Two",
                "year": 2024,
                "release_date": "2026-12-26T00:00:00Z",
                "has_file": False,
                "monitored": True,
                "source": "radarr",
                "media_type": "movie",
            },
            {
                "title": "Already Downloaded Movie",
                "year": 2026,
                "release_date": "2026-12-25T00:00:00Z",
                "has_file": True,
                "monitored": True,
                "source": "radarr",
                "media_type": "movie",
            },
            {
                "title": "Unmonitored Movie",
                "year": 2026,
                "release_date": "2026-12-25T00:00:00Z",
                "has_file": False,
                "monitored": False,
                "source": "radarr",
                "media_type": "movie",
            },
        ]
    )

    events = [
        {
            "action": "scrobble",
            "type": "episode",
            "show_title": "Severance",
            "season": 2,
            "episode": 1,
            "user": "alice",
            "timestamp": "2026-12-21T21:00:00Z",
        },
        {
            "action": "scrobble",
            "type": "episode",
            "show_title": "Private Show",
            "season": 1,
            "episode": 3,
            "user": "alice",
            "timestamp": "2026-12-22T01:00:00Z",
            "_private": True,
        },
    ]

    household_mgr = MagicMock()
    household_mgr.is_cowatch_show.side_effect = lambda title: str(title or "").strip().lower() == "severance"
    household_mgr.get_status.return_value = {"co_watch_user": "partner", "enabled": True}

    mgr = UpNextManager(
        sonarr=sonarr,
        radarr=radarr,
        household_mgr=household_mgr,
        watch_list_mgr=watch_list_mgr,
        project_activity=lambda rows: [r for r in rows if not r.get("_private")],
        clock=lambda: 1797900000.0,
    )

    admin_res = await mgr.get_up_next(events)
    assert admin_res["masked"] is False
    assert [r["show_title"] for r in admin_res["up_next"]] == ["Severance"]
    assert admin_res["up_next"][0]["next_code"] == "S02E02"
    assert admin_res["up_next"][0]["cowatch"] is True
    assert "Friday Night" in admin_res["up_next"][0]["watch_lists"]
    assert [r["source"] for r in admin_res["upcoming"]] == ["sonarr", "radarr"]
    assert admin_res["upcoming"][0]["cowatch"] is True
    assert admin_res["upcoming"][0]["subtitle"] == "S02E02 • Ep 2"
    assert admin_res["upcoming"][1]["cowatch"] is False
    assert "Friday Night" in admin_res["upcoming"][0]["watch_lists"]

    member_other = await mgr.get_up_next(events, username="bob")
    assert member_other["up_next"] == []
    assert member_other["upcoming"][0]["cowatch"] is False
    bob_sonarr_tags = member_other["upcoming"][0]["watch_lists"]
    bob_radarr_tags = member_other["upcoming"][1]["watch_lists"]
    assert "Alice Secret" not in bob_sonarr_tags
    assert "Friday Night" in bob_sonarr_tags
    assert "Shared Bob" in bob_radarr_tags

    partner_res = await mgr.get_up_next(events, username="partner")
    assert partner_res["upcoming"][0]["cowatch"] is True

    sonarr.get_calendar.reset_mock()
    radarr.get_calendar.reset_mock()
    masked = await mgr.get_up_next(events, mask_private=True, force_refresh=True)
    assert masked["masked"] is True
    assert masked["up_next"] == []
    assert masked["upcoming"] == []
    assert masked["up_next_count"] == 0
    assert masked["upcoming_count"] == 0
    assert masked["sources"] == {
        "sonarr": False,
        "radarr": False,
        "plex": False,
        "jellyfin": False,
        "emby": False,
    }
    assert sonarr.get_calendar.await_count == 0
    assert radarr.get_calendar.await_count == 0


@pytest.mark.asyncio
async def test_api_up_next_demo_and_auth_masking(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    runtime.recent_events.clear()
    runtime.recent_events.append(
        {
            "action": "scrobble",
            "type": "episode",
            "show_title": "Andor",
            "season": 1,
            "episode": 4,
            "user": "viewer",
            "timestamp": "2026-12-21T20:00:00Z",
        }
    )

    async with make_async_test_client(runtime.app) as client:
        demo = await client.get("/api/up-next?demo=true")
        assert demo.status_code == 200
        demo_body = demo.json()
        assert demo_body["masked"] is False
        assert len(demo_body["up_next"]) >= 1
        assert len(demo_body["upcoming"]) >= 1

        public = await client.get("/api/up-next")
        assert public.status_code == 200
        pub_body = public.json()
        assert pub_body["masked"] is True
        assert pub_body["up_next"] == []
        assert pub_body["upcoming"] == []


@pytest.mark.asyncio
async def test_radarr_calendar_prefers_in_window_release_date() -> None:
    radarr_http = AsyncMock(spec=httpx.AsyncClient)
    radarr_http.get = AsyncMock(
        return_value=_mock_response(
            200,
            [
                {
                    "title": "Cinema Release First",
                    "year": 2026,
                    "inCinemas": "2026-12-25T00:00:00Z",
                    "digitalRelease": "2027-03-10T00:00:00Z",
                    "hasFile": False,
                    "monitored": True,
                    "tmdbId": 101,
                }
            ],
        )
    )
    radarr = RadarrClient(
        base_url="http://radarr.example.test:7878",
        api_key="test-key",
        client=radarr_http,
    )
    items = await radarr.get_calendar("2026-12-22", "2026-12-29")
    assert len(items) == 1
    assert items[0]["release_date"] == "2026-12-25T00:00:00Z"


@pytest.mark.asyncio
async def test_plex_on_deck_and_jellyfin_next_up_with_incognito_filtering() -> None:
    now = [1_000.0]
    plex_http = AsyncMock(spec=httpx.AsyncClient)
    plex_http.get = AsyncMock(
        return_value=_mock_response(
            200,
            {
                "MediaContainer": {
                    "Metadata": [
                        {
                            "type": "episode",
                            "grandparentTitle": "Severance",
                            "title": "Hello, Ms. Cobel",
                            "parentIndex": 2,
                            "index": 1,
                            "lastViewedAt": 1797890000,
                            "Guid": [{"id": "tvdb://371980"}, {"id": "imdb://tt11280740"}],
                        },
                        {
                            "type": "episode",
                            "grandparentTitle": "Secret Show",
                            "title": "Hidden Ep",
                            "parentIndex": 1,
                            "index": 2,
                            "lastViewedAt": 1797895000,
                            "Guid": [{"id": "tvdb://999999"}],
                        },
                    ]
                }
            },
        )
    )
    plex = PlexApiClient(
        base_url="http://plex.example.test:32400",
        token="test-token",
        client=plex_http,
        clock=lambda: now[0],
    )
    deck = await plex.get_on_deck()
    deck_cached = await plex.get_on_deck()
    assert len(deck) == 2
    assert deck_cached == deck
    assert plex_http.get.await_count == 1

    jf_http = AsyncMock(spec=httpx.AsyncClient)
    jf_http.get = AsyncMock(
        return_value=_mock_response(
            200,
            {
                "Items": [
                    {
                        "SeriesName": "Andor",
                        "Name": "One Way Out",
                        "ParentIndexNumber": 1,
                        "IndexNumber": 10,
                        "DateCreated": "2026-12-20T00:00:00Z",
                        "ProviderIds": {"Tvdb": "393189"},
                    }
                ]
            },
        )
    )
    jellyfin = JellyfinApiClient(
        base_url="http://jellyfin.example.test:8096",
        token="jf-token",
        user_id="user-1",
        client=jf_http,
        clock=lambda: now[0],
    )

    incognito_mgr = MagicMock()

    def _match_excl(canonical_ids, media_kind, season=None, episode=None, owner_id=None, *, series_ids=None):
        s_ids = series_ids or {}
        if canonical_ids.get("tvdb") == "999999" or s_ids.get("tvdb") == "999999" or canonical_ids.get("tmdb") == "555":
            return {"rule_id": "r1"}
        return None

    incognito_mgr.matching_exclusion_rule.side_effect = _match_excl

    sonarr = MagicMock()
    sonarr.is_configured = True
    sonarr.get_series = AsyncMock(return_value=[])
    sonarr.get_calendar = AsyncMock(
        return_value=[
            {
                "series_title": "Secret Show",
                "episode_title": "Ep 3",
                "season": 1,
                "episode": 3,
                "air_date": "2026-12-25T00:00:00Z",
                "has_file": False,
                "monitored": True,
                "tvdb_id": 999999,
                "source": "sonarr",
                "media_type": "episode",
            }
        ]
    )
    radarr = MagicMock()
    radarr.is_configured = True
    radarr.get_calendar = AsyncMock(
        return_value=[
            {
                "title": "Secret Movie",
                "year": 2026,
                "release_date": "2026-12-25T00:00:00Z",
                "has_file": False,
                "monitored": True,
                "tmdb_id": 555,
                "source": "radarr",
                "media_type": "movie",
            }
        ]
    )

    mgr = UpNextManager(
        plex=plex,
        jellyfin=jellyfin,
        sonarr=sonarr,
        radarr=radarr,
        incognito_mgr=incognito_mgr,
        clock=lambda: 1797900000.0,
    )
    res = await mgr.get_up_next([])
    assert [r["show_title"] for r in res["up_next"]] == ["Severance", "Andor"]
    assert all(r["available"] is True for r in res["up_next"])
    assert res["up_next"][0]["source"] == "plex"
    assert res["up_next"][1]["source"] == "jellyfin"
    assert res["upcoming"] == []

    # Non-admin member view must not leak admin On Deck items.
    member_res = await mgr.get_up_next([], username="bob")
    assert member_res["up_next"] == []

    # Incognito store errors fail closed (hide candidate items rather than leaking them).
    incognito_mgr.matching_exclusion_rule.side_effect = RuntimeError("db unavailable")
    fail_closed_res = await mgr.get_up_next([])
    assert fail_closed_res["up_next"] == []
    assert fail_closed_res["upcoming"] == []


@pytest.mark.asyncio
async def test_sonarr_up_next_picks_oldest_available_unwatched_and_omits_caught_up() -> None:
    sonarr_http = AsyncMock(spec=httpx.AsyncClient)

    async def _fake_get(url, params=None, headers=None):
        if url.endswith("/api/v3/series"):
            return _mock_response(
                200,
                [
                    {"id": 1, "title": "Severance", "tvdbId": 371980, "imdbId": "tt11280740"},
                    {"id": 2, "title": "Mini Series", "tvdbId": 222222, "imdbId": "tt2222222"},
                ],
            )
        if url.endswith("/api/v3/episode") and params == {"seriesId": 1}:
            return _mock_response(
                200,
                [
                    {"seasonNumber": 1, "episodeNumber": 10, "title": "The We We Are", "hasFile": True},
                    {"seasonNumber": 2, "episodeNumber": 1, "title": "Hello, Ms. Cobel", "hasFile": True},
                    {"seasonNumber": 2, "episodeNumber": 2, "title": "Goodbye, Mrs. Selvig", "hasFile": True},
                    {"seasonNumber": 2, "episodeNumber": 3, "title": "Who Is Alive?", "hasFile": False},
                ],
            )
        if url.endswith("/api/v3/episode") and params == {"seriesId": 2}:
            return _mock_response(
                200,
                [
                    {"seasonNumber": 1, "episodeNumber": 1, "title": "Only Ep", "hasFile": True},
                    {"seasonNumber": 1, "episodeNumber": 2, "title": "Not Downloaded", "hasFile": False},
                ],
            )
        return _mock_response(200, [])

    sonarr_http.get = AsyncMock(side_effect=_fake_get)
    sonarr = SonarrClient(
        base_url="http://sonarr.example.test:8989",
        api_key="test-key",
        client=sonarr_http,
    )
    events = [
        {
            "action": "scrobble",
            "type": "episode",
            "show_title": "Severance",
            "season": 1,
            "episode": 10,
            "timestamp": "2026-12-21T20:00:00Z",
        },
        {
            "action": "scrobble",
            "type": "episode",
            "show_title": "Mini Series",
            "season": 1,
            "episode": 1,
            "timestamp": "2026-12-21T21:00:00Z",
        },
    ]

    mgr = UpNextManager(sonarr=sonarr, clock=lambda: 1797900000.0)
    res = await mgr.get_up_next(events)
    assert [r["show_title"] for r in res["up_next"]] == ["Severance"]
    assert res["up_next"][0]["next_code"] == "S02E01"
    assert res["up_next"][0]["episode_title"] == "Hello, Ms. Cobel"
    assert res["up_next"][0]["available"] is True
    assert res["up_next"][0]["source"] == "sonarr"


@pytest.mark.asyncio
async def test_up_next_hidden_shows_filtering_and_masking() -> None:
    events = [
        {
            "action": "scrobble",
            "type": "episode",
            "show_title": "Severance",
            "season": 2,
            "episode": 1,
            "timestamp": "2026-12-21T20:00:00Z",
        },
        {
            "action": "scrobble",
            "type": "episode",
            "show_title": "Andor",
            "season": 1,
            "episode": 4,
            "timestamp": "2026-12-21T21:00:00Z",
        },
    ]
    mgr = UpNextManager(clock=lambda: 1797900000.0)
    visible = await mgr.get_up_next(events, hidden_shows=["severance"])
    assert [r["show_title"] for r in visible["up_next"]] == ["Andor"]
    assert visible["hidden_shows"] == ["severance"]
    assert visible["hidden_count"] == 1

    masked = await mgr.get_up_next(events, mask_private=True, hidden_shows=["Severance"])
    assert masked["hidden_shows"] == []
    assert masked["hidden_count"] == 0


@pytest.mark.asyncio
async def test_api_up_next_hide_and_unhide_auth_and_demo(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    runtime.recent_events.clear()
    runtime.recent_events.append(
        {
            "action": "scrobble",
            "type": "episode",
            "show_title": "Andor",
            "season": 1,
            "episode": 4,
            "user": "viewer",
            "timestamp": "2026-12-21T20:00:00Z",
        }
    )

    async with make_async_test_client(runtime.app) as client:
        unauth_hide = await client.post("/api/up-next/hide", json={"show_title": "Andor"})
        assert unauth_hide.status_code == 401
        unauth_unhide = await client.post("/api/up-next/unhide", json={"show_title": "Andor"})
        assert unauth_unhide.status_code == 401

        demo_hide = await client.post("/api/up-next/hide?demo=true", json={"show_title": "Severance"})
        assert demo_hide.status_code == 200
        assert demo_hide.json()["status"] == "hidden"

        demo_unhide = await client.post("/api/up-next/unhide?demo=true", json={"show_title": "Severance"})
        assert demo_unhide.status_code == 200
        assert demo_unhide.json()["status"] == "unhidden"

    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
    async with make_async_test_client(runtime.app) as client:
        hide_res = await client.post("/api/up-next/hide", json={"show_title": "Andor"})
        assert hide_res.status_code == 200
        assert "Andor" in runtime.settings_mgr.get_up_next_hidden_shows()

        listed = await client.get("/api/up-next")
        assert listed.status_code == 200
        assert listed.json()["up_next"] == []
        assert "Andor" in listed.json()["hidden_shows"]

        unhide_res = await client.post("/api/up-next/unhide", json={"show_title": "andor"})
        assert unhide_res.status_code == 200
        assert runtime.settings_mgr.get_up_next_hidden_shows() == []


@pytest.mark.asyncio
async def test_up_next_hidden_shows_survive_settings_reload_and_not_leaked_to_members(runtime, monkeypatch) -> None:
    from app.services.dashboard_auth_manager import DashboardPrincipal
    from app.services.settings_manager import SettingsManager

    # 1. Restart / reload persistence via migrate_settings()
    saved = runtime.settings_mgr.hide_up_next_show("Severance")
    assert saved == ["Severance"]
    reloaded = SettingsManager(
        config=runtime.Config,
        settings_file=runtime.settings_mgr.settings_file,
        data_dir=runtime.settings_mgr.data_dir,
        crypto=runtime.settings_mgr.crypto,
    )
    assert reloaded.get_up_next_hidden_shows() == ["Severance"]

    # 2. Member callers do not receive or filter by admin hidden_shows
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    runtime.recent_events.clear()
    runtime.recent_events.append(
        {
            "action": "scrobble",
            "type": "episode",
            "show_title": "Severance",
            "season": 2,
            "episode": 1,
            "user": "alice",
            "timestamp": "2026-12-21T20:00:00Z",
        }
    )
    member = DashboardPrincipal(role="member", username="alice", source="session")
    monkeypatch.setattr(runtime, "get_dashboard_principal", lambda _request: member)

    async with make_async_test_client(runtime.app) as client:
        res = await client.get("/api/up-next")
        assert res.status_code == 200
        body = res.json()
        assert body["hidden_shows"] == []
        assert body["hidden_count"] == 0
        assert [row["show_title"] for row in body["up_next"]] == ["Severance"]

    runtime.settings_mgr.unhide_up_next_show("Severance")


@pytest.mark.asyncio
async def test_up_next_check_and_notify_upcoming_drops_dedup_and_api(runtime, monkeypatch) -> None:
    from app.services.settings_manager import SettingsManager

    sonarr = MagicMock()
    sonarr.is_configured = True
    sonarr.get_series = AsyncMock(return_value=[])
    sonarr.get_calendar = AsyncMock(
        return_value=[
            {
                "source": "sonarr",
                "series_title": "Severance",
                "episode_title": "Hello, Ms. Cobel",
                "season": 2,
                "episode": 1,
                "tvdb_id": 371980,
                "air_date": "2026-12-22T05:00:00Z",
                "monitored": True,
                "has_file": False,
            },
            {
                "source": "sonarr",
                "series_title": "Solo Show",
                "episode_title": "Midseason Ep",
                "season": 1,
                "episode": 4,
                "tvdb_id": 999999,
                "air_date": "2026-12-22T05:00:00Z",
                "monitored": True,
                "has_file": False,
            },
        ]
    )
    household_mgr = MagicMock()
    household_mgr.is_cowatch_show.side_effect = lambda title: str(title or "").strip().lower() == "severance"

    notifier = MagicMock()
    notifier._is_event_enabled.return_value = False
    notifier.send_upcoming_drop_alert = AsyncMock(return_value=True)

    mgr = UpNextManager(sonarr=sonarr, household_mgr=household_mgr, clock=lambda: 1797900000.0)
    disabled = await mgr.check_and_notify_upcoming_drops([], notifier=notifier, settings_mgr=runtime.settings_mgr)
    assert disabled == {"status": "disabled", "checked": 0, "sent": 0, "skipped_duplicate": 0}
    assert notifier.send_upcoming_drop_alert.await_count == 0

    notifier._is_event_enabled.return_value = True
    first = await mgr.check_and_notify_upcoming_drops([], notifier=notifier, settings_mgr=runtime.settings_mgr)
    assert first == {"status": "ok", "checked": 1, "sent": 1, "skipped_duplicate": 0}
    assert notifier.send_upcoming_drop_alert.await_count == 1

    # Duplicate skipped in memory and after SettingsManager reload
    second = await mgr.check_and_notify_upcoming_drops([], notifier=notifier, settings_mgr=runtime.settings_mgr)
    assert second == {"status": "ok", "checked": 1, "sent": 0, "skipped_duplicate": 1}

    reloaded = SettingsManager(
        config=runtime.Config,
        settings_file=runtime.settings_mgr.settings_file,
        data_dir=runtime.settings_mgr.data_dir,
        crypto=runtime.settings_mgr.crypto,
    )
    assert "371980:S02E01" in reloaded.get_up_next_notified_drops()

    fresh_mgr = UpNextManager(sonarr=sonarr, household_mgr=household_mgr, clock=lambda: 1797900000.0)
    third = await fresh_mgr.check_and_notify_upcoming_drops([], notifier=notifier, settings_mgr=reloaded)
    assert third == {"status": "ok", "checked": 1, "sent": 0, "skipped_duplicate": 1}

    # Route auth & demo check
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    async with make_async_test_client(runtime.app) as client:
        unauth = await client.post("/api/up-next/check-alerts")
        assert unauth.status_code == 401
        demo = await client.post("/api/up-next/check-alerts?demo=true")
        assert demo.status_code == 200
        assert demo.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_up_next_hidden_shows_filtered_from_upcoming_and_drop_alerts(runtime) -> None:
    sonarr = MagicMock()
    sonarr.is_configured = True
    sonarr.get_series = AsyncMock(return_value=[])
    sonarr.get_calendar = AsyncMock(
        return_value=[
            {
                "source": "sonarr",
                "series_title": "Severance",
                "episode_title": "Premiere",
                "season": 2,
                "episode": 1,
                "tvdb_id": 371980,
                "air_date": "2026-12-22T05:00:00Z",
                "monitored": True,
                "has_file": False,
            }
        ]
    )
    notifier = MagicMock()
    notifier._is_event_enabled.return_value = True
    notifier.send_upcoming_drop_alert = AsyncMock(return_value=True)

    mgr = UpNextManager(sonarr=sonarr, clock=lambda: 1797900000.0)
    res = await mgr.get_up_next([], hidden_shows=["Severance"])
    assert res["upcoming"] == []

    runtime.settings_mgr.hide_up_next_show("Severance")
    alert_res = await mgr.check_and_notify_upcoming_drops([], notifier=notifier, settings_mgr=runtime.settings_mgr)
    assert alert_res == {"status": "ok", "checked": 0, "sent": 0, "skipped_duplicate": 0}
    assert notifier.send_upcoming_drop_alert.await_count == 0
    runtime.settings_mgr.unhide_up_next_show("Severance")


@pytest.mark.asyncio
async def test_api_up_next_check_alerts_returns_502_on_sonarr_outage(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
    monkeypatch.setattr(runtime.notifier, "_is_event_enabled", lambda *_args, **_kwargs: True)
    sonarr = MagicMock()
    sonarr.is_configured = True
    sonarr.get_calendar = AsyncMock(side_effect=RuntimeError("Sonarr calendar request failed (HTTP 503)"))
    monkeypatch.setattr(runtime.up_next_mgr, "sonarr", sonarr)

    async with make_async_test_client(runtime.app) as client:
        res = await client.post("/api/up-next/check-alerts")
        assert res.status_code == 502
        assert "Sonarr" in res.json()["detail"]

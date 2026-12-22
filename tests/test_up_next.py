"""Unit and integration tests for Plan 06: Up Next & Upcoming Releases dashboard card."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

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
                "has_file": True,
                "source": "radarr",
                "media_type": "movie",
            }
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

    mgr = UpNextManager(
        sonarr=sonarr,
        radarr=radarr,
        watch_list_mgr=watch_list_mgr,
        project_activity=lambda rows: [r for r in rows if not r.get("_private")],
        clock=lambda: 1797900000.0,
    )

    admin_res = await mgr.get_up_next(events)
    assert admin_res["masked"] is False
    assert [r["show_title"] for r in admin_res["up_next"]] == ["Severance"]
    assert admin_res["up_next"][0]["next_code"] == "S02E02"
    assert "Friday Night" in admin_res["up_next"][0]["watch_lists"]
    assert [r["source"] for r in admin_res["upcoming"]] == ["sonarr", "radarr"]
    assert "Friday Night" in admin_res["upcoming"][0]["watch_lists"]

    member_other = await mgr.get_up_next(events, username="bob")
    assert member_other["up_next"] == []
    bob_sonarr_tags = member_other["upcoming"][0]["watch_lists"]
    bob_radarr_tags = member_other["upcoming"][1]["watch_lists"]
    assert "Alice Secret" not in bob_sonarr_tags
    assert "Friday Night" in bob_sonarr_tags
    assert "Shared Bob" in bob_radarr_tags

    sonarr.get_calendar.reset_mock()
    radarr.get_calendar.reset_mock()
    masked = await mgr.get_up_next(events, mask_private=True, force_refresh=True)
    assert masked["masked"] is True
    assert masked["up_next"] == []
    assert masked["upcoming"] == []
    assert masked["up_next_count"] == 0
    assert masked["upcoming_count"] == 0
    assert masked["sources"] == {"sonarr": False, "radarr": False}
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

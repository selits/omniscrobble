"""Unit and integration tests for Plan 04: Tautulli webhook ingestion support."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.services.decision_trace import normalize_source_label
from app.services.operation_conversion import source_facts_from_media
from app.tautulli_parser import parse_tautulli_webhook
from tests.helpers import make_async_test_client


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("play", "media.play"),
        ("playback_start", "media.play"),
        ("pause", "media.pause"),
        ("playback_pause", "media.pause"),
        ("resume", "media.resume"),
        ("playback_resume", "media.resume"),
        ("stop", "media.stop"),
        ("playback_stop", "media.stop"),
        ("watched", "media.scrobble"),
        ("scrobble", "media.scrobble"),
        ("rating", "media.rate"),
        ("created", "library.new"),
    ],
)
def test_event_mapping_for_movie(action: str, expected: str) -> None:
    parsed = parse_tautulli_webhook(
        {
            "action": action,
            "media_type": "movie",
            "title": "Dune",
            "year": "2021",
            "username": "alice",
            "library_name": "Movies",
            "progress_percent": "85.5",
            "imdb_id": "imdb://TT1160419",
            "tmdb_id": "438631",
            "player": "Apple TV",
        }
    )
    assert parsed is not None
    assert parsed.event == expected
    assert parsed.server_type == "tautulli"
    assert parsed.media_type == "movie"
    assert parsed.title == "Dune"
    assert parsed.year == 2021
    assert parsed.ids == {"imdb": "tt1160419", "tmdb": 438631}
    assert parsed.ids_scope == "auto"
    assert parsed.progress == pytest.approx(85.5)


def test_episode_metadata_scoping_and_ids() -> None:
    # Episode with air year=2007 and NO show_year must NOT fall back to 2007.
    ep_no_show_year = parse_tautulli_webhook(
        {
            "action": "stop",
            "media_type": "episode",
            "show_name": "Friday Night Lights",
            "episode_name": "Nevermind",
            "year": "2007",
            "season_num": "1",
            "episode_num": "11",
            "duration": "42",
            "view_offset": "2400000",
            "grandparent_imdb_id": "tt0758745",
            "grandparent_tvdb_id": "79480",
            "grandparent_rating_key": "/library/metadata/9001",
            "username": "viewer",
        }
    )
    assert ep_no_show_year is not None
    assert ep_no_show_year.show_year is None
    assert ep_no_show_year.year == 2007
    assert ep_no_show_year.ids == {}
    assert ep_no_show_year.show_ids == {"imdb": "tt0758745", "tvdb": 79480}
    assert ep_no_show_year.ids_scope == "show"
    assert ep_no_show_year.duration_ms == 42 * 60_000
    assert ep_no_show_year.view_offset_ms == 2400000
    assert ep_no_show_year.progress == pytest.approx((2400000 / (42 * 60_000)) * 100.0)
    assert ep_no_show_year.raw_payload == {"Metadata": {"grandparentRatingKey": "9001"}}

    # Episode with explicit episode IDs keeps them separate from show_ids.
    ep_with_ids = parse_tautulli_webhook(
        {
            "action": "watched",
            "media_type": "episode",
            "show_name": "Friday Night Lights",
            "episode_name": "Nevermind",
            "show_year": "2006",
            "year": "2007",
            "season_num": "1",
            "episode_num": "11",
            "imdb_id": "tt0912345",
            "grandparent_tvdb_id": "79480",
        }
    )
    assert ep_with_ids is not None
    assert ep_with_ids.show_year == 2006
    assert ep_with_ids.ids == {"imdb": "tt0912345"}
    assert ep_with_ids.show_ids == {"tvdb": 79480}
    assert ep_with_ids.ids_scope == "episode"


def test_rating_scaling_and_filters() -> None:
    rated = parse_tautulli_webhook(
        {
            "action": "rate",
            "media_type": "movie",
            "title": "Arrival",
            "user_rating": "4.5",
            "username": "Alice",
            "library_name": "Movies",
        },
        allowed_users=["alice"],
        allowed_libraries=["movies"],
    )
    assert rated is not None
    assert rated.rating == 9

    assert (
        parse_tautulli_webhook(
            {"action": "play", "media_type": "movie", "title": "Arrival", "username": "bob"},
            allowed_users=["alice"],
        )
        is None
    )
    assert (
        parse_tautulli_webhook(
            {"action": "play", "media_type": "movie", "title": "Clip", "library_name": "Home Videos"},
            excluded_libraries=["home videos"],
        )
        is None
    )
    assert parse_tautulli_webhook({"action": "unknown_event", "media_type": "movie", "title": "X"}) is None
    assert parse_tautulli_webhook({"action": "play", "media_type": "track", "title": "Song"}) is None


@pytest.mark.asyncio
async def test_tautulli_route_defaults_disabled_auth_and_incognito(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "tautulli-secret")
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    headers = {"x-webhook-secret": "tautulli-secret"}
    process_mock = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime, "process_media_event", process_mock)

    payload = {
        "action": "watched",
        "media_type": "movie",
        "title": "Arrival",
        "year": "2016",
        "imdb_id": "tt2543164",
        "username": "viewer",
    }

    async with make_async_test_client(runtime.app) as client:
        # GET info endpoint is public.
        info = await client.get("/webhook/tautulli")
        assert info.status_code == 200
        assert "Tautulli" in info.json()["service"]

        # Missing secret returns 401.
        assert (await client.post("/webhook/tautulli", json=payload)).status_code == 401

        # Clean install leaves tautulli disabled and fast-bypasses incoming webhooks.
        assert runtime.settings_mgr.is_server_enabled("tautulli") is False
        paused = await client.post("/webhook/tautulli", headers=headers, json=payload)
        assert paused.status_code == 200
        assert paused.json()["status"] == "ignored"
        assert process_mock.await_count == 0

        # Enabling tautulli processes the webhook.
        runtime.settings_mgr.set_server_enabled("tautulli", True)
        ok = await client.post("/webhook/tautulli", headers=headers, json=payload)
        assert ok.status_code == 200
        assert ok.json()["status"] == "success"
        assert process_mock.await_count == 1
        sent = process_mock.await_args_list[0].args[0]
        assert sent.server_type == "tautulli"
        assert sent.ids == {"imdb": "tt2543164"}


def test_tautulli_sanitizes_unexpanded_placeholders_and_null_strings() -> None:
    parsed = parse_tautulli_webhook(
        {
            "action": "stop",
            "media_type": "episode",
            "show_name": "Severance",
            "episode_name": "{episode_name}",
            "year": "2022",
            "show_year": "{grandparent_year}",
            "season_num": "1",
            "episode_num": "9",
            "imdb_id": "{imdb_id}",
            "tmdb_id": "None",
            "grandparent_imdb_id": "null",
            "grandparent_tmdb_id": "{grandparent_tmdb_id}",
            "poster_url": "{poster_url}",
            "art_url": "None",
            "player": "{player}",
            "device": "null",
            "file_path": "{file}",
            "rating_key": "12345",
            "username": "alice",
        }
    )
    assert parsed is not None
    assert parsed.title == "Severance"
    assert parsed.show_title == "Severance"
    assert parsed.show_year is None
    assert parsed.ids == {}
    assert parsed.show_ids == {}
    assert parsed.poster_url is None
    assert parsed.backdrop_url is None
    assert parsed.player is None
    assert parsed.device is None
    assert parsed.file_path is None

    assert normalize_source_label("webhook_tautulli") == "tautulli"
    facts = source_facts_from_media(parsed)
    assert facts["service"] == "tautulli"
    assert facts["native_item_id"] == "12345"
    assert facts["source_profile"] == "alice"


@pytest.mark.asyncio
async def test_tautulli_incognito_pause_suppresses_scrobble(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "tautulli-secret")
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    runtime.settings_mgr.set_server_enabled("tautulli", True)
    scrobble_mock = AsyncMock(return_value={"status": "scrobbled"})
    sync_mock = AsyncMock(return_value={"status": "synced"})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", scrobble_mock)
    monkeypatch.setattr(runtime.trakt, "sync_history", sync_mock)

    runtime.incognito_mgr.activate_pause("global")
    try:
        async with make_async_test_client(runtime.app) as client:
            resp = await client.post(
                "/webhook/tautulli",
                headers={"x-webhook-secret": "tautulli-secret"},
                json={
                    "action": "watched",
                    "media_type": "movie",
                    "title": "Private Screening",
                    "year": "2024",
                    "imdb_id": "tt9999999",
                    "username": "viewer",
                },
            )
        assert resp.status_code == 200
        assert scrobble_mock.await_count == 0
        assert sync_mock.await_count == 0
        assert all(ev.get("title") != "Private Screening" for ev in runtime.recent_events)
    finally:
        runtime.incognito_mgr.resume_pause("global")

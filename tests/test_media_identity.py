"""Media and playback identity regressions at comparison and provider boundaries."""

from unittest.mock import AsyncMock

import httpx
import pytest

from app.clients.plex_api_client import PlexApiClient
from app.media_identity import (
    IdentityIndex,
    echo_keys,
    episode_numbers,
    match_identity,
    normalize_plex_account_id,
    normalize_plex_rating_key,
    normalize_plex_uuid,
)
from app.plex_parser import ParsedMedia
from app.services.anime_resolver import AnimeResolver
from app.services.operation_conversion import observation_from_media
from app.services.playback_manager import PlaybackManager
from app.services.tracker_reconciliation import build_trakt_history_payload, compare_trakt_simkl


def test_identity_prefers_provider_matches_and_rejects_ambiguous_or_unknown_titles():
    index: IdentityIndex[str] = IdentityIndex()
    index.add(match_identity("movie", {"imdb": "tt1"}, " Film ", 2020), "older")
    index.add(match_identity("movie", {"imdb": "tt2"}, "Film", 2024), "remake")
    assert index.match(match_identity("movie", {"imdb": " TT2 "}, "Localized title", None)).value == "remake"
    assert index.match(match_identity("movie", {}, "film (2024)", None)).value == "remake"
    assert index.match(match_identity("movie", {}, "film", None)).ambiguous
    assert index.match(match_identity("movie", {"imdb": "tt9"}, "Film", 2024)).ambiguous

    index.add(match_identity("movie", {"imdb": "tt2"}, "Film", 2024), "duplicate")
    assert index.match(match_identity("movie", {"imdb": "tt2"}, "Film", 2024)).ambiguous
    assert episode_numbers("00", "04") == (0, 4)
    assert episode_numbers(None, 4) is None
    assert episode_numbers(False, 4) is None


def test_tracker_comparison_skips_contradictions_keeps_remakes_separate_and_writes_series_coordinates():
    trakt = [{"movie": {"title": "Conflicted", "year": 2024, "ids": {"imdb": "tt1", "tmdb": 10}}}]
    simkl = [{"movie": {"title": "Conflicted", "year": 2024, "ids": {"imdb": "tt2", "tmdb": "10"}}}]
    assert compare_trakt_simkl(trakt, [], [], simkl, []) == []
    trakt = [{"movie": {"title": "Film", "year": 2020, "ids": {}}}]
    simkl = [{"movie": {"title": "Film", "year": 2024, "ids": {}}}]
    differences = compare_trakt_simkl(trakt, [], [], simkl, [])
    assert [(row["year"], row["direction"]) for row in differences] == [
        (2020, "trakt_to_simkl"),
        (2024, "simkl_to_trakt"),
    ]

    episodes = [
        {
            "media_type": "episode",
            "show_title": "Same series title",
            "year": year,
            "ids": {"tvdb": index},
            "season": 0,
            "episode": 1,
        }
        for index, year in ((10, 2020), (11, 2024))
    ]
    payload = build_trakt_history_payload(episodes)
    assert [row["year"] for row in payload["shows"]] == [2020, 2024]
    assert all(row["seasons"][0]["number"] == 0 for row in payload["shows"])


@pytest.mark.asyncio
async def test_plex_lookup_rejects_coordinates_from_another_series_and_recovers_parent_identity():
    async def respond(request):
        if request.url.path == "/search":
            return httpx.Response(
                200,
                json={
                    "MediaContainer": {
                        "Metadata": [
                            {
                                "type": "episode",
                                "ratingKey": "wrong",
                                "grandparentTitle": "Other",
                                "grandparentYear": 2024,
                                "parentIndex": 0,
                                "index": 2,
                            },
                            {
                                "type": "episode",
                                "ratingKey": "correct",
                                "grandparentTitle": "Series",
                                "grandparentYear": 2024,
                                "parentIndex": 0,
                                "index": 2,
                            },
                        ]
                    }
                },
            )
        episode = {
            "ratingKey": "correct",
            "title": "Special",
            "grandparentRatingKey": "series",
            "grandparentTitle": "Series",
            "parentIndex": 0,
            "index": 2,
            "Guid": [{"id": "tvdb://99"}],
        }
        parent = {"ratingKey": "series", "year": 2024, "Guid": [{"id": "tvdb://10"}]}
        return httpx.Response(
            200, json={"MediaContainer": {"Metadata": [parent if request.url.params.get("type") == "2" else episode]}}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = PlexApiClient(base_url="https://plex.example.invalid", token="sample", client=http)
        media = ParsedMedia(
            event="media.scrobble",
            username="casey",
            media_type="episode",
            title="Special",
            show_title="Series (2024)",
            season=0,
            episode=2,
        )
        assert (await client.find_item(media))["rating_key"] == "correct"
        episode = (await client.get_episodes("1"))[0]
        assert episode["ids"] == {"tvdb": 99}
        assert episode["series_ids"] == {"tvdb": 10}
        scrobble = media.to_trakt_scrobble_payload()
        assert scrobble["show"] == {"title": "Series", "year": 2024}
        assert scrobble["episode"]["season"] == 0


def test_playback_rejects_cross_source_and_late_stop_collisions():
    manager = PlaybackManager(clock=lambda: 1234.0)
    first = ParsedMedia(
        event="media.play",
        username="casey",
        media_type="movie",
        title="Film",
        year=2024,
        rating_key="1",
        player="Shared label",
        progress=70,
        duration_ms=100_000,
        view_offset_ms=70_000,
        raw_payload={"Server": {"uuid": "source-a"}, "Player": {"uuid": "uuid-device"}, "Account": {"id": 1}},
    )
    second = first.model_copy(
        update={
            "raw_payload": {"Server": {"uuid": "source-b"}, "Player": {"uuid": "uuid-device"}, "Account": {"id": 1}},
            "progress": 0,
            "view_offset_ms": None,
        }
    )
    manager.update_playback(first)
    manager.mark_scrobbled(first)
    manager.update_playback(second)
    assert len(manager.sessions) == 2
    assert not manager.is_scrobbled(second)
    replacement = second.model_copy(update={"rating_key": "2"})
    manager.update_playback(replacement)
    late_stop = manager.stop_playback(second)
    assert late_stop["progress"] == 0
    assert len(manager.sessions) == 2
    assert all("source-a" not in row["key"] for row in manager.get_active_sessions())


def test_upstream_session_uses_instance_account_and_session_but_routes_by_local_name():
    media = ParsedMedia(
        event="media.play",
        username="local-profile",
        media_type="movie",
        title="Film",
        server_type="jellyfin",
        rating_key="100",
        raw_payload={"ServerId": "server", "UserId": "provider-account", "PlaySessionId": "play"},
    )
    op = observation_from_media(media, operation_id="operation", event_id="event", recorded_at=1)
    assert op.source.account == "local-profile"
    assert op.playback.scoped_key == ("jellyfin", "server", "provider-account", "play")
    assert op.media[0].native.scoped_key == ("jellyfin", "server", "100")
    assert echo_keys("plex", 100, {"tmdb": 100}) == [("plex:native:100", "100"), ("plex:tmdb:100", "100")]
    assert echo_keys("jellyfin", 100, {}) == [("jellyfin:native:100", "100")]


@pytest.mark.asyncio
async def test_anime_cache_is_scoped_to_explicit_ids_and_checks_catalog_release_year(tmp_path, runtime):
    resolver = AnimeResolver(cache_file=tmp_path / "anime.json", config=runtime.Config)
    media = ParsedMedia(event="media.play", username="casey", media_type="show", title="Series (2024)")
    resolver.anilist.search_anime = AsyncMock(return_value={"id": 5, "title_preferred": "Series", "year": 2022})
    assert await resolver.resolve(media) is None
    resolver.anilist.search_anime.assert_awaited_once_with("Series", year=2024)
    resolver.anilist.get_media_by_id = AsyncMock(side_effect=lambda media_id: {"idMal": media_id})
    for known_id in (42, 43):
        explicit = media.model_copy(update={"ids": {"anilist": known_id}})
        assert (await resolver.resolve(explicit))["anilist_id"] == known_id


def test_plex_identifier_normalization_helpers():
    assert normalize_plex_uuid("  FIRETV-UUID-1A2B  ") == "firetv-uuid-1a2b"
    assert normalize_plex_uuid(None) is None
    assert normalize_plex_uuid("   ") is None

    assert normalize_plex_rating_key("/library/metadata/12345/") == "12345"
    assert normalize_plex_rating_key("/LIBRARY/METADATA/98765") == "98765"
    assert normalize_plex_rating_key(12345) == "12345"
    assert normalize_plex_rating_key("/library/metadata/") is None
    assert normalize_plex_rating_key(None) is None

    assert normalize_plex_account_id(1) == "1"
    assert normalize_plex_account_id(" 123456 ") == "123456"
    assert normalize_plex_account_id(True) is None

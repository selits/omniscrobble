"""Tests for Phase 3 features: Trakt-optional primary mode, post-watch *Arr hygiene, and Letterboxd CSV import."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.clients.letterboxd_client import LetterboxdClient, parse_letterboxd_csv
from app.clients.radarr_client import RadarrClient
from app.clients.sonarr_client import SonarrClient
from app.plex_parser import ParsedMedia
from app.services.settings_manager import SettingsManager
from app.services.watch_list_lifecycle import WatchListLifecycle
from tests.helpers import make_async_test_client


def _mock_response(status: int, payload: object) -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request("GET", "http://example.test"))


def test_primary_tracker_and_post_watch_hygiene_persist_across_reload(runtime) -> None:
    runtime.settings_mgr.set_primary_tracker("simkl")
    runtime.settings_mgr.update_post_watch_hygiene_settings(
        {
            "unmonitor_radarr_on_watch": True,
            "unmonitor_sonarr_ended_on_watch": True,
            "radarr_watched_tag": "watched",
            "sonarr_watched_tag": "finished",
        }
    )

    reloaded = SettingsManager(
        config=runtime.Config,
        settings_file=runtime.settings_mgr.settings_file,
        data_dir=runtime.settings_mgr.data_dir,
        crypto=runtime.settings_mgr.crypto,
    )
    assert reloaded.get_primary_tracker() == "simkl"
    assert reloaded.get_post_watch_hygiene_settings() == {
        "unmonitor_radarr_on_watch": True,
        "unmonitor_sonarr_ended_on_watch": True,
        "radarr_watched_tag": "watched",
        "sonarr_watched_tag": "finished",
    }

    with pytest.raises(ValueError, match="Unsupported primary tracker"):
        reloaded.set_primary_tracker("unknown_service")

    # Reset for isolation
    runtime.settings_mgr.set_primary_tracker("auto")
    runtime.settings_mgr.update_post_watch_hygiene_settings(
        {
            "unmonitor_radarr_on_watch": False,
            "unmonitor_sonarr_ended_on_watch": False,
            "radarr_watched_tag": "",
            "sonarr_watched_tag": "",
        }
    )


def test_resolve_primary_tracker_prefers_configured_active_or_first_active(runtime, monkeypatch) -> None:
    monkeypatch.setattr(
        runtime.multi_tracker,
        "tracker_states",
        lambda _client=None: {
            "trakt": "unconfigured",
            "simkl": "active",
            "anilist": "active",
            "mal": "unconfigured",
            "tmdb": "unconfigured",
            "letterboxd": "unconfigured",
        },
    )
    runtime.settings_mgr.set_primary_tracker("auto")
    assert runtime.multi_tracker.resolve_primary_tracker() == "simkl"

    runtime.settings_mgr.set_primary_tracker("anilist")
    assert runtime.multi_tracker.resolve_primary_tracker() == "anilist"

    # Explicit unconfigured tracker falls back to first active
    runtime.settings_mgr.set_primary_tracker("trakt")
    assert runtime.multi_tracker.resolve_primary_tracker() == "simkl"
    runtime.settings_mgr.set_primary_tracker("auto")


@pytest.mark.asyncio
async def test_radarr_post_watch_hygiene_unmonitors_and_creates_tag() -> None:
    calls: list[tuple[str, str]] = []
    http = AsyncMock(spec=httpx.AsyncClient)

    async def fake_get(url: str, **_kwargs: object) -> httpx.Response:
        calls.append(("GET", url))
        if url.endswith("/api/v3/movie"):
            return _mock_response(
                200,
                [{"id": 10, "title": "Inception", "year": 2010, "tmdbId": 27205, "imdbId": "tt1375666"}],
            )
        if url.endswith("/api/v3/movie/10"):
            return _mock_response(200, {"id": 10, "title": "Inception", "monitored": True, "tags": []})
        if url.endswith("/api/v3/tag"):
            return _mock_response(200, [])
        return _mock_response(404, {})

    async def fake_post(url: str, **kwargs: object) -> httpx.Response:
        calls.append(("POST", url))
        assert kwargs.get("json") == {"label": "watched"}
        return _mock_response(201, {"id": 7, "label": "watched"})

    async def fake_put(url: str, **kwargs: object) -> httpx.Response:
        calls.append(("PUT", url))
        body = kwargs.get("json")
        assert isinstance(body, dict)
        assert body["monitored"] is False
        assert body["tags"] == [7]
        return _mock_response(200, body)

    http.get = AsyncMock(side_effect=fake_get)
    http.post = AsyncMock(side_effect=fake_post)
    http.put = AsyncMock(side_effect=fake_put)

    radarr = RadarrClient(base_url="http://radarr.example.test:7878", api_key="test-key", client=http)
    res = await radarr.apply_post_watch_hygiene(tmdb_id=27205, unmonitor=True, tag_label="watched")
    assert res == {"status": "updated", "movie_id": 10, "unmonitored": True, "tag_id": 7}
    assert ("PUT", "http://radarr.example.test:7878/api/v3/movie/10") in calls


@pytest.mark.asyncio
async def test_radarr_hygiene_reports_unmonitored_false_when_already_unmonitored_and_handles_bad_ids() -> None:
    http = AsyncMock(spec=httpx.AsyncClient)

    async def fake_get(url: str, **_kwargs: object) -> httpx.Response:
        if url.endswith("/api/v3/movie"):
            return _mock_response(
                200,
                [{"id": 11, "title": "Already Off", "year": 2020, "tmdbId": "not-a-number", "imdbId": "tt0000011"}],
            )
        if url.endswith("/api/v3/movie/11"):
            return _mock_response(200, {"id": 11, "title": "Already Off", "monitored": False, "tags": []})
        if url.endswith("/api/v3/tag"):
            return _mock_response(200, [{"id": 3, "label": "seen"}])
        return _mock_response(404, {})

    http.get = AsyncMock(side_effect=fake_get)
    http.put = AsyncMock(return_value=_mock_response(200, {}))

    radarr = RadarrClient(base_url="http://radarr.example.test:7878", api_key="test-key", client=http)
    res = await radarr.apply_post_watch_hygiene(imdb_id="tt0000011", unmonitor=True, tag_label="seen")
    assert res == {"status": "updated", "movie_id": 11, "unmonitored": False, "tag_id": 3}


@pytest.mark.asyncio
async def test_sonarr_post_watch_hygiene_only_unmonitors_ended_series() -> None:
    http = AsyncMock(spec=httpx.AsyncClient)

    async def fake_get(url: str, **_kwargs: object) -> httpx.Response:
        if url.endswith("/api/v3/series"):
            return _mock_response(200, [{"id": 5, "title": "Ongoing Show", "tvdbId": 12345}])
        if url.endswith("/api/v3/series/5"):
            return _mock_response(200, {"id": 5, "title": "Ongoing Show", "status": "continuing", "monitored": True})
        return _mock_response(404, {})

    http.get = AsyncMock(side_effect=fake_get)
    http.put = AsyncMock()

    sonarr = SonarrClient(base_url="http://sonarr.example.test:8989", api_key="test-key", client=http)
    res = await sonarr.apply_post_watch_hygiene(tvdb_id=12345, unmonitor_if_ended=True)
    assert res == {"status": "unchanged", "series_id": 5}
    assert http.put.await_count == 0


@pytest.mark.asyncio
async def test_sonarr_post_watch_hygiene_title_fallback_requires_matching_year() -> None:
    http = AsyncMock(spec=httpx.AsyncClient)

    async def fake_get(url: str, **_kwargs: object) -> httpx.Response:
        if url.endswith("/api/v3/series"):
            return _mock_response(
                200,
                [
                    {"id": 1, "title": "Battlestar Galactica", "year": 1978},
                    {"id": 2, "title": "Battlestar Galactica", "year": 2004},
                ],
            )
        if url.endswith("/api/v3/series/2"):
            return _mock_response(
                200, {"id": 2, "title": "Battlestar Galactica", "status": "ended", "monitored": True, "tags": []}
            )
        return _mock_response(404, {})

    http.get = AsyncMock(side_effect=fake_get)
    http.put = AsyncMock(return_value=_mock_response(200, {}))

    sonarr = SonarrClient(base_url="http://sonarr.example.test:8989", api_key="test-key", client=http)
    # Without year, title-only fallback must not match a remake.
    assert await sonarr.apply_post_watch_hygiene(title="Battlestar Galactica", unmonitor_if_ended=True) == {
        "status": "not_found"
    }
    res = await sonarr.apply_post_watch_hygiene(title="Battlestar Galactica", year=2004, unmonitor_if_ended=True)
    assert res == {"status": "updated", "series_id": 2, "unmonitored": True, "tag_id": None}


@pytest.mark.asyncio
async def test_sonarr_hygiene_runs_without_watch_list_and_skips_secondary_viewer() -> None:
    settings_mgr = MagicMock()
    settings_mgr.is_watch_lists_auto_remove_on_finish_enabled.return_value = True
    settings_mgr.get_post_watch_hygiene_settings.return_value = {
        "unmonitor_radarr_on_watch": True,
        "unmonitor_sonarr_ended_on_watch": True,
        "radarr_watched_tag": "watched",
        "sonarr_watched_tag": "finished",
    }
    watch_list_mgr = MagicMock()
    watch_list_mgr.find_matching_items.return_value = []

    trakt_primary = MagicMock()
    trakt_primary.is_authenticated.return_value = True
    trakt_primary.lookup_by_external_id = AsyncMock(return_value=[{"show": {"ids": {"trakt": 42}}}])
    trakt_primary.get_show_details = AsyncMock(return_value={"status": "ended"})
    trakt_primary.get_show_watched_progress = AsyncMock(
        return_value={"aired": 10, "completed": 10, "seasons": [{"number": 1, "episodes": [{"number": 10}]}]}
    )

    trakt_secondary = MagicMock()
    trakt_secondary.is_authenticated.return_value = True
    user_mgr = MagicMock()
    user_mgr.get_client.side_effect = lambda username: trakt_secondary if username == "partner" else trakt_primary

    radarr = MagicMock()
    radarr.is_configured = True
    radarr.apply_post_watch_hygiene = AsyncMock(return_value={"status": "updated"})
    sonarr = MagicMock()
    sonarr.is_configured = True
    sonarr.apply_post_watch_hygiene = AsyncMock(return_value={"status": "updated"})

    lifecycle = WatchListLifecycle(
        trakt=trakt_primary,
        watch_list_mgr=watch_list_mgr,
        settings_mgr=settings_mgr,
        user_mgr=user_mgr,
        radarr=radarr,
        sonarr=sonarr,
    )

    # Primary viewer finishes an ended show NOT in any Watch List -> Sonarr hygiene runs with year.
    await lifecycle.handle_completed_media(
        ParsedMedia(
            event="media.scrobble",
            media_type="episode",
            title="Finale",
            show_title="Mini Series",
            show_year=2022,
            season=1,
            episode=10,
            username="admin",
            ids_scope="show",
            show_ids={"tvdb": "99999"},
        )
    )
    sonarr.apply_post_watch_hygiene.assert_awaited_once()
    assert sonarr.apply_post_watch_hygiene.await_args.kwargs["year"] == 2022

    # Secondary household viewer must NOT trigger Radarr or Sonarr hygiene.
    radarr.apply_post_watch_hygiene.reset_mock()
    sonarr.apply_post_watch_hygiene.reset_mock()
    await lifecycle.handle_completed_media(
        ParsedMedia(
            event="media.scrobble",
            media_type="movie",
            title="Shared Movie",
            year=2024,
            username="partner",
            ids={"tmdb": "555"},
        )
    )
    await lifecycle.handle_completed_media(
        ParsedMedia(
            event="media.scrobble",
            media_type="episode",
            title="Finale",
            show_title="Mini Series",
            show_year=2022,
            season=1,
            episode=10,
            username="partner",
            ids_scope="show",
            show_ids={"tvdb": "99999"},
        )
    )
    assert radarr.apply_post_watch_hygiene.await_count == 0
    assert sonarr.apply_post_watch_hygiene.await_count == 0


def test_letterboxd_csv_parse_dedupe_and_privacy(tmp_path: Path) -> None:
    official_diary = (
        "Date,Name,Year,Letterboxd URI,Rating,Rewatch,Tags,Watched Date\n"
        "2026-12-01,Dune,2021,https://boxd.it/abc,4.5,No,sci-fi,2026-12-01\n"
        "2026-12-02,Private Film,2025,https://boxd.it/xyz,3,,secret,2026-12-02\n"
    )
    rows = parse_letterboxd_csv(official_diary)
    assert len(rows) == 2
    assert rows[0]["Title"] == "Dune"
    assert rows[0]["Rating10"] == "9"
    assert rows[0]["Rating"] == "4.5"

    policy = MagicMock()
    policy.saved_viewing.side_effect = lambda media, **_kw: MagicMock(eligible=media.title != "Private Film")

    client = LetterboxdClient(diary_file=tmp_path / "diary.json", eligibility_policy=policy)
    preview = client.preview_csv_import(official_diary)
    assert preview["parsed"] == 2
    assert preview["to_import"] == 1
    assert preview["excluded_privacy"] == 1

    imported = client.import_csv_entries(official_diary)
    assert imported["imported"] == 1
    assert imported["excluded_privacy"] == 1
    assert imported["diary_count"] == 1

    # Re-import skips duplicate
    again = client.import_csv_entries(official_diary)
    assert again["imported"] == 0
    assert again["duplicates"] == 1

    with pytest.raises(ValueError, match="empty"):
        parse_letterboxd_csv("   ")


def test_letterboxd_csv_bom_lowercase_headers_and_real_eligibility(runtime, monkeypatch) -> None:
    # Default min_duration_seconds is 300; real EligibilityPolicy must still admit imported rows
    # while enforcing Incognito exclusion rules.
    assert runtime.settings_mgr.get_rules_settings()["min_duration_seconds"] >= 300
    runtime.incognito_mgr.store.create_exclusion_rule(
        "global",
        None,
        "movie",
        {"imdb": "tt9999999"},
        label="Secret Film",
        now=1700000000.0,
    )

    bom_csv = (
        "\ufeffdate,name,year,rating,watched date,imdbID\n"
        "2026-12-10,Inception,2010,5,2026-12-10,tt1375666\n"
        "2026-12-11,Secret Film,2025,3,2026-12-11,tt9999999\n"
        "2026-12-12,Bad Date Movie,2021,4,not-a-date,\n"
    )
    rows = parse_letterboxd_csv(bom_csv)
    assert rows[0]["Title"] == "Inception"
    assert rows[0]["title"] == "Inception"
    assert rows[0]["WatchedDate"] == "2026-12-10"
    assert rows[2]["WatchedDate"] == ""

    preview = runtime.letterboxd.preview_csv_import(bom_csv)
    assert preview["parsed"] == 3
    assert preview["to_import"] == 2
    assert preview["excluded_privacy"] == 1
    assert all("_source_context" not in item for item in preview["sample"])

    mutated = []
    monkeypatch.setattr(runtime.tracker_diagnostics_handlers, "on_diary_mutated", lambda: mutated.append(True))

    res = runtime.letterboxd.import_csv_entries(bom_csv)
    assert res["imported"] == 2
    assert res["excluded_privacy"] == 1
    diary_titles = [entry.get("title") for entry in runtime.letterboxd.get_diary_entries(limit=50)]
    assert "Inception" in diary_titles
    assert "Bad Date Movie" in diary_titles
    assert "Secret Film" not in diary_titles
    csv_out = runtime.letterboxd.generate_csv()
    assert "Inception" in csv_out
    assert "Secret Film" not in csv_out
    assert mutated == []


@pytest.mark.asyncio
async def test_letterboxd_import_route_triggers_on_diary_mutated(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
    mutated: list[bool] = []
    monkeypatch.setattr(runtime.tracker_diagnostics_handlers, "on_diary_mutated", lambda: mutated.append(True))
    sample_csv = "Title,Year,WatchedDate,Rating10\nArrival,2016,2026-12-15,9\n"
    async with make_async_test_client(runtime.app) as client:
        resp = await client.post("/api/letterboxd/import", json={"csv_content": sample_csv})
        assert resp.status_code == 200
        assert resp.json()["imported"] == 1
    assert mutated == [True]


@pytest.mark.asyncio
async def test_letterboxd_import_api_auth_and_demo(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    sample_csv = "Title,Year,WatchedDate,Rating10\nInception,2010,2026-12-10,10\n"
    async with make_async_test_client(runtime.app) as client:
        unauth_preview = await client.post("/api/letterboxd/import-preview", json={"csv_content": sample_csv})
        assert unauth_preview.status_code == 401
        unauth_import = await client.post("/api/letterboxd/import", json={"csv_content": sample_csv})
        assert unauth_import.status_code == 401

        demo_preview = await client.post("/api/letterboxd/import-preview?demo=true", json={"csv_content": sample_csv})
        assert demo_preview.status_code == 200
        assert demo_preview.json()["to_import"] == 2

        demo_import = await client.post("/api/letterboxd/import?demo=true", json={"csv_content": sample_csv})
        assert demo_import.status_code == 200
        assert demo_import.json()["imported"] == 2

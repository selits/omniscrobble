"""Focused tests migrated from the former test_scrobbler monolith."""

import asyncio
import csv
import io
import json
import zipfile
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.plex_parser import ParsedMedia
from app.services.incognito_manager import PlaybackSessionIdentity
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


@pytest.mark.asyncio
async def test_tmdb_client_operations(monkeypatch, runtime):
    """Verify TMDbClient watchlist sync, ratings, and connection check."""
    from app.clients.tmdb_client import TMDbClient

    monkeypatch.setattr(runtime.Config, "TMDB_API_KEY", "test_tmdb_key")
    monkeypatch.setattr(runtime.Config, "TMDB_READ_ACCESS_TOKEN", "test_token")
    monkeypatch.setattr(runtime.Config, "TMDB_ACCOUNT_ID", "12345")
    monkeypatch.setattr(runtime.Config, "TMDB_SESSION_ID", "test_session")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/account/12345/watchlist" in url:
            return httpx.Response(200, json={"status_code": 1, "status_message": "Success."})
        elif "/movie/27205/rating" in url:
            return httpx.Response(200, json={"status_code": 1, "status_message": "Success."})
        elif "/tv/95396/season/1/episode/1/rating" in url:
            return httpx.Response(200, json={"status_code": 1, "status_message": "Success."})
        elif "/account" in url:
            return httpx.Response(200, json={"id": 12345, "username": "cinephile_test"})
        return httpx.Response(404, json={"status_message": "Not found"})

    transport = httpx.MockTransport(handler)
    client = TMDbClient(runtime.Config, transport=transport)

    assert client.is_configured() is True
    conn = await client.check_connection()
    assert conn["status"] == "connected"
    assert conn["authenticated"] is True

    # Watchlist sync
    res_w = await client.sync_watchlist(media_type="movie", tmdb_id=27205, watchlist=True)
    assert res_w["status"] == "success"
    assert res_w["action"] == "add"

    # Movie Rating sync (1-10 scale)
    res_r_m = await client.sync_rating(media_type="movie", tmdb_id=27205, rating=8)
    assert res_r_m["status"] == "success"
    assert res_r_m["rating"] == 8.0

    # TV Episode Rating sync
    res_r_e = await client.sync_rating(media_type="episode", tmdb_id=95396, season=1, episode=1, rating=10)
    assert res_r_e["status"] == "success"
    assert res_r_e["rating"] == 10.0

    await client.close()


@pytest.mark.asyncio
async def test_kitsu_client_operations(monkeypatch, runtime):
    """Verify KitsuClient anime search, progress updates, ratings, and delete progress."""
    from app.clients.kitsu_client import KitsuClient

    monkeypatch.setattr(runtime.Config, "KITSU_API_KEY", "test_kitsu_token")
    monkeypatch.setattr(runtime.Config, "KITSU_USER_ID", "999")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/anime" in url and "filter%5Btext%5D=Attack" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "7442",
                            "type": "anime",
                            "attributes": {
                                "canonicalTitle": "Attack on Titan",
                                "startDate": "2013-04-07",
                                "episodeCount": 25,
                            },
                        }
                    ]
                },
            )
        elif "/library-entries" in url and request.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "entry_1", "attributes": {"progress": 4, "ratingTwenty": 18}}]}
            )
        elif "/library-entries" in url and request.method == "PATCH":
            return httpx.Response(200, json={"data": {"id": "entry_1", "attributes": {"progress": 5}}})
        elif "/library-entries/entry_1" in url and request.method == "DELETE":
            return httpx.Response(204)
        elif "/users" in url:
            return httpx.Response(200, json={"data": [{"id": "999", "attributes": {"name": "kitsu_otaku"}}]})
        return httpx.Response(200, json={"data": []})

    transport = httpx.MockTransport(handler)
    client = KitsuClient(runtime.Config, transport=transport)

    assert client.is_configured() is True
    conn = await client.check_connection()
    assert conn["status"] == "connected"
    assert conn["user"] == "kitsu_otaku"

    # Search anime
    search_res = await client.search_anime("Attack on Titan", 2013)
    assert search_res is not None
    assert search_res["id"] == "7442"
    assert search_res["title"] == "Attack on Titan"
    assert search_res["episode_count"] == 25

    # Update progress
    prog_res = await client.update_progress(anime_id="7442", episode_number=5, total_episodes=25)
    assert prog_res["status"] == "success"
    assert prog_res["progress"] == 5

    # Update rating (converted to ratingTwenty)
    rate_res = await client.update_rating(anime_id="7442", rating=9)
    assert rate_res["status"] == "success"
    assert rate_res["ratingTwenty"] == 18

    # Delete progress
    del_res = await client.delete_progress(anime_id="7442")
    assert del_res["status"] == "deleted"

    await client.close()


@pytest.mark.asyncio
async def test_letterboxd_client_diary_and_csv(tmp_path, monkeypatch, runtime):
    """Verify LetterboxdClient persistent diary store and RFC-4180 CSV export."""
    from app.clients.letterboxd_client import LetterboxdClient

    diary_file = tmp_path / "test_diary.json"
    monkeypatch.setattr(runtime.Config, "LETTERBOXD_USERNAME", "cinephile_test")

    client = LetterboxdClient(runtime.Config, diary_file=diary_file)
    assert client.is_configured() is True
    conn = await client.check_connection()
    assert conn["status"] == "connected"
    assert conn["user"] == "cinephile_test"

    # Log entry 1
    log1 = await client.log_movie_entry(
        title="Inception",
        year=2010,
        rating=9,
        imdb_id="tt1375666",
        tmdb_id=27205,
    )
    assert log1["status"] == "logged"
    assert log1["stars"] == 4.5
    assert log1["rating10"] == 9

    # Log entry 2
    log2 = await client.log_movie_entry(
        title="Dune: Part Two",
        year=2024,
        rating=10,
        imdb_id="tt15239678",
        tmdb_id=693134,
        tags=["imax", "sci-fi"],
    )
    assert log2["status"] == "logged"
    assert log2["stars"] == 5.0

    # Get diary entries
    diary = client.get_diary_entries()
    assert len(diary) == 2
    assert diary[0]["title"] == "Inception"

    # Generate CSV export
    csv_content = client.generate_csv_export()
    assert "Title,Year,WatchedDate,Rating10,Rating,Rewatch,Tags,Review,imdbID,tmdbID" in csv_content
    assert "Inception,2010" in csv_content
    assert "4.5" in csv_content
    assert "tt1375666" in csv_content
    assert "Dune: Part Two,2024" in csv_content

    await client.close()


@pytest.mark.asyncio
async def test_serializd_client_operations(monkeypatch, runtime):
    """Verify SerializdClient TV episode diary logging and ratings."""
    from app.clients.serializd_client import SerializdClient

    monkeypatch.setattr(runtime.Config, "SERIALIZD_USERNAME", "binger_test")
    monkeypatch.setattr(runtime.Config, "SERIALIZD_TOKEN", "serializd_jwt_token")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/me" in url or "/user/binger_test" in url:
            return httpx.Response(200, json={"username": "binger_test", "total_episodes": 340})
        elif "/log" in url:
            return httpx.Response(200, json={"success": True, "id": "log_123"})
        elif "/review" in url or "/rating" in url:
            return httpx.Response(200, json={"success": True, "rating": 4.5})
        return httpx.Response(200, json={"success": True})

    transport = httpx.MockTransport(handler)
    client = SerializdClient(runtime.Config, transport=transport)

    assert client.is_configured() is True
    conn = await client.check_connection()
    assert conn["status"] == "connected"
    assert conn["user"] == "binger_test"

    # Log TV episode
    res_ep = await client.log_episode(
        show_title="Severance",
        season=1,
        episode=1,
        tmdb_id=95396,
        rating=10,
    )
    assert res_ep["status"] == "success"
    assert res_ep["show"] == "Severance"
    assert res_ep["rating"] == 5.0

    # Sync show rating
    res_r = await client.sync_rating(show_title="Severance", tmdb_id=95396, rating=9)
    assert res_r["status"] == "success"
    assert res_r["rating"] == 4.5

    await client.close()


@pytest.mark.asyncio
async def test_mdblist_client_operations(monkeypatch, runtime):
    """Verify MDBListClient external score enrichment and watchlist ingestion."""
    from app.clients.mdblist_client import MDBListClient

    monkeypatch.setattr(runtime.Config, "MDBLIST_API_KEY", "test_mdblist_key")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/user" in url:
            return httpx.Response(200, json={"user": "collector_test", "valid": True})
        elif "/watchlist" in url:
            return httpx.Response(200, json={"status": "added", "title": "Inception"})
        else:
            return httpx.Response(
                200,
                json={
                    "id": 27205,
                    "title": "Inception",
                    "year": 2010,
                    "score": 87,
                    "ratings": [
                        {"source": "imdb", "value": 8.8, "score": 88},
                        {"source": "tomatoes", "value": 87, "score": 87},
                        {"source": "metacritic", "value": 74, "score": 74},
                        {"source": "letterboxd", "value": 4.2, "score": 84},
                    ],
                },
            )

    transport = httpx.MockTransport(handler)
    client = MDBListClient(runtime.Config, transport=transport)

    assert client.is_configured() is True
    conn = await client.check_connection()
    assert conn["status"] == "connected"

    # Get aggregated ratings
    ratings = await client.get_item_ratings(media_type="movie", imdb_id="tt1375666", tmdb_id=27205)
    assert ratings is not None
    assert ratings["score"] == 87
    assert ratings["imdb"] == 8.8
    assert ratings["tomatoes"] == 87
    assert ratings["letterboxd"] == 4.2

    # Watchlist ingestion
    watch_res = await client.add_to_watchlist(media_type="movie", imdb_id="tt1375666", tmdb_id=27205)
    assert watch_res["status"] == "success"

    await client.close()


@pytest.mark.asyncio
async def test_multi_tracker_categorized_status_and_capabilities(tmp_path, monkeypatch, runtime):
    """Verify MultiTrackerManager 4-category taxonomy and registry."""
    from unittest.mock import AsyncMock

    from app.clients import (
        AniListClient,
        KitsuClient,
        LetterboxdClient,
        MDBListClient,
        MyAnimeListClient,
        SerializdClient,
        SimklClient,
        TMDbClient,
    )
    from app.services.multi_tracker import MultiTrackerManager

    mt = MultiTrackerManager(
        runtime.Config,
        simkl_client=SimklClient(
            runtime.Config, settings=runtime.settings_mgr, crypto=runtime.application_services.settings.crypto
        ),
        anilist_client=AniListClient(
            runtime.Config, settings=runtime.settings_mgr, crypto=runtime.application_services.settings.crypto
        ),
        mal_client=MyAnimeListClient(
            runtime.Config, settings=runtime.settings_mgr, crypto=runtime.application_services.settings.crypto
        ),
        kitsu_client=KitsuClient(runtime.Config),
        tmdb_client=TMDbClient(runtime.Config),
        letterboxd_client=LetterboxdClient(runtime.Config, diary_file=tmp_path / "diary.json"),
        serializd_client=SerializdClient(runtime.Config),
        mdblist_client=MDBListClient(runtime.Config),
        settings=runtime.settings_mgr,
        notifier_service=runtime.notifier,
    )

    reg = mt.get_registered_trackers()
    assert len(reg) == 9
    assert reg["trakt"]["category"] == "universal"
    assert reg["simkl"]["category"] == "universal"
    assert reg["tmdb"]["category"] == "universal"
    assert reg["anilist"]["category"] == "anime"
    assert reg["myanimelist"]["category"] == "anime"
    assert reg["kitsu"]["category"] == "anime"
    assert reg["letterboxd"]["category"] == "social_diary"
    assert reg["serializd"]["category"] == "social_diary"
    assert reg["mdblist"]["category"] == "lists_ratings"
    assert reg["trakt"]["capabilities"] == [
        "realtime_playback",
        "history",
        "progress",
        "ratings",
        "watchlist",
        "collection",
        "search",
    ]
    assert reg["simkl"]["supports_watchlist"] is False
    assert reg["mdblist"]["supports_ratings"] is False
    assert reg["anilist"]["supports_progress"] is True
    reg["trakt"]["capabilities"].clear()
    assert "history" in mt.get_registered_trackers()["trakt"]["capabilities"]

    for client in (
        mt.simkl_client,
        mt.anilist_client,
        mt.mal_client,
        mt.kitsu_client,
        mt.tmdb_client,
        mt.letterboxd_client,
        mt.serializd_client,
        mt.mdblist_client,
    ):
        monkeypatch.setattr(
            client, "check_connection", AsyncMock(return_value={"authenticated": False, "enabled": False})
        )
    status = await mt.get_status()
    assert "categories" in status
    assert status["categories"]["universal"] == ["trakt", "simkl", "tmdb"]
    assert status["categories"]["anime"] == ["anilist", "myanimelist", "kitsu"]
    assert status["categories"]["social_diary"] == ["letterboxd", "serializd"]
    assert status["categories"]["lists_ratings"] == ["mdblist"]
    assert "trackers" in status
    assert len(status["trackers"]) == 9
    assert "collection" in status["trackers"]["trakt"]["capabilities"]
    assert status["trackers"]["simkl"]["supports_watchlist"] is False
    assert status["trackers"]["mdblist"]["supports_ratings"] is False

    await mt.close()


@pytest.mark.asyncio
async def test_tracker_capability_skip_reason_is_recorded_in_delivery_details(runtime):
    from app.services.multi_tracker import MultiTrackerManager

    manager = MultiTrackerManager(
        config=runtime.Config, settings=runtime.settings_mgr, notifier_service=runtime.notifier
    )
    media = ParsedMedia(event="media.play", media_type="movie", title="Capability Test", username="tester", progress=1)
    result = await manager.dispatch_scrobble(
        action="start",
        media=media,
        trakt_client=MagicMock(),
        progress=1,
        selected_trackers=["letterboxd"],
    )
    assert result["skipped"]["letterboxd"]["reason"] == "This tracker does not support live playback updates."
    delivery = runtime._tracker_delivery_from_result(result, "manual_start")
    assert delivery["letterboxd"] == "skipped"
    details = runtime._initial_delivery_details(result, delivery)
    assert details["letterboxd"]["reason"] == result["skipped"]["letterboxd"]["reason"]
    assert runtime._delivery_category("skipped", result["skipped"]["letterboxd"]) == "unsupported"
    await manager.close()


@pytest.mark.asyncio
async def test_cloud_tracker_api_endpoints(runtime):
    """Verify HTTP API endpoints for all cloud trackers, Letterboxd CSV export, and relay."""
    client = make_async_test_client(runtime.app)

    # 1. Structured Multi-Tracker status
    res = await client.get("/api/trackers/status")
    assert res.status_code == 200
    data = res.json()
    assert "categories" in data
    assert "universal" in data["categories"]
    assert "anime" in data["categories"]
    assert "social_diary" in data["categories"]
    assert "lists_ratings" in data["categories"]
    assert "trackers" in data

    # 2. TMDb status
    res_tmdb = await client.get("/api/tmdb/status")
    assert res_tmdb.status_code == 200
    assert "status" in res_tmdb.json()

    # 3. Kitsu status
    res_kitsu = await client.get("/api/kitsu/status")
    assert res_kitsu.status_code == 200
    assert "status" in res_kitsu.json()

    # 4. Letterboxd status & diary
    res_lb = await client.get("/api/letterboxd/status")
    assert res_lb.status_code == 200

    res_diary = await client.get("/api/letterboxd/diary")
    assert res_diary.status_code == 200
    assert isinstance(res_diary.json(), list)

    res_export = await client.get("/api/letterboxd/export")
    assert res_export.status_code == 200
    assert "text/csv" in res_export.headers.get("content-type", "")
    assert "Title,Year,WatchedDate" in res_export.text

    # 5. Serializd status
    res_ser = await client.get("/api/serializd/status")
    assert res_ser.status_code == 200

    # 6. MDBList status & ratings endpoint (demo and unconfigured behaviors)
    res_mdb = await client.get("/api/mdblist/status")
    assert res_mdb.status_code == 200

    res_mdb_r = await client.get("/api/mdblist/ratings?demo=true")
    assert res_mdb_r.status_code == 200
    assert res_mdb_r.json().get("title") == "Dune: Part Two"

    # 7. Relay status
    res_relay = await client.get("/api/relay/status")
    assert res_relay.status_code == 200
    relay_data = res_relay.json()
    assert "SeriesGuide" in relay_data.get("supported_apps", [])
    assert "Showly" in relay_data.get("supported_apps", [])


@pytest.mark.asyncio
async def test_letterboxd_download_feed_and_snapshot_use_current_row_eligibility(runtime, offline_anime_resolution):
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)
    film = ParsedMedia(
        event="media.scrobble", media_type="movie", title="Example Film", year=2024, username="viewer",
        duration_ms=5_400_000, library_section_title="Shared", file_path="/media/shared/example.mkv",
        server_type="jellyfin",
        raw_payload={"ServerId": "server-id", "UserId": "source-id", "PlaySessionId": "session-id"},
    )
    selections = {"selected_trackers": ["letterboxd"]}
    await runtime.multi_tracker.dispatch_scrobble("scrobble", film, runtime.trakt, 100.0, **selections)
    private = film.model_copy(update={
        "library_section_title": "Private", "rating": 10, "username": "other-viewer",
        "raw_payload": {"ServerId": "server-id", "UserId": "other-id", "PlaySessionId": "other-session"},
    })
    await runtime.multi_tracker.dispatch_manual_scrobble(private, runtime.trakt, **selections)
    path_filtered = film.model_copy(update={"title": "Path filtered", "file_path": "/media/restricted/example.mkv"})
    result = await runtime.multi_tracker.dispatch_rating(path_filtered, runtime.trakt, 8, **selections)
    assert "_source_context" not in result["letterboxd"]["entry"]
    await runtime.letterboxd.log_movie_entry(title="Legacy Film", year=2018)
    stored = json.loads(runtime.letterboxd.data_file.read_text())
    assert stored[0]["_source_context"]["session_id"] == "session-id"
    assert stored[1]["_source_context"]["account"] == "other-id"
    assert "_source_context" not in stored[3]

    runtime.settings_mgr.update_rules_settings({
        "ignore_libraries": ["Private"], "ignore_path_patterns": ["restricted"],
    })
    async with make_async_test_client(runtime.app) as client:
        for enabled in (True, False):
            runtime.settings_mgr.set_tracker_enabled("letterboxd", enabled)
            downloaded = await client.get("/api/letterboxd/export")
            assert downloaded.status_code == 200
            assert "no-store" in downloaded.headers["Cache-Control"]
            rows = list(csv.DictReader(io.StringIO(downloaded.text)))
            assert [row["Title"] for row in rows] == (["Example Film"] if enabled else [])
            if enabled:
                assert rows[0]["Rating10"] == "" and rows[0]["Rewatch"] == "No"
            feed = await client.get("/api/letterboxd/diary")
            assert [row["title"] for row in feed.json()] == [row["Title"] for row in rows]
            assert "source-id" not in feed.text
            report = await client.post("/api/sync/background/run")
            assert report.status_code == 200
            snapshot = runtime.cloud_sync_mgr.exports_dir / "letterboxd_diary.csv"
            assert snapshot.read_text() == downloaded.text
    assert json.loads(runtime.letterboxd.data_file.read_text()) == stored


@pytest.mark.asyncio
async def test_restored_letterboxd_provenance_applies_to_open_client(runtime, tmp_path):
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)
    runtime.settings_mgr.update_rules_settings({"ignore_libraries": ["Private"]})
    runtime.letterboxd.data_file = tmp_path / "owned-diary.json"
    await runtime.letterboxd.log_movie_entry(title="Replaced Film")
    records = [
        {"Title": "Old Film", "Year": 2018},
        {"Title": "Filtered Film", "_source_context": {"library_section_title": "Private"}},
        {"Title": "Verified Film", "_source_context": {"library_section_title": "Shared", "duration_ms": 5_400_000}},
    ]
    snapshot = runtime.cloud_sync_mgr.exports_dir / "letterboxd_diary.csv"
    snapshot.write_text("Old Film\nFiltered Film\n", encoding="utf-8")
    archive = io.BytesIO()
    incognito_snapshot = runtime.incognito_mgr.store.backup_snapshot()
    assert incognito_snapshot is not None
    with zipfile.ZipFile(archive, "w") as backup:
        backup.writestr("data/letterboxd_diary.json", json.dumps(records))
        backup.writestr("data/incognito.db", incognito_snapshot)
    files = {"backup_file": ("diary.zip", archive.getvalue(), "application/zip")}
    async with make_async_test_client(runtime.app) as client:
        demo_response = await client.post("/api/settings/rules?demo=true", json={"ignore_libraries": ["Shared"]})
        assert demo_response.status_code == 200
        assert snapshot.read_text(encoding="utf-8") == "Old Film\nFiltered Film\n"
        preview = await client.post("/api/restore/preview", files=files)
        assert preview.status_code == 200
        assert (await client.post("/api/restore", files=files)).status_code == 200
        exported = await client.get("/api/letterboxd/export")
        saved = await client.get("/api/backup")
        with zipfile.ZipFile(io.BytesIO(saved.content)) as backup:
            assert json.loads(backup.read("data/letterboxd_diary.json")) == records
    assert "Old Film" not in exported.text
    assert "Verified Film" in exported.text
    assert snapshot.read_text(encoding="utf-8") == exported.text
    assert "Filtered Film" not in exported.text and "Replaced Film" not in exported.text
    assert json.loads(runtime.letterboxd.data_file.read_text()) == records


@pytest.mark.asyncio
async def test_cloud_tracker_security_and_privacy(monkeypatch, tmp_path, runtime):
    """Verify admin authorization, privacy masking, and backup inclusion for cloud trackers."""

    client = make_async_test_client(runtime.app)

    # 1. When WEBHOOK_SECRET is set, non-admin requests to /api/letterboxd/export and /api/letterboxd/diary return 401
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "super_secret_webhook_key_123")

    # Unauthenticated export & diary
    res_export_unauth = await client.get("/api/letterboxd/export")
    assert res_export_unauth.status_code == 401

    res_diary_unauth = await client.get("/api/letterboxd/diary")
    assert res_diary_unauth.status_code == 401

    # Authenticated export & diary with ?token=
    res_export_auth = await client.get("/api/letterboxd/export?token=super_secret_webhook_key_123")
    assert res_export_auth.status_code == 200
    assert "text/csv" in res_export_auth.headers.get("content-type", "")

    res_diary_auth = await client.get("/api/letterboxd/diary?token=super_secret_webhook_key_123")
    assert res_diary_auth.status_code == 200

    # Demo bypass for diary
    res_diary_demo = await client.get("/api/letterboxd/diary?demo=true")
    assert res_diary_demo.status_code == 200
    assert len(res_diary_demo.json()) >= 1

    # 2. Non-admin privacy masking for usernames across tracker status endpoints
    runtime.kitsu.user_name = "kitsu_otaku_master"
    runtime.letterboxd.username = "letterboxd_cinephile"
    runtime.serializd.username = "serializd_binger"

    async def mock_kitsu_check():
        return {
            "name": "Kitsu",
            "configured": True,
            "authenticated": True,
            "enabled": True,
            "status": "connected",
            "user": "kitsu_otaku_master",
            "username": "kitsu_otaku_master",
            "message": "Connected as @kitsu_otaku_master",
        }

    monkeypatch.setattr(runtime.kitsu, "check_connection", mock_kitsu_check)

    # Non-admin status view masks usernames
    res_kitsu_masked = await client.get("/api/kitsu/status")
    assert res_kitsu_masked.status_code == 200
    assert res_kitsu_masked.json().get("user") != "kitsu_otaku_master"

    res_lb_masked = await client.get("/api/letterboxd/status")
    assert res_lb_masked.status_code == 200
    assert res_lb_masked.json().get("user") != "letterboxd_cinephile"

    res_ser_masked = await client.get("/api/serializd/status")
    assert res_ser_masked.status_code == 200
    assert res_ser_masked.json().get("user") != "serializd_binger"

    # Admin view with header x-webhook-secret reveals full username
    res_kitsu_admin = await client.get(
        "/api/kitsu/status", headers={"x-webhook-secret": "super_secret_webhook_key_123"}
    )
    assert res_kitsu_admin.status_code == 200
    assert res_kitsu_admin.json().get("user") == "kitsu_otaku_master"

    # 3. Parameter validation on /api/mdblist/ratings: 400 when missing both ids
    monkeypatch.setattr(runtime.mdblist, "is_configured", lambda: True)
    res_mdb_bad = await client.get("/api/mdblist/ratings?token=super_secret_webhook_key_123")
    assert res_mdb_bad.status_code == 400
    assert "Either imdb_id or tmdb_id" in res_mdb_bad.json().get("detail", "")

    # 4. Backup zip includes letterboxd_diary.json when present
    diary_file = tmp_path / "letterboxd_diary.json"
    diary_file.write_text('[{"title": "Inception", "year": 2010}]', encoding="utf-8")
    monkeypatch.setattr(runtime.letterboxd, "data_file", diary_file)

    backup_data_dir = tmp_path / "backup-data"
    backup_data_dir.mkdir()
    rules_file = backup_data_dir / "automation_rules.json"
    rules_file.write_text('[{"id":"rule-1","name":"Pause anime","action":"suppress"}]', encoding="utf-8")
    provenance_file = backup_data_dir / "cross_sync_provenance.json"
    provenance_file.write_text('{"version":1,"records":[]}', encoding="utf-8")
    monkeypatch.setattr(runtime.Config, "BASE_DIR", tmp_path)
    (tmp_path / "data").mkdir(exist_ok=True)
    rules_file.rename(tmp_path / "data" / "automation_rules.json")
    provenance_file.rename(tmp_path / "data" / "cross_sync_provenance.json")

    res_backup = await client.get("/api/backup?token=super_secret_webhook_key_123")
    assert res_backup.status_code == 200
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(res_backup.content), "r") as zf:
        names = zf.namelist()
        assert "data/letterboxd_diary.json" in names
        assert "data/automation_rules.json" in names
        assert "data/cross_sync_provenance.json" in names


@pytest.mark.asyncio
async def test_cloud_tracker_resilience_and_errors(monkeypatch, runtime):
    """Verify error handling, HTTP error tolerances, and non-blocking resilience across trackers."""
    from app.clients.kitsu_client import KitsuClient
    from app.clients.mdblist_client import MDBListClient
    from app.clients.serializd_client import SerializdClient
    from app.clients.tmdb_client import TMDbClient

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "Internal upstream error"})

    transport = httpx.MockTransport(error_handler)

    monkeypatch.setattr(runtime.Config, "TMDB_API_KEY", "key")
    monkeypatch.setattr(runtime.Config, "KITSU_API_KEY", "token")
    monkeypatch.setattr(runtime.Config, "SERIALIZD_USERNAME", "user")
    monkeypatch.setattr(runtime.Config, "SERIALIZD_TOKEN", "token")
    monkeypatch.setattr(runtime.Config, "MDBLIST_API_KEY", "key")

    tmdb_c = TMDbClient(runtime.Config, transport=transport)
    kitsu_c = KitsuClient(runtime.Config, transport=transport)
    ser_c = SerializdClient(runtime.Config, transport=transport)
    mdb_c = MDBListClient(runtime.Config, transport=transport)

    res_t_rate = await tmdb_c.sync_rating(media_type="movie", tmdb_id=123, rating=8)
    assert res_t_rate["status"] == "error"

    res_t_watch = await tmdb_c.sync_watchlist(media_type="movie", tmdb_id=123, watchlist=True)
    assert res_t_watch["status"] == "error"

    res_k_search = await kitsu_c.search_anime("NonExistentShow", 2025)
    assert res_k_search is None

    res_k_prog = await kitsu_c.update_progress(anime_id=999, episode_number=1)
    assert res_k_prog["status"] == "error"

    res_k_rate = await kitsu_c.update_rating(anime_id=999, rating=8)
    assert res_k_rate["status"] == "error"

    res_k_del = await kitsu_c.delete_progress(anime_id=999)
    assert res_k_del["status"] in ("ignored", "error")

    res_s_log = await ser_c.log_episode(show_title="TestShow", season=1, episode=1)
    assert res_s_log["status"] == "error"

    res_m_ratings = await mdb_c.get_item_ratings(imdb_id="tt0000000")
    assert res_m_ratings is None

    res_m_watchlist = await mdb_c.add_to_watchlist(media_type="movie", imdb_id="tt0000000")
    assert res_m_watchlist["status"] == "error"

    await tmdb_c.close()
    await kitsu_c.close()
    await ser_c.close()
    await mdb_c.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cross_outcome", ["success", "write_failure", "scan_failure", "cancelled"])
async def test_cloud_sync_manager_run_cycle_and_letterboxd_export(tmp_path, runtime, monkeypatch, cross_outcome):
    """Verify CloudSyncManager executes full sync cycle, exports Letterboxd CSV, and records telemetry."""
    from app.services.cloud_sync_manager import CloudSyncManager

    class DummyConfig:
        BASE_DIR = tmp_path
        BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS = 12
        AUTO_ADD_FROM_WATCHLIST = True

    mgr = CloudSyncManager(config=DummyConfig, settings=runtime.settings_mgr)

    # Mock clients
    mock_lb = MagicMock()
    mock_lb.generate_csv.return_value = (
        "Date,Name,Year,Letterboxd URI,Rating,Rewatch\n2025-01-01,Dune: Part Two,2024,,5,\n"
    )

    reverse = runtime.reverse_sync_mgr
    cross = runtime.cross_tracker_sync
    plex = reverse.plex
    movie = {"title": "Dune", "year": 2021, "ids": {"tmdb": 438631}}
    server_only = {"title": "Plex Only", "year": 2020, "ids": {"tmdb": 100}}
    simkl_only = {"title": "Simkl Only", "year": 2021, "ids": {"tmdb": 101}}
    monkeypatch.setattr(plex, "is_configured", lambda: True)
    monkeypatch.setattr(plex, "get_library_sections", AsyncMock(return_value=[{"key": "1", "type": "movie"}]))
    monkeypatch.setattr(plex, "get_movies", AsyncMock(return_value=[
        {**movie, "rating_key": "1", "is_watched": False},
        {**server_only, "rating_key": "3", "is_watched": True},
    ]))
    mark_watched = AsyncMock(return_value=True)
    monkeypatch.setattr(plex, "mark_as_watched", mark_watched)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "get_watched_movies", AsyncMock(return_value=[{"movie": movie, "plays": 1}]))
    monkeypatch.setattr(runtime.trakt, "get_watched_shows", AsyncMock(return_value=[]))
    monkeypatch.setattr(runtime.trakt, "get_ratings", AsyncMock(return_value=[]))
    trakt_write = AsyncMock(return_value={"status": 200})
    monkeypatch.setattr(runtime.trakt, "sync_history", trakt_write)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "get_all_items", AsyncMock(return_value={
        "movies": [{"movie": simkl_only, "status": "completed"}],
    }))
    monkeypatch.setattr(cross, "_tmdb_ratings_ready", lambda: False)
    monkeypatch.setattr(cross, "task_factory", MagicMock(side_effect=AssertionError("Unexpected detached worker")))
    runtime.settings_mgr.update_rules_settings({"min_duration_seconds": 0})
    started = asyncio.Event()
    finish = asyncio.Event()

    async def write_to_simkl(_payload):
        started.set()
        await finish.wait()
        return {"status": "error" if cross_outcome == "write_failure" else "success"}

    simkl_write = AsyncMock(side_effect=write_to_simkl)
    monkeypatch.setattr(runtime.simkl, "bulk_sync_history", simkl_write)
    if cross_outcome == "scan_failure":
        assert await cross.scan_discrepancies()
        runtime.simkl.get_all_items.side_effect = RuntimeError("Failed to read Simkl")

    mock_arr = MagicMock()
    mock_arr.sonarr = MagicMock()
    mock_arr.sonarr.is_configured = True
    mock_arr.radarr = MagicMock()
    mock_arr.radarr.is_configured = False
    mock_arr.sync_watchlist = AsyncMock(return_value={"added": 1, "checked": 5})

    with (
        patch.object(
            runtime.settings_mgr,
            "get_reconciliation_settings",
            return_value={"server_type": "plex", "direction_default": "trakt_to_server"},
        ),
        patch.object(runtime.settings_mgr, "is_tracker_enabled", return_value=True),
    ):
        cycle = asyncio.create_task(mgr.run_sync_cycle(
            trigger="test_runner",
            letterboxd_client=mock_lb,
            reverse_sync_mgr=reverse,
            cross_tracker_sync=cross,
            arr_bridge=mock_arr,
        ))
        if cross_outcome != "scan_failure":
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                assert not cycle.done()
                assert mgr.get_status()["is_running"]
                assert (await mgr.run_sync_cycle())["status"] == "conflict"
                if cross_outcome == "cancelled":
                    cycle.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await cycle
                    assert not mgr.get_status()["is_running"]
                    assert cross._sync_progress["status"] == "cancelled"
                    assert not cross._sync_progress["in_progress"]
                    assert not cross._is_syncing
                    assert not mgr.state_file.exists()
                    return
            finally:
                finish.set()
                await asyncio.gather(cycle, return_exceptions=True)
        res = await cycle

        # Verify export file was written
        export_file = tmp_path / "data" / "exports" / "letterboxd_diary.csv"
        assert export_file.exists()
        content = export_file.read_text(encoding="utf-8")
        assert "Dune: Part Two" in content

        # Verify state
        expected_status = "success" if cross_outcome == "success" else "partial_error"
        assert res["last_run_status"] == expected_status
        assert res["items_reconciled"] == {"success": 3, "write_failure": 2, "scan_failure": 1}[cross_outcome]
        assert res["trigger"] == "test_runner"
        assert "next_scheduled_run" in res
        assert mgr.state_file.exists()

        status = mgr.get_status()
        assert status["last_run_status"] == expected_status
        assert status["is_running"] is False
        mark_watched.assert_awaited_once_with("1")
        assert res["tasks"]["server_reconciliation"]["items_skipped"] == 0
        if cross_outcome == "scan_failure":
            simkl_write.assert_not_awaited()
            trakt_write.assert_not_awaited()
            assert res["tasks"]["cross_tracker_sync"]["status"] == "error"
        else:
            simkl_write.assert_awaited_once()
            trakt_write.assert_awaited_once()
            assert trakt_write.await_args.args[0]["movies"][0]["ids"] == simkl_only["ids"]
            assert res["tasks"]["cross_tracker_sync"]["items_failed"] == int(cross_outcome == "write_failure")
            assert mgr.get_public_status()["tasks"]["cross_tracker_sync"]["status"] == expected_status


@pytest.mark.asyncio
async def test_cloud_sync_mutex_lock_protection(runtime):
    """Verify concurrency mutex lock returns HTTP 409 Conflict when a sync is active."""

    client = make_async_test_client(runtime.app)

    # Acquire the mutex manually to simulate an active sync
    await runtime.cloud_sync_mgr.sync_mutex.acquire()
    try:
        assert runtime.cloud_sync_mgr.sync_mutex.locked() is True

        # 1. Trigger background sync returns 409
        res_bg = await client.post("/api/sync/background/run")
        assert res_bg.status_code == 409

        # 2. Trigger reconciliation returns 409
        res_recon = await client.post("/api/sync/reconcile", json={"direction": "all"})
        assert res_recon.status_code == 409

        # 3. Trigger cross-sync returns 409
        res_cross = await client.post("/api/cross-sync/execute", json={"direction": "all"})
        assert res_cross.status_code == 409

        # 4. Direct run_sync_cycle returns conflict
        direct_res = await runtime.cloud_sync_mgr.run_sync_cycle()
        assert direct_res["status"] == "conflict"
    finally:
        runtime.cloud_sync_mgr.sync_mutex.release()


@pytest.mark.asyncio
async def test_background_sync_endpoints(runtime):
    """Verify /api/sync/background/status and /api/sync/background/run endpoints."""

    client = make_async_test_client(runtime.app)

    # Demo status
    res_demo = await client.get("/api/sync/background/status?demo=true")
    assert res_demo.status_code == 200
    demo_data = res_demo.json()
    assert demo_data["last_run_status"] == "success"
    assert "tasks" in demo_data

    # Demo run
    res_run_demo = await client.post("/api/sync/background/run?demo=true")
    assert res_run_demo.status_code == 200
    assert res_run_demo.json()["status"] == "success"

    # Real status
    res_real = await client.get("/api/sync/background/status")
    assert res_real.status_code == 200
    assert "is_running" in res_real.json()


@pytest.mark.asyncio
async def test_background_sync_limits_public_details_and_redacts_saved_diagnostics(runtime, monkeypatch):
    secret = "fixture-cloud-admin"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    monkeypatch.setattr(runtime.Config, "AUTO_ADD_FROM_WATCHLIST", True)
    monkeypatch.setattr(runtime.settings_mgr, "is_tracker_enabled", lambda _: False)
    manager = runtime.cloud_sync_mgr
    raw_error = (
        "GET http://media.example.test:44000/library?token=fixture-query "
        f"failed with Bearer private+/= {secret}"
    )
    error = "GET http://media.example.test:44000/library?token=●●●●●●●● failed with Bearer ●●●●●●●● ●●●●●●●●"
    letterboxd = MagicMock()
    letterboxd.generate_csv.side_effect = RuntimeError(raw_error)
    reverse = MagicMock()
    reverse.plex.is_configured.return_value = False
    arr = MagicMock()
    arr.sonarr.is_configured = True
    arr.sync_watchlist = AsyncMock(return_value={
        "items": [{"title": "Private watchlist title", "reason": raw_error, "api_key": "fixture-key"}],
    })
    await manager.run_sync_cycle(
        letterboxd_client=letterboxd, reverse_sync_mgr=reverse, cross_tracker_sync=MagicMock(), arr_bridge=arr,
    )
    state = json.loads(manager.state_file.read_text(encoding="utf-8"))
    assert state["tasks"]["letterboxd_export"]["error"] == error
    arr_item = state["tasks"]["arr_watchlist"]["result"]["items"][0]
    assert arr_item == {"title": "Private watchlist title", "reason": error, "api_key": "[REDACTED]"}

    # Simulate a state file from before error redaction and public field filtering.
    state["tasks"]["letterboxd_export"]["error"] = raw_error
    state["errors"] = [raw_error]
    state["unchecked_legacy_field"] = "private account data"
    manager.state_file.write_text(json.dumps(state), encoding="utf-8")
    manager._last_state = manager._load_state()

    async with make_async_test_client(runtime.app) as client:
        public = await client.get("/api/sync/background/status")
        admin = await client.get("/api/sync/background/status", headers={"x-webhook-secret": secret})
        monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "")
        legacy_open = await client.get("/api/sync/background/status")

    assert public.status_code == admin.status_code == legacy_open.status_code == 200
    assert "no-store" in admin.headers["cache-control"]
    assert legacy_open.json() == public.json()
    summary = public.json()
    assert summary["last_run_status"] == "partial_error" and summary["error_count"] == 1
    assert summary["tasks"]["letterboxd_export"] == {"status": "error"}
    assert summary["tasks"]["arr_watchlist"] == {"status": "success"}
    assert summary["next_scheduled_run"] == state["next_scheduled_run"]
    assert "errors" not in summary and "unchecked_legacy_field" not in summary
    assert "media.example.test" not in public.text and "Private watchlist title" not in public.text
    assert admin.json()["errors"] == [error]
    assert admin.json()["tasks"]["arr_watchlist"]["result"]["items"] == [arr_item]


@pytest.mark.asyncio
async def test_scheduled_cloud_sync_holds_saved_incognito_history(runtime, monkeypatch):
    incognito = runtime.incognito_mgr
    now = incognito._clock()
    incognito.activate_pause("global")
    incognito.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "source-server", "source-account", "private-session"),
        owner_id=None,
        started_at=now + 10,
        ended_at=now + 20,
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    incognito.resume_pause("global")

    item = {
        "id": "plex:movie:42",
        "server": "plex",
        "type": "movie",
        "title": "Private Catalog Film",
        "ids": {"tmdb": 42},
        "action_recommended": "mark_plex_watched",
        "rating_key": "42",
    }
    reverse = runtime.reverse_sync_mgr
    monkeypatch.setattr(reverse.plex, "is_configured", lambda: True)
    monkeypatch.setattr(reverse, "scan_discrepancies", AsyncMock(return_value=[item]))
    mark_watched = AsyncMock(return_value=True)
    monkeypatch.setattr(reverse.plex, "mark_as_watched", mark_watched)
    arr = MagicMock()
    arr.sonarr.is_configured = False
    arr.radarr.is_configured = False

    with patch.object(
        runtime.settings_mgr,
        "get_reconciliation_settings",
        return_value={"server_type": "plex", "direction_default": "all"},
    ):
        result = await runtime.cloud_sync_mgr.run_sync_cycle(
            trigger="scheduled",
            letterboxd_client=runtime.letterboxd,
            reverse_sync_mgr=reverse,
            cross_tracker_sync=runtime.cross_tracker_sync,
            arr_bridge=arr,
        )

    assert result["last_run_status"] in {"success", "partial_error"}
    assert result["tasks"]["server_reconciliation"]["items_reconciled"] == 0
    assert result["tasks"]["server_reconciliation"]["items_skipped"] == 1
    mark_watched.assert_not_awaited()

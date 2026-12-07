"""Focused tests migrated from the former test_scrobbler monolith."""

import json
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.plex_parser import ParsedMedia
from app.services.incognito_manager import PlaybackSessionIdentity
from app.services.queue_manager import process_queue
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


@pytest.mark.asyncio
async def test_api_search_and_manual_scrobble(offline_anime_resolution, offline_tracker_profile, runtime):
    client = make_async_test_client(runtime.app)

    with patch.object(runtime.Config, "WEBHOOK_SECRET", "test_secret"):
        # 1. Unauthenticated search -> 401
        res_denied = await client.get("/api/search?query=Inception")
        assert res_denied.status_code == 401

        # 2. Authenticated search -> 200
        client.cookies.set("admin_token", "test_secret")
        with patch.object(runtime.trakt, "search_media", new_callable=AsyncMock) as mock_search:
            mock_search.return_value = [{"type": "movie", "movie": {"title": "Inception", "year": 2010}}]
            res_ok = await client.get("/api/search?query=Inception")
            assert res_ok.status_code == 200
            assert len(res_ok.json()["results"]) == 1

        # 3. Unauthenticated manual scrobble -> 401
        client.cookies.clear()
        res_scrobble_denied = await client.post(
            "/api/scrobble/manual", json={"media_type": "movie", "title": "Inception"}
        )
        assert res_scrobble_denied.status_code == 401

        # 4. Authenticated manual scrobble movie -> 200
        client.cookies.set("admin_token", "test_secret")
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "sync_history", new_callable=AsyncMock) as mock_sync,
        ):
            mock_sync.return_value = {"added": {"movies": 1}}

            payload = {
                "media_type": "movie",
                "title": "Interstellar",
                "year": 2014,
                "ids": {"imdb": "tt0816692"},
            }
            res_scrobble_ok = await client.post("/api/scrobble/manual", json=payload)
            assert res_scrobble_ok.status_code == 200
            assert mock_sync.called
            sync_payload = mock_sync.call_args[0][0]
            assert "movies" in sync_payload
            assert sync_payload["movies"][0]["title"] == "Interstellar"

        # 5. Authenticated manual scrobble episode -> 200
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "sync_history", new_callable=AsyncMock) as mock_sync,
        ):
            mock_sync.return_value = {"added": {"episodes": 1}}

            ep_payload = {
                "media_type": "episode",
                "title": "Succession",
                "year": 2018,
                "season": 4,
                "episode": 3,
                "ids": {"tmdb": 76331},
            }
            res_ep_ok = await client.post("/api/scrobble/manual", json=ep_payload)
            assert res_ep_ok.status_code == 200
            assert mock_sync.called
            sync_ep_payload = mock_sync.call_args[0][0]
            assert "shows" in sync_ep_payload
            assert sync_ep_payload["shows"][0]["title"] == "Succession"
            assert sync_ep_payload["shows"][0]["seasons"][0]["episodes"][0]["number"] == 3

        client.cookies.clear()


@pytest.mark.asyncio
async def test_explicit_history_removal_does_not_require_viewing_evidence(
    runtime, monkeypatch, offline_anime_resolution, offline_tracker_profile
):
    guard = Mock(return_value=False)
    monkeypatch.setattr(runtime.multi_tracker.eligibility, "_viewing_guard", guard)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    remove_history = AsyncMock(return_value={"deleted": {"movies": 1}})
    monkeypatch.setattr(runtime.trakt, "remove_history", remove_history)

    async with make_async_test_client(runtime.app) as client:
        response = await client.post(
            "/api/history/remove",
            json={"media_type": "movie", "title": "Example Film", "ids": {"tmdb": 42}, "trackers": ["trakt"]},
        )

    assert response.status_code == 200
    remove_history.assert_awaited_once()
    assert remove_history.await_args.args[0]["movies"][0]["ids"] == {"tmdb": 42}
    guard.assert_not_called()


@pytest.mark.asyncio
async def test_manual_history_creation_is_held_during_incognito_but_removal_stays_allowed(
    runtime, monkeypatch, offline_anime_resolution, offline_tracker_profile
):
    runtime.incognito_mgr.activate_pause("global")
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    sync_history = AsyncMock(return_value={"added": {"movies": 1}})
    remove_history = AsyncMock(return_value={"deleted": {"movies": 1}})
    monkeypatch.setattr(runtime.trakt, "sync_history", sync_history)
    monkeypatch.setattr(runtime.trakt, "remove_history", remove_history)

    async with make_async_test_client(runtime.app) as client:
        watched = await client.post(
            "/api/scrobble/manual",
            json={"media_type": "movie", "title": "Private manual watch", "ids": {"tmdb": 42}},
        )
        removed = await client.post(
            "/api/history/remove",
            json={"media_type": "movie", "title": "Existing watch", "ids": {"tmdb": 42}, "trackers": ["trakt"]},
        )

    assert watched.status_code == 200
    assert watched.json()["status"] == "skipped"
    assert removed.status_code == 200
    sync_history.assert_not_awaited()
    remove_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_manual_viewing_and_queued_history_cannot_backfill_private_media_after_resume(
    runtime, monkeypatch, offline_anime_resolution, offline_tracker_profile
):
    privacy = runtime.incognito_mgr
    privacy.activate_pause("global")
    private = privacy.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "fixture-server", "fixture-user", "fixture-session"),
        owner_id=None,
        started_at=privacy._clock(),
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    assert private.decision == "private"
    assert privacy.resume_pause("global")
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    history = AsyncMock(return_value={"added": {"movies": 1}})
    start = AsyncMock(return_value={"action": "start"})
    monkeypatch.setattr(runtime.trakt, "sync_history", history)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", start)
    media = {"media_type": "movie", "title": "Fixture movie", "ids": {"tmdb": 42}}
    async with make_async_test_client(runtime.app) as client:
        for action in ("start", "watched"):
            response = await client.post(
                "/api/scrobble/manual", json={**media, "action": action, "trackers": ["trakt"]}
            )
            assert response.json()["status"] == "skipped"
    history.assert_not_awaited()
    start.assert_not_awaited()
    assert not runtime.recent_events
    assert runtime.playback_mgr.get_active_count() == 0

    saved = ParsedMedia(event="manual.scrobble", username="admin", **media)
    queued = {}
    for identifier in (42, 43):
        payload = {"movies": [{"ids": {"tmdb": identifier}}]}
        queued[identifier] = runtime.queue_mgr.enqueue(
            "sync_history", payload, eligibility_media=saved, source_service="dashboard"
        )
    result = await process_queue(runtime.trakt, runtime.queue_mgr, eligibility_policy=runtime.multi_tracker.eligibility)
    assert result == {"processed": 1, "succeeded": 1, "failed": 0}
    history.assert_awaited_once_with({"movies": [{"ids": {"tmdb": 43}}]})
    item = runtime.queue_mgr.get_item(queued[42])
    assert item["status"] == "pending" and item["retry_count"] == 0


@pytest.mark.parametrize("delivery", ["success", "rate_limited", "error"])
@pytest.mark.asyncio
async def test_manual_incognito_override_requires_one_confirmed_admin_history_action(
    runtime, monkeypatch, offline_anime_resolution, offline_tracker_profile, delivery
):
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-incognito-override-secret")
    auth = runtime.dashboard_auth_mgr
    auth.create_account("override-admin", "synthetic-password", role="admin")
    session = auth.authenticate("override-admin", "synthetic-password")
    assert session is not None
    privacy = runtime.incognito_mgr
    privacy.activate_pause("global")
    privacy.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "fixture-server", "fixture-user", "fixture-session"),
        owner_id=None,
        started_at=privacy._clock(),
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    notifications = AsyncMock()
    failure_alerts = AsyncMock()
    monkeypatch.setattr(runtime.notifier, "dispatch", notifications)
    monkeypatch.setattr(runtime.notifier, "send_failure_alert", failure_alerts)

    async def send_history(_payload):
        audit = json.loads(auth.audit_file.read_text(encoding="utf-8"))
        entries = [entry for entry in audit if entry["action"] == "incognito_manual_history_override"]
        assert len(entries) == 1
        assert entries[0]["actor"] == "override-admin"
        assert entries[0]["subject"] == "single-tracker-manual-history"
        assert set(entries[0]) == {"timestamp", "actor", "action", "subject"}
        if delivery == "rate_limited":
            return {"error": "Rate limited", "status": 429}
        if delivery == "error":
            raise RuntimeError("Synthetic delivery failure")
        return {"added": {"movies": 1}}

    history = AsyncMock(side_effect=send_history)
    monkeypatch.setattr(runtime.trakt, "sync_history", history)
    diary = AsyncMock()
    monkeypatch.setattr(runtime.multi_tracker.letterboxd_client, "log_movie_entry", diary)
    payload = {
        "media_type": "movie",
        "title": "Private manual watch",
        "ids": {"tmdb": 42},
        "trackers": ["trakt"],
    }
    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("dashboard_session", session.session_token)
        client.cookies.set("csrf_token", session.csrf_token)
        headers = {"x-csrf-token": session.csrf_token}
        path = "/api/scrobble/manual"
        override = {**payload, "incognito_override_confirmed": True}
        assert (await client.post(path, json=override)).status_code == 401
        active_pause = await client.post(path, json=override, headers=headers)
        assert active_pause.status_code == 200
        assert active_pause.json()["status"] == "skipped"
        assert active_pause.json()["override_available"] is False

        assert privacy.resume_pause("global")
        held = await client.post(path, json=payload, headers=headers)
        assert held.status_code == 200
        assert held.json()["status"] == "skipped"
        assert held.json()["override_available"] is True
        list_only = await client.post(path, json={**payload, "trackers": ["tmdb"]}, headers=headers)
        assert list_only.json()["override_available"] is False
        export_only = await client.post(path, json={**payload, "trackers": ["letterboxd"]}, headers=headers)
        assert export_only.json()["status"] == "skipped"
        assert export_only.json()["override_available"] is False
        diary.assert_not_awaited()
        history.assert_not_awaited()

        confirmed = await client.post(path, json=override, headers=headers)
        assert confirmed.json()["result"]["synced_trackers"] == (["trakt"] if delivery == "success" else [])
        held_again = await client.post(path, json=payload, headers=headers)
        assert held_again.json()["status"] == "skipped"

    assert confirmed.status_code == 200
    history.assert_awaited_once()
    notifications.assert_not_awaited()
    failure_alerts.assert_not_awaited()
    if delivery == "rate_limited":
        pending = runtime.queue_mgr.get_pending()
        assert len(pending) == 1
        result = await process_queue(
            runtime.trakt, runtime.queue_mgr, eligibility_policy=runtime.multi_tracker.eligibility
        )
        assert result["processed"] == 0
        assert runtime.queue_mgr.get_item(pending[0]["id"])["retry_count"] == 0
        history.assert_awaited_once()


@pytest.mark.parametrize(
    "fields",
    [
        {"trackers": ["trakt", "simkl"]},
        {"cowatch": True},
        {"action": "start"},
        {"trackers": ["tmdb"]},
        {"trackers": ["letterboxd"]},
        {"trackers": ["anilist"], "media_type": "episode"},
    ],
)
@pytest.mark.asyncio
async def test_manual_incognito_override_rejects_out_of_scope_actions(runtime, fields):
    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("admin_token", "incognito-override-secret")
        with patch.object(runtime.Config, "WEBHOOK_SECRET", "incognito-override-secret"):
            response = await client.post(
                "/api/scrobble/manual",
                json={
                    "media_type": "movie",
                    "title": "A title",
                    "trackers": ["trakt"],
                    "incognito_override_confirmed": True,
                    **fields,
                },
            )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_manual_watched_skips_stats_and_notifications_when_all_trackers_skipped(runtime, monkeypatch):
    from app.services.incognito_manager import PlaybackSessionIdentity

    runtime.settings_mgr.set_tracker_enabled("anilist", True)
    monkeypatch.setattr(runtime.anilist, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.anilist, "is_authenticated", lambda: True)
    update_progress = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime.anilist, "update_progress", update_progress)
    monkeypatch.setattr(
        runtime.anime_resolver,
        "resolve",
        AsyncMock(return_value={"is_anime": True, "anilist_id": 11, "episode_number": 3, "episodes": 12}),
    )
    notify = AsyncMock()
    monkeypatch.setattr(runtime.notifier, "dispatch", notify)

    pause = runtime.incognito_mgr.activate_pause("global")
    runtime.incognito_mgr.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "srv", "acct", "private-ep2"),
        owner_id=None,
        started_at=pause.started_at + 1,
        ended_at=pause.started_at + 2,
        media_type="episode",
        canonical_ids={"anilist": 11},
        season_number=1,
        episode_number=2,
    )
    assert runtime.incognito_mgr.resume_pause("global")

    before_total = runtime.scrobble_stats["total"]
    async with make_async_test_client(runtime.app) as client:
        response = await client.post(
            "/api/scrobble/manual",
            json={
                "action": "watched",
                "media_type": "episode",
                "title": "Episode 3",
                "show_title": "Example Anime",
                "season": 1,
                "episode": 3,
                "ids": {"anilist": 11},
                "trackers": ["anilist"],
            },
        )

    assert response.status_code == 200
    assert response.json()["status"] == "skipped"
    assert runtime.scrobble_stats["total"] == before_total
    update_progress.assert_not_awaited()
    notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_api_history_remove_endpoint(runtime):
    """Verify POST /api/history/remove unscrobbles items across trackers."""
    client = make_async_test_client(runtime.app)
    orig_secret = runtime.Config.WEBHOOK_SECRET
    try:
        runtime.Config.WEBHOOK_SECRET = "admintoken"

        # Unauthorized
        res_unauth = await client.post(
            "/api/history/remove", json={"media_type": "movie", "title": "Dune", "year": 2021}
        )
        assert res_unauth.status_code == 401

        # Authorized call with mock
        with patch.object(runtime.multi_tracker, "dispatch_unscrobble", new_callable=AsyncMock) as mock_unscrobble:
            mock_unscrobble.return_value = {"trakt": {"status": "removed"}, "simkl": {"status": "removed"}}

            res_ok = await client.post(
                "/api/history/remove?token=admintoken",
                json={
                    "media_type": "movie",
                    "title": "Dune",
                    "year": 2021,
                    "trackers": ["trakt", "simkl"],
                    "cowatch": True,
                },
            )
            assert res_ok.status_code == 200
            assert res_ok.json()["status"] == "success"
            assert "result" in res_ok.json()
            mock_unscrobble.assert_awaited_once()
    finally:
        runtime.Config.WEBHOOK_SECRET = orig_secret


@pytest.mark.asyncio
async def test_standalone_scrobble_rest_bridge(runtime):
    """Verify Standalone Player Direct Webhook / REST Bridge (POST /api/scrobble)."""
    client = make_async_test_client(runtime.app)

    # 1. Info endpoint (GET /api/scrobble)
    res_info = await client.get("/api/scrobble")
    assert res_info.status_code == 200
    assert res_info.json()["service"] == "Omniscrobble Standalone Player REST Bridge"
    assert "payload_schema" in res_info.json()

    # 2. POST /api/scrobble with webhook secret protection
    with patch.object(runtime.Config, "WEBHOOK_SECRET", "super_secret_token"):
        # Without token -> 401
        res_unauth = await client.post(
            "/api/scrobble",
            json={"title": "Spirited Away", "media_type": "movie", "action": "play"},
        )
        assert res_unauth.status_code == 401

        # With query parameter token -> authenticated
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "scrobble_start", new_callable=AsyncMock) as mock_start,
        ):
            mock_start.return_value = {"action": "start"}

            res_play = await client.post(
                "/api/scrobble?token=super_secret_token",
                json={
                    "title": "Spirited Away",
                    "year": 2001,
                    "progress": 5.0,
                    "media_type": "movie",
                    "action": "play",
                    "player": "Infuse",
                    "ids": {"imdb": "tt0245429", "tmdb": "129"},
                },
            )
            assert res_play.status_code == 200
            assert res_play.json()["action"] == "scrobble_start"
            mock_start.assert_awaited_once()

        # With header x-webhook-secret and scrobble completion action
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "scrobble_stop", new_callable=AsyncMock) as mock_stop,
            patch.object(runtime.trakt, "sync_history", new_callable=AsyncMock) as mock_hist,
        ):
            mock_stop.return_value = {"action": "stop"}
            mock_hist.return_value = {"added": {"movies": 1}}

            res_scrobble = await client.post(
                "/api/scrobble",
                headers={"x-webhook-secret": "super_secret_token"},
                json={
                    "title": "Spirited Away",
                    "year": 2001,
                    "progress": 100.0,
                    "media_type": "movie",
                    "action": "scrobble",
                    "player": "Kodi",
                    "ids": {"imdb": "tt0245429"},
                },
            )
            assert res_scrobble.status_code == 200
            assert res_scrobble.json()["action"] == "mark_watched"
            mock_stop.assert_awaited_once()
            mock_hist.assert_awaited_once()
            # Verify explicit watched_at in history payload
            hist_call_arg = mock_hist.call_args[0][0]
            assert "movies" in hist_call_arg
            assert "watched_at" in hist_call_arg["movies"][0]

        # Episode scrobble with show and season/episode numbers
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "scrobble_stop", new_callable=AsyncMock) as mock_stop,
            patch.object(runtime.trakt, "sync_history", new_callable=AsyncMock) as mock_hist,
        ):
            mock_stop.return_value = {"action": "stop"}
            mock_hist.return_value = {"added": {"episodes": 1}}

            res_ep = await client.post(
                "/api/scrobble?token=super_secret_token",
                json={
                    "title": "Severance",
                    "season": 1,
                    "episode": 9,
                    "episode_title": "The We We Are",
                    "progress": 98.0,
                    "media_type": "episode",
                    "action": "scrobble",
                    "player": "Stremio",
                    "ids": {"tmdb": "97951"},
                },
            )
            assert res_ep.status_code == 200
            assert res_ep.json()["action"] == "mark_watched"
            mock_stop.assert_awaited_once()
            mock_hist.assert_awaited_once()

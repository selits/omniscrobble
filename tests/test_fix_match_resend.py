"""Integration tests for FEAT-4: 1-Click Fix Match / Re-send on Activity Rows."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.plex_parser import ParsedMedia
from tests.helpers import _ensure_servers_enabled_for_tests, make_async_test_client  # noqa: F401

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


def test_trakt_history_payload_uses_show_ids_when_episode_ids_scope_is_show() -> None:
    """Episode payload with show-level canonical IDs emits shows[].ids instead of episodes[].ids."""
    media = ParsedMedia(
        event="manual.scrobble",
        username="viewer",
        media_type="episode",
        title="Nevermind",
        show_title="Friday Night Lights",
        show_year=2006,
        season=1,
        episode=11,
        show_ids={"imdb": "tt0758745", "tvdb": 79480},
        ids_scope="show",
    )
    payload = media.to_trakt_history_payload(watched_at="2026-12-20T18:17:17Z")
    assert payload == {
        "shows": [
            {
                "title": "Friday Night Lights",
                "year": 2006,
                "ids": {"imdb": "tt0758745", "tvdb": 79480},
                "seasons": [
                    {
                        "number": 1,
                        "episodes": [{"number": 11, "watched_at": "2026-12-20T18:17:17Z"}],
                    }
                ],
            }
        ]
    }


@pytest.mark.asyncio
async def test_fix_match_resend_preserves_watched_at_and_updates_source_event(
    runtime, monkeypatch, offline_anime_resolution
) -> None:
    """Fix Match re-sends canonical show_ids/show_year/watched_at and updates the originating event in place."""
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fix-match-secret")
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    headers = {"x-webhook-secret": "fix-match-secret"}

    original_media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Nevermind",
        show_title="Friday Night Lights",
        year=2007,
        season=1,
        episode=11,
        progress=100.0,
        ids={"imdb": "tt0937345"},
        ids_scope="episode",
    )
    event_id = runtime.log_event(
        original_media,
        "mark_watched",
        {
            "status": "partial",
            "synced_trackers": ["trakt"],
            "errors": {"simkl": "The provider did not match this item in its catalog."},
        },
    )
    original_entry = next(ev for ev in runtime.recent_events if ev["event_id"] == event_id)
    original_entry["timestamp"] = "2026-12-20 18:17:17"
    original_entry["tracker_delivery"] = {"trakt": "success", "simkl": "failed"}
    original_entry["delivery_status"] = "partial"
    original_entry["result_status"] = "error"
    runtime.save_recent_events()
    initial_count = len(runtime.recent_events)

    mock_simkl_sync = AsyncMock(return_value={"status": "success", "item_confirmed": True})
    with patch.object(runtime.simkl, "sync_history", mock_simkl_sync):
        async with make_async_test_client(runtime.app) as client:
            resp = await client.post(
                "/api/scrobble/manual",
                headers=headers,
                json={
                    "action": "watched",
                    "media_type": "episode",
                    "title": "Nevermind",
                    "show_title": "Friday Night Lights",
                    "show_year": 2006,
                    "season": 1,
                    "episode": 11,
                    "show_ids": {"imdb": "tt0758745", "tvdb": 79480},
                    "watched_at": "2026-12-20 18:17:17",
                    "source_event_id": event_id,
                    "trackers": ["simkl"],
                },
            )

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["source_event_id"] == event_id
    assert body["source_event_updated"] is True
    assert len(runtime.recent_events) == initial_count

    mock_simkl_sync.assert_awaited_once()
    sent_media = mock_simkl_sync.call_args.args[0]
    sent_watched_at = mock_simkl_sync.call_args.kwargs["watched_at"]
    assert sent_watched_at == "2026-12-20T18:17:17+00:00"
    assert sent_media.show_year == 2006
    assert sent_media.show_ids == {"imdb": "tt0758745", "tvdb": 79480}
    assert sent_media.ids_scope == "show"

    updated = next(ev for ev in runtime.recent_events if ev["event_id"] == event_id)
    assert updated["tracker_delivery"]["trakt"] == "success"
    assert updated["tracker_delivery"]["simkl"] == "success"
    assert updated["delivery_status"] == "success"
    assert updated["result_status"] == "ok"


@pytest.mark.asyncio
async def test_fix_match_rejects_invalid_watched_at_and_requires_admin(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fix-match-secret")
    async with make_async_test_client(runtime.app) as client:
        unauth = await client.post(
            "/api/scrobble/manual",
            json={"action": "watched", "media_type": "movie", "title": "Arrival", "source_event_id": "evt-1"},
        )
        assert unauth.status_code == 401

        bad_ts = await client.post(
            "/api/scrobble/manual",
            headers={"x-webhook-secret": "fix-match-secret"},
            json={
                "action": "watched",
                "media_type": "movie",
                "title": "Arrival",
                "watched_at": "not-a-timestamp",
                "trackers": ["trakt"],
            },
        )
        assert bad_ts.status_code == 400
        assert "watched_at" in bad_ts.json()["detail"]


@pytest.mark.asyncio
async def test_fix_match_respects_incognito_pause_and_demo_isolation(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fix-match-secret")
    headers = {"x-webhook-secret": "fix-match-secret"}

    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Arrival",
        year=2016,
        progress=100.0,
        ids={"imdb": "tt2543164"},
    )
    event_id = runtime.log_event(media, "mark_watched", {"status": "error", "errors": {"simkl": "not_found"}})
    entry = next(ev for ev in runtime.recent_events if ev["event_id"] == event_id)
    entry["tracker_delivery"] = {"simkl": "failed"}
    entry["delivery_status"] = "failed"
    entry["result_status"] = "error"
    runtime.save_recent_events()

    async with make_async_test_client(runtime.app) as client:
        # Demo mode never mutates live events
        demo_resp = await client.post(
            "/api/scrobble/manual?demo=true",
            json={
                "action": "watched",
                "media_type": "movie",
                "title": "Arrival",
                "source_event_id": event_id,
                "trackers": ["simkl"],
            },
        )
        assert demo_resp.status_code == 200
        assert demo_resp.json()["source_event_updated"] is True
        assert next(ev for ev in runtime.recent_events if ev["event_id"] == event_id)["delivery_status"] == "failed"

        # Active Incognito pause blocks Fix Match re-send without mutating source event
        runtime.incognito_mgr.activate_pause("global", duration_seconds=3600)
        skipped_resp = await client.post(
            "/api/scrobble/manual",
            headers=headers,
            json={
                "action": "watched",
                "media_type": "movie",
                "title": "Arrival",
                "year": 2016,
                "ids": {"imdb": "tt2543164"},
                "source_event_id": event_id,
                "trackers": ["simkl"],
            },
        )
        assert skipped_resp.status_code == 200
        assert skipped_resp.json()["status"] == "skipped"
        assert next(ev for ev in runtime.recent_events if ev["event_id"] == event_id)["delivery_status"] == "failed"

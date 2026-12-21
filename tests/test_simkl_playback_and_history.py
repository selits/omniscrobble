"""Simkl playback ID scoping, id_err session caching, and HTTP 201 history verification (N27-N30)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.plex_parser import ParsedMedia, parse_plex_webhook
from app.services.failure_alerts import classify_failure_alert, format_failure_alert_message


@pytest.mark.asyncio
async def test_n27_plex_episode_guid_does_not_leak_episode_ids_into_simkl_show_ids(runtime):
    """N27: Modern Plex episode Guid stays episode-scoped and never populates Simkl show.ids."""
    webhook_payload = {
        "event": "media.play",
        "Account": {"title": "viewer"},
        "Player": {"title": "Apple TV", "uuid": "player-1"},
        "Metadata": {
            "type": "episode",
            "title": "Fast Greens Do Not Hold",
            "grandparentTitle": "Stick (2025)",
            "grandparentYear": 2025,
            "parentIndex": 1,
            "index": 4,
            "duration": 2400000,
            "viewOffset": 96000,
            "Guid": [
                {"id": "imdb://tt9990004"},
                {"id": "tmdb://9990004"},
                {"id": "tvdb://9990004"},
            ],
        },
    }
    parsed = parse_plex_webhook(webhook_payload)
    assert parsed is not None
    assert parsed.ids_scope == "episode"

    simkl_payload = runtime.simkl.build_media_payload(parsed, progress=4.0)
    assert simkl_payload["show"]["title"] == "Stick"
    assert simkl_payload["show"]["year"] == 2025
    assert "ids" not in simkl_payload["show"]
    assert simkl_payload["episode"]["season"] == 1
    assert simkl_payload["episode"]["number"] == 4


@pytest.mark.asyncio
async def test_n27_n29_simkl_playback_id_err_sequence_is_bounded_and_history_remains_independent(runtime, monkeypatch):
    """N27 & N29: 404 id_err across start/pause (4%, 31.1%) is session-bounded while history 201 succeeds."""
    now = [1_700_000_000.0]
    monkeypatch.setattr(runtime.simkl, "_clock", lambda: now[0])
    monkeypatch.setattr(runtime.simkl, "access_token", "fixture-simkl-token")
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)

    requests: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests.append((request.url.path, body))
        if request.url.path in {"/scrobble/start", "/scrobble/pause"}:
            return httpx.Response(404, json={"error": "id_err"})
        if request.url.path == "/sync/history":
            return httpx.Response(201, json={"added": {"episodes": 1}})
        return httpx.Response(404)

    media = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="episode",
        title="Fast Greens Do Not Hold",
        show_title="Stick",
        show_year=2025,
        season=1,
        episode=4,
        progress=4.0,
        rating_key="ep-4",
    )
    media._plex_viewing_generation = "gen-ep-4"

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(runtime.simkl, "get_client", lambda: http)
        res_start = await runtime.simkl.scrobble_start(media, progress=4.0)
        assert res_start["code"] == 404 and res_start["reason"] == "id_err"

        # Subsequent pause at 4% and 31.1% in the same session skips repeated 404 id_err calls
        res_pause_1 = await runtime.simkl.scrobble_pause(media, progress=4.0)
        res_pause_2 = await runtime.simkl.scrobble_pause(media, progress=31.1)
        assert res_pause_1["status"] == "skipped"
        assert res_pause_2["status"] == "skipped"

        # History submission stays completely independent and confirms item-level addition
        res_history = await runtime.simkl.sync_history(media, watched_at="2026-12-17T01:42:54Z")
        assert res_history["status"] == "success"
        assert res_history["item_confirmed"] is True

        # A new session/generation is NOT blocked by the previous session's cache
        media._plex_viewing_generation = "gen-ep-4-new"
        res_new_session = await runtime.simkl.scrobble_start(media, progress=0.0)
        assert res_new_session["code"] == 404

    assert [path for path, _ in requests] == ["/scrobble/start", "/sync/history", "/scrobble/start"]
    observations = runtime.simkl.get_delivery_observations()
    assert observations[0]["operation"] == "scrobble_start"
    assert observations[0]["reason"] == "id_err"
    assert observations[1]["operation"] == "history_add"
    assert observations[1]["item_confirmed"] is True


@pytest.mark.asyncio
async def test_n28_simkl_history_201_with_not_found_does_not_claim_watched_success(runtime, monkeypatch):
    """N28: HTTP 201 with not_found and zero added items is rejected as unmatched (item_confirmed=False)."""
    monkeypatch.setattr(runtime.simkl, "access_token", "fixture-simkl-token")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201,
            json={
                "added": {"movies": 0, "shows": 0, "episodes": 0},
                "not_found": {"shows": [{"title": "Stick", "seasons": [{"number": 1, "episodes": [{"number": 4}]}]}]},
            },
        )

    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Fast Greens Do Not Hold",
        show_title="Stick",
        season=1,
        episode=4,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(runtime.simkl, "get_client", lambda: http)
        res = await runtime.simkl.sync_history(media, watched_at="2026-12-17T01:42:54Z")

    assert res["status"] == "error"
    assert res["code"] == 422
    assert res["reason"] == "not_found"
    assert res["item_confirmed"] is False
    obs = runtime.simkl.get_delivery_observations()[-1]
    assert obs["state"] == "rejected"
    assert obs["reason"] == "not_found"
    assert obs["item_confirmed"] is False


@pytest.mark.asyncio
async def test_n30_simkl_terminal_history_failure_after_playback_rejection_alerts_accurately(runtime, monkeypatch):
    """N30: Real-time playback rejection stays quiet by default; genuine terminal history failure alerts accurately."""
    sent_alerts: list[tuple[str, str]] = []

    async def capture_send(destinations, severity, title, message, client=None):
        sent_alerts.append((title, message))
        return {ch: True for ch in destinations}

    monkeypatch.setattr(runtime.notifier, "_get_discord_url", lambda: "https://discord.example.invalid/hooks/test")
    monkeypatch.setattr(runtime.notifier, "_deliver_operational_notification_per_channel", capture_send)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)

    media = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="episode",
        title="Fast Greens Do Not Hold",
        show_title="Stick",
        season=1,
        episode=4,
        progress=4.0,
    )
    # 1. Playback rejection (default realtime_playback="off") -> suppressed
    with patch.object(
        runtime.simkl,
        "scrobble_start",
        AsyncMock(return_value={"status": "error", "code": 404, "reason": "id_err"}),
    ):
        res_play = await runtime.execute_simkl_scrobble(media, "playback_started", "media.play", event_id="ev-play-1")
        await runtime._drain_background_tasks() if hasattr(runtime, "_drain_background_tasks") else None
    assert res_play["status"] == "failed"

    # 2. Terminal history failure (watch_history="terminal_only") -> actionable alert fires
    media_complete = media.model_copy(update={"event": "media.scrobble", "progress": 96.0})
    with patch.object(
        runtime.simkl,
        "sync_history",
        AsyncMock(return_value={"status": "error", "code": 422, "reason": "not_found", "error": "Simkl did not match"}),
    ):
        res_hist = await runtime.execute_simkl_scrobble(
            media_complete, "mark_watched", "media.scrobble", event_id="ev-hist-1"
        )
    assert res_hist["status"] == "failed"
    ctx = classify_failure_alert(
        media_complete,
        "Simkl",
        "Simkl did not match",
        user="viewer",
        operation="watch_history",
        result={"status": "error", "code": 422, "reason": "not_found"},
        operation_id="ev-hist-1",
    )
    assert ctx.category == "watch_history"
    assert ctx.reason_code == "not_found"
    title, body = format_failure_alert_message(ctx)
    assert "Simkl watch-history sync failed" in title
    assert "did not match" in body
    assert "No retry was queued" in body


@pytest.mark.asyncio
async def test_simkl_episode_does_not_use_episode_air_year_as_show_year(runtime, monkeypatch):
    """Episode air year must not be sent as show.year when grandparentYear is absent."""
    monkeypatch.setattr(runtime.simkl, "access_token", "fixture-simkl-token")

    # 1. Episode with air year 2007 and no grandparentYear or parenthesized show year
    webhook_payload = {
        "event": "media.scrobble",
        "Account": {"title": "viewer"},
        "Metadata": {
            "type": "episode",
            "title": "Nevermind",
            "grandparentTitle": "Friday Night Lights",
            "year": 2007,
            "parentIndex": 1,
            "index": 11,
            "duration": 2580000,
            "viewOffset": 2500000,
            "Guid": [
                {"id": "imdb://tt0937345"},
                {"id": "tmdb://200001"},
                {"id": "tvdb://300001"},
            ],
        },
    }
    parsed = parse_plex_webhook(webhook_payload)
    assert parsed is not None
    assert parsed.year == 2007
    assert parsed.show_year is None
    assert parsed.ids_scope == "episode"

    scrobble_payload = runtime.simkl.build_media_payload(parsed, progress=96.9)
    assert scrobble_payload["show"]["title"] == "Friday Night Lights"
    assert "year" not in scrobble_payload["show"]
    assert "ids" not in scrobble_payload["show"]
    assert scrobble_payload["episode"]["season"] == 1
    assert scrobble_payload["episode"]["number"] == 11

    posted: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posted.append((request.url.path, json.loads(request.content.decode("utf-8"))))
        if request.url.path == "/sync/history":
            return httpx.Response(201, json={"added": {"episodes": 1}})
        return httpx.Response(201, json={"added": {"shows": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(runtime.simkl, "get_client", lambda: http)
        res = await runtime.simkl.sync_history(parsed, watched_at="2026-12-20T01:00:00Z")
        assert res["status"] == "success"

        # 2. Parenthesized show premiere year in grandparentTitle is still extracted
        titled_payload = {
            **webhook_payload,
            "Metadata": {**webhook_payload["Metadata"], "grandparentTitle": "Friday Night Lights (2006)"},
        }
        parsed_titled = parse_plex_webhook(titled_payload)
        assert parsed_titled is not None
        built_titled = runtime.simkl.build_media_payload(parsed_titled, progress=96.9)
        assert built_titled["show"]["title"] == "Friday Night Lights"
        assert built_titled["show"]["year"] == 2006

        # 3. Explicit grandparentYear is preserved
        explicit_payload = {
            **webhook_payload,
            "Metadata": {**webhook_payload["Metadata"], "grandparentYear": 2006},
        }
        parsed_explicit = parse_plex_webhook(explicit_payload)
        assert parsed_explicit is not None
        built_explicit = runtime.simkl.build_media_payload(parsed_explicit, progress=96.9)
        assert built_explicit["show"]["year"] == 2006

        # 4. Show-level sync_ratings with only media.year still includes year
        show_media = ParsedMedia(
            event="media.rate",
            username="viewer",
            media_type="show",
            title="Friday Night Lights",
            year=2006,
            rating=9,
            ids={"imdb": "tt0758745"},
        )
        res_rate = await runtime.simkl.sync_ratings(show_media, rating=9)
        assert res_rate["status"] == "success"

    assert posted[0][0] == "/sync/history"
    assert posted[0][1]["shows"][0]["title"] == "Friday Night Lights"
    assert "year" not in posted[0][1]["shows"][0]
    assert "ids" not in posted[0][1]["shows"][0]

    assert posted[1][0] == "/sync/ratings"
    assert posted[1][1]["shows"][0]["year"] == 2006
    assert posted[1][1]["shows"][0]["ids"] == {"imdb": "tt0758745"}

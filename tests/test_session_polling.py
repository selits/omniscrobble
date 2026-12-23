"""Unit and integration tests for opt-in Plex, Jellyfin, and Emby session polling."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.application import create_production_app
from app.clients.jellyfin_api_client import JellyfinApiClient
from app.clients.plex_api_client import PlexApiClient
from app.jellyfin_parser import parse_jellyfin_webhook
from app.main import APP_VERSION
from app.plex_parser import ParsedMedia
from app.services.session_polling import (
    SessionPollingWorker,
    parse_mediabrowser_polled_session,
    parse_plex_polled_session,
)
from tests.helpers import make_async_test_client
from tests.test_composition import owned_config


def _plex_episode_row(
    *,
    state: str = "playing",
    view_offset_ms: int = 120_000,
    duration_ms: int = 1_200_000,
    username: str = "alice",
    user_id: str = "1",
    player_id: str = "appletv-uuid",
    player_name: str = "Apple TV",
    rating_key: str = "5001",
    title: str = "Pilot",
    show_title: str = "Severance",
    season: int = 1,
    episode: int = 1,
    library: str = "TV Shows",
) -> dict[str, Any]:
    return {
        "type": "episode",
        "ratingKey": rating_key,
        "title": title,
        "grandparentTitle": show_title,
        "grandparentYear": 2022,
        "parentIndex": season,
        "index": episode,
        "duration": duration_ms,
        "viewOffset": view_offset_ms,
        "librarySectionTitle": library,
        "Guid": [{"id": "imdb://tt11280740"}, {"id": "tmdb://95396"}, {"id": "tvdb://371980"}],
        "User": {"id": user_id, "title": username},
        "Player": {
            "machineIdentifier": player_id,
            "title": player_name,
            "device": "Apple TV 4K",
            "state": state,
        },
        "Session": {"id": f"sess-{rating_key}"},
    }


def _mediabrowser_movie_row(
    *,
    paused: bool = False,
    position_ticks: int = 600_000_000,
    runtime_ticks: int = 6_000_000_000,
    username: str = "alice",
    user_id: str = "jf-user-1",
    device_id: str = "web-1",
    item_id: str = "movie-99",
    title: str = "Dune: Part Two",
    year: int = 2024,
) -> dict[str, Any]:
    return {
        "Id": "session-row-1",
        "UserId": user_id,
        "UserName": username,
        "DeviceId": device_id,
        "DeviceName": "Firefox",
        "Client": "Jellyfin Web",
        "PlaySessionId": "play-session-1",
        "PlayState": {
            "IsPaused": paused,
            "PositionTicks": position_ticks,
        },
        "NowPlayingItem": {
            "Id": item_id,
            "Type": "Movie",
            "Name": title,
            "ProductionYear": year,
            "RunTimeTicks": runtime_ticks,
            "ProviderIds": {"Imdb": "tt15239678", "Tmdb": "693134"},
        },
    }


class _FakePlexReader:
    def __init__(self, rows: list[dict[str, Any]] | None = None, *, error: Exception | None = None) -> None:
        self.rows = rows if rows is not None else []
        self.error = error
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    async def get_raw_playback_sessions(self) -> tuple[str, list[dict[str, Any]]]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return "plex-srv-1", list(self.rows)


class _FakeMediaBrowserReader:
    def __init__(self, rows: list[dict[str, Any]] | None = None, *, error: Exception | None = None) -> None:
        self.rows = rows if rows is not None else []
        self.error = error
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    async def get_active_sessions(self) -> tuple[str, list[dict[str, Any]]]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return "mb-srv-1", list(self.rows)


def _setup_runtime(tmp_path: Path, **config_overrides: Any):
    cfg = owned_config(tmp_path)
    cfg.ALLOW_OPEN_ADMIN = True
    cfg.TRAKT_ENABLED = True
    cfg.TRAKT_CLIENT_ID = "trakt-cid"
    cfg.TRAKT_CLIENT_SECRET = "trakt-secret"
    cfg.PLEX_URL = "http://plex.local:32400"
    cfg.PLEX_TOKEN = "plex-secret-token"
    cfg.JELLYFIN_URL = "http://jellyfin.local:8096"
    cfg.JELLYFIN_TOKEN = "jf-secret-token"
    for key, value in config_overrides.items():
        setattr(cfg, key, value)
    app = create_production_app(cfg, version=APP_VERSION)
    runtime = app.state.runtime
    runtime.settings_mgr.update_all_settings(
        {
            "servers": {"plex": False, "jellyfin": False, "emby": False},
            "trackers": {
                "trakt": True,
                "simkl": False,
                "anilist": False,
                "mal": False,
                "tmdb": False,
                "letterboxd": False,
            },
        }
    )
    return app, runtime


@pytest.mark.asyncio
async def test_session_polling_defaults_off_and_settings_validation(tmp_path: Path) -> None:
    cfg = owned_config(tmp_path)
    cfg.ALLOW_OPEN_ADMIN = False
    cfg.WEBHOOK_SECRET = "admin-secret"
    app = create_production_app(cfg, version=APP_VERSION)
    runtime = app.state.runtime
    try:
        defaults = runtime.settings_mgr.get_session_polling_settings()
        assert defaults == {
            "enabled": False,
            "interval_seconds": 20,
            "servers": {"plex": True, "jellyfin": True, "emby": True},
        }

        async with make_async_test_client(app) as client:
            public_resp = await client.get("/api/settings")
            assert public_resp.status_code == 200
            assert "session_polling" not in public_resp.json()["settings"]

            update_resp = await client.post(
                "/api/settings",
                headers={"x-webhook-secret": "admin-secret"},
                json={
                    "session_polling": {
                        "enabled": True,
                        "interval_seconds": 2,
                        "servers": {"plex": True, "jellyfin": False, "emby": True},
                    }
                },
            )
            assert update_resp.status_code == 200
            saved = update_resp.json()["settings"]["session_polling"]
            assert saved == {
                "enabled": True,
                "interval_seconds": 5,
                "servers": {"plex": True, "jellyfin": False, "emby": True},
            }

            max_resp = await client.post(
                "/api/settings",
                headers={"x-webhook-secret": "admin-secret"},
                json={"session_polling": {"interval_seconds": 999}},
            )
            assert max_resp.status_code == 200
            assert max_resp.json()["settings"]["session_polling"]["interval_seconds"] == 300

            bad_resp = await client.post(
                "/api/settings",
                headers={"x-webhook-secret": "admin-secret"},
                json={"session_polling": {"enabled": "yes"}},
            )
            assert bad_resp.status_code == 422
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_session_polling_idle_when_disabled(tmp_path: Path) -> None:
    _, runtime = _setup_runtime(tmp_path)
    try:
        plex_reader = _FakePlexReader([_plex_episode_row()])
        jf_reader = _FakeMediaBrowserReader([_mediabrowser_movie_row()])
        emby_reader = _FakeMediaBrowserReader([])
        dispatched: list[tuple[str, str]] = []

        async def fake_process(media: ParsedMedia, endpoint: str) -> dict[str, Any]:
            dispatched.append((media.event, endpoint))
            return {"status": "ok"}

        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=fake_process,
            clients_getter=lambda: {"plex": plex_reader, "jellyfin": jf_reader, "emby": emby_reader},
        )
        result = await worker.poll_once()
        assert result == {"enabled": False, "polled": [], "errors": {}}
        assert plex_reader.calls == 0
        assert jf_reader.calls == 0
        assert emby_reader.calls == 0
        assert dispatched == []
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_client_raw_session_readers() -> None:
    requests_seen: list[str] = []

    def plex_handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request.url.path)
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-id-1"}})
        if request.url.path == "/status/sessions":
            return httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": [_plex_episode_row()]}})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(plex_handler)) as http_client:
        plex = PlexApiClient(base_url="http://plex.local:32400", token="tok", client=http_client)
        server_id, raw_rows = await plex.get_raw_playback_sessions()
        assert server_id == "plex-id-1"
        assert len(raw_rows) == 1
        server_id2, observations = await plex.get_playback_sessions()
        assert server_id2 == "plex-id-1"
        assert len(observations) == 1
        # /identity was cached after the first read
        assert requests_seen == ["/identity", "/status/sessions", "/status/sessions"]

    mb_requests: list[str] = []

    def mb_handler(request: httpx.Request) -> httpx.Response:
        mb_requests.append(request.url.path)
        if request.url.path == "/System/Info":
            return httpx.Response(200, json={"Id": "jf-id-1"})
        if request.url.path == "/Sessions":
            return httpx.Response(200, json=[_mediabrowser_movie_row(), {"Id": "idle-client"}])
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(mb_handler)) as http_client:
        jf = JellyfinApiClient(base_url="http://jellyfin.local:8096", token="tok", client=http_client)
        srv_id, rows = await jf.get_active_sessions()
        assert srv_id == "jf-id-1"
        assert len(rows) == 2
        srv_id2, rows2 = await jf.get_active_sessions()
        assert srv_id2 == "jf-id-1"
        assert len(rows2) == 2
        assert mb_requests == ["/System/Info", "/Sessions", "/Sessions"]
        assert parse_mediabrowser_polled_session(rows[1], "jellyfin", srv_id) is None
        parsed = parse_mediabrowser_polled_session(rows[0], "jellyfin", srv_id)
        assert parsed is not None
        assert parsed.media.title == "Dune: Part Two"
        assert parsed.media.progress == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_plex_polling_full_lifecycle_without_webhooks(tmp_path: Path) -> None:
    _, runtime = _setup_runtime(tmp_path)
    trakt_calls: list[tuple[str, float]] = []
    try:
        runtime.settings_mgr.update_session_polling_settings({"enabled": True, "interval_seconds": 10})
        runtime.trakt.save_tokens(
            {"access_token": "tok", "refresh_token": "ref", "created_at": int(time.time()), "expires_in": 7776000}
        )

        async def fake_start(payload: dict[str, Any]) -> dict[str, Any]:
            trakt_calls.append(("start", float(payload.get("progress", 0.0))))
            return {"status": "ok", "action": "start"}

        async def fake_pause(payload: dict[str, Any]) -> dict[str, Any]:
            trakt_calls.append(("pause", float(payload.get("progress", 0.0))))
            return {"status": "ok", "action": "pause"}

        async def fake_stop(payload: dict[str, Any]) -> dict[str, Any]:
            trakt_calls.append(("stop", float(payload.get("progress", 0.0))))
            return {"status": "ok", "action": "stop"}

        runtime.trakt.scrobble_start = fake_start  # type: ignore[method-assign]
        runtime.trakt.scrobble_pause = fake_pause  # type: ignore[method-assign]
        runtime.trakt.scrobble_stop = fake_stop  # type: ignore[method-assign]

        plex_reader = _FakePlexReader(
            [_plex_episode_row(state="playing", view_offset_ms=120_000, duration_ms=1_200_000)]
        )
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=runtime.process_media_event,
            clients_getter=lambda: {"plex": plex_reader},
        )

        # 1. Session appears playing at 10%
        await worker.poll_once()
        active = runtime.playback_mgr.get_active_sessions(is_admin=True)
        assert len(active) == 1
        assert active[0]["state"] == "playing"
        assert active[0]["progress"] == 10.0
        assert trakt_calls == [("start", 10.0)]

        # 2. Progress updates smoothly at 40% without re-emitting start
        plex_reader.rows = [_plex_episode_row(state="playing", view_offset_ms=480_000, duration_ms=1_200_000)]
        await worker.poll_once()
        active = runtime.playback_mgr.get_active_sessions(is_admin=True)
        assert active[0]["progress"] == 40.0
        assert trakt_calls == [("start", 10.0)]

        # 3. Paused -> resumed
        plex_reader.rows = [_plex_episode_row(state="paused", view_offset_ms=480_000, duration_ms=1_200_000)]
        await worker.poll_once()
        assert trakt_calls[-1] == ("pause", 40.0)
        assert runtime.playback_mgr.get_active_sessions(is_admin=True)[0]["state"] == "paused"

        plex_reader.rows = [_plex_episode_row(state="playing", view_offset_ms=540_000, duration_ms=1_200_000)]
        await worker.poll_once()
        assert trakt_calls[-1] == ("start", 45.0)

        # 4. Crosses 80% threshold while playing -> synthesizes scrobble exactly once
        plex_reader.rows = [_plex_episode_row(state="playing", view_offset_ms=1_020_000, duration_ms=1_200_000)]
        await worker.poll_once()
        assert trakt_calls[-1] == ("stop", 85.0)
        assert len([c for c in trakt_calls if c[0] == "stop"]) == 1

        # 5. Session disappears -> emits stop cleanly WITHOUT double-scrobbling Trakt
        plex_reader.rows = []
        await worker.poll_once()
        assert runtime.playback_mgr.get_active_sessions(is_admin=True) == []
        assert len([c for c in trakt_calls if c[0] == "stop"]) == 1
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_mediabrowser_polling_and_stopped_below_threshold_preserves_progress(tmp_path: Path) -> None:
    _, runtime = _setup_runtime(tmp_path)
    trakt_calls: list[tuple[str, float]] = []
    try:
        runtime.settings_mgr.update_session_polling_settings(
            {"enabled": True, "servers": {"plex": False, "jellyfin": True, "emby": False}}
        )
        runtime.playback_mgr._clock = lambda: 1_700_000_000.0
        runtime.trakt.save_tokens(
            {"access_token": "tok", "refresh_token": "ref", "created_at": int(time.time()), "expires_in": 7776000}
        )

        async def fake_start(payload: dict[str, Any]) -> dict[str, Any]:
            trakt_calls.append(("start", float(payload.get("progress", 0.0))))
            return {"status": "ok", "action": "start"}

        async def fake_pause(payload: dict[str, Any]) -> dict[str, Any]:
            trakt_calls.append(("pause", float(payload.get("progress", 0.0))))
            return {"status": "ok", "action": "pause"}

        async def fake_stop(payload: dict[str, Any]) -> dict[str, Any]:
            trakt_calls.append(("stop", float(payload.get("progress", 0.0))))
            return {"status": "ok", "action": "stop"}

        runtime.trakt.scrobble_start = fake_start  # type: ignore[method-assign]
        runtime.trakt.scrobble_pause = fake_pause  # type: ignore[method-assign]
        runtime.trakt.scrobble_stop = fake_stop  # type: ignore[method-assign]
        jf_reader = _FakeMediaBrowserReader(
            [_mediabrowser_movie_row(position_ticks=2_700_000_000, runtime_ticks=6_000_000_000)]
        )  # 45%
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=runtime.process_media_event,
            clients_getter=lambda: {"jellyfin": jf_reader},
        )
        await worker.poll_once()
        assert trakt_calls == [("start", 45.0)]

        # Session stops before movie 90% threshold: stop progress stays 45%, NOT 100%
        jf_reader.rows = []
        await worker.poll_once()
        assert trakt_calls == [("start", 45.0), ("stop", 45.0)]
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_hybrid_webhook_and_polling_deduplication_and_dropped_stop(tmp_path: Path) -> None:
    _, runtime = _setup_runtime(tmp_path)
    runtime.playback_mgr._clock = lambda: 1_700_000_000.0
    dispatched: list[tuple[str, str]] = []
    try:
        runtime.settings_mgr.update_session_polling_settings(
            {"enabled": True, "servers": {"plex": True, "jellyfin": False, "emby": False}}
        )

        async def spy_process(media: ParsedMedia, endpoint: str) -> dict[str, Any]:
            dispatched.append((media.event, endpoint))
            if media.event in {"media.play", "media.resume"}:
                runtime.playback_mgr.update_playback(media, state="playing")
            elif media.event == "media.pause":
                runtime.playback_mgr.update_playback(media, state="paused")
            elif media.event == "media.scrobble":
                runtime.playback_mgr.mark_scrobbled(media)
            elif media.event == "media.stop":
                runtime.playback_mgr.stop_playback(media)
            return {"status": "ok"}

        row_10 = _plex_episode_row(state="playing", view_offset_ms=120_000, duration_ms=1_200_000)
        webhook_play = parse_plex_polled_session(row_10, "plex-srv-1")
        assert webhook_play is not None
        await spy_process(webhook_play.media, "webhook")
        assert dispatched == [("media.play", "webhook")]

        plex_reader = _FakePlexReader(
            [_plex_episode_row(state="playing", view_offset_ms=360_000, duration_ms=1_200_000)]
        )
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=spy_process,
            clients_getter=lambda: {"plex": plex_reader},
        )

        # Poller adopts webhook-started session silently & refreshes progress to 30%
        await worker.poll_once()
        assert dispatched == [("media.play", "webhook")]
        assert runtime.playback_mgr.get_active_sessions(is_admin=True)[0]["progress"] == 30.0

        # Webhook already scrobbled & stopped before next poll -> poller emits NO duplicate stop
        await spy_process(
            webhook_play.media.model_copy(update={"event": "media.scrobble", "progress": 90.0}), "webhook"
        )
        await spy_process(webhook_play.media.model_copy(update={"event": "media.stop", "progress": 95.0}), "webhook")
        plex_reader.rows = []
        await worker.poll_once()
        assert dispatched == [
            ("media.play", "webhook"),
            ("media.scrobble", "webhook"),
            ("media.stop", "webhook"),
        ]

        # Now test dropped stop recovery: webhook starts episode 2, webhook stop is dropped, poller recovers stop
        ep2_row = _plex_episode_row(rating_key="5002", episode=2, state="playing", view_offset_ms=300_000)
        ep2_session = parse_plex_polled_session(ep2_row, "plex-srv-1")
        assert ep2_session is not None
        await spy_process(ep2_session.media, "webhook")
        plex_reader.rows = [ep2_row]
        await worker.poll_once()
        plex_reader.rows = []
        await worker.poll_once()
        assert dispatched[-1] == ("media.stop", "poll_plex")
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_rapid_episode_switch_and_transient_error_resilience(tmp_path: Path) -> None:
    _, runtime = _setup_runtime(tmp_path)
    events: list[tuple[str, str | None]] = []
    try:
        runtime.settings_mgr.update_session_polling_settings(
            {"enabled": True, "servers": {"plex": True, "jellyfin": False, "emby": False}}
        )

        async def spy_process(media: ParsedMedia, endpoint: str) -> dict[str, Any]:
            events.append((media.event, media.rating_key))
            if media.event == "media.play":
                runtime.playback_mgr.update_playback(media, state="playing")
            elif media.event == "media.stop":
                runtime.playback_mgr.stop_playback(media)
            return {"status": "ok"}

        ep1 = _plex_episode_row(rating_key="5001", episode=1, view_offset_ms=600_000)
        ep2 = _plex_episode_row(rating_key="5002", episode=2, view_offset_ms=10_000)
        plex_reader = _FakePlexReader([ep1])
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=spy_process,
            clients_getter=lambda: {"plex": plex_reader},
        )
        await worker.poll_once()
        assert events == [("media.play", "5001")]

        # Transient error must NOT clear state or emit false media.stop
        plex_reader.error = httpx.ReadTimeout("timed out")
        res = await worker.poll_once()
        assert "plex" in res["errors"]
        assert events == [("media.play", "5001")]
        assert len(worker.tracked_sessions["plex"]) == 1

        # Recovery + immediate item switch -> stops 5001 first, then starts 5002
        plex_reader.error = None
        plex_reader.rows = [ep2]
        await worker.poll_once()
        assert events == [("media.play", "5001"), ("media.stop", "5001"), ("media.play", "5002")]
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_polling_respects_allowed_users_filters_incognito_and_cowatch(tmp_path: Path) -> None:
    _, runtime = _setup_runtime(
        tmp_path,
        PLEX_ALLOWED_USERS=["alice"],
        EXCLUDED_LIBRARIES=["Kids"],
        CO_WATCH_USER="bob",
        CO_WATCH_SHOWS=["Severance"],
    )
    trakt_users: list[tuple[str | None, str, float]] = []
    try:
        runtime.settings_mgr.update_session_polling_settings(
            {"enabled": True, "servers": {"plex": True, "jellyfin": False, "emby": False}}
        )
        runtime.trakt.save_tokens(
            {"access_token": "alice-tok", "refresh_token": "r", "created_at": int(time.time()), "expires_in": 7776000}
        )
        bob_client = runtime.user_mgr.get_tracker_client("bob", "trakt")
        bob_client.save_tokens(
            {"access_token": "bob-tok", "refresh_token": "r", "created_at": int(time.time()), "expires_in": 7776000}
        )

        def _wire_user_stub(client_obj: Any, who: str) -> None:
            async def _start(payload: dict[str, Any]) -> dict[str, Any]:
                trakt_users.append((who, "start", float(payload.get("progress", 0.0))))
                return {"status": "ok"}

            async def _pause(payload: dict[str, Any]) -> dict[str, Any]:
                trakt_users.append((who, "pause", float(payload.get("progress", 0.0))))
                return {"status": "ok"}

            async def _stop(payload: dict[str, Any]) -> dict[str, Any]:
                trakt_users.append((who, "stop", float(payload.get("progress", 0.0))))
                return {"status": "ok"}

            async def _sync_history(payload: dict[str, Any]) -> dict[str, Any]:
                trakt_users.append((who, "sync_history", 100.0))
                return {"added": {"episodes": 1, "movies": 0}, "not_found": {"episodes": [], "movies": []}}

            client_obj.scrobble_start = _start
            client_obj.scrobble_pause = _pause
            client_obj.scrobble_stop = _stop
            client_obj.sync_history = _sync_history

        _wire_user_stub(runtime.trakt, "alice")
        _wire_user_stub(bob_client, "bob")

        # Unauthorized user & excluded library are blocked; Co-Watch show routes to alice + bob
        plex_reader = _FakePlexReader(
            [
                _plex_episode_row(username="stranger", rating_key="1", player_id="p1"),
                _plex_episode_row(username="alice", library="Kids", rating_key="2", player_id="p2"),
                _plex_episode_row(
                    username="alice",
                    show_title="Severance",
                    rating_key="3",
                    player_id="p3",
                    view_offset_ms=1_020_000,
                    duration_ms=1_200_000,
                ),
            ]
        )
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=runtime.process_media_event,
            clients_getter=lambda: {"plex": plex_reader},
        )
        await worker.poll_once()
        while runtime.pending_tasks:
            await asyncio.gather(*list(runtime.pending_tasks), return_exceptions=True)
        assert ("alice", "start", 10.0) not in trakt_users
        assert ("alice", "start", 85.0) in trakt_users
        assert ("alice", "stop", 85.0) in trakt_users
        assert ("bob", "sync_history", 100.0) in trakt_users
        assert len(runtime.playback_mgr.get_active_sessions(is_admin=True)) == 1

        # Enable global Incognito pause -> new polled session for alice is isolated completely
        trakt_users.clear()
        runtime.incognito_mgr.activate_pause("global", duration_seconds=900)
        plex_reader.rows = [
            _plex_episode_row(
                username="alice",
                show_title="Andor",
                rating_key="4",
                player_id="p4",
                view_offset_ms=200_000,
                duration_ms=1_200_000,
            )
        ]
        await worker.poll_once()
        assert trakt_users == []
        plex_reader.rows = []
        await worker.poll_once()
        assert trakt_users == []
        assert all(ev.get("title") != "Andor" for ev in runtime.recent_events)
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_polling_allowed_libraries_and_watched_only_mode(tmp_path: Path) -> None:
    _, runtime = _setup_runtime(
        tmp_path,
        ALLOWED_LIBRARIES=["TV Shows"],
        SCROBBLE_MODE="watched_only",
    )
    history_calls: list[str] = []
    try:
        runtime.settings_mgr.update_session_polling_settings(
            {"enabled": True, "servers": {"plex": True, "jellyfin": False, "emby": False}}
        )
        runtime.trakt.save_tokens(
            {"access_token": "tok", "refresh_token": "r", "created_at": int(time.time()), "expires_in": 7776000}
        )

        async def fake_scrobble_stop(payload: dict[str, Any]) -> dict[str, Any]:
            history_calls.append(str(payload.get("progress", "")))
            return {"status": "ok", "action": "stop"}

        runtime.trakt.scrobble_stop = fake_scrobble_stop  # type: ignore[method-assign]

        # "Home Videos" is outside ALLOWED_LIBRARIES; "TV Shows" starts below threshold then crosses 80%
        plex_reader = _FakePlexReader(
            [
                _plex_episode_row(library="Home Videos", rating_key="10", player_id="p1", view_offset_ms=1_020_000),
                _plex_episode_row(library="TV Shows", rating_key="11", player_id="p2", view_offset_ms=240_000),
            ]
        )
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=runtime.process_media_event,
            clients_getter=lambda: {"plex": plex_reader},
        )

        await worker.poll_once()
        assert history_calls == []
        assert len(worker.tracked_sessions["plex"]) == 1

        plex_reader.rows = [
            _plex_episode_row(library="TV Shows", rating_key="11", player_id="p2", view_offset_ms=1_020_000),
        ]
        await worker.poll_once()
        assert history_calls == ["85.0"]

        # Subsequent polls at >= threshold must not double-scrobble in watched_only mode
        await worker.poll_once()
        assert history_calls == ["85.0"]
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_jellyfin_hybrid_webhook_and_polling_without_playsessionid(tmp_path: Path) -> None:
    _, runtime = _setup_runtime(tmp_path)
    dispatched: list[tuple[str, str]] = []
    try:
        runtime.settings_mgr.update_session_polling_settings(
            {"enabled": True, "servers": {"plex": False, "jellyfin": True, "emby": False}}
        )
        runtime.playback_mgr._clock = lambda: 1_700_000_000.0

        async def spy_process(media: ParsedMedia, endpoint: str) -> dict[str, Any]:
            dispatched.append((media.event, endpoint))
            if media.event in {"media.play", "media.resume"}:
                runtime.playback_mgr.update_playback(media, state="playing")
            elif media.event == "media.stop":
                runtime.playback_mgr.stop_playback(media)
            return {"status": "ok"}

        webhook_media = parse_jellyfin_webhook(
            {
                "NotificationType": "PlaybackStart",
                "ServerId": "mb-srv-1",
                "UserId": "jf-user-1",
                "NotificationUsername": "alice",
                "DeviceId": "web-1",
                "DeviceName": "Firefox",
                "ClientName": "Jellyfin Web",
                "ItemType": "Movie",
                "ItemId": "movie-99",
                "Name": "Dune: Part Two",
                "Year": 2024,
                "RunTimeTicks": 6_000_000_000,
                "PlaybackPositionTicks": 600_000_000,
                "Provider_imdb": "tt15239678",
                "Provider_tmdb": "693134",
            }
        )
        assert webhook_media is not None
        await spy_process(webhook_media, "webhook_jellyfin")

        row_without_playsession = _mediabrowser_movie_row(
            position_ticks=1_800_000_000,
            runtime_ticks=6_000_000_000,
        )
        row_without_playsession.pop("PlaySessionId", None)
        jf_reader = _FakeMediaBrowserReader([row_without_playsession])
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=spy_process,
            clients_getter=lambda: {"jellyfin": jf_reader},
        )

        await worker.poll_once()
        # Same PlaybackManager key (ignoring row['Id']) -> adopted silently with progress updated to 30%
        assert dispatched == [("media.play", "webhook_jellyfin")]
        active = runtime.playback_mgr.get_active_sessions(is_admin=True)
        assert len(active) == 1
        assert active[0]["progress"] == 30.0
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_missing_and_overshoot_offsets_preserve_live_progress_and_dispatch_isolation(tmp_path: Path) -> None:
    _, runtime = _setup_runtime(tmp_path)
    try:
        runtime.settings_mgr.update_session_polling_settings(
            {"enabled": True, "servers": {"plex": True, "jellyfin": True, "emby": False}}
        )

        # Overshoot viewOffset > duration must clear invalid offset rather than store it
        overshoot = parse_plex_polled_session(
            _plex_episode_row(view_offset_ms=2_000_000, duration_ms=1_200_000),
            "plex-srv-1",
        )
        assert overshoot is not None
        assert overshoot.media.view_offset_ms is None
        assert overshoot.media.progress == 0.0

        async def noop_process(media: ParsedMedia, endpoint: str) -> dict[str, Any]:
            if media.event == "media.play":
                runtime.playback_mgr.update_playback(media, state="playing")
            return {"status": "ok"}

        # Establish valid 50% progress, then simulate missing/overshoot poll while buffering
        jf_reader = _FakeMediaBrowserReader(
            [_mediabrowser_movie_row(position_ticks=3_000_000_000, runtime_ticks=6_000_000_000)]
        )
        jf_only_worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=noop_process,
            clients_getter=lambda: {"jellyfin": jf_reader},
        )
        await jf_only_worker.poll_once()
        assert runtime.playback_mgr.get_active_sessions(is_admin=True)[0]["progress"] == 50.0

        jf_reader.rows = [_mediabrowser_movie_row(position_ticks=9_000_000_000, runtime_ticks=6_000_000_000)]
        await jf_only_worker.poll_once()
        assert runtime.playback_mgr.get_active_sessions(is_admin=True)[0]["progress"] == 50.0

        # Dispatch error on Plex must not abort Jellyfin polling in the same tick
        seen_endpoints: list[str] = []

        async def flaky_process(media: ParsedMedia, endpoint: str) -> dict[str, Any]:
            seen_endpoints.append(endpoint)
            if endpoint == "poll_plex":
                raise RuntimeError("boom during plex dispatch")
            return {"status": "ok"}

        plex_reader = _FakePlexReader([_plex_episode_row()])
        jf_reader2 = _FakeMediaBrowserReader([_mediabrowser_movie_row(item_id="movie-iso-2", title="Arrival")])
        isolated_worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=flaky_process,
            clients_getter=lambda: {"plex": plex_reader, "jellyfin": jf_reader2},
        )
        result = await isolated_worker.poll_once()
        assert "plex" in result["errors"]
        assert "jellyfin" not in result["errors"]
        assert seen_endpoints == ["poll_plex", "poll_jellyfin"]
    finally:
        await runtime.aclose()


def test_parse_mediabrowser_episode_does_not_copy_episode_year_to_show_year() -> None:
    base_row: dict[str, Any] = {
        "Id": "session-ep-1",
        "UserId": "user-1",
        "UserName": "viewer",
        "DeviceId": "device-1",
        "DeviceName": "Living Room TV",
        "Client": "Jellyfin TV",
        "PlaySessionId": "play-ep-1",
        "PlayState": {"IsPaused": False, "PositionTicks": 600_000_000},
        "NowPlayingItem": {
            "Id": "ep-11",
            "Type": "Episode",
            "Name": "Nevermind",
            "SeriesName": "Friday Night Lights",
            "ParentIndexNumber": 1,
            "IndexNumber": 11,
            "ProductionYear": 2007,
            "RunTimeTicks": 25_800_000_000,
        },
    }

    parsed_no_series_year = parse_mediabrowser_polled_session(base_row, "jellyfin", "jf-srv-1")
    assert parsed_no_series_year is not None
    assert parsed_no_series_year.media.year == 2007
    assert parsed_no_series_year.media.show_year is None

    row_with_series_year = {
        **base_row,
        "NowPlayingItem": {**base_row["NowPlayingItem"], "SeriesProductionYear": 2006},
    }
    parsed_with_series_year = parse_mediabrowser_polled_session(row_with_series_year, "jellyfin", "jf-srv-1")
    assert parsed_with_series_year is not None
    assert parsed_with_series_year.media.year == 2007
    assert parsed_with_series_year.media.show_year == 2006

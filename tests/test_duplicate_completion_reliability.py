"""Regression tests for duplicate completion and Co-Watch reliability."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from app.application import create_production_app
from app.main import APP_VERSION
from app.plex_parser import ParsedMedia
from app.services.session_polling import SessionPollingWorker, parse_mediabrowser_polled_session
from tests.test_composition import owned_config


class _DeterministicClock:
    def __init__(self, start: float = 1_797_989_523.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakePlexReader:
    def __init__(self, rows: list[dict[str, Any]] | None = None, *, server_id: str = "srv-uuid-1") -> None:
        self.rows = rows if rows is not None else []
        self.server_id = server_id
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    async def get_raw_playback_sessions(self) -> tuple[str, list[dict[str, Any]]]:
        self.calls += 1
        return self.server_id, list(self.rows)


def _plex_episode_row(
    *,
    state: str = "playing",
    view_offset_ms: int = 18_000,
    duration_ms: int = 2_000_000,
    username: str = "alice",
    user_id: str = "1",
    player_id: str = "appletv-uuid",
    player_name: str = "Apple TV",
    rating_key: str = "9001",
    title: str = "Wealthy Boys",
    show_title: str = "Deli Boys",
    season: int = 2,
    episode: int = 1,
    library: str = "TV Shows",
) -> dict[str, Any]:
    return {
        "type": "episode",
        "ratingKey": rating_key,
        "title": title,
        "grandparentTitle": show_title,
        "grandparentYear": 2025,
        "parentIndex": season,
        "index": episode,
        "duration": duration_ms,
        "viewOffset": view_offset_ms,
        "librarySectionTitle": library,
        "Guid": [{"id": "imdb://tt9000001"}, {"id": "tmdb://900001"}, {"id": "tvdb://9000001"}],
        "User": {"id": user_id, "title": username},
        "Player": {
            "machineIdentifier": player_id,
            "title": player_name,
            "device": "Apple TV 4K",
            "state": state,
        },
        "Session": {"id": f"sess-{rating_key}"},
    }


def _native_plex_media(
    *,
    event: str = "media.play",
    progress: float = 0.9,
    view_offset_ms: int | None = 18_000,
    duration_ms: int = 2_000_000,
    username: str = "alice",
    account_id: str = "12345678",
    server_uuid: str = "SRV-UUID-1",
    player_uuid: str = "APPLETV-UUID",
    player_name: str = "Apple TV",
    rating_key: str = "9001",
    title: str = "Wealthy Boys",
    show_title: str = "Deli Boys",
    season: int = 2,
    episode: int = 1,
    library: str = "TV Shows",
    live_webhook: bool = True,
    imdb_id: str = "tt9000001",
    tmdb_id: str = "900001",
    tvdb_id: str = "9000001",
) -> ParsedMedia:
    media = ParsedMedia(
        event=event,
        username=username,
        media_type="episode",
        title=title,
        show_title=show_title,
        show_year=2025,
        season=season,
        episode=episode,
        progress=progress,
        duration_ms=duration_ms,
        view_offset_ms=view_offset_ms,
        player=player_name,
        device="Apple TV 4K",
        library_section_title=library,
        server_type="plex",
        rating_key=rating_key,
        ids={"imdb": imdb_id, "tmdb": tmdb_id, "tvdb": tvdb_id},
        ids_scope="episode",
        raw_payload={
            "Server": {"uuid": server_uuid},
            "Account": {"id": account_id, "title": username},
            "Player": {"uuid": player_uuid, "title": player_name},
        },
    )
    media._live_webhook = live_webhook
    return media


def _setup_full_runtime(
    tmp_path: Path,
    *,
    clock: _DeterministicClock,
    episode_threshold: int = 80,
    movie_threshold: int = 80,
    enable_simkl: bool = True,
    enable_cowatch: bool = True,
    enable_discord: bool = True,
    cowatch_shows: list[str] | None = None,
) -> tuple[Any, dict[str, list[Any]]]:
    cfg = owned_config(tmp_path)
    cfg.PLEX_URL = "http://plex.local:32400"
    cfg.PLEX_TOKEN = "plex-secret-token"
    cfg.SIMKL_CLIENT_ID = "simkl-client-id" if enable_simkl else ""
    cfg.CO_WATCH_USER = "partner_b" if enable_cowatch else ""
    cfg.CO_WATCH_SHOWS = cowatch_shows if cowatch_shows is not None else (["Deli Boys"] if enable_cowatch else [])
    cfg.DISCORD_WEBHOOK_URL = "https://discord.com/api/webhooks/123456/secret-token" if enable_discord else ""
    cfg.NOTIFY_ON_SCROBBLE = enable_discord
    cfg.SCROBBLE_MODE = "scrobble"
    cfg.EPISODE_SCROBBLE_THRESHOLD = episode_threshold
    cfg.MOVIE_SCROBBLE_THRESHOLD = movie_threshold

    app = create_production_app(cfg, version=APP_VERSION)
    runtime = app.state.runtime
    runtime.playback_mgr._clock = clock
    runtime.settings_mgr.update_all_settings(
        {
            "servers": {"plex": True, "jellyfin": False, "emby": False},
            "trackers": {
                "trakt": True,
                "simkl": enable_simkl,
                "anilist": False,
                "mal": False,
                "tmdb": False,
                "letterboxd": False,
            },
            "session_polling": {
                "enabled": True,
                "interval_seconds": 300,
                "servers": {"plex": True, "jellyfin": False, "emby": False},
            },
        }
    )
    runtime.settings_mgr.update_rules_settings(
        {
            "scrobble_threshold": episode_threshold,
            "movie_scrobble_threshold": movie_threshold,
        }
    )

    now_ts = int(time.time())
    runtime.trakt.save_tokens(
        {"access_token": "primary-tok", "refresh_token": "primary-ref", "created_at": now_ts, "expires_in": 7776000}
    )
    if enable_simkl:
        runtime.simkl.save_tokens({"access_token": "simkl-tok", "scope": "public", "token_type": "bearer"})
    if enable_cowatch:
        partner_client = runtime.user_mgr.get_client("partner_b")
        partner_client.save_tokens(
            {"access_token": "partner-tok", "refresh_token": "partner-ref", "created_at": now_ts, "expires_in": 7776000}
        )
        runtime.cowatch_mgr.add_show("Deli Boys")

    calls: dict[str, list[Any]] = {
        "primary_trakt_start": [],
        "primary_trakt_pause": [],
        "primary_trakt_stop": [],
        "primary_trakt_history": [],
        "partner_trakt_history": [],
        "partner_trakt_stop": [],
        "simkl_start": [],
        "simkl_pause": [],
        "simkl_stop": [],
        "simkl_history": [],
        "discord": [],
    }

    async def _primary_start(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        calls["primary_trakt_start"].append(payload)
        return {"status": "success", "code": 201}

    async def _primary_pause(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        calls["primary_trakt_pause"].append(payload)
        return {"status": "success", "code": 201}

    async def _primary_stop(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        calls["primary_trakt_stop"].append(payload)
        return {"status": "success", "code": 201}

    async def _primary_history(payload: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        calls["primary_trakt_history"].append(payload)
        return {"status": "success", "code": 201, "added": {"episodes": 1, "movies": 0}}

    runtime.trakt.scrobble_start = _primary_start
    runtime.trakt.scrobble_pause = _primary_pause
    runtime.trakt.scrobble_stop = _primary_stop
    runtime.trakt.sync_history = _primary_history

    if enable_cowatch:
        partner_client = runtime.user_mgr.get_client("partner_b")

        async def _partner_history(payload: dict[str, Any]) -> dict[str, Any]:
            calls["partner_trakt_history"].append(payload)
            return {"status": "success", "code": 201, "added": {"episodes": 1, "movies": 0}}

        async def _partner_stop(payload: dict[str, Any]) -> dict[str, Any]:
            calls["partner_trakt_stop"].append(payload)
            return {"status": "success", "code": 201}

        partner_client.sync_history = _partner_history
        partner_client.scrobble_stop = _partner_stop

    if enable_simkl:

        async def _simkl_start(media: ParsedMedia, progress: float = 0.0) -> dict[str, Any]:
            calls["simkl_start"].append({"media": media, "progress": progress})
            return {"status": "success", "code": 201}

        async def _simkl_pause(media: ParsedMedia, progress: float = 0.0) -> dict[str, Any]:
            calls["simkl_pause"].append({"media": media, "progress": progress})
            return {"status": "success", "code": 201}

        async def _simkl_stop(media: ParsedMedia, progress: float = 0.0, **kwargs: Any) -> dict[str, Any]:
            calls["simkl_stop"].append({"media": media, "progress": progress})
            return {"status": "success", "code": 201}

        async def _simkl_history(media: ParsedMedia, watched_at: str | None = None) -> dict[str, Any]:
            calls["simkl_history"].append({"media": media, "watched_at": watched_at})
            return {"status": "success", "code": 201, "added": {"shows": 1, "episodes": 1}}

        runtime.simkl.scrobble_start = _simkl_start
        runtime.simkl.scrobble_pause = _simkl_pause
        runtime.simkl.scrobble_stop = _simkl_stop
        runtime.simkl.sync_history = _simkl_history

    if enable_discord:

        async def _discord(
            media: ParsedMedia,
            action: str,
            client: Any = None,
            cowatch_partner: str | None = None,
            trackers: list[str] | None = None,
        ) -> bool:
            calls["discord"].append({"action": action, "progress": media.progress, "cowatch_partner": cowatch_partner})
            return True

        runtime.notifier.send_discord = _discord

    return runtime, calls


async def _drain_tasks(runtime: Any) -> None:
    for _ in range(5):
        pending = [t for t in list(runtime.pending_tasks) if not t.done()]
        if not pending:
            break
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_dc01_dc02_owner_alias_poll_then_native_scrobble(tmp_path: Path) -> None:
    """DC-01/DC-02: Poll at 83.2% then native webhook at 93.0% (~126s later) with owner account alias."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(tmp_path, clock=clock, episode_threshold=80)
    try:
        plex_reader = _FakePlexReader(
            [_plex_episode_row(state="playing", view_offset_ms=18_000, duration_ms=2_000_000, user_id="1")]
        )
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=runtime.process_media_event,
            clients_getter=lambda: {"plex": plex_reader},
        )

        # Native Plex webhook starts playback with Plex.tv numeric Account.id and uppercase UUIDs.
        play = _native_plex_media(event="media.play", progress=0.9, view_offset_ms=18_000, account_id="12345678")
        await runtime.process_media_event(play, "webhook")
        await _drain_tasks(runtime)
        assert len(runtime.playback_mgr.sessions) == 1
        assert len(calls["primary_trakt_start"]) == 1
        assert len(calls["simkl_start"]) == 1

        # Poll fires early with same owner alias -> no duplicate start.
        await worker.poll_once()
        await _drain_tasks(runtime)
        assert len(runtime.playback_mgr.sessions) == 1
        assert len(calls["primary_trakt_start"]) == 1
        assert len(calls["simkl_start"]) == 1

        # Poll fires at 83.2% with local owner User.id="1" and lowercase UUIDs.
        clock.advance(1200)
        plex_reader.rows = [
            _plex_episode_row(state="playing", view_offset_ms=1_664_000, duration_ms=2_000_000, user_id="1")
        ]
        await worker.poll_once()
        await _drain_tasks(runtime)
        assert len(runtime.playback_mgr.sessions) == 1

        # Native Plex media.scrobble arrives ~126s later at 93.0%.
        clock.advance(126)
        scrobble = _native_plex_media(
            event="media.scrobble",
            progress=93.0,
            view_offset_ms=1_860_000,
            account_id="12345678",
        )
        result = await runtime.process_media_event(scrobble, "webhook")
        await _drain_tasks(runtime)
        assert result["status"] == "ignored"
        assert result["suppression_reason"] == "same_viewing_completion_already_claimed"

        primary_completions = len(calls["primary_trakt_history"]) + len(calls["primary_trakt_stop"])
        partner_completions = len(calls["partner_trakt_history"]) + len(calls["partner_trakt_stop"])
        assert primary_completions == 1
        assert partner_completions == 1
        assert len(calls["simkl_history"]) == 1
        assert len(calls["discord"]) == 1

        diag = runtime.playback_mgr.completion_suppression_diagnostics()
        assert diag["total_suppressed"] == 1
        assert diag["counts"][0]["suppression_reason"] == "same_viewing_completion_already_claimed"
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_dc03_native_scrobble_then_poll_and_duplicate_native(tmp_path: Path) -> None:
    """DC-03: Native completion first, then duplicate native and poll observation -> one completion."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(tmp_path, clock=clock, episode_threshold=80)
    try:
        plex_reader = _FakePlexReader(
            [_plex_episode_row(state="playing", view_offset_ms=1_860_000, duration_ms=2_000_000, user_id="1")]
        )
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=runtime.process_media_event,
            clients_getter=lambda: {"plex": plex_reader},
        )

        play = _native_plex_media(event="media.play", progress=0.9, view_offset_ms=18_000, account_id="12345678")
        await runtime.process_media_event(play, "webhook")
        scrobble = _native_plex_media(
            event="media.scrobble", progress=93.0, view_offset_ms=1_860_000, account_id="12345678"
        )
        await runtime.process_media_event(scrobble, "webhook")
        await runtime.process_media_event(scrobble.model_copy(), "webhook")
        await worker.poll_once()
        await _drain_tasks(runtime)

        assert len(calls["primary_trakt_history"]) + len(calls["primary_trakt_stop"]) == 1
        assert len(calls["partner_trakt_history"]) + len(calls["partner_trakt_stop"]) == 1
        assert len(calls["simkl_history"]) == 1
        assert len(calls["discord"]) == 1
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_dc04_concurrent_poll_webhook_and_stop(tmp_path: Path) -> None:
    """DC-04: Concurrent poll, webhook scrobble, and stop while provider I/O is blocked."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(tmp_path, clock=clock, episode_threshold=80)
    try:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _blocking_history(payload: dict[str, Any]) -> dict[str, Any]:
            calls["primary_trakt_history"].append(payload)
            entered.set()
            await release.wait()
            return {"status": "success", "code": 201, "added": {"episodes": 1, "movies": 0}}

        runtime.trakt.scrobble_stop = _blocking_history

        play = _native_plex_media(event="media.play", progress=0.9, view_offset_ms=18_000, account_id="12345678")
        await runtime.process_media_event(play, "webhook")

        poll_scrobble = _native_plex_media(
            event="media.scrobble",
            progress=83.2,
            view_offset_ms=1_664_000,
            account_id="1",
            server_uuid="srv-uuid-1",
            player_uuid="appletv-uuid",
            live_webhook=False,
        )
        hook_scrobble = _native_plex_media(
            event="media.scrobble", progress=93.0, view_offset_ms=1_860_000, account_id="12345678"
        )
        stop_event = _native_plex_media(
            event="media.stop", progress=95.0, view_offset_ms=1_900_000, account_id="12345678"
        )

        t1 = asyncio.create_task(runtime.process_media_event(poll_scrobble, "poll_plex"))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            release.set()
            res1 = await t1
            pytest.fail(f"sync_history was never entered for t1: {res1!r}")
        t2 = asyncio.create_task(runtime.process_media_event(hook_scrobble, "webhook"))
        t3 = asyncio.create_task(runtime.process_media_event(stop_event, "webhook"))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(t1, t2, t3)
        await _drain_tasks(runtime)

        assert len(calls["primary_trakt_history"]) + len(calls["primary_trakt_stop"]) == 1
        assert len(calls["partner_trakt_history"]) + len(calls["partner_trakt_stop"]) == 1
        assert len(calls["simkl_history"]) == 1
        assert len(calls["discord"]) == 1
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_dc05_threshold_90_defers_83_then_completes_93(tmp_path: Path) -> None:
    """DC-05: At 90% threshold, 83.2% is deferred without poisoning _scrobbled_keys; 93% completes once."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(tmp_path, clock=clock, episode_threshold=90)
    try:
        plex_reader = _FakePlexReader(
            [_plex_episode_row(state="playing", view_offset_ms=18_000, duration_ms=2_000_000, user_id="1")]
        )
        worker = SessionPollingWorker(
            settings_mgr=runtime.settings_mgr,
            playback_mgr=runtime.playback_mgr,
            process_media_event=runtime.process_media_event,
            clients_getter=lambda: {"plex": plex_reader},
        )
        play = _native_plex_media(event="media.play", progress=0.9, view_offset_ms=18_000, account_id="12345678")
        await runtime.process_media_event(play, "webhook")

        # Manual scrobble below 90% defers and does NOT mark scrobbled.
        deferred = await runtime.process_media_event(
            _native_plex_media(
                event="media.scrobble",
                progress=83.2,
                view_offset_ms=1_664_000,
                account_id="1",
                server_uuid="srv-uuid-1",
                player_uuid="appletv-uuid",
                live_webhook=False,
            ),
            "poll_plex",
        )
        assert deferred["status"] == "deferred"
        assert not runtime.playback_mgr.has_completion_claim(play)

        # Next poll at 93.0% completes exactly once.
        plex_reader.rows = [
            _plex_episode_row(state="playing", view_offset_ms=1_860_000, duration_ms=2_000_000, user_id="1")
        ]
        await worker.poll_once()
        await _drain_tasks(runtime)
        assert len(calls["primary_trakt_history"]) + len(calls["primary_trakt_stop"]) == 1
        assert len(calls["discord"]) == 1
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_dc08_distinct_users_and_devices_remain_independent(tmp_path: Path) -> None:
    """DC-08: Distinct accounts/devices watching the same episode concurrently are independent."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(tmp_path, clock=clock, episode_threshold=80, enable_cowatch=False)
    try:
        alice_play = _native_plex_media(
            event="media.play", username="alice", account_id="1", player_uuid="dev-a", progress=1.0
        )
        bob_play = _native_plex_media(
            event="media.play", username="bob", account_id="2", player_uuid="dev-b", progress=1.0
        )
        await runtime.process_media_event(alice_play, "webhook")
        await runtime.process_media_event(bob_play, "webhook")
        assert len(runtime.playback_mgr.sessions) == 2

        await runtime.process_media_event(
            alice_play.model_copy(update={"event": "media.scrobble", "progress": 93.0, "view_offset_ms": 1_860_000}),
            "webhook",
        )
        await runtime.process_media_event(
            bob_play.model_copy(update={"event": "media.scrobble", "progress": 93.0, "view_offset_ms": 1_860_000}),
            "webhook",
        )
        await _drain_tasks(runtime)
        assert len(calls["primary_trakt_history"]) + len(calls["primary_trakt_stop"]) == 2
        assert len(calls["discord"]) == 2
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_dc09_next_episode_does_not_evict_prior_claim(tmp_path: Path) -> None:
    """DC-09: Starting S02E02 keeps S02E01's claim; late S02E01 terminal event is suppressed and S02E02 completes."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(tmp_path, clock=clock, episode_threshold=80)
    try:
        ep1 = _native_plex_media(
            event="media.play", rating_key="9001", title="Wealthy Boys", episode=1, progress=1.0, account_id="12345678"
        )
        await runtime.process_media_event(ep1, "webhook")
        await runtime.process_media_event(
            ep1.model_copy(update={"event": "media.scrobble", "progress": 93.0, "view_offset_ms": 1_860_000}),
            "webhook",
        )
        await runtime.process_media_event(
            ep1.model_copy(update={"event": "media.stop", "progress": 95.0, "view_offset_ms": 1_900_000}),
            "webhook",
        )

        # Start S02E02
        ep2 = _native_plex_media(
            event="media.play",
            rating_key="9002",
            title="Stealthy Boys",
            episode=2,
            progress=8.3,
            view_offset_ms=166_000,
            imdb_id="tt9000002",
            tmdb_id="900002",
            tvdb_id="9000002",
            account_id="12345678",
        )
        await runtime.process_media_event(ep2, "webhook")

        # Late S02E01 terminal event under polled owner alias must still be suppressed!
        late_ep1 = _native_plex_media(
            event="media.scrobble",
            rating_key="9001",
            title="Wealthy Boys",
            episode=1,
            progress=94.0,
            view_offset_ms=1_880_000,
            account_id="1",
            server_uuid="srv-uuid-1",
            player_uuid="appletv-uuid",
            live_webhook=False,
        )
        late_res = await runtime.process_media_event(late_ep1, "poll_plex")
        assert late_res["status"] == "ignored"

        # S02E02 completes normally.
        await runtime.process_media_event(
            ep2.model_copy(update={"event": "media.scrobble", "progress": 92.0, "view_offset_ms": 1_840_000}),
            "webhook",
        )
        await _drain_tasks(runtime)
        assert len(calls["primary_trakt_history"]) + len(calls["primary_trakt_stop"]) == 2
        assert len(calls["partner_trakt_history"]) + len(calls["partner_trakt_stop"]) == 2
        assert len(calls["simkl_history"]) == 2
        assert len(calls["discord"]) == 2
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_dc10_genuine_rewatch_records_second_completion(tmp_path: Path) -> None:
    """DC-10: After episode stops and a real new media.play starts, completion records again."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(tmp_path, clock=clock, episode_threshold=80, enable_cowatch=False)
    try:
        ep1 = _native_plex_media(event="media.play", progress=1.0, view_offset_ms=20_000, account_id="12345678")
        await runtime.process_media_event(ep1, "webhook")
        await runtime.process_media_event(
            ep1.model_copy(update={"event": "media.scrobble", "progress": 93.0, "view_offset_ms": 1_860_000}),
            "webhook",
        )
        await runtime.process_media_event(
            ep1.model_copy(update={"event": "media.stop", "progress": 95.0, "view_offset_ms": 1_900_000}),
            "webhook",
        )
        await _drain_tasks(runtime)

        # Later genuine rewatch.
        clock.advance(3600)
        await runtime.process_media_event(ep1.model_copy(), "webhook")
        await runtime.process_media_event(
            ep1.model_copy(update={"event": "media.scrobble", "progress": 92.0, "view_offset_ms": 1_840_000}),
            "webhook",
        )
        await _drain_tasks(runtime)
        assert len(calls["primary_trakt_history"]) + len(calls["primary_trakt_stop"]) == 2
        assert len(calls["discord"]) == 2
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_dc20_mediabrowser_compatible_slot_matching(tmp_path: Path) -> None:
    """DC-20: Jellyfin polled session matches webhook session when PlaySessionId matches or one is missing."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(
        tmp_path, clock=clock, episode_threshold=80, enable_cowatch=False, enable_simkl=False
    )
    try:
        row = {
            "Id": "s1",
            "UserId": "jf-user-1",
            "UserName": "alice",
            "DeviceId": "DEV-1",
            "DeviceName": "Firefox",
            "Client": "Jellyfin Web",
            "PlaySessionId": "",
            "PlayState": {"IsPaused": False, "PositionTicks": 600_000_000},
            "NowPlayingItem": {
                "Id": "movie-99",
                "Type": "Movie",
                "Name": "Dune: Part Two",
                "ProductionYear": 2024,
                "RunTimeTicks": 6_000_000_000,
                "ProviderIds": {"Imdb": "tt15239678", "Tmdb": "693134"},
            },
        }
        polled = parse_mediabrowser_polled_session(row, "jellyfin", "jf-srv-1")
        assert polled is not None
        webhook_media = polled.media.model_copy(
            update={
                "raw_payload": {
                    "ServerId": "JF-SRV-1",
                    "UserId": "jf-user-1",
                    "DeviceId": "dev-1",
                    "PlaySessionId": "play-session-1",
                }
            }
        )
        runtime.playback_mgr.update_playback(webhook_media, state="playing")
        assert runtime.playback_mgr.get_matching_session(polled.media) is not None
        assert len(runtime.playback_mgr.sessions) == 1

        # A distinct non-empty PlaySessionId must NOT merge.
        other_session = polled.media.model_copy(
            update={
                "raw_payload": {
                    "ServerId": "JF-SRV-1",
                    "UserId": "jf-user-1",
                    "DeviceId": "dev-1",
                    "PlaySessionId": "play-session-2",
                }
            }
        )
        assert runtime.playback_mgr.get_matching_session(other_session) is None
    finally:
        await runtime.aclose()


def test_mirror_source_server_normalization() -> None:
    """Verify poll_* endpoints normalize to their canonical media server names."""
    from app.services.media_events import MediaEventProcessor

    assert MediaEventProcessor._mirror_source_server("poll_plex") == "plex"
    assert MediaEventProcessor._mirror_source_server("webhook") == "plex"
    assert MediaEventProcessor._mirror_source_server("plex") == "plex"
    assert MediaEventProcessor._mirror_source_server("poll_jellyfin") == "jellyfin"
    assert MediaEventProcessor._mirror_source_server("poll_emby") == "emby"
    assert MediaEventProcessor._mirror_source_server("jellyfin") == "jellyfin"


@pytest.mark.asyncio
async def test_dc12_dc18_trakt_409_and_discord_failure_do_not_repeat_writes(tmp_path: Path) -> None:
    """DC-12/DC-18: Primary Trakt 409 and Discord failure still produce only one completion attempt per destination."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(tmp_path, clock=clock, episode_threshold=80)
    try:

        async def _trakt_409(payload: dict[str, Any]) -> dict[str, Any]:
            calls["primary_trakt_stop"].append(payload)
            return {"status": "success", "code": 409, "message": "Already scrobbled"}

        async def _discord_fail(
            media: ParsedMedia,
            action: str,
            client: Any = None,
            cowatch_partner: str | None = None,
            trackers: list[str] | None = None,
        ) -> bool:
            calls["discord"].append({"action": action, "ok": False})
            return False

        runtime.trakt.scrobble_stop = _trakt_409
        runtime.notifier.send_discord = _discord_fail

        async def _no_anime(_media: ParsedMedia) -> dict[str, Any]:
            return {"is_anime": False}

        runtime.anime_resolver.resolve = _no_anime
        play = _native_plex_media(event="media.play", progress=1.0, account_id="12345678")
        await runtime.process_media_event(play, "webhook")
        await runtime.process_media_event(
            play.model_copy(update={"event": "media.scrobble", "progress": 92.0, "view_offset_ms": 1_840_000}),
            "webhook",
        )
        # Late polled scrobble with owner alias must be suppressed without repeating partner/Simkl/Discord.
        dup = await runtime.process_media_event(
            _native_plex_media(
                event="media.scrobble",
                progress=93.0,
                view_offset_ms=1_860_000,
                account_id="1",
                server_uuid="srv-uuid-1",
                player_uuid="appletv-uuid",
                live_webhook=False,
            ),
            "poll_plex",
        )
        await _drain_tasks(runtime)
        assert dup["status"] == "ignored"
        assert dup["suppression_reason"] == "same_viewing_completion_already_claimed"
        assert len(calls["primary_trakt_stop"]) == 1
        assert len(calls["partner_trakt_history"]) + len(calls["partner_trakt_stop"]) == 1
        assert len(calls["simkl_history"]) == 1
        assert len(calls["discord"]) == 1
    finally:
        await runtime.aclose()


def test_dc14_restart_preserves_per_item_claims_with_v2_state(tmp_path: Path) -> None:
    """DC-14: Reloading v2 playback_sessions.json preserves per-item claims across owner account aliases."""
    from app.services.playback_manager import PlaybackManager

    clock = _DeterministicClock()
    state_file = tmp_path / "playback_sessions.json"
    pm1 = PlaybackManager(clock=clock, state_path=state_file)
    ep1 = _native_plex_media(event="media.scrobble", rating_key="9001", episode=1, progress=93.0, account_id="12345678")
    ep2 = _native_plex_media(
        event="media.scrobble",
        rating_key="9002",
        title="Stealthy Boys",
        episode=2,
        progress=92.0,
        account_id="12345678",
        imdb_id="tt9000002",
        tmdb_id="900002",
        tvdb_id="9000002",
    )
    assert pm1.claim_completion(ep1) is True
    assert pm1.claim_completion(ep2) is True

    pm2 = PlaybackManager(clock=clock, state_path=state_file)
    ep1_poll_alias = _native_plex_media(
        event="media.scrobble",
        rating_key="9001",
        episode=1,
        progress=94.0,
        account_id="1",
        server_uuid="srv-uuid-1",
        player_uuid="appletv-uuid",
        live_webhook=False,
    )
    assert pm2.has_completion_claim(ep1_poll_alias) is True
    assert pm2.claim_completion(ep1_poll_alias) is False
    assert pm2.has_completion_claim(ep2) is True


@pytest.mark.asyncio
async def test_automation_rule_branch_suppresses_duplicate_completion(tmp_path: Path) -> None:
    """Automation-rules branch shares canonical claim and returns suppression_reason on duplicates."""
    clock = _DeterministicClock()
    runtime, calls = _setup_full_runtime(tmp_path, clock=clock, episode_threshold=80, enable_cowatch=False)
    try:
        runtime.automation_rules_mgr.replace_rules(
            [
                {
                    "id": "rule-route-trakt",
                    "name": "Route TV to Trakt",
                    "enabled": True,
                    "priority": 10,
                    "action": "route",
                    "trackers": ["trakt"],
                    "conditions": {"media_types": ["episode"]},
                }
            ]
        )

        async def _no_anime(_media: ParsedMedia) -> dict[str, Any]:
            return {"is_anime": False}

        runtime.anime_resolver.resolve = _no_anime
        play = _native_plex_media(event="media.play", progress=1.0, account_id="12345678")
        await runtime.process_media_event(play, "webhook")
        first = await runtime.process_media_event(
            play.model_copy(update={"event": "media.scrobble", "progress": 91.0, "view_offset_ms": 1_820_000}),
            "webhook",
        )
        assert first["status"] == "success"
        second = await runtime.process_media_event(
            _native_plex_media(
                event="media.scrobble",
                progress=93.0,
                view_offset_ms=1_860_000,
                account_id="1",
                server_uuid="srv-uuid-1",
                player_uuid="appletv-uuid",
                live_webhook=False,
            ),
            "poll_plex",
        )
        await _drain_tasks(runtime)
        assert second["status"] == "ignored"
        assert second["suppression_reason"] == "same_viewing_completion_already_claimed"
        assert len(calls["primary_trakt_history"]) + len(calls["primary_trakt_stop"]) == 1
        assert len(calls["discord"]) == 1
    finally:
        await runtime.aclose()


def test_incognito_completion_suppressions_are_excluded() -> None:
    """Incognito-protected viewings must not be recorded in completion_suppressions diagnostics."""
    from app.services.playback_manager import PlaybackManager

    clock = _DeterministicClock()
    blocked = True

    def _visibility(_media: ParsedMedia, _ts: float) -> bool:
        return not blocked

    pm = PlaybackManager(clock=clock, visibility_guard=_visibility)
    media = _native_plex_media(event="media.scrobble", progress=93.0, account_id="12345678")
    pm.update_playback(media, state="playing")

    pm.record_completion_suppression(media, event_origin="webhook")
    assert pm.completion_suppression_diagnostics() == {"total_suppressed": 0, "counts": [], "recent": []}

    blocked = False
    pm.record_completion_suppression(media, event_origin="webhook")
    diag = pm.completion_suppression_diagnostics()
    assert diag["total_suppressed"] == 1
    assert diag["counts"] == [
        {
            "event_origin": "webhook",
            "suppression_reason": "same_viewing_completion_already_claimed",
            "count": 1,
        }
    ]
    assert len(diag["recent"]) == 1
    assert diag["recent"][0]["viewing_reference"] is not None

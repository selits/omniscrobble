"""Focused tests for playback session tracking and completion behavior."""

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.plex_parser import ParsedMedia, parse_plex_session, parse_plex_webhook
from app.services.media_events import PlexTerminalProgress
from app.services.playback_manager import MAX_PENDING_PLEX_TERMINALS, PLEX_COMPLETION_OFFSET_MAX_AGE, PlaybackManager
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    drain_runtime_tasks,
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


@pytest.fixture
def plex_movie_event():
    """Synthetic identifiers and runtime for the 46.4% incident timeline."""

    def make_event(event, offset_ms=None):
        metadata = {
            "type": "movie",
            "title": "Playback Evidence Fixture",
            "year": 2025,
            "ratingKey": "42",
            "duration": 5_400_000,
        }
        if offset_ms is not None:
            metadata["viewOffset"] = offset_ms
        return {
            "event": f"media.{event}",
            "user": True,
            "Account": {"id": 101, "title": "fixture-viewer"},
            "Server": {"uuid": "fixture-server"},
            "Player": {"uuid": "fixture-player", "title": "Fixture Player"},
            "Metadata": metadata,
        }

    return make_event


def plex_session_row(offset_ms=5_130_000, state="playing", session_id="fixture-playback"):
    return {
        "type": "movie",
        "ratingKey": "42",
        "duration": 5_400_000,
        "viewOffset": offset_ms,
        "User": {"id": "101"},
        "Player": {"machineIdentifier": "fixture-player", "state": state},
        "Session": {"id": session_id},
    }


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"User": {}}, "missing_account_id"),
        ({"Player": {}}, "missing_player_id"),
        ({"ratingKey": None}, "missing_rating_key"),
        ({"type": "track"}, "unsupported_media_type"),
    ],
)
def test_plex_session_parser_counts_rejection_reasons_without_values(updates, reason):
    from collections import Counter

    rejected = Counter()
    row = {**plex_session_row(), **updates}
    if "Player" in updates:
        row["Player"] = updates["Player"]
    if "User" in updates:
        row["User"] = updates["User"]

    assert parse_plex_session(row, rejected_rows=rejected) is None
    assert rejected == {reason: 1}


@pytest.mark.asyncio
async def test_plex_heartbeat_measures_progress_and_recovers_after_failure(
    runtime, monkeypatch, plex_movie_event, caplog
):
    now = 1_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    trakt_start = AsyncMock(return_value={"action": "start"})
    trakt_stop = AsyncMock(return_value={"action": "scrobble"})
    monkeypatch.setattr(runtime.trakt, "scrobble_start", trakt_start)
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", trakt_stop)

    elapsed = iter((60, 60, 60, 38 * 60))
    paths = []
    snapshots = iter(
        (
            httpx.Response(503),
            httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": [plex_session_row(2_685_600)]}}),
            httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": [plex_session_row()]}}),
        )
    )

    async def tick(seconds):
        nonlocal now
        assert seconds == 60
        if paths == ["/identity", "/status/sessions"]:
            assert runtime._plex_poll_status["read_failure"] == 503
            assert runtime._plex_poll_status["consecutive_failures"] == 1
            assert runtime._plex_poll_status["retry_delay_seconds"] == 120
        increment = next(elapsed, None)
        if increment is None:
            raise asyncio.CancelledError
        now += increment

    def plex_response(request):
        assert request.headers["x-plex-token"] == "plex-test-token"
        assert not request.url.query
        paths.append(request.url.path)
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "fixture-server"}})
        assert request.url.path == "/status/sessions"
        return next(snapshots)

    monkeypatch.setattr(runtime, "sleep", tick)
    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "plex-test-token")
    caplog.set_level(logging.DEBUG, logger="omniscrobble.playback")
    caplog.set_level(logging.DEBUG, logger=runtime.logger.name)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(plex_response)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        await client.post("/webhook", json=plex_movie_event("resume", 2_505_600))
        session = next(iter(runtime.playback_mgr.sessions.values()))
        generation = session["_generation"]
        start_trace = runtime.webhook_debugger.get_history(limit=1)[0]["decision_trace"]
        start_progress = next(step for step in start_trace if step["gate"] == "progress")
        ref = start_progress["viewing_ref"]
        assert re.fullmatch(r"v-[a-f0-9]{16}", ref) and generation not in str(start_progress)
        await runtime.scrobble_heartbeat_worker_loop()

        assert paths == ["/identity", "/status/sessions", "/identity", "/status/sessions", "/status/sessions"]
        assert runtime._plex_poll_status["state"] == "measured"
        assert runtime._plex_poll_status["consecutive_failures"] == 0
        assert runtime._plex_poll_status["retry_delay_seconds"] == 0
        assert session["_generation"] == generation
        assert session["_progress_source"] == "plex_poll"
        assert session["_progress_observed_at"] == now
        assert session["observed_offset_ms"] == 5_130_000
        assert [call.args[0]["progress"] for call in trakt_start.await_args_list] == [46.4, 95]
        trakt_stop.assert_not_awaited()

        response = await client.post("/webhook", json=plex_movie_event("scrobble"))
        assert response.json()["action"] == "mark_watched"
        trakt_stop.assert_awaited_once()
        assert trakt_stop.await_args.args[0]["progress"] == 95
        completion_trace = runtime.recent_events[0]["decision_trace"]
        terminal_progress = next(step for step in completion_trace if step["gate"] == "progress")
        assert terminal_progress["viewing_ref"] == ref
        assert terminal_progress["previous_source"] == "plex_poll"
        traces = [
            r.getMessage()
            for r in caplog.records
            if r.getMessage().startswith(("Plex poll viewing=", "Plex webhook viewing="))
        ]
        assert len(traces) == 4
        assert all(f"viewing={ref}" in line for line in traces)
        assert any("kind=periodic" in line and "previous_percent=46.4" in line for line in traces)
        assert any("accepted_percent=95.0" in line for line in traces)
        assert any(
            record.getMessage() == "Plex poll outcomes kind=periodic counts={'measured': 1}"
            for record in caplog.records
        )
        for private in (generation, "fixture-viewer", "fixture-server", "fixture-player", "plex-test-token"):
            assert all(private not in line for line in traces)
        assert plex.playback_server_id == "fixture-server"
        monkeypatch.setattr(plex, "token", "replacement-fixture-token")
        assert plex.playback_server_id is None


@pytest.mark.asyncio
async def test_heartbeat_expires_and_persists_stale_slots_without_a_dashboard_read(
    runtime, monkeypatch, plex_movie_event
):
    now = 1_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError()]))
    poll = AsyncMock(return_value=True)
    monkeypatch.setattr(runtime, "_refresh_plex_playback", poll)
    stale = parse_plex_webhook(plex_movie_event("pause", 1000))
    stale_slot = runtime.playback_mgr.update_playback(stale, state="paused")
    now += runtime.playback_mgr.stale_timeout_seconds + 1
    payload = plex_movie_event("pause", 2000)
    payload["Player"]["uuid"] = "fresh-player"
    fresh = parse_plex_webhook(payload)
    fresh_slot = runtime.playback_mgr.update_playback(fresh, state="paused")

    await runtime.scrobble_heartbeat_worker_loop()

    poll.assert_awaited_once()
    assert stale_slot["key"] not in runtime.playback_mgr.sessions
    assert runtime.playback_mgr.sessions[fresh_slot["key"]] is fresh_slot
    saved = json.loads(runtime.playback_mgr._state_path.read_text(encoding="utf-8"))
    assert [slot["key"] for slot in saved["sessions"]] == [fresh_slot["key"]]


@pytest.mark.asyncio
async def test_offsetless_plex_start_schedules_one_coalesced_background_refresh(runtime, monkeypatch, plex_movie_event):
    monkeypatch.setattr(runtime.settings_mgr, "is_server_enabled", lambda server: server == "plex")
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: True)
    monkeypatch.setattr(runtime, "_allows_plex_playback_poll", lambda _media: True)

    async def refresh(*, kind):
        runtime._plex_poll_status.update(kind=kind, state="measured", elapsed_ms=25)
        return True

    refresh = AsyncMock(side_effect=refresh)
    monkeypatch.setattr(runtime, "_refresh_plex_playback", refresh)

    missing = parse_plex_webhook(plex_movie_event("play"))
    measured = parse_plex_webhook(plex_movie_event("resume", 1000))
    runtime.playback_mgr.update_playback(missing, state="playing")
    runtime._schedule_plex_playback_refresh(measured)
    assert runtime._plex_targeted_refresh_task is None

    runtime._schedule_plex_playback_refresh(missing)
    first = runtime._plex_targeted_refresh_task
    assert first is not None
    runtime._schedule_plex_playback_refresh(missing)
    assert runtime._plex_targeted_refresh_task is first
    await first
    await asyncio.sleep(0)
    refresh.assert_awaited_once_with(kind="targeted")
    assert runtime._plex_poll_status["kind"] == "targeted"
    assert runtime._plex_poll_status["elapsed_ms"] == 25
    assert runtime._plex_targeted_refresh_task is None


@pytest.mark.asyncio
async def test_targeted_plex_refresh_picks_up_new_item_during_read(runtime, monkeypatch, plex_movie_event):
    monkeypatch.setattr(runtime.settings_mgr, "is_server_enabled", lambda server: server == "plex")
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: True)
    monkeypatch.setattr(runtime, "_allows_plex_playback_poll", lambda _media: True)
    first_read_started = asyncio.Event()
    release_first_read = asyncio.Event()
    read_count = 0

    async def get_sessions():
        nonlocal read_count
        read_count += 1
        if read_count == 1:
            first_read_started.set()
            await release_first_read.wait()
            row = plex_session_row()
        else:
            row = {**plex_session_row(540_000, session_id="next-playback"), "ratingKey": "43"}
        return "fixture-server", [parse_plex_session(row)]

    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", get_sessions)
    first = parse_plex_webhook(plex_movie_event("play"))
    runtime.playback_mgr.update_playback(first, state="playing")
    runtime._schedule_plex_playback_refresh(first)
    task = runtime._plex_targeted_refresh_task
    assert task is not None
    await asyncio.wait_for(first_read_started.wait(), timeout=1)
    runtime._schedule_plex_playback_refresh(first)
    assert not runtime._plex_targeted_refresh_pending

    next_event = plex_movie_event("play")
    next_event["Metadata"].update(ratingKey="43", title="Next Playback Fixture")
    next_media = parse_plex_webhook(next_event)
    current = runtime.playback_mgr.update_playback(next_media, state="playing")
    runtime._schedule_plex_playback_refresh(next_media)
    runtime._schedule_plex_playback_refresh(next_media)
    release_first_read.set()
    await asyncio.wait_for(task, timeout=1)

    assert read_count == 2
    assert current["observed_offset_ms"] == 540_000
    assert current["_progress_source"] == "plex_poll"


@pytest.mark.asyncio
async def test_targeted_plex_reads_share_backoff_with_periodic_poll(runtime, monkeypatch, plex_movie_event):
    now = 1000.0
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: True)
    request = httpx.Request("GET", "https://fixture.example/status/sessions")
    unavailable = httpx.HTTPStatusError("unavailable", request=request, response=httpx.Response(503, request=request))
    observation = parse_plex_session(plex_session_row(540_000))
    read = AsyncMock(side_effect=[unavailable, ("fixture-server", [observation])])
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)

    media = parse_plex_webhook(plex_movie_event("play"))
    runtime.playback_mgr.update_playback(media, state="playing")
    runtime._schedule_plex_playback_refresh(media)
    await drain_runtime_tasks(runtime)

    assert runtime._plex_poll_status["read_failure"] == 503
    assert runtime._plex_poll_status["retry_delay_seconds"] == 120
    for _ in range(3):
        runtime._schedule_plex_playback_refresh(media)
    assert not await runtime._refresh_due_plex_playback()
    await drain_runtime_tasks(runtime)
    read.assert_awaited_once()

    now += 120
    assert await runtime._refresh_due_plex_playback()
    assert read.await_count == 2
    assert runtime._plex_poll_status["state"] == "measured"
    assert runtime._plex_poll_status["consecutive_failures"] == 0


def test_deferred_plex_terminal_checks_are_bounded_and_reuse_released_slots():
    manager = PlaybackManager()
    for index in range(MAX_PENDING_PLEX_TERMINALS):
        assert manager.reserve_plex_terminal(f"viewing-{index}", "media.stop") == "reserved"
    assert manager.reserve_plex_terminal("viewing-0", "media.stop") == "pending"
    assert manager.reserve_plex_terminal("next-viewing", "media.scrobble") == "full"
    manager.release_plex_terminal("viewing-0", "media.scrobble")
    assert manager.reserve_plex_terminal("next-viewing", "media.scrobble") == "full"
    manager.release_plex_terminal("viewing-0", "media.stop")
    assert manager.reserve_plex_terminal("next-viewing", "media.scrobble") == "reserved"


def test_plex_poll_preserves_paused_state_and_expires_missing_session(plex_movie_event, tmp_path):
    now = 1_000_000.0
    options = {"clock": lambda: now, "state_path": tmp_path / "playback_sessions.json"}
    manager = PlaybackManager(**options)
    media = parse_plex_webhook(plex_movie_event("play", 2_505_600))
    session = manager.update_playback(media)
    assert not manager.plex_poll_candidates(["another-viewer"])
    candidates = manager.plex_poll_candidates([])
    paused = parse_plex_session(plex_session_row(2_600_000, "paused"))
    assert manager.apply_plex_poll("another-server", [paused], candidates, lambda _: True) == 0
    assert manager.apply_plex_poll("fixture-server", [paused, paused], candidates, lambda _: True) == 0
    assert manager.apply_plex_poll("fixture-server", [paused], candidates, lambda _: False) == 0
    assert manager.apply_plex_poll("fixture-server", [paused], candidates, lambda _: True) == 0
    assert manager.apply_plex_poll("fixture-server", [paused], manager.plex_poll_candidates([]), lambda _: True) == 1

    now += 60
    restored = PlaybackManager(**options)
    assert restored.get_active_sessions()[0]["state"] == "paused"
    assert restored.get_active_sessions()[0]["view_offset_ms"] == 2_600_000
    assert "_plex_session_id" not in restored.get_active_sessions()[0]
    assert not restored.suppress_duplicate_transition(media.model_copy(update={"event": "media.pause"}), "paused")
    buffering = parse_plex_session(plex_session_row(None, "buffering"))
    assert (
        restored.apply_plex_poll("fixture-server", [buffering], restored.plex_poll_candidates([]), lambda _: True) == 1
    )
    assert restored.get_active_sessions()[0]["state"] == "buffering"
    candidates = restored.plex_poll_candidates([])
    snapshot = restored.sessions[session["key"]]
    assert restored.apply_plex_poll("fixture-server", [], candidates, lambda _: True) == 0
    assert snapshot["state"] == "ending"
    assert snapshot["observed_offset_ms"] == 2_600_000
    assert not restored.get_heartbeat_candidates(0)
    now += 60
    restored.apply_plex_poll("fixture-server", [], restored.plex_poll_candidates([]), lambda _: True)
    assert not restored.sessions
    delayed_pause = media.model_copy(update={"event": "media.pause"})
    delayed_pause._live_webhook = True
    assert restored.is_closed_plex_transition(delayed_pause)


def test_plex_poll_does_not_update_replayed_or_hidden_slot(plex_movie_event, caplog):
    caplog.set_level(logging.DEBUG, logger="omniscrobble.playback")
    visible = True
    manager = PlaybackManager(visibility_guard=lambda _media, _start: visible)
    playing = parse_plex_webhook(plex_movie_event("play", 2_505_600))
    manager.update_playback(playing)
    candidates = manager.plex_poll_candidates([])
    observation = parse_plex_session(plex_session_row())
    manager.stop_playback(playing)
    replay = manager.update_playback(playing.model_copy(update={"view_offset_ms": 0, "progress": 0}))
    assert manager.apply_plex_poll("fixture-server", [observation], candidates, lambda _: True) == 0

    candidates = manager.plex_poll_candidates([])
    visible = False
    assert manager.apply_plex_poll("fixture-server", [observation], candidates, lambda _: True) == 0
    assert replay["observed_offset_ms"] == 0
    assert not any(record.getMessage().startswith("Plex poll") for record in caplog.records)


def test_plex_poll_logs_visible_match_failures_without_identifiers(plex_movie_event, caplog):
    caplog.set_level(logging.DEBUG, logger="omniscrobble.playback")
    manager = PlaybackManager()
    manager.update_playback(parse_plex_webhook(plex_movie_event("play")))
    candidates = manager.plex_poll_candidates([])
    observation = parse_plex_session(plex_session_row())
    missing_state = parse_plex_session(plex_session_row(state=None))

    for server, rows, reason in (
        ("different-server", [observation], "server_mismatch"),
        ("fixture-server", [], "no_exact_match"),
        ("fixture-server", [observation, observation], "ambiguous_match"),
        ("fixture-server", [missing_state], "missing_session_id_or_state"),
    ):
        caplog.clear()
        assert manager.apply_plex_poll(server, rows, candidates, lambda _: True) == 0
        assert caplog.messages == [f"Plex poll outcomes kind=periodic counts={{'{reason}': 1}}"]


@pytest.mark.parametrize("next_offset", [None, 0, 2_177_280], ids=["missing", "zero", "suspect-high"])
def test_phase_zero_consecutive_episode_progress_provenance(plex_movie_event, next_offset):
    """Replay synthetic offsets through parsing, slot replacement, and display projection."""
    now = 1_000_000.0
    manager = PlaybackManager(clock=lambda: now)

    def episode(event, number, duration, offset):
        payload = plex_movie_event(event, offset)
        payload["Metadata"].update(
            type="episode",
            ratingKey=str(number),
            grandparentTitle="Synthetic Series",
            parentIndex=3,
            index=number,
            duration=duration,
        )
        media = parse_plex_webhook(payload)
        media._live_webhook = True
        return media

    first = manager.update_playback(episode("play", 7, 2_400_000, None))
    assert first["observed_offset_ms"] is None
    assert manager.get_active_sessions()[0]["progress_available"] is False
    assert manager.estimate_position(first, now + 120) is None

    for offset, progress in [(321_600, 13.4), (446_400, 18.6), (2_080_800, 86.7)]:
        now += 100
        first = manager.update_playback(episode("pause", 7, 2_400_000, offset), state="paused")
        assert manager.get_active_sessions()[0]["progress"] == progress
    first["scrobbled"] = True
    earlier_poll = manager.plex_poll_candidates([])

    now += 12
    incoming = episode("play", 8, 2_880_000, next_offset)
    second = manager.update_playback(manager.recover_progress(incoming))
    assert second["key"] == first["key"]
    assert second["_generation"] != first["_generation"]
    assert second["duration_ms"] == 2_880_000
    assert second["observed_offset_ms"] == next_offset
    assert not second["scrobbled"]
    assert not manager.plex_poll_candidate_is_current(earlier_poll[0])

    now += 23
    display = manager.get_active_sessions()[0]
    assert display["progress_available"] is (next_offset is not None)
    if next_offset:
        assert display["progress"] == 76.4
        assert second["_progress_source"] == "playback_event"
        assert incoming.progress == 75.6
        terminal = episode("scrobble", 8, 2_880_000, None)
        recovered = manager.recover_progress(terminal, max_offset_age=PLEX_COMPLETION_OFFSET_MAX_AGE)
        assert recovered.progress == pytest.approx(75.6)
        now += 110
        assert manager.get_active_sessions()[0]["progress"] > 80
        recovered = manager.recover_progress(terminal, max_offset_age=PLEX_COMPLETION_OFFSET_MAX_AGE)
        assert recovered.view_offset_ms is None

    corrected = manager.update_playback(episode("pause", 8, 2_880_000, 1_008_000), state="paused")
    assert corrected["_generation"] == second["_generation"]
    assert manager.get_active_sessions()[0]["progress"] == 35.0
    resumed = manager.update_playback(episode("resume", 8, 2_880_000, 1_008_000))
    assert resumed["observed_offset_ms"] == 1_008_000
    completed = manager.update_playback(episode("pause", 8, 2_880_000, 2_560_320), state="paused")
    assert completed["_generation"] == second["_generation"]
    assert manager.get_active_sessions()[0]["progress"] == 88.9


@pytest.mark.asyncio
async def test_plex_keep_alive_waits_for_a_measured_anchor(runtime, monkeypatch, plex_movie_event):
    now = 1_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError()]))
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    send = AsyncMock()
    monkeypatch.setattr(runtime.trakt, "scrobble_start", send)
    runtime.playback_mgr.update_playback(parse_plex_webhook(plex_movie_event("play")))
    now += 601

    await runtime.scrobble_heartbeat_worker_loop()

    send.assert_not_awaited()
    async with make_async_test_client(runtime.app) as client:
        snapshot = (await client.get("/api/playback")).json()["active_sessions"][0]
    assert snapshot["progress_available"] is False
    assert "remaining_str" not in snapshot


def test_unmeasured_plex_playback_stays_unknown_after_restore(tmp_path, plex_movie_event):
    payload = plex_movie_event("play")
    for key in ("Account", "Player", "Server"):
        payload.pop(key)
    payload["Metadata"].pop("ratingKey")
    manager = PlaybackManager(state_path=tmp_path / "playback.json")
    manager.update_playback(parse_plex_webhook(payload))

    restored = PlaybackManager(state_path=tmp_path / "playback.json")

    assert restored.get_active_sessions()[0]["progress_available"] is False


@pytest.mark.parametrize(
    ("stop_offset", "elapsed", "expected"),
    [(1_890_000, 120, 35.0), (0, 120, 0.0), (None, 120, 10.0), (None, 121, None), (-1, 10, None)],
    ids=["measured", "zero", "fresh-cache", "expired-cache", "invalid-offset"],
)
@pytest.mark.asyncio
async def test_plex_recent_stop_reports_only_available_progress(
    runtime, monkeypatch, plex_movie_event, stop_offset, elapsed, expected
):
    now = 1_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    runtime.playback_mgr.update_playback(parse_plex_webhook(plex_movie_event("play", 540_000)))
    now += elapsed
    runtime.playback_mgr.stop_playback(parse_plex_webhook(plex_movie_event("stop", stop_offset)))

    async with make_async_test_client(runtime.app) as client:
        finished = (await client.get("/api/playback")).json()["recently_finished"]

    assert finished["progress_available"] is (expected is not None)
    assert finished["progress"] == (expected if expected is not None else 0.0)


@pytest.mark.asyncio
async def test_active_plex_progress_distinguishes_estimate_and_stale_measurement(
    runtime, monkeypatch, plex_movie_event
):
    now = 1_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    runtime.playback_mgr.update_playback(parse_plex_webhook(plex_movie_event("play", 4_806_000)))

    async with make_async_test_client(runtime.app) as client:

        async def playback():
            return (await client.get("/api/playback")).json()["active_sessions"][0]

        measured = await playback()
        assert (measured["progress"], measured["progress_estimated"], measured["progress_stale"]) == (
            89.0,
            False,
            False,
        )

        now += 108
        estimate = await playback()
        assert (estimate["progress"], estimate["progress_estimated"], estimate["progress_stale"]) == (91.0, True, False)

        now += 13
        stale = await playback()
        assert (stale["progress_estimated"], stale["progress_stale"]) == (True, True)
        assert "remaining_str" not in stale

        runtime.playback_mgr.update_playback(parse_plex_webhook(plex_movie_event("pause", 1_890_000)), state="paused")
        corrected = await playback()
        assert (corrected["progress"], corrected["progress_estimated"], corrected["progress_stale"]) == (
            35.0,
            False,
            False,
        )
        now += 121
        old_pause = await playback()
        assert (old_pause["progress"], old_pause["progress_estimated"], old_pause["progress_stale"]) == (
            35.0,
            False,
            True,
        )

        runtime.playback_mgr.update_playback(parse_plex_webhook(plex_movie_event("resume", 5_400_000)))
        end_position = await playback()
        assert end_position["progress"] == 100.0
        assert end_position["progress_estimated"] is False


@pytest.mark.parametrize(
    ("event", "lookup", "expected_action"),
    [
        ("scrobble", "at_threshold", "mark_watched"),
        ("scrobble", "routed", "mark_watched"),
        ("stop", "at_threshold", "scrobble_stop"),
        ("stop", "changed_runtime", "scrobble_stop"),
        ("scrobble", "below_threshold", None),
        ("stop", "below_threshold", "playback_stopped"),
        ("scrobble", "unavailable", None),
        ("scrobble", "different_player", None),
        ("stop", "new_generation", None),
        ("scrobble", "fresh_cached", "mark_watched"),
        ("scrobble", "suppressed", None),
    ],
)
@pytest.mark.asyncio
async def test_plex_terminal_lookup_uses_only_current_verified_position(
    runtime, monkeypatch, plex_movie_event, offline_anime_resolution, event, lookup, expected_action
):
    now = 1_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    stop = AsyncMock(return_value={"action": "scrobble"})
    history = AsyncMock(return_value={"added": {"movies": 1}})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", stop)
    monkeypatch.setattr(runtime.trakt, "sync_history", history)
    requests = []

    def plex_response(request):
        requests.append(request.url.path)
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "fixture-server"}})
        assert request.url.path == "/status/sessions"
        if lookup == "unavailable":
            return httpx.Response(503)
        if lookup == "new_generation":
            playing = parse_plex_webhook(plex_movie_event("play", 0))
            runtime.playback_mgr.stop_playback(playing)
            runtime.playback_mgr.update_playback(playing)
        row = plex_session_row(4_859_460 if lookup == "below_threshold" else 4_860_000)
        if lookup == "changed_runtime":
            row.update(duration=4_000_000, viewOffset=3_600_000)
        if lookup == "different_player":
            row["Player"]["machineIdentifier"] = "another-player"
        return httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": [row]}})

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "plex-test-token")
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(plex_response)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        await client.post("/webhook", json=plex_movie_event("play", 5_130_000))
        if lookup in {"routed", "suppressed"}:
            evaluation = (
                {"decision": "route", "reason": "Fixture route", "trackers": ["trakt"]}
                if lookup == "routed"
                else {"decision": "suppress", "reason": "Fixture suppression"}
            )
            monkeypatch.setattr(runtime.automation_rules_mgr, "evaluate", lambda _: evaluation)
        now += 10 if lookup == "fresh_cached" else 121
        payload = plex_movie_event(event)
        if lookup == "changed_runtime":
            payload["Metadata"]["duration"] = 4_000_000
        response = await client.post("/webhook", json=payload)

    trace = runtime.webhook_debugger.get_history(limit=1)[0]["decision_trace"]
    progress_step = next(step for step in trace if step["gate"] == "progress")
    reasons = {
        "fresh_cached": "cached_progress",
        "new_generation": "playback_changed",
        "unavailable": "waiting_for_plex",
        "different_player": "waiting_for_plex",
        "suppressed": "stale_cache",
    }
    assert progress_step["reason_code"] == reasons.get(lookup, "terminal_lookup")
    assert "incoming_percent" not in progress_step
    assert float(progress_step["previous_percent"]) == 95.0
    assert float(progress_step["previous_age_seconds"]) == (10.0 if lookup == "fresh_cached" else 121.0)
    assert progress_step["cache_freshness"] == ("fresh" if lookup == "fresh_cached" else "stale")
    assert progress_step["previous_source"] == "playback_event"
    if lookup in {"routed", "at_threshold", "changed_runtime", "below_threshold", "fresh_cached"}:
        expected = 89.99 if lookup == "below_threshold" else 95.0 if lookup == "fresh_cached" else 90.0
        assert float(progress_step["accepted_percent"]) == pytest.approx(expected)
    else:
        assert "accepted_percent" not in progress_step
    for private_value in ("fixture-viewer", "fixture-player", "fixture-server", "plex-test-token"):
        assert private_value not in str(progress_step)

    result = response.json()
    assert requests == ([] if lookup in {"fresh_cached", "suppressed"} else ["/identity", "/status/sessions"])
    history.assert_not_awaited()
    if expected_action in {"mark_watched", "scrobble_stop"}:
        assert result["action"] == expected_action
        stop.assert_awaited_once()
        progress = stop.await_args.kwargs["progress"] if lookup == "routed" else stop.await_args.args[0]["progress"]
        assert progress == (95.0 if lookup == "fresh_cached" else 90.0)
    else:
        stop.assert_not_awaited()
        if lookup == "new_generation":
            assert result == {"status": "ignored", "reason": "playback_no_longer_current"}
            session = next(iter(runtime.playback_mgr.sessions.values()))
            assert session["observed_offset_ms"] == 0
        elif lookup == "suppressed":
            assert result["status"] == "ignored"
        elif expected_action is not None:
            assert result["action"] == expected_action
        else:
            assert result["status"] == "deferred"
            assert result["progress"] == pytest.approx(89.99 if lookup == "below_threshold" else 0.0)


@pytest.mark.parametrize(
    ("terminal_status", "terminal_offset", "expected_progress"),
    [
        (200, 4_860_000, 90.0),
        (503, None, 95.0),
        (200, None, 95.0),
        (200, 4_859_460, 89.99),
    ],
)
@pytest.mark.asyncio
async def test_plex_terminal_lookup_overlapping_heartbeat(
    runtime, monkeypatch, plex_movie_event, terminal_status, terminal_offset, expected_progress
):
    now = 1_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    stop = AsyncMock(return_value={"action": "scrobble"})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", stop)
    heartbeat_reading = asyncio.Event()
    release_heartbeat = asyncio.Event()
    terminal_waiting = asyncio.Event()
    reads = 0
    read_plex = runtime._read_plex_playback

    async def notify_terminal_read(operation, timeout=None):
        if operation == "terminal lookup":
            terminal_waiting.set()
        return await read_plex(operation, timeout)

    async def respond(request):
        nonlocal reads
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "fixture-server"}})
        assert request.url.path == "/status/sessions"
        reads += 1
        if reads == 1:
            heartbeat_reading.set()
            await release_heartbeat.wait()
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [plex_session_row()]}})
        if terminal_status != 200:
            return httpx.Response(terminal_status)
        if terminal_offset is None:
            return httpx.Response(200, json={"MediaContainer": {"size": 0}})
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [plex_session_row(terminal_offset)]}})

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "fixture-plex-token")
    monkeypatch.setattr(runtime, "_read_plex_playback", notify_terminal_read)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        await client.post("/webhook", json=plex_movie_event("play", 2_505_600))
        now += 121
        async with asyncio.TaskGroup() as tasks:
            heartbeat = tasks.create_task(runtime._refresh_plex_playback())
            await asyncio.wait_for(heartbeat_reading.wait(), timeout=5)
            terminal = tasks.create_task(client.post("/webhook", json=plex_movie_event("scrobble")))
            await asyncio.wait_for(terminal_waiting.wait(), timeout=5)
            release_heartbeat.set()

    assert heartbeat.result()
    assert reads == 2
    outcome = terminal.result().json()
    if expected_progress < 90:
        assert outcome["reason"] == "below_completion_threshold"
        assert outcome["progress"] == pytest.approx(expected_progress)
        stop.assert_not_awaited()
    else:
        assert outcome["action"] == "mark_watched"
        stop.assert_awaited_once()
        assert stop.await_args.args[0]["progress"] == expected_progress


@pytest.mark.parametrize(
    ("offset", "reason", "measured"),
    [(None, "missing_offset", False), (-1, "invalid_offset", False), (0, "measured_progress", True)],
)
@pytest.mark.asyncio
async def test_plex_progress_trace_distinguishes_unknown_from_measured_zero(
    runtime, monkeypatch, plex_movie_event, offset, reason, measured
):
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: False)

    async with make_async_test_client(runtime.app) as client:
        response = await client.post("/webhook", json=plex_movie_event("scrobble", offset))

    assert response.json()["reason"] == "below_completion_threshold"
    trace = runtime.webhook_debugger.get_history(limit=1)[0]["decision_trace"]
    step = next(item for item in trace if item["gate"] == "progress")
    assert step["reason_code"] == reason
    assert step.get("incoming_percent") == step.get("accepted_percent") == ("0.0" if measured else None)


@pytest.mark.parametrize("routed", [False, True], ids=["default", "automation"])
@pytest.mark.parametrize("event", ["pause", "scrobble", "stop"])
@pytest.mark.asyncio
async def test_plex_offsetless_runtime_change_cannot_complete(runtime, monkeypatch, plex_movie_event, routed, event):
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _: runtime.trakt)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: False)
    runtime.settings_mgr.set_tracker_enabled("trakt", True)
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    if routed:
        monkeypatch.setattr(
            runtime.automation_rules_mgr,
            "evaluate",
            lambda _: {"decision": "route", "trackers": ["trakt", "simkl"], "reason": "Fixture route"},
        )
    trakt = AsyncMock(return_value={"action": "scrobble"})
    simkl = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", trakt)
    monkeypatch.setattr(runtime.simkl, "_post", simkl)

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 3_600_000))
        await drain_runtime_tasks(runtime)
        trakt.reset_mock()
        simkl.reset_mock()

        # The earlier 66.7% offset would qualify at 90% with the shorter duration.
        payload = plex_movie_event(event)
        payload["Metadata"]["duration"] = 4_000_000
        response = await client.post("/webhook", json=payload)
        await drain_runtime_tasks(runtime)
        trakt.assert_not_awaited()
        simkl.assert_not_awaited()
        body = response.json()
        if event == "scrobble":
            assert body["reason"] == "below_completion_threshold"
        else:
            assert body["action"] == ("scrobble_pause" if event == "pause" else "playback_stopped")
        trace = runtime.webhook_debugger.get_history(limit=1)[0]["decision_trace"]
        progress_step = next(step for step in trace if step["gate"] == "progress")
        assert progress_step["reason_code"] == "runtime_mismatch"
        assert "accepted_percent" not in progress_step

        if event != "stop":
            snapshot = (await client.get("/api/playback")).json()["active_sessions"][0]
            assert snapshot["progress_available"] is False
            assert snapshot["duration_ms"] == 4_000_000
            followup = plex_movie_event("stop")
            followup["Metadata"].pop("duration")
            await client.post("/webhook", json=followup)
            await drain_runtime_tasks(runtime)
            trakt.assert_not_awaited()
            simkl.assert_not_awaited()


def test_plex_duplicate_play_with_new_runtime_discards_earlier_position(plex_movie_event):
    manager = PlaybackManager()
    first = manager.update_playback(parse_plex_webhook(plex_movie_event("play", 3_600_000)))
    changed = plex_movie_event("play")
    changed["Metadata"]["duration"] = 4_000_000
    assert manager.suppress_duplicate_transition(parse_plex_webhook(changed), "playing")

    session = manager.sessions[first["key"]]
    assert session["_generation"] == first["_generation"]
    assert session["observed_offset_ms"] is None
    assert manager.get_active_sessions()[0]["progress_available"] is False

    changed["Metadata"]["viewOffset"] = 1_400_000
    manager.update_playback(parse_plex_webhook(changed))
    assert manager.get_active_sessions()[0]["progress"] == 35.0


@pytest.mark.asyncio
async def test_plex_runtime_conflict_discards_cache_while_terminal_lookup_is_pending(
    runtime, monkeypatch, plex_movie_event
):
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _: runtime.trakt)
    trakt = AsyncMock(return_value={"action": "scrobble"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", trakt)

    async def terminal_lookup(media):
        return PlexTerminalProgress(media, pending=media.event == "media.scrobble")

    monkeypatch.setattr(runtime, "_refresh_plex_terminal_progress", terminal_lookup)

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 5_076_000))
        trakt.reset_mock()
        conflicting = plex_movie_event("scrobble")
        conflicting["Metadata"]["duration"] = 4_000_000
        response = await client.post("/webhook", json=conflicting)
        assert response.json()["reason"] == "playback_progress_pending"

        stop = plex_movie_event("stop")
        stop["Metadata"].pop("duration")
        response = await client.post("/webhook", json=stop)
        assert response.json()["action"] == "playback_stopped"
        trakt.assert_not_awaited()


@pytest.mark.asyncio
async def test_plex_poll_runtime_conflict_prevents_later_offsetless_completion(runtime, monkeypatch, plex_movie_event):
    monkeypatch.setattr(runtime.config, "SCROBBLE_MODE", "scrobble")
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _: runtime.trakt)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: True)
    trakt = AsyncMock(return_value={"action": "scrobble"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", trakt)
    row = {**plex_session_row(offset_ms=None), "duration": 8_000_000}
    read = AsyncMock(return_value=("fixture-server", [parse_plex_session(row)]))
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 5_076_000))
        trakt.reset_mock()
        assert await runtime._refresh_plex_playback()
        session = runtime.playback_mgr.get_active_sessions()[0]
        assert session["duration_ms"] == 8_000_000
        assert session["progress_available"] is False
        stop = plex_movie_event("stop")
        stop["Metadata"].pop("duration")
        response = await client.post("/webhook", json=stop)
        assert response.json()["reason"] == "playback_progress_pending"
        trakt.assert_not_awaited()


@pytest.fixture
def plex_start_trackers(runtime, monkeypatch):
    monkeypatch.setattr(runtime.config, "SCROBBLE_MODE", "scrobble")
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _: runtime.trakt)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: True)
    runtime.settings_mgr.set_tracker_enabled("trakt", True)
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    trakt = AsyncMock(return_value={"action": "start"})
    simkl = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", trakt)
    monkeypatch.setattr(runtime.simkl, "_post", simkl)
    return trakt, simkl


@pytest.mark.parametrize(
    "routing", ["default", "simkl_only", "newer_pause", "pause_during_send", "runtime_change", "newer_position"]
)
@pytest.mark.asyncio
async def test_plex_poll_delivers_deferred_start_only_for_current_routed_viewing(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers, routing
):
    if routing == "simkl_only":
        monkeypatch.setattr(
            runtime.automation_rules_mgr,
            "evaluate",
            lambda _: {"decision": "route", "trackers": ["simkl"], "reason": "Fixture route"},
        )
    trakt, simkl = plex_start_trackers
    trakt_started = asyncio.Event()
    release_trakt = asyncio.Event()
    changes_during_send = routing in {"pause_during_send", "runtime_change", "newer_position"}
    if changes_during_send:

        async def send_trakt(*_args):
            trakt_started.set()
            await release_trakt.wait()
            return {"action": "start"}

        trakt.side_effect = send_trakt
    read_started = asyncio.Event()
    release_read = asyncio.Event()
    offset = 540_000

    async def read():
        read_started.set()
        await release_read.wait()
        return "fixture-server", [parse_plex_session(plex_session_row(offset))]

    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play"))
        await asyncio.wait_for(read_started.wait(), timeout=1)
        if routing == "newer_pause":
            await client.post("/webhook", json=plex_movie_event("pause"))
        else:
            await client.post("/webhook", json=plex_movie_event("play"))
        release_read.set()
        if changes_during_send:
            await asyncio.wait_for(trakt_started.wait(), timeout=1)
            if routing == "newer_position":
                offset = 108_000
                assert await runtime._refresh_due_plex_playback()
                assert runtime.playback_mgr.get_active_sessions()[0]["observed_offset_ms"] == offset
            else:
                followup = plex_movie_event("pause" if routing == "pause_during_send" else "play")
                if routing == "runtime_change":
                    followup["Metadata"]["duration"] = 8_000_000
                    release_read.clear()
                await client.post("/webhook", json=followup)
            release_trakt.set()
            await asyncio.sleep(0)
            release_read.set()
        await drain_runtime_tasks(runtime)
        assert await runtime._refresh_plex_playback()
        await drain_runtime_tasks(runtime)

    if routing == "default" or changes_during_send:
        trakt.assert_awaited_once()
        assert trakt.await_args.args[1]["progress"] == 10.0
    else:
        trakt.assert_not_awaited()
    if routing == "newer_pause" or changes_during_send:
        simkl.assert_not_awaited()
    else:
        simkl.assert_awaited_once()
        assert simkl.await_args.args[0].startswith("/scrobble/start")
        assert simkl.await_args.args[1]["progress"] == 10.0
        expected = {"trakt": "success", "simkl": "success"} if routing == "default" else {"simkl": "success"}
        assert runtime.recent_events[0]["tracker_delivery"] == expected


@pytest.mark.parametrize("action", ["suppress", "review", "route"])
@pytest.mark.asyncio
async def test_plex_deferred_start_rechecks_automation_at_delivery(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers, action
):
    trakt, simkl = plex_start_trackers
    read_started = asyncio.Event()
    release_read = asyncio.Event()
    trakt_started = asyncio.Event()
    release_trakt = asyncio.Event()

    async def read():
        read_started.set()
        await release_read.wait()
        return "fixture-server", [parse_plex_session(plex_session_row(540_000))]

    async def send_trakt(*_args):
        trakt_started.set()
        await release_trakt.wait()
        return {"action": "start"}

    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)
    trakt.side_effect = send_trakt
    rule = {"name": "Updated Plex rule", "conditions": {"servers": ["plex"]}, "action": action}
    if action == "route":
        rule["trackers"] = ["trakt"]

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play"))
        try:
            await asyncio.wait_for(read_started.wait(), timeout=1)
            if action == "route":
                release_read.set()
                await asyncio.wait_for(trakt_started.wait(), timeout=1)
            response = await client.put("/api/automation/rules", json=[rule])
            assert response.status_code == 200, response.json()
        finally:
            release_trakt.set()
            release_read.set()
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)

    if action == "route":
        trakt.assert_awaited_once()
    else:
        trakt.assert_not_awaited()
    simkl.assert_not_awaited()
    details = runtime.recent_events[0]["tracker_delivery_details"]
    assert details["simkl"]["reason"] == "Current automation rules withhold this deferred playback start."


@pytest.mark.parametrize("measured_stop", [False, True], ids=["offsetless", "measured"])
@pytest.mark.asyncio
async def test_plex_denied_exact_poll_invalidates_cached_completion(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers, measured_stop
):
    trakt, simkl = plex_start_trackers
    row = {**plex_session_row(0), "librarySectionTitle": "Excluded Fixture"}
    read = AsyncMock(return_value=("fixture-server", [parse_plex_session(row)]))
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 5_076_000))
        await drain_runtime_tasks(runtime)
        runtime.settings_mgr.update_rules_settings({"ignore_libraries": ["Excluded Fixture"]})
        trakt.reset_mock()
        simkl.reset_mock()
        assert await runtime._refresh_plex_playback()
        assert runtime._plex_poll_status["outcomes"] == {"policy_denied": 1}
        assert runtime.playback_mgr.get_active_sessions()[0]["progress_available"] is False

        saved = runtime.playback_mgr._state_path.read_text(encoding="utf-8")
        assert "_plex_poll_policy_denied" in saved
        assert "Excluded Fixture" not in saved
        restored = PlaybackManager(state_path=runtime.playback_mgr._state_path)
        assert not restored.admits_active_observation(parse_plex_webhook(plex_movie_event("stop", 5_076_000)))
        stop = plex_movie_event("stop", 5_076_000 if measured_stop else None)
        if not measured_stop:
            stop["Metadata"].pop("duration")
        response = await client.post("/webhook", json=stop)
        assert response.json()["status"] == "ignored"
        trakt.assert_not_awaited()
        simkl.assert_not_awaited()

        runtime.settings_mgr.update_rules_settings({"ignore_libraries": []})
        assert await runtime._refresh_plex_playback()
        await client.post("/webhook", json=plex_movie_event("stop", 5_076_000))
        trakt.assert_awaited_once()


@pytest.mark.asyncio
async def test_restored_plex_viewing_requires_current_filter_evidence_before_completion(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers
):
    from app.application import create_production_app

    row = {**plex_session_row(5_076_000), "librarySectionTitle": "Excluded Fixture"}
    read = AsyncMock(return_value=("fixture-server", [parse_plex_session(row)]))
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 5_076_000))
        await drain_runtime_tasks(runtime)
        assert await runtime._refresh_plex_playback()
        runtime.settings_mgr.update_rules_settings({"ignore_libraries": ["Excluded Fixture"]})
        assert (await client.post("/webhook", json=plex_movie_event("stop", 5_076_000))).json()["status"] == "ignored"
    await runtime.aclose()

    restarted = create_production_app(runtime.config, version="4.0.0").state.runtime
    trakt = AsyncMock(return_value={"action": "scrobble"})
    monkeypatch.setattr(restarted.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(restarted.user_mgr, "get_client", lambda _: restarted.trakt)
    monkeypatch.setattr(restarted.trakt, "_post_authenticated", trakt)
    monkeypatch.setattr(restarted.reverse_sync_mgr.plex, "is_configured", lambda: True)
    monkeypatch.setattr(restarted.reverse_sync_mgr.plex, "get_playback_sessions", read)
    try:
        assert restarted.playback_mgr.get_active_sessions()
        async with make_async_test_client(restarted.app) as client:
            withheld = await client.post("/webhook", json=plex_movie_event("stop", 5_076_000))
            assert withheld.json()["status"] == "ignored"
            trakt.assert_not_awaited()
            allowed = parse_plex_session({**row, "librarySectionTitle": "Allowed Fixture"})
            read.return_value = ("fixture-server", [allowed])
            assert await restarted._refresh_plex_playback()
            accepted = await client.post("/webhook", json=plex_movie_event("stop", 5_076_000))
            assert accepted.json()["action"] == "scrobble_stop"
            trakt.assert_awaited_once()
    finally:
        await restarted.aclose()


@pytest.mark.asyncio
async def test_plex_disappearance_preserves_policy_denial_for_late_stop(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers
):
    trakt, _ = plex_start_trackers
    now = runtime.playback_mgr._clock()
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    row = {**plex_session_row(5_076_000), "librarySectionTitle": "Excluded Fixture"}
    match = ("fixture-server", [parse_plex_session(row)])
    read = AsyncMock(side_effect=[match, match, ("fixture-server", []), ("fixture-server", [])])
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 5_076_000))
        await drain_runtime_tasks(runtime)
        assert await runtime._refresh_plex_playback()
        runtime.settings_mgr.update_rules_settings({"ignore_libraries": ["Excluded Fixture"]})
        assert await runtime._refresh_plex_playback()
        assert runtime._plex_poll_status["outcomes"] == {"policy_denied": 1}
        trakt.reset_mock()

        assert await runtime._refresh_plex_playback()
        now += 31
        assert await runtime._refresh_plex_playback()
        assert not runtime.playback_mgr.sessions
        stop = plex_movie_event("stop", 5_076_000)
        late = await client.post("/webhook", json=stop)
        assert late.json()["status"] == "ignored"
        trakt.assert_not_awaited()

        restored = PlaybackManager(clock=lambda: now, state_path=runtime.playback_mgr._state_path)
        parsed_stop = parse_plex_webhook(stop)
        parsed_stop._live_webhook = True
        assert not restored.admits_active_observation(parsed_stop)

        play = plex_movie_event("play", 0)
        play["Metadata"]["librarySectionTitle"] = "Allowed Fixture"
        await client.post("/webhook", json=play)
        accepted = await client.post("/webhook", json=stop)
        assert accepted.json()["action"] == "scrobble_stop"


@pytest.mark.asyncio
async def test_plex_deferred_automation_uses_new_library_before_second_send(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers
):
    trakt, simkl = plex_start_trackers
    trakt_started = asyncio.Event()
    release_trakt = asyncio.Event()

    async def hold_trakt(*_args):
        trakt_started.set()
        await release_trakt.wait()
        return {"action": "start"}

    trakt.side_effect = hold_trakt
    first = {**plex_session_row(540_000), "librarySectionTitle": "Allowed Fixture"}
    second = {**first, "librarySectionTitle": "Suppressed Fixture"}
    read = AsyncMock(side_effect=[("fixture-server", [parse_plex_session(row)]) for row in (first, second)])
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)
    async with make_async_test_client(runtime.app) as client:
        updated = await client.put(
            "/api/automation/rules",
            json=[
                {
                    "name": "Suppress Fixture",
                    "conditions": {"libraries": ["Suppressed Fixture"]},
                    "action": "suppress",
                }
            ],
        )
        assert updated.status_code == 200
        await client.post("/webhook", json=plex_movie_event("play"))
        try:
            await asyncio.wait_for(trakt_started.wait(), timeout=1)
            assert await runtime._refresh_due_plex_playback()
        finally:
            release_trakt.set()
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)

    trakt.assert_awaited_once()
    simkl.assert_not_awaited()
    details = runtime.recent_events[0]["tracker_delivery_details"]
    assert details["simkl"]["reason"] == "Current automation rules withhold this deferred playback start."


@pytest.mark.parametrize("age", [1, 121], ids=["fresh", "stale"])
@pytest.mark.asyncio
async def test_plex_poll_initial_runtime_releases_only_fresh_deferred_start(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers, age
):
    trakt, simkl = plex_start_trackers
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    release_read = asyncio.Event()

    async def read():
        await release_read.wait()
        return "fixture-server", [parse_plex_session(plex_session_row(offset_ms=None))]

    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)
    play = plex_movie_event("play", 540_000)
    play["Metadata"].pop("duration")
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=play)
        now += age
        release_read.set()
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)
        assert await runtime._refresh_plex_playback()
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)

    session = runtime.playback_mgr.get_active_sessions()[0]
    assert session["observed_offset_ms"] == 540_000
    assert session["progress_stale"] is (age > 120)
    if age > 120:
        trakt.assert_not_awaited()
        simkl.assert_not_awaited()
    else:
        trakt.assert_awaited_once()
        simkl.assert_awaited_once()
        assert trakt.await_args.args[1]["progress"] == simkl.await_args.args[1]["progress"] == 10.0


@pytest.mark.asyncio
async def test_plex_deferred_start_releases_when_buffering_ends_without_new_offset(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers
):
    trakt, simkl = plex_start_trackers
    buffering = parse_plex_session(plex_session_row(offset_ms=None, state="buffering"))
    playing = parse_plex_session(plex_session_row(offset_ms=None, state="playing"))
    read = AsyncMock(side_effect=[("fixture-server", [buffering]), ("fixture-server", [playing])])
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)
    play = plex_movie_event("play", 540_000)
    play["Metadata"].pop("duration")
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=play)
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)
        assert runtime.playback_mgr.get_active_sessions()[0]["state"] == "buffering"
        trakt.assert_not_awaited()
        simkl.assert_not_awaited()

        assert await runtime._refresh_due_plex_playback()
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)

    trakt.assert_awaited_once()
    simkl.assert_awaited_once()
    assert trakt.await_args.args[1]["progress"] == simkl.await_args.args[1]["progress"] == 10.0


@pytest.mark.asyncio
async def test_plex_deferred_start_rechecks_offset_age_between_providers(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers
):
    trakt, simkl = plex_start_trackers
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    release_read = asyncio.Event()
    trakt_started = asyncio.Event()
    release_trakt = asyncio.Event()

    async def read():
        await release_read.wait()
        return "fixture-server", [parse_plex_session(plex_session_row(offset_ms=None))]

    async def send_trakt(*_args):
        trakt_started.set()
        await release_trakt.wait()
        return {"action": "start"}

    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read)
    trakt.side_effect = send_trakt
    play = plex_movie_event("play", 540_000)
    play["Metadata"].pop("duration")
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=play)
        now += 119
        release_read.set()
        try:
            await asyncio.wait_for(trakt_started.wait(), timeout=1)
            now += 2
        finally:
            release_trakt.set()
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)

    trakt.assert_awaited_once()
    simkl.assert_not_awaited()


@pytest.mark.asyncio
async def test_simkl_id_rejection_suppresses_only_same_playback_request_within_viewing(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers
):
    trakt, simkl = plex_start_trackers
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: False)

    async def post(endpoint, payload):
        if endpoint.startswith("/scrobble/start"):
            return {"status": "error", "code": 404, "reason": "id_err"}
        return {"status": "success"}

    simkl.side_effect = post
    async with make_async_test_client(runtime.app) as client:
        for event in ("play", "pause", "resume"):
            await client.post("/webhook", json=plex_movie_event(event, 540_000))
            await drain_runtime_tasks(runtime)

        starts = [call for call in simkl.await_args_list if call.args[0].startswith("/scrobble/start")]
        assert len(starts) == 1
        assert runtime.recent_events[0]["tracker_delivery"]["simkl"] == "skipped"
        assert sum(call.args[0].endswith("/scrobble/start") for call in trakt.await_args_list) == 2

        for event, offset in (("pause", 540_000), ("resume", 648_000), ("stop", 540_000), ("play", 540_000)):
            await client.post("/webhook", json=plex_movie_event(event, offset))
            await drain_runtime_tasks(runtime)

    # Same viewing generation suppresses unchanged identity even as progress advances (12.0%),
    # while starting a new viewing after stop retries at 10.0%.
    starts = [call.args[1]["progress"] for call in simkl.await_args_list if call.args[0].startswith("/scrobble/start")]
    assert starts == [10.0, 10.0]


@pytest.mark.asyncio
async def test_consecutive_plex_episodes_deliver_primary_and_cowatch_once(runtime, monkeypatch, plex_movie_event):
    monkeypatch.setattr(runtime.config, "CO_WATCH_USER", "fixture-partner")
    monkeypatch.setattr(runtime.config, "SCROBBLE_MODE", "scrobble")
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: False)
    runtime.cowatch_mgr.add_show("Fixture Series")
    runtime.settings_mgr.set_tracker_enabled("trakt", True)
    partner = runtime.user_mgr.get_client("fixture-partner")
    monkeypatch.setattr(
        runtime.user_mgr, "get_client", lambda user: partner if user == "fixture-partner" else runtime.trakt
    )
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(partner, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    primary = AsyncMock(return_value={"action": "scrobble"})
    household = AsyncMock(return_value={"added": {"episodes": 1}})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", primary)
    monkeypatch.setattr(partner, "sync_history", household)

    def episode(event, number, offset):
        payload = plex_movie_event(event, offset)
        payload["Metadata"].update(
            type="episode",
            ratingKey=str(number),
            grandparentTitle="Fixture Series",
            parentIndex=3,
            index=number,
            duration=2_400_000 if number == 7 else 3_000_000,
        )
        return payload

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=episode("play", 7, 0))
        await client.post("/webhook", json=episode("pause", 7, 2_280_000))
        await drain_runtime_tasks(runtime)
        await client.post("/webhook", json=episode("play", 8, 0))
        await client.post("/webhook", json=episode("stop", 7, 2_280_000))
        await drain_runtime_tasks(runtime)
        active = runtime.playback_mgr.get_active_sessions()[0]
        assert (active["episode"], active["observed_offset_ms"], active["scrobbled"]) == (8, 0, False)
        primary.assert_awaited_once()
        household.assert_awaited_once()

        await client.post("/webhook", json=episode("pause", 8, 2_850_000))
        await drain_runtime_tasks(runtime)
        await client.post("/webhook", json=episode("stop", 8, 2_850_000))
        await drain_runtime_tasks(runtime)

    assert [call.args[0]["episode"]["number"] for call in primary.await_args_list] == [7, 8]
    assert [call.args[0]["shows"][0]["seasons"][0]["episodes"][0]["number"] for call in household.await_args_list] == [
        7,
        8,
    ]


@pytest.mark.parametrize("routed", [False, True], ids=["default", "automation"])
@pytest.mark.parametrize("event", ["play", "resume", "pause", "stop"])
@pytest.mark.parametrize(
    ("offset", "duration_known"),
    [(None, True), (0, False), (0, True)],
    ids=["missing-offset", "missing-duration", "measured-zero"],
)
@pytest.mark.asyncio
async def test_plex_realtime_routes_require_a_measured_position(
    runtime, monkeypatch, plex_movie_event, routed, event, offset, duration_known
):
    monkeypatch.setattr(runtime.config, "SCROBBLE_MODE", "scrobble")
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _: runtime.trakt)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: False)
    runtime.settings_mgr.set_tracker_enabled("trakt", True)
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    if routed:
        monkeypatch.setattr(
            runtime.automation_rules_mgr,
            "evaluate",
            lambda _: {"decision": "route", "trackers": ["trakt", "simkl"], "reason": "Fixture route"},
        )
    trakt = AsyncMock(return_value={"action": "start"})
    simkl = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", trakt)
    monkeypatch.setattr(runtime.simkl, "_post", simkl)

    payload = plex_movie_event(event, offset)
    if not duration_known:
        payload["Metadata"].pop("duration")
    async with make_async_test_client(runtime.app) as client:
        response = await client.post("/webhook", json=payload)
    await drain_runtime_tasks(runtime)
    measured = offset is not None and duration_known
    assert response.status_code == 200
    if not measured:
        trakt.assert_not_awaited()
        simkl.assert_not_awaited()
        entry = runtime.recent_events[0]
        assert entry["tracker_delivery"] == {"trakt": "skipped", "simkl": "skipped"}
        threshold = next(step for step in entry["decision_trace"] if step["gate"] == "threshold")
        assert threshold["detail"] == "Measured playback progress is unavailable"
    else:
        simkl.assert_awaited_once()
        assert simkl.await_args.args[1]["progress"] == 0.0
        if event in {"play", "resume"}:
            trakt.assert_awaited_once()
            assert trakt.await_args.args[1]["progress"] == 0.0
        else:
            trakt.assert_not_awaited()

    if event in {"play", "resume", "pause"}:
        session = runtime.playback_mgr.get_active_sessions()[0]
        assert session["progress_available"] is measured
    else:
        assert not runtime.playback_mgr.get_active_sessions()


@pytest.mark.parametrize("routed", [False, True], ids=["default", "automation"])
@pytest.mark.parametrize(
    ("event", "state", "offset", "expected"),
    [
        ("pause", "paused", 400_000, 10.0),
        ("pause", "paused", 3_840_000, 96.0),
        ("pause", "paused", 0, None),
        ("pause", "paused", 20_000, None),
        ("pause", "paused", None, None),
        ("pause", "playing", 400_000, None),
        ("stop", "paused", 400_000, 10.0),
        ("stop", "paused", 3_199_600, None),
    ],
    ids=[
        "pause-measured",
        "pause-above-threshold",
        "pause-zero",
        "pause-sub-one",
        "pause-unmeasured",
        "pause-still-playing",
        "stop-measured",
        "stop-rounds-to-80",
    ],
)
@pytest.mark.asyncio
async def test_plex_offsetless_transition_checks_current_position(
    tmp_path, plex_movie_event, routed, event, state, offset, expected
):
    from app.application import create_production_app
    from tests.test_runtime_isolation import make_config

    config = make_config(tmp_path, "offsetless-pause")
    config.SCROBBLE_MODE = "scrobble"
    config.PLEX_ALLOWED_USERS = ["fixture-viewer"]
    config.PLEX_URL = "https://plex.example.test"
    config.PLEX_TOKEN = "fixture-plex-token"
    config.TRAKT_API_URL = "https://trakt.example.test"
    trakt_requests = []
    transition_started = False
    runtime_ms = 4_000_000
    now = 1_700_000_000.0

    def transport(request):
        path = request.url.path
        if request.url.host == "plex.example.test":
            if path == "/identity":
                return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "fixture-server"}})
            assert path == "/status/sessions"
            row = plex_session_row(offset if transition_started else 0, state if transition_started else "playing")
            if transition_started:
                row["duration"] = runtime_ms
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [row]}})

        assert request.url.host == "trakt.example.test" and request.method == "POST"
        assert request.headers["Authorization"] == "Bearer fixture-trakt-token"
        trakt_requests.append((path, json.loads(request.content).get("progress")))
        return httpx.Response(201, json={"action": "start" if path.endswith("/start") else "pause"})

    app = create_production_app(
        config,
        version="fixture",
        clock=lambda: now,
        monotonic=lambda: now,
        transport_factory=lambda: httpx.MockTransport(transport),
    )
    runtime = app.state.runtime
    runtime.settings_mgr.set_server_enabled("plex", True)
    runtime.settings_mgr.set_tracker_enabled("trakt", True)
    runtime.trakt.save_tokens({"access_token": "fixture-trakt-token", "created_at": int(now), "expires_in": 604_800})
    if routed:
        runtime.automation_rules_mgr.evaluate = lambda _: {
            "decision": "route",
            "trackers": ["trakt"],
            "reason": "Fixture route",
        }

    try:
        async with make_async_test_client(app, headers={"x-webhook-secret": config.WEBHOOK_SECRET}) as client:
            await client.post("/webhook", json=plex_movie_event("play"))
            await drain_runtime_tasks(runtime)
            assert trakt_requests == [("/scrobble/start", 0.0)]

            transition_started = True
            now += 5
            payload = plex_movie_event(event)
            payload["Metadata"]["duration"] = runtime_ms
            response = await client.post("/webhook", json=payload)
            await drain_runtime_tasks(runtime)
            assert response.json()["action"] == ("scrobble_pause" if event == "pause" else "playback_stopped")
            activity = runtime.recent_events[0]
            trace = next(step for step in activity["decision_trace"] if step["gate"] == "progress")

        if expected is None:
            assert trakt_requests == [("/scrobble/start", 0.0)]
            assert activity["tracker_delivery"]["trakt"] == "skipped"
        else:
            assert trakt_requests == [("/scrobble/start", 0.0), (f"/scrobble/{event}", expected)]
            assert activity["tracker_delivery"]["trakt"] == "success"
            assert trace["source"] == "plex_poll"
            assert trace["accepted_percent"] == f"{expected:.1f}"
    finally:
        await runtime.aclose()


@pytest.mark.parametrize(
    ("event", "follow_up", "completes", "expected_polls"),
    [
        ("media.stop", "observation", True, 1),
        ("media.scrobble", "plex_recovers", True, 2),
        ("media.scrobble", "explicit_stop", True, 1),
        ("media.stop", "unavailable", False, 2),
        ("media.stop", "new_play", False, 1),
        ("media.scrobble", "listener_disabled", False, 1),
        ("media.scrobble", "incognito_enabled", False, 1),
        ("media.scrobble", "automation_suppressed", False, 1),
        ("media.scrobble", "deadline_passed", False, 1),
        ("media.stop", "shutdown", False, 1),
    ],
)
@pytest.mark.asyncio
async def test_deferred_plex_terminal_event_rechecks_same_viewing_once(
    runtime, monkeypatch, plex_movie_event, event, follow_up, completes, expected_polls
):
    now = 1_000_000.0
    release_retry = asyncio.Event()
    waiting = asyncio.Event()
    sleeps = []
    polls = 0

    async def wait_for_retry(seconds):
        nonlocal now
        sleeps.append(seconds)
        waiting.set()
        await release_retry.wait()
        now += seconds

    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime, "sleep", wait_for_retry)
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    stop = AsyncMock(return_value={"action": "scrobble"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", stop)

    def plex_response(request):
        nonlocal polls
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "fixture-server"}})
        assert request.url.path == "/status/sessions"
        polls += 1
        if polls == 1 or follow_up != "plex_recovers":
            return httpx.Response(503)
        return httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": [plex_session_row()]}})

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "plex-test-token")
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(plex_response)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        await client.post("/webhook", json=plex_movie_event("play", 2_505_600))
        generation = next(iter(runtime.playback_mgr.sessions.values()))["_generation"]
        now += 121
        payload = plex_movie_event(event.removeprefix("media."))
        first = await client.post("/webhook", json=payload)
        assert first.json()["reason"] == "playback_progress_pending"
        await asyncio.wait_for(waiting.wait(), timeout=1)
        duplicate = await client.post("/webhook", json=payload)
        assert duplicate.json() == first.json()
        assert polls == 1
        stop.assert_not_awaited()

        if follow_up == "observation":
            await client.post("/webhook", json=plex_movie_event("resume", 5_130_000))
        elif follow_up == "explicit_stop":
            await client.post("/webhook", json=plex_movie_event("stop", 5_130_000))
        elif follow_up == "new_play":
            await client.post("/webhook", json=plex_movie_event("play", 0))
            assert next(iter(runtime.playback_mgr.sessions.values()))["_generation"] != generation
        elif follow_up == "listener_disabled":
            runtime.settings_mgr.set_server_enabled("plex", False)
        elif follow_up == "incognito_enabled":
            runtime.incognito_mgr.activate_pause("global")
        elif follow_up == "automation_suppressed":
            monkeypatch.setattr(
                runtime.automation_rules_mgr, "evaluate", lambda _: {"decision": "suppress", "reason": "Fixture rule"}
            )
        elif follow_up == "deadline_passed":
            now += 30

        request_count = runtime.metrics_registry.requests_total[("webhook", 200)]
        if follow_up == "shutdown":
            await runtime.aclose()
        else:
            release_retry.set()
            await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)

    assert runtime.metrics_registry.requests_total[("webhook", 200)] == request_count
    assert sleeps == [25.0]
    assert polls == expected_polls
    assert not runtime.playback_mgr._pending_plex_terminals
    if follow_up == "plex_recovers":
        trace = runtime.recent_events[0]["decision_trace"]
        progress_step = next(step for step in trace if step["gate"] == "progress")
        assert progress_step["reason_code"] == "terminal_recheck"
        assert float(progress_step["accepted_percent"]) == 95.0
    if completes:
        stop.assert_awaited_once()
        url, payload = stop.await_args.args
        assert url.endswith("/scrobble/stop")
        assert payload["progress"] == 95.0
    else:
        stop.assert_not_awaited()
    if event == "media.stop" and follow_up in {"observation", "unavailable"}:
        assert not runtime.playback_mgr.sessions


@pytest.mark.asyncio
async def test_plex_completion_rejects_stale_measurement_and_heartbeat_estimate(runtime, monkeypatch, plex_movie_event):
    now = 1_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError()]))
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    trakt_start = AsyncMock(return_value={"action": "start"})
    trakt_stop = AsyncMock(return_value={"action": "scrobble"})
    history = AsyncMock(return_value={"added": {"movies": 1}})
    monkeypatch.setattr(runtime.trakt, "scrobble_start", trakt_start)
    monkeypatch.setattr(runtime.trakt, "scrobble_pause", AsyncMock(return_value={"action": "pause"}))
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", trakt_stop)
    monkeypatch.setattr(runtime.trakt, "sync_history", history)

    async with make_async_test_client(runtime.app) as client:
        events = [("play", 0)]
        for offset_ms in (216_000, 280_800, 977_400, 2_505_600):
            events.extend([("pause", offset_ms), ("resume", offset_ms)])
        for event, offset_ms in events:
            response = await client.post("/webhook", json=plex_movie_event(event, offset_ms))
            assert response.json()["action"] == ("scrobble_pause" if event == "pause" else "scrobble_start")
            now += 1

        now += 41 * 60
        await runtime.scrobble_heartbeat_worker_loop()
        session = next(iter(runtime.playback_mgr.sessions.values()))
        assert trakt_start.await_args.args[0]["progress"] > 90
        assert session["progress"] > 90
        assert session["observed_offset_ms"] == 2_505_600
        assert now - session["_progress_observed_at"] > 41 * 60

        response = await client.post("/webhook", json=plex_movie_event("scrobble"))

    # Neither the estimate nor the stale measured offset can validate completion.
    assert response.json() == {
        "status": "deferred",
        "reason": "below_completion_threshold",
        "progress": 0.0,
        "threshold": 90.0,
    }
    trakt_stop.assert_not_awaited()
    history.assert_not_awaited()


@pytest.mark.parametrize("zero_signal", [None, 0], ids=["missing", "measured-zero"])
@pytest.mark.asyncio
async def test_zero_progress_incident_recovers_then_preserves_measured_seek(
    runtime, monkeypatch, plex_movie_event, zero_signal
):
    now = 1_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _: runtime.trakt)
    trakt_wire = AsyncMock(return_value={"action": "start"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", trakt_wire)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: True)
    observation = parse_plex_session(plex_session_row(2_505_600))
    monkeypatch.setattr(
        runtime.reverse_sync_mgr.plex,
        "get_playback_sessions",
        AsyncMock(return_value=("fixture-server", [observation])),
    )

    async with make_async_test_client(runtime.app) as client:
        for event in ("play", "pause", "resume", "pause", "resume"):
            await client.post("/webhook", json=plex_movie_event(event, zero_signal))
            now += 10

        # Progress comes from the Plex observation. A measured backward seek
        # still replaces it, and the next offsetless pause preserves the seek.
        assert await runtime._refresh_plex_playback()
        session = next(iter(runtime.playback_mgr.sessions.values()))
        assert session["observed_offset_ms"] == 2_505_600
        assert session["_progress_source"] == "plex_poll"
        display = (await client.get("/api/playback")).json()["active_sessions"][0]
        assert display["progress_available"] is True
        assert display["progress"] == 46.4
        await client.post("/webhook", json=plex_movie_event("pause", 977_400))
        now += 10
        await client.post("/webhook", json=plex_movie_event("resume"))
        await client.post("/webhook", json=plex_movie_event("pause"))
        session = next(iter(runtime.playback_mgr.sessions.values()))
        assert session["observed_offset_ms"] == 977_400

        early = await client.post("/webhook", json=plex_movie_event("scrobble"))
        assert early.json()["reason"] == "below_completion_threshold"
        stopped = await client.post("/webhook", json=plex_movie_event("stop", 0))
        assert stopped.json()["action"] == "playback_stopped"

    for url, payload in (call.args for call in trakt_wire.await_args_list):
        assert not url.endswith(("/scrobble/stop", "/sync/history"))
        if url.endswith("/scrobble/pause"):
            assert 1 <= payload["progress"] < 90


@pytest.mark.parametrize("authority", ["threshold", "just-below", "unavailable"])
@pytest.mark.asyncio
async def test_stale_progress_incident_across_application_restarts(tmp_path, plex_movie_event, authority):
    from app.application import create_production_app
    from tests.test_runtime_isolation import make_config

    now = 1_700_000_000.0
    config = make_config(tmp_path, "playback-restart")
    config.SCROBBLE_MODE = "scrobble"
    config.PLEX_ALLOWED_USERS = ["fixture-viewer"]
    config.PLEX_URL = "https://plex.example.test"
    config.PLEX_TOKEN = "fixture-plex-token"
    config.TRAKT_API_URL = "https://trakt.example.test"
    offset = {"threshold": 4_860_000, "just-below": 4_859_460, "unavailable": None}[authority]
    requests = []
    polls = 0

    async def hold_background_delay(_seconds):
        await asyncio.Future()

    def transport(request):
        nonlocal polls
        path = request.url.path
        if request.url.host == "plex.example.test":
            if path == "/identity":
                return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "fixture-server"}})
            assert path == "/status/sessions"
            polls += 1
            if polls == 1 or offset is None:
                return httpx.Response(503)
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [plex_session_row(offset)]}})

        assert request.url.host == "trakt.example.test" and request.method == "POST"
        payload = json.loads(request.content)
        requests.append((path, payload))
        if path == "/sync/history":
            return httpx.Response(201, json={"added": {"movies": 1}})
        progress = payload["progress"]
        if path.endswith(("/pause", "/stop")):
            assert 1 <= progress <= 100
        if path == "/scrobble/stop":
            return httpx.Response(201, json={"action": "scrobble" if progress >= 80 else "pause"})
        assert path in {"/scrobble/start", "/scrobble/pause"}
        return httpx.Response(201, json={"action": "start" if path.endswith("/start") else "pause"})

    @asynccontextmanager
    async def start():
        app = create_production_app(
            config,
            version="3.5.0",
            clock=lambda: now,
            monotonic=lambda: now,
            sleep=hold_background_delay,
            transport_factory=lambda: httpx.MockTransport(transport),
        )
        runtime = app.state.runtime
        try:
            async with make_async_test_client(app, headers={"x-webhook-secret": config.WEBHOOK_SECRET}) as client:
                yield runtime, client
        finally:
            await runtime.aclose()

    async with start() as (runtime, client):
        runtime.settings_mgr.set_server_enabled("plex", True)
        runtime.settings_mgr.set_tracker_enabled("trakt", True)
        runtime.trakt.save_tokens(
            {"access_token": "fixture-trakt-token", "created_at": int(now), "expires_in": 604_800}
        )
        events = [("play", 0)]
        for position in (216_000, 280_800, 977_400, 2_505_600):
            events.extend((("pause", position), ("resume", position)))
        for event, position in events:
            response = await client.post("/webhook", json=plex_movie_event(event, position))
            assert response.json()["status"] == "success"
            now += 1
        session = next(iter(runtime.playback_mgr.sessions.values()))
        original_ref = runtime.playback_mgr.viewing_reference(session["parsed_media"])

    now += 41 * 60
    async with start() as (runtime, client):
        session = next(iter(runtime.playback_mgr.sessions.values()))
        assert runtime.playback_mgr.viewing_reference(session["parsed_media"]) == original_ref
        assert session["observed_offset_ms"] == 2_505_600
        assert not await runtime._refresh_plex_playback()
        result = (await client.post("/webhook", json=plex_movie_event("scrobble"))).json()
        if authority == "threshold":
            assert result["action"] == "mark_watched"
        elif authority == "just-below":
            assert result["reason"] == "below_completion_threshold"
            assert result["progress"] == pytest.approx(89.99)
        else:
            assert result["reason"] == "playback_progress_pending"
        assert polls == 2

        for event, position in (("pause", None), ("resume", None), ("stop", 0)):
            assert (await client.post("/webhook", json=plex_movie_event(event, position))).status_code == 200
        assert not runtime.playback_mgr.sessions

    async with start() as (runtime, client):
        for position in (None, 0):
            late = await client.post("/webhook", json=plex_movie_event("stop", position))
            assert late.json()["reason"] == "playback_already_closed"
        if authority == "threshold":
            duplicate = await client.post("/webhook", json=plex_movie_event("scrobble", offset))
            assert duplicate.json()["status"] == "ignored"
        assert not runtime.playback_mgr.sessions

    watched = [
        path
        for path, payload in requests
        if path == "/sync/history" or (path == "/scrobble/stop" and payload["progress"] >= 80)
    ]
    assert watched == (["/scrobble/stop"] if authority == "threshold" else [])
    # A pause checks the current position only while the viewing is still unscrobbled.
    assert polls == (2 if authority == "threshold" else 3)


@pytest.mark.parametrize("stop_offset_ms", [None, 0], ids=["missing", "zero"])
@pytest.mark.asyncio
async def test_plex_stop_does_not_submit_zero_to_trakt(runtime, monkeypatch, plex_movie_event, stop_offset_ms):
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    trakt_request = AsyncMock(return_value={"action": "start"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", trakt_request)

    async with make_async_test_client(runtime.app) as client:
        if stop_offset_ms == 0:
            await client.post("/webhook", json=plex_movie_event("resume", 2_505_600))
        trakt_request.reset_mock()
        response = await client.post("/webhook", json=plex_movie_event("stop", stop_offset_ms))
        assert response.json()["action"] == "playback_stopped"
        assert not runtime.playback_mgr.sessions
        trakt_request.assert_not_awaited()

        for event in ("pause", "resume", "stop"):
            response = await client.post("/webhook", json=plex_movie_event(event))
            assert response.json() == {"status": "ignored", "reason": "playback_already_closed"}
        assert not runtime.playback_mgr.sessions
        trakt_request.assert_not_awaited()

        await client.post("/webhook", json=plex_movie_event("play", 540_000))
        response = await client.post("/webhook", json=plex_movie_event("pause", 540_000))
        assert response.json()["action"] == "scrobble_pause"
        assert next(iter(runtime.playback_mgr.sessions.values()))["state"] == "paused"


@pytest.mark.asyncio
async def test_recent_plex_stop_rejects_incomplete_replays_and_accepts_measured_completion(
    runtime, monkeypatch, plex_movie_event
):
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    wire = AsyncMock(return_value={"action": "scrobble"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", wire)
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 0))
        response = await client.post("/webhook", json=plex_movie_event("stop", 2_505_600))
        assert response.json()["action"] == "playback_stopped"
        for offset in (None, 2_505_600, 1_620_000):
            response = await client.post("/webhook", json=plex_movie_event("stop", offset))
            assert response.json()["reason"] == "playback_already_closed"

        response = await client.post("/webhook", json=plex_movie_event("stop", 5_130_000))
        assert response.json()["action"] == "scrobble_stop"
        response = await client.post("/webhook", json=plex_movie_event("scrobble", 5_130_000))
        assert response.json()["status"] == "ignored"

        await client.post("/webhook", json=plex_movie_event("play", 0))
        response = await client.post("/webhook", json=plex_movie_event("stop", 5_130_000))
        assert response.json()["action"] == "scrobble_stop"

    stops = [call.args[1]["progress"] for call in wire.await_args_list if call.args[0].endswith("/scrobble/stop")]
    assert stops == [46.4, 95.0, 95.0]


@pytest.mark.asyncio
async def test_delayed_plex_pause_does_not_replace_new_item_on_same_player(runtime, monkeypatch, plex_movie_event):
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    start = AsyncMock(return_value={"action": "start"})
    pause = AsyncMock(return_value={"action": "pause"})
    monkeypatch.setattr(runtime.trakt, "scrobble_start", start)
    monkeypatch.setattr(runtime.trakt, "scrobble_pause", pause)

    replacement = plex_movie_event("play", 0)
    replacement["Metadata"].update(ratingKey="43", title="Next fixture movie")
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 2_505_600))
        await client.post("/webhook", json=replacement)
        response = await client.post("/webhook", json=plex_movie_event("pause", 2_505_600))

    assert response.json() == {"status": "ignored", "reason": "playback_already_closed"}
    assert next(iter(runtime.playback_mgr.sessions.values()))["parsed_media"].rating_key == "43"
    assert start.await_count == 2
    pause.assert_not_awaited()


def test_recent_plex_close_is_private_scoped_and_restored(plex_movie_event, tmp_path):
    now = 1_000_000.0
    state_path = tmp_path / "playback.json"
    manager = PlaybackManager(state_path=state_path, clock=lambda: now)
    stopped = parse_plex_webhook(plex_movie_event("stop", 2_505_600))
    stopped._live_webhook = True
    manager.stop_playback(stopped)
    data = json.loads(state_path.read_text())
    assert list(data["closed_plex_viewings"].values()) == [now]
    assert all(len(key) == 64 for key in data["closed_plex_viewings"])
    assert "fixture-player" not in state_path.read_text()
    assert "Playback Evidence Fixture" not in state_path.read_text()

    restored = PlaybackManager(state_path=state_path, clock=lambda: now)
    pause = stopped.model_copy(update={"event": "media.pause"})
    assert restored.is_closed_plex_transition(pause)
    for field, value_key in (("Server", "uuid"), ("Account", "id"), ("Player", "uuid"), ("Metadata", "ratingKey")):
        event = plex_movie_event("pause", 2_505_600)
        event[field][value_key] = "different"
        different = parse_plex_webhook(event)
        different._live_webhook = True
        assert not restored.is_closed_plex_transition(different)
    now += 120
    assert not restored.is_closed_plex_transition(pause)


@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.asyncio
async def test_plex_resume_prevents_older_pause_fanout_to_simkl(runtime, monkeypatch, plex_movie_event, routed):
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    simkl_start = AsyncMock(return_value={"status": 201})
    simkl_pause = AsyncMock(return_value={"status": 201})
    monkeypatch.setattr(runtime.simkl, "scrobble_start", simkl_start)
    monkeypatch.setattr(runtime.simkl, "scrobble_pause", simkl_pause)

    trakt_pausing = asyncio.Event()
    finish_trakt_pause = asyncio.Event()

    async def trakt_write(url, _payload):
        if url.endswith("/scrobble/pause"):
            trakt_pausing.set()
            await finish_trakt_pause.wait()
        return {"action": "pause"}

    monkeypatch.setattr(runtime.trakt, "_post_authenticated", trakt_write)
    if routed:
        monkeypatch.setattr(
            runtime.automation_rules_mgr,
            "evaluate",
            lambda _: {"decision": "route", "reason": "Fixture rule", "trackers": ["trakt", "simkl"]},
        )
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 540_000))
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)
        simkl_start.reset_mock()
        pausing = asyncio.create_task(client.post("/webhook", json=plex_movie_event("pause", 1_080_000)))
        try:
            await asyncio.wait_for(trakt_pausing.wait(), timeout=5)
            resumed = await client.post("/webhook", json=plex_movie_event("resume", 1_620_000))
            assert resumed.json()["action"] == "scrobble_start"
        finally:
            finish_trakt_pause.set()
            await asyncio.wait_for(pausing, timeout=5)
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)

    simkl_start.assert_awaited_once()
    simkl_pause.assert_not_awaited()
    session = next(iter(runtime.playback_mgr.sessions.values()))
    assert (session["state"], session["progress"]) == ("playing", 30.0)


@pytest.mark.asyncio
async def test_plex_keep_alive_uses_current_measurement_and_preserves_newer_update(
    runtime, monkeypatch, plex_movie_event
):
    now = 1_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError()]))
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    trakt_start = AsyncMock(return_value={"action": "start"})
    monkeypatch.setattr(runtime.trakt, "scrobble_start", trakt_start)

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 540_000))
        now += 601
        await client.post("/webhook", json=plex_movie_event("scrobble", 2_700_000))
        session = next(iter(runtime.playback_mgr.sessions.values()))
        assert runtime.playback_mgr.plex_receipt_is_superseded(session["parsed_media"])

        async def newer_measurement(_payload):
            await client.post("/webhook", json=plex_movie_event("scrobble", 3_240_000))
            return {"action": "start"}

        original_heartbeat_at = session["last_heartbeat_at"]
        trakt_start.reset_mock()
        trakt_start.side_effect = newer_measurement
        await runtime.scrobble_heartbeat_worker_loop()

    trakt_start.assert_awaited_once()
    assert trakt_start.await_args.args[0]["progress"] == 50.0
    assert session["observed_offset_ms"] == 3_240_000
    assert session["progress"] == 60.0
    assert session["last_heartbeat_at"] == original_heartbeat_at


@pytest.mark.parametrize(
    ("older_event", "newer_event", "scope", "expected_progress"),
    [
        ("pause", "resume", "same", 50.0),
        ("pause", "resume", "duplicate", 10.0),
        ("resume", "pause", "same", 50.0),
        ("stop", "play", "replacement", 50.0),
        ("play", "stop", "same", None),
        ("pause", "resume", "other_player", 95.0),
        ("pause", "resume", "suppressed", 95.0),
    ],
)
@pytest.mark.asyncio
async def test_plex_webhook_receipt_order_survives_delayed_request_body(
    runtime, monkeypatch, plex_movie_event, older_event, newer_event, scope, expected_progress
):
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    wire = AsyncMock(return_value={"action": "pause"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", wire)
    waiting_for_body = asyncio.Event()
    finish_body = asyncio.Event()
    older_payload = json.dumps(plex_movie_event(older_event, 5_130_000)).encode()

    async def delayed_body():
        yield older_payload[:1]
        waiting_for_body.set()
        await finish_body.wait()
        yield older_payload[1:]

    newer_payload = plex_movie_event(newer_event, 540_000 if scope == "duplicate" else 2_700_000)
    if scope == "other_player":
        newer_payload["Player"]["uuid"] = "independent-player"
    if scope == "replacement":
        newer_payload["Metadata"].update(ratingKey="43", title="Next fixture movie")

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 540_000))
        older = asyncio.create_task(
            client.post("/webhook", content=delayed_body(), headers={"Content-Type": "application/json"})
        )
        try:
            await asyncio.wait_for(waiting_for_body.wait(), timeout=5)
            with monkeypatch.context() as scoped:
                if scope == "suppressed":
                    scoped.setattr(
                        runtime.automation_rules_mgr,
                        "evaluate",
                        lambda _: {"decision": "suppress", "reason": "Fixture rule"},
                    )
                newer = await client.post("/webhook", json=newer_payload)
                assert newer.status_code == 200
                if scope == "duplicate":
                    assert newer.json()["reason"] == "Duplicate playback transition for active session"
            wire.reset_mock()
        finally:
            finish_body.set()
            older_response = await asyncio.wait_for(older, timeout=5)

    if scope in {"same", "replacement", "duplicate"}:
        assert older_response.json() == {"status": "ignored", "reason": "playback_event_superseded"}
        wire.assert_not_awaited()
    else:
        assert older_response.json()["action"] == "scrobble_stop"
        wire.assert_awaited_once()
    player_sessions = [
        session
        for session in runtime.playback_mgr.sessions.values()
        if session["parsed_media"].raw_payload["Player"]["uuid"] == "fixture-player"
    ]
    if expected_progress is None:
        assert player_sessions == []
    else:
        assert player_sessions[0]["progress"] == expected_progress
    if scope == "replacement":
        assert player_sessions[0]["parsed_media"].rating_key == "43"
    elif scope == "other_player":
        assert runtime.playback_mgr.get_active_count() == 2


@pytest.mark.parametrize(("routed", "event"), [(False, "stop"), (True, "scrobble")])
@pytest.mark.asyncio
async def test_unsent_simkl_completion_is_recovered_after_trakt_interruption(
    tmp_path, monkeypatch, plex_movie_event, routed, event
):
    from app.application import create_production_app
    from app.services.queue_manager import QUEUE_CLAIM_LEASE_SECONDS, process_queue
    from tests.test_runtime_isolation import make_config

    now = 1_700_000_000.0
    config = make_config(tmp_path, "completion-restart")
    config.SCROBBLE_MODE = "scrobble"
    config.PLEX_ALLOWED_USERS = ["fixture-viewer"]
    headers = {"x-webhook-secret": config.WEBHOOK_SECRET}
    entered_trakt = asyncio.Event()
    payload = plex_movie_event(event, 5_130_000)
    simkl_action = "scrobble_stop" if event == "stop" else "sync_history"

    @asynccontextmanager
    async def start():
        app = create_production_app(config, version="4.0.0", clock=lambda: now)
        owner = app.state.runtime
        monkeypatch.setattr(owner.user_mgr, "get_client", lambda _name: owner.trakt)
        monkeypatch.setattr(owner.trakt, "is_authenticated", lambda: True)
        monkeypatch.setattr(owner.simkl, "is_authenticated", lambda: True)
        monkeypatch.setattr(owner.simkl, "is_enabled", lambda: True)
        monkeypatch.setattr(owner.simkl, simkl_action, AsyncMock(return_value={"status": "success"}))
        if routed:
            monkeypatch.setattr(
                owner.automation_rules_mgr,
                "evaluate",
                lambda _: {"decision": "route", "reason": "Fixture route", "trackers": ["trakt", "simkl"]},
            )
        try:
            async with make_async_test_client(app, headers=headers) as client:
                yield owner, client
        finally:
            await owner.aclose()

    async def blocked_trakt(*_args, **_kwargs):
        entered_trakt.set()
        await asyncio.Future()

    async with start() as (before, client):
        before.settings_mgr.set_server_enabled("plex", True)
        before.settings_mgr.set_tracker_enabled("trakt", True)
        before.settings_mgr.set_tracker_enabled("simkl", True)
        monkeypatch.setattr(before.trakt, "scrobble_stop", blocked_trakt)
        webhook = asyncio.create_task(client.post("/webhook", json=payload))
        try:
            await asyncio.wait_for(entered_trakt.wait(), timeout=5)
            async with start() as (after, recovered):
                rows = {
                    row["event_type"]: row for row in after.queue_mgr.list_inspectable_items("all", limit=10, offset=0)
                }
                trakt_row = rows["scrobble_stop"]
                simkl_row = rows[f"simkl_{simkl_action}"]
                assert (trakt_row["status"], simkl_row["status"]) == ("processing", "pending")
                assert after.queue_mgr.claim_pending() == []
                replay = await recovered.post("/webhook", json=payload)
                assert replay.json()["reason"] == "Watch already recorded for this playback session"

                now += QUEUE_CLAIM_LEASE_SECONDS
                result = await process_queue(
                    after.trakt,
                    after.queue_mgr,
                    user_mgr=after.user_mgr,
                    simkl_client=after.simkl,
                    settings_manager=after.settings_mgr,
                    eligibility_policy=after.multi_tracker.eligibility,
                )
                assert result == {"processed": 1, "succeeded": 1, "failed": 0}
                call = getattr(after.simkl, simkl_action)
                call.assert_awaited_once()
                if event == "stop":
                    assert call.await_args.kwargs == {"progress": 95.0}
                else:
                    assert call.await_args.kwargs == {"watched_at": simkl_row["payload"]["watched_at"]}
                assert after.queue_mgr.get_item(simkl_row["id"])["status"] == "completed"
                assert "uncertain" in after.queue_mgr.get_item(trakt_row["id"])["last_error"].lower()
                assert after.queue_mgr.claim_pending() == []
        finally:
            webhook.cancel()
            await asyncio.gather(webhook, return_exceptions=True)


@pytest.mark.parametrize(
    ("age", "offset", "completes"),
    [(120, None, True), (121, None, False), (121, 5_130_000, True), (1, -1, False)],
)
@pytest.mark.asyncio
async def test_plex_completion_uses_only_current_valid_evidence(
    runtime, monkeypatch, plex_movie_event, age, offset, completes
):
    now = 1_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    trakt_stop = AsyncMock(return_value={"action": "scrobble"})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", trakt_stop)

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play", 5_130_000))
        now += age
        response = await client.post("/webhook", json=plex_movie_event("scrobble", offset))

    if completes:
        assert response.json()["action"] == "mark_watched"
        assert trakt_stop.await_args.args[0]["progress"] == 95.0
    else:
        assert response.json()["status"] == "deferred"
        trakt_stop.assert_not_awaited()


def test_playback_completion_marker_survives_pause_resume():
    pm = PlaybackManager()
    media = ParsedMedia(event="media.play", username="viewer", media_type="movie", title="Example", year=2024)
    pm.update_playback(media, state="playing")
    pm.mark_scrobbled(media)
    assert pm.is_scrobbled(media)

    resumed = media.model_copy(update={"event": "media.resume"})
    pm.update_playback(resumed, state="playing")
    assert pm.is_scrobbled(resumed)
    finished = pm.stop_playback(resumed)
    assert finished["scrobbled"] is True


def test_playback_state_restores_measured_progress_and_completion_claim(tmp_path):
    from app.plex_parser import ParsedMedia

    state_path = tmp_path / "playback_sessions.json"
    raw_payload = {
        "Server": {"uuid": "server-instance"},
        "Account": {"id": "account-id"},
        "Player": {"uuid": "player-id"},
        "token": "must-not-be-persisted",
    }
    playing = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Progress Recovery",
        duration_ms=1_000_000,
        view_offset_ms=250_000,
        progress=25,
        raw_payload=raw_payload,
    )
    first = PlaybackManager(state_path=state_path, clock=lambda: 1_700_000_000.0)
    session = first.update_playback(playing)
    first.claim_completion(playing.model_copy(update={"event": "media.scrobble", "progress": 90}))

    restored = PlaybackManager(state_path=state_path, clock=lambda: 1_700_000_030.0)
    terminal = playing.model_copy(update={"event": "media.stop", "view_offset_ms": None, "progress": 0})

    recovered = restored.recover_progress(terminal)
    assert recovered.view_offset_ms == 250_000
    assert recovered.progress == 25
    restored_session = restored.sessions[session["key"]]
    assert restored_session["_generation"] == session["_generation"]
    assert restored.viewing_reference(terminal) == first.viewing_reference(playing)
    assert restored.viewing_reference(terminal) is not None
    assert restored_session["_progress_observed_at"] == 1_700_000_000.0
    assert restored_session["_progress_source"] == "playback_event"
    assert restored.claim_completion(terminal.model_copy(update={"event": "media.scrobble", "progress": 90})) is False
    assert "must-not-be-persisted" not in state_path.read_text(encoding="utf-8")

    legacy = json.loads(state_path.read_text(encoding="utf-8"))
    snapshot = legacy["sessions"][0]
    for name in ("_generation", "_progress_observed_at", "_progress_source"):
        snapshot.pop(name)
    state_path.write_text(json.dumps(legacy), encoding="utf-8")
    restored_legacy = PlaybackManager(state_path=state_path, clock=lambda: 1_700_000_030.0)
    assert restored_legacy.recover_progress(terminal, max_offset_age=120) is terminal
    assert restored_legacy.recover_progress(terminal).view_offset_ms == 250_000


def test_playback_generation_is_private_and_independent_across_sources(plex_movie_event):
    manager = PlaybackManager()
    playing = parse_plex_webhook(plex_movie_event("play", 2_505_600))
    other_event = plex_movie_event("play", 0)
    other_event["Player"]["uuid"] = "another-player"
    other_player = parse_plex_webhook(other_event)
    first = manager.update_playback(playing)
    second = manager.update_playback(other_player)
    first_ref = manager.viewing_reference(playing)
    assert first_ref is not None
    assert first_ref != manager.viewing_reference(other_player)

    resumed = manager.update_playback(playing.model_copy(update={"event": "media.resume", "view_offset_ms": None}))
    assert resumed["_generation"] == first["_generation"]
    assert manager.viewing_reference(playing) == first_ref
    assert resumed["observed_offset_ms"] == first["observed_offset_ms"]
    assert resumed["_progress_observed_at"] == first["_progress_observed_at"]
    assert first["_generation"] != second["_generation"]
    assert all("_generation" not in item for item in manager.get_active_sessions())
    assert first_ref not in str(manager.get_active_sessions())

    manager.stop_playback(playing)
    replay = manager.update_playback(playing.model_copy(update={"view_offset_ms": None, "progress": 0}))
    assert replay["_generation"] != first["_generation"]
    assert manager.viewing_reference(playing) != first_ref
    assert replay["observed_offset_ms"] is None
    assert replay["_progress_observed_at"] is None
    assert manager.sessions[second["key"]] is second


@pytest.mark.parametrize("offset", [-1, True, "unknown", 5_400_001])
def test_invalid_plex_offset_cannot_replace_valid_measurement(plex_movie_event, offset):
    manager = PlaybackManager()
    manager.update_playback(parse_plex_webhook(plex_movie_event("play", 2_505_600)))
    invalid = parse_plex_webhook(plex_movie_event("pause", offset))
    assert invalid.view_offset_ms is None
    assert manager.recover_progress(invalid, max_offset_age=120) is invalid
    paused = manager.update_playback(invalid, state="paused")
    assert paused["observed_offset_ms"] == 2_505_600


def test_restored_incognito_skip_hides_playback_and_heartbeat(tmp_path):
    from app.services.incognito_manager import IncognitoManager, PlaybackSessionIdentity
    from app.services.incognito_store import IncognitoStore

    now = 1_700_000_000.0

    def clock():
        return now

    incognito = IncognitoManager(IncognitoStore(tmp_path / "incognito.db"), clock=clock)
    options = {
        "clock": clock,
        "state_path": tmp_path / "playback_sessions.json",
        "visibility_guard": incognito.allows_active_playback,
    }
    manager = PlaybackManager(**options)
    playing = ParsedMedia(
        event="media.play",
        server_type="jellyfin",
        username="fixture",
        media_type="movie",
        title="Playback fixture",
        rating_key="item",
        duration_ms=100_000,
        view_offset_ms=10_000,
        raw_payload={
            "ServerId": "server",
            "UserId": "account",
            "PlaySessionId": "session",
            "unrelated": "discard-this-field",
        },
    )
    decision = incognito.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "server", "account", "session", native_item_id="item"),
        owner_id=None,
        started_at=now,
        media_type="movie",
        explicit_start=True,
    )
    manager.update_playback(playing)
    assert manager.get_active_count() == 1
    assert incognito.skip_session(decision.decision_id)
    now += 700
    restored = PlaybackManager(**options)
    assert restored.get_active_count() == 0
    assert not restored.get_heartbeat_candidates()
    assert not restored.admits_active_observation(playing)
    assert "discard-this-field" not in options["state_path"].read_text()

    # Version 1 snapshots omitted the native session identity.
    legacy = json.loads(options["state_path"].read_text())
    legacy["version"] = 1
    legacy["sessions"][0]["media"]["raw_payload"] = {}
    options["state_path"].write_text(json.dumps(legacy))
    restored = PlaybackManager(**options)
    assert restored.get_active_count() == 0
    assert not restored.get_heartbeat_candidates()


def test_playback_interpolation_and_remaining():
    """Verify PlaybackManager real-time progress interpolation and remaining time calculation."""
    pm = PlaybackManager()
    media = ParsedMedia(
        event="media.play",
        username="selits",
        media_type="episode",
        show_title="Lanterns",
        season=1,
        episode=7,
        title="Episode 7",
        duration_ms=3600000,  # 60 minutes
        view_offset_ms=1800000,  # 30 minutes in (50%)
        progress=50.0,
    )

    # 1. Start playback
    pm.update_playback(media, state="playing")
    sessions = pm.get_active_sessions(is_admin=True)
    assert len(sessions) == 1
    s = sessions[0]
    assert s["state"] == "playing"
    assert s["progress"] >= 50.0
    assert "left" in s["remaining_str"]

    # 2. Pause playback
    media_paused = media.model_copy(update={"event": "media.pause", "view_offset_ms": 2700000, "progress": 75.0})
    pm.update_playback(media_paused, state="paused")
    sessions_paused = pm.get_active_sessions(is_admin=True)
    assert sessions_paused[0]["state"] == "paused"
    assert "(paused)" in sessions_paused[0]["remaining_str"]

    # 3. Stop playback
    pm.stop_playback(media_paused)
    assert pm.get_active_count() == 0
    recent = pm.get_recently_finished(is_admin=True)
    assert recent is not None
    assert recent["title"] == "Lanterns S01E07 - Episode 7"
    assert recent["remaining_str"] == "Finished"


@pytest.mark.asyncio
async def test_pause_then_stop_counts_a_playback_once(monkeypatch, runtime):
    import copy

    original_stats = dict(runtime.scrobble_stats)
    original_events = list(runtime.recent_events)
    original_sessions = copy.deepcopy(runtime.playback_mgr.sessions)
    original_finished = copy.deepcopy(runtime.playback_mgr.recently_finished)
    runtime.playback_mgr.clear()
    monkeypatch.setattr(runtime, "save_recent_events", lambda: None)
    monkeypatch.setattr(runtime.activity_delivery_mgr, "save_events", lambda: None)
    monkeypatch.setattr(runtime, "save_scrobble_stats", lambda: None)
    media = ParsedMedia(
        event="media.play",
        username="review-test",
        media_type="movie",
        title="Single Count",
        progress=10,
        duration_ms=7_200_000,
        view_offset_ms=720_000,
        player="Review Player",
    )
    try:
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "scrobble_start", new_callable=AsyncMock, return_value={"status": "ok"}),
            patch.object(runtime.trakt, "scrobble_stop", new_callable=AsyncMock, return_value={"status": "ok"}) as stop,
            patch.object(runtime, "execute_multi_tracker_dispatch", new_callable=AsyncMock),
        ):
            await runtime.process_media_event(media)
            paused = media.model_copy(update={"event": "media.pause", "progress": 95, "view_offset_ms": 6_840_000})
            await runtime.process_media_event(paused)
            stopped = paused.model_copy(update={"event": "media.stop"})
            result = await runtime.process_media_event(stopped)
            assert result["status"] == "ignored"
            assert stop.await_count == 1
    finally:
        runtime.playback_mgr.sessions.clear()
        runtime.playback_mgr.sessions.update(original_sessions)
        runtime.playback_mgr.recently_finished = original_finished
        runtime.scrobble_stats.clear()
        runtime.scrobble_stats.update(original_stats)
        runtime.recent_events.clear()
        runtime.recent_events.extend(original_events)


@pytest.mark.asyncio
async def test_duplicate_pause_webhook_does_not_duplicate_completed_watch(monkeypatch, runtime):
    """A repeated completion webhook for one active playback session records only one watch."""
    import copy

    original_stats = dict(runtime.scrobble_stats)
    original_events = list(runtime.recent_events)
    original_sessions = copy.deepcopy(runtime.playback_mgr.sessions)
    original_finished = copy.deepcopy(runtime.playback_mgr.recently_finished)
    runtime.playback_mgr.clear()
    monkeypatch.setattr(runtime, "save_recent_events", lambda: None)
    monkeypatch.setattr(runtime.activity_delivery_mgr, "save_events", lambda: None)
    monkeypatch.setattr(runtime, "save_scrobble_stats", lambda: None)
    monkeypatch.setattr(runtime, "execute_multi_tracker_dispatch", AsyncMock())
    client = make_async_test_client(runtime.app)
    play_payload = {
        "event": "media.play",
        "user": True,
        "Account": {"id": 809, "title": "duplicate-test"},
        "Player": {"title": "Duplicate Test Player"},
        "Metadata": {
            "librarySectionType": "movie",
            "type": "movie",
            "title": "One Session Only",
            "year": 2025,
            "duration": 7_200_000,
            "viewOffset": 1_440_000,
        },
    }
    pause_payload = {
        **play_payload,
        "event": "media.pause",
        "Metadata": {**play_payload["Metadata"], "viewOffset": 6_840_000},
    }

    try:
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "scrobble_start", new_callable=AsyncMock, return_value={"status": "ok"}),
            patch.object(runtime.trakt, "scrobble_stop", new_callable=AsyncMock, return_value={"status": "ok"}) as stop,
        ):
            started = await client.post("/webhook", data={"payload": json.dumps(play_payload)})
            first_pause = await client.post("/webhook", data={"payload": json.dumps(pause_payload)})
            duplicate_pause = await client.post("/webhook", data={"payload": json.dumps(pause_payload)})

        assert started.status_code == 200
        assert first_pause.json()["status"] == "success"
        assert duplicate_pause.json() == {
            "status": "ignored",
            "reason": "Duplicate playback transition for active session",
        }
        assert stop.await_count == 1
        assert sum(event.get("title") == "One Session Only (2025)" for event in runtime.recent_events) == 2
    finally:
        runtime.playback_mgr.sessions.clear()
        runtime.playback_mgr.sessions.update(original_sessions)
        runtime.playback_mgr.recently_finished = original_finished
        runtime.scrobble_stats.clear()
        runtime.scrobble_stats.update(original_stats)
        runtime.recent_events.clear()
        runtime.recent_events.extend(original_events)


def test_playback_manager_zero_offset_progress_estimation():
    """Verify that when playback starts at 0 offset (or view_offset_ms is None/0),
    real-time progress estimation advances as time elapses rather than staying stalled at 0%."""
    import time

    from app.services.playback_manager import PlaybackManager

    pm = PlaybackManager()
    media = ParsedMedia(
        event="media.play",
        username="selits",
        media_type="movie",
        title="The Social Network",
        year=2010,
        duration_ms=7200000,  # 120 minutes (2 hours)
        view_offset_ms=0,
        progress=0.0,
    )
    pm.update_playback(media, state="playing")

    # Simulate 38 minutes (2280 seconds) elapsed since playback began
    key = pm._get_key(media)
    pm.sessions[key]["updated_at"] = time.time() - (38 * 60)

    sessions = pm.get_active_sessions(is_admin=True)
    assert len(sessions) == 1
    s = sessions[0]
    assert s["state"] == "playing"
    # 38 min / 120 min = 31.7%
    assert 31.0 <= s["progress"] <= 33.0
    assert any(f"{m}m left" in s["remaining_str"] for m in (81, 82, 83))

    # Also test when view_offset_ms is None in the stored session dict
    pm.sessions[key]["view_offset_ms"] = None
    sessions_none = pm.get_active_sessions(is_admin=True)
    assert len(sessions_none) == 1
    assert 31.0 <= sessions_none[0]["progress"] <= 33.0
    assert any(f"{m}m left" in sessions_none[0]["remaining_str"] for m in (81, 82, 83))

    # Shared estimator (also used by the Trakt keep-alive heartbeat) handles None offsets
    current_sec, dur_sec = PlaybackManager.estimate_position(pm.sessions[key])
    assert dur_sec == 7200.0
    assert 38 * 60 <= current_sec <= 38 * 60 + 5
    assert PlaybackManager.estimate_position({"duration_ms": None}) is None


def test_playback_manager_stop_preserves_last_known_progress():
    from app.services.playback_manager import PlaybackManager

    manager = PlaybackManager()
    playing = ParsedMedia(
        event="media.play",
        username="review-test",
        media_type="episode",
        title="Episode 2",
        show_title="Carrie",
        progress=42,
        duration_ms=2_400_000,
        view_offset_ms=1_008_000,
        player="Review Player",
    )
    manager.update_playback(playing, state="playing")
    stopped = playing.model_copy(update={"event": "media.stop", "progress": 0, "view_offset_ms": None})

    finished = manager.stop_playback(stopped)

    assert finished["progress"] >= 42

    manager.update_playback(playing, state="playing")
    explicit_zero = stopped.model_copy(update={"view_offset_ms": 0})
    assert manager.stop_playback(explicit_zero)["progress"] == 0


def test_plex_parser_omitted_view_offset_remains_unknown():
    """Verify a missing Plex viewOffset is distinct from an explicit zero offset."""
    payload = {
        "event": "media.play",
        "user": True,
        "Account": {"title": "selits"},
        "Server": {"title": "Home-Server"},
        "Player": {"title": "Plex Web", "uuid": "client-1"},
        "Metadata": {
            "type": "movie",
            "title": "The Social Network",
            "year": 2010,
            "duration": 7200000,
        },
    }
    parsed = parse_plex_webhook(payload, allowed_users=["selits"])
    assert parsed is not None
    assert parsed.view_offset_ms is None
    assert parsed.progress == 0.0


def test_playback_manager_preserves_estimate_when_update_omits_offset():
    import time

    from app.services.playback_manager import PlaybackManager

    manager = PlaybackManager()
    media = ParsedMedia(
        event="media.play",
        username="review-test",
        media_type="movie",
        title="Progress Test",
        duration_ms=3_600_000,
        view_offset_ms=600_000,
        progress=100 / 6,
        player="Review Player",
    )
    manager.update_playback(media, state="playing")
    key = manager._get_key(media)
    manager.sessions[key]["updated_at"] = time.time() - 120

    update = media.model_copy(update={"event": "media.resume", "view_offset_ms": None, "progress": 0})
    session = manager.update_playback(update, state="playing")

    assert session["view_offset_ms"] >= 720_000
    assert session["progress"] >= 20


def test_completed_slot_rejects_replayed_start_until_playback_ends():
    from app.services.playback_manager import PlaybackManager

    now = 1_000.0
    manager = PlaybackManager(clock=lambda: now)
    original = ParsedMedia(
        event="media.play",
        username="fixture",
        media_type="movie",
        title="Fixture film",
        rating_key="1234",
        player="Fixture player",
        duration_ms=100_000,
        view_offset_ms=0,
    )
    session = manager.update_playback(original)
    finished = original.model_copy(update={"event": "media.scrobble", "progress": 95, "view_offset_ms": 95_000})
    manager.mark_scrobbled(finished)
    assert manager.get_active_sessions()[0]["progress"] == 95
    assert manager.set_cowatch_override(session["key"], "exclude") is not None

    now += 10
    unidentified_position = original.model_copy(update={"view_offset_ms": None})
    assert manager.update_playback(unidentified_position)["scrobbled"]
    assert manager.get_cowatch_override(original) == "exclude"

    now += 10
    assert manager.update_playback(original)["scrobbled"]
    manager.stop_playback(finished.model_copy(update={"event": "media.stop"}))
    rewatch = manager.update_playback(original)
    assert not rewatch["scrobbled"]
    assert rewatch["view_offset_ms"] == 0
    assert manager.get_cowatch_override(original) is None


def test_reconciliation_matches_verified_item_identity_and_expires_stale_playback():
    from app.plex_parser import ParsedMedia
    from app.services.playback_manager import PlaybackManager

    now = 100.0
    manager = PlaybackManager(clock=lambda: now, stale_timeout_seconds=60)
    playing = ParsedMedia(
        event="media.play",
        username="viewer",
        title="Fixture episode",
        show_title="Fixture series",
        show_year=2020,
        media_type="episode",
        season=1,
        episode=2,
        rating_key="fixture-item",
        ids={"tvdb": 42},
        raw_payload={"Server": {"uuid": "fixture-server"}},
    )
    manager.update_playback(playing, state="paused")
    candidate = playing.model_copy(update={"event": "reconciliation", "raw_payload": {}})
    native_only = candidate.model_copy(update={"ids": {}})
    assert manager.has_matching_viewing_for_reconciliation(candidate)
    assert manager.has_matching_viewing_for_reconciliation(native_only, "fixture-server")
    assert not manager.has_matching_viewing_for_reconciliation(native_only, "other-server")
    assert not manager.has_matching_viewing_for_reconciliation(native_only)
    assert not manager.has_matching_viewing_for_reconciliation(candidate.model_copy(update={"episode": 3}))
    assert not manager.has_matching_viewing_for_reconciliation(candidate.model_copy(update={"ids": {"tvdb": 43}}))

    now += 61
    assert not manager.has_matching_viewing_for_reconciliation(candidate)
    with manager.completion_delivery(playing):
        assert manager.has_matching_viewing_for_reconciliation(candidate)
    assert not manager.has_matching_viewing_for_reconciliation(candidate)


@pytest.mark.asyncio
async def test_plex_deferred_start_keeps_skipped_status_when_all_trackers_withheld(
    runtime, monkeypatch, plex_movie_event, plex_start_trackers
):
    trakt, simkl = plex_start_trackers
    read_started = asyncio.Event()
    release_read = asyncio.Event()

    async def read_sessions():
        read_started.set()
        await release_read.wait()
        return "fixture-server", [parse_plex_session(plex_session_row(540_000))]

    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "get_playback_sessions", read_sessions)
    assert runtime._tracker_delivery_from_result({"trackers": [], "skipped": {}}, "scrobble_start") == {}

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=plex_movie_event("play"))
        try:
            await asyncio.wait_for(read_started.wait(), timeout=1)
            runtime.settings_mgr.set_tracker_enabled("trakt", False)
            runtime.settings_mgr.set_tracker_enabled("simkl", False)
        finally:
            release_read.set()
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=5)

    trakt.assert_not_awaited()
    simkl.assert_not_awaited()
    assert runtime.recent_events[0]["tracker_delivery"] == {"trakt": "skipped", "simkl": "skipped"}


@pytest.mark.parametrize("routed", [False, True], ids=["default", "automation"])
@pytest.mark.asyncio
async def test_plex_initial_missing_duration_pairs_with_later_duration_and_deferred_scrobble_trace(
    runtime, monkeypatch, plex_movie_event, routed
):
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _: runtime.trakt)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: False)
    if routed:
        monkeypatch.setattr(
            runtime.automation_rules_mgr,
            "evaluate",
            lambda _: {"decision": "route", "trackers": ["trakt"], "reason": "Fixture route"},
        )
    trakt = AsyncMock(return_value={"action": "pause"})
    monkeypatch.setattr(runtime.trakt, "_post_authenticated", trakt)

    initial = plex_movie_event("play", 1_800_000)
    initial["Metadata"].pop("duration")
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=initial)
        session = next(iter(runtime.playback_mgr.sessions.values()))
        assert session["duration_ms"] is None
        assert session["observed_offset_ms"] == 1_800_000

        # Supplying the missing duration via an offsetless webhook pairs with the earlier offset.
        pause_with_duration = plex_movie_event("pause")
        pause_with_duration["Metadata"]["duration"] = 3_600_000
        await client.post("/webhook", json=pause_with_duration)
        session = next(iter(runtime.playback_mgr.sessions.values()))
        assert session["duration_ms"] == 3_600_000
        assert session["observed_offset_ms"] == 1_800_000
        assert session["progress"] == 50.0
        trakt.assert_awaited_once()
        assert trakt.await_args.args[1]["progress"] == 50.0

        # A subsequent offsetless scrobble with a conflicting runtime clears position and reports unavailable progress.
        conflicting_scrobble = plex_movie_event("scrobble")
        conflicting_scrobble["Metadata"]["duration"] = 4_000_000
        resp = await client.post("/webhook", json=conflicting_scrobble)
        assert resp.json()["reason"] == "below_completion_threshold"
        session = next(iter(runtime.playback_mgr.sessions.values()))
        assert session["observed_offset_ms"] is None
        trace = runtime.webhook_debugger.get_history(limit=1)[0]["decision_trace"]
        threshold = next(step for step in trace if step["gate"] == "threshold")
        assert threshold["detail"] == "Measured playback progress is unavailable"
